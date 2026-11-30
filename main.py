"""Lançador da simulação GAIA.

Cria o mundo, lança o DF e os agentes (armazéns, DPs, transportes, scouts e
ambulâncias), espera que todos se registem, arranca o relógio e, no fim,
grava o registo de eventos. O mapa, a seed e o cenário podem ser alterados por
variáveis de ambiente (GAIA_MAP, GAIA_SEED, GAIA_N_BLOCKED, GAIA_SCENARIO).
"""

import os
import sys
import spade
import argparse
import asyncio, time
from world import World
from agents.dp import DPAgent
from agents.scout import ScoutAgent
from support.base import start_agent
from agents.warehouse import WarehouseAgent
from agents.transport import TransportAgent
from agents.ambulance import AmbulanceAgent
from agents.df import DirectoryFacilitatorAgent
from contextlib import redirect_stdout, redirect_stderr
from config import (LIMITS,XMPP_DOMAIN,XMPP_PASSWORD,DURATION_MIN,SCENARIO_CONFIGS,DYNAMIC_ROAD_PERIOD_MIN,DYNAMIC_MAX_BLOCKED,DYNAMIC_REOPEN_PROB,TRANSPORT_TYPES, AMBULANCE_CONFIG)

# Configuração da simulação GAIA. Os cenários são selecionados por argumento.
# "aleatorio": mapa gerado a partir da seed (a mesma seed dá o mesmo mapa).
# Também se pode usar um dos mapas fixos: ilha, anel, duas_zonas.
MAP = "aleatorio"
SEED = 1
N_BLOCKED = 4
SIM_DURATION_MIN = DURATION_MIN
SERVER = XMPP_DOMAIN
PASSWORD = XMPP_PASSWORD
# Identificador gravado no início de cada registo de resultados.
VERSION = "v2"
# Cenário predefinido: operação simples.
SCENARIO = 1

# Os valores acima podem ser trocados sem editar o ficheiro, através de
# variáveis de ambiente (útil para scripts que correm várias seeds):
#   GAIA_MAP, GAIA_SEED, GAIA_N_BLOCKED, GAIA_SCENARIO
MAP = os.environ.get("GAIA_MAP", MAP)
SEED = int(os.environ.get("GAIA_SEED", SEED))
N_BLOCKED = int(os.environ.get("GAIA_N_BLOCKED", N_BLOCKED))
SCENARIO = int(os.environ.get("GAIA_SCENARIO", SCENARIO))


def agent_positions(directory):
    """Nó inicial de cada agente (para o visualizador).

    Args:
        directory (dict): Diretório com os endereços dos agentes lançados.

    Returns:
        dict[str, dict]: Tipo e nó inicial de cada agente, indexados pelo endereço (jid).
    """
    positions = {}
    for node, jid in directory.get("warehouses", {}).items():
        positions[jid] = {"kind": "warehouse", "node": node}
    for node, jid in directory.get("dps", {}).items():
        positions[jid] = {"kind": "dp", "node": node}
    for jid, node in directory.get("trucks", {}).items():
        positions[jid] = {"kind": "truck", "node": node}
    for jid, node in directory.get("drones", {}).items():
        positions[jid] = {"kind": "drone", "node": node}
    for jid, node in directory.get("ambulances", {}).items():
        positions[jid] = {"kind": "ambulance", "node": node}
    for jid in directory.get("scouts", []):
        positions[jid] = {"kind": "scout", "node": None}
    return positions


def vehicle_speeds():
    """Velocidade de cada tipo de veículo em km/h (para o visualizador).

    Returns:
        dict[str, float]: Velocidade em km/h por tipo de veículo.
    """

    return {
        "truck": TRANSPORT_TYPES["truck"]["speed_kmh"],
        "drone": TRANSPORT_TYPES["drone"]["speed_kmh"],
        "scout": TRANSPORT_TYPES["drone"]["speed_kmh"],
        "ambulance": AMBULANCE_CONFIG["speed_kmh"],
    }


