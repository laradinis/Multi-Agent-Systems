"""Agente Ambulância.

Propõe-se aos resgates do DP (Contract Net), planeia e executa a missão com
combustível limitado, e leva os feridos graves ao hospital.
"""
import asyncio
from support.base import BaseAgent
from messages import performative_for
from support.voting import road_ids_along
from spade.behaviour import CyclicBehaviour      
from support.movement import move_road_edge
from config import (AMBULANCE_CONFIG, FUEL_SAFETY_MARGIN, AMBULANCE_REFUEL_THRESHOLD, AMBULANCE_PROPOSAL_HOLD_MIN, AMBULANCE_REFUEL_TIME_MIN, AMBULANCE_ROUTE_REFUSAL_COOLDOWN_MIN, AMBULANCE_FUEL_REFUSAL_COOLDOWN_MIN)



class FuelRouteInfeasible(RuntimeError):
    """A rota atual não pode ser percorrida com a reserva de combustível."""


class RouteUnavailable(RuntimeError):
    """Não existe uma rota conhecida até ao destino."""

class AmbulanceAgent(BaseAgent):
    """Agente responsável por executar missões de resgate.

    Attributes:
        SERVICE (str): Serviço anunciado no DF.
        NEEDS (tuple): Serviços que procura no DF.
        capacity (int): Número máximo de pessoas transportadas.
        speed_kmh (float): Velocidade, em km/h.
        fuel_capacity (float): Capacidade do depósito.
        fuel_remaining (float): Combustível restante.
        fuel_per_km (float): Combustível gasto por km.
        fuel_enabled (bool): Se o combustível é gerido neste cenário.
        hospital_transport_enabled (bool): Se os feridos graves são levados ao hospital
            neste cenário.
        assistance_min_per_person (float): Minutos de assistência por pessoa.
        busy (bool): Se está numa missão.
        active_assignment (dict | None): Missão em curso.
        rescue_task (asyncio.Task | None): Tarefa que executa a missão.
        fuel_stranded (bool): Se ficou sem combustível e fora de serviço.
        temp_unavailable_until (float): Minuto simulado até ao qual está indisponível.
        temp_unavailable_reason (str | None): Motivo da indisponibilidade temporária.
        proposal (dict | None): Proposta pendente (Contract Net).
        known_roads (dict): Estado das estradas que conhece, por road_id.
        answered_assignments (set): Propostas de resgate a que já respondeu.
        mission_behaviour (Behaviour | None): Comportamento usado para enviar mensagens
            durante a missão.
    """

    SERVICE = "ambulance"  # serviço anunciado no DF (páginas amarelas)
    # Procura no DF: DPs (resgates e estado) e quem usa estradas (para
    # avisar de estradas cortadas); scouts também para os pedidos de voto
    NEEDS = ("dp", "truck", "ambulance", "scout")

    def __init__(self, jid, password, world, node, directory):
        """Cria a ambulância livre, com o depósito cheio e sem mapa próprio.

        Args:
            jid (str): Endereço XMPP do agente.
            password (str): Palavra-passe do agente no servidor XMPP.
            world (World): Mundo partilhado.
            node (str): Nó do mapa onde o agente se encontra no início.
            directory (dict): Diretório com o endereço do DF.
        """
        super().__init__(jid, password, world, node, directory)

        self.capacity = AMBULANCE_CONFIG["capacity"]
        self.speed_kmh = AMBULANCE_CONFIG["speed_kmh"]
        self.fuel_capacity = AMBULANCE_CONFIG["fuel_max"]
        self.fuel_remaining = self.fuel_capacity
        self.fuel_per_km = AMBULANCE_CONFIG["fuel_per_km"]
        # Configurações do cenário experimental
        self.fuel_enabled = getattr(
            self.world,
            "ambulance_fuel_enabled",
            True
        )

        self.hospital_transport_enabled = getattr(
            self.world,
            "hospital_transport_enabled",
            True
        )
        
        self.assistance_min_per_person = AMBULANCE_CONFIG[
            "assistance_min_per_person"
        ]

        self.busy = False
        self.active_assignment = None
        self.rescue_task = None
        self.fuel_stranded = False
        self.temp_unavailable_until = 0.0
        self.temp_unavailable_reason = None

        # Proposta pendente (Contract Net): enquanto espera pela resposta do
        # DP, a ambulância não propõe a mais ninguém.
        self.proposal = None

        # Mapa próprio da ambulância: estado das estradas que conhece
        # (relatórios dos scouts e cortes que encontrou). Estradas
        # desconhecidas são consideradas transitáveis.
        self.known_roads = {}

        # Atribuições a que já respondeu (agree/refuse)
        self.answered_assignments = set()

        # Comportamento usado para enviar mensagens durante uma missão
        self.mission_behaviour = None

    class ProposalExpiryMonitor(CyclicBehaviour):
        """Cancela a proposta pendente quando passa o prazo."""
        async def run(self):
            """Verifica se a proposta expirou e, se sim, liberta a ambulância.

            Overrides:
                CyclicBehaviour.run
            """
            await self.agent.world.wait_for_clock()
            now = self.agent.world.now()
            proposal = self.agent.proposal
            if proposal is not None and now >= proposal["expires_at"]:
                assignment_id = proposal["assignment_id"]
                self.agent.proposal = None
                self.agent.event(
                    "rescue_proposal_expired",
                    assignment_id=assignment_id,
                )
                await self.agent.broadcast_status(self, "available")

            if (
                self.agent.temp_unavailable_until
                and now >= self.agent.temp_unavailable_until
            ):
                reason = self.agent.temp_unavailable_reason
                self.agent.temp_unavailable_until = 0.0
                self.agent.temp_unavailable_reason = None
                self.agent.event(
                    "ambulance_temporary_unavailability_expired",
                    previous_reason=reason,
                )
                await self.agent.broadcast_status(self, "available")

            await asyncio.sleep(self.agent.world.sim_to_real(1))

    async def setup(self):
        """Regista os tratadores de mensagens da ambulância e arranca o monitor de propostas.

        Overrides:
            BaseAgent.setup
        """
        await super().setup()
        self.register_handler("rescue_assignment", self.handle_rescue_assignment)
        self.register_handler("rescue_award", self.handle_rescue_award)
        self.register_handler("road_report", self.handle_road_report)
        self.add_behaviour(self.ProposalExpiryMonitor())

        self.log(
            f"Ambulância pronta em {self.node} | capacidade: {self.capacity} "
            f"pessoas | combustível: {self.fuel_remaining:.1f}"
        )
        self.event("agent_ready", role="ambulance", node=self.node, capacity=self.capacity)

    def roads_of_interest(self):
        """Indica as estradas de que a ambulância precisa (para a votação do Scout).

        Em missão: as estradas até ao local e, nos casos graves, até ao hospital.

        Returns:
            list[str]: road_id das estradas, por ordem de urgência.
        """
        mission = self.active_assignment
        if not mission:
            return []
        targets = [mission["destination"]]
        if mission.get("hospital"):
            targets.append(mission["hospital"])
        roads, here = [], self.node
        for target in targets:
            route, _ = self.calculate_route(here, target)
            if route is None:
                break
            roads += [r for r in road_ids_along(self.world, route) if r not in roads]
            here = target
        return roads

    def known_open_edges(self):
        """Estradas que a ambulância considera transitáveis.

        Returns:
            dict[tuple[str, str], float]: Estradas não cortadas segundo o mapa próprio, com o
                seu comprimento.
        """
        return {
            edge: distance
            for edge, distance in self.world.edges.items()
            if self.known_roads.get(f"{edge[0]}-{edge[1]}") != "blocked"
        }

    def calculate_route(self, origin, destination):
        """Calcula uma rota com o mapa que a ambulância conhece (não o real).

        Args:
            origin (str): Nó de partida.
            destination (str): Nó de chegada.

        Returns:
            tuple[list[str] | None, float | None]: Rota (lista de nós) e distância total em km;
                (None, None) se não houver rota.
        """
        return self.world.shortest_path(
            origin, destination, edges=self.known_open_edges()
        )

    async def handle_road_report(self, message, behaviour):
        """Atualiza o mapa próprio com o relatório de um scout.

        Args:
            message (dict): Mensagem recebida, já descodificada.
            behaviour (Behaviour): Comportamento SPADE que está a tratar a mensagem e envia as
                respostas.
        """
        payload = message["payload"]
        self.known_roads[payload["road_id"]] = payload["status"]
        self.event(
            "road_report_received",
            road_id=payload["road_id"],
            status=payload["status"]
        )

    def route_fuel(self, distance_km):
        """Combustível necessário para percorrer uma distância.

        Args:
            distance_km (float): Distância, em km.

        Returns:
            float: Combustível necessário.
        """
        return distance_km * self.fuel_per_km

    
    def longest_edge(self, route):
        """Calcula a maior estrada de uma rota (km).

        Durante a viagem o controlo de
        combustível guarda sempre uma estrada extra (para o caso de ela cortar
        a meio e ter de voltar), por isso o plano tem de contar com ela.

        Args:
            route (list[str]): Nós da rota, pela ordem.

        Returns:
            float: Comprimento da maior estrada, em km (0.0 se a rota tiver menos de 2 nós).
        """
        if not route or len(route) < 2:
            return 0.0
        return max(self.world.edges[self.world._key(u, v)] for u, v in zip(route, route[1:]))

    def nearest_fueling_station(self, origin):
        """Encontra a estação de combustível alcançável mais próxima.

        Args:
            origin (str): Nó de partida.

        Returns:
            tuple[str | None, list[str] | None, float]: Estação, rota até ela e distância;
                (None, None, inf) se nenhuma for alcançável.
        """

        stations = getattr(self.world, "fueling_stations", set())

        best_station = None
        best_route = None
        best_distance = float("inf")

        for station in sorted(stations):
            route, distance = self.calculate_route(origin, station)

            if route is not None and distance < best_distance:
                best_station = station
                best_route = route
                best_distance = distance

        return best_station, best_route, best_distance

    async def refuel_at_station(self):
        """Enche o depósito quando a ambulância está numa estação.

        Returns:
            bool: True se abasteceu, False se não há combustível a gerir ou não está numa
                estação.
        """

        if not self.fuel_enabled:
            return False

        stations = getattr(self.world, "fueling_stations", set())

        if self.node not in stations:
            return False

        # Evita esperar quando o depósito já está cheio.
        if self.fuel_remaining >= self.fuel_capacity - 1e-9:
            return True

        previous_fuel = self.fuel_remaining

        self.log(
            f"Ambulância a reabastecer em {self.node}. "
            f"Tempo: {AMBULANCE_REFUEL_TIME_MIN} min"
        )
        self.event(
            "ambulance_fuel_refueling_started",
            node=self.node,
            previous_fuel=previous_fuel,
            fuel_capacity=self.fuel_capacity
        )

        await asyncio.sleep(
            self.world.sim_to_real(AMBULANCE_REFUEL_TIME_MIN)
        )

        self.fuel_remaining = self.fuel_capacity

        self.log(
            f"Ambulância reabastecida em {self.node} | "
            f"Combustível: {previous_fuel:.2f} -> "
            f"{self.fuel_remaining:.2f}"
        )

        self.event(
            "ambulance_fuel_recharged",
            node=self.node,
            previous_fuel=previous_fuel,
            fuel_remaining=self.fuel_remaining,
            fuel_capacity=self.fuel_capacity
        )

        return True

    async def travel_to_nearest_fueling_station(self):
        """Vai para uma estação com combustível suficiente, recalculando após cortes.

        A rota é reavaliada antes de cada estrada. A verificação inclui uma
        margem adicional para suportar a ida e volta parcial se a estrada
        seguinte for cortada a meio do percurso.

        Returns:
            bool: True se chegou a uma estação (e abasteceu) ou se não é preciso; False se não
                conseguiu.
        """
        if not self.fuel_enabled:
            return True

        stations = sorted(getattr(self.world, "fueling_stations", set()))
        attempted = set()

        while True:
            candidates = []
            for station in stations:
                if station in attempted:
                    continue
                route, distance = self.calculate_route(self.node, station)
                if route is not None:
                    # A rota pode incluir uma estrada que já está cortada no
                    # mundo real mas ainda não é conhecida pela ambulância.
                    # Deixamos follow_route descobrir o corte antes de validar
                    # combustível e recalcular o percurso.
                    candidates.append((distance, station, route))

            if not candidates:
                self.fuel_stranded = True
                self.log(
                    "Não existe uma estação alcançável com o combustível atual. "
                    f"Combustível disponível: {self.fuel_remaining:.2f}. "
                    "Ambulância colocada fora de serviço."
                )
                self.event(
                    "ambulance_fuel_route_unavailable",
                    node=self.node,
                    fuel_remaining=self.fuel_remaining,
                    attempted_stations=sorted(attempted),
                    out_of_service=True,
                )
                return False

            _, station, route = min(candidates, key=lambda item: (item[0], item[1]))
            self.log(f"A deslocar-se para a estação de combustível {station}")
            try:
                await self.follow_route(route, fuel_guard=True)
            except (FuelRouteInfeasible, RouteUnavailable) as error:
                self.log(
                    f"Rota para {station} deixou de ser segura após alteração da rede: {error}"
                )
                attempted.add(station)
                continue

            refueled = await self.refuel_at_station()
            if refueled:
                self.fuel_stranded = False
            return refueled


    # ------------------------------------------------------------------
    # Contract Net (participante): cfp -> propose/refuse -> accept/reject
    # ------------------------------------------------------------------

    def proposal_is_active(self):
        """True se a ambulância tem uma proposta pendente ainda válida.

        Returns:
            bool: True se há proposta pendente ainda válida.
        """
        return (
            self.proposal is not None
            and self.world.now() < self.proposal["expires_at"]
        )

    def plan_mission(self, payload, origin):
        """Verifica se a missão é possível a partir de origin, sem se mover.

        Devolve (plano, None) ou (None, motivo). O plano indica se é preciso
        abastecer antes e o tempo estimado até chegar ao local (eta_min).

        Args:
            payload (dict): Pedido de resgate (cfp).
            origin (str): Nó de onde a ambulância parte.

        Returns:
            tuple[dict | None, str | None]: Plano (se é preciso abastecer antes e o tempo
                estimado de chegada) e None, ou None e o motivo da recusa.
        """
        if payload["people"] > self.capacity:
            return None, "capacity_exceeded"

        destination = payload["destination"]
        severity = payload["severity"]
        hospital = payload["hospital"]

        if severity == 2 and not self.hospital_transport_enabled:
            return None, "hospital_transport_disabled"

        route_to_hospital, distance_to_hospital = [], 0.0
        if severity == 2:
            route_to_hospital, distance_to_hospital = self.calculate_route(
                destination, hospital
            )
            if route_to_hospital is None:
                return None, "no_route_to_hospital"

        final_destination = hospital if severity == 2 else destination

        route_to_scene, distance_to_scene = self.calculate_route(origin, destination)
        if route_to_scene is None:
            return None, "no_route_to_rescue"

        # Distância percorrida antes de chegar ao local (inclui o desvio
        # para abastecer, se for preciso)
        needs_refuel = False
        distance_before_scene = 0.0
        start = origin
        required = 0.0

        if self.fuel_enabled:
            station_after, _, distance_after = self.nearest_fueling_station(
                final_destination
            )
            if station_after is None:
                return None, "no_fueling_station_after_mission"
            reserve_after_mission = (
                self.route_fuel(distance_after) * (1 + FUEL_SAFETY_MARGIN)
            )
            reserve_to_hospital = (
                self.route_fuel(distance_to_hospital + self.longest_edge(route_to_hospital))
                * (1 + FUEL_SAFETY_MARGIN)
            ) if severity == 2 else 0.0
            required = (
                self.route_fuel(distance_to_scene + self.longest_edge(route_to_scene))
                * (1 + FUEL_SAFETY_MARGIN)
                + reserve_to_hospital
                + reserve_after_mission
            )

            if self.fuel_remaining + 1e-9 < required:
                # Tem de abastecer primeiro na estação mais próxima
                station, _, distance_to_station = self.nearest_fueling_station(origin)
                if station is None or (
                    self.fuel_remaining + 1e-9
                    < self.route_fuel(distance_to_station) * (1 + FUEL_SAFETY_MARGIN)
                ):
                    return None, "insufficient_fuel_to_refuel"
                needs_refuel = True
                distance_before_scene = distance_to_station
                start = station
                route_to_scene, distance_to_scene = self.calculate_route(
                    station, destination
                )
                if route_to_scene is None:
                    return None, "no_route_to_rescue"
                required = (
                    self.route_fuel(distance_to_scene + self.longest_edge(route_to_scene))
                    * (1 + FUEL_SAFETY_MARGIN)
                    + reserve_to_hospital
                    + reserve_after_mission
                )
                if required > self.fuel_capacity + 1e-9:
                    return None, "mission_exceeds_fuel_capacity"

            if required > self.fuel_capacity + 1e-9:
                return None, "mission_exceeds_fuel_capacity"

        eta_min = (distance_before_scene + distance_to_scene) / self.speed_kmh * 60
        if needs_refuel:
            eta_min += AMBULANCE_REFUEL_TIME_MIN
        return {
            "needs_refuel": needs_refuel,
            "start": start,
            "route_to_scene": route_to_scene,
            "route_to_hospital": route_to_hospital,
            "required_fuel": required,
            "distance_to_hospital": distance_to_hospital,
            "reserve_after_mission": reserve_after_mission if self.fuel_enabled else 0.0,
            "eta_min": round(eta_min, 2),
        }, None

    async def broadcast_status(self, behaviour, status):
        """Avisa todos os DPs (FIPA inform) de que ficou ocupada ou livre.

        Args:
            behaviour (Behaviour): Comportamento SPADE que está a tratar a mensagem e envia as
                respostas.
            status (str): Estado a comunicar: available ou busy.
        """
        if status == "available" and self.fuel_stranded:
            status = "out_of_service"
        elif (
            status == "available"
            and self.temp_unavailable_until
            and self.world.now() < self.temp_unavailable_until
        ):
            status = "unavailable"
        occupied = status != "available"
        payload = {
            "ambulance_id": str(self.jid),
            "status": status,
            "current_location": self.node,
            "capacity": self.capacity,
            "current_load": 0,
            "reserved_capacity": self.capacity if occupied else 0,
            "available_capacity": 0 if occupied else self.capacity,
            "sim_time": self.world.now(),
        }
        for dp in sorted(self.directory.get("dps", {}).values()):
            try:
                await self.send_message(
                    behaviour, receiver=dp, performative="inform",
                    message_type="ambulance_status_update", payload=payload
                )
            except Exception as error:
                self.log(f"Erro ao enviar estado a {dp}: {error}")
        self.event("ambulance_status_broadcast", status=status, node=self.node)

    async def send_assignment_response(
        self, behaviour, receiver, payload, status, reason=None, eta_min=None
    ):
        """Resposta ao cfp: propose (status proposed) ou refuse (rejected).

        Args:
            behaviour (Behaviour): Comportamento SPADE que está a tratar a mensagem e envia as
                respostas.
            receiver (str): Endereço do DP.
            payload (dict): Pedido de resgate (cfp).
            status (str): Estado da resposta: proposed ou rejected.
            reason (str | None): Motivo da recusa.
            eta_min (float | None): Tempo estimado de chegada, em minutos.
        """
        response = {
            "rescue_id": payload["rescue_id"],
            "assignment_id": payload["assignment_id"],
            "ambulance_id": str(self.jid),
            "attempt": payload["attempt"],
            "status": status,
            "reason": reason,
            "eta_min": eta_min,
        }
        self.answered_assignments.add(payload["assignment_id"])
        await self.send_message(
            behaviour, receiver=receiver,
            performative=performative_for("rescue_assignment_response", status),
            message_type="rescue_assignment_response", payload=response
        )

    async def expire_stale_proposal(self, behaviour):
        """Cancela a proposta pendente se já passou o prazo.

        Args:
            behaviour (Behaviour): Comportamento SPADE que está a tratar a mensagem e envia as
                respostas.
        """
        proposal = self.proposal
        if proposal is not None and self.world.now() >= proposal["expires_at"]:
            assignment_id = proposal["assignment_id"]
            self.proposal = None
            self.event("rescue_proposal_expired", assignment_id=assignment_id)
            await self.broadcast_status(behaviour, "available")

    async def handle_rescue_assignment(self, message, behaviour):
        """Recebe um cfp de resgate e responde com propose (ETA) ou refuse.

        Args:
            message (dict): Mensagem recebida, já descodificada.
            behaviour (Behaviour): Comportamento SPADE que está a tratar a mensagem e envia as
                respostas.
        """
        payload = message["payload"]
        receiver = message["sender"]
        await self.expire_stale_proposal(behaviour)

        if (
            self.temp_unavailable_until
            and self.world.now() < self.temp_unavailable_until
        ):
            await self.send_assignment_response(
                behaviour, receiver, payload, "rejected",
                "ambulance_temporarily_unavailable"
            )
            return

        if self.fuel_stranded:
            await self.send_assignment_response(
                behaviour, receiver, payload, "rejected", "ambulance_out_of_service"
            )
            return

        if self.busy:
            await self.send_assignment_response(
                behaviour, receiver, payload, "rejected", "ambulance_busy"
            )
            return

        # Já propôs a outro DP e ainda espera resposta: não se compromete duas vezes
        if self.proposal_is_active():
            await self.send_assignment_response(
                behaviour, receiver, payload, "rejected", "ambulance_committed"
            )
            return

        plan, reason = self.plan_mission(payload, self.node)
        if plan is None:
            cooldown = 0.0
            if reason in {"no_route_to_rescue", "no_route_to_hospital"}:
                cooldown = AMBULANCE_ROUTE_REFUSAL_COOLDOWN_MIN
            elif reason in {
                "insufficient_fuel_to_refuel",
                "no_fueling_station_after_mission",
            }:
                cooldown = AMBULANCE_FUEL_REFUSAL_COOLDOWN_MIN

            if cooldown > 0:
                self.temp_unavailable_until = max(
                    self.temp_unavailable_until,
                    self.world.now() + cooldown,
                )
                self.temp_unavailable_reason = reason
                self.event(
                    "ambulance_temporarily_unavailable",
                    reason=reason,
                    cooldown_min=cooldown,
                    unavailable_until=self.temp_unavailable_until,
                )
                await self.broadcast_status(behaviour, "unavailable")

            await self.send_assignment_response(
                behaviour, receiver, payload, "rejected", reason
            )
            return

        self.proposal = {
            "assignment_id": payload["assignment_id"],
            "dp": receiver,
            "payload": payload.copy(),
            "expires_at": self.world.now() + AMBULANCE_PROPOSAL_HOLD_MIN,
        }
        # Avisa os DPs (estado "reserved") para deixarem de considerar esta
        # ambulância livre enquanto a proposta aguarda adjudicação.
        await self.broadcast_status(behaviour, "reserved")
        await self.send_assignment_response(
            behaviour, receiver, payload, "proposed", eta_min=plan["eta_min"]
        )
        self.event(
            "rescue_proposal_sent",
            rescue_id=payload["rescue_id"],
            assignment_id=payload["assignment_id"],
            eta_min=plan["eta_min"],
            needs_refuel=plan["needs_refuel"],
        )

    async def handle_rescue_award(self, message, behaviour):
        """accept_proposal -> inicia a missão; reject_proposal -> fica livre.

        Args:
            message (dict): Mensagem recebida, já descodificada.
            behaviour (Behaviour): Comportamento SPADE que está a tratar a mensagem e envia as
                respostas.
        """
        payload = message["payload"]
        sender = message["sender"]
        assignment_id = payload["assignment_id"]
        await self.expire_stale_proposal(behaviour)

        matches = (
            self.proposal is not None
            and self.proposal["assignment_id"] == assignment_id
            and self.proposal["dp"] == sender
            and self.world.now() < self.proposal["expires_at"]
        )

        if message["performative"] == "reject_proposal":
            if matches:
                self.proposal = None
                await self.broadcast_status(behaviour, "available")
            self.event("rescue_proposal_rejected", assignment_id=assignment_id)
            return

        # accept_proposal
        if not matches or self.busy:
            # A proposta já não é válida (foi substituída ou está ocupada):
            # informa o DP com failure para as pessoas voltarem à fila.
            await self.send_message(
                behaviour, receiver=sender, performative="failure",
                message_type="rescue_completed",
                payload={
                    "rescue_id": payload["rescue_id"],
                    "assignment_id": assignment_id,
                    "ambulance_id": str(self.jid),
                    "severity": payload["severity"],
                    "people": payload["people"],
                    "destination": payload["destination"],
                    "result": "mission_failed",
                    "sim_time": self.world.now(),
                }
            )
            self.event("rescue_award_too_late", assignment_id=assignment_id)
            return

        cfp_payload = self.proposal["payload"]
        self.proposal = None
        self.busy = True
        self.active_assignment = cfp_payload
        await self.broadcast_status(behaviour, "occupied")

        # A missão decorre em background para o MessageListener continuar
        # a receber mensagens (e a recusar cfp's com "ambulance_busy").
        self.rescue_task = asyncio.create_task(
            self._run_rescue_assignment(cfp_payload.copy(), sender, behaviour)
        )

    async def _run_rescue_assignment(self, payload, receiver, behaviour):
        """Executa a missão sem bloquear o ciclo de receção de mensagens.

        Args:
            payload (dict): Missão adjudicada.
            receiver (str): Endereço do DP.
            behaviour (Behaviour): Comportamento SPADE que está a tratar a mensagem e envia as
                respostas.
        """
        self.mission_behaviour = behaviour
        try:
            await self._execute_rescue_assignment(payload, receiver, behaviour)
        finally:
            self.busy = False
            self.active_assignment = None
            self.rescue_task = None
            try:
                await self.broadcast_status(
                    behaviour,
                    "out_of_service" if self.fuel_stranded else "available",
                )
            except Exception as error:
                self.log(f"Erro ao anunciar disponibilidade: {error}")

    async def follow_route_safely(self, destination, reserve_fuel=0.0):
        """Percorre até ao destino recalculando a rota e protegendo a reserva.

        Se uma alteração da rede tornar a rota insegura por combustível,
        tenta abastecer antes de continuar. Não inicia um segmento sem margem
        suficiente para completar a rota e preservar a reserva indicada.

        Args:
            destination (str): Nó de chegada.
            reserve_fuel (float): Combustível a guardar depois de chegar.

        Raises:
            FuelRouteInfeasible: Se a rota não puder ser feita com a reserva de combustível.
            RouteUnavailable: Se não existir rota conhecida até ao destino.
        """
        while self.node != destination:
            route, _ = self.calculate_route(self.node, destination)
            if route is None:
                raise RouteUnavailable(
                    f"Sem rota conhecida de {self.node} para {destination}"
                )
            try:
                if self.fuel_enabled:
                    await self.follow_route(
                        route,
                        reserve_fuel=reserve_fuel,
                        fuel_guard=True,
                    )
                else:
                    await self.follow_route(route)
            except FuelRouteInfeasible:
                # Com o depósito já cheio, abastecer não resolve: o percurso é
                # impossível (sem isto ficava num ciclo infinito a "ir" para a
                # estação onde já está, e a simulação bloqueava).
                if self.fuel_remaining >= self.fuel_capacity - 1e-9:
                    raise FuelRouteInfeasible(
                        f"Mesmo com o depósito cheio não há combustível para chegar a {destination}"
                    )
                self.event(
                    "ambulance_fuel_recovery_started",
                    node=self.node,
                    destination=destination,
                    fuel_remaining=self.fuel_remaining,
                )
                if not await self.travel_to_nearest_fueling_station():
                    raise FuelRouteInfeasible(
                        f"Não existe abastecimento seguro em {self.node}"
                    )
                # Depois de abastecer, volta a calcular a rota a partir
                # da localização atual e tenta concluir o percurso.
                continue

    async def _execute_rescue_assignment(self, payload, receiver, behaviour):
        """Prepara (abastece se preciso) e executa uma missão já adjudicada.

        Args:
            payload (dict): Missão adjudicada.
            receiver (str): Endereço do DP.
            behaviour (Behaviour): Comportamento SPADE que está a tratar a mensagem e envia as
                respostas.

        Raises:
            FuelRouteInfeasible: Se a rota não puder ser feita com a reserva de combustível.
            RouteUnavailable: Se não existir rota conhecida até ao destino.
            RuntimeError: Se a missão deixar de ser possível, mesmo depois de abastecer.
        """
        destination = payload["destination"]
        severity = payload["severity"]

        mission_reported = False
        try:
            plan, reason = self.plan_mission(payload, self.node)
            if plan is None:
                raise RuntimeError(f"Missão deixou de ser possível: {reason}")

            if plan["needs_refuel"]:
                self.log(
                    f"Combustível insuficiente para a missão "
                    f"({self.fuel_remaining:.2f} < {plan['required_fuel']:.2f}). "
                    "A abastecer primeiro."
                )
                if not await self.travel_to_nearest_fueling_station():
                    raise RuntimeError("Não foi possível abastecer antes da missão")
                plan, reason = self.plan_mission(payload, self.node)
                if plan is None or plan["needs_refuel"]:
                    raise RuntimeError(
                        f"Missão impossível depois de abastecer: {reason}"
                    )

            self.log(
                f"Missão {payload['rescue_id']} iniciada | destino: {destination} | "
                f"pessoas: {payload['people']} | gravidade: {severity}"
            )
            self.event(
                "rescue_mission_started",
                rescue_id=payload["rescue_id"],
                assignment_id=payload["assignment_id"],
                destination=destination, severity=severity,
                people=payload["people"], required_fuel=plan["required_fuel"],
            )

            reserve_before_scene = plan.get("reserve_after_mission", 0.0)
            if severity == 2 and self.fuel_enabled:
                reserve_before_scene += (
                    self.route_fuel(plan.get("distance_to_hospital", 0.0))
                    * (1 + FUEL_SAFETY_MARGIN)
                )
            await self.follow_route_safely(
                destination,
                reserve_fuel=reserve_before_scene,
            )
            arrived_at = self.world.now()
            self.event(
                "rescue_scene_reached",
                rescue_id=payload["rescue_id"],
                assignment_id=payload["assignment_id"],
                people=payload["people"],
                severity=severity,
            )

            assistance_time = payload["people"] * self.assistance_min_per_person
            self.log(
                f"A prestar assistência a {payload['people']} pessoas | "
                f"tempo: {assistance_time:.1f} min"
            )
            await asyncio.sleep(self.world.sim_to_real(assistance_time))

            if severity == 2:
                route_to_hospital, _ = self.calculate_route(
                    self.node, payload["hospital"]
                )
                if route_to_hospital is None:
                    raise RouteUnavailable(
                        f"Sem rota conhecida de {self.node} para {payload['hospital']}"
                    )
                station_after, _, distance_after = self.nearest_fueling_station(
                    payload["hospital"]
                )
                if self.fuel_enabled and station_after is None:
                    raise FuelRouteInfeasible(
                        "Não existe estação alcançável depois do hospital"
                    )
                reserve_after_hospital = (
                    self.route_fuel(distance_after) * (1 + FUEL_SAFETY_MARGIN)
                    if self.fuel_enabled else 0.0
                )
                await self.follow_route_safely(
                    payload["hospital"],
                    reserve_fuel=reserve_after_hospital,
                )
                result = "transport_completed"
                self.log(
                    f"Resgate concluído | {payload['people']} pessoas "
                    f"transportadas para o hospital em {self.node}"
                )
            else:
                result = "assistance_completed"
                self.log(
                    f"Assistência concluída em {self.node} | {payload['people']} pessoas"
                )

            completed_payload = {
                "rescue_id": payload["rescue_id"],
                "assignment_id": payload["assignment_id"],
                "ambulance_id": str(self.jid),
                "severity": severity,
                "people": payload["people"],
                "destination": destination,
                "result": result,
                "sim_time": self.world.now(),
                "arrived_at": arrived_at,
            }
            await self.send_message(
                behaviour, receiver=receiver, performative="inform",
                message_type="rescue_completed", payload=completed_payload
            )
            mission_reported = True
            # O sim_time já é registado pelo EventLog; retirá-lo evita o erro
            # "got multiple values for argument 'sim_time'".
            event_data = {
                key: value for key, value in completed_payload.items()
                if key != "sim_time"
            }
            self.event(
                "rescue_completed", **event_data,
                final_location=self.node, fuel_remaining=self.fuel_remaining
            )

            # Depois da missão, só regressa a uma estação se o combustível
            # estiver abaixo do limiar; caso contrário fica disponível.
            refuel_limit = AMBULANCE_REFUEL_THRESHOLD * self.fuel_capacity
            if self.fuel_enabled and self.fuel_remaining < refuel_limit:
                self.log(
                    "Missão concluída com pouco combustível "
                    f"({self.fuel_remaining:.1f} < {refuel_limit:.1f}). "
                    "A deslocar-se para a estação de abastecimento mais próxima."
                )

                refueled = await self.travel_to_nearest_fueling_station()

                if not refueled:
                    self.log(
                        "Aviso: não foi possível reabastecer "
                        "depois da missão."
                    )

        except Exception as error:
            self.log(f"Erro durante a missão {payload['rescue_id']}: {error}")
            self.event(
                "rescue_execution_error",
                rescue_id=payload["rescue_id"],
                assignment_id=payload["assignment_id"],
                error=str(error),
            )
            # Missão adjudicada mas não concluída: avisa o DP (FIPA failure)
            # para as pessoas voltarem à fila.
            if not mission_reported:
                await self.send_message(
                    behaviour, receiver=receiver, performative="failure",
                    message_type="rescue_completed",
                    payload={
                        "rescue_id": payload["rescue_id"],
                        "assignment_id": payload["assignment_id"],
                        "ambulance_id": str(self.jid),
                        "severity": severity,
                        "people": payload["people"],
                        "destination": destination,
                        "result": "mission_failed",
                        "sim_time": self.world.now(),
                    }
                )

    async def follow_route(self, route, reserve_fuel=0.0, fuel_guard=False):
        """Percorre uma rota, recalculando-a quando uma estrada fecha.

        Quando fuel_guard=True, antes de cada segmento confirma que existe
        combustível para a rota restante, a reserva da missão e uma margem
        para uma possível interrupção a meio do próximo segmento.

        Args:
            route (list[str]): Nós da rota, pela ordem.
            reserve_fuel (float): Combustível a guardar depois de chegar.
            fuel_guard (bool): Se deve confirmar o combustível antes de cada estrada.

        Raises:
            FuelRouteInfeasible: Se a rota não puder ser feita com a reserva de combustível.
            RuntimeError: Se não houver rota conhecida até ao destino.
            RouteUnavailable: Se não existir rota conhecida até ao destino.
        """
        if not route:
            return

        destination = route[-1]
        remaining = list(route[1:])

        while self.node != destination:
            if fuel_guard:
                guarded_path, remaining_distance = self.calculate_route(
                    self.node, destination
                )
                if guarded_path is None:
                    raise RouteUnavailable(
                        f"sem rota conhecida até {destination} a partir de {self.node}"
                    )
                if len(guarded_path) < 2:
                    break
                next_node = guarded_path[1]
                edge = self.world._key(self.node, next_node)
                if self.world.is_blocked(self.node, next_node):
                    road_id = f"{edge[0]}-{edge[1]}"
                    self.known_roads[road_id] = "blocked"
                    self.event(
                        "ambulance_road_blocked",
                        road_id=road_id,
                        current_node=self.node,
                        destination=destination,
                    )
                    await self.share_road_status(
                        self.mission_behaviour, road_id, "blocked", "ambulance"
                    )
                    continue
                edge_distance = self.world.edges[edge]
                # A distância da rota já inclui a primeira aresta. Soma-se
                # mais uma aresta para cobrir a ida/volta parcial num corte.
                guarded_fuel = self.route_fuel(
                    remaining_distance + edge_distance
                ) * (1 + FUEL_SAFETY_MARGIN) + reserve_fuel
                if self.fuel_enabled and self.fuel_remaining + 1e-9 < guarded_fuel:
                    raise FuelRouteInfeasible(
                        f"necessário {guarded_fuel:.2f}, disponível {self.fuel_remaining:.2f}"
                    )
                remaining = guarded_path[1:]
            else:
                if not remaining:
                    path, _ = self.calculate_route(self.node, destination)
                    if path is None:
                        raise RuntimeError(
                            f"Sem rota conhecida de {self.node} para {destination}"
                        )
                    remaining = path[1:]
                next_node = remaining[0]
                edge = self.world._key(self.node, next_node)

                if self.world.is_blocked(self.node, next_node):
                    road_id = f"{edge[0]}-{edge[1]}"
                    self.known_roads[road_id] = "blocked"
                    self.log(
                        f"Estrada {road_id} cortada! A recalcular percurso a "
                        f"partir de {self.node}"
                    )
                    self.event(
                        "ambulance_road_blocked",
                        road_id=road_id,
                        current_node=self.node,
                        destination=destination
                    )
                    await self.share_road_status(
                        self.mission_behaviour, road_id, "blocked", "ambulance"
                    )
                    remaining = []
                    continue

                edge_distance = self.world.edges[edge]
                fuel_needed = self.route_fuel(edge_distance)
                if self.fuel_enabled and self.fuel_remaining + 1e-9 < fuel_needed:
                    raise FuelRouteInfeasible(
                        f"combustível insuficiente para o segmento {self.node}-{next_node}"
                    )

            moved = await move_road_edge(
                self, next_node, speed_kmh=self.speed_kmh,
                fuel_enabled=self.fuel_enabled, fuel_per_km=self.fuel_per_km,
                fuel_attribute="fuel_remaining",
                movement_event="ambulance_movement",
                fuel_event="ambulance_fuel_consumed",
            )
            if moved is None:
                road_id = f"{edge[0]}-{edge[1]}"
                self.known_roads[road_id] = "blocked"
                self.event(
                    "ambulance_road_blocked",
                    road_id=road_id,
                    current_node=self.node,
                    destination=destination,
                    midway=True,
                )
                await self.share_road_status(
                    self.mission_behaviour, road_id, "blocked", "ambulance"
                )
                remaining = []
                continue

            if not fuel_guard and remaining:
                remaining.pop(0)

