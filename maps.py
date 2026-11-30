"""Mapas (grafos de estradas).

Cada mapa tem só nós genéricos (N1, N2, ...) e estradas. Quem fica em cada nó
(armazéns, pontos de distribuição) é decidido ao iniciar a simulação,
por uma função aleatória com seed. Coordenadas em km.
"""

MAPS = {
    # Ilha: mapa base, rede irregular com algumas zonas mais densas e outras mais esparsas.
    "ilha": {
        "nodes": {
            "N1": (7, 5), "N2": (57, 5), "N3": (80, 9), "N4": (96, 15),
            "N5": (22, 16), "N6": (44, 20), "N7": (63, 20), "N8": (79, 23),
            "N9": (12, 24), "N10": (32, 28), "N11": (53, 29), "N12": (4, 35),
            "N13": (91, 35), "N14": (72, 38), "N15": (22, 39), "N16": (46, 42),
            "N17": (10, 46), "N18": (99, 50), "N19": (31, 51), "N20": (85, 51),
            "N21": (64, 56), "N22": (50, 58), "N23": (27, 64), "N24": (14, 65),
            "N25": (74, 65), "N26": (91, 65),
        },
        "edges": [
            ("N6", "N10"), ("N6", "N2"), ("N15", "N19"), ("N14", "N21"), ("N2", "N7"),
            ("N20", "N14"), ("N9", "N5"), ("N5", "N1"), ("N12", "N9"), ("N21", "N22"),
            ("N20", "N26"), ("N4", "N13"), ("N20", "N13"), ("N14", "N13"), ("N20", "N25"),
            ("N6", "N11"), ("N6", "N5"), ("N14", "N7"), ("N6", "N7"), ("N9", "N1"),
            ("N25", "N26"), ("N3", "N8"), ("N16", "N22"), ("N12", "N17"), ("N21", "N16"),
            ("N14", "N8"), ("N19", "N16"), ("N21", "N25"), ("N15", "N9"), ("N3", "N4"),
            ("N5", "N10"), ("N23", "N24"), ("N24", "N19"), ("N18", "N26"), ("N18", "N13"),
            ("N15", "N17"), ("N8", "N13"), ("N23", "N19"), ("N8", "N7"), ("N20", "N18"),
            ("N12", "N15"), ("N11", "N16"), ("N11", "N7"), ("N15", "N10"),
        ],
    },
    # Anel: estrada circular com ligações interiores; vários caminhos alternativos
    # entre quase todos os pontos (rede robusta a bloqueios).
    "anel": {
        "nodes": {
            "N1": (33, 1), "N2": (39, 5), "N3": (60, 6), "N4": (21, 12),
            "N5": (78, 12), "N6": (55, 21), "N7": (36, 22), "N8": (92, 22),
            "N9": (9, 23), "N10": (70, 27), "N11": (26, 33), "N12": (5, 36),
            "N13": (50, 36), "N14": (97, 36), "N15": (74, 39), "N16": (29, 45),
            "N17": (63, 49), "N18": (8, 50), "N19": (92, 50), "N20": (45, 52),
            "N21": (4, 59), "N22": (22, 60), "N23": (78, 60), "N24": (89, 63),
            "N25": (40, 66), "N26": (60, 66),
        },
        "edges": [
            ("N14", "N19"), ("N19", "N23"), ("N23", "N26"), ("N26", "N25"), ("N25", "N22"),
            ("N22", "N18"), ("N18", "N12"), ("N12", "N9"), ("N9", "N4"), ("N2", "N4"),
            ("N2", "N3"), ("N3", "N5"), ("N5", "N8"), ("N14", "N8"), ("N15", "N17"),
            ("N17", "N20"), ("N20", "N16"), ("N16", "N11"), ("N11", "N7"), ("N7", "N6"),
            ("N6", "N10"), ("N15", "N10"), ("N15", "N19"), ("N17", "N26"), ("N20", "N25"),
            ("N16", "N22"), ("N11", "N9"), ("N7", "N2"), ("N6", "N3"), ("N10", "N5"),
            ("N13", "N15"), ("N13", "N20"), ("N13", "N11"), ("N13", "N6"), ("N23", "N24"),
            ("N19", "N24"), ("N18", "N21"), ("N22", "N21"), ("N2", "N1"), ("N4", "N1"),
        ],
    },
    # Duas zonas: dois blocos (oeste e este) só ligados por dois nós: uma ponte central
    # (N15) e um desvio a norte (N2). Bom para estudar gargalos.
    "duas_zonas": {
        "nodes": {
            "N1": (29, 5), "N2": (50, 6), "N3": (7, 7), "N4": (92, 9),
            "N5": (73, 10), "N6": (12, 19), "N7": (63, 19), "N8": (29, 20),
            "N9": (74, 26), "N10": (88, 26), "N11": (20, 32), "N12": (64, 35),
            "N13": (5, 37), "N14": (32, 38), "N15": (50, 38), "N16": (82, 40),
            "N17": (95, 41), "N18": (16, 44), "N19": (71, 49), "N20": (26, 52),
            "N21": (8, 56), "N22": (82, 57), "N23": (34, 63), "N24": (68, 63),
            "N25": (21, 64), "N26": (96, 65),
        },
        "edges": [
            ("N13", "N6"), ("N3", "N6"), ("N18", "N11"), ("N21", "N18"), ("N23", "N20"),
            ("N11", "N13"), ("N20", "N25"), ("N18", "N13"), ("N8", "N6"), ("N21", "N20"),
            ("N8", "N14"), ("N3", "N1"), ("N11", "N6"), ("N18", "N14"), ("N11", "N14"),
            ("N23", "N25"), ("N18", "N20"), ("N8", "N1"), ("N8", "N11"), ("N16", "N9"),
            ("N17", "N10"), ("N16", "N22"), ("N12", "N7"), ("N22", "N19"), ("N22", "N26"),
            ("N24", "N19"), ("N17", "N26"), ("N16", "N19"), ("N19", "N12"), ("N16", "N17"),
            ("N9", "N5"), ("N9", "N10"), ("N5", "N4"), ("N9", "N7"), ("N9", "N12"),
            ("N10", "N4"), ("N24", "N22"), ("N5", "N7"), ("N15", "N14"), ("N12", "N15"),
            ("N2", "N1"), ("N7", "N2"),
        ],
    },
}


