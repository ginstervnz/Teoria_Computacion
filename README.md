# Unified Formal Workflow Engine (`unified_engine`)

[🇪🇸 Español](#español) | [🇬🇧 English](#english)

---

## Español

Motor de flujos de trabajo modular, *stateless* y orientado a objetos desarrollado para la materia **Teoría de la Computación ULA**. Soporta **Autómatas Finitos Deterministas Chomsky Tipo 3 — DFA**, **Autómatas de Pila (Tipo 2 — PDA)**, **Redes de Petri** y **Control Supervisor de Ramadge-Wonham (SCT)** con verificación formal previa al despliegue, persistencia relacional dispersa en MySQL y diagnóstico operativo.

### Arquitectura

El sistema separa estrictamente las responsabilidades en cinco paquetes, aislando todo el SQL dentro de `WorkflowRepository` `mysql-connector-python` puro, sin ORM y manteniendo las clases de dominio en Python puro:

```mermaid
flowchart LR
    UI["interfaces/<br/>ui.py · cli.py"] --> ENG["engine/<br/>workflow_engine.py"]
    ENG --> AN["analysis/<br/>parser · validator<br/>soundness · diagnostics"]
    ENG --> DOM["domain/<br/>models · supervisor · order"]
    ENG --> PERS["persistence/<br/>database · repository"]
    PERS --> DB[("MySQL 8.0<br/>8 Tablas Normalizadas")]
```

### Ciclo de Vida 
1. **Fase 1 — Base de Conocimiento:** Parsea especificaciones YAML sin *hardcoding*, ejecuta validación en dos niveles sintáctica y ontológica, sintetiza monitores SCT (GMEC), verifica **Soundness** de van der Aalst y calcula el **Lead Time Nominal (CPM)**. Los modelos inválidos, *unsound* o no admisibles son rechazados antes de tocar MySQL.
2. **Fase 2 — Gestión de Órdenes:** Crea nuevas instancias `Order` directamente desde definiciones ya certificadas en MySQL sin volver a leer el YAML o retoma órdenes activas/cerradas, soportando encadenamiento padre-hijo (`parent_order_id`).
3. **Fase 3 — Ejecución en Vivo y Diagnóstico:** Dispara transiciones mediante la ecuación de estado dispersa, persiste únicamente el marcado activo (`> 0`) y deltas incrementales (`order_history_deltas`), y calcula *Watchdogs* + diagnóstico causal de cuellos de botella (`PetriDiagnostics`).

### Inicio Rápido (Docker — Recomendado)

**Prerrequisito:** Tener [Docker Desktop](https://www.docker.com/products/docker-desktop/) en ejecución.

* **Opción A (Windows en 1 clic):** Haz doble clic en `start_engine.bat`.
* **Opción B (Terminal — Windows / Linux / macOS):**
  ```bash
  docker compose up --build
  ```
Abre **http://localhost:8501** en tu navegador.

Para detener los contenedores:
```bash
docker compose down
```
Para reiniciar la base de datos desde cero:
```bash
docker compose down -v
```

### Ejecución Local y CLI

Si deseas correrlo fuera de Docker (requiere MySQL en el puerto `3307` y Graphviz instalado):
```bash
pip install -r requirements.txt
streamlit run unified_engine/interfaces/ui.py
```
CLI interactiva (dentro del contenedor activo):
```bash
docker exec -it workflow_ui python unified_engine/interfaces/cli.py
```

### Especificaciones Incluidas (`unified_engine/specs/`)

| Archivo | Formalismo | Propósito |
| :--- | :--- | :--- |
| `dfa_credito.yaml` | DFA (Tipo 3) | Flujo secuencial simple de aprobación de crédito. |
| `pda_mecanizado.yaml` | PDA (Tipo 2) | Subprocesos anidados validados mediante pila LIFO ($\Gamma$). |
| `adquisicion_producto_completo.yaml` | `SCT_PETRI` | Flujo empresarial completo (Ventas, Almacenes, Producción, Compras, Proveedor) con concurrencia, recursos compartidos y monitor GMEC. |
| `produccion.yaml` | `PETRI` | Subproceso modular de producción para órdenes encadenadas. |
| `compras.yaml` | `PETRI` | Subproceso modular de compras para órdenes encadenadas. |

---

## English

A modular, stateless, object-oriented workflow engine built for **Theory of Computation (ULA)** supporting **Chomsky Type 3 (DFA)**, **Type 2 (PDA)**, **Petri Nets**, and **Ramadge-Wonham Supervisory Control Theory (SCT)** with deploy-time formal verification, sparse relational persistence in MySQL, and operational diagnostics.

### Architecture

The system enforces strict separation of concerns across five packages, isolating all SQL inside `WorkflowRepository` (pure `mysql-connector-python`, no ORM) and keeping domain models pure Python:

```mermaid
flowchart LR
    UI["interfaces/<br/>ui.py · cli.py"] --> ENG["engine/<br/>workflow_engine.py"]
    ENG --> AN["analysis/<br/>parser · validator<br/>soundness · diagnostics"]
    ENG --> DOM["domain/<br/>models · supervisor · order"]
    ENG --> PERS["persistence/<br/>database · repository"]
    PERS --> DB[("MySQL 8.0<br/>8 Normalized Tables")]
```

### Three-Phase Lifecycle
1. **Phase 1 — Knowledge Base (Deploy-Time Gate):** Parses YAML specs without hardcoding, runs Two-Level Validation, synthesizes SCT GMEC monitors, verifies van der Aalst **Soundness** (BFS over $R(M_0)$), and computes **CPM Nominal Lead Time**. Unsound or inadmissible models are rejected before touching MySQL.
2. **Phase 2 — Order Management:** Spawns new `Order` instances directly from certified MySQL definitions (no YAML re-parsing or BFS re-execution) or resumes active/closed orders, including parent-child process chaining (`parent_order_id`).
3. **Phase 3 — Live Execution & Diagnostics:** Fires transitions via sparse state equation ($M_{k+1} = M_k + C \cdot u_k$), persists only active markings (`> 0`) and incremental deltas (`order_history_deltas`), and computes Watchdogs + causal bottleneck diagnostics (`PetriDiagnostics`).

### Quick Start (Docker — Recommended)

**Prerequisites:** [Docker Desktop](https://www.docker.com/products/docker-desktop/) running.

* **Option A (Windows One-Click):** Double-click `start_engine.bat`.
* **Option B (Terminal — Windows / Linux / macOS):**
  ```bash
  docker compose up --build
  ```
Open **http://localhost:8501** in your browser.

To stop containers:
```bash
docker compose down
```
To reset the database cleanly:
```bash
docker compose down -v
```

### Local Execution & CLI

If running outside Docker (requires MySQL on port `3307` and Graphviz installed):
```bash
pip install -r requirements.txt
streamlit run unified_engine/interfaces/ui.py
```
Interactive CLI (inside the running container):
```bash
docker exec -it workflow_ui python unified_engine/interfaces/cli.py
```

### Included Specifications (`unified_engine/specs/`)

| File | Formalism | Purpose |
| :--- | :--- | :--- |
| `dfa_credito.yaml` | DFA (Type 3) | Sequential credit approval flow. |
| `pda_mecanizado.yaml` | PDA (Type 2) | Nested sub-processes validated via LIFO stack ($\Gamma$). |
| `adquisicion_producto_completo.yaml` | `SCT_PETRI` | Full enterprise flow (Sales, Warehouses, Production, Purchasing, Supplier) with concurrency, shared resources, and GMEC monitor. |
| `produccion.yaml` | `PETRI` | Modular production subprocess for chained orders. |
| `compras.yaml` | `PETRI` | Modular purchasing subprocess for chained orders. |