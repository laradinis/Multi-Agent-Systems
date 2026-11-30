"""Configuração estática da simulação GAIA.

Reúne as constantes comuns a todos os mapas e cenários: bens e prazos de
entrega, características dos transportes e das ambulâncias, população,
tempos da simulação, prazos do protocolo de mensagens, servidor XMPP,
ficheiros de saída e a configuração de cada cenário experimental.
"""
#---------------------------------------------------
#   Configuração estática - Tudo o que é comum
#       a todos os mapas e cenários possíveis
#---------------------------------------------------

# ---------------------------------------------------------------------------
# Bens
# ---------------------------------------------------------------------------

# Bens que os armazéns fornecem aos pontos de distribuição. Cada pedido refere
# um único tipo de bem.
#   priority:     urgência do bem (1 é a mais urgente e 3 a menos urgente).
#   deadline_min: prazo de entrega, contado desde a criação do pedido. Uma
#                 entrega feita depois deste prazo conta como atrasada nas
#                 métricas.
GOODS = {
    "medical": {"priority": 1, "deadline_min": 120},
    "food":    {"priority": 2, "deadline_min": 240},
    "shelter": {"priority": 3, "deadline_min": 360},
}

# Stock com que cada armazém começa a simulação, por tipo de bem. Assume-se que
# os armazéns arrancam já abastecidos e que todos têm as mesmas quantidades.
INITIAL_STOCK = {"medical": 70, "food": 90, "shelter": 60}

# Intervalo (mínimo, máximo) da quantidade pedida em cada pedido. A quantidade
# é sorteada neste intervalo e nunca excede a capacidade do maior transporte.
QTY_RANGE = (5, 15)


# ---------------------------------------------------------------------------
# Transportes
# ---------------------------------------------------------------------------

# Características de cada tipo de transporte.
#   capacity:    carga máxima transportada de uma só vez (unidades).
#   speed_kmh:   velocidade de deslocação.
#   flies:       se voa. Um drone viaja em linha reta e não depende do estado
#                das estradas; um camião só circula pelas estradas abertas.
#   fuel_max:    capacidade do depósito (unidades de combustível).
#   fuel_per_km: combustível gasto por quilómetro percorrido.
# O combustível só é tido em conta nos cenários que o ativam.
TRANSPORT_TYPES = {
    # Desvio adicional máximo permitido ao integrar um novo pedido no percurso.
    "truck": {
        "capacity": 40,
        "speed_kmh": 40,
        "flies": False,
        "fuel_max": 100,
        "fuel_per_km": 0.5,
        "max_route_detour_km": 3.0,
    },
    "drone": {
        "capacity": 10,
        "speed_kmh": 90,
        "flies": True,
        "fuel_max": 20,
        "fuel_per_km": 0.15,
        "battery_max": 20,
        "battery_per_km": 0.15,
        "max_route_detour_km": 3.0,
    },
}

AMBULANCE_CONFIG = {
    "capacity": 5,          # lugares: pessoas por missão (pedidos do mesmo DP e
                            # gravidade são juntados até encher os lugares)
    "speed_kmh": TRANSPORT_TYPES["truck"]["speed_kmh"],
    "fuel_max": TRANSPORT_TYPES["truck"]["fuel_max"],
    "fuel_per_km": TRANSPORT_TYPES["truck"]["fuel_per_km"],
    "assistance_min_per_person": 5,
}

# Margem de segurança sobre o combustível estimado para um percurso. Um
# transporte só aceita um pedido se o seu combustível cobrir a estimativa
# acrescida desta fração, porque os desvios causados por estradas bloqueadas
# podem tornar a estimativa otimista. Só é usada quando o combustível está ativo.
FUEL_SAFETY_MARGIN = 0.10

# Limiar de reabastecimento das ambulâncias depois de uma missão, em fração
# do depósito. A ambulância só vai a um posto se o combustível ficar abaixo
# deste valor; caso contrário fica disponível onde está. A verificação antes
# de aceitar uma missão garante sempre combustível para a missão e para chegar
# a um posto. Com 1.0, a ambulância vai abastecer depois de todas as missões.
AMBULANCE_REFUEL_THRESHOLD = 0.30