# ---------------------------------------------------------------------------
# Mapa aleatório
# ---------------------------------------------------------------------------
# Gera um mapa novo a partir da seed da simulação: a mesma seed dá sempre o
# mesmo mapa (permite repetir corridas e comparar cenários), seeds diferentes
# dão mapas diferentes. Usa o seu próprio gerador aleatório, para não alterar
# os sorteios do resto da simulação.

import math
import random

RANDOM_MAP_NAME = "aleatorio"
RANDOM_MAP_NODES = (32, 42)      # número mínimo e máximo de nós
RANDOM_MAP_AREA = (100, 70)      # largura e altura da área (km)
RANDOM_MAP_MIN_GAP_KM = 7.5      # distância mínima entre dois nós
RANDOM_MAP_EDGES_PER_NODE = 1.85 # estradas por nó (os mapas fixos têm ~1,6)
RANDOM_MAP_MAX_DEGREE = 4        # estradas por nó (pode subir a 5 para evitar pontes)


def get_map(name, seed):
    """Devolve o mapa `name`; o mapa aleatório é gerado a partir da seed.

    Args:
        name (str): Nome do mapa (ilha, anel, duas_zonas ou aleatorio).
        seed (int): Seed usada para gerar o mapa aleatório.

    Returns:
        dict: Mapa com os nós (coordenadas) e as estradas (pares de nós).
    """
    if name == RANDOM_MAP_NAME:
        return generate_map(seed)
    return MAPS[name]


