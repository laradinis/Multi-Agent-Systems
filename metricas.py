"""Calcula as métricas de desempenho a partir dos ficheiros resultados/*.jsonl.

Uso:
    python metricas.py                    # todas as corridas com métricas em resultados/
    python metricas.py --desde 1795110000 # só corridas com run_id >= este valor
    python metricas.py --ate 1795110695   # só corridas com run_id <= este valor
    python metricas.py --pasta outra/     # ler de outra pasta

Gera em resultados/metricas/:
    por_corrida.csv   uma linha por corrida
    resumo.csv        média e desvio padrão por configuração (V1, cenário 1, ...)
    resumo.md         as mesmas tabelas, prontas a copiar para o relatório
    *.svg             gráficos (abrem no browser; podem ir para os slides)

Só são usadas corridas que terminaram (run_end) e que já têm o registo de
mensagens (corridas feitas a partir da alteração 09).
"""
import argparse
import csv
import glob
import json
import math
import os
from collections import Counter, defaultdict

from config import AMBULANCE_CONFIG, GOODS, RESCUE_DEADLINE_MIN, TRANSPORT_TYPES

GOOD_NAMES = list(GOODS)                      # medical, food, shelter
SEVERITIES = [2, 1]
VEHICLES = ["truck", "drone", "ambulance"]
VEHICLE_LABEL = {"truck": "Camiões", "drone": "Drones", "ambulance": "Ambulâncias"}
SPEED = {
    "truck": TRANSPORT_TYPES["truck"]["speed_kmh"],
    "drone": TRANSPORT_TYPES["drone"]["speed_kmh"],
    "ambulance": AMBULANCE_CONFIG["speed_kmh"],
}
CONFIG_ORDER = ["V1", "Cenário 1", "Cenário 2", "Cenário 3"]


def agent_kind(jid):
    """Tipo de agente (truck, drone, ambulance, scout, dp ou warehouse) a partir do seu endereço.

    Args:
        jid (str): Endereço XMPP do agente (por exemplo, truck0_1795110000@localhost).

    Returns:
        str: Tipo do agente, ou "other" se o prefixo não for conhecido.
    """
    name = jid.split("@")[0]
    for prefix, kind in (("truck", "truck"), ("drone", "drone"), ("amb", "ambulance"),
                         ("scout", "scout"), ("dp", "dp"), ("wh", "warehouse")):
        if name.startswith(prefix):
            return kind
    return "other"


def config_label(start):
    """Nome da configuração de uma corrida, para agrupar corridas comparáveis.

    Args:
        start (dict): Evento run_start da corrida.

    Returns:
        str: "V1" ou "Cenário N".
    """
    if start.get("version") == "v1":
        return "V1"
    return f"Cenário {start.get('scenario')}"


# ---------------------------------------------------------------------------
# Métricas de uma corrida
# ---------------------------------------------------------------------------