# Contract Net dos resgates (DP -> ambulâncias)
# Tempo que o DP espera pelas propostas das ambulâncias antes de decidir.
RESCUE_CFP_TIMEOUT_MIN = 3
# Tempo durante o qual uma ambulância que fez uma proposta fica comprometida
# (recusa outros cfp's com "ambulance_committed"). Tem de ser > RESCUE_CFP_TIMEOUT_MIN.
AMBULANCE_PROPOSAL_HOLD_MIN = 5
# Períodos de indisponibilidade temporária após recusas por falta de rota/combustível.
# Evitam que os DPs voltem a consultar repetidamente a mesma ambulância sem alteração do estado.
AMBULANCE_ROUTE_REFUSAL_COOLDOWN_MIN = 5
AMBULANCE_FUEL_REFUSAL_COOLDOWN_MIN = 15
# Sem propostas porque as ambulâncias estão ocupadas: nova tentativa ao fim de 1 min.
RESCUE_RETRY_BUSY_MIN = 1
# Sem propostas porque a missão é impossível (ex.: sem rota): espera 5, 10, 20...
# minutos entre tentativas, até ao máximo de RESCUE_RETRY_MAX_MIN.
RESCUE_RETRY_IMPOSSIBLE_MIN = 5
RESCUE_RETRY_MAX_MIN = 60

# Prioridade dos pedidos de bens (GOODS[...]["priority"]: 1 = medical).
# Quando nenhum transporte assume um pedido (ou a entrega falha), o DP volta a
# tentar até acabar o prazo do pedido. A espera entre tentativas começa em
# retry_delay_min e duplica a cada tentativa, até RETRY_MAX_DELAY_MIN.
# Os pedidos mais urgentes voltam a tentar mais depressa.
PRIORITY_RETRY_POLICY = {
    1: {"retry_delay_min": 2},   # medical
    2: {"retry_delay_min": 5},   # food
    3: {"retry_delay_min": 5},   # shelter
}
RETRY_MAX_DELAY_MIN = 15

# Se True, os pedidos não médicos só usam drones quando nenhum camião
# propôs; assim os drones (mais rápidos) ficam livres para pedidos médicos.
# Se False, todos os pedidos ficam com o transporte de menor ETA (drone ou
# camião); os médicos continuam a ter mais tentativas e menos espera.
RESERVE_DRONES_FOR_MEDICAL = False

# Margem de segurança da bateria dos drones.
# Garante que o drone mantém energia suficiente para regressar
# ao armazém mais próximo.
BATTERY_SAFETY_MARGIN = 0.10

# Tempos de reabastecimento e recarga (minutos simulados)
TRUCK_REFUEL_TIME_MIN = 10
DRONE_RECHARGE_TIME_MIN = 10
AMBULANCE_REFUEL_TIME_MIN = 10
SCOUT_RECHARGE_TIME_MIN = 10

# ---------------------------------------------------------------------------
# População
# ---------------------------------------------------------------------------

# Número mínimo e máximo de agentes de cada tipo numa simulação.
# "courier" são os Scouts (drones de reconhecimento); o cenário 3 fixa 2 Scouts.
# Os camiões e os drones, em conjunto, somam entre 5 e 8 transportes.
# Distância mínima (em linha reta, km) entre quaisquer dois armazéns/DPs, para
# não ficarem todos na mesma zona do mapa. Se num mapa não for possível, a
# distância vai sendo reduzida 10% de cada vez até caberem todos.
MIN_FACILITY_DISTANCE_KM = 20

LIMITS = {
    "wh":      {"min": 3, "max": 5},
    "dp":      {"min": 2, "max": 4},
    "truck":   {"min": 4, "max": 6},
    "drone":   {"min": 1, "max": 2},
    "courier": {"min": 1, "max": 2},
    "ambulance": {"min": 5, "max": 8},
}


# ---------------------------------------------------------------------------
# Tempo
# ---------------------------------------------------------------------------

# Segundos reais que dura um minuto simulado (uma hora simulada dura 3 s). Um
# valor mais baixo acelera as execuções, mas a latência das mensagens XMPP
# (alguns milissegundos) passa a pesar nos prazos mais curtos e gera timeouts
# que não existiriam num sistema real. Um valor mais alto torna demasiado
# demoradas as campanhas de simulações.
SEC_PER_SIM_MIN = 0.05

# Tempo limite para criar novos pedidos
DEMAND_GENERATION_END_MIN = 600

# Duração total da simulação
DURATION_MIN = 1500


# ---------------------------------------------------------------------------
# Procura e armazéns
# ---------------------------------------------------------------------------

# Tempo médio entre dois pedidos consecutivos de um ponto de distribuição. Os
# intervalos efetivos são sorteados em torno desta média.
DEMAND_PERIOD_MIN = 60

# ---------------------------------------------------------------------------
# Resgate de pessoas
# ---------------------------------------------------------------------------