def generate_map(seed):
    """Gera um mapa aleatório, ligado e sem estradas que se cruzam.

    Sorteia os nós com uma distância mínima entre si, liga-os com uma árvore
    mínima (para ficarem todos ligados) e acrescenta estradas curtas até cada nó
    ter o grau pretendido. A mesma seed dá sempre o mesmo mapa.

    Args:
        seed (int): Seed que determina o mapa.

    Returns:
        dict: Mapa com os nós (coordenadas) e as estradas (pares de nós ordenados).
    """
    rng = random.Random(f"mapa-{seed}")
    width, height = RANDOM_MAP_AREA

    # 1) Nós espalhados pela área, com uma distância mínima entre eles
    n = rng.randint(*RANDOM_MAP_NODES)
    gap = RANDOM_MAP_MIN_GAP_KM
    points = []
    tries = 0
    while len(points) < n:
        p = (rng.randint(3, width - 3), rng.randint(2, height - 2))
        if all(math.dist(p, q) >= gap for q in points):
            points.append(p)
        tries += 1
        if tries > 5000:                 # área cheia: aceita nós mais próximos
            gap, tries = gap * 0.9, 0
    # Numerados de cima para baixo e da esquerda para a direita, como nos mapas fixos
    points.sort(key=lambda p: (p[1], p[0]))
    nodes = {f"N{i + 1}": p for i, p in enumerate(points)}
    names = list(nodes)

    candidates = sorted(
        ((math.dist(nodes[a], nodes[b]), a, b)
         for i, a in enumerate(names) for b in names[i + 1:]),
    )
    edges = set()
    degree = {v: 0 for v in names}

    def crosses(a, b):
        """Indica se a estrada a-b cruzaria outra estrada ou passaria muito perto de um nó.

        Args:
            a (str): Primeiro nó da estrada.
            b (str): Segundo nó da estrada.

        Returns:
            bool: True se a estrada não puder ser construída.
        """
        # Não pode cruzar outra estrada nem passar muito perto de outro nó
        for u, v in edges:
            if {u, v} & {a, b}:
                continue
            if _segments_cross(nodes[a], nodes[b], nodes[u], nodes[v]):
                return True
        for c in names:
            if c not in (a, b) and _point_segment_distance(nodes[c], nodes[a], nodes[b]) < 2.5:
                return True
        return False

    def add(a, b):
        """Acrescenta a estrada a-b e atualiza o grau dos dois nós.

        Args:
            a (str): Primeiro nó da estrada.
            b (str): Segundo nó da estrada.
        """
        edges.add(tuple(sorted((a, b))))
        degree[a] += 1
        degree[b] += 1

    # 2) Árvore mínima: garante que todos os nós ficam ligados (sem cruzamentos)
    parent = {v: v for v in names}

    def find(v):
        """Devolve a raiz do conjunto do nó v (união-busca, com compressão de caminho).

        Args:
            v (str): Nó a procurar.

        Returns:
            str: Nó que representa o conjunto de v.
        """
        while parent[v] != v:
            parent[v] = parent[parent[v]]
            v = parent[v]
        return v

    for _, a, b in candidates:
        if find(a) != find(b) and not crosses(a, b):
            parent[find(a)] = find(b)
            add(a, b)
    # (caso raro: algum nó ficou isolado por causa da regra dos 2,5 km)
    for _, a, b in candidates:
        if find(a) != find(b):
            parent[find(a)] = find(b)
            add(a, b)

    # 3) Estradas extra entre vizinhos próximos, até à densidade pretendida
    target = round(RANDOM_MAP_EDGES_PER_NODE * n)
    for _, a, b in candidates:
        if len(edges) >= target:
            break
        if tuple(sorted((a, b))) in edges:
            continue
        if degree[a] >= RANDOM_MAP_MAX_DEGREE or degree[b] >= RANDOM_MAP_MAX_DEGREE:
            continue
        if not crosses(a, b):
            add(a, b)

    # 4) Sem pontes: cada estrada tem um caminho alternativo, para um só corte
    #    não isolar nenhuma parte do mapa
    for _ in range(3 * n):
        bridges = _bridges(names, edges)
        if not bridges:
            break
        u, v = bridges[0]
        # lados da ponte
        side = _component(u, edges - {(u, v)})
        best = None
        for dist, a, b in candidates:
            if (a in side) == (b in side) or tuple(sorted((a, b))) in edges:
                continue
            if degree[a] > RANDOM_MAP_MAX_DEGREE or degree[b] > RANDOM_MAP_MAX_DEGREE:
                continue
            if not crosses(a, b):
                best = (a, b)
                break
        if best is None:
            break
        add(*best)

    return {"nodes": nodes, "edges": sorted(edges, key=lambda e: (int(e[0][1:]), int(e[1][1:])))}


