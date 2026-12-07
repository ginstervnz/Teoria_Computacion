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
import importlib.util
from pathlib import Path
import re
import sys

PACKAGE_DIR = Path(__file__).resolve().parent.parent
ROOT_DIR = PACKAGE_DIR.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

if PACKAGE_DIR.name != "unified_engine" and "unified_engine" not in sys.modules:
    _pkg_spec = importlib.util.spec_from_file_location(
        "unified_engine",
        PACKAGE_DIR / "__init__.py",
        submodule_search_locations=[str(PACKAGE_DIR)],
    )
    if _pkg_spec and _pkg_spec.loader:
        _pkg_mod = importlib.util.module_from_spec(_pkg_spec)
        sys.modules["unified_engine"] = _pkg_mod
        _pkg_spec.loader.exec_module(_pkg_mod)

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

try:
    from unified_engine.interfaces.i18n import DEFAULT_LANG, translate
except ImportError:
    from interfaces.i18n import DEFAULT_LANG, translate

SPECS_DIR = PACKAGE_DIR / "specs"
_ACTIVE_LANG: str = DEFAULT_LANG


def t(key: str, **kwargs: object) -> str:
    """Devuelve el texto traducido según el idioma activo en la sesión CLI."""
    return translate(key, lang=_ACTIVE_LANG, **kwargs)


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
    print(t("cli_p1_title"))
    print("=" * 68)
    specs = _list_specs()
    for idx, p in enumerate(specs, start=1):
        print(f"  [{idx}] {p.relative_to(ROOT_DIR)}")
    print(t("cli_p1_custom_path"))

    choice = input(t("cli_p1_prompt")).strip()
    if not choice:
        return
    if choice.isdigit():
        num = int(choice)
        if num == 0:
            yaml_path = Path(input(t("cli_p1_yaml_path")).strip())
        elif 1 <= num <= len(specs):
            yaml_path = specs[num - 1]
        else:
            print(t("cli_invalid_selection"))
            return
    else:
        yaml_path = Path(choice)

    try:
        report = engine.register_knowledge(yaml_path)
    except ValidationError as err:
        print(t("cli_fail_validation", level=err.level, error=err))
        return
    except SupervisorAdmissibilityError as err:
        print(t("cli_fail_sct", error=err))
        return
    except SoundnessError as err:
        print(t("cli_fail_soundness", error=err))
        return
    except Exception as exc:
        print(t("cli_error", error=exc))
        return

    print(
        t(
            "cli_pass_cert",
            name=report["name"],
            formalism_type=report["formalism_type"],
            process_id=report["process_id"],
        )
    )
    if report["soundness"] is not None:
        s = report["soundness"]
        cp = report["critical_path"]
        print(t("cli_soundness_line", is_safe=s["is_safe"], states=s["reachable_states"]))
        print(
            t(
                "cli_dead_line",
                dead=len(s["dead_transitions"]),
                deadlocks=len(s["deadlocks"]),
                livelocks=len(s["livelocks"]),
            )
        )
        print(t("cli_pinv_line", invariants=s["p_invariants"]))
        print(t("cli_cpath_line", path=" -> ".join(cp["critical_transitions"])))
        print(t("cli_lead_line", lead=cp["lead_time"]))
    for w in report.get("warnings", []):
        print(t("cli_warning", warning=w))


