"""Agente Scout: drone de reconhecimento com arquitetura BDI.

Percorre a ilha à procura de estradas cortadas ou reabertas, escolhe as
estradas a ver pelo plano AgentSpeak (scout.asl) e pede votos aos outros agentes.
"""

import os
import math
import asyncio
import agentspeak as asp
from spade_bdi.bdi import BDIAgent
from support.base import BaseAgent
from support.voting import borda_scores
from dataclasses import dataclass, field
from spade.behaviour import OneShotBehaviour
from spade_bdi.bdi_behaviour import BDIBehaviour
from config import (COURIER_PERIOD_MIN,TRANSPORT_TYPES,BATTERY_SAFETY_MARGIN,SCOUT_VISION_RADIUS_KM,SCOUT_RECHARGE_TIME_MIN,SCOUT_VOTE_PERIOD_MIN,SCOUT_VOTE_MAX_ROADS,SCOUT_VOTE_RECHECK_MIN)

@dataclass
class ScoutBeliefs:
    """Representação explícita das crenças atuais do Scout (BDI).

    Attributes:
        position (tuple | None): Posição (x, y) do Scout.
        node (str | None): Nó do mapa mais próximo.
        battery_remaining (float): Bateria restante.
        known_roads (dict): Estado das estradas conhecidas, por road_id.
        unreachable_roads (set): Estradas que não consegue visitar.
        assigned_roads (set): Estradas atribuídas ao Scout.
        inspection_round (int): Número da volta de inspeção.
        periodic (bool): Se as voltas se repetem (cenário dinâmico).
        voted_roads (dict): Pontos de Borda de cada estrada votada.
    """
    position: tuple | None = None
    node: str | None = None
    battery_remaining: float = 0.0
    known_roads: dict = field(default_factory=dict)
    unreachable_roads: set = field(default_factory=set)
    assigned_roads: set = field(default_factory=set)
    inspection_round: int = 1
    periodic: bool = False
    # Resultado da votação: road_id -> pontos de Borda (estradas pedidas pelos outros)
    voted_roads: dict = field(default_factory=dict)


@dataclass
class ScoutIntention:
    """A ação que o Scout decidiu executar neste ciclo de deliberação.

    Attributes:
        action (str): Ação escolhida (por exemplo, inspect, recharge ou finish).
        target (tuple | None): Estrada alvo da ação, se houver.
        voted (bool): Se o alvo veio da votação.
    """
    action: str
    target: tuple | None = None
    # True quando o alvo veio da votação (pode ter de ser visto outra vez)
    voted: bool = False


# Plano BDI do Scout, em AgentSpeak (ver o ficheiro para as regras)
ASL_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "scout.asl")
# Tempo real máximo à espera da decisão do motor AgentSpeak
BDI_DECISION_TIMEOUT_S = 5.0


class PacedBDIBehaviour(BDIBehaviour):
    """O ciclo BDI do spade-bdi, com uma pausa curta quando não há nada para
    tratar (o original corre sem parar e roubava tempo aos outros agentes).
    """
    async def run(self):
        """Corre um ciclo BDI e faz uma pausa curta se não houver nada a tratar.

        Overrides:
            BDIBehaviour.run
        """
        await super().run()
        if not self.agent.bdi_intention_buffer:
            await asyncio.sleep(0.005)