def analyse_run(path):
    """Calcula todas as métricas de uma corrida a partir do seu registo de eventos.

    Args:
        path (str): Caminho do ficheiro .jsonl da corrida.

    Returns:
        dict | None: Métricas da corrida (uma linha de por_corrida.csv), ou None se o
            ficheiro não for uma corrida completa.
    """
    events = [json.loads(line) for line in open(path, encoding="utf-8") if line.strip()]
    if not events or events[0].get("event") != "run_start":
        return None
    start = events[0]
    end = next((e for e in reversed(events) if e["event"] == "run_end"), None)
    if end is None or "n_blocked" not in start:
        return None

    duration = end["t"] or start.get("sim_duration_min") or 900
    row = {
        "run_id": start.get("run_id"),
        "config": config_label(start),
        "map": start.get("map"),
        "seed": start.get("seed"),
        "n_blocked": start.get("n_blocked"),
        "trucks": start.get("trucks"),
        "drones": start.get("drones"),
        "ambulances": start.get("ambulances", 0),
        "scouts": start.get("scouts"),
    }

    # ---------------- bens
    # Um pedido pode ser entregue em partes (entregas parciais, cenários 2 e 3): as
    # partes têm root_req_id. O pedido só conta como entregue quando todas as
    # partes chegaram; a latência é a da última parte.
    created_all = {e["req_id"]: e for e in events if e["event"] == "resource_request_created"}
    created = {rid: e for rid, e in created_all.items() if not e.get("root_req_id")}
    parts = {rid: [rid] for rid in created}
    for rid, e in created_all.items():
        if e.get("root_req_id") in parts:
            parts[e["root_req_id"]].append(rid)
    delivered, delivered_qty = {}, {}
    for e in events:
        if e["event"] == "dp_delivery_confirmed" and e["req_id"] not in delivered:
            delivered[e["req_id"]] = e["t"]
            delivered_qty[e["req_id"]] = e.get("delivered_quantity", 0)
    row["entregas_parciais"] = sum(1 for e in created_all.values() if e.get("root_req_id"))
    total_units = sum(e["quantity"] for e in created.values())
    row["unidades_entregues_pct"] = pct(sum(delivered_qty.values()), total_units)

    total_req = total_del = total_on_time = 0
    for good in GOOD_NAMES:
        reqs = [r for r in created.values() if r["resource"] == good]
        latencies, on_time = [], 0
        for r in reqs:
            group = parts[r["req_id"]]
            if all(p in delivered for p in group):
                latency = max(delivered[p] for p in group) - r["created_at"]
                latencies.append(latency)
                if latency <= r["deadline_min"]:
                    on_time += 1
        row[f"{good}_pedidos"] = len(reqs)
        row[f"{good}_entregues_pct"] = pct(len(latencies), len(reqs))
        row[f"{good}_a_tempo_pct"] = pct(on_time, len(reqs))
        row[f"{good}_latencia_min"] = mean(latencies)
        total_req += len(reqs)
        total_del += len(latencies)
        total_on_time += on_time
    row["bens_entregues_pct"] = pct(total_del, total_req)
    row["bens_a_tempo_pct"] = pct(total_on_time, total_req)
    # ---------------- acidentes e perdas de carga (cenário 3)
    row["acidentes"] = sum(1 for e in events if e["event"] == "transport_accident")
    lost_by_delivery = {}
    for e in events:
        if e["event"] == "cargo_lost":
            delivery_key = e.get("delivery_id") or e.get("req_id")
            lost_by_delivery[delivery_key] = max(
                lost_by_delivery.get(delivery_key, 0), e.get("quantity", 0)
            )
        elif e["event"] == "dp_delivery_failed" and e.get("cargo_lost", 0) > 0:
            delivery_key = e.get("delivery_id") or e.get("req_id")
            lost_by_delivery[delivery_key] = max(
                lost_by_delivery.get(delivery_key, 0), e["cargo_lost"]
            )
    row["mercadoria_perdida"] = sum(lost_by_delivery.values())

    # ---------------- resgates
    rescues = [e for e in events if e["event"] == "rescue_request_created"]
    accounted = [e for e in events if e["event"] == "rescue_people_accounted"]
    for sev in SEVERITIES:
        people = sum(r["total_people"] for r in rescues if r["severity"] == sev)
        done = [a for a in accounted if a.get("severity") == sev]
        rescued = sum(a["people"] for a in done)
        on_time = sum(a["people"] for a in done if a.get("on_time"))
        responses = [a["response_min"] for a in done if a.get("response_min") is not None]
        row[f"grav{sev}_pessoas"] = people
        row[f"grav{sev}_resgatadas_pct"] = pct(rescued, people) if rescues else None
        row[f"grav{sev}_a_tempo_pct"] = pct(on_time, people) if rescues else None
        row[f"grav{sev}_resposta_min"] = mean(responses)
    row["pessoas_resgatadas"] = sum(a["people"] for a in accounted) if rescues else None

    # ---------------- mensagens
    msgs = Counter(e["msg_type"] for e in events if e["event"] == "message_sent")
    row["mensagens_total"] = sum(msgs.values())
    for msg_type, count in msgs.items():
        row[f"msg_{msg_type}"] = count

    # ---------------- cortes e reaberturas: quanto tempo até serem conhecidos
    # Cada corte é um intervalo [cortada, reaberta); no cenário 3 a mesma
    # estrada pode cortar e reabrir várias vezes.
    intervals = []          # [road_id, cut_at, reopen_at]
    open_interval = {}
    for e in events:
        if e["event"] in ("road_cut", "road_reopened") and e.get("edge"):
            rid = f"{e['edge'][0]}-{e['edge'][1]}"
            if e["event"] == "road_cut":
                open_interval[rid] = [rid, e["t"], None]
                intervals.append(open_interval[rid])
            elif rid in open_interval:
                open_interval.pop(rid)[2] = e["t"]
    shared = [e for e in events if e["event"] in ("road_status_shared", "road_inspected")]

    def first_report(rid, status, start, end):
        """Instante em que o estado de uma estrada foi comunicado pela primeira vez.

        Args:
            rid (str): Identificador da estrada (road_id).
            status (str): Estado procurado (por exemplo, blocked ou open).
            start (float): Início do intervalo, em minutos simulados.
            end (float | None): Fim do intervalo (exclusivo); None se não houver fim.

        Returns:
            float | None: Minuto simulado do primeiro relatório, ou None se ninguém o comunicou
                no intervalo.
        """
        for e in shared:
            if (e.get("road_id") == rid and e.get("status") == status
                    and e["t"] >= start and (end is None or e["t"] < end)):
                return e["t"]
        return None

    cut_delays, reopen_delays, n_reopen = [], [], 0
    for rid, cut_at, reopen_at in intervals:
        known = first_report(rid, "blocked", cut_at, reopen_at)
        if known is not None:
            cut_delays.append(known - cut_at)
        if reopen_at is not None:
            n_reopen += 1
            next_cut = next((c for r, c, _ in intervals if r == rid and c > reopen_at), None)
            seen = first_report(rid, "clear", reopen_at, next_cut)
            if seen is not None:
                reopen_delays.append(seen - reopen_at)
    row["cortes"] = len(intervals)
    row["cortes_conhecidos_pct"] = pct(len(cut_delays), len(intervals))
    row["cortes_atraso_min"] = mean(cut_delays)
    row["reaberturas"] = n_reopen
    row["reaberturas_conhecidas_pct"] = pct(len(reopen_delays), n_reopen) if n_reopen else None
    row["reaberturas_atraso_min"] = mean(reopen_delays)
    # Votação para o destino do Scout
    row["votacoes_scout"] = sum(1 for e in events if e["event"] == "scout_votes_requested") or None
    row["votos_scout"] = sum(1 for e in events if e["event"] == "scout_vote_received") or None
    row["inspecoes_votadas"] = sum(
        1 for e in events
        if e["event"] == "scout_bdi_decision" and e.get("voted") and e.get("intention") == "inspect_road"
    )
    row["voltas_scout"] = max(
        [e["round"] for e in events if e["event"] == "scout_round_completed"] or [0]
    ) or None
    row["cortes_por_veiculos"] = sum(
        1 for e in events
        if e["event"] == "road_status_shared" and e.get("source") in ("truck", "ambulance")
    )
    row["veiculos_bateram_em_corte"] = sum(
        1 for e in events if e["event"] in ("truck_road_blocked", "ambulance_road_blocked")
    )

    # ---------------- utilização (tempo em movimento / duração)
    moving = defaultdict(float)
    for e in events:
        if e["event"] in ("transport_movement", "ambulance_movement"):
            kind = agent_kind(e["agent"])
            if kind in SPEED:
                moving[e["agent"]] += e["distance_km"] / SPEED[kind] * 60
    counts = {"truck": row["trucks"] or 0, "drone": row["drones"] or 0,
              "ambulance": row["ambulances"] or 0}
    for kind in VEHICLES:
        if counts[kind]:
            total = sum(v for a, v in moving.items() if agent_kind(a) == kind)
            row[f"{kind}_em_movimento_pct"] = round(100 * total / (counts[kind] * duration), 1)
        else:
            row[f"{kind}_em_movimento_pct"] = None

    # Ambulâncias: tempo ocupadas (entre "occupied" e "available")
    if counts["ambulance"]:
        busy, since = 0.0, {}
        for e in events:
            if e["event"] == "ambulance_status_broadcast":
                if e["status"] == "occupied":
                    since[e["agent"]] = e["t"]
                elif e["agent"] in since:
                    busy += e["t"] - since.pop(e["agent"])
        busy += sum(duration - t for t in since.values())
        row["ambulance_ocupada_pct"] = round(100 * busy / (counts["ambulance"] * duration), 1)
    else:
        row["ambulance_ocupada_pct"] = None

    # Pedidos que não arranjaram transporte à primeira (sinal de falta de transportes)
    row["sem_transporte_falhas"] = sum(
        1 for e in events if e["event"] == "transport_selection_failed"
    )
    # Pedidos de que o DP desistiu: prazo esgotado sem transporte, ou sem stock
    row["desistencias_prazo"] = sum(
        1 for e in events if e["event"] == "transport_selection_retries_exhausted"
    )
    row["sem_stock"] = sum(
        1 for e in events
        if e["event"] in {"stock_reservation_not_started", "stock_shortage_partial"}
    )
    return row


