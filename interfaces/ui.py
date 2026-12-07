"""
Capa de presentación web en Streamlit para el Motor Unificado de Flujos de Trabajo.

Estrictamente desacoplada de SQL, YAML y evaluación formal: delega toda operación
en `WorkflowEngine` mediante navegación por estado (`st.session_state.nav_phase`)
a través de tres vistas del ciclo de vida:
  - Fase 1: Base de Conocimiento (carga, validación, aduana Soundness/SCT/CPM y certificación)
  - Fase 2: Gestión de Órdenes (instanciación desde MySQL y reanudación padre/hijo)
  - Fase 3: Ejecución en Vivo, grafos jerárquicos Graphviz DOT, lotes y `PetriDiagnostics`

Ejecución:
    streamlit run unified_engine/interfaces/ui.py
"""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
import re
import sys
from typing import Any
import streamlit as st

PACKAGE_DIR = Path(__file__).resolve().parent.parent
ROOT_DIR = PACKAGE_DIR.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from unified_engine import (
    DFA,
    Order,
    OrderStatus,
    PDA,
    PetriNet,
    SoundnessError,
    SupervisedPetriNet,
    SupervisorAdmissibilityError,
    ValidationError,
    WorkflowDomainError,
    WorkflowEngine,
    WorkflowModel,
    init_db,
)

SPECS_DIR = PACKAGE_DIR / "specs"

PHASES = [
    "1. Knowledge Base (Load & Verify)",
    "2. Order Management (Spawn & Resume)",
    "3. Live Execution & Diagnostics",
]


# =============================================================================
# AUXILIARES DE INTERFAZ Y RENDERIZADORES GRAPHVIZ DOT
# =============================================================================


def list_available_specs() -> list[Path]:
    """Lista las especificaciones YAML disponibles en `unified_engine/specs/` y raíz."""
    found: list[Path] = []
    if SPECS_DIR.is_dir():
        found.extend(sorted(SPECS_DIR.glob("*.yaml")))
        found.extend(sorted(SPECS_DIR.glob("*.yml")))
    excluded = {"docker-compose.yml", "docker-compose.yaml"}
    for p in sorted(ROOT_DIR.glob("*.yaml")):
        if p.name.lower() not in excluded:
            found.append(p)
    return found


def humanize(text: str) -> str:
    """Convierte identificadores snake_case en etiquetas legibles para visualización."""
    return text.replace("_", " ").strip()


def dot_escape(text: str) -> str:
    """Escapa barras invertidas y comillas dobles para cadenas DOT de Graphviz."""
    return text.replace("\\", "\\\\").replace('"', '\\"')


def parse_batch_pattern(raw_text: str) -> list[str]:
    """Divide una secuencia de eventos por lotes separada por `->`, comas, `;` o saltos de línea."""
    tokens = re.split(r"->|[,;\n]+", raw_text)
    return [tok.strip() for tok in tokens if tok.strip()]


def inject_custom_css() -> None:
    """Inyecta estilos CSS adaptativos para tarjetas métricas, deltas formales e insignias."""
    st.markdown(
        """
        <style>
        .block-container { padding-top: 1.2rem; padding-bottom: 2rem; }
        div[data-testid="stMetric"] {
            background-color: rgba(148, 163, 184, 0.08);
            border: 1px solid rgba(148, 163, 184, 0.22);
            border-radius: 12px;
            padding: 10px 14px;
        }
        div.stButton > button {
            border-radius: 10px;
            font-weight: 600;
            transition: transform 0.08s ease;
        }
        div.stButton > button:hover { transform: translateY(-1px); }
        .delta-card {
            background: rgba(16, 185, 129, 0.10);
            border-left: 4px solid #10B981;
            border-radius: 8px;
            padding: 10px 14px;
            margin-bottom: 0.75rem;
            font-size: 0.90rem;
        }
        .trace-bar {
            background: rgba(148, 163, 184, 0.08);
            border: 1px solid rgba(148, 163, 184, 0.20);
            border-radius: 8px;
            padding: 8px 12px;
            margin-bottom: 0.75rem;
            font-family: monospace;
            font-size: 0.84rem;
            overflow-x: auto;
        }
        .badge-uc {
            background: rgba(245, 158, 11, 0.18);
            color: #F59E0B;
            padding: 2px 7px;
            border-radius: 6px;
            font-size: 0.75rem;
            font-weight: 600;
        }
        .badge-ctrl {
            background: rgba(59, 130, 246, 0.18);
            color: #60A5FA;
            padding: 2px 7px;
            border-radius: 6px;
            font-size: 0.75rem;
            font-weight: 600;
        }
        </style>
        """,
        unsafe_allow_html=True,
    )


