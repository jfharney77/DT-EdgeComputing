# Architecture Diagrams

Diagrams are written in **Mermaid**, which renders automatically on GitHub/GitLab
and in most Markdown viewers (VS Code with the Mermaid extension, Obsidian, etc.).

---

## 1. System topology (tiers & devices)

```mermaid
flowchart TB
    subgraph CLOUD["☁️ Central Tier — Plant Server"]
        CENTRAL["<b>central-01</b><br/>Large LLM (Llama 3.1 8B / Qwen2.5 14B)<br/>cross-machine correlation<br/>root-cause analysis<br/>work orders + threshold push"]
    end

    subgraph EDGE["🏭 Edge Tier — On the Line"]
        E1["<b>edge-01</b><br/>Small LM (Llama 3.2 3B)<br/>local triage of CNC mill"]
        E2["<b>edge-02</b><br/>Small LM (Llama 3.2 3B)<br/>local triage of pump"]
    end

    subgraph PHYS["⚙️ Physical Process (simulated)"]
        M1["CNC Milling Machine<br/>vibration · motor_temp<br/>spindle_load · acoustic"]
        M2["Hydraulic Pump<br/>inlet/outlet pressure<br/>oil_temp · flow_rate"]
    end

    M1 -- "telemetry 1 Hz" --> E1
    M2 -- "telemetry 1 Hz" --> E2

    E1 -- "escalation (low-confidence/high-severity)" --> CENTRAL
    E2 -- "escalation" --> CENTRAL
    CENTRAL -- "control: thresholds + instructions" --> E1
    CENTRAL -- "control" --> E2
    E1 <-. "peer alert" .-> E2

    classDef cloud fill:#1f3a5f,stroke:#4a90d9,color:#fff
    classDef edge fill:#1f5f3a,stroke:#4ad98c,color:#fff
    classDef phys fill:#5f4a1f,stroke:#d9a94a,color:#fff
    class CENTRAL cloud
    class E1,E2 edge
    class M1,M2 phys
```

---

## 2. Message flow over the MQTT bus

```mermaid
flowchart LR
    SIM1["mill simulator"] -->|"factory/cnc_mill/telemetry"| BROKER(("MQTT Broker<br/>Mosquitto"))
    SIM2["pump simulator"] -->|"factory/pump/telemetry"| BROKER

    BROKER --> E1["edge-01"]
    BROKER --> E2["edge-02"]
    E1 -->|"factory/escalation"| BROKER
    E2 -->|"factory/escalation"| BROKER
    E1 -->|"factory/peer/alert"| BROKER
    BROKER --> CENTRAL["central-01"]
    CENTRAL -->|"factory/control/edge-01"| BROKER
    BROKER --> DASH["dashboard +<br/>state mirror"]

    classDef node fill:#222,stroke:#888,color:#fff
    class SIM1,SIM2,E1,E2,CENTRAL,DASH node
```

---

## 3. End-to-end sequence (the demo storyline)

```mermaid
sequenceDiagram
    participant Sim as Mill Simulator
    participant E1 as edge-01 (SLM)
    participant E2 as edge-02 (SLM)
    participant C as central-01 (LLM)
    participant D as Dashboard

    Note over Sim: operator injects bearing_wear fault
    loop every 1s
        Sim->>E1: telemetry (vibration rising)
    end
    E1->>E1: SLM triage → WATCH
    E1->>D: status update
    E1->>E1: SLM triage → ANOMALY (low confidence)
    E1->>C: escalation + telemetry snapshot
    E1-->>E2: peer alert ("watch shared coolant loop")
    E2->>E2: raise sensitivity (cooldown window)
    C->>C: LLM root-cause analysis
    C->>E1: control (new threshold + work order)
    C->>D: diagnosis
    E1->>E1: apply pushed threshold
    D->>D: render full chain + time-to-detect
```

---

## 4. Edge triage decision logic

```mermaid
flowchart TD
    START["new telemetry sample"] --> WIN["update rolling window<br/>+ compute trends"]
    WIN --> TICK{triage tick?}
    TICK -- no --> START
    TICK -- yes --> SLM["run SLM → JSON verdict"]
    SLM --> STATE{state?}
    STATE -- NORMAL --> HB["heartbeat only"] --> START
    STATE -- WATCH --> LOG["log + update twin state"] --> START
    STATE -- ANOMALY --> CONF{confidence high<br/>& known remedy?}
    CONF -- yes --> LOCAL["act locally + log"] --> PEER
    CONF -- no --> ESC["escalate to central"] --> PEER
    PEER["broadcast peer alert"] --> START
```

> A static ASCII version of diagram (1) also lives in `specs/00-architecture-overview.md`.