def pct(part, total):
    """Percentagem de part em total, com uma casa decimal.

    Args:
        part (float): Parte.
        total (float): Total.

    Returns:
        float | None: Percentagem, ou None se o total for zero.
    """
    return round(100 * part / total, 1) if total else None


def mean(values):
    """Média arredondada a uma casa decimal.

    Args:
        values (list[float]): Valores a promediar.

    Returns:
        float | None: Média, ou None se não houver valores.
    """
    return round(sum(values) / len(values), 1) if values else None


# ---------------------------------------------------------------------------
# Agregação por configuração
# ---------------------------------------------------------------------------

def aggregate(rows):
    """Agrupa as corridas por configuração e calcula a média e o desvio padrão de cada métrica.

    Args:
        rows (list[dict]): Métricas de cada corrida (resultado de analyse_run).

    Returns:
        dict[str, dict]: Para cada configuração, o número de corridas (n) e (média, desvio)
            de cada métrica.
    """
    groups = defaultdict(list)
    for r in rows:
        groups[r["config"]].append(r)
    keys = sorted({k for r in rows for k in r if isinstance(r.get(k), (int, float))}
                  - {"run_id", "seed", "n_blocked"})
    summary = {}
    for config, group in groups.items():
        stats = {"n": len(group)}
        for k in keys:
            values = [r[k] for r in group if isinstance(r.get(k), (int, float))]
            if values:
                m = sum(values) / len(values)
                sd = (math.sqrt(sum((v - m) ** 2 for v in values) / (len(values) - 1))
                      if len(values) > 1 else 0.0)
                stats[k] = (round(m, 1), round(sd, 1))
        summary[config] = stats
    return summary


