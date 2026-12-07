"""
Interfaz de línea de comandos (CLI) interactiva del Motor Unificado de Flujos de Trabajo.

Replica el ciclo de vida en 3 fases delegando estrictamente en `WorkflowEngine`
(cero SQL y cero parseo directo en la capa de presentación):
  1. Base de Conocimiento — Cargar, validar, verificar Soundness/SCT/CPM y certificar en MySQL.
  2. Gestión de Órdenes   — Instanciar una nueva orden o reanudar una orden persistida.
  3. Ejecución y Diagnóstico — Disparo paso a paso, lotes, historial delta y `PetriDiagnostics`.

Ejecución:
    python unified_engine/interfaces/cli.py
"""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
import re
import sys

PACKAGE_DIR = Path(__file__).resolve().parent.parent
ROOT_DIR = PACKAGE_DIR.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from unified_engine import (
    OrderStatus,
    PetriNet,
    SoundnessError,
    SupervisorAdmissibilityError,
    ValidationError,
    WorkflowDomainError,
    WorkflowEngine,
    init_db,
)

SPECS_DIR = PACKAGE_DIR / "specs"


def _list_specs() -> list[Path]:
    """Descubre archivos YAML disponibles en `unified_engine/specs/` y raíz."""
    paths: list[Path] = []
    if SPECS_DIR.is_dir():
        paths.extend(sorted(SPECS_DIR.glob("*.yaml")))
    excluded = {"docker-compose.yml", "docker-compose.yaml"}
    for p in sorted(ROOT_DIR.glob("*.yaml")):
        if p.name.lower() not in excluded:
            paths.append(p)
    return paths


def step_1_knowledge_base(engine: WorkflowEngine) -> None:
    """Fase 1 CLI: selecciona un YAML y ejecuta la aduana Deploy-Time (`register_knowledge`)."""
    print("\n" + "=" * 68)
    print(" PHASE 1: KNOWLEDGE BASE — LOAD, VALIDATE & CERTIFY YAML")
    print("=" * 68)
    specs = _list_specs()
    for idx, p in enumerate(specs, start=1):
        print(f"  [{idx}] {p.relative_to(ROOT_DIR)}")
    print("  [0] Enter custom YAML file path")

    choice = input("\nSelect spec number or enter path: ").strip()
    if not choice:
        return
    if choice.isdigit():
        num = int(choice)
        if num == 0:
            yaml_path = Path(input("YAML file path: ").strip())
        elif 1 <= num <= len(specs):
            yaml_path = specs[num - 1]
        else:
            print("[!] Invalid selection.")
            return
    else:
        yaml_path = Path(choice)

    try:
        report = engine.register_knowledge(yaml_path)
    except ValidationError as err:
        print(f"\n[FAIL - {err.level} VALIDATION] Model NOT saved to MySQL:\n{err}")
        return
    except SupervisorAdmissibilityError as err:
        print(f"\n[FAIL - RAMADGE-WONHAM SCT] Model NOT saved to MySQL:\n  {err}")
        return
    except SoundnessError as err:
        print(f"\n[FAIL - DEPLOY-TIME SOUNDNESS GATE] Model NOT saved to MySQL:\n{err}")
        return
    except Exception as exc:
        print(f"\n[ERROR] {exc}")
        return

    print(f"\n[PASS] Certified '{report['name']}' ({report['formalism_type']}) -> process_id={report['process_id']}")
    if report["soundness"] is not None:
        s = report["soundness"]
        cp = report["critical_path"]
        print(f"  Soundness      : SOUND | 1-Safe: {s['is_safe']} | States |R(M0)|: {s['reachable_states']}")
        print(f"  Dead Trans (L0): {len(s['dead_transitions'])} | Deadlocks: {len(s['deadlocks'])} | Livelocks: {len(s['livelocks'])}")
        print(f"  P-Invariants   : {s['p_invariants']}")
        print(f"  Critical Path  : {' -> '.join(cp['critical_transitions'])}")
        print(f"  Nominal Lead   : {cp['lead_time']:.1f} min")
    for w in report.get("warnings", []):
        print(f"  [WARNING] {w}")


