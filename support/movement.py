"""Movimento dos veículos pelas estradas.

Contém o deslocamento ao longo de uma estrada (com consumo de combustível,
verificação de cortes a meio do caminho e acidentes) usado pelos transportes
e pelas ambulâncias.
"""
import asyncio

# De quantos em quantos minutos simulados um veículo verifica, a meio de uma
# estrada, se ela foi cortada (cenário 3: as estradas podem cortar a qualquer
# momento).
CHECK_STEP_MIN = 1.0


class TransportAccident(Exception):
    """Acidente ocorrido durante um segmento de transporte de mercadorias.

    Attributes:
        origin (str): Nó de partida do segmento.
        destination (str): Nó de chegada do segmento.
        distance_km (float): Comprimento do segmento, em km.
        fraction (float): Fração do segmento percorrida quando o acidente ocorre.
    """

    def __init__(self, origin, destination, distance_km, fraction=0.5):
        """Cria o acidente ocorrido no segmento origem-destino.

        Args:
            origin (str): Nó de partida do segmento.
            destination (str): Nó de chegada do segmento.
            distance_km (float): Comprimento do segmento, em km.
            fraction (float): Fração do segmento percorrida quando o acidente ocorre.
        """
        super().__init__(f"Acidente entre {origin} e {destination}")
        self.origin = origin
        self.destination = destination
        self.distance_km = distance_km
        self.fraction = fraction


def sample_transport_accident_fraction(agent):
    """Sorteia se há acidente num segmento e em que ponto dele.

    Args:
        agent (BaseAgent): Agente que vai percorrer o segmento (precisa de ``world`` e
            ``accident_rng``).

    Returns:
        float | None: Fração do segmento em que ocorre o acidente, ou None se não houver
            acidente.
    """
    if not getattr(agent.world, "accidents_enabled", False):
        return None
    rng = getattr(agent, "accident_rng", None)
    probability = getattr(agent, "accident_probability_per_edge", 0.0)
    if rng is None or probability <= 0 or rng.random() >= probability:
        return None
    return rng.uniform(0.1, 0.9)


def maybe_raise_transport_accident(agent, origin, destination, distance_km):
    """Levanta um acidente, se o sorteio o der para este segmento.

    Args:
        agent (BaseAgent): Agente que percorre o segmento.
        origin (str): Nó de partida do segmento.
        destination (str): Nó de chegada do segmento.
        distance_km (float): Comprimento do segmento, em km.

    Raises:
        TransportAccident: Se for sorteado um acidente para este segmento.
    """
    fraction = sample_transport_accident_fraction(agent)
    if fraction is not None:
        agent.event(
            "transport_accident",
            transport_type=getattr(agent, "kind", "unknown"),
            origin=origin,
            destination=destination,
            distance_km=distance_km,
            fraction=fraction,
            probability=getattr(agent, "accident_probability_per_edge", 0.0),
        )
        raise TransportAccident(origin, destination, distance_km, fraction)


