"""Votação para o destino do Scout (contagem de Borda).

O Scout pede votos aos DPs, camiões e ambulâncias. Cada um responde só com o
que sabe: ordena até SCOUT_VOTE_MAX_ROADS estradas de que precisa (as da rota
que vai fazer, as do caminho por onde lhe chegam os bens...), da mais urgente
para a menos urgente. Quem não precisa de nenhuma estrada abstém-se.

Contagem de Borda: com k lugares, o 1.º lugar vale k pontos, o 2.º k-1, ...
Os pontos de todos os votos somam-se por estrada.
"""


def borda_scores(ballots, max_rank):
    """Soma os pontos de Borda. `ballots`: listas de road_id ordenadas.

    Args:
        ballots (list[list[str]]): Votos: listas de road_id ordenadas, da mais urgente para
            a menos.
        max_rank (int): Número de lugares que contam em cada voto.

    Returns:
        dict[str, int]: Pontos acumulados por road_id.
    """
    scores = {}
    for ranking in ballots:
        for position, road_id in enumerate(ranking[:max_rank]):
            scores[road_id] = scores.get(road_id, 0) + (max_rank - position)
    return scores


def road_ids_along(world, route):
    """Estradas (road_id) de uma rota dada como lista de nós, pela ordem.

    Args:
        world (World): Mundo, para obter a chave canónica das estradas.
        route (list[str]): Nós da rota, pela ordem.

    Returns:
        list[str]: Estradas da rota, sem repetições.
    """
    roads = []
    for u, v in zip(route, route[1:]):
        if u == v:
            continue
        a, b = world._key(u, v)
        road_id = f"{a}-{b}"
        if road_id not in roads:
            roads.append(road_id)
    return roads