def build_petri_dot(
    petri_net: PetriNet,
    marking: dict[str, int],
    *,
    rankdir: str = "TB",
    last_step: dict[str, Any] | None = None,
) -> str:
    """
    Genera un grafo bipartito jerárquico en formato DOT de Graphviz a partir de
    objetos dispersos `Place` y `Transition`:
      - Lugares de proceso: elipses (dorado si activo, verde en sumidero aceptado).
      - Lugares de recurso: elipses azul (libre) o rojo (ocupado).
      - Lugares monitor SCT (`place_type == 'monitor'`): elipses moradas discontinuas.
      - Transiciones: cajas (azul si habilitada en T_hab(M_k), verde si fue el último disparo).
    """
    enabled_ids = {t.id for t in petri_net.get_enabled_transitions(marking)}
    final_ids = set(petri_net.get_final_places())
    last_t = (
        last_step.get("fired_symbol")
        if (last_step and last_step.get("formalism_type") in ("PETRI", "SCT_PETRI"))
        else None
    )
    deltas: dict[str, int] = (
        last_step.get("delta", {})
        if (last_step and last_step.get("formalism_type") in ("PETRI", "SCT_PETRI"))
        else {}
    )

    lines = [
        "digraph PetriNet {",
        f"  rankdir={rankdir};",
        '  bgcolor="transparent";',
        "  ranksep=0.45;",
        "  nodesep=0.35;",
        '  node [fontname="Segoe UI, Arial", fontsize=10, fontcolor="#0F172A"];',
        '  edge [fontname="Segoe UI, Arial", fontsize=9, fontcolor="#E2E8F0", color="#64748B", arrowsize=0.8];',
    ]

    # Nodos de lugares (elipses) con conteo de fichas activas y delta del último disparo
    for p in petri_net.places.values():
        tokens = int(marking.get(p.id, 0))
        delta = int(deltas.get(p.id, 0))
        delta_tag = f" ({delta:+d})" if delta != 0 else ""
        label_prefix = "[SCT] " if p.place_type == "monitor" else ""
        label = dot_escape(f"{label_prefix}{humanize(p.name)}\n[{tokens}]{delta_tag}")

        style = "filled"
        if p.place_type == "monitor":
            style = "filled,dashed"
            fill, border, pen = (
                ("#DDD6FE", "#7C3AED", "2.4")
                if tokens > 0
                else ("#F5D0FE", "#A21CAF", "2.6")
            )
        elif p.id in final_ids and tokens > 0:
            fill, border, pen = "#A7F3D0", "#10B981", "2.6"
        elif p.place_type == "resource":
            fill, border, pen = (
                ("#BAE6FD", "#0284C7", "2.2")
                if tokens > 0
                else ("#FECACA", "#EF4444", "2.2")
            )
        elif delta > 0 and tokens > 0:
            fill, border, pen = "#FDE68A", "#10B981", "2.8"
        elif tokens > 0:
            fill, border, pen = "#FDE68A", "#D97706", "2.2"
        elif p.id in final_ids:
            fill, border, pen = "#ECFDF5", "#6EE7B7", "1.4"
        else:
            fill, border, pen = "#F1F5F9", "#94A3B8", "1.2"

        lines.append(
            f'  "{p.id}" [shape=ellipse, style="{style}", fillcolor="{fill}", '
            f'color="{border}", penwidth={pen}, label="{label}"];'
        )

    # Nodos de transiciones (cajas) y arcos dirigidos estrictamente dispersos (PRE / POST)
    for t in petri_net.transitions.values():
        uc_tag = " [UC]" if not t.is_controllable else ""
        label = dot_escape(f"{humanize(t.name)}\n({t.trigger}){uc_tag}")

        if t.id == last_t:
            fill, border, pen = "#A7F3D0", "#10B981", "2.8"
        elif t.id in enabled_ids:
            fill, border, pen = "#BFDBFE", "#3B82F6", "2.4"
        else:
            fill, border, pen = "#E2E8F0", "#94A3B8", "1.1"

        lines.append(
            f'  "{t.id}" [shape=box, style="filled", fillcolor="{fill}", '
            f'color="{border}", penwidth={pen}, label="{label}"];'
        )

        for p_id, weight in t.pre.items():
            is_monitor_arc = petri_net.places[p_id].place_type == "monitor"
            if last_t == t.id:
                color, pen, e_style = "#10B981", "2.4", "solid"
            elif is_monitor_arc:
                color, pen, e_style = "#7C3AED", "1.8", "dashed"
            elif t.id in enabled_ids:
                color, pen, e_style = "#3B82F6", "1.9", "solid"
            else:
                color, pen, e_style = "#64748B", "1.1", "solid"
            w_attr = f', label=" {weight}"' if weight > 1 else ""
            lines.append(
                f'  "{p_id}" -> "{t.id}" [color="{color}", penwidth={pen}, style="{e_style}"{w_attr}];'
            )

        for p_id, weight in t.post.items():
            is_monitor_arc = petri_net.places[p_id].place_type == "monitor"
            if last_t == t.id:
                color, pen, e_style = "#10B981", "2.4", "solid"
            elif is_monitor_arc:
                color, pen, e_style = "#7C3AED", "1.8", "dashed"
            else:
                color, pen, e_style = "#64748B", "1.1", "solid"
            w_attr = f', label=" {weight}"' if weight > 1 else ""
            lines.append(
                f'  "{t.id}" -> "{p_id}" [color="{color}", penwidth={pen}, style="{e_style}"{w_attr}];'
            )

    lines.append("}")
    return "\n".join(lines)