def _orient(p, q, r):
    """Sinal da orientação de r em relação ao segmento p-q (produto externo).

    Args:
        p (tuple[float, float]): Primeiro ponto.
        q (tuple[float, float]): Segundo ponto.
        r (tuple[float, float]): Ponto a classificar.

    Returns:
        float: Positivo se r fica à esquerda de p-q, negativo se fica à direita, zero se
            estão alinhados.
    """
    return (q[0] - p[0]) * (r[1] - p[1]) - (q[1] - p[1]) * (r[0] - p[0])


def _segments_cross(p1, p2, p3, p4):
    """Indica se os segmentos p1-p2 e p3-p4 se cruzam.

    Args:
        p1 (tuple[float, float]): Início do primeiro segmento.
        p2 (tuple[float, float]): Fim do primeiro segmento.
        p3 (tuple[float, float]): Início do segundo segmento.
        p4 (tuple[float, float]): Fim do segundo segmento.

    Returns:
        bool: True se os segmentos se cruzam num ponto interior a ambos.
    """
    d1, d2 = _orient(p3, p4, p1), _orient(p3, p4, p2)
    d3, d4 = _orient(p1, p2, p3), _orient(p1, p2, p4)
    return (d1 * d2 < 0) and (d3 * d4 < 0)


def _point_segment_distance(p, a, b):
    """Distância de um ponto ao segmento a-b.

    Args:
        p (tuple[float, float]): Ponto.
        a (tuple[float, float]): Início do segmento.
        b (tuple[float, float]): Fim do segmento.

    Returns:
        float: Distância mínima de p a qualquer ponto do segmento.
    """
    ax, ay = a
    bx, by = b
    dx, dy = bx - ax, by - ay
    length2 = dx * dx + dy * dy
    t = max(0.0, min(1.0, ((p[0] - ax) * dx + (p[1] - ay) * dy) / length2))
    return math.dist(p, (ax + t * dx, ay + t * dy))


def _component(start, edges):
    """Nós alcançáveis a partir de start usando as estradas dadas.

    Args:
        start (str): Nó de partida.
        edges (set[tuple[str, str]]): Estradas disponíveis.

    Returns:
        set[str]: Conjunto dos nós alcançáveis (inclui start).
    """
    adj = {}
    for u, v in edges:
        adj.setdefault(u, []).append(v)
        adj.setdefault(v, []).append(u)
    seen, stack = {start}, [start]
    while stack:
        for w in adj.get(stack.pop(), []):
            if w not in seen:
                seen.add(w)
                stack.append(w)
    return seen


def _bridges(names, edges):
    """Estradas cujo corte separa o mapa em dois.

    Args:
        names (list[str]): Nós do mapa.
        edges (set[tuple[str, str]]): Estradas do mapa.

    Returns:
        list[tuple[str, str]]: Estradas cujo corte desliga o mapa.
    """
    return [e for e in sorted(edges) if e[1] not in _component(e[0], edges - {e})]
