"""Agente Armazém.

Guarda o stock, reserva-o para o DP, entrega-o aos transportes e repõe a carga
que não chegou ao destino.
"""

import asyncio
from support.base import BaseAgent
from messages import performative_for
from config import RESERVATION_TTL_MIN
from spade.behaviour import OneShotBehaviour
from spade.behaviour import CyclicBehaviour

class WarehouseAgent(BaseAgent):
    """Armazém: responde aos pedidos de recursos e gere reservas e stock.

    Attributes:
        SERVICE (str): Serviço anunciado no DF.
        NEEDS (tuple): Serviços que procura no DF.
        reservations (dict): Reservas ativas, por (req_id, attempt).
        known_transports (dict): Última informação conhecida de cada transporte.
        completed_deliveries (set): Entregas já processadas.
        completed_pickups (set): Recolhas já processadas.
        completed_cargo_returns (set): Devoluções de carga já processadas.
    """
    SERVICE = "warehouse"  # serviço anunciado no DF (páginas amarelas)
    # Procura no DF: quem lhe pede bens (DPs) e quem os vem buscar
    NEEDS = ("dp", "truck", "drone")
    class ReservationTTLMonitor(CyclicBehaviour):
        """Liberta as reservas que passaram o prazo (RESERVATION_TTL_MIN)."""
        async def run(self):
            """Percorre as reservas e liberta as que expiraram.

            Overrides:
                CyclicBehaviour.run
            """
            now = self.agent.world.now()
            for reservation_id, reservation in list(self.agent.reservations.items()):
                created_at = reservation.get("created_at", now)
                if now - created_at >= RESERVATION_TTL_MIN:
                    released = self.agent.reservations.pop(reservation_id, None)
                    if released is not None:
                        self.agent.log(
                            f"Reserva {reservation_id[0]} expirada por TTL; "
                            f"libertadas {released['quantity']} unidades de {released['resource']}."
                        )
                        self.agent.event(
                            "stock_reservation_expired",
                            req_id=reservation_id[0],
                            attempt=reservation_id[1],
                            resource=released["resource"],
                            quantity=released["quantity"],
                            ttl_min=RESERVATION_TTL_MIN,
                        )
            await asyncio.sleep(self.agent.world.sim_to_real(1))

    def __init__(self, jid, password, world, node, directory):
        """Cria o armazém sem reservas.

        Args:
            jid (str): Endereço XMPP do agente.
            password (str): Palavra-passe do agente no servidor XMPP.
            world (World): Mundo partilhado.
            node (str): Nó do mapa onde o armazém está.
            directory (dict): Diretório com o endereço do DF.
        """
        # chama o __init__ da BaseAgent com os mesmos 5 argumentos (super().__init__)
        # (o armazém não usa mapa: não se desloca e não escolhe rotas)

        super().__init__(jid, password, world, node, directory)
        self.reservations = {}

        # Última informação conhecida sobre cada transporte
        self.known_transports = {}

        # Guarda os identificadores das entregas já processadas
        self.completed_deliveries = set()
        
        # Guarda as recolhas já processadas para evitar descontos duplicados
        self.completed_pickups = set()

        # Devoluções de carga recuperada após falhas não relacionadas com acidentes.
        self.completed_cargo_returns = set()

    class Hello(OneShotBehaviour):
        """Regista o evento de arranque do armazém."""
        async def run(self):
            """Escreve o stock inicial e regista o evento agent_ready.

            Overrides:
                OneShotBehaviour.run
            """
            node = self.agent.node
            stock = self.agent.world.stock[node]
            self.agent.log(f"pronto em {node} | stock: {stock}")
            self.agent.event("agent_ready", role="warehouse", node=node, stock=stock)
    
    async def setup(self):
        """Regista os tratadores de mensagens do armazém e arranca os comportamentos.

        Overrides:
            BaseAgent.setup
        """
        # Inicializa os comportamentos comuns do BaseAgent
        await super().setup()

        # Regista os handlers das mensagens que o Warehouse sabe tratar
        self.register_handler("resource_request", self.handle_resource_request)
        self.register_handler("stock_reservation", self.handle_stock_reservation)
        self.register_handler("cancellation", self.handle_cancellation)
        self.register_handler("pickup_completed", self.handle_pickup_completed)
        self.register_handler("cargo_returned", self.handle_cargo_returned)
        self.register_handler("stock_reservation_keepalive", self.handle_stock_reservation_keepalive)
        self.register_handler("status_update",self.handle_status_update)
        
        # Adiciona o comportamento específico do Warehouse
        self.add_behaviour(self.Hello())
        self.add_behaviour(self.ReservationTTLMonitor())
    
    # Trata os pedidos de recursos recebidos dos pontos de distribuição
    async def handle_resource_request(self, message, behaviour):
        """Responde a um pedido de recursos (propose ou refuse).

        Args:
            message (dict): Mensagem recebida, já descodificada.
            behaviour (Behaviour): Comportamento SPADE que está a tratar a mensagem e envia as
                respostas.
        """

        # Vai buscar os dados do pedido
        payload = message["payload"]
        req_id = payload["req_id"]
        resource = payload["resource"]
        quantity = payload["quantity"]
        destination = payload["destination"]
        attempt = payload["attempt"]

        # Consulta o stock total existente no armazém
        stock = self.world.stock[self.node].get(resource, 0)

        # Calcula a quantidade de stock que já está reservada
        # para outros pedidos deste mesmo recurso
        reserved_quantity = sum(
            reservation["quantity"]
            for reservation in self.reservations.values()
            if reservation["resource"] == resource
        )

        # Calcula o stock que continua disponível,
        # descontando as quantidades já reservadas
        available_stock = max(0, stock - reserved_quantity)

        # Calcula a quantidade que o armazém consegue disponibilizar
        # sem comprometer reservas que já foram efetuadas
        accepted_quantity = min(available_stock, quantity)

        # Define o estado da resposta
        if accepted_quantity == quantity:
            status = "accepted"
            reason = "Stock suficiente"
        elif accepted_quantity > 0:
            status = "partially_accepted"
            reason = "Stock insuficiente para satisfazer o pedido completo"
        else:
            status = "rejected"
            reason = "Sem stock disponível"

        self.log(
            f"Pedido {req_id}: {quantity} unidades de {resource} "
            f"para {destination} | stock disponível: {available_stock} "
            f"| contribuição possível: {accepted_quantity}"
        )

        # Envia a resposta ao ponto de distribuição
        await self.send_message(
            behaviour,
            receiver=message["sender"],
            performative=performative_for("warehouse_response", status),
            message_type="warehouse_response",
            payload={
                "req_id": req_id,
                "attempt": attempt,
                "status": status,
                "accepted_quantity": accepted_quantity,
                "reason": reason
            }
        )

    # Trata os pedidos de reserva de stock recebidos dos pontos de distribuição
    async def handle_stock_reservation(self, message, behaviour):
        """Reserva o stock proposto ao DP e responde.

        Args:
            message (dict): Mensagem recebida, já descodificada.
            behaviour (Behaviour): Comportamento SPADE que está a tratar a mensagem e envia as
                respostas.
        """

        # Vai buscar os dados do pedido
        payload = message["payload"]
        req_id = payload["req_id"]
        attempt = payload["attempt"]
        resource = payload["resource"]
        quantity = payload["quantity"]

        # Identifica a reserva através do pedido e da tentativa
        reservation_id = (req_id, attempt)

        # Verifica se esta reserva já foi efetuada
        if reservation_id in self.reservations:
            reservation = self.reservations[reservation_id]

            # Verifica se o novo pedido corresponde à reserva original
            if (
                reservation["resource"] == resource
                and reservation["quantity"] == quantity
            ):

                # Se os dados forem iguais, devolve a confirmação anterior
                self.log(
                    f"Reserva duplicada identificada para o pedido {req_id}. "
                    f"A devolver a confirmação anterior."
                )

                status = "reserved"
                reserved_quantity = reservation["quantity"]
                reason = None

            else:
                # Se os dados forem diferentes, rejeita o novo pedido
                self.log(
                    f"Reserva rejeitada para o pedido {req_id}: "
                    f"já existe uma reserva com dados diferentes."
                )

                status = "rejected"
                reserved_quantity = 0
                reason = "Já existe uma reserva com dados diferentes para este pedido"

            # Envia a resposta ao ponto de distribuição
            await self.send_message(
                behaviour,
                receiver=message["sender"],
                performative=performative_for("reservation_response", status),
                message_type="reservation_response",
                payload={
                    "req_id": req_id,
                    "attempt": attempt,
                    "status": status,
                    "reserved_quantity": reserved_quantity,
                    "reason": reason
                }
            )
            return

        # Consulta o stock total e calcula o stock já reservado
        stock = self.world.stock[self.node].get(resource, 0)

        reserved_quantity = sum(
            reservation["quantity"]
            for reservation in self.reservations.values()
            if reservation["resource"] == resource
        )

        # Calcula o stock que ainda está disponível para reserva
        available_stock = max(0, stock - reserved_quantity)

        # Verifica se existe stock suficiente para a reserva
        if available_stock >= quantity:

            # Guarda a reserva sem alterar o stock físico
            self.reservations[reservation_id] = {
                "resource": resource,
                "quantity": quantity,
                "created_at": self.world.now(),
            }

            status = "reserved"
            reserved_quantity = quantity
            reason = None

            self.log(
                f"Reserva efetuada para o pedido {req_id}: "
                f"{quantity} unidades de {resource}"
            )

        else:
            status = "rejected"
            reserved_quantity = 0
            reason = "Stock disponível insuficiente para efetuar a reserva"

            self.log(
                f"Reserva rejeitada para o pedido {req_id}: "
                f"solicitadas {quantity}, disponíveis {available_stock}"
            )

        # Envia a resposta ao ponto de distribuição
        await self.send_message(
            behaviour,
            receiver=message["sender"],
            performative=performative_for("reservation_response", status),
            message_type="reservation_response",
            payload={
                "req_id": req_id,
                "attempt": attempt,
                "status": status,
                "reserved_quantity": reserved_quantity,
                "reason": reason
            }
        )

    # Trata os pedidos de cancelamento recebidos dos pontos de distribuição
    async def handle_cancellation(self, message, behaviour):
        """Liberta (total ou parcialmente) a reserva cancelada.

        Args:
            message (dict): Mensagem recebida, já descodificada.
            behaviour (Behaviour): Comportamento SPADE que está a tratar a mensagem e envia as
                respostas.
        """

        payload = message["payload"]
        req_id = payload["req_id"]
        attempt = payload["attempt"]
        reason = payload["reason"]

        reservation_id = (req_id, attempt)

        # Entrega parcial: liberta só release_quantity unidades da reserva
        # (o resto continua reservado para o transporte que as vai recolher)
        release = payload.get("release_quantity")
        if release is not None and reservation_id in self.reservations:
            reservation = self.reservations[reservation_id]
            released = min(release, reservation["quantity"])
            reservation["quantity"] -= released
            if reservation["quantity"] <= 0:
                del self.reservations[reservation_id]
            self.log(
                f"Reserva do pedido {req_id} reduzida em {released} unidades "
                f"de {reservation['resource']} (entrega parcial)."
            )
            self.event(
                "stock_partially_released",
                req_id=req_id,
                resource=reservation["resource"],
                quantity=released,
            )
            await self.send_message(
                behaviour,
                receiver=message["sender"],
                performative="inform",
                message_type="cancellation_response",
                payload={
                    "req_id": req_id,
                    "attempt": attempt,
                    "status": "cancelled",
                    "reason": f"Libertadas {released} unidades (entrega parcial)",
                },
            )
            return

        # Remove a reserva, se ainda existir. A operação é idempotente:
        # repetir o cancelamento não volta a alterar o stock.
        if reservation_id in self.reservations:
            reservation = self.reservations.pop(reservation_id)

            self.log(
                f"Reserva libertada para o pedido {req_id}, tentativa {attempt}: "
                f"{reservation['quantity']} unidades de {reservation['resource']}"
            )
            status = "cancelled"
            response_reason = "Reserva libertada com sucesso"
        else:
            self.log(
                f"Cancelamento recebido para {req_id}, tentativa {attempt}, "
                "mas a reserva já não existe."
            )
            status = "already_released"
            response_reason = "Não existia reserva ativa; stock já estava livre"

        self.log(
            f"Pedido {req_id}, tentativa {attempt}: cancelamento processado. "
            f"Motivo: {reason}"
        )

        # Confirma ao DP que a reserva já não está bloqueada
        await self.send_message(
            behaviour,
            receiver=message["sender"],
            performative="inform",
            message_type="cancellation_response",
            payload={
                "req_id": req_id,
                "attempt": attempt,
                "status": status,
                "reason": response_reason
            }
        )

    # Trata as confirmações de recolha recebidas dos transportes
    async def handle_pickup_completed(self, message, behaviour):
        """Entrega a carga ao transporte e desconta o stock.

        Args:
            message (dict): Mensagem recebida, já descodificada.
            behaviour (Behaviour): Comportamento SPADE que está a tratar a mensagem e envia as
                respostas.
        """

        # Vai buscar os dados da recolha
        payload = message["payload"]

        req_id = payload["req_id"]
        transport_id = payload["transport_id"]
        resource = payload["resource"]
        quantity = payload["quantity"]
        origin = payload["origin"]
        attempt = payload["attempt"]
        pickup_id = (req_id, transport_id, origin, attempt)      # Cria um identificador único para esta recolha

        # Confirma que a recolha pertence a este armazém
        if origin != self.node:
            self.log(
                f"Recolha rejeitada para o pedido {req_id}: "
                f"armazém de origem incorreto."
            )
            return

        # Verifica se esta recolha já foi processada
        if pickup_id in self.completed_pickups:
            self.log(
                f"Recolha duplicada ignorada para o pedido {req_id}, "
                f"transporte {transport_id}."
            )
            return
        
        # Procura a reserva correspondente ao pedido
        reservation_ids = [
            reservation_id
            for reservation_id in self.reservations
            if reservation_id[0] == req_id
        ]

        # Verifica se existe uma reserva associada ao pedido
        if not reservation_ids:
            self.log(
                f"Recolha do pedido {req_id} recebida, "
                f"mas não existe nenhuma reserva neste armazém."
            )
            await self.reject_pickup(behaviour, message, "no_reservation")
            return

        # Procura a reserva correspondente ao recurso
        reservation_id = next(
            (
                rid for rid in reservation_ids
                if self.reservations[rid]["resource"] == resource
                and (attempt is None or rid[1] == attempt)
            ),
            None
        )

        if reservation_id is None:
            self.log(
                f"Recolha do pedido {req_id} rejeitada: "
                f"não existe reserva para {resource}."
            )
            await self.reject_pickup(behaviour, message, "no_reservation_for_resource")
            return

        # Consulta os dados da reserva
        reservation = self.reservations[reservation_id]

        # Confirma que a quantidade recolhida não ultrapassa a reserva
        if quantity > reservation["quantity"]:
            self.log(
                f"Recolha rejeitada para o pedido {req_id}: "
                f"quantidade superior à reservada."
            )
            await self.reject_pickup(behaviour, message, "quantity_above_reservation")
            return

        # Confirma que existe stock físico suficiente
        if self.world.stock[self.node].get(resource, 0) < quantity:
            self.log(
                f"Recolha rejeitada para o pedido {req_id}: "
                f"stock físico insuficiente."
            )
            await self.reject_pickup(behaviour, message, "insufficient_stock")
            return

        # Atualiza o stock físico do armazém
        self.world.stock[self.node][resource] -= quantity

        # Liberta a quantidade correspondente da reserva
        if quantity == reservation["quantity"]:
            del self.reservations[reservation_id]
        else:
            reservation["quantity"] -= quantity

        # Regista a recolha para evitar processá-la novamente
        self.completed_pickups.add(pickup_id)

        self.log(
            f"Recolha concluída para o pedido {req_id}: "
            f"{quantity} unidades de {resource} "
            f"recolhidas por {transport_id}. "
            f"Stock restante: {self.world.stock[self.node][resource]}"
        )

        # Regista o acontecimento no histórico da simulação
        self.event(
            "pickup_completed",
            req_id=req_id,
            transport_id=transport_id,
            resource=resource,
            quantity=quantity,
            origin=origin,
            attempt=attempt
        )

    async def handle_cargo_returned(self, message, behaviour):
        """Reintegra carga de forma idempotente e confirma o resultado ao transporte.

        Args:
            message (dict): Mensagem recebida, já descodificada.
            behaviour (Behaviour): Comportamento SPADE que está a tratar a mensagem e envia as
                respostas.
        """
        payload = message["payload"]
        known_transports = (
            set(self.directory.get("trucks", {}).keys())
            | set(self.directory.get("drones", {}).keys())
        )
        if payload["transport_id"] != message["sender"] or message["sender"] not in known_transports:
            self.log("Devolução de carga rejeitada: transporte não autorizado.")
            return

        status = "rejected"
        # Só se devolve o que saiu mesmo deste armazém (recolha aceite)
        pickup_id = (payload["req_id"], payload["transport_id"], payload["origin"], payload["attempt"])
        if pickup_id not in self.completed_pickups:
            self.log(f"Devolução rejeitada: a recolha {payload['req_id']} não saiu deste armazém.")
        elif payload["origin"] == self.node and payload["resource"] in self.world.stock[self.node]:
            if payload["return_id"] in self.completed_cargo_returns:
                status = "already_returned"
                self.log(f"Devolução duplicada ignorada: {payload['return_id']}.")
            else:
                self.world.stock[self.node][payload["resource"]] += payload["quantity"]
                self.completed_cargo_returns.add(payload["return_id"])
                status = "returned"
                self.event(
                    "cargo_returned", req_id=payload["req_id"],
                    delivery_id=payload["delivery_id"], return_id=payload["return_id"],
                    resource=payload["resource"], quantity=payload["quantity"], origin=self.node,
                )
                self.log(
                    f"Carga recuperada devolvida ao stock: {payload['quantity']} "
                    f"unidades de {payload['resource']} em {self.node}."
                )
        else:
            self.log("Devolução de carga rejeitada: armazém ou recurso incorreto.")

        await self.send_message(
            behaviour, receiver=message["sender"], performative="inform",
            message_type="cargo_return_response",
            payload={
                "return_id": payload["return_id"], "req_id": payload["req_id"],
                "delivery_id": payload["delivery_id"], "attempt": payload["attempt"],
                "warehouse_id": str(self.jid), "status": status,
                "quantity": payload["quantity"] if status in {"returned", "already_returned"} else 0,
            },
        )

    async def handle_stock_reservation_keepalive(self, message, behaviour):
        """Prolonga uma reserva, se o pedido for do DP certo.

        Args:
            message (dict): Mensagem recebida, já descodificada.
            behaviour (Behaviour): Comportamento SPADE que está a tratar a mensagem e envia as
                respostas.
        """
        payload = message["payload"]
        expected_dp = self.directory.get("dps", {}).get(payload["destination"])
        if expected_dp is not None and message["sender"] != expected_dp:
            self.log("Keepalive de reserva rejeitado: DP não autorizado.")
            return
        reservation = self.reservations.get((payload["req_id"], payload["attempt"]))
        if reservation is not None:
            reservation["created_at"] = self.world.now()
            self.event(
                "stock_reservation_renewed", req_id=payload["req_id"],
                attempt=payload["attempt"], ttl_min=RESERVATION_TTL_MIN,
            )
            return
        # A reserva já não existe (a carga foi recolhida ou a reserva foi
        # libertada): avisa o DP para deixar de a renovar.
        await self.send_message(
            behaviour, receiver=message["sender"], performative="inform",
            message_type="stock_reservation_keepalive_response",
            payload={
                "req_id": payload["req_id"],
                "attempt": payload["attempt"],
                "origin": self.node,
                "status": "closed",
            },
        )

    async def reject_pickup(self, behaviour, message, reason):
        """Avisa o transporte de que a recolha não foi aceite.

        A carga não
        sai do armazém e o stock não é descontado.

        Args:
            behaviour (Behaviour): Comportamento SPADE que está a tratar a mensagem e envia as
                respostas.
            message (dict): Mensagem de recolha recebida.
            reason (str): Motivo da rejeição.
        """
        payload = message["payload"]
        self.event(
            "pickup_rejected", req_id=payload["req_id"],
            transport_id=payload["transport_id"], quantity=payload["quantity"],
            origin=payload["origin"], reason=reason,
        )
        await self.send_message(
            behaviour, receiver=message["sender"], performative="failure",
            message_type="pickup_rejected",
            payload={
                "req_id": payload["req_id"],
                "attempt": payload["attempt"],
                "transport_id": payload["transport_id"],
                "origin": payload["origin"],
                "quantity": payload["quantity"],
                "reason": reason,
            },
        )

    # Recebe e guarda a última atualização de estado de um transporte
    async def handle_status_update(self, message, behaviour):
        """Guarda a última informação de um transporte.

        Args:
            message (dict): Mensagem recebida, já descodificada.
            behaviour (Behaviour): Comportamento SPADE que está a tratar a mensagem e envia as
                respostas.
        """

        payload = message["payload"]
        sender = message["sender"]

        transport_id = payload["transport_id"]

        # Confirma que o remetente corresponde ao transporte indicado
        if sender != transport_id:
            self.log(
                "Status update ignorado: transport_id "
                "não corresponde ao remetente."
            )
            return

        # Confirma que o transporte pertence ao diretório conhecido
        known_ids = (
            set(self.directory.get("trucks", {}).keys())
            | set(self.directory.get("drones", {}).keys())
        )

        if transport_id not in known_ids:
            self.log(
                f"Status update ignorado: transporte desconhecido {transport_id}"
            )
            return

        sim_time = payload["sim_time"]

        # Não aceita atualizações mais antigas do que a já recebida
        previous = self.known_transports.get(transport_id)

        if previous is not None and sim_time < previous["sim_time"]:
            self.log(
                f"Status update antigo ignorado: {transport_id}"
            )
            return

        # Guarda a informação mais recente
        self.known_transports[transport_id] = {
            "transport_type": payload["transport_type"],
            "status": payload["status"],
            "current_location": payload["current_location"],
            "capacity": payload["capacity"],
            "current_load": payload["current_load"],
            "reserved_capacity": payload["reserved_capacity"],
            "available_capacity": payload["available_capacity"],
            "sim_time": sim_time
        }

        self.log(
            f"Estado atualizado de {transport_id} | "
            f"localização: {payload['current_location']} | "
            f"estado: {payload['status']} | "
            f"capacidade disponível: {payload['available_capacity']}"
        )

        self.event(
            "transport_status_received",
            transport_id=transport_id,
            status=payload["status"],
            location=payload["current_location"],
            available_capacity=payload["available_capacity"]
        )