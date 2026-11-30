"""Agente Ponto de Distribuição (DP).

Gera os pedidos de bens e os pedidos de resgate e coordena-os com Contract Net:
escolhe armazéns e transportes para os bens e ambulâncias para os resgates.
"""
import uuid
import asyncio
import itertools
from support.base import BaseAgent
from support.voting import road_ids_along
from spade.behaviour import OneShotBehaviour, CyclicBehaviour
from support.delivery_safety import claim_terminal_delivery_outcome
from config import (GOODS, QTY_RANGE, DEMAND_PERIOD_MIN, DEMAND_GENERATION_END_MIN, RESCUE_PEOPLE_RANGE, RESCUE_SEVERITIES, RESCUE_DEMAND_PERIOD_MIN, AMBULANCE_CONFIG, PRIORITY_RETRY_POLICY, RESERVE_DRONES_FOR_MEDICAL, RESCUE_CFP_TIMEOUT_MIN, RESCUE_RETRY_BUSY_MIN, RESCUE_RETRY_IMPOSSIBLE_MIN, RESCUE_RETRY_MAX_MIN, RESCUE_DEADLINE_MIN, ACK_TIMEOUT_MIN, MAX_RESENDS, DELIVERY_TIMEOUT_MARGIN_MIN, HOLD_TIMEOUT_MIN, CONFIRM_TIMEOUT_MIN, RESERVATION_TTL_MIN, RETRY_MAX_DELAY_MIN)        

TRANSPORT_RESPONSE_TIMEOUT_MIN = 5
AUTHORIZATION_RESPONSE_TIMEOUT_MIN = ACK_TIMEOUT_MIN
AUTHORIZATION_MAX_RETRIES = MAX_RESENDS
TRANSPORT_SELECTION_RETRY_DELAY_MIN = 5