def build_automaton_dot(
    model: DFA | PDA,
    current_state: str | None,
    *,
    rankdir: str = "LR",
    last_step: dict[str, Any] | None = None,
) -> str:
    """Construye el grafo de estados DOT de Graphviz para DFA (Tipo 3) o PDA (Tipo 2)."""
    last_edge = None
    if last_step and last_step.get("formalism_type") in ("DFA", "PDA"):
        delta = last_step.get("delta", {})
        last_edge = (delta.get("from"), delta.get("to"), last_step.get("fired_symbol"))

    lines = [
        "digraph Automaton {",
        f"  rankdir={rankdir};",
        '  bgcolor="transparent";',
        '  node [fontname="Segoe UI, Arial", fontsize=11, fontcolor="#0F172A"];',
        '  edge [fontname="Segoe UI, Arial", fontsize=10, fontcolor="#E2E8F0", color="#94A3B8", arrowsize=0.85];',
    ]

    for state in model.states:
        is_final = state in model.final_states
        shape = "doublecircle" if is_final else "ellipse"
        if state == current_state:
            fill, border, pen = "#FDE68A", "#F59E0B", "2.8"
        elif is_final:
            fill, border, pen = "#A7F3D0", "#10B981", "1.8"
        elif state == model.initial_state:
            fill, border, pen = "#BAE6FD", "#0284C7", "1.8"
        else:
            fill, border, pen = "#F1F5F9", "#94A3B8", "1.2"

        lines.append(
            f'  "{state}" [shape={shape}, style="filled", fillcolor="{fill}", '
            f'color="{border}", penwidth={pen}, label="{dot_escape(humanize(state))}"];'
        )

    if isinstance(model, DFA):
        for (src, ev), dst in model.transitions.items():
            is_last = last_edge == (src, dst, ev)
            color = "#10B981" if is_last else "#94A3B8"
            fontcolor = "#34D399" if is_last else "#E2E8F0"
            pen = "2.8" if is_last else "1.3"
            lines.append(
                f'  "{src}" -> "{dst}" [label=" {dot_escape(ev)} ", '
                f'color="{color}", fontcolor="{fontcolor}", penwidth={pen}];'
            )
    else:
        for (src, ev, top), (dst, push_seq) in model.transitions.items():
            push_str = "".join(push_seq) if push_seq else "ε"
            label = f"{ev}, {top}/{push_str}"
            is_last = last_edge == (src, dst, ev)
            color = "#10B981" if is_last else "#94A3B8"
            fontcolor = "#34D399" if is_last else "#E2E8F0"
            pen = "2.8" if is_last else "1.3"
            lines.append(
                f'  "{src}" -> "{dst}" [label=" {dot_escape(label)} ", '
                f'color="{color}", fontcolor="{fontcolor}", penwidth={pen}];'
            )

    lines.append("}")
    return "\n".join(lines)