async def move_road_edge(
    agent,
    next_node,
    *,
    transport_type=None,
    speed_kmh=None,
    fuel_enabled=False,
    fuel_per_km=0.0,
    fuel_attribute="fuel_remaining",
    fuel_event=None,
    movement_event=None,
):
    """Move um agente por uma estrada, gastando combustível se estiver ativo.

    A escolha da rota e as regras de combustível são da responsabilidade de cada
    agente. Esta função só percorre uma estrada já aprovada.

    Args:
        agent (BaseAgent): Agente que se desloca (o seu ``node`` é atualizado).
        next_node (str): Nó na outra ponta da estrada.
        transport_type (str | None): Tipo de veículo, usado para obter a velocidade quando
            ``speed_kmh`` não é dado.
        speed_kmh (float | None): Velocidade em km/h; tem prioridade sobre
            ``transport_type``.
        fuel_enabled (bool): Se a deslocação gasta combustível.
        fuel_per_km (float): Combustível gasto por km.
        fuel_attribute (str): Nome do atributo do agente onde está o combustível.
        fuel_event (str | None): Evento registado quando se gasta combustível.
        movement_event (str | None): Evento registado quando a deslocação termina.

    Returns:
        float | None: Devolve a distância percorrida (km) se chegou a next_node, ou None se
            a estrada foi cortada enquanto o veículo a percorria: nesse caso o veículo dá
            meia-volta e regressa ao nó de partida (gasta o combustível da ida e da volta) e
            quem chamou deve tratar a estrada como cortada.

    Raises:
        TransportAccident: Se ocorrer um acidente a meio da estrada.
        ValueError: Se não for dado nem ``transport_type`` nem ``speed_kmh``.
    """
    origin_node = agent.node
    edge = agent.world._key(origin_node, next_node)
    distance_km = agent.world.edges[edge]

    if speed_kmh is None:
        if transport_type is None:
            raise ValueError("É necessário indicar transport_type ou speed_kmh")
        travel_minutes = agent.world.travel_time(distance_km, transport_type)
    else:
        travel_minutes = distance_km / speed_kmh * 60.0

    agent.log(
        f"A deslocar-se de {origin_node} para {next_node} "
        f"({distance_km:.2f} km)"
    )

    # Percorre a estrada aos bocados, verificando se foi cortada pelo caminho.
    # O tempo é medido pelo relógio da simulação (world.now) e não somando os
    # bocados: no Windows cada asyncio.sleep curto atrasa até ~15 ms (um minuto
    # simulado são 50 ms) e esse erro acumulava-se, tornando os veículos lentos.
    world = agent.world
    start = world.now()
    end = start + travel_minutes
    elapsed = 0.0
    cut_midway = False

    # Sorteia uma ocorrência por segmento. Quando ocorre, escolhe um ponto
    # intermédio do percurso; o acidente não é lançado apenas depois da chegada.
    accident_fraction = sample_transport_accident_fraction(agent)
    probability = getattr(agent, "accident_probability_per_edge", 0.0)
    accident_at = start + travel_minutes * accident_fraction if accident_fraction is not None else None

    while True:
        now = world.now()
        remaining = end - now
        if remaining <= 0:
            break
        step_target = min(end, now + CHECK_STEP_MIN)
        if accident_at is not None:
            step_target = min(step_target, accident_at)
        await asyncio.sleep(world.sim_to_real(max(0.0, step_target - now)))
        now = world.now()
        if now < end and world.is_blocked(origin_node, next_node):
            cut_midway = True
            elapsed = min(now - start, travel_minutes)
            break
        if accident_at is not None and now >= accident_at:
            elapsed = min(max(0.0, accident_at - start), travel_minutes)
            fraction = elapsed / travel_minutes if travel_minutes > 0 else accident_fraction
            travelled_km = fraction * distance_km
            if fuel_enabled:
                previous_fuel = getattr(agent, fuel_attribute)
                fuel_consumed = travelled_km * fuel_per_km
                setattr(agent, fuel_attribute, max(0.0, previous_fuel - fuel_consumed))
                if fuel_event:
                    agent.event(
                        fuel_event,
                        origin=origin_node,
                        destination=next_node,
                        distance=travelled_km,
                        fuel_consumed=fuel_consumed,
                        previous_fuel=previous_fuel,
                        fuel_remaining=getattr(agent, fuel_attribute),
                    )
            agent.event(
                "transport_accident",
                transport_type=getattr(agent, "kind", "unknown"),
                origin=origin_node,
                destination=next_node,
                distance_km=distance_km,
                travelled_km=round(travelled_km, 3),
                fraction=round(fraction, 3),
                probability=probability,
            )
            raise TransportAccident(origin_node, next_node, distance_km, fraction)

    if cut_midway:
        fraction = elapsed / travel_minutes if travel_minutes > 0 else 0.0
        agent.log(
            f"A estrada {edge[0]}-{edge[1]} foi cortada a meio do caminho "
            f"({fraction:.0%}); a voltar para {origin_node}"
        )
        # Regresso ao nó de partida (mesmo tempo que já tinha andado)
        back_end = world.now() + elapsed
        while world.now() < back_end:
            await asyncio.sleep(world.sim_to_real(back_end - world.now()))
        travelled_km = 2 * fraction * distance_km
        if fuel_enabled:
            previous_fuel = getattr(agent, fuel_attribute)
            fuel_consumed = travelled_km * fuel_per_km
            setattr(agent, fuel_attribute, max(0.0, previous_fuel - fuel_consumed))
            if fuel_event:
                agent.event(
                    fuel_event,
                    origin=origin_node,
                    destination=origin_node,
                    distance=travelled_km,
                    fuel_consumed=fuel_consumed,
                    previous_fuel=previous_fuel,
                    fuel_remaining=getattr(agent, fuel_attribute),
                )
        # agent.node continua a ser origin_node
        agent.event(
            "road_cut_midway",
            origin=origin_node,
            destination=next_node,
            road_id=f"{edge[0]}-{edge[1]}",
            fraction=round(fraction, 3),
            distance_km=distance_km,
            minutes_each_way=round(elapsed, 2),
        )
        return None

    previous_fuel = None
    fuel_consumed = 0.0
    if fuel_enabled:
        previous_fuel = getattr(agent, fuel_attribute)
        fuel_consumed = distance_km * fuel_per_km
        setattr(
            agent, fuel_attribute,
            max(0.0, previous_fuel - fuel_consumed)
        )

    agent.node = next_node

    if fuel_enabled:
        remaining_fuel = getattr(agent, fuel_attribute)
        agent.log(f"Combustível restante: {remaining_fuel:.2f}")
        if fuel_event:
            agent.event(
                fuel_event,
                origin=origin_node,
                destination=next_node,
                distance=distance_km,
                fuel_consumed=fuel_consumed,
                previous_fuel=previous_fuel,
                fuel_remaining=remaining_fuel,
            )

    if movement_event:
        details = {
            "origin": origin_node,
            "destination": next_node,
            "distance_km": distance_km,
        }
        if fuel_enabled:
            details["fuel_consumed"] = fuel_consumed
            details["fuel_remaining"] = getattr(agent, fuel_attribute)
        agent.event(movement_event, **details)

    return distance_km
