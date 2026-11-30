"""Agente Transporte (camião ou drone).

Propõe-se aos pedidos de entrega do DP (Contract Net), planeia as paragens,
gere o combustível ou a bateria e recolhe e entrega os bens.
"""
import uuid
import asyncio
from support.base import BaseAgent
from itertools import combinations
from messages import performative_for
from support.voting import road_ids_along
from support.movement import move_road_edge, TransportAccident, sample_transport_accident_fraction
from config import (TRANSPORT_TYPES,HOLD_TIMEOUT_MIN,STATUS_PERIOD_MIN,FUEL_SAFETY_MARGIN,BATTERY_SAFETY_MARGIN,ACCIDENT_PROBABILITY_PER_EDGE,ACCIDENT_DOWNTIME_MIN,ACK_TIMEOUT_MIN,MAX_RESENDS,CONFIRM_TIMEOUT_MIN,TRUCK_REFUEL_TIME_MIN,DRONE_RECHARGE_TIME_MIN)
from spade.behaviour import OneShotBehaviour, CyclicBehaviour

class TransportAgent(BaseAgent):
    """Transporte (camião ou drone) que propõe e executa entregas de bens.

    Attributes:
        NEEDS (tuple): Serviços que procura no DF.
        kind (str): Tipo de transporte: truck ou drone.
        transport_config (dict): Características do tipo de transporte (config).
        capacity (int): Capacidade de carga.
        max_route_detour_km (float): Desvio máximo aceite por pedido, em km.
        busy (bool): Se está a executar entregas.
        current_load (int): Carga a bordo.
        reserved_capacity (int): Capacidade já prometida a pedidos pendentes.
        current_orders (dict): Pedidos em curso, por req_id.
        completed_delivery_history (dict): Entregas concluídas, por delivery_id.
        failed_delivery_history (dict): Entregas falhadas, por delivery_id.
        pending_cargo_returns (dict): Devoluções de carga ainda por confirmar, por
            return_id.
        accident_rng (random.Random): Gerador de números aleatórios dos acidentes.
        accident_probability_per_edge (float): Probabilidade de acidente por estrada.
        out_of_service_until (float | None): Minuto simulado em que volta ao serviço depois
            de um acidente.
        pending_reservations (dict): Reservas de capacidade à espera da autorização do DP.
        planned_stops (list): Paragens planeadas.
        current_route (list): Rota atual (nós).
        known_roads (dict): Estado das estradas que conhece, por road_id.
        energy_blocked (bool): Se está parado por falta de combustível ou bateria.
        energy_enabled (bool): Se a energia é gerida neste cenário.
        fuel_capacity (float | None): Capacidade do depósito (camiões).
        fuel_remaining (float | None): Combustível restante (camiões).
        battery_capacity (float | None): Capacidade da bateria (drones).
        battery_remaining (float | None): Bateria restante (drones).
    """
    # Procura no DF: armazéns e DPs (entregas), quem usa estradas (para avisar
    # de estradas cortadas) e scouts (para os pedidos de voto)
    NEEDS = ("warehouse", "dp", "truck", "ambulance", "scout")

    def df_service(self):
        """Serviço anunciado no DF.

        Returns:
            str: Tipo de transporte (truck ou drone).
        """
        # serviço anunciado no DF: truck ou drone
        return self.kind


    def __init__(self, jid, password, world, node, directory, kind):
        """Cria o transporte livre e com a energia cheia.

        Args:
            jid (str): Endereço XMPP do agente.
            password (str): Palavra-passe do agente no servidor XMPP.
            world (World): Mundo partilhado.
            node (str): Nó do mapa onde o transporte começa.
            directory (dict): Diretório com o endereço do DF.
            kind (str): Tipo de transporte: truck ou drone.

        Raises:
            ValueError: Se o tipo de transporte não existir.
        """
        super().__init__(jid, password, world, node, directory)

        self.kind = kind          # "truck" ou "drone"

        # Vai buscar as características do transporte ao config
        if self.kind not in TRANSPORT_TYPES:
            raise ValueError(f"Tipo de transporte inválido: {self.kind}")

        self.transport_config = TRANSPORT_TYPES[self.kind]
        self.capacity = self.transport_config["capacity"]

        # Verifica quais as limitações energéticas ativas
        # no cenário experimental selecionado.

        # (o main.py define sempre estas opções a partir do cenário)
        default_energy = False

        if self.kind == "truck":
            # Os camiões utilizam combustível.
            self.energy_enabled = getattr(
                self.world,
                "truck_fuel_enabled",
                default_energy
            )

        elif self.kind == "drone":
            # Os drones utilizam bateria.
            self.energy_enabled = getattr(
                self.world,
                "drone_battery_enabled",
                default_energy
            )

        # Estado energético: só se a energia estiver ativa neste cenário
        # (bateria dos drones em todos; combustível dos camiões nos cenários 2 e 3)
        if self.energy_enabled:

            if self.kind == "truck":
                self.fuel_capacity = self.transport_config["fuel_max"]
                self.fuel_remaining = self.fuel_capacity

            elif self.kind == "drone":
                self.battery_capacity = self.transport_config["battery_max"]
                self.battery_remaining = self.battery_capacity
                
        # Desvio máximo permitido para aceitar novos pedidos (em km)
        self.max_route_detour_km = self.transport_config.get(
            "max_route_detour_km", 3.0
        )

        # Estado atual do transporte
        self.busy = False
        self.current_load = 0
        self.reserved_capacity = 0

        # Guarda os pedidos associados ao transporte, identificados pelo req_id
        self.current_orders = {}
        # Histórico para responder a pedidos de reconciliação sem repetir efeitos.
        self.completed_delivery_history = {}
        self.failed_delivery_history = {}
        self.pending_cargo_returns = {}
        self.accident_rng = self.make_rng("accident")
        self.accident_probability_per_edge = ACCIDENT_PROBABILITY_PER_EDGE
        # Depois de um acidente fica imobilizado até este instante (simulado)
        self.out_of_service_until = None

        # Guarda os pedidos aceites que ainda aguardam autorização
        self.pending_reservations = {}

        # Guarda as paragens previstas no percurso
        self.planned_stops = []

        # Guarda o percurso que o transporte está a realizar
        self.current_route = []

        # Guarda o estado das estradas conhecido pelo transporte
        self.known_roads = {}

        # Indica se o transporte está bloqueado por falta de combustível
        self.energy_blocked = False

    class Hello(OneShotBehaviour):
        """Regista o evento de arranque do transporte."""
        async def run(self):
            """Escreve a mensagem de arranque e regista o evento agent_ready.

            Overrides:
                OneShotBehaviour.run
            """
            self.agent.log(f"{self.agent.kind} pronto em {self.agent.node}")
            self.agent.event("agent_ready", role=self.agent.kind, node=self.agent.node)


    # Comportamento que verifica reservas de capacidade expiradas
    class ReservationMonitor(CyclicBehaviour):
        """Liberta as reservas de capacidade que o DP não confirmou a tempo (HOLD_TIMEOUT_MIN)."""
        async def run(self):
            """Percorre as reservas pendentes e liberta as que expiraram.

            Overrides:
                CyclicBehaviour.run
            """

            # Obtém o tempo simulado atual
            current_time = self.agent.world.now()

            # Percorre as reservas pendentes
            for req_id, reservation in list(
                self.agent.pending_reservations.items()
            ):

                # Calcula há quanto tempo a reserva está ativa
                elapsed_time = (
                    current_time - reservation["created_at"]
                )

                # Verifica se ultrapassou o prazo permitido
                if elapsed_time >= HOLD_TIMEOUT_MIN:

                    # Liberta a capacidade reservada
                    quantity = reservation["accepted_quantity"]

                    self.agent.reserved_capacity -= quantity

                    # Remove a reserva pendente
                    del self.agent.pending_reservations[req_id]

                    self.agent.log(
                        f"Reserva {req_id} expirada | "
                        f"Capacidade libertada: {quantity}"
                    )

            # Reenvia devoluções de carga sem ACK. O return_id é idempotente
            # no armazém, pelo que uma resposta perdida não duplica stock.
            for return_id, record in list(self.agent.pending_cargo_returns.items()):
                if current_time - record["last_sent_at"] < ACK_TIMEOUT_MIN:
                    continue
                if record["retries"] >= MAX_RESENDS:
                    if current_time - record["last_sent_at"] < CONFIRM_TIMEOUT_MIN:
                        continue
                    record["retries"] = 0
                try:
                    await self.agent.send_message(
                        self, receiver=record["warehouse_jid"], performative="inform",
                        message_type="cargo_returned", payload=record["payload"],
                    )
                    record["retries"] += 1
                    record["last_sent_at"] = current_time
                except Exception as error:
                    self.agent.log(f"Erro ao reenviar devolução {return_id}: {error}")
                    record["last_sent_at"] = current_time

            # Atualiza o estado do transporte
            self.agent.busy = bool(
                self.agent.current_orders
                or self.agent.pending_reservations
            )

            # Aguarda um minuto simulado antes da próxima verificação
            await asyncio.sleep(
                self.agent.world.sim_to_real(1)
            )

        # Comportamento responsável por enviar periodicamente
    # a localização e o estado do transporte aos armazéns.
    class StatusUpdateBehaviour(CyclicBehaviour):
        """Envia periodicamente o estado do transporte aos armazéns."""

        async def run(self):
            """Envia o estado e espera pelo próximo período.

            Overrides:
                CyclicBehaviour.run
            """

            # Espera pelo arranque do relógio (todos os agentes partem juntos)
            await self.agent.world.wait_for_clock()

            await self.agent.send_status_update(self)

            # Aguarda o intervalo definido no config
            await asyncio.sleep(
                self.agent.world.sim_to_real(STATUS_PERIOD_MIN)
            )

    async def send_status_update(self, behaviour):
        """Envia o estado (posição e capacidade) a todos os armazéns.

        Args:
            behaviour (Behaviour): Comportamento SPADE que está a tratar a mensagem e envia as
                respostas.
        """

        # Calcula a capacidade efetivamente disponível
        available_capacity = (
            self.capacity
            - self.current_load
            - self.reserved_capacity
        )

        # Determina o estado atual do transporte
        if available_capacity <= 0 or self.out_of_service_until is not None:
            status = "unavailable"

        elif self.busy:
            status = "occupied"

        else:
            status = "available"

        # Informação que será enviada aos armazéns
        payload = {
            "transport_id": str(self.jid),
            "transport_type": self.kind,
            "status": status,
            "current_location": self.node,
            "capacity": self.capacity,
            "current_load": self.current_load,
            "reserved_capacity": self.reserved_capacity,
            "available_capacity": available_capacity,
            "sim_time": self.world.now()
        }

        # Envia a atualização a todos os armazéns
        for warehouse_jid in self.directory["warehouses"].values():

            await self.send_message(
                behaviour,
                receiver=warehouse_jid,
                performative="inform",
                message_type="status_update",
                payload=payload
            )

        self.event(
            "status_update_sent",
            status=status,
            location=self.node,
            available_capacity=available_capacity
        )

    # Comportamento responsável por movimentar o transporte
    # e executar as paragens de recolha e entrega
    class MovementBehaviour(CyclicBehaviour):
        """Cumpre as paragens planeadas, uma a uma."""
        async def run(self):
            """Escolhe a próxima paragem, desloca-se até ela e trata-a.

            Overrides:
                CyclicBehaviour.run
            """

            # Guarda o comportamento para poder enviar mensagens durante a
            # deslocação (ex.: avisar os outros de uma estrada cortada)
            self.agent.movement_behaviour = self

            # Imobilizado depois de um acidente: espera até voltar ao serviço
            if self.agent.out_of_service_until is not None:
                if self.agent.world.now() < self.agent.out_of_service_until:
                    await asyncio.sleep(self.agent.world.sim_to_real(1))
                    return
                self.agent.out_of_service_until = None
                self.agent.log("De volta ao serviço depois do acidente.")
                self.agent.event("transport_back_in_service", node=self.agent.node)

            # Se estiver bloqueado por falta de combustível ou bateria, aguarda
            if self.agent.energy_blocked:
                await asyncio.sleep(
                    self.agent.world.sim_to_real(1)
                )
                return

            # Seleciona a próxima paragem ainda por realizar
            pending_stops = [
                stop for stop in self.agent.planned_stops
                if not stop["completed"]
            ]

            # Se não existirem paragens, aguarda
            if not pending_stops:
                await asyncio.sleep(
                    self.agent.world.sim_to_real(0.2)
                )
                return

            # Obtém a próxima paragem do percurso
            next_stop = pending_stops[0]
            destination = next_stop["node"]

            # Acidente interrompe a entrega; corte de estrada continua a provocar meia-volta.
            try:
                reached = await self.agent.move_to_node(destination)
            except TransportAccident as accident:
                self.agent.log(
                    f"Acidente entre {accident.origin} e {accident.destination}; "
                    "a carga já recolhida foi perdida."
                )
                await self.agent.fail_current_orders("accident", self, accident=accident)
                self.agent.out_of_service_until = (
                    self.agent.world.now() + ACCIDENT_DOWNTIME_MIN
                )
                self.agent.log(
                    f"Imobilizado durante {ACCIDENT_DOWNTIME_MIN} min depois do acidente."
                )
                self.agent.event(
                    "transport_out_of_service",
                    node=self.agent.node,
                    minutes=ACCIDENT_DOWNTIME_MIN,
                    until=round(self.agent.out_of_service_until, 2),
                )
                return

            # Só executa a paragem se tiver chegado ao destino
            if reached:
                await self.agent.process_stop(next_stop, self)

                # Atualiza o percurso depois de executar a paragem
                self.agent.calculate_route()

            else:
                # Distingue uma falha definitiva (sem rota conhecida, fora de
                # alcance ou sem energia) de uma interrupção temporária
                # (ex.: desvio para reabastecer, que se retoma a seguir).
                failure_reason = self.agent.permanent_move_failure(destination)

                if failure_reason is not None:
                    affected = self.agent.orders_without_route(
                        failure_reason, next_stop["req_id"]
                    )
                    await self.agent.fail_current_orders(
                        failure_reason, self, req_ids=affected
                    )
                    self.agent.calculate_route()
                else:
                    await asyncio.sleep(self.agent.world.sim_to_real(0.2))

    async def setup(self):
        """Regista os tratadores de mensagens do transporte e arranca os comportamentos.

        Overrides:
            BaseAgent.setup
        """
        # Inicializa os comportamentos comuns do BaseAgent
        await super().setup()

        # Regista os handlers das mensagens que o Transport sabe tratar
        self.register_handler("transport_request", self.handle_transport_request)
        self.register_handler("delivery_authorization", self.handle_delivery_authorization)
        self.register_handler("delivery_status_request", self.handle_delivery_status_request)
        self.register_handler("cargo_return_response", self.handle_cargo_return_response)
        self.register_handler("pickup_rejected", self.handle_pickup_rejected)
        self.register_handler("cancellation", self.handle_cancellation)
        self.register_handler("road_report", self.handle_road_report)

        # Adiciona o comportamento específico do Transport
        self.add_behaviour(self.Hello())

        # Ativa a verificação automática das reservas expiradas
        self.add_behaviour(self.ReservationMonitor())

        # Ativa a movimentação e execução das entregas
        self.add_behaviour(self.MovementBehaviour())

        # Ativa o envio periódico da localização e estado
        self.add_behaviour(self.StatusUpdateBehaviour())

    # Regista um pedido autorizado no transporte
    def register_order(self, payload):
        """Guarda os dados de um pedido aceite.

        Args:
            payload (dict): Pedido de transporte.
        """

        req_id = payload["req_id"]

        # Guarda os dados do pedido associado ao transporte
        self.current_orders[req_id] = {
            "resource": payload["resource"],
            "quantity": payload["quantity"],
            "origins": list(payload["origins"]),
            "source_quantities": dict(payload["source_quantities"]),
            "destination": payload["destination"],
            "status": "authorized",
            "loaded_by_origin": {},
            "delivery_id": payload.get("delivery_id") or str(uuid.uuid4()),
            "attempt": payload["attempt"],
        }

        self.log(f"Pedido {req_id} registado no transporte")

    # Regista as paragens ainda necessárias para realizar um pedido
    def register_stops(self, req_id):
        """Cria as paragens (recolhas e entrega) de um pedido.

        Args:
            req_id (str): Identificador do pedido.
        """

        # Vai buscar os dados do pedido
        order = self.current_orders[req_id]

        # Evita criar paragens duplicadas para o mesmo pedido
        self.planned_stops = [
            stop for stop in self.planned_stops
            if stop["req_id"] != req_id
        ]

        # Cria uma paragem de recolha para cada armazém de origem
        for origin in order["origins"]:
            self.planned_stops.append({
                "node": origin,
                "type": "pickup",
                "req_id": req_id,
                "quantity": order["source_quantities"][origin],
                "completed": False
            })

        # Cria a paragem de entrega no destino
        self.planned_stops.append({
            "node": order["destination"],
            "type": "delivery",
            "req_id": req_id,
            "quantity": order["quantity"],
            "completed": False
        })

        self.log(f"Paragens do pedido {req_id} registadas")

    # Devolve apenas as estradas que o transporte sabe que estão livres,
    # pelo que já viu e pelos avisos que recebeu (scouts e outros veículos).
    def known_open_edges(self):
        """Estradas que o transporte considera transitáveis.

        Returns:
            dict[tuple[str, str], float]: Estradas não cortadas segundo o mapa próprio, com o
                seu comprimento.
        """
        return {
            edge: distance
            for edge, distance in self.world.edges.items()
            if self.known_roads.get(f"{edge[0]}-{edge[1]}") != "blocked"
        }


    def fuel_needed_to_nearest_warehouse(self, from_node):
        """Combustível necessário para chegar ao armazém mais próximo.

        Args:
            from_node (str): Nó de partida.

        Returns:
            float: Combustível necessário (0.0 se não for camião ou não houver gestão; inf se
                não houver caminho).
        """

        # Só os camiões precisam de calcular esta reserva
        if self.kind != "truck" or not self.energy_enabled:
            return 0.0

        # Obtém os nós onde existem armazéns
        warehouse_nodes = self.directory.get("warehouses", {}).keys()

        if not warehouse_nodes:
            return float("inf")

        # Inicializa a menor distância encontrada
        min_distance = float("inf")

        # Procura o armazém mais próximo através das estradas conhecidas
        for warehouse_node in warehouse_nodes:

            path, distance = self.world.shortest_path(
                from_node,
                warehouse_node,
                edges=self.known_open_edges()
            )

            # Só considera armazéns aos quais existe caminho
            if path is not None and distance < min_distance:
                min_distance = distance

        # Se nenhum armazém for alcançável, não existe reserva segura
        if min_distance == float("inf"):
            return float("inf")

        # Converte a distância em combustível necessário
        fuel_needed = (
            min_distance * self.transport_config["fuel_per_km"]
        )

        # Acrescenta a margem de segurança
        fuel_needed *= (1 + FUEL_SAFETY_MARGIN)

        return fuel_needed

    def battery_needed_to_nearest_warehouse(self, from_node):
        """Bateria necessária para chegar ao armazém mais próximo.

        Args:
            from_node (str): Nó de partida.

        Returns:
            float: Bateria necessária (0.0 se não for drone ou não houver gestão; inf se não
                houver armazém).
        """

        # Só os drones com bateria ativa precisam de calcular esta reserva
        if self.kind != "drone" or not self.energy_enabled:
            return 0.0

        # Obtém os nós onde existem armazéns
        warehouse_nodes = self.directory.get("warehouses", {}).keys()

        if not warehouse_nodes:
            return float("inf")

        # Inicializa a menor distância encontrada
        min_distance = float("inf")

        # Procura o armazém mais próximo que o drone consegue alcançar
        for warehouse_node in warehouse_nodes:

            if self.world.drone_can_reach(from_node, warehouse_node):

                distance = self.world.air_distance(
                    from_node,
                    warehouse_node
                )

                if distance < min_distance:
                    min_distance = distance

        # Se nenhum armazém for alcançável, não existe reserva segura
        if min_distance == float("inf"):
            return float("inf")

        # Converte a distância em bateria necessária
        battery_needed = (
            min_distance * self.transport_config["battery_per_km"]
        )

        # Acrescenta a margem de segurança
        battery_needed *= (1 + BATTERY_SAFETY_MARGIN)

        return battery_needed

    def nearest_warehouse(self, from_node):
        """Armazém mais próximo por estrada (para camiões).

        Args:
            from_node (str): Nó de partida.

        Returns:
            str | None: Nó do armazém, ou None.
        """

        # Só os camiões com combustível ativo (cenários 2 e 3) precisam disto
        if self.kind != "truck" or not self.energy_enabled:
            return None

        # Obtém os armazéns disponíveis
        warehouse_nodes = self.directory.get("warehouses", {}).keys()

        nearest_node = None
        min_distance = float("inf")

        # Procura o armazém mais próximo através das estradas conhecidas
        for warehouse_node in warehouse_nodes:

            path, distance = self.world.shortest_path(
                from_node,
                warehouse_node,
                edges=self.known_open_edges()
            )

            # Guarda o armazém mais próximo que seja alcançável
            if path is not None and distance < min_distance:
                nearest_node = warehouse_node
                min_distance = distance

        return nearest_node

    def nearest_warehouse_for_drone(self, from_node):
        """Armazém mais próximo em linha reta (para drones).

        Args:
            from_node (str): Nó de partida.

        Returns:
            str | None: Nó do armazém, ou None.
        """

        # Só os drones com bateria ativa precisam disto
        if self.kind != "drone" or not self.energy_enabled:
            return None

        # Obtém os nós onde existem armazéns
        warehouse_nodes = self.directory.get("warehouses", {}).keys()

        nearest_node = None
        min_distance = float("inf")

        # Procura o armazém mais próximo que o drone consegue alcançar
        for warehouse_node in warehouse_nodes:

            if self.world.drone_can_reach(from_node, warehouse_node):

                distance = self.world.air_distance(
                    from_node,
                    warehouse_node
                )

                if distance < min_distance:
                    nearest_node = warehouse_node
                    min_distance = distance

        return nearest_node

    
    async def recharge_at_warehouse(self):
        """Recarrega a bateria do drone, se estiver num armazém."""

        # Só os drones com bateria ativa precisam de carregar
        if self.kind != "drone" or not self.energy_enabled:
            return

        # Verifica se a localização atual corresponde a um armazém
        warehouse_nodes = self.directory.get("warehouses", {})

        if self.node not in warehouse_nodes:
            return

        # Evita esperar se a bateria já estiver cheia.
        if self.battery_remaining >= self.battery_capacity - 1e-9:
            self.energy_blocked = False
            return

        previous_battery = self.battery_remaining
        self.energy_blocked = True

        self.event(
            "drone_battery_charging_started",
            node=self.node,
            previous_battery=previous_battery,
            battery_capacity=self.battery_capacity,
            duration_min=DRONE_RECHARGE_TIME_MIN,
        )
        self.log(
            f"A carregar bateria em {self.node} durante "
            f"{DRONE_RECHARGE_TIME_MIN} min"
        )

        await asyncio.sleep(
            self.world.sim_to_real(DRONE_RECHARGE_TIME_MIN)
        )

        self.battery_remaining = self.battery_capacity
        self.energy_blocked = False

        self.log(
            f"Bateria carregada em {self.node} | "
            f"{previous_battery:.2f} -> {self.battery_remaining:.2f}"
        )
        self.event(
            "drone_battery_recharged",
            node=self.node,
            previous_battery=previous_battery,
            battery_remaining=self.battery_remaining,
            battery_capacity=self.battery_capacity,
            duration_min=DRONE_RECHARGE_TIME_MIN,
        )

    async def refuel_at_warehouse(self):
        """Abastece o camião, se estiver num armazém."""

        # Só os camiões com combustível ativo (cenários 2 e 3) precisam de reabastecer
        if self.kind != "truck" or not self.energy_enabled:
            return

        # Verifica se a localização atual corresponde a um armazém
        warehouse_nodes = self.directory.get("warehouses", {})

        if self.node not in warehouse_nodes:
            return

        # Evita esperar se o depósito já estiver cheio.
        if self.fuel_remaining >= self.fuel_capacity - 1e-9:
            self.energy_blocked = False
            return

        previous_fuel = self.fuel_remaining
        self.energy_blocked = True

        self.event(
            "truck_fuel_refueling_started",
            node=self.node,
            previous_fuel=previous_fuel,
            fuel_capacity=self.fuel_capacity,
            duration_min=TRUCK_REFUEL_TIME_MIN,
        )
        self.log(
            f"A reabastecer em {self.node} durante "
            f"{TRUCK_REFUEL_TIME_MIN} min"
        )

        await asyncio.sleep(
            self.world.sim_to_real(TRUCK_REFUEL_TIME_MIN)
        )

        self.fuel_remaining = self.fuel_capacity
        self.energy_blocked = False

        self.log(
            f"Depósito reabastecido em {self.node} | "
            f"{previous_fuel:.2f} -> {self.fuel_remaining:.2f}"
        )
        self.event(
            "truck_fuel_recharged",
            node=self.node,
            previous_fuel=previous_fuel,
            fuel_remaining=self.fuel_remaining,
            fuel_capacity=self.fuel_capacity,
            duration_min=TRUCK_REFUEL_TIME_MIN,
        )

    # Calcula um percurso e a distância total para uma sequência de paragens
    def calculate_route_for_stops(self, stops):
        """Calcula a rota que passa pelas paragens pela ordem dada.

        Args:
            stops (list[dict]): Paragens (recolhas e entregas), pela ordem.

        Returns:
            tuple[list[str] | None, float]: Rota (nós) e distância total em km; (None, inf) se
                alguma paragem for inalcançável.
        """

        # Começa na localização atual do transporte
        current_node = self.node

        # Inicializa o percurso e a distância total
        route = [current_node]
        total_distance = 0

        # Percorre as paragens pela ordem definida
        for stop in stops:

            destination = stop["node"]

            # Caso o transporte seja um camião
            if self.kind == "truck":

                path, distance = self.world.shortest_path(
                    current_node,
                    destination,
                    edges=self.known_open_edges()
                )

                if path is None:
                    return None, float("inf")

                route.extend(path[1:])
                total_distance += distance

            # Caso o transporte seja um drone
            elif self.kind == "drone":

                if not self.world.drone_can_reach(
                    current_node,
                    destination
                ):
                    return None, float("inf")

                route.append(destination)
                total_distance += self.world.air_distance(
                    current_node,
                    destination
                )

            current_node = destination

        return route, total_distance


    
    def drone_route_has_enough_battery(self, stops):
        """Verifica se o drone tem bateria para todas as paragens previstas.

        Considera que tem de manter bateria suficiente para alcançar
        um armazém após cada deslocação.

        Args:
            stops (list[dict]): Paragens (recolhas e entregas), pela ordem.

        Returns:
            tuple[bool, str | None]: True e None se chega, ou False e o motivo.
        """

        # Esta verificação só se aplica aos drones com bateria ativa.
        if self.kind != "drone" or not self.energy_enabled:
            return True, None

        battery = self.battery_remaining
        current_node = self.node

        warehouse_nodes = set(
            self.directory.get("warehouses", {}).keys()
        )

        if not warehouse_nodes:
            return False, "Não existem armazéns disponíveis"

        for stop in stops:

            destination = stop["node"]

            # Distância em linha reta até à próxima paragem.
            distance = self.world.air_distance(
                current_node,
                destination
            )

            # Bateria necessária para realizar este voo.
            battery_needed = (
                distance * self.transport_config["battery_per_km"]
            )

            # Verifica se a próxima paragem é um armazém.
            if destination in warehouse_nodes:
                battery_reserve = 0.0
            else:
                # Reserva necessária para alcançar o armazém mais próximo.
                battery_reserve = self.battery_needed_to_nearest_warehouse(
                    destination
                )

            if battery_reserve == float("inf"):
                return (
                    False,
                    f"Não existe armazém alcançável a partir de {destination}"
                )

            # Consumo do voo + reserva de segurança.
            total_needed = battery_needed + battery_reserve

            # Verifica se existe bateria suficiente.
            if battery + 1e-9 < total_needed:
                return (
                    False,
                    f"Bateria insuficiente para chegar a {destination}. "
                    f"Necessária: {total_needed:.2f} | "
                    f"Disponível: {battery:.2f}"
                )

            # Desconta o consumo do voo.
            battery -= battery_needed

            # Ao chegar a um armazém, considera uma recarga completa.
            if destination in warehouse_nodes:
                battery = self.battery_capacity

            current_node = destination

        return True, None

    def truck_route_has_enough_fuel(self, stops):
        """Verifica se o camião tem combustível para todas as paragens previstas.

        Considera que tem de manter combustível suficiente para alcançar
        um armazém após cada deslocação.

        Args:
            stops (list[dict]): Paragens (recolhas e entregas), pela ordem.

        Returns:
            tuple[bool, str | None]: True e None se chega, ou False e o motivo.
        """

        # Esta verificação só se aplica aos camiões com combustível ativo.
        if self.kind != "truck" or not self.energy_enabled:
            return True, None

        fuel = self.fuel_remaining
        current_node = self.node

        # Identifica os nós onde existem armazéns.
        warehouse_nodes = set(
            self.directory.get("warehouses", {}).keys()
        )

        if not warehouse_nodes:
            return False, "Não existem armazéns disponíveis para reabastecer"

        # Analisa cada deslocação do percurso.
        for stop in stops:

            destination = stop["node"]

            # Calcula o caminho pelas estradas conhecidas.
            path, _ = self.world.shortest_path(
                current_node,
                destination,
                edges=self.known_open_edges()
            )

            if path is None:
                return False, f"Não existe caminho até {destination}"

            # Analisa cada estrada do caminho.
            for next_node in path[1:]:

                edge = self.world._key(current_node, next_node)
                distance = self.world.edges[edge]

                # Combustível necessário para percorrer esta estrada.
                fuel_needed = (
                    distance * self.transport_config["fuel_per_km"]
                )

                # Se chegar a um armazém, não precisa de reservar
                # combustível para outro armazém.
                if next_node in warehouse_nodes:
                    fuel_reserve = 0.0
                else:
                    # Reserva necessária para chegar ao armazém mais próximo.
                    fuel_reserve = self.fuel_needed_to_nearest_warehouse(
                        next_node
                    )

                # Verifica se existe algum armazém alcançável.
                if fuel_reserve == float("inf"):
                    return (
                        False,
                        f"Não existe armazém alcançável a partir de {next_node}"
                    )

                # Combustível necessário para avançar e manter a reserva.
                total_needed = fuel_needed + fuel_reserve

                # Verifica se existe combustível suficiente.
                if fuel + 1e-9 < total_needed:
                    return (
                        False,
                        f"Combustível insuficiente para chegar a {next_node}. "
                        f"Necessário: {total_needed:.2f} | "
                        f"Disponível: {fuel:.2f}"
                    )

                # Desconta o combustível utilizado nesta estrada.
                fuel -= fuel_needed

                # Ao chegar a um armazém, considera um depósito cheio.
                if next_node in warehouse_nodes:
                    fuel = self.fuel_capacity

                current_node = next_node

        return True, None

    def roads_of_interest(self):
        """Camião: as estradas do percurso que ainda vai fazer, pela ordem.

        Returns:
            list[str]: road_id das estradas, por ordem de urgência.
        """
        if self.kind != "truck" or not self.current_route:
            return []
        route = self.current_route
        if self.node in route:
            route = route[route.index(self.node):]
        return road_ids_along(self.world, route)

    # Calcula o percurso considerando apenas as paragens ainda por realizar
    def calculate_route(self):
        """Recalcula a rota das paragens que faltam.

        Returns:
            list[str]: Rota atual (nós).
        """

        # Seleciona apenas as paragens que ainda não foram concluídas
        pending_stops = [
            stop for stop in self.planned_stops
            if not stop["completed"]
        ]

        # Começa na localização atual do transporte
        current_node = self.node

        # Inicializa o percurso com a localização atual
        route = [current_node]

        # Percorre as paragens pendentes pela ordem definida
        for stop in pending_stops:

            destination = stop["node"]

            # Caso o transporte seja um camião
            if self.kind == "truck":

                # Calcula o caminho mais curto pelas estradas disponíveis
                path, distance = self.world.shortest_path(
                    current_node,
                    destination,
                    edges=self.known_open_edges()
                )

                # Verifica se existe um caminho possível
                if path is None:
                    self.log(
                        f"Não existe caminho entre {current_node} e {destination}"
                    )
                    return None

                # Adiciona o caminho ao percurso completo
                route.extend(path[1:])

            # Caso o transporte seja um drone
            elif self.kind == "drone":

                # Verifica se o drone consegue alcançar a próxima paragem
                if not self.world.drone_can_reach(current_node, destination):
                    self.log(
                        f"Drone sem alcance entre {current_node} e {destination}"
                    )
                    return None

                # O drone desloca-se diretamente para a paragem
                route.append(destination)

            # Atualiza a localização para calcular o próximo segmento
            current_node = destination

        # Guarda o percurso calculado
        self.current_route = route

        self.log(f"Percurso calculado: {self.current_route}")

        return self.current_route


    
    # Desloca o transporte desde a localização atual até um nó
    async def move_to_node(self, destination, refuel_trip=False):
        """Desloca o transporte até um nó, recalculando a rota quando uma estrada fecha.

        Args:
            destination (str): Nó de chegada.
            refuel_trip (bool): Se a viagem é para ir abastecer ou recarregar.

        Returns:
            bool: True se chegou ao destino, False se não conseguiu.

        Raises:
            TransportAccident: Se ocorrer um acidente a meio de uma estrada.
        """

        # Se já estiver no destino, não precisa de se deslocar
        if self.node == destination:
            return True

        # Caso seja um camião, calcula o caminho pelas estradas abertas
        if self.kind == "truck":

            # Enquanto o camião não chegar ao destino,
            # calcula e percorre o caminho passo a passo.
            while self.node != destination:

                # Calcula o melhor caminho com base nas estradas conhecidas
                path, distance = self.world.shortest_path(
                    self.node,
                    destination,
                    edges=self.known_open_edges()
                )

                # Verifica se existe um caminho possível
                if path is None:
                    self.log(
                        f"Movimento impossível entre {self.node} e {destination}"
                    )
                    return False

                # Obtém o próximo nó do percurso
                next_node = path[1]

                # Obtém a identificação da estrada
                edge = self.world._key(self.node, next_node)

                # Verifica se a estrada está efetivamente bloqueada
                if self.world.is_blocked(self.node, next_node):

                    road_id = f"{edge[0]}-{edge[1]}"

                    # Atualiza o conhecimento do camião
                    self.known_roads[road_id] = "blocked"

                    self.log(
                        f"Estrada {road_id} bloqueada! "
                        f"A recalcular percurso a partir de {self.node}"
                    )

                    self.event(
                        "truck_road_blocked",
                        road_id=road_id,
                        current_node=self.node,
                        destination=destination
                    )

                    # Avisa os camiões, as ambulâncias, os Scouts e os DPs
                    await self.share_road_status(
                        getattr(self, "movement_behaviour", None),
                        road_id, "blocked", "truck"
                    )

                    # Volta ao início do ciclo para calcular outro caminho
                    continue

                # Obtém a distância da estrada
                distance = self.world.edges[edge]

                # Com combustível ativo, verifica o combustível disponível
                if self.energy_enabled:

                    # Combustível necessário para percorrer esta estrada
                    fuel_needed = (
                        distance * self.transport_config["fuel_per_km"]
                    )

                    # Numa viagem até ao armazém, só verifica
                    # se existe combustível para percorrer a estrada
                    if refuel_trip:

                        if self.fuel_remaining < fuel_needed:
                            self.energy_blocked = True

                            self.log(
                                f"Combustível insuficiente durante a viagem "
                                f"até ao armazém {destination}"
                            )

                            return False

                    else:

                        # Calcula a reserva necessária para chegar a um armazém
                        fuel_reserve = self.fuel_needed_to_nearest_warehouse(
                            next_node
                        )

                        total_fuel_needed = fuel_needed + fuel_reserve

                        # Verifica se consegue avançar e preservar a reserva
                        if self.fuel_remaining < total_fuel_needed:

                            # Tenta encontrar um armazém para onde se possa desviar
                            warehouse_node = self.nearest_warehouse(self.node)

                            # Se já estiver num armazém, reabastece
                            if warehouse_node == self.node:
                                await self.refuel_at_warehouse()
                                return False

                            if warehouse_node is not None:

                                # Calcula o percurso até ao armazém
                                warehouse_path, warehouse_distance = self.world.shortest_path(
                                    self.node,
                                    warehouse_node,
                                    edges=self.known_open_edges()
                                )

                                # Calcula o combustível necessário para chegar ao armazém
                                fuel_to_warehouse = (
                                    warehouse_distance
                                    * self.transport_config["fuel_per_km"]
                                    * (1 + FUEL_SAFETY_MARGIN)
                                )

                                # Só inicia o desvio se tiver combustível suficiente
                                if (
                                    warehouse_path is not None
                                    and self.fuel_remaining >= fuel_to_warehouse
                                ):

                                    self.log(
                                        f"Combustível insuficiente para continuar. "
                                        f"Desvio para o armazém {warehouse_node}"
                                    )

                                    # Regista o desvio do camião para o armazém
                                    self.event(
                                        "truck_fuel_diverted_to_warehouse",
                                        origin=self.node,
                                        warehouse=warehouse_node,
                                        intended_destination=destination,
                                        fuel_remaining=self.fuel_remaining,
                                        fuel_required=fuel_to_warehouse
                                    )

                                    reached_warehouse = await self.move_to_node(
                                        warehouse_node,
                                        refuel_trip=True
                                    )

                                    if reached_warehouse:
                                        self.log(
                                            f"Desvio concluído. Camião reabastecido em "
                                            f"{warehouse_node}"
                                        )

                                    return False

                            # Regista o bloqueio do camião por falta de combustível
                            self.event(
                                "truck_fuel_blocked",
                                origin=self.node,
                                intended_destination=destination,
                                nearest_warehouse=warehouse_node,
                                fuel_remaining=self.fuel_remaining,
                                fuel_required_for_trip=fuel_needed,
                                fuel_required_for_reserve=fuel_reserve,
                                fuel_required_total=total_fuel_needed,
                                reason=(
                                    "no_reachable_warehouse"
                                    if warehouse_node is None
                                    else "insufficient_fuel_to_reach_warehouse"
                                )
                            )

                            # Bloqueia o camião até conseguir reabastecer
                            self.energy_blocked = True

                            self.log(
                                f"Combustível insuficiente para avançar de "
                                f"{self.node} para {next_node}. "
                                f"Disponível: {self.fuel_remaining:.2f}, "
                                f"Viagem: {fuel_needed:.2f}, "
                                f"Reserva para armazém: {fuel_reserve:.2f}, "
                                f"Total necessário: {total_fuel_needed:.2f}"
                            )

                            return False

                # Executa a deslocação e o consumo por estrada através da
                # função partilhada com outros agentes terrestres.
                moved = await move_road_edge(
                    self,
                    next_node,
                    transport_type=self.kind,
                    fuel_enabled=self.energy_enabled,
                    fuel_per_km=self.transport_config.get("fuel_per_km", 0.0),
                    fuel_attribute="fuel_remaining",
                    fuel_event="truck_fuel_consumed",
                    movement_event="transport_movement",
                )

                # A estrada foi cortada enquanto o camião a percorria: voltou
                # ao nó de partida; regista, avisa os outros e procura outro caminho
                if moved is None:
                    road_id = f"{edge[0]}-{edge[1]}"
                    self.known_roads[road_id] = "blocked"
                    self.event(
                        "truck_road_blocked",
                        road_id=road_id,
                        current_node=self.node,
                        destination=destination,
                        midway=True,
                    )
                    await self.share_road_status(
                        getattr(self, "movement_behaviour", None),
                        road_id, "blocked", "truck"
                    )
                    await self.refuel_at_warehouse()
                    continue

                # Verifica se chegou a um armazém e reabastece automaticamente.
                await self.refuel_at_warehouse()

        # Caso seja um drone, desloca-se diretamente em linha reta
        elif self.kind == "drone":

            # Confirma que o drone consegue alcançar o destino
            if not self.world.drone_can_reach(
                self.node,
                destination
            ):
                self.log(
                    f"Drone sem alcance entre {self.node} e {destination}"
                )
                return False

            # Calcula a distância em linha reta
            distance = self.world.air_distance(
                self.node,
                destination
            )

            # Com bateria ativa, verifica a bateria disponível
            if self.energy_enabled:

                # Bateria necessária para chegar ao destino
                battery_needed = (distance * self.transport_config["battery_per_km"])

                # Numa viagem até ao armazém, só verifica
                # se existe bateria suficiente para completar a viagem
                if refuel_trip:

                    if self.battery_remaining < battery_needed:
                        self.energy_blocked = True

                        self.log(
                            f"Bateria insuficiente durante a viagem "
                            f"até ao armazém {destination}"
                        )

                        return False

                # Numa viagem normal, verifica também a reserva para regressar
                else:

                    # Bateria que deve ficar reservada para chegar a um armazém
                    battery_reserve = self.battery_needed_to_nearest_warehouse(
                        destination
                    )

                    # Bateria total necessária para realizar o movimento em segurança
                    total_battery_needed = battery_needed + battery_reserve

                    # Verifica se consegue avançar e preservar a reserva
                    if self.battery_remaining < total_battery_needed:

                        # Procura o armazém mais próximo da localização atual
                        warehouse_node = self.nearest_warehouse_for_drone(
                            self.node
                        )

                        if warehouse_node is not None:

                            # Se já estiver num armazém, carrega a bateria
                            if warehouse_node == self.node:
                                await self.recharge_at_warehouse()
                                return False

                            # Calcula a bateria necessária para chegar ao armazém
                            distance_to_warehouse = self.world.air_distance(
                                self.node,
                                warehouse_node
                            )

                            battery_to_warehouse = (
                                distance_to_warehouse
                                * self.transport_config["battery_per_km"]
                                * (1 + BATTERY_SAFETY_MARGIN)
                            )

                            # Verifica se consegue chegar ao armazém em segurança
                            if self.battery_remaining >= battery_to_warehouse:

                                self.log(
                                    f"Bateria insuficiente para continuar. "
                                    f"Desvio direto para o armazém {warehouse_node}"
                                )

                                # Regista o desvio do drone para o armazém
                                self.event(
                                    "drone_diverted_to_warehouse",
                                    origin=self.node,
                                    warehouse=warehouse_node,
                                    intended_destination=destination,
                                    battery_remaining=self.battery_remaining,
                                    battery_required=battery_to_warehouse
                                )

                                reached_warehouse = await self.move_to_node(
                                    warehouse_node,
                                    refuel_trip=True
                                )

                                if reached_warehouse:
                                    self.log(
                                        f"Desvio concluído. Drone carregado em "
                                        f"{warehouse_node}"
                                    )

                                return False

                        # Regista o bloqueio do drone por falta de bateria
                        self.event(
                            "drone_battery_blocked",
                            origin=self.node,
                            intended_destination=destination,
                            nearest_warehouse=warehouse_node,
                            battery_remaining=self.battery_remaining,
                            battery_required_for_trip=battery_needed,
                            battery_required_for_reserve=battery_reserve,
                            battery_required_total=total_battery_needed,
                            reason=(
                                "no_reachable_warehouse"
                                if warehouse_node is None
                                else "insufficient_battery_to_reach_warehouse"
                            )
                        )

                        # Bloqueia o drone até conseguir carregar
                        self.energy_blocked = True

                        self.log(
                            f"Bateria insuficiente para avançar de {self.node} "
                            f"para {destination}. "
                            f"Disponível: {self.battery_remaining:.2f}, "
                            f"Viagem: {battery_needed:.2f}, "
                            f"Reserva para armazém: {battery_reserve:.2f}, "
                            f"Total necessário: {total_battery_needed:.2f}"
                        )

                        return False

            # Calcula o tempo de viagem
            travel_time = self.world.travel_time(distance, self.kind)
            origin_node = self.node

            self.log(
                f"Drone a deslocar-se de {origin_node} para {destination} "
                f"({distance:.2f} km)"
            )

            # No cenário 3, um acidente pode interromper o voo a meio do
            # segmento. A carga recolhida perde-se; a bateria só consome a
            # fração efetivamente percorrida.
            accident_fraction = sample_transport_accident_fraction(self)
            probability = getattr(self, "accident_probability_per_edge", 0.0)

            if accident_fraction is not None:
                await asyncio.sleep(
                    self.world.sim_to_real(travel_time * accident_fraction)
                )
                if self.energy_enabled:
                    previous_battery = self.battery_remaining
                    battery_consumed = battery_needed * accident_fraction
                    self.battery_remaining = max(0, previous_battery - battery_consumed)
                    self.event(
                        "drone_battery_consumed", origin=origin_node,
                        destination=destination, distance=distance * accident_fraction,
                        battery_consumed=battery_consumed,
                        previous_battery=previous_battery,
                        battery_remaining=self.battery_remaining,
                    )
                self.event(
                    "transport_accident", transport_type=self.kind,
                    origin=origin_node, destination=destination,
                    distance_km=distance,
                    travelled_km=round(distance * accident_fraction, 3),
                    fraction=round(accident_fraction, 3),
                    probability=probability,
                )
                raise TransportAccident(
                    origin_node, destination, distance, accident_fraction
                )

            # Sem acidente, completa a viagem normalmente.
            await asyncio.sleep(self.world.sim_to_real(travel_time))

            # Atualiza a localização atual apenas depois da chegada.
            self.node = destination
            self.event(
                "transport_movement",
                origin=origin_node,
                destination=destination,
                distance_km=distance,
            )

            # Com bateria ativa, desconta e regista a bateria consumida
            if self.energy_enabled:

                # Guarda a bateria antes do movimento
                previous_battery = self.battery_remaining

                # Desconta a bateria consumida durante o voo
                self.battery_remaining -= battery_needed
                self.battery_remaining = max(0, self.battery_remaining)

                self.log(
                    f"Bateria restante: {self.battery_remaining:.2f}"
                )

                # Regista o consumo nos eventos da simulação
                self.event(
                    "drone_battery_consumed",
                    origin=origin_node,
                    destination=destination,
                    distance=distance,
                    battery_consumed=battery_needed,
                    previous_battery=previous_battery,
                    battery_remaining=self.battery_remaining
                )

            # Verifica se chegou a um armazém e carrega automaticamente
            await self.recharge_at_warehouse()

        self.log(f"Chegou ao nó {self.node}")

        return True

    # Indica se uma deslocação falhada é definitiva, isto é, se os pedidos
    # atuais deixaram de poder ser cumpridos por este transporte.
    def permanent_move_failure(self, destination):
        """Motivo pelo qual o transporte não se consegue deslocar até ao destino.

        Args:
            destination (str): Nó de chegada.

        Returns:
            str: insufficient_energy, no_known_route ou out_of_range.
        """

        if self.energy_blocked:
            return "insufficient_energy"

        if self.kind == "truck":
            path, _ = self.world.shortest_path(
                self.node,
                destination,
                edges=self.known_open_edges()
            )
            if path is None:
                return "no_known_route"

        elif self.kind == "drone":
            if not self.world.drone_can_reach(self.node, destination):
                return "out_of_range"

        return None

    def orders_without_route(self, reason, failed_req_id):
        """Indica os pedidos afetados por uma falha de deslocação.

        Sem caminho (ou fora
        de alcance) só falham os pedidos com paragens inalcançáveis; sem
        energia falham todos (o veículo não se consegue mover).

        Args:
            reason (str): Motivo da falha de deslocação.
            failed_req_id (str | None): Pedido que estava a ser cumprido.

        Returns:
            set[str] | None: req_id dos pedidos afetados, ou None se o motivo for falta de
                energia (falham todos).
        """
        if reason not in {"no_known_route", "out_of_range"}:
            return None
        affected = {failed_req_id}
        edges = self.known_open_edges() if self.kind == "truck" else None
        for stop in self.planned_stops:
            if stop["completed"] or stop["req_id"] in affected:
                continue
            if self.kind == "truck":
                path, _ = self.world.shortest_path(self.node, stop["node"], edges=edges)
                reachable = path is not None
            else:
                reachable = self.world.drone_can_reach(self.node, stop["node"])
            if not reachable:
                affected.add(stop["req_id"])
        return affected

    # Abandona os pedidos ativos e avisa cada DP com uma mensagem FIPA
    # "failure" (delivery_failed), para que possa libertar o stock e tentar
    # de novo com outro transporte.
    async def fail_current_orders(self, reason, behaviour, accident=None, req_ids=None):
        """Falha os pedidos em curso, devolve a carga e avisa o DP.

        Args:
            reason (str): Motivo da falha.
            behaviour (Behaviour): Comportamento SPADE que está a tratar a mensagem e envia as
                respostas.
            accident (TransportAccident | None): Acidente que causou a falha.
            req_ids (set[str] | None): Pedidos a falhar; se None, falham todos.
        """

        for req_id, order in list(self.current_orders.items()):
            # req_ids=None: falham todos os pedidos (acidente, sem energia)
            if req_ids is not None and req_id not in req_ids:
                continue

            loaded_quantity = sum(order["loaded_by_origin"].values())
            unloaded_quantity = order["quantity"] - loaded_quantity

            # A carga já recolhida é perdida apenas em acidente; nas restantes
            # falhas é devolvida contabilisticamente ao armazém de origem.
            self.current_load = max(0, self.current_load - loaded_quantity)
            self.reserved_capacity = max(
                0, self.reserved_capacity - unloaded_quantity
            )

            del self.current_orders[req_id]

            returned_quantity = 0
            if reason != "accident" and loaded_quantity > 0:
                # Uma falha operacional não pode destruir mercadoria: a carga
                # recolhida é devolvida contabilisticamente ao armazém de origem.
                for origin, quantity in order.get("loaded_by_origin", {}).items():
                    warehouse_jid = self.directory.get("warehouses", {}).get(origin)
                    if not warehouse_jid or quantity <= 0:
                        continue
                    try:
                        return_payload = {
                            "return_id": f"{order.get('delivery_id')}:{origin}",
                            "req_id": req_id,
                            "delivery_id": order.get("delivery_id"),
                            "attempt": order["attempt"],
                            "transport_id": str(self.jid),
                            "resource": order["resource"],
                            "origin": origin,
                            "quantity": quantity,
                        }
                        return_id = return_payload["return_id"]
                        self.pending_cargo_returns[return_id] = {
                            "warehouse_jid": warehouse_jid,
                            "payload": return_payload,
                            "last_sent_at": self.world.now(),
                            "retries": 0,
                        }
                        returned_quantity += quantity
                        await self.send_message(
                            behaviour, receiver=warehouse_jid, performative="inform",
                            message_type="cargo_returned", payload=return_payload,
                        )
                    except Exception as error:
                        self.log(
                            f"Não foi possível devolver {quantity} unidades a {origin}: {error}"
                        )

            failure_payload = {
                "req_id": req_id,
                "delivery_id": order.get("delivery_id"),
                "attempt": order["attempt"],
                "transport_id": str(self.jid),
                "reason": reason,
                "loaded_quantity": loaded_quantity,
                "returned_quantity": returned_quantity,
                "location": self.node,
                "destination": order["destination"],
                **({
                    "accident_edge": [accident.origin, accident.destination],
                    "accident_fraction": round(accident.fraction, 3),
                } if accident is not None else {}),
            }
            self.failed_delivery_history[req_id] = failure_payload

            dp_jid = (
                order.get("dp_jid")
                or self.directory.get("dps", {}).get(order["destination"])
            )

            self.log(
                f"Entrega {req_id} abandonada ({reason}) em {self.node} | "
                f"carga recolhida: {loaded_quantity} | "
                f"perdida: {loaded_quantity if reason == 'accident' else 0} | "
                f"devolvida: {returned_quantity}"
            )

            self.event(
                "delivery_failed",
                req_id=req_id,
                reason=reason,
                loaded_quantity=loaded_quantity,
                location=self.node,
                destination=order["destination"],
            )

            if loaded_quantity > 0:
                self.event(
                    "cargo_lost" if reason == "accident" else "cargo_return_attempted",
                    req_id=req_id,
                    delivery_id=order.get("delivery_id"),
                    transport_id=str(self.jid),
                    quantity=(loaded_quantity if reason == "accident" else returned_quantity),
                    location=self.node,
                )

            if dp_jid is None:
                continue

            try:
                await self.send_message(
                    behaviour,
                    receiver=dp_jid,
                    performative="failure",
                    message_type="delivery_failed",
                    payload=failure_payload,
                )
            except Exception as e:
                self.log(f"Erro ao enviar a falha de {req_id}: {e}")

        # Remove as paragens dos pedidos abandonados
        self.planned_stops = [
            stop for stop in self.planned_stops
            if stop["req_id"] in self.current_orders
        ]

        self.busy = bool(self.current_orders or self.pending_reservations)

    async def process_stop(self, stop, behaviour):
        """Trata uma paragem: recolhe os bens num armazém ou entrega-os no destino.

        Args:
            stop (dict): Paragem a tratar.
            behaviour (Behaviour): Comportamento SPADE que está a tratar a mensagem e envia as
                respostas.
        """

        req_id = stop["req_id"]
        order = self.current_orders.get(req_id)

        # Verifica se o pedido ainda existe
        if order is None:
            self.log(f"Pedido {req_id} não encontrado")
            stop["completed"] = True
            return

        # Caso seja uma paragem de recolha
        if stop["type"] == "pickup":

            origin = stop["node"]
            quantity = stop["quantity"]

            # Verifica se a recolha já foi efetuada
            if origin in order["loaded_by_origin"]:
                return
            
            # Envia a confirmação da recolha ao armazém
            warehouse_jid = self.directory["warehouses"].get(origin)

            if warehouse_jid is None:
                self.log(f"Não foi encontrado o armazém de origem {origin}")
                return

            await self.send_message(
                behaviour,
                receiver=warehouse_jid,
                performative="inform",
                message_type="pickup_completed",
                payload={
                    "req_id": req_id,
                    "attempt": order["attempt"],
                    "transport_id": str(self.jid),
                    "resource": order["resource"],
                    "quantity": quantity,
                    "origin": origin
                }

            )

            # Atualiza a carga do transporte
            self.current_load += quantity

            # Transfere a quantidade da capacidade reservada para a carga atual
            self.reserved_capacity -= quantity

            # Regista a quantidade recolhida neste armazém
            order["loaded_by_origin"][origin] = quantity

            self.log(
                f"Recolhidas {quantity} unidades de "
                f"{order['resource']} em {origin} | "
                f"Carga atual: {self.current_load}/{self.capacity}"
            )

            self.event(
                "cargo_picked_up",
                req_id=req_id,
                origin=origin,
                resource=order["resource"],
                quantity=quantity
            )

        # Caso seja uma paragem de entrega
        elif stop["type"] == "delivery":

            quantity = order["quantity"]

            # Confirma que toda a carga prevista foi recolhida
            loaded_quantity = sum(
                order["loaded_by_origin"].values()
            )

            if loaded_quantity != quantity:
                self.log(
                    f"Entrega {req_id} não executada: "
                    f"recolhidas {loaded_quantity} de {quantity} unidades"
                )
                return

            # Prepara os dados da entrega
            payload = {
                "delivery_id": order["delivery_id"],
                "req_id": req_id,
                "transport_id": str(self.jid),
                "attempt": order["attempt"],
                "resource": order["resource"],
                "delivered_quantity": quantity,
                "source_quantities": dict(order["loaded_by_origin"]),
                "origins": list(order["origins"]),
                "destination": order["destination"]
            }

            # O stock dos armazéns já foi atualizado nas mensagens pickup_completed.
            # A confirmação final da entrega é enviada ao DP de destino.
            dp_jid = self.directory.get("dps", {}).get(order["destination"])
            if dp_jid is None:
                self.log(
                    f"Entrega {req_id} não pode ser confirmada: "
                    f"não foi encontrado o DP de destino {order['destination']}"
                )
                return

            await self.send_message(
                behaviour,
                receiver=dp_jid,
                performative="inform",
                message_type="delivery_completed",
                payload=payload
            )
            self.completed_delivery_history[req_id] = payload
            self.failed_delivery_history.pop(req_id, None)

            self.current_load -= quantity

            # Atualiza o estado do pedido
            order["status"] = "completed"

            self.log(
                f"Entrega {req_id} concluída | "
                f"{quantity} unidades entregues em {order['destination']} | "
                f"Carga restante: {self.current_load}"
            )

            self.event(
                "delivery_completed",
                req_id=req_id,
                resource=order["resource"],
                delivered_quantity=quantity,
                destination=order["destination"]
            )
            self.event(
                "delivery_confirmation_sent",
                req_id=req_id,
                destination=order["destination"],
                dp_jid=dp_jid,
            )

            # Remove o pedido da lista de pedidos ativos
            del self.current_orders[req_id]

        # Marca a paragem como concluída
        stop["completed"] = True

        # Atualiza o estado do transporte
        self.busy = bool(
            self.current_orders or self.pending_reservations
        )

        # Remove as paragens que já foram concluídas
        self.planned_stops = [
            planned_stop
            for planned_stop in self.planned_stops
            if not planned_stop["completed"]
        ]

    async def send_authorization_response(
        self, behaviour, receiver, req_id, attempt, status, reason=None
    ):
        """Confirma ao DP se a autorização foi aceite ou rejeitada.

        Args:
            behaviour (Behaviour): Comportamento SPADE que está a tratar a mensagem e envia as
                respostas.
            receiver (str): Endereço do DP.
            req_id (str): Identificador do pedido.
            attempt (int): Número da tentativa do pedido.
            status (str): Estado da resposta: accepted ou rejected.
            reason (str | None): Motivo da rejeição.
        """
        await self.send_message(
            behaviour,
            receiver=receiver,
            performative="inform" if status == "accepted" else "refuse",
            message_type="delivery_authorization_response",
            payload={
                "req_id": req_id,
                "transport_id": str(self.jid),
                "attempt": attempt,
                "status": status,
                "reason": reason,
            },
        )

    async def handle_pickup_rejected(self, message, behaviour):
        """Trata a recusa de uma recolha por parte do armazém.

        Acontece, por exemplo, quando a reserva já não existe: a
        carga dessa origem não foi carregada e o pedido falha, para o DP
        voltar a tentar.

        Args:
            message (dict): Mensagem recebida, já descodificada.
            behaviour (Behaviour): Comportamento SPADE que está a tratar a mensagem e envia as
                respostas.
        """
        payload = message["payload"]
        req_id = payload["req_id"]
        origin = payload["origin"]
        order = self.current_orders.get(req_id)
        expected_wh = self.directory.get("warehouses", {}).get(origin)
        if order is None or order["attempt"] != payload["attempt"] or message["sender"] != expected_wh:
            self.log(f"Rejeição de recolha ignorada para {req_id}.")
            return
        quantity = order["loaded_by_origin"].pop(origin, 0)
        self.current_load = max(0, self.current_load - quantity)
        self.reserved_capacity += quantity
        self.log(
            f"Recolha de {req_id} em {origin} recusada pelo armazém "
            f"({payload['reason']}); a carga não foi levada."
        )
        self.event(
            "pickup_reverted", req_id=req_id, origin=origin,
            quantity=quantity, reason=payload["reason"],
        )
        await self.fail_current_orders("pickup_rejected", behaviour, req_ids={req_id})
        self.calculate_route()

    async def handle_cargo_return_response(self, message, behaviour):
        """Confirma a devolução de carga ao armazém.

        Args:
            message (dict): Mensagem recebida, já descodificada.
            behaviour (Behaviour): Comportamento SPADE que está a tratar a mensagem e envia as
                respostas.
        """
        payload = message["payload"]
        return_id = payload["return_id"]
        record = self.pending_cargo_returns.get(return_id)
        if record is None:
            return
        expected_warehouse = record["warehouse_jid"]
        if message["sender"] != expected_warehouse or payload["warehouse_id"] != message["sender"]:
            self.log(f"ACK de devolução rejeitado para {return_id}: armazém inesperado.")
            return
        if payload["status"] in {"returned", "already_returned"}:
            self.pending_cargo_returns.pop(return_id, None)
            self.event(
                "cargo_return_confirmed", return_id=return_id,
                req_id=payload["req_id"], delivery_id=payload["delivery_id"],
                quantity=payload["quantity"], status=payload["status"],
            )
        else:
            self.pending_cargo_returns.pop(return_id, None)
            self.event(
                "cargo_return_rejected", return_id=return_id,
                req_id=payload["req_id"], delivery_id=payload["delivery_id"],
                status=payload["status"],
            )
            self.log(f"Armazém rejeitou definitivamente a devolução {return_id}.")

    async def handle_delivery_status_request(self, message, behaviour):
        """Responde a consultas de estado e reenvia o resultado terminal original.

        Args:
            message (dict): Mensagem recebida, já descodificada.
            behaviour (Behaviour): Comportamento SPADE que está a tratar a mensagem e envia as
                respostas.
        """
        payload = message["payload"]
        req_id = payload["req_id"]
        delivery_id = payload["delivery_id"]
        attempt = payload["attempt"]
        sender = message["sender"]

        order = self.current_orders.get(req_id)
        completed = self.completed_delivery_history.get(req_id)
        failed = self.failed_delivery_history.get(req_id)

        expected_dp = None
        if order is not None:
            expected_dp = order.get("dp_jid")
        elif completed is not None:
            expected_dp = self.directory.get("dps", {}).get(completed.get("destination"))
        elif failed is not None:
            expected_dp = self.directory.get("dps", {}).get(failed.get("destination"))
        if expected_dp is not None and sender != expected_dp:
            self.log(f"Consulta de estado não autorizada para {req_id} ignorada.")
            return

        if order is not None and order.get("delivery_id") == delivery_id and order.get("attempt") == attempt:
            status = "in_progress"
            loaded = sum(order.get("loaded_by_origin", {}).values())
            location = self.node
        elif completed is not None and completed.get("delivery_id") == delivery_id and completed.get("attempt") == attempt:
            status = "completed"
            loaded = completed.get("delivered_quantity", 0)
            location = completed.get("destination", self.node)
            await self.send_message(
                behaviour, receiver=sender, performative="inform",
                message_type="delivery_completed", payload=completed
            )
        elif failed is not None and failed.get("delivery_id") == delivery_id and failed.get("attempt") == attempt:
            status = "failed"
            loaded = failed.get("loaded_quantity", 0)
            location = failed.get("location", self.node)
            await self.send_message(
                behaviour, receiver=sender, performative="failure",
                message_type="delivery_failed", payload=failed
            )
        else:
            status = "unknown"
            loaded = 0
            location = self.node

        await self.send_message(
            behaviour,
            receiver=sender,
            performative="inform",
            message_type="delivery_status_response",
            payload={
                "req_id": req_id,
                "delivery_id": delivery_id,
                "attempt": attempt,
                "transport_id": str(self.jid),
                "status": status,
                "loaded_quantity": loaded,
                "location": location,
            },
        )

    # Trata as autorizações de entrega recebidas dos pontos de distribuição
    async def handle_delivery_authorization(self, message, behaviour):
        """Aceita ou rejeita a autorização de entrega do DP e responde-lhe.

        Args:
            message (dict): Mensagem recebida, já descodificada.
            behaviour (Behaviour): Comportamento SPADE que está a tratar a mensagem e envia as
                respostas.
        """

        payload = message["payload"]
        req_id = payload["req_id"]
        quantity = payload["quantity"]
        attempt = payload["attempt"]
        dp_jid = message["sender"]

        # A resposta é sempre enviada ao remetente, mesmo perante rejeição.
        if payload["transport_id"] != str(self.jid):
            reason = "Autorização destinada a outro transporte"
            self.log(f"Autorização {req_id} recusada: {reason}.")
            await self.send_authorization_response(
                behaviour, dp_jid, req_id, attempt, "rejected", reason
            )
            return

        # Uma autorização repetida para um pedido já registado é idempotente.
        existing_order = self.current_orders.get(req_id)
        if existing_order is not None:
            if (
                existing_order["attempt"] == attempt
                and existing_order.get("dp_jid") == dp_jid
            ):
                await self.send_authorization_response(
                    behaviour, dp_jid, req_id, attempt, "accepted"
                )
            else:
                await self.send_authorization_response(
                    behaviour, dp_jid, req_id, attempt, "rejected",
                    "Pedido já existente, mas a tentativa ou o DP não corresponde"
                )
            return

        reservation = self.pending_reservations.get(req_id)
        if reservation is None:
            reason = "Não existe reserva de capacidade ativa"
            self.log(f"Autorização {req_id} recusada: {reason}.")
            await self.send_authorization_response(
                behaviour, dp_jid, req_id, attempt, "rejected", reason
            )
            return

        # Confirma que a autorização vem do DP responsável pela reserva.
        if dp_jid != reservation["dp_jid"]:
            reason = "Autorização enviada por um DP diferente do responsável pela reserva"
            self.log(f"Autorização {req_id} recusada: {reason}.")
            await self.send_authorization_response(
                behaviour, dp_jid, req_id, attempt, "rejected", reason
            )
            return

        # Confirma que a autorização corresponde à proposta anteriormente aceite.
        if (
            attempt != reservation["attempt"]
            or quantity != reservation["accepted_quantity"]
            or payload["resource"] != reservation["resource"]
            or payload["origins"] != reservation["origins"]
            or payload["destination"] != reservation["destination"]
        ):
            reason = "Dados diferentes da proposta aceite"
            self.log(f"Autorização {req_id} recusada: {reason}.")
            await self.send_authorization_response(
                behaviour, dp_jid, req_id, attempt, "rejected", reason
            )
            return

        source_quantities = payload["source_quantities"]
        if (
            set(source_quantities.keys()) != set(reservation["origins"])
            or any(type(q) is not int or q <= 0 for q in source_quantities.values())
            or sum(source_quantities.values()) != quantity
        ):
            reason = "Quantidades por origem inválidas"
            self.log(f"Autorização {req_id} recusada: {reason}.")
            await self.send_authorization_response(
                behaviour, dp_jid, req_id, attempt, "rejected", reason
            )
            return

        # Reavalia o percurso no momento da autorização, porque a localização
        # do transporte e as paragens podem ter mudado desde a reserva.
        if self.out_of_service_until is not None:
            compatible, route_reason, candidate_stops = (
                False, "Veículo imobilizado depois de um acidente", None
            )
        else:
            compatible, route_reason, candidate_stops = self.evaluate_new_request(
                payload,
                exclude_reservation=req_id,
            )

        if not compatible:
            self.reserved_capacity -= reservation["accepted_quantity"]
            del self.pending_reservations[req_id]
            self.busy = bool(self.current_orders or self.pending_reservations)
            self.calculate_route()

            reason = route_reason or "Percurso impossível com as estradas atualmente conhecidas"
            self.log(f"Autorização {req_id} rejeitada: {reason}.")
            await self.send_authorization_response(
                behaviour, dp_jid, req_id, attempt, "rejected", reason
            )
            return

        # Regista o pedido e aplica a sequência de paragens encontrada.
        self.register_order(payload)

        # Guarda o DP responsável também no pedido já autorizado.
        self.current_orders[req_id]["dp_jid"] = dp_jid

        active_req_ids = set(self.current_orders.keys())
        self.planned_stops = [
            stop for stop in candidate_stops
            if stop.get("req_id") in active_req_ids
        ]
        route = self.calculate_route()

        if route is None:
            del self.current_orders[req_id]
            self.planned_stops = [
                stop for stop in self.planned_stops
                if stop.get("req_id") != req_id
            ]

            self.reserved_capacity -= reservation["accepted_quantity"]
            del self.pending_reservations[req_id]
            self.calculate_route()
            self.busy = bool(self.current_orders or self.pending_reservations)

            reason = "Percurso impossível com as estradas atualmente conhecidas"
            self.log(f"Autorização {req_id} rejeitada: {reason}.")
            await self.send_authorization_response(
                behaviour, dp_jid, req_id, attempt, "rejected", reason
            )
            return

        # A capacidade já estava reservada desde a resposta ao transport_request.
        del self.pending_reservations[req_id]
        self.busy = True

        self.log(
            f"Autorização {req_id} aceite | Quantidade: {quantity} | "
            f"Percurso: {self.current_route}"
        )
        await self.send_authorization_response(
            behaviour, dp_jid, req_id, attempt, "accepted"
        )

    # Procura a melhor posição para inserir uma sequência de novas paragens,
    # sem alterar a ordem das paragens que já estavam planeadas.
    
    def find_best_insertion(self, existing_stops, new_stops):
        """Procura onde inserir as paragens novas para a rota ficar mais curta.

        Args:
            existing_stops (list[dict]): Paragens já planeadas.
            new_stops (list[dict]): Paragens do novo pedido.

        Returns:
            tuple[list[dict], float, str | None]: Paragens pela melhor ordem, distância total e
                motivo de rejeição por falta de energia (None se não houver).
        """

        existing_count = len(existing_stops)
        new_count = len(new_stops)

        if new_count == 0:
            _, distance = self.calculate_route_for_stops(existing_stops)
            return existing_stops, distance, None

        # Se já existe uma paragem planeada, mantemo-la em primeiro lugar:
        # o transporte pode já estar a deslocar-se para esse destino.
        has_committed_first_stop = any(
            not stop["completed"] for stop in self.planned_stops
        )
        min_position = 1 if has_committed_first_stop and existing_count else 0
        total_count = existing_count + new_count

        best_stops = None
        best_distance = float("inf")
        energy_rejection_reason = None

        # Testa diferentes posições de inserção.
        for positions in combinations(
            range(min_position, total_count), new_count
        ):
            insertion_positions = set(positions)
            candidate_stops = []
            existing_index = 0
            new_index = 0

            for index in range(total_count):
                if index in insertion_positions:
                    candidate_stops.append(new_stops[new_index])
                    new_index += 1
                else:
                    candidate_stops.append(existing_stops[existing_index])
                    existing_index += 1

            # Verifica se o percurso é possível.
            _, candidate_distance = self.calculate_route_for_stops(
                candidate_stops
            )

            if candidate_distance == float("inf"):
                continue

            
            # Com energia ativa, verifica-a antes de aceitar esta sequência.
            if self.energy_enabled:

                # Verifica o combustível dos camiões.
                if self.kind == "truck":
                    energy_ok, energy_reason = (
                        self.truck_route_has_enough_fuel(candidate_stops)
                    )

                # Verifica a bateria dos drones.
                elif self.kind == "drone":
                    energy_ok, energy_reason = (
                        self.drone_route_has_enough_battery(candidate_stops)
                    )

                else:
                    energy_ok, energy_reason = True, None

                if not energy_ok:
                    if energy_rejection_reason is None:
                        energy_rejection_reason = energy_reason
                    continue

            # Escolhe a sequência mais curta entre as viáveis.
            if candidate_distance < best_distance:
                best_distance = candidate_distance
                best_stops = candidate_stops

        return best_stops, best_distance, energy_rejection_reason

    # Avalia se um novo pedido é compatível com a rota atual.
    # Devolve também a sequência de paragens com a melhor inserção encontrada.
    def evaluate_new_request(self, payload, exclude_reservation=None):
        """Avalia se o transporte consegue aceitar um novo pedido.

        Args:
            payload (dict): Pedido de transporte (cfp).
            exclude_reservation (str | None): Pedido cuja reserva não conta na avaliação.

        Returns:
            tuple[bool, str | None, list[dict] | None]: Se aceita, o motivo da recusa e as
                paragens candidatas.
        """

        # Recolhe as paragens dos pedidos que já estão atribuídos.
        existing_stops = [
            stop for stop in self.planned_stops
            if not stop["completed"]
        ]

        # Considera também as paragens dos pedidos pendentes de autorização,
        # exceto a reserva que está neste momento a ser autorizada.
        for req_id, reservation in self.pending_reservations.items():
            if req_id == exclude_reservation:
                continue
            existing_stops.extend(reservation["stops"])

        # Calcula a distância do percurso que já está planeado.
        _, current_distance = self.calculate_route_for_stops(
            existing_stops
        )

        if current_distance == float("inf"):
            return False, "O percurso atual não é possível", None

        # Prepara as novas paragens, mantendo a ordem das recolhas.
        new_stops = []
        source_quantities = payload.get("source_quantities", {})

        for origin in payload["origins"]:
            new_stops.append({
                "node": origin,
                "type": "pickup",
                "req_id": payload["req_id"],
                "quantity": source_quantities.get(origin, 0),
                "completed": False,
            })

        # A entrega tem de ocorrer depois de todas as recolhas deste pedido.
        new_stops.append({
            "node": payload["destination"],
            "type": "delivery",
            "req_id": payload["req_id"],
            "quantity": payload["quantity"],
            "completed": False,
        })

        
        # Testa diferentes posições de inserção e escolhe a sequência
        # mais curta entre aquelas que são viáveis em termos de percurso
        # e, com energia ativa, também em termos de combustível ou bateria.
        (
            candidate_stops,
            candidate_distance,
            energy_reason,
        ) = self.find_best_insertion(
            existing_stops,
            new_stops,
        )

        if candidate_stops is None or candidate_distance == float("inf"):
            return (
                False,
                energy_reason or "Não existe um percurso possível",
                None,
            )

        # O limite de desvio só faz sentido quando já existe um percurso
        # para preservar. Se o transporte está livre (sem paragens pendentes),
        # a distância da primeira viagem não é um desvio: é o percurso normal.
        if existing_stops:
            detour = candidate_distance - current_distance
        else:
            detour = 0.0

        if detour > self.max_route_detour_km:
            # Fila: em vez de desviar a rota atual (o que atrasaria as
            # entregas já aceites), o pedido fica para o fim da rota.
            queued_stops = list(existing_stops) + new_stops
            _, queued_distance = self.calculate_route_for_stops(queued_stops)
            queued_ok = queued_distance != float("inf")
            if queued_ok and self.energy_enabled:
                if self.kind == "truck":
                    queued_ok, _ = self.truck_route_has_enough_fuel(queued_stops)
                elif self.kind == "drone":
                    queued_ok, _ = self.drone_route_has_enough_battery(queued_stops)
            if queued_ok:
                return True, None, queued_stops
            return (
                False,
                f"Novo pedido exige um desvio de {detour:.2f} km "
                f"(máximo: {self.max_route_detour_km:.2f} km) e não cabe no fim da rota",
                None,
            )

        return True, None, candidate_stops

    # Trata os pedidos de transporte recebidos dos pontos de distribuição
    async def handle_transport_request(self, message, behaviour):
        """Responde ao cfp do DP com propose (distância adicional) ou refuse.

        Args:
            message (dict): Mensagem recebida, já descodificada.
            behaviour (Behaviour): Comportamento SPADE que está a tratar a mensagem e envia as
                respostas.
        """

        # Vai buscar os dados do pedido
        payload = message["payload"]
        req_id = payload["req_id"]
        quantity = payload["quantity"]

        accepted_quantity = 0
        status = "rejected"
        reason = None
        eta_plan = None

        # Evita aceitar novamente um pedido já conhecido
        if (
            req_id in self.current_orders
            or req_id in self.pending_reservations
        ):
            reason = "Pedido já recebido anteriormente"

        # Um veículo imobilizado depois de um acidente não assume pedidos
        elif self.out_of_service_until is not None:
            reason = "Veículo imobilizado depois de um acidente"

        # Um transporte parado sem energia não pode assumir novos pedidos
        elif self.energy_blocked:
            reason = "Sem energia para operar (aguarda reabastecimento)"

        else:

            # Calcula a capacidade que ainda está disponível
            available_capacity = (
                self.capacity - self.current_load - self.reserved_capacity
            )

            accepted_quantity = min(quantity, available_capacity)

            # Verifica se existe capacidade disponível
            if accepted_quantity <= 0:
                accepted_quantity = 0
                reason = "Sem capacidade disponível"

            # Se o transporte já estiver ocupado, avalia a compatibilidade da rota
            elif self.busy:

                compatible, route_reason, eta_plan = self.evaluate_new_request(payload)

                if not compatible:
                    accepted_quantity = 0
                    reason = route_reason

            # Define o estado da resposta
            if accepted_quantity > 0:

                if accepted_quantity == quantity:
                    status = "accepted"
                else:
                    status = "partially_accepted"
                    reason = (
                        "Capacidade insuficiente para transportar "
                        "a quantidade total"
                    )

                # Cria as paragens previstas para esta reserva
                reservation_stops = []

                for origin in payload["origins"]:
                    reservation_stops.append({
                        "node": origin,
                        "type": "pickup",
                        "req_id": req_id
                    })

                reservation_stops.append({
                    "node": payload["destination"],
                    "type": "delivery",
                    "req_id": req_id
                })

                # Guarda a reserva provisória de capacidade
                self.pending_reservations[req_id] = {
                    "accepted_quantity": accepted_quantity,
                    "resource": payload["resource"],
                    "origins": list(payload["origins"]),
                    "destination": payload["destination"],
                    "stops": reservation_stops,
                    "created_at": self.world.now(),
                    "attempt": payload["attempt"],
                    "dp_jid": message["sender"],
                }

                # Reserva imediatamente a capacidade aceite
                self.reserved_capacity += accepted_quantity

                # Atualiza o estado do transporte
                self.busy = True

        remaining_capacity = (
            self.capacity - self.current_load - self.reserved_capacity
        )

        self.log(
            f"Pedido {req_id}: solicitadas {quantity} unidades | "
            f"capacidade restante: {remaining_capacity} | "
            f"quantidade aceite: {accepted_quantity} | "
            f"estado: {status}"
        )

        # Estimativa do tempo até concluir a entrega (ETA), calculada pelo
        # próprio transporte a partir da sua posição atual e do mapa que
        # conhece. O DP usa-a para escolher entre as propostas.
        eta_min = None
        if accepted_quantity > 0:
            eta_stops = (
                [{"node": origin} for origin in payload["origins"]]
                + [{"node": payload["destination"]}]
            )
            # Transporte ocupado: o ETA conta com as paragens que já tem
            # antes da entrega deste pedido (incluindo pedidos em fila).
            if eta_plan:
                delivery_index = max(
                    (i for i, stop in enumerate(eta_plan)
                     if stop.get("req_id") == req_id and stop.get("type") == "delivery"),
                    default=None,
                )
                if delivery_index is not None:
                    eta_stops = eta_plan[:delivery_index + 1]
            _, eta_distance = self.calculate_route_for_stops(eta_stops)
            if eta_distance != float("inf"):
                eta_min = round(self.world.travel_time(eta_distance, self.kind), 2)

        # Envia a resposta ao ponto de distribuição
        await self.send_message(
            behaviour,
            receiver=message["sender"],
            performative=performative_for("transport_response", status),
            message_type="transport_response",
            payload={
                "req_id": req_id,
                "transport_id": str(self.jid),
                "attempt": payload["attempt"],
                "requested_quantity": quantity,
                "accepted_quantity": accepted_quantity,
                "status": status,
                "reason": reason,
                "location": self.node,
                "eta_min": eta_min
            }
        )

    # Trata cancelamentos de pedidos que ainda aguardam autorização
    async def handle_cancellation(self, message, behaviour):
        """Liberta a capacidade reservada para um pedido cancelado.

        Args:
            message (dict): Mensagem recebida, já descodificada.
            behaviour (Behaviour): Comportamento SPADE que está a tratar a mensagem e envia as
                respostas.
        """

        # Vai buscar os dados do cancelamento
        payload = message["payload"]
        req_id = payload["req_id"]

        # Só é necessário libertar capacidade se o pedido ainda estiver pendente
        reservation = self.pending_reservations.get(req_id)

        if reservation is None:
            self.log(
                f"Cancelamento {req_id} recebido, mas não existe reserva pendente"
            )
            return

        # Confirma que o cancelamento vem do DP responsável pela reserva.
        if message["sender"] != reservation["dp_jid"]:
            self.log(
                f"Cancelamento {req_id} ignorado: "
                f"remetente não corresponde ao DP responsável pela reserva"
            )
            return

        attempt = payload["attempt"]

        if attempt != reservation["attempt"]:
            self.log(
                f"Cancelamento {req_id} ignorado: attempt não corresponde à reserva"
            )
            return

        # Liberta a capacidade reservada para este pedido
        self.reserved_capacity -= reservation["accepted_quantity"]

        # Remove a reserva pendente
        del self.pending_reservations[req_id]

        # Atualiza o estado do transporte
        self.busy = bool(
            self.current_orders or self.pending_reservations
        )

        self.log(
            f"Reserva do pedido {req_id} cancelada | "
            f"Capacidade libertada: {reservation['accepted_quantity']}"
        )

    # Trata os avisos de estradas (road_report) dos Scouts e dos outros veículos
    async def handle_road_report(self, message, behaviour):
        """Atualiza o mapa próprio com o relatório de uma estrada.

        Args:
            message (dict): Mensagem recebida, já descodificada.
            behaviour (Behaviour): Comportamento SPADE que está a tratar a mensagem e envia as
                respostas.
        """

        payload = message["payload"]

        road_id = payload["road_id"]
        status = payload["status"]

        # Guarda ou atualiza o estado conhecido da estrada
        self.known_roads[road_id] = status
        self.event(
            "road_report_source",
            road_id=road_id,
            status=status,
            source=payload.get("source", "scout"),
        )

        self.log(
            f"Relatório recebido: estrada {road_id} "
            f"está {status}"
        )

        self.event(
            "road_report_received",
            road_id=road_id,
            status=status
        )