class DPAgent(BaseAgent):
    """Ponto de Distribuição: gera a procura e coordena armazéns, transportes e ambulâncias.

    Attributes:
        SERVICE (str): Serviço anunciado no DF.
        NEEDS (tuple): Serviços que procura no DF.
        request_counter (int): Número de pedidos de bens já criados.
        known_roads (dict): Estado das estradas que conhece, por road_id.
        pending_requests (dict): Pedidos de bens em curso, por req_id.
        pending_reservations (dict): Reservas de stock à espera de resposta, por req_id.
        pending_cancellations (dict): Cancelamentos de reservas à espera de resposta, por
            req_id.
        pending_transport_requests (dict): Seleção de transporte em curso, por req_id.
        order_ledger (dict): Registo das encomendas e do seu estado.
        processed_delivery_ids (set): Entregas concluídas já tratadas.
        processed_failure_ids (set): Falhas de entrega já tratadas.
        terminal_delivery_outcomes (dict): Resultado terminal de cada entrega.
        rescue_counter (int): Número de pedidos de resgate já criados.
        rescue_requests (dict): Pedidos de resgate, por rescue_id.
        people_waiting (dict): Pessoas à espera de resgate, por gravidade.
        rescue_assignment_counter (int): Número de cfp's de resgate já abertos.
        pending_rescue_assignments (dict): Resgates adjudicados e por concluir, por
            assignment_id.
        pending_rescue_cfps (dict): cfp's de resgate abertos, por assignment_id.
        ambulance_availability (dict): Última disponibilidade comunicada por cada
            ambulância.
        demand_rng (random.Random): Gerador de números aleatórios dos pedidos de bens.
        rescue_rng (random.Random): Gerador de números aleatórios dos pedidos de resgate.
    """
    SERVICE = "dp"  # serviço anunciado no DF (páginas amarelas)
    # Procura no DF: armazéns e transportes (Contract Net dos bens),
    # ambulâncias (resgates) e scouts (para aceitar os pedidos de voto)
    NEEDS = ("warehouse", "truck", "drone", "ambulance", "scout")

    class Hello(OneShotBehaviour):
        """Regista o evento de arranque do DP."""
        async def run(self):
            """Escreve a mensagem de arranque e regista o evento agent_ready.

            Overrides:
                OneShotBehaviour.run
            """
            self.agent.log(
                f"ponto de distribuição pronto em {self.agent.node}"
            )
            self.agent.event(
                "agent_ready",
                role="dp",
                node=self.agent.node
            )

    class TransportCoordinationMonitor(CyclicBehaviour):
        """Vigia os prazos da seleção de transporte e das autorizações."""
        async def run(self):
            """Verifica os prazos dos pedidos de transporte e reage aos que expiraram.

            Overrides:
                CyclicBehaviour.run
            """
            await self.agent.world.wait_for_clock()
            now = self.agent.world.now()

            for req_id, pending in list(
                self.agent.pending_transport_requests.items()
            ):
                phase = pending.get("phase")

                if phase in {"in_progress", "awaiting_delivery_status", "unknown", "authorization_reconciliation"}:
                    last_keepalive = pending.get("last_reservation_keepalive", float("-inf"))
                    if now - last_keepalive >= max(1, RESERVATION_TTL_MIN / 4):
                        request = self.agent.pending_requests.get(req_id)
                        if request is not None:
                            for origin in pending.get("authorized_sources", {}):
                                if origin in pending.get("closed_sources", ()):
                                    continue
                                warehouse_jid = self.agent.directory.get("warehouses", {}).get(origin)
                                if warehouse_jid is None:
                                    continue
                                try:
                                    await self.agent.send_message(
                                        self, receiver=warehouse_jid, performative="inform",
                                        message_type="stock_reservation_keepalive",
                                        payload={
                                            "req_id": req_id,
                                            "attempt": pending["attempt"],
                                            "destination": request["payload"]["destination"],
                                        },
                                    )
                                except Exception as error:
                                    self.agent.log(f"Falha ao renovar reserva em {origin} para {req_id}: {error}")
                            pending["last_reservation_keepalive"] = now

                
                if (
                    phase == "collecting_responses"
                    and now >= pending.get("response_deadline", float("inf"))
                ):
                    # Fecha a recolha mesmo que alguns transportes ainda não tenham respondido.
                    # Mantemos expected_transports para identificar respostas tardias.
                    self.agent.log(
                        f"Timeout à espera de respostas dos transportes para {req_id}."
                    )

                    await self.agent.check_transport_responses_complete(
                        req_id, self, force=True
                    )
                

                elif (
                    phase == "authorizing"
                    and pending.get("authorization_status") == "pending"
                    and now >= pending.get("authorization_deadline", float("inf"))
                ):
                    await self.agent.handle_authorization_timeout(req_id, self)

                elif (
                    phase == "authorization_reconciliation"
                    and now >= pending.get("authorization_resolution_deadline", float("inf"))
                ):
                    pending["status_query_retries"] = 0
                    await self.agent.request_delivery_status(req_id, self)

                elif (
                    phase == "in_progress"
                    and now >= pending.get("delivery_deadline", float("inf"))
                ):
                    await self.agent.request_delivery_status(req_id, self)

                elif (
                    phase in {"awaiting_delivery_status", "unknown"}
                    and now >= pending.get("status_deadline", float("inf"))
                ):
                    if phase == "unknown":
                        # Um estado desconhecido não é uma falha. Volta a
                        # consultar periodicamente, sem autorizar duplicações.
                        pending["status_query_retries"] = 0
                    await self.agent.request_delivery_status(req_id, self)

                elif (
                    phase == "waiting_retry"
                    and now >= pending.get("retry_at", float("inf"))
                ):
                    await self.agent.retry_resource_request(req_id, self)

            await asyncio.sleep(self.agent.world.sim_to_real(1))


    class DemandGenerator(CyclicBehaviour):
        """Gera pedidos de bens ao longo da simulação."""
        
        async def run(self):
            """Cria um pedido de bens e pergunta aos armazéns se o conseguem satisfazer.

            Overrides:
                CyclicBehaviour.run
            """

            # Espera pelo arranque do relógio (todos os agentes partem juntos)
            await self.agent.world.wait_for_clock()

            # Obtém o gerador aleatório associado à seed da simulação
            rng = self.agent.demand_rng

            # Verifica quanto tempo falta até ao fim da geração de pedidos
            now = self.agent.world.now()
            remaining = DEMAND_GENERATION_END_MIN - now

            # Se já atingiu o limite, termina este comportamento
            if remaining <= 0:
                self.agent.log(
                    "Limite de geração de pedidos atingido. "
                    "Não serão criados mais pedidos."
                )
                self.kill()
                return

            # Sorteia o intervalo até ao próximo pedido
            interval = rng.expovariate(1 / DEMAND_PERIOD_MIN)

            # Não espera para além do limite de geração
            wait_interval = min(interval, remaining)

            # Converte o tempo simulado em segundos reais
            await asyncio.sleep(
                self.agent.world.sim_to_real(wait_interval)
            )

            # Confirma novamente se ainda podemos gerar pedidos
            # Se o intervalo sorteado passava o limite, a espera foi cortada
            # e não se cria pedido (evita um pedido extra que dependia do
            # tempo real exato em que o limite era atingido).
            if (
                interval >= remaining
                or self.agent.world.now() >= DEMAND_GENERATION_END_MIN
            ):
                self.agent.log(
                    "Limite de geração de pedidos atingido. "
                    "Não serão criados mais pedidos."
                )
                self.kill()
                return

            # Escolhe aleatoriamente o tipo de bem
            resource = rng.choice(list(GOODS.keys()))

            # Obtém a prioridade e o prazo definidos na configuração
            priority = GOODS[resource]["priority"]
            deadline_min = GOODS[resource]["deadline_min"]

            # Sorteia a quantidade pretendida
            quantity = rng.randint(
                QTY_RANGE[0],
                QTY_RANGE[1]
            )

            # Cria um identificador único
            self.agent.request_counter += 1
            req_id = f"{self.agent.jid}-{self.agent.request_counter}"

            # Obtém o instante de criação
            created_at = self.agent.world.now()

            # Constrói o pedido
            payload = {
                "req_id": req_id,
                "resource": resource,
                "quantity": quantity,
                "priority": priority,
                "destination": self.agent.node,
                "attempt": 1
            }

            # Guarda o pedido e prepara o registo das respostas
            self.agent.pending_requests[req_id] = {
                "payload": payload,
                "created_at": created_at,
                "deadline_at": created_at + deadline_min,
                "responses": {},
                "expected_warehouses": set(
                    self.agent.directory["warehouses"].values()
                ),
                "responses_complete": False
            }
            self.agent.order_ledger[req_id] = {
                "root_req_id": req_id,
                "resource": resource,
                "destination": self.agent.node,
                "requested_quantity": quantity,
                "delivered_quantity": 0,
                "in_transit_quantity": 0,
                "lost_quantity": 0,
                "pending_quantity": quantity,
                "child_requests": [req_id],
                "delivery_ids": set(),
                "failure_ids": set(),
                "status": "open",
            }

            # Regista a criação do pedido
            self.agent.log(
                f"Novo pedido {req_id} | "
                f"{resource} | "
                f"{quantity} unidades | "
                f"prioridade {priority} | "
                f"destino {self.agent.node}"
            )

            self.agent.event(
                "resource_request_created",
                **payload,
                created_at=created_at,
                deadline_min=deadline_min,
                next_interval_min=round(interval, 2)
            )

            # Envia o pedido a todos os armazéns
            sent_to = []

            for warehouse_node, warehouse_jid in (
                self.agent.directory["warehouses"].items()
            ):

                try:
                    await self.agent.send_message(
                        self,
                        receiver=warehouse_jid,
                        performative="cfp",
                        message_type="resource_request",
                        payload=payload
                    )

                    sent_to.append(warehouse_node)

                    self.agent.event(
                        "resource_request_sent",
                        req_id=req_id,
                        warehouse=warehouse_node
                    )

                except Exception as e:
                    self.agent.log(
                        f"Erro ao enviar pedido {req_id} "
                        f"para o armazém {warehouse_node}: {e}"
                    )

                    self.agent.pending_requests[
                        req_id
                    ]["expected_warehouses"].discard(warehouse_jid)

            self.agent.log(
                f"Pedido {req_id} enviado para "
                f"{len(sent_to)} armazéns."
            )

            # Verifica se todos os armazéns esperados responderam
            await self.agent.check_responses_complete(req_id, self)

    class RescueDemandGenerator(CyclicBehaviour):
           """Gera pedidos de resgate ao longo da simulação."""
           async def run(self):
            """Cria um pedido de resgate com pessoas feridas e a sua gravidade.

            Overrides:
                CyclicBehaviour.run
            """

            # Espera pelo arranque do relógio (todos os agentes partem juntos)
            await self.agent.world.wait_for_clock()

            rng = self.agent.rescue_rng

            # Verifica o limite de geração de pedidos
            now = self.agent.world.now()
            remaining = DEMAND_GENERATION_END_MIN - now

            if remaining <= 0:
                self.agent.log(
                    "Limite de geração de pedidos de resgate atingido."
                )
                self.kill()
                return

            # Sorteia o intervalo até ao próximo pedido
            interval = rng.expovariate(1 / RESCUE_DEMAND_PERIOD_MIN)

            wait_interval = min(interval, remaining)

            await asyncio.sleep(
                self.agent.world.sim_to_real(wait_interval)
            )

            # Se o intervalo sorteado passava o limite, a espera foi cortada
            # e não se cria pedido (evita um pedido extra que dependia do
            # tempo real exato em que o limite era atingido).
            if (
                interval >= remaining
                or self.agent.world.now() >= DEMAND_GENERATION_END_MIN
            ):
                self.agent.log(
                    "Limite de geração de pedidos de resgate atingido."
                )
                self.kill()
                return

            # Sorteia o número de pessoas e a gravidade
            people = rng.randint(
                RESCUE_PEOPLE_RANGE[0],
                RESCUE_PEOPLE_RANGE[1]
            )

            # Seleciona a gravidade de acordo com o cenário experimental
            severities = getattr(
                self.agent.world,
                "rescue_severities",
                RESCUE_SEVERITIES
            )

            severity = rng.choice(severities)
            # Cria um identificador independente dos pedidos de recursos
            self.agent.rescue_counter += 1
            rescue_id = f"{self.agent.jid}-rescue-{self.agent.rescue_counter}"

            created_at = self.agent.world.now()

            # Regista o pedido de resgate
            rescue = {
                "rescue_id": rescue_id,
                "destination": self.agent.node,
                "severity": severity,
                "total_people": people,
                "waiting_people": people,
                "reserved_people": 0,
                "rescued_people": 0,
                "created_at": created_at,
                "deadline_min": RESCUE_DEADLINE_MIN[severity],
                "status": "waiting"
            }

            self.agent.rescue_requests[rescue_id] = rescue

            # Atualiza o total de pessoas à espera por gravidade
            self.agent.people_waiting[severity] += people

            self.agent.log(
                f"Novo pedido de resgate {rescue_id} | "
                f"{people} pessoas | "
                f"gravidade {severity} | "
                f"DP {self.agent.node}"
            )

            self.agent.event(
                "rescue_request_created",
                **rescue
            )

    class RescueCoordinationMonitor(CyclicBehaviour):
        """Distribui os pedidos de resgate pelas ambulâncias disponíveis."""

        async def run(self):
            """Fecha os cfp's expirados e abre novos para os resgates pendentes.

            Overrides:
                CyclicBehaviour.run
            """
            await self.agent.world.wait_for_clock()
            await self.agent.close_expired_rescue_cfps(self)
            await self.agent.dispatch_rescue_requests(self)
            await asyncio.sleep(self.agent.world.sim_to_real(1))


    async def setup(self):
        """Inicializa o estado do DP, regista os tratadores de mensagens e arranca os comportamentos.

        Overrides:
            BaseAgent.setup
        """

        # Inicializa os comportamentos comuns do BaseAgent
        await super().setup()

        # Inicializa os dados próprios do DP
        self.request_counter = 0
        # Mapa próprio: estado das estradas que lhe foram comunicadas
        self.known_roads = {}
        self.register_handler("road_report", self.handle_road_report)
        self.pending_requests = {}
        self.pending_reservations = {}
        self.pending_cancellations = {}
        self.pending_transport_requests = {}
        # Registo agregado por encomenda original: impede duplicações entre
        # pedidos parciais, tentativas e mensagens repetidas.
        self.order_ledger = {}
        self.processed_delivery_ids = set()
        self.processed_failure_ids = set()
        # Resultado terminal único por delivery_id: completed OU failed.
        # Evita que mensagens atrasadas contraditórias alterem o ledger.
        self.terminal_delivery_outcomes = {}

        # Dados dos pedidos de resgate
        self.rescue_counter = 0
        self.rescue_requests = {}

        self.people_waiting = {1: 0, 2: 0}

        # Coordenação dos resgates (Contract Net de cada DP com as ambulâncias).
        self.rescue_assignment_counter = 0
        # Missões adjudicadas (accept_proposal enviado) à espera de conclusão
        self.pending_rescue_assignments = {}
        # cfp's de resgate abertos, à espera das propostas das ambulâncias
        self.pending_rescue_cfps = {}
        # Disponibilidade das ambulâncias, conhecida só pelas mensagens
        # (ambulance_status_update e recusas "ambulance_busy")
        self.ambulance_availability = {}

        self.register_handler(
            "ambulance_status_update",
            self.handle_ambulance_status_update
        )
        self.register_handler(
            "rescue_assignment_response",
            self.handle_rescue_assignment_response
        )
        self.register_handler(
            "rescue_completed",
            self.handle_rescue_completed
        )

        # Regista o handler para receber respostas dos armazéns
        self.register_handler(
            "warehouse_response",
            self.handle_warehouse_response
        )

        # Regista o handler para receber respostas de reserva dos armazéns
        self.register_handler(
            "reservation_response",
            self.handle_reservation_response
        )

        # Regista o handler para confirmar a libertação das reservas
        self.register_handler(
            "cancellation_response",
            self.handle_cancellation_response
        )

        # Respostas dos transportes e confirmações das entregas
        self.register_handler(
            "transport_response",
            self.handle_transport_response
        )
        self.register_handler(
            "delivery_authorization_response",
            self.handle_delivery_authorization_response
        )
        self.register_handler(
            "delivery_completed",
            self.handle_delivery_completed
        )
        self.register_handler(
            "delivery_failed",
            self.handle_delivery_failed
        )
        self.register_handler(
            "delivery_status_response",
            self.handle_delivery_status_response
        )
        self.register_handler(
            "stock_reservation_keepalive_response",
            self.handle_keepalive_response
        )

        # Adiciona o comportamento de apresentação
        self.add_behaviour(self.Hello())

        # Monitoriza respostas de transporte e autorizações que excedem o prazo.
        self.add_behaviour(self.TransportCoordinationMonitor())

        # Geradores aleatórios próprios deste DP (procura de bens e resgates)
        self.demand_rng = self.make_rng("demand")
        self.rescue_rng = self.make_rng("rescue")

        # Ativa a geração automática de pedidos
        self.add_behaviour(self.DemandGenerator())

        # Ativa a geração e a coordenação dos pedidos de resgate
        self.add_behaviour(self.RescueDemandGenerator())
        self.add_behaviour(self.RescueCoordinationMonitor())

    # ------------------------------------------------------------------
    # Contract Net (iniciador) para os resgates:
    #   cfp às ambulâncias livres -> propose (ETA) / refuse
    #   -> accept_proposal à mais rápida, reject_proposal às outras
    #   -> inform / failure (rescue_completed)
    # Cada ambulância decide sozinha se está livre; não há memória partilhada.
    # ------------------------------------------------------------------

    async def dispatch_rescue_requests(self, behaviour):
        """Abre os cfp's de resgate (Contract Net com as ambulâncias).

        Junta pedidos do mesmo DP e da mesma
        gravidade na mesma ambulância até encher os lugares
        (AMBULANCE_CONFIG["capacity"]).

        Args:
            behaviour (Behaviour): Comportamento SPADE que está a tratar a mensagem e envia as
                respostas.
        """
        # Só convida as ambulâncias que, pelas mensagens recebidas, estão livres
        ambulances = sorted(
            jid for jid in self.directory.get("ambulances", {})
            if self.ambulance_availability.get(jid, "available") == "available"
        )
        if not ambulances:
            return

        now = self.world.now()
        capacity = AMBULANCE_CONFIG["capacity"]

        def can_open(rescue):
            """Diz se um resgate pode abrir um novo cfp.

            Args:
                rescue (dict): Pedido de resgate.

            Returns:
                bool: True se tem pessoas à espera e já passou o tempo de espera.
            """
            return (
                rescue.get("waiting_people", 0) > 0
                and now >= rescue.get("retry_after", 0)
                and not rescue.get("open_cfp")
            )

        # Prioridade: gravidade 2 primeiro; dentro da mesma gravidade, o
        # pedido mais antigo primeiro
        queue = sorted(
            self.rescue_requests.items(),
            key=lambda item: (-item[1]["severity"], item[1]["created_at"])
        )
        for rescue_id, rescue in queue:
            if not can_open(rescue):
                continue
            # Não abre mais cfp's do que ambulâncias livres
            if len(self.pending_rescue_cfps) >= len(ambulances):
                break

            # Lugares da ambulância: primeiro este pedido; se sobrarem lugares,
            # outros pedidos à espera com a mesma gravidade (todos os pedidos
            # de um DP são no mesmo local), pela mesma ordem de prioridade
            parts = [(rescue_id, min(capacity, rescue["waiting_people"]))]
            free = capacity - parts[0][1]
            for other_id, other in queue:
                if free <= 0:
                    break
                if other_id == rescue_id or other["severity"] != rescue["severity"]:
                    continue
                if not can_open(other):
                    continue
                take = min(free, other["waiting_people"])
                parts.append((other_id, take))
                free -= take

            people = sum(p for _, p in parts)
            self.rescue_assignment_counter += 1
            assignment_id = f"{rescue_id}-assignment-{self.rescue_assignment_counter}"
            attempt = rescue.get("attempt", 1)

            payload = {
                "rescue_id": rescue_id,
                "assignment_id": assignment_id,
                "attempt": attempt,
                "destination": rescue["destination"],
                "severity": rescue["severity"],
                "people": people,
                "hospital": self.world.hospital if rescue["severity"] == 2 else None,
                # Pedidos que esta missão junta (informativo)
                "grouped_rescues": [rid for rid, _ in parts],
            }

            for rid, p in parts:
                r = self.rescue_requests[rid]
                r["waiting_people"] -= p
                r["reserved_people"] += p
                r["open_cfp"] = assignment_id
            self.pending_rescue_cfps[assignment_id] = {
                "rescue_id": rescue_id,
                "parts": parts,
                "people": people,
                "attempt": attempt,
                "payload": payload,
                "expected": set(),
                "proposals": {},
                "refusals": {},
                "deadline": now + RESCUE_CFP_TIMEOUT_MIN,
            }
            cfp = self.pending_rescue_cfps[assignment_id]

            for ambulance_jid in ambulances:
                try:
                    await self.send_message(
                        behaviour,
                        receiver=ambulance_jid,
                        performative="cfp",
                        message_type="rescue_assignment",
                        payload=payload
                    )
                    cfp["expected"].add(ambulance_jid)
                except Exception as error:
                    self.log(
                        f"Não foi possível enviar o cfp {assignment_id} para "
                        f"{ambulance_jid}: {error}"
                    )

            self.event(
                "rescue_cfp_sent",
                rescue_id=rescue_id,
                assignment_id=assignment_id,
                destination=rescue["destination"],
                severity=rescue["severity"],
                people=people,
                grouped_rescues=len(parts),
                ambulances=len(cfp["expected"]),
            )

            if not cfp["expected"]:
                await self.close_rescue_cfp(assignment_id, behaviour)

    async def close_expired_rescue_cfps(self, behaviour):
        """Fecha os cfp's cujo prazo de resposta já passou.

        Args:
            behaviour (Behaviour): Comportamento SPADE que está a tratar a mensagem e envia as
                respostas.
        """
        now = self.world.now()
        for assignment_id, cfp in list(self.pending_rescue_cfps.items()):
            if now >= cfp["deadline"]:
                await self.close_rescue_cfp(assignment_id, behaviour)

    async def handle_rescue_assignment_response(self, message, behaviour):
        """Recebe propose (com ETA) ou refuse de uma ambulância.

        Args:
            message (dict): Mensagem recebida, já descodificada.
            behaviour (Behaviour): Comportamento SPADE que está a tratar a mensagem e envia as
                respostas.
        """
        payload = message["payload"]
        assignment_id = payload["assignment_id"]
        cfp = self.pending_rescue_cfps.get(assignment_id)

        ambulance_id = payload["ambulance_id"]
        if cfp is None:
            # Resposta depois de o cfp fechar: se era uma proposta, liberta
            # a ambulância com reject_proposal.
            if message["performative"] == "propose":
                await self.send_rescue_award(
                    behaviour, ambulance_id, payload, accepted=False
                )
            return

        if message["sender"] != ambulance_id or ambulance_id not in cfp["expected"]:
            self.log(f"Resposta de resgate ignorada: remetente inesperado em {assignment_id}.")
            return
        if ambulance_id in cfp["proposals"] or ambulance_id in cfp["refusals"]:
            return

        if message["performative"] == "propose":
            cfp["proposals"][ambulance_id] = payload["eta_min"]
        else:
            cfp["refusals"][ambulance_id] = payload["reason"]
            if payload["reason"] in {"ambulance_busy", "ambulance_committed"}:
                # A ambulância está ocupada ou reservada por outro DP.
                # Só volta a ser candidata quando anunciar disponibilidade.
                self.ambulance_availability[ambulance_id] = "occupied"
            elif payload["reason"] in {
                "ambulance_out_of_service",
                "ambulance_temporarily_unavailable",
                "no_route_to_rescue",
                "no_route_to_hospital",
                "insufficient_fuel_to_refuel",
                "no_fueling_station_after_mission",
            }:
                # Não voltar a enviar CFPs para uma ambulância que acabou de
                # declarar inviável a missão. A ambulância anunciará novamente
                # disponibilidade quando terminar o período temporário.
                self.ambulance_availability[ambulance_id] = "unavailable"
            self.event(
                "rescue_assignment_rejected",
                rescue_id=cfp["rescue_id"],
                assignment_id=assignment_id,
                ambulance_id=ambulance_id,
                reason=payload["reason"],
            )

        answered = len(cfp["proposals"]) + len(cfp["refusals"])
        if answered >= len(cfp["expected"]):
            await self.close_rescue_cfp(assignment_id, behaviour)

    async def handle_ambulance_status_update(self, message, behaviour):
        """Atualiza o que o DP sabe sobre a disponibilidade de uma ambulância.

        Args:
            message (dict): Mensagem recebida, já descodificada.
            behaviour (Behaviour): Comportamento SPADE que está a tratar a mensagem e envia as
                respostas.
        """
        payload = message["payload"]
        if message["sender"] != payload["ambulance_id"]:
            return
        self.ambulance_availability[payload["ambulance_id"]] = payload["status"]

    async def send_rescue_award(self, behaviour, ambulance_id, cfp_payload, accepted):
        """Envia a uma ambulância a decisão do cfp (accept_proposal ou reject_proposal).

        Args:
            behaviour (Behaviour): Comportamento SPADE que está a tratar a mensagem e envia as
                respostas.
            ambulance_id (str): Endereço da ambulância.
            cfp_payload (dict): Conteúdo do cfp de resgate.
            accepted (bool): Se a proposta foi aceite.
        """
        await self.send_message(
            behaviour,
            receiver=ambulance_id,
            performative="accept_proposal" if accepted else "reject_proposal",
            message_type="rescue_award",
            payload={
                "rescue_id": cfp_payload["rescue_id"],
                "assignment_id": cfp_payload["assignment_id"],
                "ambulance_id": ambulance_id,
                "attempt": cfp_payload["attempt"],
                "accepted": accepted,
                "severity": cfp_payload["severity"],
                "people": cfp_payload["people"],
                "destination": cfp_payload["destination"],
            },
        )

    async def close_rescue_cfp(self, assignment_id, behaviour):
        """Escolhe a ambulância com menor ETA ou devolve as pessoas à fila.

        Args:
            assignment_id (str): Identificador do cfp de resgate.
            behaviour (Behaviour): Comportamento SPADE que está a tratar a mensagem e envia as
                respostas.
        """
        cfp = self.pending_rescue_cfps.pop(assignment_id, None)
        if cfp is None:
            return
        parts = [
            (rid, p) for rid, p in cfp["parts"] if rid in self.rescue_requests
        ]
        if not parts:
            return
        for rid, _ in parts:
            self.rescue_requests[rid]["open_cfp"] = None
        now = self.world.now()
        payload = cfp["payload"]

        if cfp["proposals"]:
            winner = min(cfp["proposals"], key=lambda a: (cfp["proposals"][a], a))
            for ambulance_id in sorted(cfp["proposals"]):
                await self.send_rescue_award(
                    behaviour, ambulance_id, payload,
                    accepted=(ambulance_id == winner)
                )
            self.pending_rescue_assignments[assignment_id] = {
                "rescue_id": cfp["rescue_id"],
                "parts": parts,
                "ambulance_id": winner,
                "people": cfp["people"],
                "attempt": cfp["attempt"],
                "status": "accepted",
            }
            for rid, _ in parts:
                self.rescue_requests[rid]["no_route_rounds"] = 0
            self.log(
                f"{winner} escolhida para {assignment_id} | {cfp['people']} pessoas "
                f"de {len(parts)} pedido(s) | ETA {cfp['proposals'][winner]:.1f} min | "
                f"{len(cfp['proposals'])} propostas, {len(cfp['refusals'])} recusas"
            )
            self.event(
                "rescue_assignment_accepted",
                rescue_id=cfp["rescue_id"],
                assignment_id=assignment_id,
                ambulance_id=winner,
                people=cfp["people"],
                grouped_rescues=len(parts),
                eta_min=cfp["proposals"][winner],
                proposals=len(cfp["proposals"]),
                refusals=len(cfp["refusals"]),
            )
            return

        # Nenhuma proposta: as pessoas voltam à fila
        reasons = set(cfp["refusals"].values())
        missing = len(cfp["expected"]) - len(cfp["refusals"])
        busy = missing > 0 or bool(reasons & {"ambulance_busy", "ambulance_committed"})
        delay = RESCUE_RETRY_BUSY_MIN
        for rid, p in parts:
            rescue = self.rescue_requests[rid]
            rescue["reserved_people"] = max(0, rescue["reserved_people"] - p)
            rescue["waiting_people"] += p
            if busy:
                # Há ambulâncias ocupadas: volta a tentar no minuto seguinte
                rescue_delay = RESCUE_RETRY_BUSY_MIN
            else:
                # Todas acham a missão impossível (ex.: sem rota): espera cada
                # vez mais entre tentativas, para não inundar as ambulâncias.
                rescue["no_route_rounds"] = rescue.get("no_route_rounds", 0) + 1
                rescue_delay = min(
                    RESCUE_RETRY_IMPOSSIBLE_MIN * 2 ** (rescue["no_route_rounds"] - 1),
                    RESCUE_RETRY_MAX_MIN,
                )
            rescue["retry_after"] = now + rescue_delay
            delay = max(delay, rescue_delay)
        self.event(
            "rescue_cfp_failed",
            rescue_id=cfp["rescue_id"],
            assignment_id=assignment_id,
            reasons=sorted(reasons),
            missing_answers=missing,
            retry_in_min=delay,
        )

    async def handle_rescue_completed(self, message, behaviour):
        """Regista o fim de um resgate e atualiza as pessoas resgatadas.

        Args:
            message (dict): Mensagem recebida, já descodificada.
            behaviour (Behaviour): Comportamento SPADE que está a tratar a mensagem e envia as
                respostas.
        """
        payload = message["payload"]
        assignment_id = payload["assignment_id"]
        pending = self.pending_rescue_assignments.get(assignment_id)

        if pending is None:
            self.log(f"Conclusão de resgate ignorada: {assignment_id} desconhecida.")
            return

        ambulance_id = payload["ambulance_id"]
        if ambulance_id != pending["ambulance_id"] or message["sender"] != ambulance_id:
            self.log(f"Conclusão de resgate ignorada: remetente inesperado em {assignment_id}.")
            return

        self.pending_rescue_assignments.pop(assignment_id, None)
        parts = [
            (rid, p) for rid, p in pending["parts"] if rid in self.rescue_requests
        ]

        # A ambulância aceitou mas não conseguiu concluir (FIPA failure):
        # as pessoas voltam à fila (de cada pedido) para serem atribuídas de novo.
        if message["performative"] == "failure":
            for rid, p in parts:
                rescue = self.rescue_requests[rid]
                rescue["reserved_people"] = max(0, rescue["reserved_people"] - p)
                rescue["waiting_people"] += p
            self.log(
                f"{ambulance_id} não concluiu {assignment_id}: "
                f"{pending['people']} pessoas voltam à fila."
            )
            self.event(
                "rescue_mission_failed",
                rescue_id=pending["rescue_id"],
                assignment_id=assignment_id,
                ambulance_id=ambulance_id,
                people_returned=pending["people"],
            )
            return

        arrived_at = payload.get("arrived_at")
        for rid, people in parts:
            rescue = self.rescue_requests[rid]
            rescue["reserved_people"] = max(0, rescue["reserved_people"] - people)
            rescue["rescued_people"] += people
            self.people_waiting[rescue["severity"]] = max(
                0, self.people_waiting[rescue["severity"]] - people
            )

            if (
                rescue["rescued_people"] >= rescue["total_people"]
                and rescue["waiting_people"] == 0
                and rescue["reserved_people"] == 0
            ):
                rescue["status"] = "completed"
                rescue["completed_at"] = self.world.now()
            else:
                rescue["status"] = "in_progress"

            self.log(
                f"Resgate {rid} atualizado: "
                f"{rescue['rescued_people']}/{rescue['total_people']} pessoas "
                f"resgatadas."
            )
            # Prazo: a ambulância tinha de chegar ao local até created_at + deadline
            response_min = (
                arrived_at - rescue["created_at"] if arrived_at is not None else None
            )
            on_time = (
                response_min is not None and response_min <= rescue["deadline_min"]
            )
            self.event(
                "rescue_people_accounted",
                rescue_id=rid,
                assignment_id=assignment_id,
                ambulance_id=ambulance_id,
                people=people,
                severity=rescue["severity"],
                rescued_people=rescue["rescued_people"],
                total_people=rescue["total_people"],
                result=payload["result"],
                rescue_status=rescue["status"],
                response_min=(round(response_min, 2) if response_min is not None else None),
                deadline_min=rescue["deadline_min"],
                on_time=on_time,
            )

    # Processa as respostas recebidas dos armazéns
    async def handle_warehouse_response(self, message, behaviour):
        """Guarda a resposta de um armazém ao pedido de recursos.

        Args:
            message (dict): Mensagem recebida, já descodificada.
            behaviour (Behaviour): Comportamento SPADE que está a tratar a mensagem e envia as
                respostas.
        """

        payload = message["payload"]

        req_id = payload["req_id"]
        attempt = payload["attempt"]
        sender = message["sender"]

        # Verifica se o pedido ainda está pendente
        request = self.pending_requests.get(req_id)

        if request is None:
            self.log(
                f"Resposta ignorada: pedido {req_id} não encontrado."
            )
            return

        # Verifica se a resposta corresponde à tentativa atual
        if attempt != request["payload"]["attempt"]:
            self.log(
                f"Resposta ignorada para {req_id}: tentativa incorreta."
            )
            return

        # Verifica se o remetente é um dos armazéns esperados
        if sender not in request["expected_warehouses"]:
            self.log(
                f"Resposta ignorada de um armazém não esperado: {sender}"
            )
            return

        # Evita registar duas vezes a resposta do mesmo armazém
        if sender in request["responses"]:
            self.log(
                f"Resposta duplicada ignorada de {sender} "
                f"para o pedido {req_id}."
            )
            return

        # Identifica o nó do armazém através do seu JID
        warehouse_node = next(
            (
                node
                for node, jid in self.directory["warehouses"].items()
                if jid == sender
            ),
            None
        )

        # Guarda a resposta recebida
        request["responses"][sender] = {
            **payload, "performative": message["performative"]
        }

        self.log(
            f"Resposta do armazém {warehouse_node} "
            f"ao pedido {req_id}: "
            f"{payload['status']} | "
            f"{payload['accepted_quantity']} unidades"
        )

        # Regista o acontecimento
        self.event(
            "warehouse_response_received",
            req_id=req_id,
            warehouse=warehouse_node,
            status=payload["status"],
            accepted_quantity=payload["accepted_quantity"],
            reason=payload["reason"]
        )

        # Verifica se já chegaram todas as respostas
        await self.check_responses_complete(req_id, behaviour)

    # Seleciona os armazéns pela proximidade e distribui a quantidade necessária
    async def select_warehouses(self, req_id, behaviour):
        """Escolhe os armazéns que vão fornecer o pedido e reserva-lhes o stock.

        Args:
            req_id (str): Identificador do pedido de bens.
            behaviour (Behaviour): Comportamento SPADE que está a tratar a mensagem e envia as
                respostas.
        """

        request = self.pending_requests.get(req_id)

        if request is None:
            return

        payload = request["payload"]
        destination = payload["destination"]
        required_quantity = payload["quantity"]

        # Reúne os armazéns que têm stock disponível
        candidates = []

        for sender, response in request["responses"].items():

            accepted_quantity = response["accepted_quantity"]

            # Ignora armazéns sem stock disponível
            if accepted_quantity <= 0:
                continue

            # Identifica o nó do armazém através do JID
            warehouse_node = next(
                (
                    node
                    for node, jid in self.directory["warehouses"].items()
                    if jid == sender
                ),
                None
            )

            if warehouse_node is None:
                continue

            # Calcula a distância pela rede de estradas que o DP conhece
            # (relatórios recebidos); as estradas sem notícias contam como abertas
            path, distance = self.world.shortest_path(
                destination,
                warehouse_node,
                edges=self.known_open_edges()
            )

            # Ignora armazéns sem caminho disponível
            if path is None:
                continue

            candidates.append({
                "node": warehouse_node,
                "jid": sender,
                "available_quantity": accepted_quantity,
                "distance": distance
            })

        # Ordena os armazéns do mais próximo para o mais distante
        candidates.sort(
            key=lambda warehouse: (
                warehouse["distance"],
                warehouse["node"]
            )
        )

        # Escolhe os armazéns: entre as combinações que têm stock para o
        # pedido todo, a de percurso mais curto (passar por esses armazéns e
        # acabar no DP), pelo mapa que o DP conhece; em empate, menos armazéns.
        best = self.best_warehouse_combination(
            candidates, required_quantity, destination
        )
        if best is not None:
            candidates = best

        # Distribui a quantidade necessária pelos armazéns
        remaining_quantity = required_quantity
        allocations = {}

        for warehouse in candidates:

            if remaining_quantity <= 0:
                break

            # Não atribui mais do que o armazém consegue disponibilizar
            quantity = min(
                warehouse["available_quantity"],
                remaining_quantity
            )

            allocations[warehouse["node"]] = quantity
            remaining_quantity -= quantity

        # Guarda o resultado da seleção
        request["allocations"] = allocations
        request["selection_complete"] = True

        allocated_quantity = sum(allocations.values())

        # Regista o resultado
        self.log(
            f"Seleção de armazéns para {req_id}: "
            f"{allocated_quantity}/{required_quantity} unidades."
        )

        for warehouse_node, quantity in allocations.items():

            warehouse_info = next(
                item for item in candidates
                if item["node"] == warehouse_node
            )

            self.log(
                f"  Armazém {warehouse_node}: "
                f"{quantity} unidades | "
                f"distância: {warehouse_info['distance']:.2f} km"
            )

        if remaining_quantity > 0:
            self.log(
                f"Stock insuficiente para {req_id}: "
                f"faltam {remaining_quantity} unidades."
            )
        else:
            self.log(
                f"Quantidade total do pedido {req_id} "
                f"distribuída com sucesso."
            )

        self.event(
            "warehouse_selection_completed",
            req_id=req_id,
            required_quantity=required_quantity,
            allocated_quantity=allocated_quantity,
            remaining_quantity=remaining_quantity,
            allocations=allocations
        )

        # Stock insuficiente em todos os armazéns. Com entregas parciais, o DP
        # pede o que existe e o resto fica em falta; sem elas, o pedido falha.
        if remaining_quantity > 0:
            if (
                allocated_quantity > 0
                and getattr(self.world, "partial_deliveries_enabled", False)
            ):
                request["payload"]["quantity"] = allocated_quantity
                ledger = self.order_ledger.get(request.get("root_req_id", req_id))
                if ledger is not None:
                    ledger["shortage_quantity"] = (
                        ledger.get("shortage_quantity", 0) + remaining_quantity
                    )
                self.log(
                    f"Stock insuficiente para {req_id}: vai ser entregue o que "
                    f"existe ({allocated_quantity} de {required_quantity})."
                )
                self.event(
                    "stock_shortage_partial",
                    req_id=req_id,
                    requested_quantity=required_quantity,
                    available_quantity=allocated_quantity,
                    missing_quantity=remaining_quantity,
                )
            else:
                request["reservation_status"] = "insufficient_stock"
                self.log(
                    f"Pedido {req_id} sem resposta: nenhum armazém tem stock "
                    f"suficiente (faltam {remaining_quantity} unidades)."
                )
                self.event(
                    "stock_reservation_not_started",
                    req_id=req_id,
                    reason="insufficient_stock",
                    missing_quantity=remaining_quantity
                )
                return

        # Converte as alocações (nó -> quantidade) para (JID -> quantidade)
        allocations_by_jid = {}

        for warehouse_node, quantity in allocations.items():
            warehouse_info = next(
                item for item in candidates
                if item["node"] == warehouse_node
            )
            allocations_by_jid[warehouse_info["jid"]] = quantity

        # Guarda também a distribuição por JID para cancelamentos posteriores.
        request["allocations_by_jid"] = dict(allocations_by_jid)

        # Regista as respostas de reserva que ainda esperamos
        self.pending_reservations[req_id] = {
            "attempt": payload["attempt"],
            "expected_warehouses": set(allocations_by_jid.keys()),
            "responses": {},
            "allocations": allocations_by_jid
        }

        request["reservation_status"] = "pending"

        # Pede a cada armazém selecionado que reserve a quantidade atribuída
        for warehouse_jid, quantity in allocations_by_jid.items():
            reservation_payload = {
                "req_id": req_id,
                "attempt": payload["attempt"],
                "resource": payload["resource"],
                "quantity": quantity,
                "destination": destination
            }

            try:
                await self.send_message(
                    behaviour,
                    receiver=warehouse_jid,
                    performative="accept_proposal",
                    message_type="stock_reservation",
                    payload=reservation_payload
                )

                self.event(
                    "stock_reservation_sent",
                    req_id=req_id,
                    warehouse=warehouse_jid,
                    quantity=quantity
                )

            except Exception as e:
                self.log(
                    f"Erro ao solicitar reserva a {warehouse_jid}: {e}"
                )
                self.pending_reservations[req_id]["responses"][
                    warehouse_jid
                ] = {
                    "status": "rejected",
                    "reserved_quantity": 0,
                    "reason": str(e)
                }

        await self.check_reservations_complete(req_id, behaviour)

    # Processa as respostas dos armazéns aos pedidos de reserva
    async def handle_reservation_response(self, message, behaviour):
        """Guarda a resposta de um armazém à reserva de stock.

        Args:
            message (dict): Mensagem recebida, já descodificada.
            behaviour (Behaviour): Comportamento SPADE que está a tratar a mensagem e envia as
                respostas.
        """
        payload = message["payload"]
        req_id = payload["req_id"]
        attempt = payload["attempt"]
        sender = message["sender"]

        reservation = self.pending_reservations.get(req_id)
        if reservation is None:
            self.log(
                f"Resposta de reserva ignorada: pedido {req_id} não encontrado."
            )
            return

        if attempt != reservation["attempt"]:
            self.log(
                f"Resposta de reserva ignorada para {req_id}: tentativa incorreta."
            )
            return

        if sender not in reservation["expected_warehouses"]:
            self.log(
                f"Resposta de reserva ignorada de armazém não esperado: {sender}"
            )
            return

        if sender in reservation["responses"]:
            self.log(
                f"Resposta de reserva duplicada ignorada de {sender} para {req_id}."
            )
            return

        reservation["responses"][sender] = {
            **payload, "performative": message["performative"]
        }

        self.log(
            f"Resposta de reserva de {sender} para {req_id}: "
            f"{payload['status']} | {payload['reserved_quantity']} unidades."
        )

        self.event(
            "reservation_response_received",
            req_id=req_id,
            warehouse=sender,
            status=payload["status"],
            reserved_quantity=payload["reserved_quantity"],
            reason=payload["reason"]
        )

        await self.check_reservations_complete(req_id, behaviour)

    # Verifica se todos os armazéns selecionados responderam à reserva
    async def check_reservations_complete(self, req_id, behaviour):
        """Quando todos os armazéns responderam, passa à escolha do transporte.

        Args:
            req_id (str): Identificador do pedido de bens.
            behaviour (Behaviour): Comportamento SPADE que está a tratar a mensagem e envia as
                respostas.
        """
        reservation = self.pending_reservations.get(req_id)
        request = self.pending_requests.get(req_id)

        if reservation is None or request is None:
            return

        if reservation.get("responses_complete"):
            return

        expected = reservation["expected_warehouses"]
        received = reservation["responses"]

        if not expected.issubset(received.keys()):
            return

        reservation["responses_complete"] = True

        all_reserved = all(
            response["performative"] == "inform"
            and response["reserved_quantity"] == reservation["allocations"][warehouse_jid]
            for warehouse_jid, response in received.items()
        )

        if all_reserved:
            request["reservation_status"] = "confirmed"
            self.log(f"Todas as reservas foram confirmadas para {req_id}.")
            self.event(
                "stock_reservations_complete",
                req_id=req_id,
                status="confirmed",
                reserved_quantity=sum(
                    response["reserved_quantity"]
                    for response in received.values()
                )
            )

            # Com o stock garantido, procura agora um transporte
            await self.request_transport(req_id, behaviour)
            return

        # Se uma reserva falhar, cancela as reservas que já foram efetuadas.
        # Primeiro prepara o conjunto de armazéns dos quais esperamos confirmação.
        request["reservation_status"] = "cancelling"

        confirmed_warehouses = {
            warehouse_jid
            for warehouse_jid, response in received.items()
            if (
                response["performative"] == "inform"
                and response["reserved_quantity"]
                == reservation["allocations"][warehouse_jid]
            )
        }

        self.pending_cancellations[req_id] = {
            "attempt": reservation["attempt"],
            "expected_warehouses": set(confirmed_warehouses),
            "responses": {},
            "retry_after_cancel": False
        }

        self.log(
            f"Nem todas as reservas foram confirmadas para {req_id}. "
            f"A cancelar {len(confirmed_warehouses)} reservas confirmadas."
        )
        self.event(
            "stock_reservations_complete",
            req_id=req_id,
            status="rejected",
            reason="one_or_more_reservations_failed"
        )

        self.event(
            "stock_cancellation_started",
            req_id=req_id,
            expected_cancellations=len(confirmed_warehouses)
        )

        # Se nenhum armazém chegou a reservar, o cancelamento fica concluído.
        if not confirmed_warehouses:
            request["reservation_status"] = "cancelled"
            self.event(
                "stock_cancellation_complete",
                req_id=req_id,
                status="completed",
                acknowledged_count=0
            )
            return

        cancellation_payload = {
            "req_id": req_id,
            "attempt": reservation["attempt"],
            "reason": "reservation_failed"
        }

        for warehouse_jid in confirmed_warehouses:
            try:
                await self.send_message(
                    behaviour,
                    receiver=warehouse_jid,
                    performative="cancel",
                    message_type="cancellation",
                    payload=cancellation_payload
                )
                self.event(
                    "stock_cancellation_sent",
                    req_id=req_id,
                    warehouse=warehouse_jid
                )
            except Exception as e:
                self.log(
                    f"Erro ao enviar cancelamento para {warehouse_jid}: {e}"
                )
                self.pending_cancellations[req_id]["responses"][
                    warehouse_jid
                ] = {
                    "status": "send_failed",
                    "reason": str(e)
                }

        await self.check_cancellations_complete(req_id, behaviour)

    # Recebe a confirmação de que um armazém libertou a reserva
    async def handle_cancellation_response(self, message, behaviour):
        """Guarda a resposta de um armazém ao cancelamento de uma reserva.

        Args:
            message (dict): Mensagem recebida, já descodificada.
            behaviour (Behaviour): Comportamento SPADE que está a tratar a mensagem e envia as
                respostas.
        """
        payload = message["payload"]
        req_id = payload["req_id"]
        attempt = payload["attempt"]
        sender = message["sender"]

        cancellation = self.pending_cancellations.get(req_id)
        if cancellation is None:
            self.log(
                f"Confirmação de cancelamento ignorada: pedido {req_id} não encontrado."
            )
            return

        if attempt != cancellation["attempt"]:
            self.log(
                f"Confirmação de cancelamento ignorada para {req_id}: tentativa incorreta."
            )
            return

        if sender not in cancellation["expected_warehouses"]:
            self.log(
                f"Confirmação de cancelamento ignorada de armazém não esperado: {sender}"
            )
            return

        if sender in cancellation["responses"]:
            self.log(
                f"Confirmação de cancelamento duplicada ignorada de {sender} para {req_id}."
            )
            return

        cancellation["responses"][sender] = payload

        self.log(
            f"Confirmação de cancelamento de {sender} para {req_id}: "
            f"{payload['status']}."
        )

        self.event(
            "cancellation_response_received",
            req_id=req_id,
            warehouse=sender,
            status=payload["status"],
            reason=payload["reason"]
        )

        await self.check_cancellations_complete(req_id, behaviour)
        
    # Só considera o cancelamento concluído quando todos os armazéns responderem
    async def check_cancellations_complete(self, req_id, behaviour):
        """Quando todos os armazéns responderam ao cancelamento, regista o resultado e avança.

        Args:
            req_id (str): Identificador do pedido de bens.
            behaviour (Behaviour): Comportamento SPADE que está a tratar a mensagem e envia as
                respostas.
        """
        cancellation = self.pending_cancellations.get(req_id)
        request = self.pending_requests.get(req_id)

        if cancellation is None or request is None:
            return

        if cancellation.get("completed"):
            return

        expected = cancellation["expected_warehouses"]
        received = cancellation["responses"]

        if not expected.issubset(received.keys()):
            return

        cancellation["completed"] = True

        successful = all(
            response["status"] in {"cancelled", "already_released"}
            for response in received.values()
        )

        if successful:
            request["reservation_status"] = "cancelled"

            self.log(
                f"Cancelamento concluído para {req_id}: "
                "todas as reservas foram libertadas."
            )

            self.event(
                "stock_cancellation_complete",
                req_id=req_id,
                status="completed",
                acknowledged_count=len(received)
            )

            # Só agenda nova tentativa se o cancelamento tiver sido
            # iniciado após uma falha na seleção de transporte.
            if cancellation.get("retry_after_cancel", False):
                self.schedule_transport_selection_retry(req_id)

        else:
            request["reservation_status"] = "cancellation_error"
            request["transport_status"] = "cancellation_error"

            self.log(
                f"Cancelamento incompleto para {req_id}: "
                "pelo menos um armazém não confirmou a libertação."
            )

            self.event(
                "stock_cancellation_complete",
                req_id=req_id,
                status="incomplete",
                acknowledged_count=len(received)
            )
    # Solicita um transporte para recolher o stock reservado e entregá-lo no DP
    async def request_transport(self, req_id, behaviour):
        """Envia o cfp de transporte aos camiões e drones.

        Args:
            req_id (str): Identificador do pedido de bens.
            behaviour (Behaviour): Comportamento SPADE que está a tratar a mensagem e envia as
                respostas.
        """

        request = self.pending_requests.get(req_id)
        if request is None:
            return

        payload = request["payload"]
        allocations = request.get("allocations", {})
        origins = list(allocations.keys())
        source_quantities = dict(allocations)

        if not origins or sum(source_quantities.values()) != payload["quantity"]:
            self.log(
                f"Não foi possível preparar o transporte de {req_id}: "
                "as quantidades reservadas não correspondem ao pedido."
            )
            request["reservation_status"] = "transport_error"
            return

        # O diretório guarda os JIDs como chaves nos dicionários de transportes
        transport_jids = set(self.directory.get("trucks", {}).keys())
        transport_jids.update(self.directory.get("drones", {}).keys())

        self.pending_transport_requests[req_id] = {
            "attempt": payload["attempt"],
            "expected_transports": set(transport_jids),
            "responses": {},
            "origins": origins,
            "source_quantities": source_quantities,
            "phase": "collecting_responses",
            "response_deadline": (
                self.world.now() + TRANSPORT_RESPONSE_TIMEOUT_MIN
            ),
            "authorization_retries": 0,
        }
        request["transport_status"] = "pending"

        transport_payload = {
            "req_id": req_id,
            "attempt": payload["attempt"],
            "resource": payload["resource"],
            "quantity": payload["quantity"],
            "origins": origins,
            "destination": payload["destination"],
        }

        self.log(
            f"A solicitar transporte para {req_id} | "
            f"{payload['quantity']} unidades | {len(origins)} armazém(ns)."
        )
        self.event(
            "transport_request_started",
            req_id=req_id,
            requested_quantity=payload["quantity"],
            transport_count=len(transport_jids),
            origins=origins,
            destination=payload["destination"],
        )

        for transport_jid in list(transport_jids):
            try:
                await self.send_message(
                    behaviour,
                    receiver=transport_jid,
                    performative="cfp",
                    message_type="transport_request",
                    payload=transport_payload,
                )
                self.event(
                    "transport_request_sent",
                    req_id=req_id,
                    transport_id=transport_jid,
                )
            except Exception as e:
                self.log(
                    f"Erro ao solicitar transporte a {transport_jid}: {e}"
                )
                self.pending_transport_requests[req_id]["expected_transports"].discard(
                    transport_jid
                )

        await self.check_transport_responses_complete(req_id, behaviour)

    # Recebe e regista a resposta de um camião ou drone
    async def handle_transport_response(self, message, behaviour):
        """Guarda a proposta (ou recusa) de um transporte.

        Args:
            message (dict): Mensagem recebida, já descodificada.
            behaviour (Behaviour): Comportamento SPADE que está a tratar a mensagem e envia as
                respostas.
        """

        payload = message["payload"]
        req_id = payload["req_id"]
        sender = message["sender"]
        pending = self.pending_transport_requests.get(req_id)

        if pending is None:
            self.log(f"Resposta de transporte ignorada para {req_id}: pedido não pendente.")
            return

        if payload["attempt"] != pending["attempt"]:
            self.log(f"Resposta de transporte ignorada para {req_id}: tentativa incorreta.")
            return

        if sender not in pending["expected_transports"]:
            self.log(f"Resposta de transporte ignorada de agente não esperado: {sender}")
            return

        if payload["transport_id"] != sender:
            self.log("Resposta de transporte ignorada: transport_id não corresponde ao remetente.")
            return

        if sender in pending["responses"]:
            self.log(f"Resposta duplicada de transporte ignorada para {req_id}: {sender}")
            return

        pending["responses"][sender] = {
            **payload, "performative": message["performative"]
        }
        self.log(
            f"Resposta do transporte {sender} para {req_id}: "
            f"{payload['status']} | {payload['accepted_quantity']} unidades."
        )
        self.event(
            "transport_response_received",
            req_id=req_id,
            transport_id=sender,
            status=payload["status"],
            accepted_quantity=payload["accepted_quantity"],
            reason=payload["reason"],
        )
        
        # Se a recolha já terminou, esta resposta chegou fora do prazo.
        # Caso tenha reservado capacidade, libertamo-la imediatamente.
        if pending.get("phase") != "collecting_responses":
            if payload["accepted_quantity"] > 0:
                self.log(
                    f"Resposta tardia de {sender} para {req_id}: "
                    "a cancelar a reserva provisória."
                )
                await self.cancel_transport_reservation(
                    req_id, sender, pending["attempt"], behaviour,
                    "late_transport_response"
                )
            else:
                self.log(
                    f"Resposta tardia sem reserva de {sender} para {req_id}."
                )
            return

        await self.check_transport_responses_complete(req_id, behaviour)
        
    # Só decide quando todos os transportes contactados responderam.
    async def check_transport_responses_complete(self, req_id, behaviour, force=False):
        """Quando os transportes responderam (ou o prazo acabou), ordena as propostas.

        Args:
            req_id (str): Identificador do pedido de bens.
            behaviour (Behaviour): Comportamento SPADE que está a tratar a mensagem e envia as
                respostas.
            force (bool): Se deve decidir já, mesmo sem todas as respostas.
        """
        pending = self.pending_transport_requests.get(req_id)
        request = self.pending_requests.get(req_id)
        if pending is None or request is None:
            return

        if pending.get("phase") != "collecting_responses":
            return

        
        if (
            not force
            and not pending["expected_transports"].issubset(
                pending["responses"].keys()
            )
        ):
            return


        quantity = request["payload"]["quantity"]

        candidates = [
            (transport_id, response)
            for transport_id, response in pending["responses"].items()
            if response["performative"] == "propose"
            and response["accepted_quantity"] == quantity
        ]

        # Ordena as propostas pelo ETA que cada transporte indicou (calculado
        # por ele, com a sua posição e o seu mapa). Pedidos não médicos
        # preferem camiões, para deixar os drones livres para os médicos.
        priority = request["payload"].get("priority", 3)
        drones = self.directory.get("drones", {})

        def selection_key(candidate):
            """Chave de ordenação das propostas de transporte.

            Args:
                candidate (tuple[str, dict]): Transporte e a sua proposta.

            Returns:
                tuple: Tempo estimado de chegada (os camiões à frente dos drones, em caso de
                    empate).
            """
            transport_id, response = candidate
            eta = response.get("eta_min")
            if eta is None:
                eta = float("inf")
            if priority == 1 or not RESERVE_DRONES_FOR_MEDICAL:
                return (eta,)
            return (transport_id in drones, eta)

        candidates.sort(key=selection_key)

        # Entregas parciais (cenários 2 e 3): se nenhum transporte leva tudo, aceita
        # o que leva mais unidades (em empate, o de menor ETA); o resto é
        # pedido de novo quando esta entrega for autorizada.
        if not candidates and getattr(self.world, "partial_deliveries_enabled", False):
            n_origins = len(pending["origins"])
            partial = [
                (transport_id, response)
                for transport_id, response in pending["responses"].items()
                if response["performative"] == "propose"
                and n_origins <= response["accepted_quantity"] < quantity
            ]
            partial.sort(key=lambda c: (-c[1]["accepted_quantity"],) + selection_key(c))
            candidates = partial
            if candidates:
                self.event(
                    "partial_delivery_candidates",
                    req_id=req_id,
                    quantity=quantity,
                    best_quantity=candidates[0][1]["accepted_quantity"],
                )

        pending["candidates"] = candidates
        pending["tried_transports"] = set()
        pending["phase"] = "authorizing"

        if not candidates:
            await self.finish_transport_selection_failure(
                req_id, behaviour, "no_transport_accepted_full_quantity"
            )
            return

        await self.try_next_transport(req_id, behaviour)

    async def try_next_transport(self, req_id, behaviour):
        """Tenta autorizar os candidatos por ordem de proximidade.

        Args:
            req_id (str): Identificador do pedido de bens.
            behaviour (Behaviour): Comportamento SPADE que está a tratar a mensagem e envia as
                respostas.
        """
        pending = self.pending_transport_requests.get(req_id)
        request = self.pending_requests.get(req_id)
        if pending is None or request is None:
            return

        for transport_id, response in pending.get("candidates", []):
            if transport_id in pending["tried_transports"]:
                continue

            pending["tried_transports"].add(transport_id)
            quantity = request["payload"]["quantity"]
            source_quantities = pending["source_quantities"]
            accepted = response["accepted_quantity"]
            if accepted < quantity:
                # Entrega parcial: reparte a quantidade pelos armazéns
                source_quantities = self.split_partial_sources(
                    pending["origins"], pending["source_quantities"], accepted
                )
                if source_quantities is None:
                    continue
                quantity = accepted
            pending["authorized_quantity"] = quantity
            pending["authorized_sources"] = source_quantities
            delivery_id = f"{req_id}:{pending['attempt']}:{uuid.uuid4().hex}"
            authorization = {
                "req_id": req_id,
                "delivery_id": delivery_id,
                "transport_id": transport_id,
                "attempt": pending["attempt"],
                "resource": request["payload"]["resource"],
                "quantity": quantity,
                "origins": pending["origins"],
                "source_quantities": source_quantities,
                "destination": request["payload"]["destination"],
            }

            # Regista o transporte esperado antes de enviar, para não perder
            # uma resposta que chegue imediatamente.
            pending["authorization_transport"] = transport_id
            pending["delivery_id"] = delivery_id
            pending["authorization_status"] = "pending"
            pending["authorization_deadline"] = (
                self.world.now() + AUTHORIZATION_RESPONSE_TIMEOUT_MIN
            )
            pending["authorization_retries"] = 0
            pending["last_authorization_payload"] = authorization
            request["transport_status"] = "authorizing"

            try:
                await self.send_message(
                    behaviour,
                    receiver=transport_id,
                    performative="accept_proposal",
                    message_type="delivery_authorization",
                    payload=authorization,
                )
            except Exception as e:
                self.log(
                    f"Erro ao autorizar {transport_id} para {req_id}: {e}"
                )
                pending["authorization_status"] = "rejected"
                await self.cancel_transport_reservation(
                    req_id, transport_id, pending["attempt"], behaviour,
                    "delivery_authorization_send_failed",
                    performative="cancel"
                )
                continue

            self.event(
                "delivery_authorization_sent",
                req_id=req_id,
                transport_id=transport_id,
                quantity=quantity,
            )
            return

        await self.finish_transport_selection_failure(
            req_id, behaviour, "all_transport_authorizations_rejected"
        )

    async def handle_authorization_timeout(self, req_id, behaviour):
        """Trata a falta de resposta do transporte à autorização.

        Args:
            req_id (str): Identificador do pedido de bens.
            behaviour (Behaviour): Comportamento SPADE que está a tratar a mensagem e envia as
                respostas.
        """
        pending = self.pending_transport_requests.get(req_id)
        request = self.pending_requests.get(req_id)
        if pending is None or request is None:
            return
        if pending.get("authorization_status") != "pending":
            return

        transport_id = pending.get("authorization_transport")

        # Reenvia uma vez a mesma autorização. O transporte trata pedidos
        # repetidos de forma idempotente e devolve novamente a confirmação.
        if pending.get("authorization_retries", 0) < AUTHORIZATION_MAX_RETRIES:
            pending["authorization_retries"] += 1
            pending["authorization_deadline"] = (
                self.world.now() + AUTHORIZATION_RESPONSE_TIMEOUT_MIN
            )
            try:
                await self.send_message(
                    behaviour,
                    receiver=transport_id,
                    performative="accept_proposal",
                    message_type="delivery_authorization",
                    payload=pending["last_authorization_payload"],
                )
                self.log(
                    f"Sem confirmação de {transport_id} para {req_id}; "
                    "reenviada a autorização."
                )
                self.event(
                    "delivery_authorization_resent",
                    req_id=req_id,
                    transport_id=transport_id,
                    retry=pending["authorization_retries"],
                )
                return
            except Exception as e:
                self.log(
                    f"Falha ao reenviar autorização de {req_id} "
                    f"para {transport_id}: {e}"
                )

        # Não atribui o pedido a outro transporte: a primeira autorização
        # pode ter sido recebida e a entrega já estar em curso.
        pending["authorization_status"] = "timeout"
        pending["phase"] = "authorization_reconciliation"
        pending["authorization_resolution_deadline"] = self.world.now() + HOLD_TIMEOUT_MIN
        pending["status_query_retries"] = 0
        request["transport_status"] = "authorization_timeout"
        request["transport_id"] = transport_id
        request["delivery_status"] = "awaiting_confirmation"
        self.log(
            f"Sem confirmação final do transporte {transport_id} para {req_id}. "
            f"A aguardar {HOLD_TIMEOUT_MIN} min (HOLD_TIMEOUT) antes de reconciliar "
            "o estado; não será atribuída outra entrega entretanto."
        )
        self.event(
            "delivery_authorization_timeout",
            req_id=req_id,
            transport_id=transport_id,
            status="awaiting_reconciliation",
            reconciliation_at=pending["authorization_resolution_deadline"],
        )

    async def handle_delivery_authorization_response(self, message, behaviour):
        """Guarda a resposta do transporte à autorização de entrega.

        Args:
            message (dict): Mensagem recebida, já descodificada.
            behaviour (Behaviour): Comportamento SPADE que está a tratar a mensagem e envia as
                respostas.
        """
        payload = message["payload"]
        req_id = payload["req_id"]
        sender = message["sender"]

        pending = self.pending_transport_requests.get(req_id)
        request = self.pending_requests.get(req_id)

        if pending is None or request is None:
            self.log(f"Resposta de autorização ignorada para {req_id}: pedido desconhecido.")
            return

        if payload["attempt"] != pending["attempt"]:
            self.log(f"Resposta de autorização ignorada para {req_id}: tentativa incorreta.")
            return

        if (
            sender != pending.get("authorization_transport")
            or payload["transport_id"] != sender
        ):
            self.log(f"Resposta de autorização ignorada para {req_id}: transporte inesperado.")
            return

        if pending.get("authorization_status") != "pending":
            self.log(f"Resposta de autorização duplicada/atrasada ignorada para {req_id}.")
            return

        pending["authorization_status"] = payload["status"]
        self.event(
            "delivery_authorization_response_received",
            req_id=req_id,
            transport_id=sender,
            status=payload["status"],
            reason=payload["reason"],
        )

        if message["performative"] == "inform":
            request["transport_status"] = "authorized"
            request["delivery_status"] = "in_progress"
            pending["phase"] = "in_progress"
            eta = next((
                response.get("eta_min") for tid, response in pending["responses"].items()
                if tid == sender and response.get("eta_min") is not None
            ), 0)
            pending["delivery_deadline"] = (
                self.world.now() + float(eta or 0) + DELIVERY_TIMEOUT_MARGIN_MIN
            )
            pending["status_query_retries"] = 0
            await self.record_authorized_delivery(req_id, sender, behaviour)

            # Só agora libertamos as reservas dos restantes transportes.
            for transport_id, response in pending["responses"].items():
                if (
                    transport_id != sender
                    and response["accepted_quantity"] > 0
                ):
                    await self.cancel_transport_reservation(
                        req_id, transport_id, pending["attempt"], behaviour,
                        "another_transport_authorized"
                    )

            self.log(f"Transporte {sender} confirmou a autorização de {req_id}.")
            self.event("transport_selected", req_id=req_id, transport_id=sender)
            return

        self.log(
            f"Transporte {sender} rejeitou a autorização de {req_id}: "
            f"{payload['reason']}"
        )
        await self.cancel_transport_reservation(
            req_id, sender, pending["attempt"], behaviour,
            "delivery_authorization_rejected",
            performative="cancel"
        )
        await self.try_next_transport(req_id, behaviour)

    async def record_authorized_delivery(self, req_id, transport_id, behaviour):
        """Regista, uma só vez, a entrega autorizada.

        Guarda o transporte, a quantidade, o
        registo da encomenda e, se for parcial, liberta o stock a mais.

        Args:
            req_id (str): Identificador do pedido de bens.
            transport_id (str): Endereço do transporte autorizado.
            behaviour (Behaviour): Comportamento SPADE que está a tratar a mensagem e envia as
                respostas.
        """
        request = self.pending_requests.get(req_id)
        pending = self.pending_transport_requests.get(req_id)
        if request is None or pending is None or request.get("authorization_recorded"):
            return
        request["authorization_recorded"] = True
        request["transport_id"] = transport_id
        request["authorized_quantity"] = pending.get(
            "authorized_quantity", request["payload"]["quantity"]
        )
        ledger = self.order_ledger.get(request.get("root_req_id", req_id))
        if ledger is not None:
            ledger["in_transit_quantity"] += request["authorized_quantity"]
            ledger["pending_quantity"] = max(
                0, ledger["requested_quantity"]
                - ledger["delivered_quantity"]
                - ledger["in_transit_quantity"]
            )
        if request["authorized_quantity"] < request["payload"]["quantity"]:
            await self.handle_partial_authorization(req_id, behaviour)

    async def handle_keepalive_response(self, message, behaviour):
        """O armazém já não tem a reserva (carga recolhida ou libertada):
        deixa de a renovar.

        Args:
            message (dict): Mensagem recebida, já descodificada.
            behaviour (Behaviour): Comportamento SPADE que está a tratar a mensagem e envia as
                respostas.
        """
        payload = message["payload"]
        pending = self.pending_transport_requests.get(payload["req_id"])
        if pending is None or pending.get("attempt") != payload["attempt"]:
            return
        if message["sender"] != self.directory.get("warehouses", {}).get(payload["origin"]):
            return
        pending.setdefault("closed_sources", set()).add(payload["origin"])

    def best_warehouse_combination(self, candidates, required_quantity, destination):
        """Escolhe a combinação de armazéns que serve o pedido com o percurso mais curto.

        Só considera combinações com stock suficiente
        (melhor ordem de visita, a acabar no DP). Devolve a lista ordenada por
        distância ao DP, ou None se nenhuma combinação tiver stock suficiente.

        Args:
            candidates (list[dict]): Armazéns candidatos (nó, stock disponível e distância ao
                DP).
            required_quantity (int): Quantidade pedida.
            destination (str): Nó do DP.

        Returns:
            list[dict] | None: Armazéns escolhidos, ordenados pela distância ao DP; None se não
                houver stock suficiente.
        """
        edges = self.known_open_edges()
        cache = {}

        def dist(a, b):
            """Distância pelas estradas conhecidas, guardada em cache.

            Args:
                a (str): Primeiro nó.
                b (str): Segundo nó.

            Returns:
                float: Distância em km (inf se não houver caminho).
            """
            if (a, b) not in cache:
                _, d = self.world.shortest_path(a, b, edges=edges)
                cache[(a, b)] = cache[(b, a)] = d if d is not None else float("inf")
            return cache[(a, b)]

        best_key, best_combo = None, None
        for size in range(1, len(candidates) + 1):
            for combo in itertools.combinations(candidates, size):
                if sum(w["available_quantity"] for w in combo) < required_quantity:
                    continue
                route = min(
                    sum(dist(order[i]["node"], order[i + 1]["node"])
                        for i in range(len(order) - 1))
                    + dist(order[-1]["node"], destination)
                    for order in itertools.permutations(combo)
                )
                key = (round(route, 6), size, sorted(w["node"] for w in combo))
                if best_key is None or key < best_key:
                    best_key, best_combo = key, combo
        if best_combo is None:
            return None
        return sorted(best_combo, key=lambda w: (w["distance"], w["node"]))

    # ------------------------------------------------------------------
    # Mapa próprio do DP (só sabe o que lhe dizem os road_report)
    # ------------------------------------------------------------------

    def roads_of_interest(self):
        """Indica as estradas de que o DP precisa (para a votação do Scout).

        Com bens a caminho: as estradas entre os armazéns de
        onde vêm e o DP, começando pelas mais próximas do DP.

        Returns:
            list[str]: road_id das estradas, por ordem de urgência.
        """
        active = [
            pending for pending in self.pending_transport_requests.values()
            if pending.get("phase") not in {"completed", "failed"}
        ]
        if not active:
            return []
        origins = []
        for pending in active:
            for origin in pending.get("origins", []):
                if origin not in origins:
                    origins.append(origin)
        edges = self.known_open_edges()
        roads = []
        for origin in origins:
            path, _ = self.world.shortest_path(self.node, origin, edges=edges)
            if path is None:
                continue
            roads += [r for r in road_ids_along(self.world, path) if r not in roads]
        return roads

    def known_open_edges(self):
        """Estradas que o DP considera transitáveis.

        Returns:
            dict[tuple[str, str], float]: Estradas não cortadas segundo o mapa próprio, com o
                seu comprimento.
        """
        return {
            edge: distance
            for edge, distance in self.world.edges.items()
            if self.known_roads.get(f"{edge[0]}-{edge[1]}") != "blocked"
        }

    async def handle_road_report(self, message, behaviour):
        """Atualiza o mapa próprio com o relatório de uma estrada.

        Args:
            message (dict): Mensagem recebida, já descodificada.
            behaviour (Behaviour): Comportamento SPADE que está a tratar a mensagem e envia as
                respostas.
        """
        payload = message["payload"]
        self.known_roads[payload["road_id"]] = payload["status"]

    # ------------------------------------------------------------------
    # Entregas parciais (cenários 2 e 3)
    # ------------------------------------------------------------------

    @staticmethod
    def split_partial_sources(origins, source_quantities, quantity):
        """Reparte `quantity` pelos armazéns de origem de uma entrega parcial.

        Pelo menos 1 unidade de
        cada (o transporte planeia passar por todos) e nunca mais do que o
        reservado em cada um. Devolve None se não for possível.

        Args:
            origins (list[str]): Armazéns de origem.
            source_quantities (dict[str, int]): Quantidade reservada em cada armazém.
            quantity (int): Quantidade a repartir.

        Returns:
            dict[str, int] | None: Quantidade a levar de cada armazém, ou None se não for
                possível.
        """
        if quantity < len(origins):
            return None
        split = {origin: 1 for origin in origins}
        left = quantity - len(origins)
        for origin in origins:
            extra = min(left, source_quantities[origin] - 1)
            split[origin] += extra
            left -= extra
        return split if left == 0 else None

    async def handle_partial_authorization(self, req_id, behaviour):
        """Liberta stock reservado em excesso; o restante só é pedido após entrega confirmada.

        Args:
            req_id (str): Identificador do pedido de bens.
            behaviour (Behaviour): Comportamento SPADE que está a tratar a mensagem e envia as
                respostas.
        """
        request = self.pending_requests[req_id]
        pending = self.pending_transport_requests.get(req_id, {})
        reserved = pending.get("source_quantities", {})
        used = pending.get("authorized_sources", {})
        warehouses = self.directory.get("warehouses", {})

        for origin, reserved_qty in reserved.items():
            extra = reserved_qty - used.get(origin, 0)
            if extra <= 0 or origin not in warehouses:
                continue
            try:
                await self.send_message(
                    behaviour,
                    receiver=warehouses[origin],
                    performative="cancel",
                    message_type="cancellation",
                    payload={
                        "req_id": req_id,
                        "attempt": pending["attempt"],
                        "reason": "partial_delivery",
                        "release_quantity": extra,
                    },
                )
            except Exception as e:
                self.log(f"Erro ao libertar stock de {req_id} em {origin}: {e}")

        missing = request["payload"]["quantity"] - request["authorized_quantity"]
        self.log(
            f"Transporte autorizado para entrega parcial de {req_id}: "
            f"{request['authorized_quantity']} de {request['payload']['quantity']} unidades. "
            f"As {missing} restantes só serão pedidas após confirmação da entrega."
        )
        self.event(
            "partial_delivery_authorized",
            req_id=req_id,
            quantity=request["payload"]["quantity"],
            authorized_quantity=request["authorized_quantity"],
            missing_quantity=missing,
        )

    async def create_resource_request(
        self, behaviour, resource, quantity, created_at, deadline_at,
        parent_req_id, root_req_id
    ):
        """Novo pedido de bens com o que faltou de uma entrega parcial.

        Args:
            behaviour (Behaviour): Comportamento SPADE que está a tratar a mensagem e envia as
                respostas.
            resource (str): Recurso pedido.
            quantity (int): Quantidade em falta.
            created_at (float): Minuto simulado de criação do pedido.
            deadline_at (float): Minuto simulado do prazo.
            parent_req_id (str): Pedido de que este resulta.
            root_req_id (str): Primeiro pedido da cadeia.
        """
        self.request_counter += 1
        req_id = f"{self.jid}-{self.request_counter}"
        payload = {
            "req_id": req_id,
            "resource": resource,
            "quantity": quantity,
            "priority": GOODS[resource]["priority"],
            "destination": self.node,
            "attempt": 1,
        }
        self.pending_requests[req_id] = {
            "payload": payload,
            "created_at": created_at,
            "deadline_at": deadline_at,
            "responses": {},
            "expected_warehouses": set(self.directory["warehouses"].values()),
            "responses_complete": False,
            "parent_req_id": parent_req_id,
            "root_req_id": root_req_id,
        }
        ledger = self.order_ledger.setdefault(root_req_id, {
            "root_req_id": root_req_id,
            "resource": resource,
            "destination": self.node,
            "requested_quantity": quantity,
            "delivered_quantity": 0,
            "in_transit_quantity": 0,
            "lost_quantity": 0,
            "pending_quantity": quantity,
            "child_requests": [],
            "delivery_ids": set(),
            "failure_ids": set(),
            "status": "open",
        })
        ledger["child_requests"].append(req_id)
        ledger["pending_quantity"] = max(
            0, ledger["requested_quantity"]
            - ledger["delivered_quantity"]
            - ledger["in_transit_quantity"]
        )
        self.event(
            "resource_request_created",
            **payload,
            created_at=created_at,
            deadline_min=round(deadline_at - created_at, 2),
            parent_req_id=parent_req_id,
            root_req_id=root_req_id,
        )
        for warehouse_node, warehouse_jid in self.directory["warehouses"].items():
            try:
                await self.send_message(
                    behaviour,
                    receiver=warehouse_jid,
                    performative="cfp",
                    message_type="resource_request",
                    payload=payload,
                )
                self.event("resource_request_sent", req_id=req_id, warehouse=warehouse_node)
            except Exception as e:
                self.log(f"Erro ao enviar {req_id} para o armazém {warehouse_node}: {e}")
                self.pending_requests[req_id]["expected_warehouses"].discard(warehouse_jid)
        await self.check_responses_complete(req_id, behaviour)

    # Número máximo de tentativas e espera entre tentativas, segundo a
    # prioridade do pedido (config.PRIORITY_RETRY_POLICY).
    def retry_delay(self, request):
        """Calcula a espera até à próxima tentativa de um pedido.

        Começa no valor da prioridade e
        duplica a cada tentativa, até RETRY_MAX_DELAY_MIN.

        Args:
            request (dict): Pedido de bens, com o número da tentativa.

        Returns:
            float: Espera, em minutos simulados.
        """
        priority = request["payload"].get("priority", 3)
        policy = PRIORITY_RETRY_POLICY.get(priority, {})
        base = policy.get("retry_delay_min", TRANSPORT_SELECTION_RETRY_DELAY_MIN)
        attempt = request["payload"]["attempt"]
        return min(base * 2 ** (attempt - 1), RETRY_MAX_DELAY_MIN)

    def schedule_transport_selection_retry(self, req_id):
        """Agenda uma nova tentativa após a libertação das reservas.

        Args:
            req_id (str): Identificador do pedido de bens.
        """

        pending = self.pending_transport_requests.get(req_id)
        request = self.pending_requests.get(req_id)

        if pending is None or request is None:
            return

        attempt = request["payload"]["attempt"]
        retry_delay = self.retry_delay(request)
        deadline_at = request.get("deadline_at", float("inf"))

        # Volta a tentar enquanto a próxima tentativa ainda for antes do prazo
        if self.world.now() + retry_delay >= deadline_at:
            pending["phase"] = "failed"
            request["transport_status"] = "unavailable"

            self.log(
                f"Pedido {req_id}: prazo esgotado ao fim de "
                f"{attempt} tentativas."
            )

            self.event(
                "transport_selection_retries_exhausted",
                req_id=req_id,
                attempts=attempt,
                reason="deadline",
            )
            return

        retry_at = (
            self.world.now() + retry_delay
        )

        pending["phase"] = "waiting_retry"
        pending["retry_at"] = retry_at

        request["transport_status"] = "waiting_retry"

        self.log(
            f"Nova tentativa de transporte para {req_id} "
            f"agendada para daqui a "
            f"{retry_delay} minutos simulados."
        )

        self.event(
            "transport_selection_retry_scheduled",
            req_id=req_id,
            current_attempt=attempt,
            next_attempt=attempt + 1,
            retry_at=retry_at
        )


    async def retry_resource_request(self, req_id, behaviour):
        """Repete a consulta aos armazéns para um pedido sem transporte.

        Args:
            req_id (str): Identificador do pedido de bens.
            behaviour (Behaviour): Comportamento SPADE que está a tratar a mensagem e envia as
                respostas.
        """

        request = self.pending_requests.get(req_id)

        if request is None:
            return

        current_attempt = request["payload"]["attempt"]

        # Incrementa o número da tentativa, mantendo o mesmo req_id.
        next_attempt = current_attempt + 1
        request["payload"]["attempt"] = next_attempt

        # Prepara novamente a recolha de respostas dos armazéns.
        request["responses"] = {}
        request["expected_warehouses"] = set(
            self.directory["warehouses"].values()
        )
        request["responses_complete"] = False

        request["reservation_status"] = "not_started"
        request["transport_status"] = "pending"
        request["delivery_status"] = "not_started"
        request.pop("authorized_quantity", None)
        request.pop("transport_id", None)
        request.pop("authorization_recorded", None)

        # Remove dados específicos da tentativa anterior.
        request.pop("allocations", None)
        request.pop("allocations_by_jid", None)
        request.pop("selection_complete", None)

        self.pending_reservations.pop(req_id, None)
        self.pending_cancellations.pop(req_id, None)
        self.pending_transport_requests.pop(req_id, None)

        payload = request["payload"]

        self.log(
            f"A iniciar a tentativa {next_attempt} "
            f"para o pedido {req_id}."
        )

        self.event(
            "transport_selection_retry_started",
            req_id=req_id,
            attempt=next_attempt,
            resource=payload["resource"],
            quantity=payload["quantity"]
        )

        # Volta a consultar todos os armazéns.
        for warehouse_node, warehouse_jid in (
            self.directory["warehouses"].items()
        ):
            try:
                await self.send_message(
                    behaviour,
                    receiver=warehouse_jid,
                    performative="cfp",
                    message_type="resource_request",
                    payload=payload
                )

                self.event(
                    "resource_request_sent",
                    req_id=req_id,
                    warehouse=warehouse_node,
                    attempt=next_attempt
                )

            except Exception as e:
                self.log(
                    f"Erro ao repetir o pedido {req_id} "
                    f"para o armazém {warehouse_node}: {e}"
                )

                request["expected_warehouses"].discard(warehouse_jid)

        await self.check_responses_complete(req_id, behaviour)

    async def finish_transport_selection_failure(self, req_id, behaviour, reason):
        """Termina a seleção de transporte sem sucesso e liberta as reservas.

        Args:
            req_id (str): Identificador do pedido de bens.
            behaviour (Behaviour): Comportamento SPADE que está a tratar a mensagem e envia as
                respostas.
            reason (str): Motivo da falha.
        """
        pending = self.pending_transport_requests.get(req_id)
        request = self.pending_requests.get(req_id)

        if pending is None or request is None:
            return

        pending["phase"] = "failed"
        request["transport_status"] = "unavailable"
        request["delivery_status"] = "not_started"

        # Liberta todas as reservas provisórias de capacidade.
        for transport_id, response in pending["responses"].items():
            if response["accepted_quantity"] > 0:
                await self.cancel_transport_reservation(
                    req_id,
                    transport_id,
                    pending["attempt"],
                    behaviour,
                    reason
                )

        self.log(
            f"Nenhum transporte conseguiu assumir {req_id}. "
            "A cancelar as reservas de stock."
        )

        self.event(
            "transport_selection_failed",
            req_id=req_id,
            requested_quantity=request["payload"]["quantity"],
            reason=reason,
        )

        await self.start_warehouse_cancellation(
            req_id,
            pending["attempt"],
            set(request.get("allocations_by_jid", {}).keys()),
            behaviour,
            reason,
            retry_after_cancel=True
        )

    # Envia um cancelamento a um transporte que reservou capacidade
    # Por omissão é um reject_proposal (proposta não escolhida); usa-se
    # "cancel" quando a proposta já tinha sido aceite.
    async def cancel_transport_reservation(
        self, req_id, transport_id, attempt, behaviour, reason,
        performative="reject_proposal"
    ):
        """Avisa um transporte de que a sua proposta foi rejeitada ou cancelada.

        Args:
            req_id (str): Identificador do pedido de bens.
            transport_id (str): Endereço do transporte.
            attempt (int): Número da tentativa do pedido.
            behaviour (Behaviour): Comportamento SPADE que está a tratar a mensagem e envia as
                respostas.
            reason (str): Motivo.
            performative (str): Performativa a usar: reject_proposal ou cancel.
        """
        try:
            await self.send_message(
                behaviour,
                receiver=transport_id,
                performative=performative,
                message_type="cancellation",
                payload={
                    "req_id": req_id,
                    "attempt": attempt,
                    "reason": reason,
                },
            )
            self.event(
                "transport_reservation_cancelled",
                req_id=req_id,
                transport_id=transport_id,
                reason=reason,
            )
        except Exception as e:
            self.log(f"Erro ao cancelar reserva no transporte {transport_id}: {e}")

    # Cancela as reservas de stock nos armazéns quando não existe transporte
    async def start_warehouse_cancellation(
        self, req_id, attempt, warehouse_jids, behaviour, reason,
        retry_after_cancel=False
    ):
        """Pede aos armazéns que libertem as reservas de um pedido.

        Args:
            req_id (str): Identificador do pedido de bens.
            attempt (int): Número da tentativa do pedido.
            warehouse_jids (list[str]): Endereços dos armazéns.
            behaviour (Behaviour): Comportamento SPADE que está a tratar a mensagem e envia as
                respostas.
            reason (str): Motivo.
            retry_after_cancel (bool): Se o pedido deve ser repetido depois do cancelamento.
        """
        request = self.pending_requests.get(req_id)
        if request is None:
            return

        warehouse_jids = set(warehouse_jids)
        if not warehouse_jids:
            request["reservation_status"] = "cancelled"

            self.event(
                "stock_cancellation_complete",
                req_id=req_id,
                status="completed",
                acknowledged_count=0,
            )

            if retry_after_cancel:
                self.schedule_transport_selection_retry(req_id)

            return

        self.pending_cancellations[req_id] = {
            "attempt": attempt,
            "expected_warehouses": warehouse_jids,
            "responses": {},
            "retry_after_cancel": retry_after_cancel
        }
            
        request["reservation_status"] = "cancelling"

        for warehouse_jid in warehouse_jids:
            try:
                await self.send_message(
                    behaviour,
                    receiver=warehouse_jid,
                    performative="cancel",
                    message_type="cancellation",
                    payload={
                        "req_id": req_id,
                        "attempt": attempt,
                        "reason": reason,
                    },
                )
                self.event(
                    "stock_cancellation_sent",
                    req_id=req_id,
                    warehouse=warehouse_jid,
                )
            except Exception as e:
                self.log(f"Erro ao cancelar reserva em {warehouse_jid}: {e}")
                self.pending_cancellations[req_id]["responses"][warehouse_jid] = {
                    "status": "send_failed",
                    "reason": str(e),
                }

        await self.check_cancellations_complete(req_id, behaviour)

    async def request_delivery_status(self, req_id, behaviour):
        """Consulta o transporte antes de qualquer repetição após um timeout.

        Args:
            req_id (str): Identificador do pedido de bens.
            behaviour (Behaviour): Comportamento SPADE que está a tratar a mensagem e envia as
                respostas.
        """
        pending = self.pending_transport_requests.get(req_id)
        request = self.pending_requests.get(req_id)
        if pending is None or request is None:
            return
        if pending.get("phase") in {"completed", "failed"}:
            return

        retries = pending.get("status_query_retries", 0)
        transport_id = request.get("transport_id") or pending.get("authorization_transport")
        if not transport_id:
            pending["phase"] = "unknown"
            pending["status_deadline"] = self.world.now() + CONFIRM_TIMEOUT_MIN
            request["delivery_status"] = "unknown"
            self.log(
                f"Entrega {req_id} sem transporte identificável; "
                f"nova verificação em {CONFIRM_TIMEOUT_MIN} min."
            )
            return

        if retries >= MAX_RESENDS:
            pending["phase"] = "unknown"
            pending["status_deadline"] = self.world.now() + CONFIRM_TIMEOUT_MIN
            request["delivery_status"] = "unknown"
            self.log(
                f"Estado da entrega {req_id} continua desconhecido após "
                f"{MAX_RESENDS} consultas. Não será criada outra entrega; "
                f"nova reconciliação em {CONFIRM_TIMEOUT_MIN} min."
            )
            self.event(
                "delivery_status_unresolved",
                req_id=req_id,
                transport_id=transport_id,
                next_check_at=pending["status_deadline"],
            )
            return

        pending["status_query_retries"] = retries + 1
        pending["phase"] = "awaiting_delivery_status"
        pending["status_deadline"] = self.world.now() + ACK_TIMEOUT_MIN
        try:
            await self.send_message(
                behaviour,
                receiver=transport_id,
                performative="request",
                message_type="delivery_status_request",
                payload={
                    "req_id": req_id,
                    "delivery_id": pending.get("delivery_id"),
                    "attempt": pending["attempt"],
                },
            )
            self.event(
                "delivery_status_requested",
                req_id=req_id,
                transport_id=transport_id,
                retry=pending["status_query_retries"],
            )
        except Exception as error:
            self.log(f"Não foi possível consultar o estado de {req_id}: {error}")

    async def handle_delivery_status_response(self, message, behaviour):
        """Usa o estado devolvido pelo transporte para decidir se repete o pedido.

        Args:
            message (dict): Mensagem recebida, já descodificada.
            behaviour (Behaviour): Comportamento SPADE que está a tratar a mensagem e envia as
                respostas.
        """
        payload = message["payload"]
        req_id = payload["req_id"]
        pending = self.pending_transport_requests.get(req_id)
        request = self.pending_requests.get(req_id)
        if pending is None or request is None:
            return
        if request.get("delivery_status") in {"completed", "failed"}:
            return
        if payload["attempt"] != pending.get("attempt"):
            return
        if payload["transport_id"] != message["sender"]:
            return
        if payload["delivery_id"] != pending.get("delivery_id"):
            return

        status = payload["status"]
        self.event(
            "delivery_status_received",
            req_id=req_id,
            transport_id=message["sender"],
            status=status,
            loaded_quantity=payload["loaded_quantity"],
            location=payload["location"],
        )
        if status in {"in_progress", "completed", "failed"}:
            await self.record_authorized_delivery(req_id, message["sender"], behaviour)
        if status == "in_progress":
            pending["phase"] = "in_progress"
            pending["status_query_retries"] = 0
            pending["delivery_deadline"] = (
                self.world.now() + max(ACK_TIMEOUT_MIN, DELIVERY_TIMEOUT_MARGIN_MIN)
            )
            request["delivery_status"] = "in_progress"
        elif status in {"completed", "failed"}:
            # O transporte reenvia a mensagem terminal original; aguardamos
            # essa mensagem para processar a entrega/falha de forma idempotente.
            pending["phase"] = "awaiting_delivery_status"
            pending["status_deadline"] = self.world.now() + ACK_TIMEOUT_MIN
        else:
            if (
                pending.get("authorization_status") == "timeout"
                and self.world.now() >= pending.get("authorization_resolution_deadline", float("inf"))
            ):
                # A reserva de capacidade já teve tempo para expirar no transporte
                # (HOLD_TIMEOUT). Sem ordem ativa nem histórico, é seguro repetir.
                pending["phase"] = "failed"
                request["delivery_status"] = "failed"
                self.log(
                    f"O transporte {message['sender']} não tem registo da entrega {req_id} "
                    "após o HOLD_TIMEOUT; a autorização não foi executada. A libertar stock "
                    "e a permitir nova tentativa."
                )
                self.event(
                    "delivery_authorization_reconciled",
                    req_id=req_id,
                    transport_id=message["sender"],
                    result="not_started",
                )
                await self.start_warehouse_cancellation(
                    req_id,
                    pending["attempt"],
                    set(request.get("allocations_by_jid", {}).keys()),
                    behaviour,
                    "authorization_not_started_after_hold_timeout",
                    retry_after_cancel=True,
                )
            else:
                pending["phase"] = "unknown"
                pending["status_deadline"] = self.world.now() + CONFIRM_TIMEOUT_MIN
                request["delivery_status"] = "unknown"
                self.log(
                    f"O transporte não reconhece a entrega {req_id}; "
                    f"mantém-se bloqueada para evitar duplicação. Nova consulta em {CONFIRM_TIMEOUT_MIN} min."
                )

    def claim_terminal_delivery_outcome(self, delivery_id, outcome):
        """Regista atomicamente o único resultado terminal de uma entrega.

        Retorna False para duplicados ou mensagens contraditórias. O mesmo
        delivery_id nunca pode ser contabilizado como concluído e falhado.

        Args:
            delivery_id (str): Identificador da entrega.
            outcome (str): Resultado terminal: completed ou failed.

        Returns:
            bool: True se o resultado foi registado, False se for duplicado ou contraditório.
        """
        accepted, previous = claim_terminal_delivery_outcome(
            self.terminal_delivery_outcomes, delivery_id, outcome
        )
        if not accepted:
            if previous == outcome:
                self.log(f"Resultado terminal duplicado ignorado: {delivery_id} ({outcome}).")
            else:
                self.log(
                    f"Resultado terminal contraditório ignorado: {delivery_id}; "
                    f"já registado como {previous}, recebido {outcome}."
                )
                self.event(
                    "delivery_terminal_conflict",
                    delivery_id=delivery_id,
                    registered_outcome=previous,
                    received_outcome=outcome,
                )
            return False
        return True

    # Recebe a confirmação final de entrega enviada pelo transporte
    async def handle_delivery_completed(self, message, behaviour):
        """Regista uma entrega concluída e, se faltar quantidade, pede o resto.

        Args:
            message (dict): Mensagem recebida, já descodificada.
            behaviour (Behaviour): Comportamento SPADE que está a tratar a mensagem e envia as
                respostas.
        """

        payload = message["payload"]
        req_id = payload["req_id"]
        request = self.pending_requests.get(req_id)
        sender = message["sender"]

        if request is None:
            self.log(f"Confirmação de entrega ignorada: pedido {req_id} desconhecido.")
            return

        if payload["attempt"] != request["payload"]["attempt"]:
            self.log(f"Confirmação de entrega ignorada para {req_id}: tentativa incorreta.")
            return

        if request.get("transport_id") != sender or payload["transport_id"] != sender:
            self.log(f"Confirmação de entrega ignorada para {req_id}: transporte não autorizado.")
            return

        if payload["destination"] != self.node:
            self.log(f"Confirmação de entrega ignorada para {req_id}: destino incorreto.")
            return

        delivery_id = payload.get("delivery_id")
        pending_transport = self.pending_transport_requests.get(req_id)
        expected_delivery_id = pending_transport.get("delivery_id") if pending_transport else None
        if not delivery_id or delivery_id != expected_delivery_id:
            self.log(f"Confirmação de entrega ignorada para {req_id}: delivery_id inesperado.")
            return
        root_req_id = request.get("root_req_id", req_id)
        ledger = self.order_ledger.get(root_req_id)
        if request.get("delivery_status") in {"completed", "failed"}:
            self.log(f"Confirmação terminal duplicada ignorada para {req_id}.")
            return
        await self.record_authorized_delivery(req_id, sender, behaviour)

        if (
            payload["resource"] != request["payload"]["resource"]
            or payload["delivered_quantity"] != request.get(
                "authorized_quantity", request["payload"]["quantity"]
            )
        ):
            self.log(f"Confirmação de entrega rejeitada para {req_id}: quantidade/recurso incorreto.")
            return
        if not self.claim_terminal_delivery_outcome(delivery_id, "completed"):
            return

        request["delivery_status"] = "completed"
        request["completed_at"] = self.world.now()
        if pending_transport is not None:
            pending_transport["phase"] = "completed"
        self.processed_delivery_ids.add(delivery_id)
        if ledger is not None:
            delivered = payload["delivered_quantity"]
            ledger["delivered_quantity"] += delivered
            ledger["in_transit_quantity"] = max(
                0, ledger["in_transit_quantity"] - delivered
            )
            ledger["pending_quantity"] = max(
                0, ledger["requested_quantity"]
                - ledger["delivered_quantity"]
                - ledger["in_transit_quantity"]
            )
            ledger["status"] = (
                "completed" if ledger["pending_quantity"] == 0 else "open"
            )
            if delivery_id:
                ledger["delivery_ids"].add(delivery_id)
        self.log(
            f"Entrega confirmada para {req_id}: "
            f"{payload['delivered_quantity']} unidades de {payload['resource']} "
            f"recebidas em {self.node}."
        )
        self.event(
            "dp_delivery_confirmed",
            req_id=req_id,
            transport_id=sender,
            resource=payload["resource"],
            delivered_quantity=payload["delivered_quantity"],
            destination=payload["destination"],
            delivery_id=delivery_id,
            root_req_id=root_req_id,
        )
        if payload["delivered_quantity"] < request["payload"]["quantity"]:
            self.event(
                "partial_delivery_accepted",
                req_id=req_id,
                root_req_id=root_req_id,
                quantity=request["payload"]["quantity"],
                delivered_quantity=payload["delivered_quantity"],
                missing_quantity=(request["payload"]["quantity"] - payload["delivered_quantity"]),
            )

        # Só depois de uma entrega parcial efetivamente confirmada é criado
        # um novo pedido para o remanescente da encomenda original.
        # O que faltou por não haver stock em nenhum armazém não é pedido de
        # novo; só o que faltou por falta de capacidade dos transportes.
        shortage = ledger.get("shortage_quantity", 0) if ledger is not None else 0
        if shortage and ledger["pending_quantity"] <= shortage:
            self.event(
                "order_closed_with_shortage",
                req_id=req_id,
                root_req_id=root_req_id,
                missing_quantity=ledger["pending_quantity"],
            )
        elif ledger is not None and ledger["pending_quantity"] > 0:
            if not request.get("partial_remainder_created", False):
                request["partial_remainder_created"] = True
                await self.create_resource_request(
                    behaviour,
                    resource=request["payload"]["resource"],
                    quantity=ledger["pending_quantity"] - shortage,
                    created_at=request["created_at"],
                    deadline_at=request["deadline_at"],
                    parent_req_id=req_id,
                    root_req_id=root_req_id,
                )

    # Trata o aviso FIPA "failure" de um transporte que não conseguiu
    # concluir a entrega: liberta o stock reservado e agenda nova tentativa
    # (até ao prazo do pedido), como numa falha de seleção.
    async def handle_delivery_failed(self, message, behaviour):
        """Regista uma entrega falhada e liberta o stock ou repete o pedido.

        Args:
            message (dict): Mensagem recebida, já descodificada.
            behaviour (Behaviour): Comportamento SPADE que está a tratar a mensagem e envia as
                respostas.
        """

        payload = message["payload"]
        req_id = payload["req_id"]
        sender = message["sender"]
        request = self.pending_requests.get(req_id)

        if request is None:
            self.log(f"Falha de entrega ignorada: pedido {req_id} desconhecido.")
            return

        if payload["attempt"] != request["payload"]["attempt"]:
            self.log(f"Falha de entrega ignorada para {req_id}: tentativa incorreta.")
            return

        if request.get("transport_id") != sender or payload["transport_id"] != sender:
            self.log(f"Falha de entrega ignorada para {req_id}: transporte não autorizado.")
            return

        delivery_id = payload.get("delivery_id")
        pending_transport = self.pending_transport_requests.get(req_id)
        expected_delivery_id = pending_transport.get("delivery_id") if pending_transport else None
        if not delivery_id or delivery_id != expected_delivery_id:
            self.log(f"Falha de entrega ignorada para {req_id}: delivery_id inesperado.")
            return
        if request.get("delivery_status") in {"completed", "failed"}:
            self.log(f"Falha terminal duplicada ignorada para {req_id}.")
            return
        await self.record_authorized_delivery(req_id, sender, behaviour)
        if payload["loaded_quantity"] > request.get("authorized_quantity", request["payload"]["quantity"]):
            self.log(f"Falha de entrega rejeitada para {req_id}: carga superior à autorizada.")
            return
        if payload["reason"] == "accident" and not getattr(self.world, "accidents_enabled", False):
            self.log(f"Falha por acidente rejeitada fora do cenário 3 ({req_id}).")
            return
        if not self.claim_terminal_delivery_outcome(delivery_id, "failed"):
            return
        self.processed_failure_ids.add(delivery_id)
        root_req_id = request.get("root_req_id", req_id)
        ledger = self.order_ledger.get(root_req_id)
        authorized_quantity = request.get("authorized_quantity", 0)
        if ledger is not None:
            ledger["in_transit_quantity"] = max(
                0, ledger["in_transit_quantity"] - authorized_quantity
            )
            if payload["reason"] == "accident" and getattr(self.world, "accidents_enabled", False):
                ledger["lost_quantity"] += payload["loaded_quantity"]
            ledger["pending_quantity"] = max(
                0, ledger["requested_quantity"]
                - ledger["delivered_quantity"]
                - ledger["in_transit_quantity"]
            )
            ledger["status"] = "open"
            if delivery_id:
                ledger["failure_ids"].add(delivery_id)

        request["delivery_status"] = "failed"
        request["transport_status"] = "failed"
        request["transport_id"] = None

        pending = self.pending_transport_requests.get(req_id)
        if pending is not None:
            pending["phase"] = "failed"

        self.log(
            f"Transporte {sender} não conseguiu entregar {req_id}: "
            f"{payload['reason']} (carga recolhida: {payload['loaded_quantity']}; "
            f"perdida: {payload['loaded_quantity'] if payload['reason'] == 'accident' else 0}; "
            f"devolvida: {payload.get('returned_quantity', 0)})."
        )
        self.event(
            "dp_delivery_failed",
            req_id=req_id,
            transport_id=sender,
            reason=payload["reason"],
            loaded_quantity=payload["loaded_quantity"],
            location=payload["location"],
            delivery_id=delivery_id,
            cargo_lost=(payload["loaded_quantity"] if payload["reason"] == "accident" else 0),
            returned_quantity=payload.get("returned_quantity", 0),
        )

        if payload["loaded_quantity"] > 0:
            event_name = (
                "cargo_lost" if payload["reason"] == "accident"
                else "cargo_returned_to_warehouse"
            )
            self.event(
                event_name,
                req_id=req_id,
                delivery_id=delivery_id,
                transport_id=sender,
                quantity=(payload["loaded_quantity"] if payload["reason"] == "accident" else payload.get("returned_quantity", 0)),
                location=payload["location"],
            )

        await self.start_warehouse_cancellation(
            req_id,
            payload["attempt"],
            set(request.get("allocations_by_jid", {}).keys()),
            behaviour,
            f"delivery_failed:{payload['reason']}",
            retry_after_cancel=True
        )

    # Verifica se todos os armazéns esperados responderam
    async def check_responses_complete(self, req_id, behaviour):
        """Quando todos os armazéns responderam, escolhe os que vão fornecer o pedido.

        Args:
            req_id (str): Identificador do pedido de bens.
            behaviour (Behaviour): Comportamento SPADE que está a tratar a mensagem e envia as
                respostas.
        """

        request = self.pending_requests.get(req_id)

        if request is None:
            return

        if request["responses_complete"]:
            return

        expected = request["expected_warehouses"]
        received = request["responses"]

        if expected.issubset(received.keys()):

            request["responses_complete"] = True

            self.log(
                f"Todas as respostas recebidas para {req_id}: "
                f"{len(received)} armazéns."
            )

            self.event(
                "warehouse_responses_complete",
                req_id=req_id,
                response_count=len(received)
            )

            # Depois de receber todas as respostas, seleciona os armazéns
            await self.select_warehouses(req_id, behaviour)