def ordered(configs):
    """Ordena as configurações pela ordem de CONFIG_ORDER (V1, cenário 1, ...).

    Args:
        configs (Iterable[str]): Nomes das configurações.

    Returns:
        list[str]: Nomes ordenados.
    """
    def key(c):
        """Chave de ordenação de uma configuração.

        Args:
            c (str): Nome da configuração.

        Returns:
            tuple[int, str]: Posição em CONFIG_ORDER e nome (as desconhecidas ficam no fim).
        """
        base = c.split(" · ")[0]
        return (CONFIG_ORDER.index(base) if base in CONFIG_ORDER else 99, c)
    return sorted(configs, key=key)


# ---------------------------------------------------------------------------
# Gráficos SVG (sem bibliotecas externas)
# ---------------------------------------------------------------------------

PALETTE = ["#2a6fdb", "#e0782f", "#2fa36b", "#b94a9c", "#6b6b6b"]


def bar_chart_svg(path, title, categories, series, unit="", max_value=None):
    """Escreve um gráfico de barras com barras de erro num ficheiro SVG (sem bibliotecas).

    Args:
        path (str): Ficheiro SVG a escrever.
        title (str): Título do gráfico.
        categories (list[str]): Nome de cada grupo de barras.
        series (list[tuple[str, list]]): Lista de (nome, valores), com um (média, desvio) ou
            None por categoria.
        unit (str): Unidade mostrada nos valores.
        max_value (float | None): Máximo do eixo vertical; se None, é calculado a partir dos
            dados.
    """
    rotate = len(categories) > 5 or max(len(c) for c in categories) > 18
    width, height = 760, 470 if rotate else 420
    left, right, top, bottom = 60, 20, 50, 150 if rotate else 90
    plot_w, plot_h = width - left - right, height - top - bottom
    values = [v[0] + v[1] for _, vals in series for v in vals if v]
    vmax = max_value or nice_ceiling(max(values) if values else 1)
    group_w = plot_w / max(1, len(categories))
    bar_w = group_w * 0.8 / max(1, len(series))

    out = [f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" '
           f'font-family="Segoe UI, Arial, sans-serif" font-size="12">',
           f'<rect width="100%" height="100%" fill="white"/>',
           f'<text x="{width/2}" y="24" text-anchor="middle" font-size="16" '
           f'font-weight="600">{esc(title)}</text>']
    for i in range(6):
        v = vmax * i / 5
        y = top + plot_h - plot_h * i / 5
        out.append(f'<line x1="{left}" y1="{y:.1f}" x2="{width-right}" y2="{y:.1f}" '
                   f'stroke="#e5e5e5"/>')
        out.append(f'<text x="{left-6}" y="{y+4:.1f}" text-anchor="end" fill="#555">'
                   f'{v:.0f}{unit}</text>')
    for ci, cat in enumerate(categories):
        gx = left + ci * group_w + group_w * 0.1
        for si, (_, vals) in enumerate(series):
            v = vals[ci]
            if not v:
                continue
            m, sd = v
            h = plot_h * m / vmax
            x = gx + si * bar_w
            y = top + plot_h - h
            out.append(f'<rect x="{x:.1f}" y="{y:.1f}" width="{bar_w*0.92:.1f}" '
                       f'height="{h:.1f}" fill="{PALETTE[si % len(PALETTE)]}">'
                       f'<title>{esc(series[si][0])} | {esc(cat)}: {m}{unit} (±{sd})</title></rect>')
            if sd:
                cx = x + bar_w * 0.46
                y1 = top + plot_h - plot_h * min(vmax, m + sd) / vmax
                y2 = top + plot_h - plot_h * max(0, m - sd) / vmax
                out.append(f'<line x1="{cx:.1f}" y1="{y1:.1f}" x2="{cx:.1f}" y2="{y2:.1f}" '
                           f'stroke="#222" stroke-width="1"/>')
            out.append(f'<text x="{x + bar_w*0.46:.1f}" y="{y-4:.1f}" text-anchor="middle" '
                       f'font-size="10" fill="#333">{m:g}</text>')
        cx = left + ci * group_w + group_w / 2
        if rotate:
            out.append(f'<text x="{cx:.1f}" y="{top+plot_h+14}" text-anchor="end" '
                       f'transform="rotate(-35 {cx:.1f} {top+plot_h+14})">{esc(cat)}</text>')
        else:
            out.append(f'<text x="{cx:.1f}" y="{top+plot_h+18}" '
                       f'text-anchor="middle">{esc(cat)}</text>')
    lx = left
    for si, (name, _) in enumerate(series):
        out.append(f'<rect x="{lx}" y="{height-30}" width="12" height="12" '
                   f'fill="{PALETTE[si % len(PALETTE)]}"/>')
        out.append(f'<text x="{lx+16}" y="{height-20}">{esc(name)}</text>')
        lx += 22 + 7 * len(name) + 20
    out.append("</svg>")
    with open(path, "w", encoding="utf-8") as f:
        f.write("\n".join(out))