class ScoutAgent(BaseAgent, BDIAgent):
    """Drone de reconhecimento BDI (biblioteca spade-bdi, plano em scout.asl).

    O agente Python perceciona o mundo (posição, bateria, estradas, votos) e
    passa-o como crenças ao motor AgentSpeak; o plano em scout.asl escolhe a
    intenção (.intend), que o agente depois executa (voar, observar, recarregar).

    Beliefs: posição, bateria, estradas conhecidas, estradas por inspecionar e
             o resultado da votação (estradas que os outros agentes pediram).
    Desires: manter bateria suficiente, verificar as estradas mais votadas,
             inspecionar estradas e manter a cobertura periódica quando o
             cenário é dinâmico.
    Intentions: recarregar, inspecionar uma estrada (votada ou da volta),
                iniciar nova volta ou terminar a vistoria.

    Attributes:
        SERVICE (str): Serviço anunciado no DF.
        NEEDS (tuple): Serviços que procura no DF.
        world (World): Mundo partilhado.
        node (str | None): Nó do mapa mais próximo.
        directory (dict | None): Diretório com os endereços dos outros agentes.
        message_handlers (dict): Função que trata cada tipo de mensagem.
        bdi_decision (tuple | None): Última decisão do motor AgentSpeak (ação e alvo).
        percepts (dict): Crenças atualmente no motor AgentSpeak.
        edge_list (list): Estradas do mapa, ordenadas.
        speed_kmh (float): Velocidade do drone, em km/h.
        battery_capacity (float): Capacidade da bateria.
        battery_per_km (float): Bateria gasta por km.
        battery_remaining (float): Bateria restante.
        battery_enabled (bool): Se a bateria é gerida neste cenário.
        known_roads (dict): Estado das estradas que conhece, por road_id.
        unreachable_roads (set): Estradas que não consegue visitar.
        position (tuple | None): Posição (x, y) do Scout.
        periodic (bool): Se as voltas se repetem (cenário dinâmico).
        round (int): Número da volta atual.
        seen_in_round (set): Estradas já vistas na volta atual.
        beliefs (ScoutBeliefs): Crenças atuais.
        desires (list): Desejos atuais.
        intention (ScoutIntention | None): Intenção atual.
        exploring (bool): Se a vistoria está a decorrer.
        vote_counter (int): Número de votações já pedidas.
        vote_id (str | None): Identificador da votação atual.
        ballots (dict): Votos recebidos na votação atual.
        voted_roads (dict): Pontos de Borda de cada estrada votada.
        last_seen (dict): Minuto simulado em que cada estrada foi vista pela última vez.
        vote_requested_at (float): Minuto simulado do último pedido de votos.
        my_roads (set): Estradas atribuídas a este Scout.
    """

    SERVICE = "scout"  # serviço anunciado no DF (páginas amarelas)
    # Procura no DF: armazéns (recarregar), os outros scouts (dividir as
    # estradas) e quem vota / recebe avisos de estradas (DPs, camiões, ambulâncias)
    NEEDS = ("warehouse", "dp", "truck", "ambulance", "scout")

    def __init__(self, jid, password, world, node, directory):
        """Cria o Scout com a bateria cheia e as crenças vazias.

        Args:
            jid (str): Endereço XMPP do agente.
            password (str): Palavra-passe do agente no servidor XMPP.
            world (World): Mundo partilhado.
            node (str): Nó do mapa onde o Scout começa.
            directory (dict): Diretório com o endereço do DF.
        """
        # O mesmo que BaseAgent.__init__, mas o agente SPADE é criado pelo
        # BDIAgent (que carrega o plano scout.asl e o comportamento BDI)
        self.world = world
        self.node = node
        self.directory = directory
        self.message_handlers = {}
        self.bdi_decision = None
        self.percepts = {}
        self.edge_list = sorted(world.edges)
        BDIAgent.__init__(self, jid, password, ASL_PATH)

        drone = TRANSPORT_TYPES["drone"]
        self.speed_kmh = drone["speed_kmh"]
        self.battery_capacity = drone["battery_max"]
        self.battery_per_km = drone["battery_per_km"]
        self.battery_remaining = self.battery_capacity
        self.battery_enabled = getattr(world, "drone_battery_enabled", False)

        # Conhecimento do Scout: road_id -> "clear" | "blocked".
        self.known_roads = {}
        self.unreachable_roads = set()
        self.position = None

        # Cenário dinâmico: repetir a vistoria e detetar alterações nas estradas.
        self.periodic = getattr(world, "periodic_scouts_enabled", False)
        self.round = 1
        self.seen_in_round = set()

        # Estado BDI explícito. É atualizado no início de cada deliberação.
        self.beliefs = ScoutBeliefs(
            battery_remaining=self.battery_remaining,
            periodic=self.periodic,
        )
        self.desires = []
        self.intention = None

        # Votação: o Scout pede votos e soma-os (Borda) nas suas crenças
        self.exploring = False
        self.vote_counter = 0
        self.vote_id = None
        self.ballots = {}
        self.voted_roads = {}
        self.last_seen = {}
        self.vote_requested_at = 0.0
        self.my_roads = set()

    # ------------------------------------------------------------ geometria

    @staticmethod
    def road_id(edge):
        """Identificador de uma estrada.

        Args:
            edge (tuple[str, str]): Estrada, como par de nós.

        Returns:
            str: Texto "N1-N2".
        """
        return f"{edge[0]}-{edge[1]}"

    def road_midpoint(self, edge):
        """Ponto médio de uma estrada.

        Args:
            edge (tuple[str, str]): Estrada, como par de nós.

        Returns:
            tuple[float, float]: Ponto (x, y).
        """
        (x1, y1), (x2, y2) = self.world.nodes[edge[0]], self.world.nodes[edge[1]]
        return ((x1 + x2) / 2, (y1 + y2) / 2)

    def nearest_node(self, point):
        """Nó do mapa mais próximo de um ponto.

        Args:
            point (tuple[float, float]): Ponto do mapa, como (x, y).

        Returns:
            str: Nó mais próximo.
        """
        return min(
            self.world.nodes,
            key=lambda n: math.dist(point, self.world.nodes[n])
        )

    def nearest_warehouse(self, point):
        """Armazém mais próximo de um ponto.

        Args:
            point (tuple[float, float]): Ponto do mapa, como (x, y).

        Returns:
            tuple[str | None, float]: Armazém e distância (km); (None, inf) se não houver
                armazéns.
        """
        warehouses = list(self.directory.get("warehouses", {}).keys())
        if not warehouses:
            return None, float("inf")
        best = min(warehouses, key=lambda w: math.dist(point, self.world.nodes[w]))
        return best, math.dist(point, self.world.nodes[best])

    def battery_for(self, km):
        """Bateria necessária para voar uma distância, com a margem de segurança.

        Args:
            km (float): Distância, em km.

        Returns:
            float: Bateria necessária.
        """
        return km * self.battery_per_km * (1 + BATTERY_SAFETY_MARGIN)

    # ------------------------------------------------------------ zonas

    def assigned_roads(self):
        """Divide as estradas entre os Scouts por faixas oeste -> este.

        Returns:
            set[tuple[str, str]]: Estradas atribuídas a este Scout.
        """
        roads = sorted(
            self.world.edges,
            key=lambda e: (self.road_midpoint(e)[0], self.road_midpoint(e)[1])
        )
        scouts = list(self.directory.get("scouts", []))
        me = str(self.jid)
        if me not in scouts or len(scouts) <= 1:
            return set(roads)
        i, n = scouts.index(me), len(scouts)
        start = round(i * len(roads) / n)
        end = round((i + 1) * len(roads) / n)
        return set(roads[start:end])

    # ------------------------------------------------------------ BDI

    def update_beliefs(self, assigned_roads):
        """Atualiza as crenças com o estado observado pelo próprio agente.

        Args:
            assigned_roads (set[tuple[str, str]]): Estradas (arestas) atribuídas a este Scout.
        """
        self.beliefs.position = self.position
        self.beliefs.node = self.node
        self.beliefs.battery_remaining = self.battery_remaining
        self.beliefs.known_roads = dict(self.known_roads)
        self.beliefs.unreachable_roads = set(self.unreachable_roads)
        self.beliefs.assigned_roads = set(assigned_roads)
        self.beliefs.inspection_round = self.round
        self.beliefs.periodic = self.periodic
        self.beliefs.voted_roads = dict(self.voted_roads)

    def available_targets(self, assigned_roads):
        """Obtém estradas ainda não observadas na volta/campanha atual.

        Args:
            assigned_roads (set[tuple[str, str]]): Estradas (arestas) atribuídas a este Scout.

        Returns:
            list[tuple[str, str]]: Estradas por observar.
        """
        if self.periodic:
            return [
                edge for edge in assigned_roads
                if self.road_id(edge) not in self.seen_in_round
                and edge not in self.unreachable_roads
            ]
        return [
            edge for edge in assigned_roads
            if self.road_id(edge) not in self.known_roads
            and edge not in self.unreachable_roads
        ]

    # ------------------------------------------------------------ spade-bdi

    def add_behaviour(self, behaviour, template=None):
        """Acrescenta um comportamento, trocando o ciclo BDI original pelo PacedBDIBehaviour.

        Args:
            behaviour (Behaviour): Comportamento a acrescentar.
            template (Template | None): Filtro das mensagens que o comportamento recebe.

        Overrides:
            Agent.add_behaviour
        """
        # Troca o comportamento BDI do spade-bdi pela versão com pausa
        if type(behaviour) is BDIBehaviour:
            behaviour = PacedBDIBehaviour()
        super().add_behaviour(behaviour, template)

    def add_custom_actions(self, actions):
        """Acrescenta a ação .intend(Acao, Estrada) ao motor AgentSpeak.

        O plano scout.asl usa esta ação para comunicar a intenção escolhida.

        Args:
            actions (Actions): Ações do motor AgentSpeak, onde se acrescenta .intend.

        Overrides:
            BDIAgent.add_custom_actions
        """
        @actions.add(".intend", 2)
        def _intend(agent, term, intention):
            """Guarda a decisão do plano AgentSpeak.

            Args:
                agent (Agent): Agente AgentSpeak.
                term (Literal): Ação e alvo escolhidos.
                intention (Intention): Intenção em execução.

            Yields:
                Generator: Gerador vazio, como exige o motor.
            """
            action = str(asp.grounded(term.args[0], intention.scope))
            target = asp.grounded(term.args[1], intention.scope)
            self.bdi_decision = (action, target if isinstance(target, (int, float)) else None)
            yield

    def set_percept(self, name, *args):
        """Atualiza uma crença do motor AgentSpeak (substitui a anterior).

        Args:
            name (str): Nome da crença.
            *args (object): Argumentos da crença.
        """
        if self.percepts.get(name) == args:
            return
        if name in self.percepts:
            self.bdi.remove_belief(name, *self.percepts[name])
        self.bdi.set_belief(name, *args)
        self.percepts[name] = args

    def clear_percept(self, name):
        """Retira uma crença do motor AgentSpeak.

        Args:
            name (str): Nome da crença.
        """
        if name in self.percepts:
            self.bdi.remove_belief(name, *self.percepts.pop(name))

    def first_reachable(self, targets):
        """Devolve o primeiro alvo que se consegue visitar com a bateria cheia.

        Os alvos anteriores que não se conseguem visitar ficam marcados como
        inalcançáveis.

        Args:
            targets (list[tuple[str, str]]): Estradas candidatas, por ordem.

        Returns:
            tuple[str, str] | None: Primeira estrada alcançável, ou None.
        """
        for edge in targets:
            if self.battery_enabled and not self.reachable_with_full_battery(edge):
                self.unreachable_roads.add(edge)
                self.event("road_out_of_scout_range", road_id=self.road_id(edge),
                           reason="not_reachable_with_full_battery")
                continue
            return edge
        return None

    def perceive(self, assigned_roads, just_recharged):
        """Passa ao motor AgentSpeak o que o Scout sabe agora.

        Args:
            assigned_roads (set[tuple[str, str]]): Estradas (arestas) atribuídas a este Scout.
            just_recharged (bool): Se acabou de recarregar a bateria.
        """
        self.update_beliefs(assigned_roads)
        need = (lambda edge: round(self.battery_needed_for(self.position, edge), 3)) \
            if self.battery_enabled else (lambda edge: 0.0)
        self.set_percept("battery", round(self.battery_remaining, 3) if self.battery_enabled else 1e9)

        voted = self.first_reachable(self.voted_targets(assigned_roads))
        if voted is not None:
            self.set_percept("voted_target", self.edge_list.index(voted), need(voted))
        else:
            self.clear_percept("voted_target")

        targets = self.available_targets(assigned_roads)
        targets.sort(key=lambda edge: (math.dist(self.position, self.road_midpoint(edge)), edge))
        nearest = self.first_reachable(targets)
        if nearest is not None:
            self.set_percept("round_target", self.edge_list.index(nearest), need(nearest))
        else:
            self.clear_percept("round_target")

        for flag, on in (("just_recharged", just_recharged), ("periodic", self.periodic)):
            if on:
                self.set_percept(flag)
            else:
                self.clear_percept(flag)

    async def ask_bdi(self):
        """Pede ao motor AgentSpeak o objetivo !decide e espera pela intenção.

        Returns:
            tuple | None: Ação e alvo decididos, ou None se o motor não respondeu a tempo.
        """
        self.bdi_decision = None
        self.bdi_intention_buffer.append((
            asp.Trigger.addition, asp.GoalType.achievement,
            asp.Literal("decide"), asp.runtime.Intention(),
        ))
        waited = 0.0
        while self.bdi_decision is None and waited < BDI_DECISION_TIMEOUT_S:
            await asyncio.sleep(0.005)
            waited += 0.005
        return self.bdi_decision

    async def deliberate(self, assigned_roads, just_recharged=False):
        """Ciclo BDI: perceções -> plano AgentSpeak (scout.asl) -> intenção.

        Args:
            assigned_roads (set[tuple[str, str]]): Estradas (arestas) atribuídas a este Scout.
            just_recharged (bool): Se acabou de recarregar a bateria.

        Returns:
            ScoutIntention: Intenção escolhida.
        """
        while True:
            self.perceive(assigned_roads, just_recharged)
            decision = await self.ask_bdi()
            if decision is None:
                self.event("scout_bdi_no_decision")
                self.log("O motor BDI não respondeu; a terminar a vistoria.")
                decision = ("finish", None)
            action, target = decision
            edge = self.edge_list[int(target)] if target is not None else None

            if action == "unreachable":
                # Nem com a bateria cheia chega lá a partir daqui: descarta e
                # volta a decidir
                self.unreachable_roads.add(edge)
                self.voted_roads.pop(self.road_id(edge), None)
                self.event("road_out_of_scout_range", road_id=self.road_id(edge),
                           reason="insufficient_battery_after_recharge")
                continue
            if action == "inspect_voted":
                self.desires = ["verify_voted_roads"]
                self.intention = ScoutIntention("inspect_road", edge, voted=True)
            elif action == "inspect":
                self.desires = ["inspect_unobserved_roads"]
                self.intention = ScoutIntention("inspect_road", edge)
            elif action == "recharge":
                self.desires = ["preserve_battery"]
                self.intention = ScoutIntention("recharge")
            elif action == "new_round":
                self.desires = ["maintain_periodic_road_coverage"]
                self.intention = ScoutIntention("start_new_round")
            else:
                self.desires = ["complete_initial_road_survey"]
                self.intention = ScoutIntention("finish_survey")
            self._record_bdi_decision()
            return self.intention

    def voted_targets(self, assigned_roads):
        """Estradas votadas que ainda vale a pena ver, por pontos (Borda).
        Sem estradas a mudar, uma estrada já conhecida não precisa de ser
        vista outra vez; no cenário dinâmico, só se a última vez foi há mais
        de SCOUT_VOTE_RECHECK_MIN minutos.

        Args:
            assigned_roads (set[tuple[str, str]]): Estradas (arestas) atribuídas a este Scout.

        Returns:
            list[tuple[str, str]]: Estradas votadas a visitar, das mais para as menos votadas.
        """
        now = self.world.now()
        targets = []
        for edge in assigned_roads:
            road_id = self.road_id(edge)
            if road_id not in self.voted_roads or edge in self.unreachable_roads:
                continue
            if self.periodic:
                fresh = now - self.last_seen.get(road_id, float("-inf")) < SCOUT_VOTE_RECHECK_MIN
            else:
                fresh = road_id in self.known_roads
            if fresh:
                self.voted_roads.pop(road_id, None)
                continue
            targets.append(edge)
        targets.sort(key=lambda edge: (
            -self.voted_roads[self.road_id(edge)],
            math.dist(self.position, self.road_midpoint(edge)), edge,
        ))
        self.update_beliefs(assigned_roads)
        return targets

    def _record_bdi_decision(self):
        """Regista crenças, desejos e intenção para tornar o BDI observável."""
        target_id = (
            self.road_id(self.intention.target)
            if self.intention and self.intention.target else None
        )
        blocked_known = sum(
            1 for status in self.beliefs.known_roads.values()
            if status == "blocked"
        )
        self.event(
            "scout_bdi_decision",
            beliefs={
                "node": self.beliefs.node,
                "position": (
                    [round(v, 3) for v in self.beliefs.position]
                    if self.beliefs.position is not None else None
                ),
                "battery_remaining": round(self.beliefs.battery_remaining, 2),
                "known_roads": len(self.beliefs.known_roads),
                "known_blocked_roads": blocked_known,
                "unreachable_roads": len(self.beliefs.unreachable_roads),
                "inspection_round": self.beliefs.inspection_round,
                "voted_roads": len(self.beliefs.voted_roads),
            },
            desires=list(self.desires),
            intention=self.intention.action,
            target_road=target_id,
            voted=self.intention.voted,
            votes=(self.beliefs.voted_roads.get(target_id) if self.intention.voted else None),
            engine="spade-bdi (AgentSpeak)",
        )
        self.log(
            f"BDI | crenças: {len(self.beliefs.known_roads)} estradas conhecidas, "
            f"bateria {self.beliefs.battery_remaining:.1f}; "
            f"desejos: {', '.join(self.desires)}; "
            f"intenção: {self.intention.action}"
            + (f" ({target_id})" if target_id else "")
        )

    def complete_intention(self, outcome="completed"):
        """Regista o fim da intenção atual.

        Args:
            outcome (str): Resultado da intenção (por exemplo, completed).
        """
        if self.intention is not None:
            target_id = (
                self.road_id(self.intention.target)
                if self.intention.target else None
            )
            self.event(
                "scout_bdi_intention_completed",
                intention=self.intention.action,
                target_road=target_id,
                outcome=outcome,
            )
        self.intention = None

    # ------------------------------------------------------------ mensagens

    async def handle_road_report(self, message, behaviour):
        """Relatórios de outros (camiões, ambulâncias ou Scouts).

        Args:
            message (dict): Mensagem recebida, já descodificada.
            behaviour (Behaviour): Comportamento SPADE que está a tratar a mensagem e envia as
                respostas.
        """
        payload = message["payload"]
        road_id = payload["road_id"]
        previous = self.known_roads.get(road_id)
        self.known_roads[road_id] = payload["status"]
        if previous != payload["status"]:
            self.event(
                "scout_road_info_received",
                road_id=road_id,
                previous=previous,
                status=payload["status"],
                source=payload.get("source", "unknown"),
                sender=message["sender"],
            )

    async def request_votes(self, behaviour, my_roads):
        """Abre uma votação (Borda) sobre as estradas que o Scout deve ir ver.

        Pede aos DPs, camiões e ambulâncias que votem nas estradas que
        querem que o Scout vá ver. Os votos novos substituem os anteriores.

        Args:
            behaviour (Behaviour): Comportamento SPADE que está a tratar a mensagem e envia as
                respostas.
            my_roads (set[tuple[str, str]]): Estradas (arestas) atribuídas a este Scout.
        """
        self.vote_counter += 1
        self.vote_id = f"{self.jid}-vote-{self.vote_counter}"
        self.ballots = {}
        self.voted_roads = {}
        voters = (
            list(self.directory.get("dps", {}).values())
            + list(self.directory.get("trucks", {}))
            + list(self.directory.get("ambulances", {}))
        )
        payload = {
            "vote_id": self.vote_id,
            "scout_id": str(self.jid),
            "candidates": sorted(self.road_id(edge) for edge in my_roads),
        }
        sent = 0
        for voter in voters:
            try:
                await self.send_message(
                    behaviour, receiver=voter, performative="request",
                    message_type="scout_vote_request", payload=payload,
                )
                sent += 1
            except Exception as error:
                self.log(f"Não foi possível pedir o voto a {voter}: {error}")
        self.event("scout_votes_requested", vote_id=self.vote_id, voters=sent,
                   candidates=len(payload["candidates"]))

    async def handle_scout_vote(self, message, behaviour):
        """Junta um voto às crenças (contagem de Borda).

        Args:
            message (dict): Mensagem recebida, já descodificada.
            behaviour (Behaviour): Comportamento SPADE que está a tratar a mensagem e envia as
                respostas.
        """
        payload = message["payload"]
        voter = payload["voter_id"]
        if payload["vote_id"] != self.vote_id or message["sender"] != voter:
            return
        if voter in self.ballots:
            return
        self.ballots[voter] = list(payload["ranking"])
        self.voted_roads = borda_scores(self.ballots.values(), SCOUT_VOTE_MAX_ROADS)
        # estradas já vistas depois do pedido de votos não voltam à lista
        for road_id in list(self.voted_roads):
            if self.last_seen.get(road_id, float("-inf")) >= self.vote_requested_at:
                self.voted_roads.pop(road_id)
        top = sorted(self.voted_roads.items(), key=lambda kv: -kv[1])[:3]
        self.event("scout_vote_received", vote_id=self.vote_id, voter=voter,
                   ranking=payload["ranking"], ballots=len(self.ballots),
                   top_roads=[{"road_id": r, "points": p} for r, p in top])

    async def report_road(self, behaviour, edge, status):
        """Envia o estado de uma estrada a quem usa estradas e aos outros Scouts.

        Args:
            behaviour (Behaviour): Comportamento SPADE que envia as mensagens.
            edge (tuple[str, str]): Estrada, como par de nós.
            status (str): Estado da estrada (blocked ou open).
        """
        await self.share_road_status(
            behaviour, self.road_id(edge), status, "scout"
        )

    # ------------------------------------------------------------ voo

    async def fly_to(self, point, reason):
        """Voa até um ponto, gastando bateria e tempo simulado.

        Args:
            point (tuple[float, float]): Ponto do mapa, como (x, y).
            reason (str): Motivo do voo (fica no registo de eventos).
        """
        distance = math.dist(self.position, point)
        if distance > 0:
            minutes = distance / self.speed_kmh * 60
            await asyncio.sleep(self.world.sim_to_real(minutes))
            if self.battery_enabled:
                self.battery_remaining = max(
                    0.0, self.battery_remaining - distance * self.battery_per_km
                )
        self.position = point
        self.node = self.nearest_node(point)
        self.event(
            "scout_flight",
            reason=reason,
            x=round(point[0], 3),
            y=round(point[1], 3),
            distance_km=round(distance, 2),
            battery_remaining=(
                round(self.battery_remaining, 2) if self.battery_enabled else None
            ),
            near_node=self.node,
        )

    async def recharge(self):
        """Regressa ao armazém mais próximo e demora 10 min simulados a recarregar.

        Returns:
            bool: True se a bateria ficou cheia, False se não há armazém.
        """
        if not self.battery_enabled:
            return True

        warehouse, _ = self.nearest_warehouse(self.position)
        if warehouse is None:
            self.log("Não existe armazém disponível para recarregar")
            return False

        await self.fly_to(self.world.nodes[warehouse], "recharge")

        previous = self.battery_remaining
        if previous >= self.battery_capacity - 1e-9:
            return True

        self.event(
            "scout_battery_charging_started",
            warehouse=warehouse,
            previous_battery=round(previous, 2),
            battery_capacity=self.battery_capacity,
            duration_min=SCOUT_RECHARGE_TIME_MIN,
        )
        self.log(
            f"Scout a recarregar em {warehouse} durante "
            f"{SCOUT_RECHARGE_TIME_MIN} min"
        )

        await asyncio.sleep(self.world.sim_to_real(SCOUT_RECHARGE_TIME_MIN))

        self.battery_remaining = self.battery_capacity
        self.log(
            f"Bateria recarregada em {warehouse} "
            f"({previous:.1f} -> {self.battery_remaining:.1f})"
        )
        self.event(
            "scout_battery_recharged",
            warehouse=warehouse,
            previous_battery=round(previous, 2),
            battery_remaining=round(self.battery_remaining, 2),
            battery_capacity=self.battery_capacity,
            duration_min=SCOUT_RECHARGE_TIME_MIN,
        )
        return True

    def battery_needed_for(self, origin, edge):
        """Bateria para voar até à estrada e depois chegar a um armazém.

        Args:
            origin (tuple[float, float]): Ponto do mapa, como (x, y).
            edge (tuple[str, str]): Estrada, como par de nós.

        Returns:
            float: Bateria necessária.
        """
        mid = self.road_midpoint(edge)
        _, back = self.nearest_warehouse(mid)
        return self.battery_for(math.dist(origin, mid) + back)

    def reachable_with_full_battery(self, edge):
        """Diz se a estrada se consegue ver e voltar a um armazém com a bateria cheia.

        Args:
            edge (tuple[str, str]): Estrada, como par de nós.

        Returns:
            bool: True se for alcançável.
        """
        mid = self.road_midpoint(edge)
        _, from_warehouse = self.nearest_warehouse(mid)
        return self.battery_for(2 * from_warehouse) <= self.battery_capacity

    # ------------------------------------------------------------ observação

    async def observe(self, behaviour, recheck=()):
        """Inspeciona estradas no raio de visão e comunica alterações relevantes.
        `recheck`: estradas votadas que são vistas outra vez mesmo que já
        tenham sido vistas nesta volta.

        Args:
            behaviour (Behaviour): Comportamento SPADE que envia as mensagens.
            recheck (Collection[str]): road_id das estradas a ver outra vez.

        Returns:
            int: Número de estradas observadas.
        """
        seen = 0
        for edge in sorted(self.world.edges):
            if math.dist(self.position, self.road_midpoint(edge)) > SCOUT_VISION_RADIUS_KM:
                continue
            road_id = self.road_id(edge)
            if road_id not in recheck:
                if self.periodic and road_id in self.seen_in_round:
                    continue
                if not self.periodic and road_id in self.known_roads:
                    continue

            status = "blocked" if self.world.is_blocked(*edge) else "clear"
            previous = self.known_roads.get(road_id)
            self.known_roads[road_id] = status
            self.seen_in_round.add(road_id)
            self.unreachable_roads.discard(edge)
            self.last_seen[road_id] = self.world.now()
            self.voted_roads.pop(road_id, None)
            seen += 1

            should_report = (
                status == "blocked" if previous is None else status != previous
            )
            self.event(
                "road_inspected",
                road_id=road_id,
                status=status,
                previous=previous,
                round=self.round,
                near_node=self.node,
                reported=should_report,
            )
            if not should_report:
                continue
            if status == "blocked":
                self.log(f"Estrada {road_id} cortada (vista do ar)")
            else:
                self.log(f"Estrada {road_id} voltou a abrir (vista do ar)")
            await self.report_road(behaviour, edge, status)
        return seen

    # ------------------------------------------------------------ comportamento

    class Hello(OneShotBehaviour):
        """Regista o evento de arranque do Scout."""
        async def run(self):
            """Escreve a mensagem de arranque e regista o evento agent_ready.

            Overrides:
                OneShotBehaviour.run
            """
            self.agent.log("Scout (drone de reconhecimento BDI) pronto")
            self.agent.event("agent_ready", role="scout", architecture="BDI (spade-bdi, scout.asl)")

    class VoteCaller(OneShotBehaviour):
        """Enquanto a vistoria decorre, pede votos de SCOUT_VOTE_PERIOD_MIN
        em SCOUT_VOTE_PERIOD_MIN minutos.
        """
        async def run(self):
            """Pede votos periodicamente enquanto a vistoria decorre.

            Overrides:
                OneShotBehaviour.run
            """
            agent = self.agent
            await agent.world.wait_for_clock()
            # dá tempo aos outros agentes para terem pedidos e rotas
            await asyncio.sleep(agent.world.sim_to_real(SCOUT_VOTE_PERIOD_MIN))
            while agent.exploring:
                agent.vote_requested_at = agent.world.now()
                await agent.request_votes(self, agent.my_roads)
                await asyncio.sleep(agent.world.sim_to_real(SCOUT_VOTE_PERIOD_MIN))

    class Exploration(OneShotBehaviour):
        """Percorre as estradas atribuídas e observa-as, seguindo as intenções do BDI."""
        async def run(self):
            """Corre a vistoria: delibera, voa, observa e recarrega até terminar.

            Overrides:
                OneShotBehaviour.run
            """
            agent = self.agent
            world = agent.world

            # Todos os agentes começam a trabalhar quando o relógio arranca.
            await world.wait_for_clock()

            if agent.node is None:
                agent.node = agent.make_rng("start").choice(sorted(world.nodes))
            agent.position = world.nodes[agent.node]

            my_roads = agent.assigned_roads()
            agent.my_roads = my_roads
            agent.exploring = True
            agent.log(
                f"Começou a vistoria BDI em {agent.node} | "
                f"estradas atribuídas: {len(my_roads)} | "
                f"bateria: {'ativa' if agent.battery_enabled else 'desligada'}"
            )
            agent.event(
                "scout_exploration_started",
                node=agent.node,
                assigned_roads=len(my_roads),
                battery_enabled=agent.battery_enabled,
                vision_radius_km=SCOUT_VISION_RADIUS_KM,
                architecture="BDI",
            )

            await agent.observe(self)
            just_recharged = False

            # Ciclo BDI: atualizar crenças, deliberar e executar uma intenção.
            while True:
                intention = await agent.deliberate(my_roads, just_recharged)

                if intention.action == "recharge":
                    if not await agent.recharge():
                        agent.complete_intention("recharge_unavailable")
                        break
                    just_recharged = True
                    await agent.observe(self)
                    agent.complete_intention()
                    continue

                if intention.action == "inspect_road":
                    just_recharged = False
                    target = intention.target
                    await agent.fly_to(agent.road_midpoint(target), "inspection")
                    await agent.observe(
                        self, recheck={agent.road_id(target)} if intention.voted else ()
                    )

                    # Tempo de inspeção por paragem; no cenário 3 pode ser menor.
                    stop_min = getattr(world, "scout_stop_min", None) or COURIER_PERIOD_MIN
                    await asyncio.sleep(world.sim_to_real(stop_min))
                    agent.complete_intention()
                    continue

                if intention.action == "start_new_round":
                    agent.event(
                        "scout_round_completed",
                        round=agent.round,
                        roads_seen=len(agent.seen_in_round),
                        unreachable_roads=len(agent.unreachable_roads),
                    )
                    agent.log(f"Volta {agent.round} da vistoria concluída")
                    agent.complete_intention()
                    agent.round += 1
                    agent.seen_in_round = set()
                    await asyncio.sleep(world.sim_to_real(COURIER_PERIOD_MIN))
                    await agent.observe(self)
                    continue

                if intention.action == "finish_survey":
                    agent.complete_intention()
                    break

                # Proteção defensiva para uma intenção desconhecida.
                agent.event(
                    "scout_bdi_unknown_intention",
                    intention=intention.action,
                )
                agent.complete_intention("unknown_intention")
                break

            agent.exploring = False
            known_in_zone = sum(
                1 for edge in my_roads if agent.road_id(edge) in agent.known_roads
            )
            agent.log(
                f"Vistoria concluída | conhecidas na zona: "
                f"{known_in_zone}/{len(my_roads)} | "
                f"fora de alcance: {len(agent.unreachable_roads)}"
            )
            agent.event(
                "scout_exploration_completed",
                assigned_roads=len(my_roads),
                known_roads_in_zone=known_in_zone,
                unreachable_roads=sorted(
                    agent.road_id(edge) for edge in agent.unreachable_roads
                ),
                final_node=agent.node,
                architecture="BDI",
            )

    async def setup(self):
        """Regista os tratadores de mensagens do Scout e arranca os comportamentos.

        Overrides:
            BaseAgent.setup
        """
        await super().setup()
        self.register_handler("road_report", self.handle_road_report)
        self.register_handler("scout_vote", self.handle_scout_vote)
        self.add_behaviour(self.Hello())
        self.add_behaviour(self.Exploration())
        self.add_behaviour(self.VoteCaller())