def vehicle_capacities():
    """Capacidade de cada tipo de veículo (para o visualizador).

    Returns:
        dict[str, int]: Capacidade por tipo de veículo.
    """

    return {
        "truck": TRANSPORT_TYPES["truck"]["capacity"],
        "drone": TRANSPORT_TYPES["drone"]["capacity"],
        "ambulance": AMBULANCE_CONFIG["capacity"],
    }


def make_jid(prefix, i, run_id):
    """Constrói o endereço XMPP de um agente.

    Args:
        prefix (str): Prefixo do tipo de agente (por exemplo, "wh" ou "dp").
        i (int): Número do agente dentro do seu tipo.
        run_id (int): Identificador da corrida, para que corridas diferentes não se
            misturem.

    Returns:
        str: Endereço XMPP do agente.
    """
    return f"{prefix}{i}_{run_id}@{SERVER}"


# Arranque com tempo limite e novas tentativas: ver support/base.py
class Tee:
    """Escreve simultaneamente no terminal e num ficheiro.

    Attributes:
        streams (tuple): Fluxos de saída para onde se escreve (por exemplo, terminal e
            ficheiro).
    """

    def __init__(self, *streams):
        """Cria um fluxo que repete tudo o que recebe em vários fluxos.

        Args:
            *streams (tuple): Fluxos de saída de destino.
        """
        self.streams = streams

    def write(self, text):
        """Escreve o texto em todos os fluxos.

        Args:
            text (str): Texto a escrever.
        """
        for stream in self.streams:
            stream.write(text)
            stream.flush()

    def flush(self):
        """Esvazia os buffers de todos os fluxos."""
        for stream in self.streams:
            stream.flush()


