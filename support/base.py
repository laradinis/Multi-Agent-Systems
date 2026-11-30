"""Agente base do GAIA.

Contém a ligação ao servidor XMPP e o que é comum a todos os agentes: receção
e despacho de mensagens, registo no DF, envio de mensagens e votação do Scout.
"""
import asyncio
import inspect
import random
from spade.agent import Agent
from spade.message import Message
from spade.behaviour import CyclicBehaviour, OneShotBehaviour
from messages import (create_message, encode_message, decode_message, MessageValidationError,
                      acl_envelope, check_envelope)
from config import XMPP_CONNECT_HOST, XMPP_START_TIMEOUT_S, XMPP_START_TRIES, SCOUT_VOTE_MAX_ROADS


async def start_agent(agent, tries=None, timeout_s=None):
    """Liga um agente ao servidor XMPP, com tempo limite e novas tentativas.

    O servidor do `spade run` às vezes perde a mensagem que o agente envia
    logo a seguir a ativar a encriptação (STARTTLS); a ligação fica parada
    e o SPADE só desiste ao fim de ~85 s. Aqui desiste-se ao fim de
    XMPP_START_TIMEOUT_S segundos e tenta-se outra vez (a falha é aleatória,
    a nova tentativa costuma passar logo).

    Args:
        agent (BaseAgent): Agente a ligar.
        tries (int | None): Número de tentativas; se None, usa XMPP_START_TRIES.
        timeout_s (float | None): Tempo limite de cada tentativa, em segundos; se None, usa
            XMPP_START_TIMEOUT_S.

    Returns:
        bool: True se o agente ligou, False se esgotou as tentativas.
    """
    tries = tries or XMPP_START_TRIES
    timeout_s = timeout_s or XMPP_START_TIMEOUT_S
    for attempt in range(1, tries + 1):
        try:
            await asyncio.wait_for(agent.start(auto_register=True), timeout=timeout_s)
            return True
        except Exception as error:
            if isinstance(error, asyncio.TimeoutError):
                reason = f"sem resposta do servidor em {timeout_s} s"
            else:
                reason = str(error) or type(error).__name__
            print(f"  falhou {agent.jid} (tentativa {attempt}/{tries}): {reason}")
            # Fecha a ligação presa antes de tentar outra vez
            client = getattr(agent, "client", None)
            if client is not None:
                try:
                    client.abort()
                except Exception:
                    pass
            await asyncio.sleep(0.5)
    return False

