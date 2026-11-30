
# GAIA — Humanitarian Logistics Multi-Agent System

This project explores the development of a **Decentralized Multi-Agent System** for humanitarian logistics simulation, using the SPADE framework and intelligent autonomous agents.

The main goal is to simulate the coordination of goods distribution and rescue operations in a disaster-affected region, where roads may be blocked, resources are limited and environmental conditions can change dynamically.

## Project Overview

The project focuses on decentralized decision-making and cooperation between autonomous agents to manage humanitarian logistics operations.

The system simulates a disaster-affected environment in which distribution points request essential goods and rescue assistance. Different agents collaborate to allocate resources, negotiate transportation tasks, discover road conditions and coordinate deliveries.

The system uses agent communication and coordination protocols to support autonomous decision-making without relying on a central coordinator.

## Methodology

**Multi-Agent Architecture:** Development of six types of agents with different responsibilities: Directory Facilitator (DF), Distribution Point (DP), Warehouse, Transport, Ambulance and Scout.

**Agent Communication:** Implementation of inter-agent communication using FIPA-ACL messages over XMPP, supported by the SPADE framework.

**Task Allocation:** Application of the Contract Net Protocol to negotiate and allocate goods transportation and rescue requests between agents.

**BDI Architecture:** Implementation of a Belief-Desire-Intention model for the Scout agent, using SPADE-BDI and AgentSpeak plans to support autonomous decision-making.

**Road Inspection:** Implementation of a Borda voting mechanism, allowing Distribution Points, trucks and ambulances to prioritize roads for Scout inspection.

**Resource Management:** Management of warehouse stock, vehicle fuel, drone battery, transportation capacity and delivery deadlines.

**Event Logging:** Recording of simulation events and agent messages in JSONL files for subsequent analysis and visualization.

## Multi-Agent System

The system consists of six main agent types:

- **Directory Facilitator (DF):** Provides a yellow-pages service, allowing agents to register and discover other agents according to their services.
- **Distribution Point (DP):** Generates goods and rescue requests and coordinates task allocation through the Contract Net Protocol.
- **Warehouse:** Manages available stock and responds to goods requests.
- **Transport:** Represents trucks and drones responsible for transporting goods from warehouses to distribution points.
- **Ambulance:** Responds to rescue requests and transports severe cases to the hospital when required.
- **Scout:** Performs road reconnaissance, updates road information and prioritizes inspections using BDI decision-making and Borda voting.

## Simulation Scenarios

Three scenarios with increasing levels of complexity are implemented:

**Scenario 1 — Basic Operation:** Static road network with predefined blocked roads. Vehicles have unlimited fuel and battery, and rescue operations concern severity 1 cases.

**Scenario 2 — Energy and Hospital:** Introduces fuel consumption for trucks and ambulances, battery consumption for drones, partial goods deliveries and hospital transportation for severity 2 rescue cases.

**Scenario 3 — Dynamic Environment:** Introduces dynamically blocked and reopened roads, two Scouts performing periodic inspections and transportation accidents, including cargo loss and temporary vehicle unavailability.

## Experimental Evaluation

The system was evaluated through **720 simulation runs**, distributed across three scenarios, five random seeds and 48 repetitions per seed and scenario.

The evaluation considers:

- Percentage of goods delivered and delivered within deadlines.
- Rescue completion and response times.
- Ambulance utilization.
- Road blockage discovery and information updates.
- Transportation accidents and cargo losses.
- Number of messages exchanged between agents.

The results show that increasing environmental complexity affects delivery performance and communication costs, particularly in the dynamic scenario.

Further details and experimental results are available in the project analysis report.

## Technologies & Tools

- Python 3.13
- SPADE 4.1.4
- SPADE-BDI
- AgentSpeak
- FIPA-ACL
- XMPP
- Contract Net Protocol
- Borda Voting
- JSONL
- HTML / JavaScript

## Project Structure

- `main.py` — Main simulation entry point.
- `config.py` — Simulation parameters and scenario configurations.
- `world.py` — Environment, road network and simulation clock.
- `maps.py` — Fixed maps and random map generation.
- `messages.py` — FIPA-ACL message definitions and validation.
- `eventlog.py` — Simulation event logging.
- `metricas.py` — Performance metrics and result analysis.
- `agents/` — Implementation of the six agent types and Scout AgentSpeak plans.
- `support/` — Shared agent functionality, movement, delivery safety and voting mechanisms.
- `visualizador.html` — Interactive simulation visualizer.
- `exemplos/` — Example simulation run.

## Installation

Python 3.10–3.13 is required. The project was tested with Python 3.13.

Create and activate a virtual environment:

**Windows:**

```bash
py -3.13 -m venv spade_venv
spade_venv\Scripts\activate
```

**Linux / macOS:**

```bash
python3 -m venv spade_venv
source spade_venv/bin/activate
```

Install the required dependencies:

```bash
python -m pip install -r requirements.txt
```

## Running the Simulation

The simulation requires a local XMPP server.

**1. Start the SPADE server**

Open a terminal, activate the virtual environment and run:

```bash
spade run
```

Keep this terminal running.

**2. Start a simulation**

Open a second terminal, activate the same virtual environment and execute:

```bash
python main.py
```

This runs Scenario 1 with the default configuration.

To select a specific scenario and random seed:

```bash
python main.py --cenario 3 --seed 4
```

Additional configuration options:

```bash
python main.py --cenario 2 --seed 3 --map ilha --n-blocked 4
```

Available parameters:

- `--cenario`: Selects the scenario (1, 2 or 3).
- `--seed`: Sets the random seed.
- `--map`: Selects the map (`aleatorio`, `ilha`, `anel` or `duas_zonas`).
- `--n-blocked`: Defines the number of initially blocked roads.

Each simulation runs for 1500 simulated minutes and generates a JSONL event log in the `resultados/` directory, as well as an execution log named `execucao_completa.txt`.

## Results Analysis

After executing one or more simulations, the generated event logs can be processed using:

```bash
python metricas.py
```

The script generates performance tables and SVG graphs in:

```text
resultados/metricas/
```

The generated files include:

- `por_corrida.csv` — Metrics for each simulation run.
- `resumo.csv` — Aggregated performance results.
- `resumo.md` — Markdown summary.
- SVG files — Graphical representation of simulation metrics.

## Simulation Visualization

The project includes an interactive HTML visualizer that allows users to explore simulation runs.

Open `visualizador.html` in a web browser, select **"Abrir corrida..."** and load a JSONL file from the `resultados/` directory.

An example simulation is available at:

```text
exemplos/cenario3_seed3_rep27.jsonl
```

The visualizer displays the environment, vehicles, blocked roads, agent messages, Scout BDI decisions and Borda voting results throughout the simulation.

## Academic Context

Developed as part of **CC3042 — Introduction to Intelligent and Autonomous Systems**, Faculty of Sciences, University of Porto (FCUP).

**Academic Year:** 2026/2027

**Project:** 1 — Topic D