def render_last_step_card(step: dict[str, Any] | None) -> None:
    """Renderiza la tarjeta con la ecuación de estado M_{k+1} = M_k + C*u_k o transición delta."""
    if not step:
        return
    kind = step.get("formalism_type")
    if kind in ("PETRI", "SCT_PETRI"):
        deltas: dict[str, int] = step.get("delta", {})
        consumed = [f"{v:+d} {humanize(p)}" for p, v in deltas.items() if v < 0]
        produced = [f"{v:+d} {humanize(p)}" for p, v in deltas.items() if v > 0]
        handoff = ""
        if step.get("sender_resource") or step.get("receiver_resource"):
            handoff = (
                f"<br/><strong>Resource Handoff:</strong> "
                f"<code>{step.get('sender_resource') or '-'}</code> &rarr; "
                f"<code>{step.get('receiver_resource') or '-'}</code>"
            )
        chained = ""
        if step.get("spawned_child_order_id"):
            chained = (
                f"<br/><strong>Chained Child Order Spawned:</strong> "
                f"<code>#{step['spawned_child_order_id']}</code> "
                f"(trigger <code>{step.get('target_process_trigger')}</code>)"
            )
        st.markdown(
            f'<div class="delta-card">'
            f"<strong>State Equation (M<sub>k+1</sub> = M<sub>k</sub> + C &middot; u<sub>k</sub>):</strong> "
            f"Fired <code>{step['fired_symbol']}</code> (trigger <code>{step['trigger']}</code>)<br/>"
            f"<strong>Consumed:</strong> {', '.join(consumed) or 'None'} &nbsp;|&nbsp; "
            f"<strong>Produced:</strong> {', '.join(produced) or 'None'}"
            f"{handoff}{chained}"
            f"</div>",
            unsafe_allow_html=True,
        )
    elif kind == "PDA":
        d = step.get("delta", {})
        st.markdown(
            f'<div class="delta-card">'
            f"<strong>PDA Transition (&delta;):</strong> "
            f"<code>{d.get('from')}</code> --(<code>{step['fired_symbol']}</code>)--> <code>{d.get('to')}</code><br/>"
            f"<strong>LIFO Stack Op (&Gamma;):</strong> popped <code>{d.get('popped')}</code>, "
            f"pushed <code>{d.get('pushed')}</code> &rarr; <code>{step['current_config'].get('stack')}</code>"
            f"</div>",
            unsafe_allow_html=True,
        )
    else:
        d = step.get("delta", {})
        st.markdown(
            f'<div class="delta-card">'
            f"<strong>DFA Transition (&delta;):</strong> "
            f"&delta;(<code>{d.get('from')}</code>, <code>{step['fired_symbol']}</code>) = <code>{d.get('to')}</code>"
            f"</div>",
            unsafe_allow_html=True,
        )


# =============================================================================
# NAVEGACIÓN POR ESTADO Y SELECTOR RÁPIDO DE ÓRDENES EN BARRA LATERAL
# =============================================================================


def select_order_and_jump(order_id: int) -> None:
    """Selecciona una orden, limpia avisos transitorios y navega directamente a la Fase 3."""
    st.session_state.active_order_id = int(order_id)
    st.session_state.nav_phase = PHASES[2]
    st.session_state.last_step = None
    st.session_state.batch_result = None
    st.session_state.exec_error = None
    st.rerun()


def render_sidebar(engine: WorkflowEngine) -> str:
    """Renderiza la navegación por estado del ciclo de vida y el selector rápido de órdenes."""
    if "nav_phase" not in st.session_state:
        st.session_state.nav_phase = PHASES[0]

    with st.sidebar:
        st.markdown("### Workflow Engine")
        st.caption("DFA · PDA · Petri Net · SCT")
        st.divider()

        chosen_phase = st.radio(
            "Lifecycle Phase",
            options=PHASES,
            index=PHASES.index(st.session_state.nav_phase),
        )
        if chosen_phase != st.session_state.nav_phase:
            st.session_state.nav_phase = chosen_phase
            st.rerun()

        st.divider()
        st.markdown("#### Quick Order Switcher")
        orders = engine.list_orders(limit=50)
        if not orders:
            st.caption("No persisted orders yet.")
        else:
            id_map: dict[str, int | None] = {"— Select an order —": None}
            for o in orders:
                p_tag = f" (Parent #{o['parent_order_id']})" if o["parent_order_id"] else ""
                lbl = f"#{o['id']}{p_tag} · {o['process_name']} [{o['status']}]"
                id_map[lbl] = int(o["id"])

            labels = list(id_map.keys())
            current_id = st.session_state.get("active_order_id")
            current_idx = next(
                (i for i, lbl in enumerate(labels) if id_map[lbl] == current_id),
                0,
            )
            chosen_lbl = st.selectbox(
                "Jump directly to order",
                options=labels,
                index=current_idx,
                label_visibility="collapsed",
            )
            chosen_id = id_map[chosen_lbl]
            if chosen_id is not None and chosen_id != current_id:
                select_order_and_jump(chosen_id)

        st.divider()
        st.caption("MySQL Status: Connected (`workflow_engine`)")

    return st.session_state.nav_phase


# =============================================================================
# INICIALIZACIÓN DE PÁGINA Y FACHADA DEL MOTOR
# =============================================================================

st.set_page_config(page_title="Unified Formal Workflow Engine", layout="wide")
inject_custom_css()

engine = WorkflowEngine()

if "db_initialized" not in st.session_state:
    try:
        init_db()
        st.session_state.db_initialized = True
        st.session_state.db_error = None
    except Exception as exc:
        st.session_state.db_initialized = False
        st.session_state.db_error = str(exc)

if not st.session_state.get("db_initialized"):
    st.title("Unified Formal Workflow Engine")
    st.error(
        f"Cannot connect to MySQL (`workflow_engine`): {st.session_state.get('db_error')}\n\n"
        "Start Docker (`docker compose up -d`) or configure "
        "`WORKFLOW_DB_HOST`, `WORKFLOW_DB_PORT`, `WORKFLOW_DB_USER`, `WORKFLOW_DB_PASSWORD`."
    )
    if st.button("Retry Database Connection"):
        st.session_state.pop("db_initialized", None)
        st.rerun()
    st.stop()