class BaseAgent(Agent):
    """Agente SPADE com o que todos os agentes do GAIA têm em comum.

    Attributes:
        SERVICE (str | None): Serviço anunciado no DF (None se o agente não se anuncia).
        NEEDS (tuple): Serviços que o agente procura no DF.
        world (World): Mundo partilhado (mapa, estradas, relógio e registo de eventos).
        node (str | None): Nó do mapa onde o agente se encontra.
        directory (dict | None): Diretório com os endereços dos outros agentes.
        message_handlers (dict): Função que trata cada tipo de mensagem.
    """
    def __init__(self, jid, password, world, node, directory):
        """Guarda o mundo, o nó e o diretório; os tratadores de mensagens começam vazios.

        Args:
            jid (str): Endereço XMPP do agente.
            password (str): Palavra-passe do agente no servidor XMPP.
            world (World): Mundo partilhado.
            node (str | None): Nó do mapa onde o agente se encontra.
            directory (dict): Diretório com o endereço do DF.
        """
        # Chama o __init__ do Agent do SPADE com jid e password
        super().__init__(jid, password)

        # Guarda as referências necessárias para o funcionamento do agente
        # world     -> o objeto World partilhado
        # node      -> o nó do mapa onde o agente está (ex. "N9")
        # directory -> começa só com o endereço do DF (páginas amarelas); os
        #              outros agentes são descobertos no DF ao arrancar
        self.world = world
        self.node = node
        self.directory = directory

        # Dicionário que associa cada tipo de mensagem à função responsável por a processar
        # Cada agente irá registar as suas próprias funções (handlers)
        self.message_handlers = {}

    # Liga ao servidor XMPP pelo endereço XMPP_CONNECT_HOST (127.0.0.1) em vez
    # de "localhost". No Windows, "localhost" é tentado primeiro em IPv6 (::1),
    # onde o servidor do `spade run` não escuta; cada tentativa recusada demora
    # ~2 s, o que tornava o arranque muito lento e dava "Error during the
    # connection with the server". O JID continua a ser nome@localhost.
    async def _async_connect(self):
        """Liga ao servidor pelo endereço XMPP_CONNECT_HOST em vez de "localhost"."""
        original_connect = self.client.connect

        def connect(host=None, port=None):
            """Liga ao servidor, trocando "localhost" por XMPP_CONNECT_HOST.

            Args:
                host (str | None): Servidor a que ligar.
                port (int | None): Porto do servidor.

            Returns:
                object: Resultado da ligação original.
            """
            if XMPP_CONNECT_HOST and host in (None, "localhost"):
                host = XMPP_CONNECT_HOST
            return original_connect(host=host, port=port)

        self.client.connect = connect
        await super()._async_connect()

    # Cria um gerador aleatório próprio deste agente para uma finalidade
    # (ex.: "demand", "rescue"). Deriva da seed da simulação e do nome do
    # agente sem o run_id (ex.: "dp0"), por isso a mesma seed dá sempre a
    # mesma sequência, independentemente da ordem em que os agentes correm.
    def make_rng(self, purpose):
        """Cria um gerador de números aleatórios próprio deste agente.

        Args:
            purpose (str): Para que serve (separa as sequências do mesmo agente).

        Returns:
            random.Random: Gerador determinado pela seed, pelo tipo de agente e pelo propósito.
        """
        agent_name = str(self.jid).split("@")[0].rsplit("_", 1)[0]
        seed = getattr(self.world, "seed", 0)
        return random.Random(f"{seed}:{agent_name}:{purpose}")

    # Comportamento responsável por ficar continuamente à escuta de mensagens
    class MessageListener(CyclicBehaviour):
        """Escuta as mensagens recebidas e entrega-as a process_message."""
        async def run(self):
            """Espera por uma mensagem, descodifica-a, valida-a e trata-a.

            Overrides:
                CyclicBehaviour.run
            """

            # Aguarda uma mensagem durante, no máximo, 1 segundo
            message = await self.receive(timeout=1)

            # Verifica se chegou alguma mensagem
            if message is not None:

                # Tenta descodificar o conteúdo JSON recebido
                try:
                    decoded_message = decode_message(message.body)

                except (MessageValidationError, ValueError, TypeError) as e:

                    # Regista o erro caso a mensagem seja inválida
                    self.agent.log(f"Mensagem inválida recebida de {message.sender}: {e}")
                    return

                # Confirma que o envelope ACL (metadados SPADE) é coerente
                # com o conteúdo: performativa, ontologia, protocolo e conversa
                try:
                    envelope = {key: message.get_metadata(key) for key in
                                ("performative", "ontology", "protocol", "conversation-id")}
                    check_envelope(envelope, decoded_message)
                except MessageValidationError as e:
                    self.agent.log(f"Envelope ACL inválido de {message.sender}: {e}")
                    return

                # Tenta processar a mensagem recebida
                try:

                    # Regista quem enviou a mensagem e o seu tipo
                    self.agent.log(
                        f"Mensagem '{decoded_message['type']}' recebida de {decoded_message['sender']}"
                    )

                    # Encaminha a mensagem descodificada para o handler correspondente
                    await self.agent.process_message(decoded_message, self)

                except Exception as e:

                    # Regista o erro sem terminar o comportamento de receção
                    self.agent.log(f"Erro ao processar mensagem recebida: {e}")
                                
    # Ativa o comportamento responsável por receber mensagens
    def start_message_listener(self):
        """Arranca o comportamento que escuta as mensagens."""
        self.add_behaviour(self.MessageListener())

    # Inicializa os comportamentos comuns a todos os agentes
    async def setup(self):
        """Arranca a escuta e regista os tratadores comuns (votação do Scout e DF).

        Overrides:
            Agent.setup
        """
        # Ativa o mecanismo de receção de mensagens
        self.start_message_listener()
        # Qualquer agente pode votar no destino do Scout (só os DPs, camiões
        # e ambulâncias recebem os pedidos de votos)
        self.register_handler("scout_vote_request", self.handle_scout_vote_request)
        # Páginas amarelas: regista-se no DF e descobre os outros agentes
        self.register_handler("df_register_response", self.handle_df_register_response)
        self.register_handler("df_search_response", self.handle_df_search_response)
        self.add_behaviour(self.DirectoryDiscovery())

    # ------------------------------------------------------------ páginas amarelas (DF)
    # Serviço que o agente anuncia no DF (cada tipo de agente define o seu)
    SERVICE = None
    # Serviços que o agente procura no DF: só os agentes com quem trabalha
    # (cada tipo de agente define os seus)
    NEEDS = ()

    def df_service(self):
        """Serviço que o agente anuncia no DF.

        Returns:
            str | None: Serviço que o agente anuncia no DF, ou None.
        """
        return self.SERVICE

    def df_needs(self):
        """Serviços que o agente procura no DF.

        Returns:
            list[str]: Serviços que o agente procura no DF.
        """
        return list(self.NEEDS)

    class DirectoryDiscovery(OneShotBehaviour):
        """1) request df_register ao DF; 2) quando todos os agentes se
        registaram, request df_search com todos os serviços; a resposta
        (inform) preenche self.directory.
        """
        async def run(self):
            """Regista o agente no DF e procura os restantes serviços.

            Overrides:
                OneShotBehaviour.run
            """
            agent = self.agent
            df = agent.directory.get("df")
            service = agent.df_service()
            if df is None or service is None or not agent.df_needs():
                agent.directory_ready = True
                return
            await agent.send_message(
                self, receiver=df, performative="request", message_type="df_register",
                payload={"agent_id": str(agent.jid), "service": service, "node": agent.node},
            )
            # O lançador da simulação só abre o diretório quando todos os
            # agentes estão registados (antes disso a procura viria incompleta)
            await agent.world.wait_for_directory()
            agent.df_search_id = f"{agent.jid}-search"
            await agent.send_message(
                self, receiver=df, performative="request", message_type="df_search",
                payload={"search_id": agent.df_search_id, "services": agent.df_needs()},
            )

    async def handle_df_register_response(self, message, behaviour):
        """Regista que o DF confirmou o registo do agente.

        Args:
            message (dict): Mensagem recebida, já descodificada.
            behaviour (Behaviour): Comportamento SPADE que está a tratar a mensagem e envia as
                respostas.
        """
        if message["sender"] == self.directory.get("df"):
            self.event("df_registration_confirmed")

    async def handle_df_search_response(self, message, behaviour):
        """Preenche o diretório do agente com a resposta do DF.

        Args:
            message (dict): Mensagem recebida, já descodificada.
            behaviour (Behaviour): Comportamento SPADE que está a tratar a mensagem e envia as
                respostas.
        """
        payload = message["payload"]
        if (message["sender"] != self.directory.get("df")
                or payload["search_id"] != getattr(self, "df_search_id", None)):
            return
        directory = self.directory
        directory.update({"warehouses": {}, "dps": {}, "trucks": {}, "drones": {},
                          "ambulances": {}, "scouts": []})
        for entry in payload["entries"]:
            jid, service, node = entry["agent_id"], entry["service"], entry["node"]
            if service == "warehouse":
                directory["warehouses"][node] = jid
            elif service == "dp":
                directory["dps"][node] = jid
            elif service == "truck":
                directory["trucks"][jid] = node
            elif service == "drone":
                directory["drones"][jid] = node
            elif service == "ambulance":
                directory["ambulances"][jid] = node
            elif service == "scout":
                directory["scouts"].append(jid)
        self.directory_ready = True
        self.event("df_directory_received", agents=len(payload["entries"]))

    # ------------------------------------------------------------ votação do Scout
    def roads_of_interest(self):
        """Estradas de que este agente precisa, da mais urgente para a menos.
        Cada tipo de agente define a sua (só com a informação que tem).

        Returns:
            list[str]: road_id das estradas, por ordem de urgência.
        """
        return []

    async def handle_scout_vote_request(self, message, behaviour):
        """Responde a um pedido de votos do Scout (votação Borda).

        Vota nas estradas que quer que o Scout vá ver (até
        SCOUT_VOTE_MAX_ROADS, por ordem). Sem interesse, abstém-se.

        Args:
            message (dict): Mensagem recebida, já descodificada.
            behaviour (Behaviour): Comportamento SPADE que está a tratar a mensagem e envia as
                respostas.
        """
        payload = message["payload"]
        if (message["sender"] != payload["scout_id"]
                or payload["scout_id"] not in self.directory.get("scouts", [])):
            return
        candidates = set(payload["candidates"])
        ranking = []
        for road_id in self.roads_of_interest():
            if road_id in candidates and road_id not in ranking:
                ranking.append(road_id)
            if len(ranking) >= SCOUT_VOTE_MAX_ROADS:
                break
        if not ranking:
            return
        await self.send_message(
            behaviour,
            receiver=payload["scout_id"],
            performative="inform",
            message_type="scout_vote",
            payload={"vote_id": payload["vote_id"], "voter_id": str(self.jid), "ranking": ranking},
        )
        self.event("scout_vote_cast", vote_id=payload["vote_id"],
                   scout_id=payload["scout_id"], ranking=ranking)

    # Regista a função que deverá ser executada quando o agente receber determinado tipo de mensagem
    def register_handler(self, message_type, handler):
        """Associa um tipo de mensagem à função que a trata.

        Args:
            message_type (str): Tipo da mensagem.
            handler (Callable): Função assíncrona que recebe a mensagem e o comportamento.

        Raises:
            TypeError: Se o tratador não puder ser chamado.
            ValueError: Se o tipo de mensagem não for um texto válido.
        """

        # Verifica se o tipo de mensagem é uma string válida
        if not isinstance(message_type, str) or not message_type.strip():
            raise ValueError("O tipo de mensagem tem de ser uma string válida.")

        # Verifica se o handler pode ser chamado
        if not callable(handler):
            raise TypeError("O handler tem de ser uma função.")

        # Associa o tipo de mensagem à respetiva função
        self.message_handlers[message_type] = handler


    # Identifica e executa a função responsável por tratar a mensagem recebida
    async def process_message(self, message, behaviour):
        """Entrega a mensagem ao tratador do seu tipo (regista um aviso se não houver).

        Args:
            message (dict): Mensagem recebida, já descodificada.
            behaviour (Behaviour): Comportamento SPADE que está a tratar a mensagem e envia as
                respostas.
        """

        # Obtém o tipo da mensagem
        message_type = message["type"]

        # Procura o handler correspondente
        handler = self.message_handlers.get(message_type)

        # Verifica se existe um handler registado
        if handler is None:
            self.log(f"Não existe handler registado para '{message_type}'")
            return

        try:
            # Executa o handler, passando também o comportamento SPADE
            result = handler(message, behaviour)

            # Se o resultado for assíncrono, aguarda a sua conclusão
            if inspect.isawaitable(result):
                await result

        except Exception as e:
            self.log(f"Erro ao processar mensagem '{message_type}': {e}")

    # Imprime: minuto simulado (self.world.now(), com 1 casa decimal), nome do agente e o texto
    # O nome do agente obtém-se com str(self.jid)
    def log(self, texto):
        """Escreve uma linha na consola com o tempo simulado e o agente.

        Args:
            texto (str): Texto a escrever.
        """
        print(f"[{self.world.now():6.1f} min] {self.jid}: {texto}")

    # Regista no EventLog partilhado: minuto simulado, quem foi, o quê
    def event(self, nome, **dados):
        """Regista um evento no EventLog partilhado.

        Args:
            nome (str): Nome do evento.
            **dados (object): Dados do evento.
        """
        self.world.events.add(self.world.now(), str(self.jid), nome, **dados)
    
    # Partilha o estado de uma estrada (road_report, FIPA inform) com quem
    # usa estradas (camiões e ambulâncias), com os Scouts e com os DPs (que
    # escolhem os armazéns pelo mapa que conhecem), exceto o próprio.
    # source indica quem o descobriu: "scout", "truck" ou "ambulance".
    async def share_road_status(self, behaviour, road_id, status, source):
        """Partilha o estado de uma estrada com quem a usa, com os Scouts e com os DP.

        Args:
            behaviour (Behaviour | None): Comportamento SPADE que envia as mensagens (se None,
                não faz nada).
            road_id (str): Identificador da estrada.
            status (str): Estado da estrada (blocked ou open).
            source (str): Quem descobriu o estado: scout, truck ou ambulance.
        """
        if behaviour is None:
            return

        receivers = (
            set(self.directory.get("trucks", {}))
            | set(self.directory.get("ambulances", {}))
            | set(self.directory.get("scouts", []))
            | set(self.directory.get("dps", {}).values())   # o DP também usa o mapa
        )
        receivers.discard(str(self.jid))

        for receiver in sorted(receivers):
            try:
                await self.send_message(
                    behaviour,
                    receiver=receiver,
                    performative="inform",
                    message_type="road_report",
                    payload={
                        "road_id": road_id,
                        "status": status,
                        "source": source,
                    },
                )
            except Exception as e:
                self.log(f"Erro ao partilhar o estado de {road_id} com {receiver}: {e}")

        self.event(
            "road_status_shared",
            road_id=road_id,
            status=status,
            source=source,
            receivers=len(receivers),
        )

    # Envia uma mensagem para outro agente através do SPADE
    async def send_message(self, behaviour, receiver, performative, message_type, payload):
        """Cria, valida e envia uma mensagem a outro agente.

        Args:
            behaviour (Behaviour): Comportamento SPADE que envia a mensagem.
            receiver (str): Endereço de quem recebe.
            performative (str): Performativa FIPA-ACL.
            message_type (str): Tipo da mensagem.
            payload (dict): Conteúdo da mensagem.
        """
        # Cria a estrutura da mensagem
        message = create_message(
            performative=performative,
            message_type=message_type,
            payload=payload,
            sender=str(self.jid),
            receiver=str(receiver)
        )

        # Converte a mensagem para JSON
        encoded_message = encode_message(message)

        # Cria a mensagem SPADE: o conteúdo (JSON) vai no corpo e o envelope
        # ACL (performativa, ontologia, protocolo, conversa) nos metadados
        spade_message = Message(to=str(receiver))
        spade_message.body = encoded_message
        envelope = acl_envelope(message)
        for key, value in envelope.items():
            spade_message.set_metadata(key, value)
        if "conversation-id" in envelope:
            spade_message.thread = envelope["conversation-id"]

        # Envia através do comportamento SPADE
        await behaviour.send(spade_message)

        # Regista o envio
        self.log(f"Mensagem '{message_type}' enviada para {receiver}")
        ref = next(
            (payload[k] for k in ("req_id", "rescue_id", "road_id")
             if isinstance(payload, dict) and payload.get(k)),
            None,
        )
        self.event(
            "message_sent",
            msg_type=message_type,
            performative=performative,
            receiver=str(receiver),
            ref=ref,
            status=payload.get("status") if isinstance(payload, dict) else None,
        )