
# GAIA — Decentralized Humanitarian Logistics Multi-Agent System

**Introduction to Intelligent and Autonomous Systems (ISIA) · 2026/2027 · Project D**

GAIA is a decentralized multi-agent system developed with **SPADE** to simulate humanitarian logistics operations in a region affected by a disaster. The system coordinates the delivery of essential goods and the rescue of people while dealing with incomplete information, blocked roads, limited resources and changing environmental conditions.

The project has no central coordinator. Each agent makes decisions using the information available to it and coordinates with other agents through message exchange and negotiation.

## Table of contents

- [Objectives and problem description](#objectives-and-problem-description)
- [System requirements and capabilities](#system-requirements-and-capabilities)
- [Multi-agent architecture](#multi-agent-architecture)
- [Communication and coordination](#communication-and-coordination)
- [Scout decision-making: BDI and Borda voting](#scout-decision-making-bdi-and-borda-voting)
- [Environment and simulation scenarios](#environment-and-simulation-scenarios)
- [Experimental evaluation](#experimental-evaluation)
- [Project structure](#project-structure)
- [Requirements and installation](#requirements-and-installation)
- [Running a simulation](#running-a-simulation)
- [Visualizing simulation runs](#visualizing-simulation-runs)
- [Calculating metrics](#calculating-metrics)
- [Troubleshooting](#troubleshooting)
- [Academic context](#academic-context)

## Objectives and problem description

The system models a disaster-affected region in which distribution points request essential goods and assistance for people who need to be rescued. Some roads are blocked, and agents do not know all road conditions in advance: blocked roads must be discovered through exploration and shared information.

The main objective is to coordinate goods delivery and rescue operations efficiently in a decentralized environment. The simulation addresses:

- Distribution of food, medical supplies and shelter resources from warehouses to distribution points.
- Rescue requests created by distribution points and handled by ambulances.
- Transportation by road vehicles and aerial drones.
- Discovery and communication of road blockages and, in the dynamic scenario, road reopening.
- Allocation of tasks through agent negotiation rather than a central planning entity.
- Resource constraints, including vehicle fuel and drone battery, in the scenarios where they apply.

## System requirements and capabilities

The delivered implementation provides the following system capabilities:

1. **Decentralized operation:** agents operate autonomously and coordinate through messages; there is no central coordinator making all operational decisions.
2. **Service discovery:** agents register their services with a Directory Facilitator (DF) and search for the services they need before the simulation clock starts.
3. **Goods requests:** Distribution Points (DPs) generate requests for goods, and warehouses and transport agents participate in the allocation process.
4. **Stock management:** warehouses report available stock and reserve resources when a proposal is accepted.
5. **Goods transportation:** trucks and drones transport goods from warehouses to DPs. Transport proposals include the quantity that can be carried and an estimated arrival time (ETA).
6. **Rescue operations:** DPs generate rescue requests; ambulances submit proposals according to their availability and estimated arrival time.
7. **Hospital transport:** in scenarios 2 and 3, high-severity rescue cases are transported to the hospital.
8. **Partial fulfilment:** in scenarios 2 and 3, goods requests may be fulfilled in multiple deliveries when no single transport agent can carry the full quantity.
9. **Road awareness:** agents can discover blocked roads while moving or inspecting the environment and share relevant road information.
10. **Dynamic road network:** scenario 3 includes roads that become blocked and reopen during the simulation, with periodic Scout inspections.
11. **Resource constraints and incidents:** scenarios 2 and 3 include fuel and battery consumption; scenario 3 also includes transport accidents, cargo loss and temporary vehicle unavailability.
12. **Event recording and evaluation:** simulation events are recorded in JSONL files and can be processed to calculate performance metrics.

The simulation runs for **1500 simulated minutes** per run. Requests are generated until simulated minute **600**. Rescue deadlines are evaluated using the **120-minute** deadline described in the project presentation and analysis.

## Multi-agent architecture

The system contains six agent types, supported by common infrastructure:

| Agent | Main responsibilities |
|---|---|
| **Directory Facilitator (DF)** | Provides a yellow-pages service. Agents register their services and search for the agents they need before the simulation clock starts. |
| **Distribution Point (DP)** | Generates goods and rescue requests and coordinates their allocation through the Contract Net mechanism. |
| **Warehouse** | Manages available stock, responds to goods requests and reserves stock when its proposal is accepted. |
| **Transport** | Represents road trucks and aerial drones. Proposes transport capacity and ETA, moves goods and manages the relevant vehicle resources. |
| **Ambulance** | Responds to rescue requests, proposes an ETA when available and transports high-severity cases to the hospital in scenarios 2 and 3. |
| **Scout** | Performs road reconnaissance, maintains road-related beliefs, chooses roads to inspect and communicates discoveries to the other agents. Its decision logic uses SPADE-BDI and an AgentSpeak plan file. |

### Goods and rescue flows

**Goods:**

`Warehouse → Truck / Drone → Distribution Point`

**Rescue:**

`Distribution Point → Ambulance → Hospital (when required)`

**Road information:**

`Scout → Agents in the system`

## Communication and coordination

Agents communicate using **FIPA-ACL messages over XMPP**, supported by the local SPADE server. The message envelope includes ACL metadata such as:

- `performative`
- `protocol`
- `ontology`
- `conversation-id`
- `reply-with`

The implementation includes the following interaction mechanisms:

- **FIPA Contract Net** (`fipa-contract-net`) for allocating goods and rescue tasks.
- **FIPA Request** (`fipa-request`) for request-based interactions.
- **Borda voting** (`borda-voting`) for prioritizing roads for Scout inspection.
- **Inform** messages for communicating information such as discovered road conditions and task outcomes.

### Contract Net for goods requests

The goods allocation process follows these steps:

1. A DP issues a Call for Proposals (CFP) describing the requested quantity.
2. Warehouses respond with a proposal for the stock they can provide, or refuse if they cannot fulfil the request.
3. The DP selects one or more warehouses based on stock availability and the combination required to cover the request, considering the route distance described in the project design.
4. The DP requests transport proposals from trucks and drones.
5. Transport agents propose the quantity they can carry and an ETA. They may refuse when unavailable or when adding the task to their current route is not appropriate.
6. If an agent can transport the full quantity, the DP selects the proposal with the lowest ETA. If no agent can carry the full quantity, scenarios 2 and 3 allow selection of the agent that can carry the largest quantity, enabling partial deliveries.
7. The DP sends `accept-proposal` to the selected agent and `reject-proposal` to the others. The process concludes with delivery information or a failure notification.

### Contract Net for rescue requests

For rescue requests, available ambulances submit proposals with their estimated arrival time. The DP selects the ambulance with the lowest ETA and rejects the remaining proposals. An ambulance that is occupied does not submit an available proposal.

## Scout decision-making: BDI and Borda voting

The Scout uses a **Belief–Desire–Intention (BDI)** decision model through `spade-bdi`. Its AgentSpeak plan is stored in `agents/scout.asl`.

- **Beliefs:** information currently known by the Scout, including its battery level, the highest-priority road from voting, the next road to inspect and whether it has just recharged. In scenario 3, road changes are also reflected in its beliefs.
- **Desires:** prioritized objectives, such as inspecting the most-voted road, inspecting remaining roads, preserving battery, starting another inspection cycle in scenario 3 or finishing when inspection is complete.
- **Intentions:** the action selected from the current beliefs and applicable AgentSpeak plans, such as flying to inspect a road, travelling to the nearest warehouse to recharge or ending the inspection process.

The Python implementation updates relevant beliefs before each decision. When the Scout reaches a road, it observes the environment within a **5 km radius** and informs the agents about the information it discovers.

### Borda voting

Every **30 simulated minutes**, DPs, trucks and ambulances can rank up to three roads in the Scout's area that are relevant to their needs. The ranking assigns **3 points** to the first road, **2 points** to the second and **1 point** to the third. The road with the highest score becomes the Scout's priority belief for inspection.

## Environment and simulation scenarios

The environment, road network, blockages and simulation clock are managed by the world and map modules. The project includes fixed map options and a seeded random map generator.

The three scenarios are cumulative:

| Feature | Scenario 1 — Basic operation | Scenario 2 — Energy and hospital | Scenario 3 — Dynamic environment |
|---|---|---|---|
| Road network | Fixed | Fixed | Dynamic: roads can become blocked and reopen |
| Initial road blockages | 4 | 4 | Initial and dynamic changes |
| Fuel and battery consumption | Disabled (unlimited) | Enabled | Enabled |
| Recharging/refuelling | Not required | Takes 10 simulated minutes and contributes to ETA | Takes 10 simulated minutes and contributes to ETA |
| Rescue severity | Severity 1; assistance at the location | Severity 1 and 2; severity 2 cases go to hospital | As in scenario 2 |
| Partial goods deliveries | Not enabled | Enabled | Enabled |
| Scout inspections | Initial road reconnaissance | Initial road reconnaissance | Two Scouts perform periodic inspections |
| Accidents | Not included | Not included | Included; cargo can be lost and the vehicle remains stopped for 60 minutes |

### Scenario 1 — Basic operation

The first scenario evaluates basic coordination with fixed roads. Four roads are blocked from the beginning and remain unchanged. Fuel and battery are treated as unlimited, and rescue requests concern severity 1 cases that receive assistance at the location.

### Scenario 2 — Energy and hospital

The second scenario adds fuel consumption for trucks and ambulances and battery consumption for drones. Refuelling or recharging takes 10 simulated minutes and is included in ETA calculations. Severity 2 rescue cases are transported to the hospital. Goods requests can be completed through partial deliveries when necessary.

### Scenario 3 — Dynamic environment

The third scenario includes all scenario 2 features and adds a dynamic road network, two Scouts performing periodic inspections and transport accidents. An accident causes cargo loss and leaves the affected vehicle stopped for 60 simulated minutes.

### Reproducibility and simulation parameters

The simulation accepts command-line parameters to select the scenario, random seed, map type and number of initial blocked roads. Using the same seed reproduces the same generated map, requests and initial road blockages, according to the project README delivered with the code.

Scenario parameters are defined in `config.py`, in `SCENARIO_CONFIGS`.

## Experimental evaluation

The submitted analysis evaluates the system using **720 simulation runs**:

- 3 scenarios;
- 5 seeds (1–5), representing the map configurations;
- 48 repetitions for each scenario and seed;
- 240 runs per scenario.

The same five seeds are used across scenarios to support paired comparisons. Results are first averaged across the 48 repetitions for each seed; the reported summary then uses the mean and standard deviation across the five seeds. This avoids treating all repetitions of the same map as independent map observations.

The analysis considers, among other measures:

- Percentage of goods delivered and percentage delivered within the deadline.
- Rescue completion and rescue response within the deadline, separated by severity.
- Ambulance occupancy.
- Road blockage and reopening discovery, including the time until information is known by an agent.
- Accidents and lost goods in scenario 3.
- Number of messages exchanged between agents.

### Main results reported

The submitted analysis reports the following mean values across the five seeds:

| Metric | Scenario 1 | Scenario 2 | Scenario 3 |
|---|---:|---:|---:|
| Goods delivered | 100.0% | 100.0% | 92.8% |
| Goods delivered on time | 93.0% | 89.4% | 78.5% |
| Severity 1 rescues completed | 100.0% | 100.0% | 100.0% |
| Severity 1 rescues on time | 80.5% | 69.7% | 68.1% |
| Severity 2 rescues on time | — | 70.0% | 69.4% |
| Ambulance occupancy | 29.2% | 43.5% | 45.4% |
| Messages exchanged | 5,686 | 5,574 | 7,418 |

In scenario 3, the analysis reports an average of **7.1 accidents** and **56.3 units of goods lost per run**. The report also notes substantial variation between map seeds. Since the scenarios are cumulative, the observed differences cannot be attributed to one newly introduced feature in isolation.

For the full methodology, additional results, graphs and interpretation, consult `Trab1_Análise_ISIA_D.pdf`.

## Project structure

```text
Trabalho1_entrega/
├── agents/
│   ├── ambulance.py       # Ambulance agent
│   ├── df.py              # Directory Facilitator agent
│   ├── dp.py              # Distribution Point agent
│   ├── scout.py            # Scout agent
│   ├── scout.asl           # Scout AgentSpeak/BDI plans
│   ├── transport.py        # Truck and drone transport agent
│   └── warehouse.py       # Warehouse agent
├── support/
│   ├── base.py             # Shared agent functionality and ACL handling
│   ├── delivery_safety.py  # Delivery safety support
│   ├── movement.py         # Movement, road blocks and accidents
│   └── voting.py           # Borda voting
├── exemplos/
│   └── cenario3_seed3_rep27.jsonl  # Example simulation run
├── config.py               # Simulation and scenario parameters
├── eventlog.py             # JSONL event logging
├── main.py                 # Simulation entry point
├── maps.py                 # Fixed maps and random map generation
├── messages.py             # FIPA-ACL message types and validation
├── metricas.py             # Metrics and result summaries
├── requirements.txt        # Pinned Python dependencies
├── visualizador.html       # Interactive run visualizer
├── world.py                # World, roads, blockages and simulation clock
├── Trab1_ISIA_D.pdf        # Project presentation
└── Trab1_Análise_ISIA_D.pdf # Results analysis report
```

A `resultados/` directory is created when simulations are run. Each run produces a JSONL event log. The analysis campaign scripts and the complete campaign output were not included in the submitted delivery; the analysis report summarizes the 720-run experiment.

## Requirements and installation

### Software requirements

- **Python 3.10–3.13**. The delivered environment was tested with Python 3.13. The README supplied with the submission warns that SPADE 4.1.4 does not install with Python 3.14.1 or later.
- The Python packages and exact versions listed in `requirements.txt`.
- A local XMPP server provided through SPADE (`spade run`) for agent communication.
- A web browser to open `visualizador.html`.

### Installation

Run the following commands from the project directory.

**Windows (Python 3.13):**

```powershell
py -3.13 -m venv spade_venv
spade_venv\Scripts\activate
python -m pip install -r requirements.txt
```

If Python 3.13 is already the default Python installation, the environment can also be created with:

```powershell
python -m venv spade_venv
spade_venv\Scripts\activate
python -m pip install -r requirements.txt
```

**Linux / macOS:**

```bash
python3 -m venv spade_venv
source spade_venv/bin/activate
python -m pip install -r requirements.txt
```

## Running a simulation

Two terminals are required. Activate the virtual environment in both terminals and make sure both are in the project directory.

**Terminal 1 — start the local XMPP server:**

```bash
spade run
```

Leave this terminal running while the simulation is active.

**Terminal 2 — run the simulation:**

```bash
python main.py --cenario 3 --seed 4
```

### Command-line options

| Option | Description | Default |
|---|---|---|
| `--cenario N` | Selects scenario 1, 2 or 3 | `1` |
| `--seed S` | Sets the random seed | `1` |
| `--map NAME` | Selects `aleatorio`, `ilha`, `anel` or `duas_zonas` | `aleatorio` |
| `--n-blocked K` | Number of roads blocked at the beginning | `4` |

A run lasts 1500 simulated minutes (approximately 75 seconds of real simulation time, plus agent startup). Output is written to:

- `resultados/<run-number>.jsonl` — event and message log for the run.
- `execucao_completa.txt` — terminal output from the execution.

## Visualizing simulation runs

Open `visualizador.html` directly in a web browser; no web server is required. Select **“Abrir corrida...”** and choose a JSONL file from `resultados/`.

To inspect the included example without running a simulation, open:

`exemplos/cenario3_seed3_rep27.jsonl`

The visualizer displays the map, vehicles, blocked roads, FIPA messages, Scout BDI decisions and voting results, with a timeline control to navigate through the run.

## Calculating metrics

After one or more simulations have generated JSONL files, run:

```bash
python metricas.py
```

The script reads the files in `resultados/` and generates tables and SVG graphs under `resultados/metricas/`, including:

- `por_corrida.csv`
- `resumo.csv`
- `resumo.md`
- SVG charts

The metrics script processes the runs available in the results directory. The 720-run campaign described in the analysis report was executed using campaign scripts that are not part of the submitted delivery.

## Troubleshooting

- **`ModuleNotFoundError: No module named 'agentspeak'`**: activate the project virtual environment and install dependencies with `python -m pip install -r requirements.txt`.
- **Repeated messages such as “sem resposta do servidor em 5 s” or very slow startup**: stop the local server with `Ctrl+C`, remove the local `server.db`, `server.db-shm` and `server.db-wal` files from the project directory if present, and start `spade run` again.
- **Connection errors when starting `main.py`**: check that `spade run` is active in the other terminal and that the virtual environment is activated in both terminals.
- **Windows blocks package files during installation**: stop the running `spade run` process before installing or reinstalling dependencies.

## Academic context

Developed for **CC3042 — Introduction to Intelligent and Autonomous Systems**, FCUP, academic year **2026/2027**, as **Project D**.

**Authors:**

- Guilherme Rodrigues
- Lara Dinis
- Miguel Ribeiro

For further detail, see the project presentation (`Trab1_ISIA_D.pdf`) and the results analysis (`Trab1_Análise_ISIA_D.pdf`).
