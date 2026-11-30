"""Directory Facilitator (DF): o serviço de páginas amarelas do sistema.

Segue a ideia do DF da FIPA (Agent Management): os agentes não nascem a
conhecer os outros. Cada agente, ao arrancar, regista-se no DF dizendo que
serviço presta e onde está (FIPA-Request: request df_register -> inform), e
depois procura os agentes de que precisa por tipo de serviço (request
df_search -> inform com a lista). O único endereço conhecido à partida é o
do próprio DF, como na FIPA.

Serviços: warehouse, dp, truck, drone, ambulance, scout.
"""
import re
from support.base import BaseAgent

SERVICES = ("warehouse", "dp", "truck", "drone", "ambulance", "scout")


def natural_key(jid):
    """Ordena wh2 antes de wh10 (ordem de criação dos agentes).

    Args:
        jid (str): Endereço XMPP do agente.

    Returns:
        list: Chave de ordenação que trata os números como números.
    """
    name = str(jid).split("@")[0].rsplit("_", 1)[0]
    return [int(part) if part.isdigit() else part for part in re.split(r"(\d+)", name)]


class DirectoryFacilitatorAgent(BaseAgent):
    """Directory Facilitator: guarda quem presta cada serviço e responde às procuras.

    Attributes:
        registry (dict[str, dict]): Agentes registados: endereço -> {"service", "node"}.
    """
    def __init__(self, jid, password, world):
        """Cria o DF, sem nós nem diretório (só o próprio DF o conhece).

        Args:
            jid (str): Endereço XMPP do DF.
            password (str): Palavra-passe do DF.
            world (World): Mundo partilhado.
        """
        super().__init__(jid, password, world, None, {})
        # jid -> {"service": ..., "node": ...}
        self.registry = {}

    async def setup(self):
        """Arranca a escuta de mensagens e regista os tratadores de df_register e df_search.

        Overrides:
            BaseAgent.setup
        """
        # O DF não se regista em si próprio nem vota no Scout
        self.start_message_listener()
        self.register_handler("df_register", self.handle_register)
        self.register_handler("df_search", self.handle_search)
        self.event("agent_ready", role="df")

    async def handle_register(self, message, behaviour):
        """request df_register: guarda o serviço do agente e confirma.

        Args:
            message (dict): Mensagem recebida, já descodificada.
            behaviour (Behaviour): Comportamento SPADE que está a tratar a mensagem e envia as
                respostas.
        """
        payload = message["payload"]
        agent_id = payload["agent_id"]
        # Só o próprio agente se pode registar
        if message["sender"] != agent_id:
            return
        self.registry[agent_id] = {"service": payload["service"], "node": payload["node"]}
        self.event("df_registered", agent_id=agent_id, service=payload["service"],
                   node=payload["node"], registered=len(self.registry))
        await self.send_message(
            behaviour, receiver=agent_id, performative="inform",
            message_type="df_register_response",
            payload={"agent_id": agent_id, "status": "registered"},
        )

    async def handle_search(self, message, behaviour):
        """request df_search: devolve os agentes registados com esses serviços.

        Args:
            message (dict): Mensagem recebida, já descodificada.
            behaviour (Behaviour): Comportamento SPADE que está a tratar a mensagem e envia as
                respostas.
        """
        payload = message["payload"]
        wanted = set(payload["services"])
        entries = [
            {"agent_id": jid, "service": info["service"], "node": info["node"]}
            for jid, info in sorted(self.registry.items(), key=lambda item: natural_key(item[0]))
            if info["service"] in wanted
        ]
        self.event("df_search_answered", requester=message["sender"],
                   search_id=payload["search_id"], results=len(entries))
        await self.send_message(
            behaviour, receiver=message["sender"], performative="inform",
            message_type="df_search_response",
            payload={"search_id": payload["search_id"], "entries": entries},
        )