# Número mínimo e máximo de pessoas por pedido de resgate
RESCUE_PEOPLE_RANGE = (1, 10)

# Níveis de gravidade possíveis
RESCUE_SEVERITIES = (1, 2)

# Tempo médio entre pedidos de resgate de cada DP
RESCUE_DEMAND_PERIOD_MIN = 60

# Prazo de cada pedido de resgate: tempo máximo, desde que o pedido é criado,
# para uma ambulância chegar ao local. Serve para medir os "resgates a tempo".
# Os pedidos de gravidade 2 são atendidos primeiro; dentro da mesma
# gravidade, primeiro o mais antigo.
RESCUE_DEADLINE_MIN = {
    2: 120,    # grave: tem de ir ao hospital
    1: 120,   # ligeiro: tratado no local
}


# ---------------------------------------------------------------------------
# Protocolo: prazos de espera
# ---------------------------------------------------------------------------

# Tempo que um transporte permanece reservado à espera da autorização para
# partir. Esgotado o prazo, liberta-se sozinho, o que evita transportes
# bloqueados por mensagens perdidas. Tem de ser superior a CONFIRM_TIMEOUT_MIN.
HOLD_TIMEOUT_MIN = 30

# Intervalo com que um transporte informa os armazéns da sua posição e estado.
# Entre duas mensagens, a posição que os armazéns conhecem fica desatualizada.
STATUS_PERIOD_MIN = 15

# Tempo que um armazém espera pela confirmação do ponto de distribuição, depois
# de lhe comunicar que encontrou transporte. A confirmação garante que o ponto
# ainda aguarda esta entrega e não passou a outro armazém. Sem resposta, o
# armazém liberta o transporte e o stock.
CONFIRM_TIMEOUT_MIN = 10

# Tempo máximo que o stock fica reservado sem que o pedido avance. Esgotado o
# prazo, o stock volta a estar disponível; é a proteção contra reservas que
# ficariam presas quando se perdem mensagens. O DP renova a reserva
# (keepalive) enquanto o pedido ainda está em curso.
RESERVATION_TTL_MIN = 60

# Tempo que um agente espera pela confirmação de receção (ack) de uma mensagem
# importante antes de a reenviar, e número máximo de reenvios. O tempo total de
# insistência, ACK_TIMEOUT_MIN x (MAX_RESENDS + 1), tem de ser inferior a
# HOLD_TIMEOUT_MIN.
ACK_TIMEOUT_MIN = 3
MAX_RESENDS = 2

# Margem adicional após o ETA estimado para aguardar a confirmação da entrega.
DELIVERY_TIMEOUT_MARGIN_MIN = 15

# Probabilidade de acidente por segmento percorrido (apenas cenário 3).
# Um acidente interrompe a operação e perde apenas a carga já recolhida.
ACCIDENT_PROBABILITY_PER_EDGE = 0.05

# Depois de um acidente o veículo fica imobilizado este tempo (não aceita nem
# executa pedidos) antes de voltar ao serviço.
ACCIDENT_DOWNTIME_MIN = 60


# ---------------------------------------------------------------------------
# Scouts
# ---------------------------------------------------------------------------

# Tempo que o Scout passa em cada paragem a observar as estradas (no cenário 3
# usa o "scout_stop_min" do cenário) e espera quando não tem nada para fazer.
COURIER_PERIOD_MIN = 5

# (O Scout é um drone e voa à velocidade de TRANSPORT_TYPES["drone"]["speed_kmh"].)

# Cenário 3 (dynamic_roads_enabled): estradas que cortam e reabrem durante a
# simulação. Em média uma mudança a cada DYNAMIC_ROAD_PERIOD_MIN minutos
# simulados; nunca mais de DYNAMIC_MAX_BLOCKED estradas cortadas ao mesmo
# tempo; DYNAMIC_REOPEN_PROB = probabilidade de a mudança ser uma reparação.
DYNAMIC_ROAD_PERIOD_MIN = 45
DYNAMIC_MAX_BLOCKED = 8
DYNAMIC_REOPEN_PROB = 0.5

# Raio de visão do drone Scout, em km: em cada paragem vê o estado de todas
# as estradas cujo ponto médio está a esta distância ou menos.
SCOUT_VISION_RADIUS_KM = 5.0