active_phase = render_sidebar(engine)
st.title("Unified Formal Workflow Engine")


# =============================================================================
# FASE 1: BASE DE CONOCIMIENTO (CARGA, VALIDACIÓN, VERIFICACIÓN Y CERTIFICACIÓN)
# =============================================================================

if active_phase == PHASES[0]:
    st.subheader("Phase 1 — Deploy-Time Verification & Certification Gate")
    st.caption(
        "Specifications pass through Two-Level Validation, Ramadge-Wonham SCT Synthesis, "
        "BFS Soundness Analysis, and CPM Lead Time computation. Unsound nets are blocked before MySQL."
    )

    col_src, col_res = st.columns([1.1, 1.4])

    with col_src:
        with st.container(border=True):
            source_mode = st.radio(
                "Specification Source",
                options=["Workspace / Specs Library", "Upload YAML File"],
                horizontal=True,
            )

            selected_path: Path | None = None
            uploaded_file = None
            if source_mode == "Workspace / Specs Library":
                spec_paths = list_available_specs()
                if spec_paths:
                    labels = [str(p.relative_to(ROOT_DIR)) for p in spec_paths]
                    default_i = next(
                        (i for i, lbl in enumerate(labels) if "adquisicion_producto_completo" in lbl),
                        0,
                    )
                    chosen_lbl = st.selectbox("Select YAML Specification", labels, index=default_i)
                    selected_path = ROOT_DIR / chosen_lbl
                else:
                    st.warning("No YAML specification files found.")
            else:
                uploaded_file = st.file_uploader("Upload `.yaml` / `.yml` model", type=["yaml", "yml"])

            if st.button("Validate, Verify Soundness & Certify to MySQL", type="primary", use_container_width=True):
                try:
                    if source_mode == "Upload YAML File":
                        if uploaded_file is None:
                            st.warning("Please upload a YAML file first.")
                        else:
                            raw_yaml = uploaded_file.getvalue().decode("utf-8")
                            stem = Path(uploaded_file.name).stem
                            rep = engine.register_knowledge_from_string(raw_yaml, source_name=stem)
                            st.session_state.kb_report = ("PASS", rep)
                    elif selected_path is not None:
                        rep = engine.register_knowledge(selected_path)
                        st.session_state.kb_report = ("PASS", rep)
                except ValidationError as err:
                    st.session_state.kb_report = (
                        "FAIL_VALIDATION",
                        {"level": err.level, "errors": err.errors, "warnings": err.warnings},
                    )
                except SupervisorAdmissibilityError as err:
                    st.session_state.kb_report = ("FAIL_SCT", {"errors": [str(err)]})
                except SoundnessError as err:
                    st.session_state.kb_report = (
                        "FAIL_SOUNDNESS",
                        {"errors": err.errors, "soundness": err.report.to_dict()},
                    )
                except Exception as exc:
                    st.session_state.kb_report = ("FAIL_OTHER", {"errors": [str(exc)]})

    with col_res:
        kb_state = st.session_state.get("kb_report")
        if kb_state:
            status_code, payload = kb_state
            if status_code == "PASS":
                st.success(
                    f"PASS — Certified `{payload['name']}` ({payload['formalism_type']}) "
                    f"as Process ID `#{payload['process_id']}` in MySQL."
                )
                if payload.get("soundness"):
                    s = payload["soundness"]
                    cp = payload["critical_path"]
                    k1, k2, k3, k4 = st.columns(4)
                    k1.metric("States |R(M0)|", s["reachable_states"])
                    k2.metric("1-Safe", "Yes" if s["is_safe"] else f"No (k={s['max_tokens']})")
                    k3.metric("Dead Trans (L0)", len(s["dead_transitions"]))
                    k4.metric("Nominal Lead Time", f"{cp['lead_time']:.1f} min")

                    if cp.get("critical_transitions"):
                        st.caption(f"**Critical Path:** `{' → '.join(cp['critical_transitions'])}`")
                    if s.get("p_invariants"):
                        st.caption(f"**P-Invariants:** {', '.join(f'`{inv}`' for inv in s['p_invariants'])}")
                if payload.get("warnings"):
                    for w in payload["warnings"]:
                        st.warning(w)
            elif status_code == "FAIL_SOUNDNESS":
                st.error("FAIL — Deploy-Time Soundness Gate Rejected Model (NOT Saved to MySQL)")
                for e in payload["errors"]:
                    st.write(f"- {e}")
                with st.expander("Inspect Soundness Diagnostics"):
                    st.json(payload["soundness"])
            elif status_code == "FAIL_SCT":
                st.error("FAIL — Ramadge-Wonham SCT Admissibility Violation (NOT Saved to MySQL)")
                for e in payload["errors"]:
                    st.write(f"- {e}")
            elif status_code == "FAIL_VALIDATION":
                st.error(f"FAIL — {payload['level']} Validation Error (NOT Saved to MySQL)")
                for e in payload["errors"]:
                    st.write(f"- {e}")
            else:
                st.error(f"FAIL — {payload['errors'][0]}")
        else:
            st.info("Select a YAML specification on the left and run the certification gate.")

    st.divider()
    st.subheader("Certified Models Stored in MySQL (`process_definitions`)")
    certified_models = engine.list_process_definitions()
    if certified_models:
        st.dataframe(certified_models, use_container_width=True, hide_index=True)
    else:
        st.info("No certified process definitions in MySQL yet. Certify a specification above.")