def step_2_order_management(engine: WorkflowEngine) -> int | None:
    """Fase 2 CLI: crea una orden desde un modelo certificado en MySQL o reanuda una existente."""
    print("\n" + "=" * 68)
    print(t("cli_p2_title"))
    print("=" * 68)
    print(t("cli_p2_opt1"))
    print(t("cli_p2_opt2"))
    sub = input(t("cli_p2_prompt")).strip()

    if sub == "1":
        defs = engine.list_process_definitions()
        if not defs:
            print(t("cli_p2_no_models"))
            return None
        for d in defs:
            lt = f" | Lead: {d['nominal_lead_time']:.1f}m" if d["nominal_lead_time"] is not None else ""
            print(f"  #{d['id']} | {d['name']} ({d['formalism_type']}) v{d['version']}{lt}")
        raw_pid = input(t("cli_p2_enter_pid")).strip()
        if not raw_pid.isdigit():
            print(t("cli_p2_invalid_pid"))
            return None
        raw_parent = input(t("cli_p2_enter_parent")).strip()
        parent_id = int(raw_parent) if raw_parent.isdigit() else None
        order = engine.create_order(int(raw_pid), parent_order_id=parent_id)
        print(t("cli_p2_spawned", order_id=order.id, config=order.current_config))
        return int(order.id)

    if sub == "2":
        orders = engine.list_orders(limit=30)
        if not orders:
            print(t("cli_p2_no_orders"))
            return None
        for o in orders:
            p_tag = t("parent_tag", parent_id=o["parent_order_id"]) if o["parent_order_id"] else ""
            print(
                f"  #{o['id']}{p_tag} | {o['process_name']} ({o['formalism_type']}) "
                f"[{o['status']}] | Config: {o['current_config']}"
            )
        raw_oid = input(t("cli_p2_enter_oid")).strip()
        if not raw_oid.isdigit():
            print(t("cli_p2_invalid_oid"))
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
        print(
            t(
                "cli_p3_header",
                order_id=order.id,
                name=model.name,
                model_type=model.model_type,
                status=order.status,
            )
        )
        if isinstance(model, PetriNet):
            print(t("cli_p3_marking", config=order.current_config))
        else:
            print(t("cli_p3_config", config=order.current_config))
        print(t("cli_p3_enabled", enabled=", ".join(enabled) if enabled else t("none_value")))
        print(t("cli_p3_commands"))
        print("-" * 68)

        cmd = input(t("cli_p3_prompt")).strip()
        if not cmd:
            continue
        low = cmd.lower()
        if low in ("back", "exit", "quit"):
            break

        if low == "history":
            print(t("cli_p3_history_hdr", order_id=order.id))
            if not order.history:
                print(t("cli_p3_empty"))
            for idx, h in enumerate(order.history, start=1):
                handoff = f" | {h.sender} -> {h.receiver}" if (h.sender or h.receiver) else ""
                print(f"    {idx}. [{h.timestamp.isoformat(timespec='seconds')}] {h.symbol} | delta={h.delta}{handoff}")
            continue

        if low == "diag":
            d_bundle = engine.diagnose_order(order_id, current_time=datetime.now(timezone.utc))
            print(t("cli_p3_diag_hdr", order_id=order.id))
            if isinstance(model, PetriNet):
                cp = d_bundle["critical_path"]
                dg = d_bundle["diagnostics"]
                print(
                    t(
                        "cli_p3_diag_cpm",
                        lead=cp["lead_time"],
                        path=" -> ".join(cp["critical_transitions"]),
                    )
                )
                print(t("cli_p3_diag_elapsed", elapsed=dg["total_elapsed_seconds"]))
                print(t("cli_p3_diag_cause", cause=dg["primary_cause"]))
                print(
                    t(
                        "cli_p3_diag_bn",
                        bottleneck=dg["bottleneck_transition"] or t("none_value"),
                    )
                )
                for f in dg["findings"]:
                    print(f"      - [{f['root_cause']}] {f['detail']}")
                for w in dg["active_watchdog_alerts"]:
                    print(
                        t(
                            "cli_p3_diag_watchdog",
                            place_id=w["place_id"],
                            elapsed=w["elapsed_seconds"],
                            threshold=w["threshold_seconds"],
                        )
                    )
            else:
                print(
                    t(
                        "cli_p3_diag_simple",
                        steps=d_bundle["total_steps"],
                        elapsed=d_bundle["total_elapsed_seconds"],
                    )
                )
            continue

        if low == "close":
            closed = engine.close_order(order_id)
            print(t("cli_p3_closed_ok") if closed else t("cli_p3_closed_fail"))
            continue

        if low.startswith("batch "):
            raw_seq = cmd[6:].strip()
            events = [tok.strip() for tok in re.split(r"->|[,;]+", raw_seq) if tok.strip()]
            rep = engine.run_batch_pattern(order_id, events)
            print(
                t(
                    "cli_p3_batch_res",
                    completed=rep["completed_steps"],
                    total=rep["total_requested"],
                    status=rep["status"],
                    accepted=rep["is_accepted"],
                )
            )
            if rep["error"]:
                print(
                    t(
                        "cli_p3_batch_blocked",
                        failed_step=rep["failed_step"],
                        error=rep["error"],
                    )
                )
            continue

        try:
            step = engine.evolve_order(order_id, cmd)
            print(t("cli_p3_fired", symbol=step["fired_symbol"], trigger=step["trigger"]))
            print(t("cli_p3_delta", delta=step["delta"]))
            print(t("cli_p3_cfg", config=step["current_config"], status=step["status"]))
            if step["spawned_child_order_id"]:
                print(t("cli_p3_chain", child_id=step["spawned_child_order_id"]))
        except WorkflowDomainError as err:
            print(t("cli_p3_blocked", error=err))


def main() -> None:
    """Punto de entrada principal de la CLI: inicializa esquema MySQL y lanza el menú de 3 fases."""
    global _ACTIVE_LANG
    lang_choice = input("Idioma / Language [1=Español (default), 2=English]: ").strip().lower()
    _ACTIVE_LANG = "en" if lang_choice in ("2", "en", "english") else "es"

    print(t("cli_init"))
    try:
        init_db()
    except Exception as exc:
        print(t("cli_db_failed", error=exc))
        return

    engine = WorkflowEngine()
    active_order_id: int | None = None

    try:
        while True:
            print("\n" + "=" * 68)
            print(t("cli_menu_title"))
            print("=" * 68)
            print(t("cli_menu_opt1"))
            print(t("cli_menu_opt2"))
            active_tag = t("cli_current_tag", order_id=active_order_id) if active_order_id else ""
            print(t("cli_menu_opt3", active_tag=active_tag))
            print(t("cli_menu_opt4"))
            print(t("cli_menu_opt0"))

            sel = input(t("cli_select_opt")).strip()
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
                    print(t("cli_no_active_order"))
                else:
                    step_3_evolve_and_diagnose(engine, active_order_id)
            elif sel == "4":
                _ACTIVE_LANG = "en" if _ACTIVE_LANG == "es" else "es"
                print(t("cli_lang_switched"))
            else:
                print(t("cli_unknown_opt"))
    except KeyboardInterrupt:
        print(t("cli_interrupted"))
    finally:
        print(t("cli_shutdown"))


if __name__ == "__main__":
    main()