def step_2_order_management(engine: WorkflowEngine) -> int | None:
    """Fase 2 CLI: crea una orden desde un modelo certificado en MySQL o reanuda una existente."""
    print("\n" + "=" * 68)
    print(" PHASE 2: ORDER MANAGEMENT — SPAWN OR RESUME ORDER")
    print("=" * 68)
    print("  [1] Spawn new Order from certified MySQL model")
    print("  [2] Resume existing Order from MySQL")
    sub = input("Select [1/2]: ").strip()

    if sub == "1":
        defs = engine.list_process_definitions()
        if not defs:
            print("[!] No certified models in MySQL. Run Phase 1 first.")
            return None
        for d in defs:
            lt = f" | Lead: {d['nominal_lead_time']:.1f}m" if d["nominal_lead_time"] is not None else ""
            print(f"  #{d['id']} | {d['name']} ({d['formalism_type']}) v{d['version']}{lt}")
        raw_pid = input("\nEnter process_id to spawn: ").strip()
        if not raw_pid.isdigit():
            print("[!] Invalid process_id.")
            return None
        raw_parent = input("Optional parent_order_id (Enter for None): ").strip()
        parent_id = int(raw_parent) if raw_parent.isdigit() else None
        order = engine.create_order(int(raw_pid), parent_order_id=parent_id)
        print(f"[*] Spawned Order #{order.id} | Initial config: {order.current_config}")
        return int(order.id)

    if sub == "2":
        orders = engine.list_orders(limit=30)
        if not orders:
            print("[!] No persisted orders in MySQL.")
            return None
        for o in orders:
            p_tag = f" (Parent #{o['parent_order_id']})" if o["parent_order_id"] else ""
            print(
                f"  #{o['id']}{p_tag} | {o['process_name']} ({o['formalism_type']}) "
                f"[{o['status']}] | Config: {o['current_config']}"
            )
        raw_oid = input("\nEnter order_id to resume: ").strip()
        if not raw_oid.isdigit():
            print("[!] Invalid order_id.")
            return None
        return int(raw_oid)

    return None


