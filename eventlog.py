"""Registo de eventos de uma simulação.

Cada corrida escreve um ficheiro .jsonl com um evento por linha; é a partir
dele que o metricas.py calcula todas as métricas.
"""
import json
import os

from config import EVENTS_DIR


class EventLog:
    """Registo de tudo o que acontece numa simulação, com o minuto simulado.

    Attributes:
        run_id (int): Identificador da corrida; dá o nome ao ficheiro .jsonl.
        events (list[dict]): Eventos registados, pela ordem em que aconteceram.
    """

    def __init__(self, run_id):
        """Cria um registo vazio para a corrida indicada.

        Args:
            run_id (int): Identificador da corrida.
        """
        self.run_id = run_id
        self.events = []

    def add(self, sim_time, agent, event, **data):
        """Acrescenta um evento ao registo.

        Args:
            sim_time (float): Minuto simulado em que o evento aconteceu.
            agent (str): Agente que gerou o evento (ou "world").
            event (str): Nome do evento.
            **data (dict): Campos extra do evento; têm de ser convertíveis para JSON.
        """
        # Cópia dos dados neste instante (dicionários e listas podem mudar depois)
        data = json.loads(json.dumps(data, ensure_ascii=False, default=str))
        self.events.append({"t": round(sim_time, 2), "agent": agent, "event": event, **data})

    def count(self, event):
        """Conta os eventos com um dado nome.

        Args:
            event (str): Nome do evento a contar.

        Returns:
            int: Número de eventos registados com esse nome.
        """
        return sum(1 for e in self.events if e["event"] == event)

    def save(self):
        """Grava os eventos em EVENTS_DIR/<run_id>.jsonl, um por linha.

        Returns:
            str: Caminho do ficheiro gravado.
        """
        os.makedirs(EVENTS_DIR, exist_ok=True)
        path = os.path.join(EVENTS_DIR, f"{self.run_id}.jsonl")
        with open(path, "w", encoding="utf-8") as f:
            for e in self.events:
                f.write(json.dumps(e, ensure_ascii=False, default=str) + "\n")
        return path