# =============================================================================
# FASE 2: GESTIÓN DE ÓRDENES (INSTANCIACIÓN Y REANUDACIÓN DESDE MYSQL)
# =============================================================================

elif active_phase == PHASES[1]:
    st.subheader("Phase 2 — Spawn New Order or Resume Persisted Instance")
    certified_models = engine.list_process_definitions()
    persisted_orders = engine.list_orders(limit=100)

    col_spawn, col_resume = st.columns(2)

    with col_spawn:
        with st.container(border=True):
            st.markdown("#### Spawn New Order")
            if not certified_models:
                st.info("Certify at least one model in Phase 1 before spawning an order.")
            else:
                model_opts = {
                    f"#{m['id']} | {m['name']} ({m['formalism_type']}) v{m['version']}": m["id"]
                    for m in certified_models
                }
                chosen_model_lbl = st.selectbox("Certified Process Definition", list(model_opts.keys()))
                chosen_proc_id = model_opts[chosen_model_lbl]

                parent_opts: dict[str, int | None] = {"None (Root Order)": None}
                for o in persisted_orders:
                    if o["status"] == OrderStatus.ACTIVE:
                        parent_opts[f"#{o['id']} | {o['process_name']} ({o['status']})"] = o["id"]
                chosen_parent_lbl = st.selectbox("Optional Parent Order (Chaining)", list(parent_opts.keys()))
                chosen_parent_id = parent_opts[chosen_parent_lbl]

                if st.button("Spawn & Open in Live Execution", type="primary", use_container_width=True):
                    new_order = engine.create_order(chosen_proc_id, parent_order_id=chosen_parent_id)
                    select_order_and_jump(int(new_order.id))

    with col_resume:
        with st.container(border=True):
            st.markdown("#### Resume Existing Order")
            if not persisted_orders:
                st.info("No persisted orders found in MySQL yet.")
            else:
                order_opts = {
                    (
                        f"#{o['id']} | {o['process_name']} ({o['formalism_type']}) [{o['status']}]"
                        + (f" <- Parent #{o['parent_order_id']}" if o["parent_order_id"] else "")
                    ): o["id"]
                    for o in persisted_orders
                }
                chosen_order_lbl = st.selectbox("Persisted Orders", list(order_opts.keys()))
                if st.button("Resume in Live Execution", use_container_width=True):
                    select_order_and_jump(order_opts[chosen_order_lbl])

    st.divider()
    st.subheader("All Persisted Orders (`orders`)")
    if persisted_orders:
        display_orders = [
            {
                "Order ID": o["id"],
                "Process": o["process_name"],
                "Formalism": o["formalism_type"],
                "Parent Order": f"#{o['parent_order_id']}" if o["parent_order_id"] else "-",
                "Status": o["status"],
                "Active Config": str(o["current_config"]),
                "Updated At (UTC)": o["updated_at"],
            }
            for o in persisted_orders
        ]
        st.dataframe(display_orders, use_container_width=True, hide_index=True)


# =============================================================================
# FASE 3: EJECUCIÓN EN VIVO, GRAPHVIZ Y DIAGNÓSTICO OPERATIVO
# =============================================================================