def nice_ceiling(value):
    """Arredonda para cima para um valor "redondo" (1, 2, 2.5, 5 x 10^n).

    Args:
        value (float): Valor a arredondar.

    Returns:
        float: Valor "redondo" maior ou igual a value (com uma pequena folga).
    """
    if value <= 0:
        return 1
    exp = 10 ** math.floor(math.log10(value * 1.05))
    for step in (1, 1.5, 2, 2.5, 3, 4, 5, 6, 8, 10):
        if step * exp >= value * 1.05:
            return step * exp
    return 10 * exp


def esc(text):
    """Escapa os caracteres especiais de XML (&, < e >) para o texto entrar num SVG.

    Args:
        text (object): Texto a escapar.

    Returns:
        str: Texto escapado.
    """
    return (str(text).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;"))


def get(summary, config, key):
    """Média e desvio de uma métrica numa configuração.

    Args:
        summary (dict): Resultado de aggregate.
        config (str): Nome da configuração.
        key (str): Nome da métrica.

    Returns:
        tuple[float, float] | None: (média, desvio), ou None se não existir ou for zero.
    """
    v = summary[config].get(key)
    return v if v else None


def make_charts(summary, out_dir):
    """Gera os gráficos SVG do resumo.

    Args:
        summary (dict): Resultado de aggregate.
        out_dir (str): Pasta onde escrever os SVG.

    Returns:
        list[str]: Nomes dos ficheiros gerados.
    """
    configs = ordered(summary)
    charts = []

    def chart(name, title, cats, keys_by_cat, unit="", max_value=None):
        """Gera um gráfico, se alguma configuração tiver dados para ele.

        Args:
            name (str): Nome do ficheiro SVG.
            title (str): Título do gráfico.
            cats (list[str]): Nome de cada grupo de barras.
            keys_by_cat (list[str]): Métrica de cada grupo de barras.
            unit (str): Unidade mostrada nos valores.
            max_value (float | None): Máximo do eixo vertical.
        """
        series = [(c, [get(summary, c, k) for k in keys_by_cat]) for c in configs]
        # Não mostra configurações sem dados neste gráfico (ex.: gravidade 2 no cenário 1)
        series = [(c, vals) for c, vals in series if any(v is not None for v in vals)]
        if not series:
            return
        path = os.path.join(out_dir, name)
        bar_chart_svg(path, title, cats, series, unit, max_value)
        charts.append(name)

    chart("entregas_a_tempo.svg", "Pedidos de bens entregues a tempo (%)",
          GOOD_NAMES, [f"{g}_a_tempo_pct" for g in GOOD_NAMES], "%", 100)
    chart("latencia_bens.svg", "Latência média das entregas (min)",
          GOOD_NAMES, [f"{g}_latencia_min" for g in GOOD_NAMES], "")
    chart("resgates.svg", "Pessoas resgatadas e a tempo (%)",
          ["Grav. 2 resgatadas", "Grav. 2 a tempo", "Grav. 1 resgatadas", "Grav. 1 a tempo"],
          ["grav2_resgatadas_pct", "grav2_a_tempo_pct", "grav1_resgatadas_pct",
           "grav1_a_tempo_pct"], "%", 100)
    chart("utilizacao.svg", "Utilização dos veículos (% do tempo)",
          [f"{VEHICLE_LABEL[k]} em movimento" for k in VEHICLES] + ["Ambulâncias ocupadas"],
          [f"{k}_em_movimento_pct" for k in VEHICLES] + ["ambulance_ocupada_pct"], "%", 100)
    chart("cortes.svg", "Estradas: % conhecidas e tempo até serem conhecidas (min)",
          ["Cortes conhecidos (%)", "Tempo até saber (min)", "Reaberturas conhecidas (%)", "Tempo até saber da reabertura (min)"],
          ["cortes_conhecidos_pct", "cortes_atraso_min",
           "reaberturas_conhecidas_pct", "reaberturas_atraso_min"], "")

    # Mensagens: os 10 tipos mais usados
    msg_keys = Counter()
    for c in configs:
        for k, v in summary[c].items():
            if k.startswith("msg_"):
                msg_keys[k] += v[0]
    top = [k for k, _ in msg_keys.most_common(10)]
    chart("mensagens.svg", "Mensagens por tipo (média por corrida)",
          [k[4:] for k in top], top, "")
    return charts


# ---------------------------------------------------------------------------
# Tabelas
# ---------------------------------------------------------------------------

def fmt(v, unit=""):
    """Formata uma métrica como "média ± desvio".

    Args:
        v (tuple[float, float] | None): (média, desvio), ou None.
        unit (str): Unidade a acrescentar aos valores.

    Returns:
        str: Texto formatado, ou "—" se não houver valor.
    """
    if not v:
        return "—"
    m, sd = v
    return f"{m:g}{unit} ± {sd:g}" if sd else f"{m:g}{unit}"


def markdown(summary, rows):
    """Escreve as tabelas do resumo em Markdown, prontas a copiar para o relatório.

    Args:
        summary (dict): Resultado de aggregate.
        rows (list[dict]): Métricas de cada corrida.

    Returns:
        str: Texto Markdown com todas as tabelas.
    """
    configs = ordered(summary)
    head = "| | " + " | ".join(f"{c} (n={summary[c]['n']})" for c in configs) + " |"
    sep = "|---|" + "---|" * len(configs)

    def table(title, lines):
        """Monta uma tabela com uma linha por métrica e uma coluna por configuração.

        Args:
            title (str): Título da tabela.
            lines (list[tuple[str, str, str]]): Linhas da tabela, como (etiqueta, métrica,
                unidade).

        Returns:
            list[str]: Linhas Markdown da tabela.
        """
        out = [f"\n## {title}\n", head, sep]
        for label, key, unit in lines:
            out.append(f"| {label} | " + " | ".join(fmt(get(summary, c, key), unit)
                                                   for c in configs) + " |")
        return out

    md = ["# Métricas de desempenho",
          "",
          f"{len(rows)} corridas. Valores: média ± desvio padrão entre corridas "
          "(seeds diferentes).",
          f"Prazos dos resgates: gravidade 2 = {RESCUE_DEADLINE_MIN[2]} min, "
          f"gravidade 1 = {RESCUE_DEADLINE_MIN[1]} min (até a ambulância chegar ao local)."]
    md += table("Bens", [
        ("Pedidos entregues", "bens_entregues_pct", "%"),
        ("Pedidos entregues a tempo", "bens_a_tempo_pct", "%"),
        *[(f"{g}: a tempo", f"{g}_a_tempo_pct", "%") for g in GOOD_NAMES],
        *[(f"{g}: latência (min)", f"{g}_latencia_min", "") for g in GOOD_NAMES],
        ("Falhas a arranjar transporte", "sem_transporte_falhas", ""),
        ("Pedidos desistidos (prazo esgotado)", "desistencias_prazo", ""),
        ("Pedidos com falta de stock", "sem_stock", ""),
        ("Entregas parciais (resto pedido de novo)", "entregas_parciais", ""),
        ("Unidades entregues", "unidades_entregues_pct", "%"),
    ])
    md += table("Acidentes e perdas", [
        ("Acidentes durante o transporte", "acidentes", ""),
        ("Unidades de mercadoria perdidas", "mercadoria_perdida", ""),
    ])
    md += table("Resgates", [
        ("Pessoas resgatadas", "pessoas_resgatadas", ""),
        ("Gravidade 2: resgatadas", "grav2_resgatadas_pct", "%"),
        ("Gravidade 2: a tempo", "grav2_a_tempo_pct", "%"),
        ("Gravidade 2: tempo de resposta (min)", "grav2_resposta_min", ""),
        ("Gravidade 1: resgatadas", "grav1_resgatadas_pct", "%"),
        ("Gravidade 1: a tempo", "grav1_a_tempo_pct", "%"),
        ("Gravidade 1: tempo de resposta (min)", "grav1_resposta_min", ""),
    ])
    md += table("Estradas cortadas", [
        ("Cortes", "cortes", ""),
        ("Cortes conhecidos no fim", "cortes_conhecidos_pct", "%"),
        ("Tempo até um corte ser conhecido (min)", "cortes_atraso_min", ""),
        ("Reaberturas", "reaberturas", ""),
        ("Reaberturas conhecidas", "reaberturas_conhecidas_pct", "%"),
        ("Tempo até uma reabertura ser conhecida (min)", "reaberturas_atraso_min", ""),
        ("Voltas completas do Scout", "voltas_scout", ""),
        ("Votações pedidas pelo Scout", "votacoes_scout", ""),
        ("Votos recebidos pelo Scout", "votos_scout", ""),
        ("Inspeções escolhidas por votação", "inspecoes_votadas", ""),
        ("Cortes avisados por camiões/ambulâncias", "cortes_por_veiculos", ""),
        ("Vezes que um veículo bateu num corte", "veiculos_bateram_em_corte", ""),
    ])
    md += table("Utilização dos veículos", [
        ("Camiões: tempo em movimento", "truck_em_movimento_pct", "%"),
        ("Drones: tempo em movimento", "drone_em_movimento_pct", "%"),
        ("Ambulâncias: tempo em movimento", "ambulance_em_movimento_pct", "%"),
        ("Ambulâncias: tempo ocupadas", "ambulance_ocupada_pct", "%"),
    ])
    msg_keys = sorted({k for c in configs for k in summary[c] if k.startswith("msg_")})
    md += table("Mensagens (por corrida)", [("Total", "mensagens_total", "")] +
                [(k[4:], k, "") for k in msg_keys])
    return "\n".join(md) + "\n"


def main():
    """Calcula as métricas das corridas e escreve os ficheiros em resultados/metricas/."""
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--pasta", default="resultados")
    parser.add_argument("--desde", type=int, default=0, help="run_id mínimo")
    parser.add_argument("--ate", type=int, default=None, help="run_id máximo")
    args = parser.parse_args()

    rows = []
    for path in sorted(glob.glob(os.path.join(args.pasta, "*.jsonl"))):
        try:
            row = analyse_run(path)
        except Exception as error:
            print(f"Ignorado {path}: {error}")
            continue
        if not row or (row["run_id"] or 0) < args.desde:
            continue
        if args.ate is not None and (row["run_id"] or 0) > args.ate:
            continue
        rows.append(row)

    if not rows:
        print("Nenhuma corrida com métricas encontrada. Corre primeiro várias simulações (main.py ou campanha.py)")
        return

    # Corridas com números de cortes diferentes não se misturam na mesma média
    if len({r["n_blocked"] for r in rows}) > 1:
        for r in rows:
            r["config"] = f'{r["config"]} · {r["n_blocked"]} cortes'

    # Um tipo de mensagem que não aparece numa corrida conta como 0
    msg_keys = {k for r in rows for k in r if k.startswith("msg_")}
    for r in rows:
        for k in msg_keys:
            r.setdefault(k, 0)

    out_dir = os.path.join(args.pasta, "metricas")
    os.makedirs(out_dir, exist_ok=True)

    columns = []
    for r in rows:
        for k in r:
            if k not in columns:
                columns.append(k)
    with open(os.path.join(out_dir, "por_corrida.csv"), "w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=columns, delimiter=";")
        writer.writeheader()
        writer.writerows(rows)

    summary = aggregate(rows)
    with open(os.path.join(out_dir, "resumo.csv"), "w", newline="", encoding="utf-8") as f:
        writer = csv.writer(f, delimiter=";")
        configs = ordered(summary)
        writer.writerow(["metrica"] + [f"{c} media" for c in configs] +
                        [f"{c} desvio" for c in configs])
        keys = sorted({k for c in configs for k in summary[c] if k != "n"})
        for k in keys:
            vals = [summary[c].get(k) for c in configs]
            writer.writerow([k] + [v[0] if v else "" for v in vals] +
                            [v[1] if v else "" for v in vals])

    with open(os.path.join(out_dir, "resumo.md"), "w", encoding="utf-8") as f:
        f.write(markdown(summary, rows))

    charts = make_charts(summary, out_dir)

    print(f"{len(rows)} corridas analisadas: " +
          ", ".join(f"{c} ({summary[c]['n']})" for c in ordered(summary)))
    print(f"Resultados em {out_dir}/: por_corrida.csv, resumo.csv, resumo.md, "
          + ", ".join(charts))


if __name__ == "__main__":
    main()