def step_3_evolve_and_diagnose(engine: WorkflowEngine, order_id: int) -> None:
    """Fase 3 CLI: bucle interactivo de disparo, lotes, auditoría delta y diagnóstico causal."""
    while True:
        order = engine.load_order(order_id)
        model = engine.load_process_definition(int(order.process_model_id))
        enabled = (
            model.get_enabled_actions(order.current_config)
            if order.status == OrderStatus.ACTIVE
            else []
        )

        print("\n" + "-" * 68)
        print(f" [ORDER #{order.id}] {model.name} ({model.model_type}) | Status: {order.status}")
        if isinstance(model, PetriNet):
            print(f" [ACTIVE MARKING] : {order.current_config}")
        else:
            print(f" [CONFIG]         : {order.current_config}")
        print(f" [ENABLED]        : {', '.join(enabled) if enabled else 'None'}")
        print(" [COMMANDS]       : <trigger> | batch <t1,t2,...> | history | diag | close | back")
        print("-" * 68)

        cmd = input(" action --> ").strip()
        if not cmd:
            continue
        low = cmd.lower()
        if low in ("back", "exit", "quit"):
            break

        if low == "history":
            print(f"\n[*] Delta-Only History for Order #{order.id}:")
            if not order.history:
                print("    (empty)")
            for idx, h in enumerate(order.history, start=1):
                handoff = f" | {h.sender} -> {h.receiver}" if (h.sender or h.receiver) else ""
                print(f"    {idx}. [{h.timestamp.isoformat(timespec='seconds')}] {h.symbol} | delta={h.delta}{handoff}")
            continue

        if low == "diag":
            d_bundle = engine.diagnose_order(order_id, current_time=datetime.now(timezone.utc))
            print(f"\n[*] Diagnostics for Order #{order.id}:")
            if isinstance(model, PetriNet):
                cp = d_bundle["critical_path"]
                dg = d_bundle["diagnostics"]
                print(f"    CPM Nominal Lead Time : {cp['lead_time']:.1f} min ({' -> '.join(cp['critical_transitions'])})")
                print(f"    Real Elapsed Time     : {dg['total_elapsed_seconds']:.2f} s")
                print(f"    Primary Root Cause    : {dg['primary_cause']}")
                print(f"    Bottleneck Transition : {dg['bottleneck_transition'] or 'None'}")
                for f in dg["findings"]:
                    print(f"      - [{f['root_cause']}] {f['detail']}")
                for w in dg["active_watchdog_alerts"]:
                    print(f"      - [WATCHDOG] Place '{w['place_id']}': {w['elapsed_seconds']}s > {w['threshold_seconds']}s")
            else:
                print(f"    Steps: {d_bundle['total_steps']} | Elapsed: {d_bundle['total_elapsed_seconds']:.2f} s")
            continue

        if low == "close":
            closed = engine.close_order(order_id)
            print("    [*] Order closed." if closed else "    [!] Order not closed (not accepted or already closed).")
            continue

        if low.startswith("batch "):
            raw_seq = cmd[6:].strip()
            events = [tok.strip() for tok in re.split(r"->|[,;]+", raw_seq) if tok.strip()]
            rep = engine.run_batch_pattern(order_id, events)
            print(
                f"    [BATCH] Completed {rep['completed_steps']}/{rep['total_requested']} | "
                f"Status: {rep['status']} | Accepted: {rep['is_accepted']}"
            )
            if rep["error"]:
                print(f"    [BLOCKED at step {rep['failed_step']}] {rep['error']}")
            continue

        try:
            step = engine.evolve_order(order_id, cmd)
            print(f"    [FIRED]  {step['fired_symbol']} (trigger: {step['trigger']})")
            print(f"    [DELTA]  {step['delta']}")
            print(f"    [CONFIG] {step['current_config']} | Status: {step['status']}")
            if step["spawned_child_order_id"]:
                print(f"    [CHAIN]  Spawned linked Child Order #{step['spawned_child_order_id']}")
        except WorkflowDomainError as err:
            print(f"    [BLOCKED] {err}")


def main() -> None:
    """Punto de entrada principal de la CLI: inicializa esquema MySQL y lanza el menú de 3 fases."""
    print("[*] Initializing Unified Formal Workflow Engine (MySQL)...")
    try:
        init_db()
    except Exception as exc:
        print(f"[!] Database connection failed: {exc}")
        return

    engine = WorkflowEngine()
    active_order_id: int | None = None

    try:
        while True:
            print("\n" + "=" * 68)
            print(" UNIFIED FORMAL WORKFLOW ENGINE — 3-STEP LIFECYCLE MENU")
            print("=" * 68)
            print("  [1] Knowledge Base   : Load, Validate & Verify YAML -> MySQL")
            print("  [2] Order Management : Spawn New Order or Resume Existing Order")
            active_tag = f" (Current: #{active_order_id})" if active_order_id else ""
            print(f"  [3] Live Execution   : Evolve & Diagnose Active Order{active_tag}")
            print("  [0] Exit")

            sel = input("\nSelect option [0-3]: ").strip()
            if sel == "0":
                break
            if sel == "1":
                step_1_knowledge_base(engine)
            elif sel == "2":
                chosen = step_2_order_management(engine)
                if chosen is not None:
                    active_order_id = chosen
            elif sel == "3":
                if active_order_id is None:
                    print("[!] No active order selected. Spawn or resume one in option [2] first.")
                else:
                    step_3_evolve_and_diagnose(engine, active_order_id)
            else:
                print("[!] Unknown option.")
    except KeyboardInterrupt:
        print("\n[*] Interrupted by user.")
    finally:
        print("[*] Unified Formal Workflow Engine shut down cleanly.")


if __name__ == "__main__":
    main()
