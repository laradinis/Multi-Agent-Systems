"""Mundo partilhado da simulação.

Guarda o mapa (nós e estradas), as estradas cortadas, a posição dos
armazéns, dos DPs e do hospital, o stock dos armazéns, o relógio simulado e o
registo de eventos. Os agentes só conhecem este estado através das mensagens
que trocam; o World é a verdade do simulador.
"""
import math, random, heapq, time, asyncio
import maps
from config import (LIMITS, TRANSPORT_TYPES, GOODS, INITIAL_STOCK, SEC_PER_SIM_MIN, MIN_FACILITY_DISTANCE_KM,
                    AMBULANCE_CONFIG, FUEL_SAFETY_MARGIN)
from eventlog import EventLog

class World:
    """Estado verdadeiro do mundo simulado.

    Attributes:
        seed (int): Seed que determina o mapa, a colocação dos agentes e os sorteios.
        rng (random.Random): Gerador de números aleatórios do mundo.
        nodes (dict[str, tuple[float, float]]): Coordenadas (x, y) de cada nó.
        edges (dict[tuple[str, str], float]): Comprimento em km de cada estrada, indexada
            por (u, v) ordenado.
        blocked (set[tuple[str, str]]): Estradas cortadas neste momento (estado verdadeiro).
        warehouses (list[str]): Nós onde estão os armazéns.
        dps (list[str]): Nós onde estão os pontos de distribuição (DPs).
        hospital (str): Nó onde está o hospital.
        fueling_stations (set[str]): Nós onde os veículos podem reabastecer (armazéns e
            hospital).
        start (float | None): Instante real (time.monotonic) em que o relógio arrancou; None
            antes disso.
        events (EventLog): Registo dos eventos da simulação.
        stock (dict[str, dict[str, int]]): Stock atual de cada armazém, por tipo de bem.
    """
    def __init__(self, map_name, seed, n_blocked=4, n_wh=None, n_dp=None, run_id="local"):
        """Cria o mundo: mapa, colocação dos agentes, hospital, estradas cortadas e stock.

        Args:
            map_name (str): Nome do mapa (ilha, anel, duas_zonas ou aleatorio).
            seed (int): Seed que torna a simulação reproduzível.
            n_blocked (int): Número de estradas cortadas no início.
            n_wh (int | None): Número de armazéns; se None, é sorteado dentro de LIMITS.
            n_dp (int | None): Número de DPs; se None, é sorteado dentro de LIMITS.
            run_id (int | str): Identificador da corrida, usado no ficheiro de eventos.
        """
        self.seed = seed
        self.rng = random.Random(seed)
        # Mapa fixo (ilha, anel, duas_zonas) ou gerado a partir da seed (aleatorio)
        spec = maps.get_map(map_name, seed)
        self.nodes = spec["nodes"]      # {"N1": (x, y), ...}
        self.edges = {self._key(u, v): math.dist(self.nodes[u], self.nodes[v])
                      for u, v in spec["edges"]}        # {("N1","N5"): km}
        self.blocked = set()        # Estado verdadeiro
        self.warehouses, self.dps = self._place_agents(n_wh, n_dp)
        self.hospital = self._place_hospital()
        # Garante que, com o depósito cheio, uma ambulância sai do hospital,
        # chega a qualquer DP e volta (sem isto, num mapa aleatório podia
        # haver um DP cujos resgates nenhuma ambulância consegue fazer).
        # Se não der, volta a sortear os armazéns e os DPs.
        for _ in range(50):
            if self.hospital_round_trip_km() <= self.ambulance_range_km():
                break
            self.warehouses, self.dps = self._place_agents(n_wh, n_dp)
            self.hospital = self._place_hospital()
        self.fueling_stations = set(self.warehouses) | {self.hospital}
        self._block_random(n_blocked)
        self.start = None       # O relógio só começa quando todos os agentes estiverem ligados
        self.events = EventLog(run_id)
        self.stock = self._init_stock()


    @staticmethod
    def _key(u, v):
        """Chave canónica de uma estrada: os dois nós por ordem.

        Args:
            u (str): Primeiro nó.
            v (str): Segundo nó.

        Returns:
            tuple[str, str]: Par (u, v) ordenado.
        """
        return tuple(sorted((u, v)))

    def _place_agents(self, n_wh=None, n_dp=None):
         """Sorteia os nós dos armazéns e dos DPs, afastados uns dos outros.

         Args:
             n_wh (int | None): Número de armazéns; se None, é sorteado dentro de LIMITS.
             n_dp (int | None): Número de DPs; se None, é sorteado dentro de LIMITS.

         Returns:
             tuple[list[str], list[str]]: Nós dos armazéns e nós dos DPs.
         """
        # Escolher n_wh e n_dp dentro de LIMITS e sortear nós distintos
         n_wh = self.rng.randint(LIMITS["wh"]["min"], LIMITS["wh"]["max"])
         n_dp = self.rng.randint(LIMITS["dp"]["min"], LIMITS["dp"]["max"])
         chosen = self._spread_nodes(n_wh + n_dp)
         return chosen[:n_wh], chosen[n_wh:]

    def _spread_nodes(self, k, tries=300):
        """Sorteia k nós a pelo menos MIN_FACILITY_DISTANCE_KM uns dos outros.
        Se não conseguir, reduz a distância 10% e tenta outra vez.

        Args:
            k (int): Número de nós a sortear.
            tries (int): Tentativas antes de reduzir a distância mínima.

        Returns:
            list[str]: Os k nós sorteados.
        """
        names = sorted(self.nodes)
        min_km = MIN_FACILITY_DISTANCE_KM
        while True:
            for _ in range(tries):
                order = names[:]
                self.rng.shuffle(order)
                chosen = []
                for node in order:
                    if all(math.dist(self.nodes[node], self.nodes[c]) >= min_km for c in chosen):
                        chosen.append(node)
                        if len(chosen) == k:
                            self.facility_min_km = min_km
                            return chosen
            min_km *= 0.9

    def _place_hospital(self):
        """Escolhe o nó livre com menor viagem de ida e volta ao DP mais afastado.

        Returns:
            str: Nó do hospital.

        Raises:
            ValueError: Se todos os nós já estiverem ocupados.
        """
        # O hospital fica no nó livre mais central em relação aos DPs: o que
        # torna mais curta a viagem de ida e volta ao DP mais afastado. A
        # escolha é determinística e não consome números aleatórios, para
        # não alterar a geração de estradas bloqueadas nem a seed da simulação.
        occupied = set(self.warehouses) | set(self.dps)
        available = sorted(set(self.nodes) - occupied)
        if not available:
            raise ValueError("Não existe nenhum nó livre para instalar o hospital.")
        return min(available, key=lambda node: (self.hospital_round_trip_km(node), node))

    def ambulance_range_km(self):
        """Calcula o alcance de uma ambulância com o depósito cheio.

        Já desconta a margem de segurança que a ambulância usa ao planear as missões.

        Returns:
            float: Alcance em km.
        """
        return AMBULANCE_CONFIG["fuel_max"] / (
            AMBULANCE_CONFIG["fuel_per_km"] * (1 + FUEL_SAFETY_MARGIN))

    def _leg_km(self, a, b):
        """Calcula a distância de a a b mais a maior estrada do caminho.

        Considera todas as estradas abertas; a estrada extra é a mesma margem
        que a ambulância guarda ao planear.

        Args:
            a (str): Nó de origem.
            b (str): Nó de destino.

        Returns:
            float: Distância em km, ou infinito se não houver caminho.
        """
        path, km = self.shortest_path(a, b, edges=self.edges)
        if path is None:
            return float("inf")
        longest = max((self.edges[self._key(u, v)] for u, v in zip(path, path[1:])), default=0.0)
        return km + longest

    def hospital_round_trip_km(self, hospital=None):
        """Ida e volta do hospital ao DP mais afastado (km, com margem).

        Args:
            hospital (str | None): Nó do hospital; se None, usa o do mundo.

        Returns:
            float: Distância da viagem de ida e volta, em km.
        """
        hospital = hospital or self.hospital
        return max(self._leg_km(hospital, dp) + self._leg_km(dp, hospital) for dp in self.dps)

    def open_edges(self):
        """Estradas que não estão cortadas.

        Returns:
            dict[tuple[str, str], float]: Comprimento em km das estradas abertas, indexado por
                (u, v) ordenado.
        """
        return {e: d for e, d in self.edges.items() if e not in self.blocked}

    def shortest_path(self, src, dst, edges=None):
        """Caminho mais curto entre dois nós (Dijkstra).

        Args:
            src (str): Nó de origem.
            dst (str): Nó de destino.
            edges (dict | None): Estradas a usar; se None, usa as estradas abertas.

        Returns:
            tuple[list[str] | None, float]: Caminho (lista de nós) e distância em km; (None,
                infinito) se o destino não for alcançável.
        """
        # Se não forem passadas como argumento, usa as estradas abertas
        if edges is None:
            edges = self.open_edges()

        # Cria um dicionário com uma lista vazia para cada nó do mapa
        adj = {}
        for n in self.nodes:
            adj[n] = []

        # Percorre cada estrada (u, v) e o seu comprimento em km
        # Junta (v, km) à lista de vizinhos de u
        # Junta (u, km) à lista de vizinhos de v (a estrada é de dois sentidos)
        for (u,v), km in edges.items():
            adj[u].append((v,km))
            adj[v].append((u,km))

        # Dijkstra
        dist = {src: 0.0}
        prev = {}
        heap = [(0.0, src)]

        while len(heap) != 0:
            # Tira da fila o par (distância, nó) com menor distância
            (distance, curr) = heapq.heappop(heap)
            # Se esse nó é o destino, pára o ciclo
            if curr == dst: break
            # Se a distância é pior do que a já guardada para esse nó, salta para a próxima volta
            if distance > dist[curr]: continue

            # Para cada vizinho deste nó (e o km da estrada até ele):
            for viz, km in adj[curr]:
                new_dist = distance + km
                # Se a distância nova for melhor do que a guardada para o vizinho (ou se ainda não houver nenhuma):
                if new_dist < dist.get(viz, math.inf):
                    # Guarda a distância nova para o vizinho
                    dist[viz] = new_dist
                    prev[viz] = curr    
                    heapq.heappush(heap, (new_dist, viz))

        # Se o destino nunca recebeu distância, devolve None e infinito
        if dst not in dist:
            return None, math.inf
        
        # Reconstrói o caminho de trás para a frente, começando com uma lista só com o destino
        path = [dst]
        while path[-1] != src:
            path.append(prev[path[-1]])
        # Inverte a lista (estava do destino para a origem)
        path.reverse()  
        return path, dist[dst]

    def _block_random(self, n):
        """Corta n estradas sorteadas (as mesmas para a mesma seed).

        Args:
            n (int): Número de estradas a cortar; é limitado ao número de estradas do mapa.
        """
        # Cria uma lista com todas as estradas (as chaves de self.edges), ordenada com sorted
        # (ordenar garante que a mesma seed corta sempre as mesmas estradas)
        streets = sorted ([edge for edge in self.edges.keys()])

        if n > len(self.edges):
        # Se n for maior do que o número de estradas, reduz n para esse número
            n = len(self.edges)
        n_cortar = n
        
        # Sorteia n estradas diferentes dessa lista com self.rng.sample
        for _ in range(n_cortar):
            idx = self.rng.randrange(len(streets))
            self.blocked.add(streets.pop(idx))

    async def run_dynamic_roads(self, period_min, max_blocked, reopen_prob):
        """Corta e repara estradas ao longo da simulação (cenário 3).

        De vez em quando corta uma estrada aberta ou repara uma
        cortada. O intervalo médio é period_min minutos simulados; nunca há
        mais de max_blocked estradas cortadas ao mesmo tempo. Usa um gerador
        próprio derivado do seed, por isso o mesmo seed dá as mesmas mudanças.

        Args:
            period_min (float): Intervalo médio entre alterações, em minutos simulados.
            max_blocked (int): Número máximo de estradas cortadas em simultâneo.
            reopen_prob (float): Probabilidade de a próxima alteração ser uma reparação.
        """
        rng = random.Random(f"{self.seed}:dynamic_roads")
        await self.wait_for_clock()
        while True:
            await asyncio.sleep(self.sim_to_real(rng.expovariate(1 / period_min)))
            if not self.blocked:
                reopen = False
            elif len(self.blocked) >= max_blocked:
                reopen = True
            else:
                reopen = rng.random() < reopen_prob

            if reopen:
                edge = rng.choice(sorted(self.blocked))
                self.blocked.discard(edge)
                self.events.add(self.now(), "world", "road_reopened", edge=list(edge))
                print(f"[{self.now():6.1f} min] mundo: estrada {edge[0]}-{edge[1]} reparada")
            else:
                open_roads = sorted(e for e in self.edges if e not in self.blocked)
                if not open_roads:
                    continue
                edge = rng.choice(open_roads)
                self.blocked.add(edge)
                self.events.add(self.now(), "world", "road_cut", edge=list(edge), initial=False)
                print(f"[{self.now():6.1f} min] mundo: estrada {edge[0]}-{edge[1]} cortada")

    # Páginas amarelas: o lançador abre o diretório quando todos os agentes
    # estão registados no DF; só então os agentes fazem a procura.
    def _directory_event(self):
        """Devolve o evento que indica que o diretório está aberto, criando-o na primeira chamada.

        Returns:
            asyncio.Event: Evento asyncio do diretório.
        """
        if getattr(self, "_directory_open", None) is None:
            self._directory_open = asyncio.Event()
        return self._directory_open

    def open_directory(self):
        """Abre o diretório: a partir daqui os agentes podem fazer procuras no DF."""
        self._directory_event().set()

    async def wait_for_directory(self):
        """Espera até o diretório ser aberto."""
        await self._directory_event().wait()

    def start_clock(self):
        """Arranca o relógio simulado."""
        # Põe o relógio a zero (chamar quando todos os agentes estiverem ligados)
        self.start = time.monotonic()

    async def wait_for_clock(self):
        """Espera até o relógio arrancar."""
        # Os agentes ligam-se um de cada vez; os que ligam primeiro esperam
        # aqui até o relógio arrancar, para ninguém começar com avanço
        # (assim o resultado não depende da velocidade do computador).
        while self.start is None:
            await asyncio.sleep(0.05)

    def now(self):
        """Minuto simulado atual.

        Returns:
            float: Minutos simulados desde o arranque do relógio (0.0 antes de arrancar).
        """
        # Tempo real que passou desde o start_clock())
        # Divide por SEC_PER_SIM_MIN (segundos reais por minuto simulado)
        # Devolve os minutos simulados

        if self.start is None: return 0.0       # Antes de arrancar, o tempo é 0
        segundos_reais = time.monotonic() - self.start
        return segundos_reais / SEC_PER_SIM_MIN

    def sim_to_real(self, minutes):
        """Converte minutos simulados em segundos reais.

        Args:
            minutes (float): Duração em minutos simulados.

        Returns:
            float: Duração em segundos reais.
        """
        # O contrário: converte minutos simulados em segundos reais
        return minutes * SEC_PER_SIM_MIN

    def travel_time(self, km, transport_type):
        """Tempo de viagem de um veículo numa dada distância.

        Args:
            km (float): Distância em km.
            transport_type (str): Tipo de transporte (chave de TRANSPORT_TYPES).

        Returns:
            float: Tempo de viagem em minutos simulados.
        """
        # Vai buscar a velocidade em km/h a TRANSPORT_TYPES[transport_type]
        # Devolve o tempo em MINUTOS (atenção: a velocidade está por hora)
        speed_kmh = TRANSPORT_TYPES[transport_type]["speed_kmh"]
        return km / speed_kmh * 60

    def air_distance(self, a, b):
        """Distância em linha reta entre dois nós.

        Args:
            a (str): Primeiro nó.
            b (str): Segundo nó.

        Returns:
            float: Distância em km.
        """
        # Distância em linha reta entre os nós a e b, com as coordenadas de self.nodes
        return math.dist(self.nodes[a], self.nodes[b])

    def drone_can_reach(self, origin, dest):
        """Indica se um drone chega de origin a dest (voa por cima das estradas cortadas).

        Args:
            origin (str): Nó de origem.
            dest (str): Nó de destino.

        Returns:
            bool: True se os dois nós existem no mapa.
        """
        # A distância não é limitada por esta função: a possibilidade de
        # realizar o percurso é verificada pela gestão de bateria no
        # TransportAgent.
        return origin in self.nodes and dest in self.nodes
    def is_blocked(self, u, v):
        """Indica se a estrada u-v está cortada.

        Args:
            u (str): Primeiro nó.
            v (str): Segundo nó.

        Returns:
            bool: True se a estrada está cortada.
        """
        # Devolve True se a estrada entre u e v está em self.blocked
        return self._key(u,v) in self.blocked

    def _init_stock(self):
        """Cria o stock inicial: cada armazém começa com INITIAL_STOCK de cada bem.

        Returns:
            dict[str, dict[str, int]]: Stock de cada armazém, por tipo de bem.
        """
        stock = {}
        for wh in self.warehouses:
            stock[wh] = {}
            for good in GOODS:
                stock[wh][good] = INITIAL_STOCK[good]
        return stock