elif active_phase == PHASES[2]:
    active_order_id: int | None = st.session_state.get("active_order_id")
    if active_order_id is None:
        st.info(
            "No active order selected. Pick one in the **Quick Order Switcher** (sidebar) "
            "or spawn one in **Phase 2**."
        )
        if st.button("Go to Phase 2 — Order Management", type="primary"):
            st.session_state.nav_phase = PHASES[1]
            st.rerun()
    else:
        order: Order = engine.load_order(active_order_id)
        model: WorkflowModel = engine.load_process_definition(int(order.process_model_id))
        diag_bundle = engine.diagnose_order(
            active_order_id, current_time=datetime.now(timezone.utc)
        )
        is_petri = isinstance(model, PetriNet)
        formalism_label = (
            "SCT_PETRI" if isinstance(model, SupervisedPetriNet) else model.model_type
        )

        # Indicadores principales de la orden activa
        m1, m2, m3, m4 = st.columns(4)
        parent_tag = f" (Parent #{order.parent_order_id})" if order.parent_order_id else ""
        m1.metric("Order ID", f"#{order.id}{parent_tag}")
        m2.metric("Formalism", formalism_label)
        m3.metric("Status", str(order.status))
        if is_petri:
            nom_lt = diag_bundle["critical_path"]["lead_time"]
            real_s = diag_bundle["diagnostics"]["total_elapsed_seconds"]
            m4.metric("Nominal Lead / Real Elapsed", f"{nom_lt:.1f}m / {real_s:.1f}s")
        else:
            m4.metric("Current State", str(order.current_config.get("state", "-")))

        # Barra de traza acumulada y tarjeta de delta del último paso
        trace_syms = [h.symbol for h in order.history]
        trace_str = "  →  ".join(trace_syms) if trace_syms else "ε (initial configuration)"
        st.markdown(f'<div class="trace-bar"><strong>Trace:</strong> {trace_str}</div>', unsafe_allow_html=True)

        last_step = st.session_state.get("last_step")
        render_last_step_card(last_step)
        if last_step and last_step.get("spawned_child_order_id"):
            child_id = int(last_step["spawned_child_order_id"])
            if st.button(f"Jump to Spawned Child Order #{child_id}", type="secondary"):
                select_order_and_jump(child_id)

        if st.session_state.get("exec_error"):
            st.error(st.session_state.exec_error)

        # Espacio principal: diagrama Graphviz y tarjetas interactivas de disparo
        col_graph, col_ctrl = st.columns([1.65, 1])

        with col_graph:
            with st.container(border=True):
                gh, gt = st.columns([2, 1])
                gh.subheader(f"{humanize(model.name)} — Topology")
                orientation = gt.radio(
                    "Orientation",
                    options=["Vertical", "Horizontal"],
                    index=0 if is_petri else 1,
                    horizontal=True,
                    label_visibility="collapsed",
                )
                rankdir = "TB" if orientation == "Vertical" else "LR"

                if is_petri:
                    dot = build_petri_dot(model, order.current_config, rankdir=rankdir, last_step=last_step)
                    st.caption(
                        "🟡 Active  |  🟢 Last fired/End  |  🔵 Free res.  |  "
                        "🔴 Busy res.  |  🟣 SCT Monitor  |  🟦 Enabled"
                    )
                else:
                    assert isinstance(model, (DFA, PDA))
                    dot = build_automaton_dot(
                        model,
                        order.current_config.get("state"),
                        rankdir=rankdir,
                        last_step=last_step,
                    )
                    st.caption("🟡 Current state  |  🟢 Last edge / Accepting (F)  |  🔵 Initial (q0)")

                st.graphviz_chart(dot, use_container_width=True)

        with col_ctrl:
            sub_step, sub_batch = st.tabs(["Step-by-Step", "Batch Pattern"])

            with sub_step:
                if is_petri:
                    if model.is_accepted(order.current_config):
                        st.success("Proper Completion verified (Accepted).")
                    elif model.is_deadlock(order.current_config):
                        st.error("DEADLOCK: No enabled transitions remain.")

                    enabled_trans = (
                        model.get_enabled_transitions(order.current_config)
                        if order.status == OrderStatus.ACTIVE
                        else []
                    )
                    if enabled_trans:
                        for t in enabled_trans:
                            with st.container(border=True):
                                dur_str = f" · {t.nominal_duration:.0f}m" if t.nominal_duration else ""
                                if st.button(
                                    f"{humanize(t.name)}{dur_str}",
                                    key=f"fire_{t.id}",
                                    type="primary",
                                    use_container_width=True,
                                ):
                                    try:
                                        step_res = engine.evolve_order(active_order_id, t.trigger)
                                        st.session_state.last_step = step_res
                                        st.session_state.exec_error = None
                                        st.rerun()
                                    except WorkflowDomainError as err:
                                        st.session_state.exec_error = str(err)
                                        st.rerun()
                                badge = (
                                    '<span class="badge-uc">Uncontrollable</span>'
                                    if not t.is_controllable
                                    else '<span class="badge-ctrl">Controllable</span>'
                                )
                                handoff = (
                                    f" &nbsp;|&nbsp; <code>{t.sender_resource or '-'}</code> &rarr; "
                                    f"<code>{t.receiver_resource or '-'}</code>"
                                    if (t.sender_resource or t.receiver_resource)
                                    else ""
                                )
                                st.markdown(
                                    f"<code>{t.trigger}</code>{handoff} &nbsp; {badge}",
                                    unsafe_allow_html=True,
                                )
                    else:
                        st.info("No enabled transitions available.")
                else:
                    st.write(f"**Current State:** `{order.current_config.get('state')}`")
                    if isinstance(model, PDA):
                        st.write(r"**LIFO Stack ($\Gamma$):**", order.current_config.get("stack"))
                    if model.is_accepted(order.current_config):
                        st.success("ACCEPTED: Formal acceptance criteria satisfied.")

                    enabled_ev = (
                        model.get_enabled_actions(order.current_config)
                        if order.status == OrderStatus.ACTIVE
                        else []
                    )
                    if enabled_ev:
                        for ev in enabled_ev:
                            if st.button(f"Trigger: {ev}", key=f"ev_{ev}", type="primary", use_container_width=True):
                                try:
                                    step_res = engine.evolve_order(active_order_id, ev)
                                    st.session_state.last_step = step_res
                                    st.session_state.exec_error = None
                                    st.rerun()
                                except WorkflowDomainError as err:
                                    st.session_state.exec_error = str(err)
                                    st.rerun()
                    else:
                        st.info("No enabled events available.")

                if order.status == OrderStatus.ACTIVE and model.is_accepted(order.current_config):
                    st.divider()
                    if st.button("Close Accepted Order", use_container_width=True):
                        engine.close_order(active_order_id)
                        st.rerun()

            with sub_batch:
                st.caption("Enter events/triggers separated by `->`, `,`, `;`, or newlines.")
                with st.form("unified_batch_form"):
                    raw_pattern = st.text_area(
                        "Batch Sequence",
                        placeholder="REQ_QUOTE -> STOCK_OK -> CLIENT_ACCEPT_STOCK -> RESERVE_PT -> PAYMENT_OK -> DELIVER_STOCK",
                        height=110,
                    )
                    run_batch_btn = st.form_submit_button("Execute Batch Pattern", type="primary", use_container_width=True)

                if run_batch_btn:
                    ev_list = parse_batch_pattern(raw_pattern)
                    if not ev_list:
                        st.warning("Provide at least one event or trigger.")
                    else:
                        batch_rep = engine.run_batch_pattern(active_order_id, ev_list)
                        st.session_state.batch_result = batch_rep
                        if batch_rep["steps"]:
                            st.session_state.last_step = batch_rep["steps"][-1]
                        st.session_state.exec_error = batch_rep["error"]
                        st.rerun()

                if st.session_state.get("batch_result"):
                    br = st.session_state.batch_result
                    if br["all_succeeded"] and br["is_accepted"]:
                        st.success(f"ACCEPTED — All {br['completed_steps']} step(s) completed validly.")
                    elif not br["all_succeeded"]:
                        st.error(f"BLOCKED at step {br['failed_step']}: {br['error']}")
                    else:
                        st.warning(f"Executed {br['completed_steps']} step(s); order is still {br['status']}.")

        # Pestañas inferiores a ancho completo: auditoría delta, diagnóstico CPM y marcado disperso
        st.divider()
        tab_audit, tab_diag, tab_marking = st.tabs(
            [
                "Delta-Only Audit Log (order_history_deltas)",
                "Operational Diagnostics (PetriDiagnostics)",
                "Sparse Active Config (> 0)",
            ]
        )

        with tab_audit:
            if order.history:
                audit_rows = [
                    {
                        "Step": idx,
                        "Symbol": h.symbol,
                        "Delta": str(h.delta),
                        "Sender": h.sender or "-",
                        "Receiver": h.receiver or "-",
                        "Timestamp (UTC)": h.timestamp.isoformat(timespec="seconds"),
                    }
                    for idx, h in enumerate(order.history, start=1)
                ]
                st.dataframe(audit_rows, use_container_width=True, hide_index=True)
            else:
                st.caption("No transition deltas recorded yet.")

        with tab_diag:
            if is_petri:
                cp = diag_bundle["critical_path"]
                dg = diag_bundle["diagnostics"]
                d1, d2, d3 = st.columns(3)
                d1.metric("CPM Nominal Lead Time", f"{cp['lead_time']:.1f} min")
                d2.metric("Real Elapsed Time", f"{dg['total_elapsed_seconds']:.2f} s")
                d3.metric("Primary Root Cause", dg["primary_cause"])

                st.caption(
                    f"**Bottleneck Transition:** `{dg['bottleneck_transition'] or 'None'}`  |  "
                    f"**Nominal Executed Sum:** `{dg['total_nominal_duration']:.1f} min`"
                )
                if dg["findings"]:
                    st.dataframe(dg["findings"], use_container_width=True, hide_index=True)
                if dg["active_watchdog_alerts"]:
                    st.warning("Active Watchdog SLA Alerts:")
                    st.dataframe(dg["active_watchdog_alerts"], use_container_width=True, hide_index=True)
            else:
                c1, c2 = st.columns(2)
                c1.metric("Total Steps", diag_bundle["total_steps"])
                c2.metric("Real Elapsed Time", f"{diag_bundle['total_elapsed_seconds']:.2f} s")

        with tab_marking:
            st.json(order.current_config)