async def main():
    """Corre uma simulação completa.

    Lança os agentes, espera que todos estejam registados no DF, arranca o
    relógio, deixa correr DURATION_MIN minutos simulados e grava o registo de
    eventos.
    """
    run_id = int(time.time())
    world = World(MAP, SEED, N_BLOCKED, run_id=run_id)

    # Identifica a implementação única do simulador.
    world.version = VERSION

    # Configuração do cenário experimental
    world.scenario = SCENARIO

    scenario_config = SCENARIO_CONFIGS[SCENARIO]

    world.truck_fuel_enabled = scenario_config["truck_fuel_enabled"]
    world.drone_battery_enabled = scenario_config["drone_battery_enabled"]
    world.ambulance_fuel_enabled = scenario_config["ambulance_fuel_enabled"]
    world.hospital_transport_enabled = scenario_config["hospital_transport_enabled"]
    world.rescue_severities = scenario_config["rescue_severities"]
    world.dynamic_roads_enabled = scenario_config["dynamic_roads_enabled"]
    world.periodic_scouts_enabled = scenario_config["periodic_scouts_enabled"]
    world.partial_deliveries_enabled = scenario_config.get("partial_deliveries", False)
    world.accidents_enabled = scenario_config.get("accidents_enabled", False)

    n_trucks = world.rng.randint(LIMITS["truck"]["min"], LIMITS["truck"]["max"])
    n_drones = world.rng.randint(LIMITS["drone"]["min"], LIMITS["drone"]["max"])
    n_scouts = world.rng.randint(LIMITS["courier"]["min"], LIMITS["courier"]["max"])
    # O cenário pode fixar o número de Scouts (o sorteio acima mantém-se para
    # não mudar os números aleatórios seguintes)
    n_scouts = scenario_config.get("scouts", n_scouts)
    world.scout_stop_min = scenario_config.get("scout_stop_min")
    n_ambulances = world.rng.randint(
        LIMITS["ambulance"]["min"], LIMITS["ambulance"]["max"]
    )

    # Páginas amarelas: o DF é o único endereço que os agentes conhecem à
    # partida. Cada agente recebe o seu próprio diretório, só com o DF, e
    # descobre os outros registando-se e procurando no DF.
    df_jid = make_jid("df", 0, run_id)
    df_agent = DirectoryFacilitatorAgent(df_jid, PASSWORD, world)

    def agent_directory():
        """Diretório inicial dado a cada agente: só conhece o endereço do DF.

        Returns:
            dict[str, str]: Dicionário com o endereço do DF.
        """
        return {"df": df_jid}

    # Lista de quem foi lançado: serve só para o registo de resultados e o
    # visualizador (os agentes não a recebem)
    directory = {
        "warehouses": {},
        "dps": {},
        "trucks": {},
        "drones": {},
        "scouts": [],
        "ambulances": {},
    }
    agents = []

    # Armazéns
    for i, node in enumerate(world.warehouses):
        jid = make_jid("wh", i, run_id)
        directory["warehouses"][node] = jid
        agents.append(WarehouseAgent(jid, PASSWORD, world, node, agent_directory()))

    # Preparar os pontos de distribuição.
    # Os DP são lançados no fim; de qualquer forma, nenhum agente começa a
    # trabalhar antes de todos estarem ligados e de o relógio arrancar.
    dp_agents = []
    for i, node in enumerate(world.dps):
        jid = make_jid("dp", i, run_id)
        directory["dps"][node] = jid
        dp_agents.append(DPAgent(jid, PASSWORD, world, node, agent_directory()))

    truck_agents = []

    # Camiões e drones
    for kind, n, key in [
        ("truck", n_trucks, "trucks"),
        ("drone", n_drones, "drones"),
    ]:
        for i in range(n):
            jid = make_jid(kind, i, run_id)
            node = world.warehouses[i % len(world.warehouses)]
            directory[key][jid] = node
            transport_agent = TransportAgent(
                jid, PASSWORD, world, node, agent_directory(), kind
            )

            agents.append(transport_agent)
            if kind == "truck":
                truck_agents.append(transport_agent)

    # Ambulâncias: começam no hospital e ficam disponíveis para missões de resgate.
    for i in range(n_ambulances):
        jid = make_jid("amb", i, run_id)
        directory["ambulances"][jid] = world.hospital
        agents.append(
            AmbulanceAgent(jid, PASSWORD, world, world.hospital, agent_directory())
        )

    # Scouts
    for i in range(n_scouts):
        jid = make_jid("scout", i, run_id)
        directory["scouts"].append(jid)
        agents.append(ScoutAgent(jid, PASSWORD, world, None, agent_directory()))

    agents.extend(dp_agents)

    print("=" * 48)
    print("                 GAIA")
    print("       Simulação multiagente logística")
    print("=" * 48)
    print(f"Mapa {MAP}, seed {SEED} | estradas cortadas: {sorted(world.blocked)}")

    world.events.add(
        0.0,
        "world",
        "run_start",
        map=MAP,
        seed=SEED,
        run_id=run_id,
        version=VERSION,
        warehouses=world.warehouses,
        dps=world.dps,
        trucks=n_trucks,
        drones=n_drones,
        scouts=n_scouts,
        ambulances=n_ambulances,
        hospital=world.hospital,
        scenario=SCENARIO,
        n_blocked=N_BLOCKED,
        facility_min_km=round(world.facility_min_km, 1),
        sim_duration_min=SIM_DURATION_MIN,
        # Para o visualizador: geometria do mapa e posição inicial dos agentes
        nodes={n: [round(x, 3), round(y, 3)] for n, (x, y) in world.nodes.items()},
        edges=[[u, v, round(km, 3)] for (u, v), km in sorted(world.edges.items())],
        agents={**agent_positions(directory), df_jid: {"kind": "df", "node": None}},
        speeds=vehicle_speeds(),
        capacities=vehicle_capacities(),
    )

    for edge in sorted(world.blocked):
        world.events.add(0.0, "world", "road_cut", edge=edge, initial=True)
    
    started_agents = []

    # O DF (páginas amarelas) arranca primeiro
    if not await start_agent(df_agent):
        print(f"Não foi possível ligar o DF {df_jid}; a parar.")
        return
    started_agents.append(df_agent)

    # Iniciar todos os agentes, incluindo os pontos de distribuição.
    # Os Scouts, transportes e DP começam a trabalhar em paralelo.
    for agent in agents:
        if not await start_agent(agent):
            print(f"Não foi possível ligar {agent.jid}; a parar.")

            for started_agent in started_agents:
                await started_agent.stop()

            return

        started_agents.append(agent)
        await asyncio.sleep(0.2)

    # Páginas amarelas: espera que todos se registem no DF, abre o diretório
    # para as procuras e espera que todos tenham a resposta.
    async def wait_until(condition, what, timeout_s=60):
        """Espera até a condição ser verdadeira, ou até o tempo limite.

        Args:
            condition (Callable[[], bool]): Função que indica se já se pode continuar.
            what (str): Descrição do que se espera (usada na mensagem de erro).
            timeout_s (float): Tempo máximo de espera, em segundos reais.

        Returns:
            bool: True se a condição se verificou, False se o tempo esgotou.
        """
        waited = 0.0
        while not condition():
            if waited >= timeout_s:
                print(f"Tempo esgotado à espera de {what}; a parar.")
                return False
            await asyncio.sleep(0.1)
            waited += 0.1
        return True

    if not await wait_until(lambda: len(df_agent.registry) == len(agents),
                            "que todos os agentes se registem no DF"):
        for started_agent in started_agents:
            await started_agent.stop()
        return
    world.open_directory()
    if not await wait_until(lambda: all(getattr(a, "directory_ready", False) for a in agents),
                            "que todos os agentes recebam o diretório do DF"):
        for started_agent in started_agents:
            await started_agent.stop()
        return
    print(f"Páginas amarelas: {len(df_agent.registry)} agentes registados no DF.")

    # O relógio só começa depois de todos os agentes estarem ligados.
    world.start_clock()

    print("Todos os agentes estão ligados.")
    print("Simulação iniciada.")

    # Cenário 3: as estradas vão cortando e reabrindo durante a simulação
    road_task = None
    if world.dynamic_roads_enabled:
        road_task = asyncio.create_task(world.run_dynamic_roads(
            DYNAMIC_ROAD_PERIOD_MIN, DYNAMIC_MAX_BLOCKED, DYNAMIC_REOPEN_PROB
        ))

    # Executar durante a duração definida.
    await asyncio.sleep(world.sim_to_real(SIM_DURATION_MIN))

    world.events.add(world.now(), "world", "run_end")
    if road_task is not None:
        road_task.cancel()

    for agent in started_agents:
        await agent.stop()

    print(world.events.save())

if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Executa a simulação multiagente GAIA.")
    parser.add_argument("--scenario", "--cenario", type=int, choices=(1, 2, 3), default=SCENARIO,
                        help="cenário a executar (1, 2 ou 3; predefinição: 1)")
    parser.add_argument("--map", dest="map_name", default=MAP, help="mapa: aleatorio (gerado pela seed), ilha, anel ou duas_zonas")
    parser.add_argument("--seed", type=int, default=SEED, help="seed da simulação")
    parser.add_argument("--n-blocked", type=int, default=N_BLOCKED, help="número inicial de estradas cortadas")
    args = parser.parse_args()
    SCENARIO = args.scenario
    MAP = args.map_name
    SEED = args.seed
    N_BLOCKED = args.n_blocked
    with open("execucao_completa.txt", "w", encoding="utf-8", buffering=1) as log_file:
        terminal_out = sys.stdout
        terminal_err = sys.stderr

        with redirect_stdout(Tee(terminal_out, log_file)), \
             redirect_stderr(Tee(terminal_err, log_file)):
            spade.run(main())