# Votação para o destino do Scout: de SCOUT_VOTE_PERIOD_MIN em SCOUT_VOTE_PERIOD_MIN
# o Scout pede votos aos DPs, camiões e ambulâncias. Cada um ordena até
# SCOUT_VOTE_MAX_ROADS estradas de que precisa (contagem de Borda: 3, 2, 1 pontos).
SCOUT_VOTE_PERIOD_MIN = 30
SCOUT_VOTE_MAX_ROADS = 3
# No cenário dinâmico, uma estrada votada só volta a ser vista se a última
# inspeção do Scout tiver mais do que estes minutos.
SCOUT_VOTE_RECHECK_MIN = 20


# ---------------------------------------------------------------------------
# Servidor XMPP
# ---------------------------------------------------------------------------

# Domínio e palavra-passe com que os agentes se registam no servidor local
# (iniciado com `spade run`).
XMPP_DOMAIN = "localhost"
XMPP_PASSWORD = "pass"

# Endereço a que os agentes se ligam (o servidor do `spade run` só escuta em
# IPv4). Ligar a "localhost" no Windows tenta primeiro IPv6 e atrasa ~2 s
# por tentativa. Use None para voltar a ligar pelo nome do domínio.
XMPP_CONNECT_HOST = "127.0.0.1"

# Arranque dos agentes: se a ligação ao servidor não ficar pronta em
# XMPP_START_TIMEOUT_S segundos, desiste e tenta outra vez (até
# XMPP_START_TRIES vezes). Ver start_agent em support/base.py.
XMPP_START_TIMEOUT_S = 5
XMPP_START_TRIES = 15


# ---------------------------------------------------------------------------
# Ficheiros de saída
# ---------------------------------------------------------------------------

# Pasta onde se guarda o registo de eventos de cada simulação.
EVENTS_DIR = "resultados"


# ---------------------------------------------------------------------------
# Cenários experimentais
# ---------------------------------------------------------------------------

SCENARIO_CONFIGS = {

    # CENÁRIO 1 - Operação simples
        # As estradas cortadas no início ficam cortadas (não mudam).
        # As ambulâncias só prestam assistência no local (gravidade 1).
        # Nenhum veículo gasta energia: camiões, ambulâncias, drones e Scouts
        # têm combustível/bateria infinitos.
        # Objetivo: avaliar a coordenação entre os agentes, a distribuição de
        # tarefas e a capacidade de resposta aos pedidos de resgate.
    1: {
        "truck_fuel_enabled": False,
        "drone_battery_enabled": False,
        "ambulance_fuel_enabled": False,
        "hospital_transport_enabled": False,
        "rescue_severities": (1,),
        "dynamic_roads_enabled": False,
        "periodic_scouts_enabled": False,
    },

    # CENÁRIO 2 - Gestão de combustível, emergência e entregas parciais
        # Camiões e ambulâncias passam a gastar combustível e têm de abastecer.
        # As ambulâncias podem transportar casos de gravidade 2 até ao hospital.
        # As encomendas podem ser divididas por vários transportes, sem acidentes.
        # Objetivo: avaliar recursos energéticos, planeamento e resposta a emergências.
    2: {
        "truck_fuel_enabled": True,
        "drone_battery_enabled": True,
        "ambulance_fuel_enabled": True,
        "hospital_transport_enabled": True,
        "rescue_severities": (1, 2),
        "dynamic_roads_enabled": False,
        "periodic_scouts_enabled": False,
        # Pedidos podem ser divididos por vários transportes; sem acidentes.
        "partial_deliveries": True,
        "accidents_enabled": False,
    },

    # CENÁRIO 3 - Ambiente dinâmico
        # As estradas são dinâmicas, podem ficar obstruídas ou operacionais outra vez.
        # Os scouts têm de estar a fazer vistorias periódicas
        # Objetivo: avaliar a capacidade de adaptação, comunicação e coordenação
        # dos agentes num ambiente dinâmico e imprevisível.
    3: {
        "truck_fuel_enabled": True,
        "drone_battery_enabled": True,
        "ambulance_fuel_enabled": True,
        "hospital_transport_enabled": True,
        "rescue_severities": (1, 2),
        "dynamic_roads_enabled": True,
        "periodic_scouts_enabled": True,
        # Para o Scout repetir a vistoria mais vezes: 2 Scouts (dividem o mapa)
        # e paragem de 1 min em cada estrada (nos outros cenários, 5 min)
        "scouts": 2,
        "scout_stop_min": 1,
        # Se nenhum transporte levar o pedido todo, o DP aceita o que leva mais
        # e volta a pedir o resto (novo pedido com o mesmo prazo)
        "partial_deliveries": True,
        "accidents_enabled": True,
    },
}
