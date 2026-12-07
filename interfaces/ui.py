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
import importlib.util
from pathlib import Path
import re
import sys
from typing import Any
import streamlit as st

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

try:
    from unified_engine.interfaces.i18n import (
        DEFAULT_LANG,
        LANGUAGE_LABELS,
        PHASE_KEYS,
        SUPPORTED_LANGUAGES,
        translate,
    )
except ImportError:
    from interfaces.i18n import (
        DEFAULT_LANG,
        LANGUAGE_LABELS,
        PHASE_KEYS,
        SUPPORTED_LANGUAGES,
        translate,
    )

SPECS_DIR = PACKAGE_DIR / "specs"


def t(key: str, **kwargs: Any) -> str:
    """Devuelve el texto traducido según el idioma activo en `st.session_state['lang']`."""
    return translate(key, lang=st.session_state.get("lang", DEFAULT_LANG), **kwargs)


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
                f"<br/><strong>{t('card_resource_handoff')}</strong> "
                f"<code>{step.get('sender_resource') or '-'}</code> &rarr; "
                f"<code>{step.get('receiver_resource') or '-'}</code>"
            )
        chained = ""
        if step.get("spawned_child_order_id"):
            chained = (
                f"<br/><strong>{t('card_chained_child')}</strong> "
                f"<code>#{step['spawned_child_order_id']}</code> "
                f"(trigger <code>{step.get('target_process_trigger')}</code>)"
            )
        none_txt = t("none_value")
        st.markdown(
            f'<div class="delta-card">'
            f"<strong>{t('card_state_equation')}</strong> "
            f"{t('card_fired')} <code>{step['fired_symbol']}</code> (trigger <code>{step['trigger']}</code>)<br/>"
            f"<strong>{t('card_consumed')}</strong> {', '.join(consumed) or none_txt} &nbsp;|&nbsp; "
            f"<strong>{t('card_produced')}</strong> {', '.join(produced) or none_txt}"
            f"{handoff}{chained}"
            f"</div>",
            unsafe_allow_html=True,
        )
    elif kind == "PDA":
        d = step.get("delta", {})
        st.markdown(
            f'<div class="delta-card">'
            f"<strong>{t('card_pda_transition')}</strong> "
            f"<code>{d.get('from')}</code> --(<code>{step['fired_symbol']}</code>)--> <code>{d.get('to')}</code><br/>"
            f"<strong>{t('card_lifo_stack_op')}</strong> {t('card_popped')} <code>{d.get('popped')}</code>, "
            f"{t('card_pushed')} <code>{d.get('pushed')}</code> &rarr; <code>{step['current_config'].get('stack')}</code>"
            f"</div>",
            unsafe_allow_html=True,
        )
    else:
        d = step.get("delta", {})
        st.markdown(
            f'<div class="delta-card">'
            f"<strong>{t('card_dfa_transition')}</strong> "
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
    st.session_state.nav_phase = PHASE_KEYS[2]
    st.session_state.last_step = None
    st.session_state.batch_result = None
    st.session_state.exec_error = None
    st.rerun()


def render_sidebar(engine: WorkflowEngine) -> str:
    """Renderiza el selector de idioma, navegación por estado y selector rápido de órdenes."""
    if "lang" not in st.session_state or st.session_state.lang not in SUPPORTED_LANGUAGES:
        st.session_state.lang = DEFAULT_LANG
    if "nav_phase" not in st.session_state or st.session_state.nav_phase not in PHASE_KEYS:
        st.session_state.nav_phase = PHASE_KEYS[0]

    with st.sidebar:
        st.markdown(t("sidebar_title"))
        st.caption(t("sidebar_subtitle"))

        chosen_lang = st.radio(
            t("language_selector"),
            options=list(SUPPORTED_LANGUAGES),
            index=SUPPORTED_LANGUAGES.index(st.session_state.lang),
            format_func=lambda code: LANGUAGE_LABELS[code],
            horizontal=True,
        )
        if chosen_lang != st.session_state.lang:
            st.session_state.lang = chosen_lang
            st.rerun()

        st.divider()

        chosen_phase = st.radio(
            t("lifecycle_phase"),
            options=PHASE_KEYS,
            index=PHASE_KEYS.index(st.session_state.nav_phase),
            format_func=lambda phase_key: t(phase_key),
        )
        if chosen_phase != st.session_state.nav_phase:
            st.session_state.nav_phase = chosen_phase
            st.rerun()

        st.divider()
        st.markdown(t("quick_order_switcher"))
        orders = engine.list_orders(limit=50)
        if not orders:
            st.caption(t("no_persisted_orders_yet"))
        else:
            order_by_id: dict[int, dict[str, Any]] = {int(o["id"]): o for o in orders}
            order_ids: list[int | None] = [None] + list(order_by_id.keys())
            current_id = st.session_state.get("active_order_id")
            current_idx = order_ids.index(current_id) if current_id in order_ids else 0

            def _fmt_quick_order(oid: int | None) -> str:
                if oid is None:
                    return t("select_an_order")
                o = order_by_id[oid]
                p_tag = (
                    t("parent_tag", parent_id=o["parent_order_id"])
                    if o["parent_order_id"]
                    else ""
                )
                return f"#{o['id']}{p_tag} · {o['process_name']} [{o['status']}]"

            chosen_id = st.selectbox(
                t("jump_directly_to_order"),
                options=order_ids,
                index=current_idx,
                format_func=_fmt_quick_order,
                label_visibility="collapsed",
            )
            if chosen_id is not None and chosen_id != current_id:
                select_order_and_jump(chosen_id)

        st.divider()
        st.caption(t("mysql_connected"))

    return st.session_state.nav_phase


# =============================================================================
# INICIALIZACIÓN DE PÁGINA Y FACHADA DEL MOTOR
# =============================================================================

if "lang" not in st.session_state or st.session_state.lang not in SUPPORTED_LANGUAGES:
    st.session_state.lang = DEFAULT_LANG

st.set_page_config(page_title=t("page_title"), layout="wide")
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
    st.title(t("app_title"))
    st.error(t("db_connect_error", error=st.session_state.get("db_error")))
    if st.button(t("retry_db_btn")):
        st.session_state.pop("db_initialized", None)
        st.rerun()
    st.stop()

active_phase = render_sidebar(engine)
st.title(t("app_title"))


# =============================================================================
# FASE 1: BASE DE CONOCIMIENTO (CARGA, VALIDACIÓN, VERIFICACIÓN Y CERTIFICACIÓN)
# =============================================================================

if active_phase == PHASE_KEYS[0]:
    st.subheader(t("phase1_subheader"))
    st.caption(t("phase1_caption"))

    col_src, col_res = st.columns([1.1, 1.4])

    with col_src:
        with st.container(border=True):
            source_mode = st.radio(
                t("spec_source"),
                options=["workspace", "upload"],
                format_func=lambda m: t(f"spec_source_{m}"),
                horizontal=True,
            )

            selected_path: Path | None = None
            uploaded_file = None
            if source_mode == "workspace":
                spec_paths = list_available_specs()
                if spec_paths:
                    labels = [str(p.relative_to(ROOT_DIR)) for p in spec_paths]
                    default_i = next(
                        (i for i, lbl in enumerate(labels) if "adquisicion_producto_completo" in lbl),
                        0,
                    )
                    chosen_lbl = st.selectbox(t("select_yaml_spec"), labels, index=default_i)
                    selected_path = ROOT_DIR / chosen_lbl
                else:
                    st.warning(t("no_yaml_found"))
            else:
                uploaded_file = st.file_uploader(t("upload_yaml_label"), type=["yaml", "yml"])

            if st.button(t("certify_btn"), type="primary", use_container_width=True):
                try:
                    if source_mode == "upload":
                        if uploaded_file is None:
                            st.warning(t("upload_yaml_warning"))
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
                    t(
                        "kb_pass",
                        name=payload["name"],
                        formalism_type=payload["formalism_type"],
                        process_id=payload["process_id"],
                    )
                )
                if payload.get("soundness"):
                    s = payload["soundness"]
                    cp = payload["critical_path"]
                    k1, k2, k3, k4 = st.columns(4)
                    k1.metric(t("metric_states"), s["reachable_states"])
                    k2.metric(
                        t("metric_1safe"),
                        t("yes") if s["is_safe"] else t("no_k_safe", max_tokens=s["max_tokens"]),
                    )
                    k3.metric(t("metric_dead_trans"), len(s["dead_transitions"]))
                    k4.metric(t("metric_nominal_lead"), f"{cp['lead_time']:.1f} min")

                    if cp.get("critical_transitions"):
                        st.caption(
                            t(
                                "caption_critical_path",
                                path=" → ".join(cp["critical_transitions"]),
                            )
                        )
                    if s.get("p_invariants"):
                        st.caption(
                            t(
                                "caption_p_invariants",
                                invariants=", ".join(f"`{inv}`" for inv in s["p_invariants"]),
                            )
                        )
                if payload.get("warnings"):
                    for w in payload["warnings"]:
                        st.warning(w)
            elif status_code == "FAIL_SOUNDNESS":
                st.error(t("kb_fail_soundness"))
                for e in payload["errors"]:
                    st.write(f"- {e}")
                with st.expander(t("inspect_soundness_diag")):
                    st.json(payload["soundness"])
            elif status_code == "FAIL_SCT":
                st.error(t("kb_fail_sct"))
                for e in payload["errors"]:
                    st.write(f"- {e}")
            elif status_code == "FAIL_VALIDATION":
                st.error(t("kb_fail_validation", level=payload["level"]))
                for e in payload["errors"]:
                    st.write(f"- {e}")
            else:
                st.error(t("kb_fail_other", error=payload["errors"][0]))
        else:
            st.info(t("kb_select_info"))

    st.divider()
    st.subheader(t("certified_models_subheader"))
    certified_models = engine.list_process_definitions()
    if certified_models:
        st.dataframe(certified_models, use_container_width=True, hide_index=True)
    else:
        st.info(t("no_certified_models"))


# =============================================================================
# FASE 2: GESTIÓN DE ÓRDENES (INSTANCIACIÓN Y REANUDACIÓN DESDE MYSQL)
# =============================================================================

elif active_phase == PHASE_KEYS[1]:
    st.subheader(t("phase2_subheader"))
    certified_models = engine.list_process_definitions()
    persisted_orders = engine.list_orders(limit=100)

    col_spawn, col_resume = st.columns(2)

    with col_spawn:
        with st.container(border=True):
            st.markdown(t("spawn_new_order_hdr"))
            if not certified_models:
                st.info(t("certify_first_info"))
            else:
                models_by_id = {int(m["id"]): m for m in certified_models}
                chosen_proc_id = st.selectbox(
                    t("certified_proc_def_label"),
                    options=list(models_by_id.keys()),
                    format_func=lambda mid: (
                        f"#{models_by_id[mid]['id']} | {models_by_id[mid]['name']} "
                        f"({models_by_id[mid]['formalism_type']}) v{models_by_id[mid]['version']}"
                    ),
                )

                active_parents_by_id = {
                    int(o["id"]): o
                    for o in persisted_orders
                    if o["status"] == OrderStatus.ACTIVE
                }
                parent_ids: list[int | None] = [None] + list(active_parents_by_id.keys())
                chosen_parent_id = st.selectbox(
                    t("optional_parent_label"),
                    options=parent_ids,
                    format_func=lambda pid: (
                        t("parent_none_opt")
                        if pid is None
                        else f"#{active_parents_by_id[pid]['id']} | {active_parents_by_id[pid]['process_name']} ({active_parents_by_id[pid]['status']})"
                    ),
                )

                if st.button(t("spawn_and_open_btn"), type="primary", use_container_width=True):
                    new_order = engine.create_order(chosen_proc_id, parent_order_id=chosen_parent_id)
                    select_order_and_jump(int(new_order.id))

    with col_resume:
        with st.container(border=True):
            st.markdown(t("resume_order_hdr"))
            if not persisted_orders:
                st.info(t("no_persisted_orders_mysql"))
            else:
                orders_by_id = {int(o["id"]): o for o in persisted_orders}
                chosen_order_id = st.selectbox(
                    t("persisted_orders_label"),
                    options=list(orders_by_id.keys()),
                    format_func=lambda oid: (
                        f"#{orders_by_id[oid]['id']} | {orders_by_id[oid]['process_name']} "
                        f"({orders_by_id[oid]['formalism_type']}) [{orders_by_id[oid]['status']}]"
                        + (
                            t("parent_arrow_tag", parent_id=orders_by_id[oid]["parent_order_id"])
                            if orders_by_id[oid]["parent_order_id"]
                            else ""
                        )
                    ),
                )
                if st.button(t("resume_in_live_btn"), use_container_width=True):
                    select_order_and_jump(chosen_order_id)

    st.divider()
    st.subheader(t("all_persisted_orders_subheader"))
    if persisted_orders:
        display_orders = [
            {
                t("col_order_id"): o["id"],
                t("col_process"): o["process_name"],
                t("col_formalism"): o["formalism_type"],
                t("col_parent_order"): f"#{o['parent_order_id']}" if o["parent_order_id"] else "-",
                t("col_status"): o["status"],
                t("col_active_config"): str(o["current_config"]),
                t("col_updated_at"): o["updated_at"],
            }
            for o in persisted_orders
        ]
        st.dataframe(display_orders, use_container_width=True, hide_index=True)


# =============================================================================
# FASE 3: EJECUCIÓN EN VIVO, GRAPHVIZ Y DIAGNÓSTICO OPERATIVO
# =============================================================================

elif active_phase == PHASE_KEYS[2]:
    active_order_id: int | None = st.session_state.get("active_order_id")
    if active_order_id is None:
        st.info(t("no_active_order_info"))
        if st.button(t("go_to_phase2_btn"), type="primary"):
            st.session_state.nav_phase = PHASE_KEYS[1]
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
        parent_tag = (
            t("parent_tag", parent_id=order.parent_order_id)
            if order.parent_order_id
            else ""
        )
        m1.metric(t("metric_order_id"), f"#{order.id}{parent_tag}")
        m2.metric(t("metric_formalism"), formalism_label)
        m3.metric(t("metric_status"), str(order.status))
        if is_petri:
            nom_lt = diag_bundle["critical_path"]["lead_time"]
            real_s = diag_bundle["diagnostics"]["total_elapsed_seconds"]
            m4.metric(t("metric_nominal_real"), f"{nom_lt:.1f}m / {real_s:.1f}s")
        else:
            m4.metric(t("metric_current_state"), str(order.current_config.get("state", "-")))

        # Barra de traza acumulada y tarjeta de delta del último paso
        trace_syms = [h.symbol for h in order.history]
        trace_str = "  →  ".join(trace_syms) if trace_syms else t("trace_empty")
        st.markdown(
            f'<div class="trace-bar"><strong>{t("trace_label")}</strong> {trace_str}</div>',
            unsafe_allow_html=True,
        )

        last_step = st.session_state.get("last_step")
        render_last_step_card(last_step)
        if last_step and last_step.get("spawned_child_order_id"):
            child_id = int(last_step["spawned_child_order_id"])
            if st.button(t("jump_child_order_btn", child_id=child_id), type="secondary"):
                select_order_and_jump(child_id)

        if st.session_state.get("exec_error"):
            st.error(st.session_state.exec_error)

        # Espacio principal: diagrama Graphviz y tarjetas interactivas de disparo
        col_graph, col_ctrl = st.columns([1.65, 1])

        with col_graph:
            with st.container(border=True):
                gh, gt = st.columns([2, 1])
                gh.subheader(t("topology_title", name=humanize(model.name)))
                rankdir = gt.radio(
                    t("orientation_label"),
                    options=["TB", "LR"],
                    index=0 if is_petri else 1,
                    format_func=lambda d: (
                        t("orientation_vertical") if d == "TB" else t("orientation_horizontal")
                    ),
                    horizontal=True,
                    label_visibility="collapsed",
                )

                if is_petri:
                    dot = build_petri_dot(model, order.current_config, rankdir=rankdir, last_step=last_step)
                    st.caption(t("legend_petri"))
                else:
                    assert isinstance(model, (DFA, PDA))
                    dot = build_automaton_dot(
                        model,
                        order.current_config.get("state"),
                        rankdir=rankdir,
                        last_step=last_step,
                    )
                    st.caption(t("legend_automaton"))

                st.graphviz_chart(dot, use_container_width=True)

        with col_ctrl:
            sub_step, sub_batch = st.tabs([t("tab_step_by_step"), t("tab_batch_pattern")])

            with sub_step:
                if is_petri:
                    if model.is_accepted(order.current_config):
                        st.success(t("proper_completion_ok"))
                    elif model.is_deadlock(order.current_config):
                        st.error(t("deadlock_error"))

                    enabled_trans = (
                        model.get_enabled_transitions(order.current_config)
                        if order.status == OrderStatus.ACTIVE
                        else []
                    )
                    if enabled_trans:
                        for tr in enabled_trans:
                            with st.container(border=True):
                                dur_str = f" · {tr.nominal_duration:.0f}m" if tr.nominal_duration else ""
                                if st.button(
                                    f"{humanize(tr.name)}{dur_str}",
                                    key=f"fire_{tr.id}",
                                    type="primary",
                                    use_container_width=True,
                                ):
                                    try:
                                        step_res = engine.evolve_order(active_order_id, tr.trigger)
                                        st.session_state.last_step = step_res
                                        st.session_state.exec_error = None
                                        st.rerun()
                                    except WorkflowDomainError as err:
                                        st.session_state.exec_error = str(err)
                                        st.rerun()
                                badge = (
                                    f'<span class="badge-uc">{t("badge_uncontrollable")}</span>'
                                    if not tr.is_controllable
                                    else f'<span class="badge-ctrl">{t("badge_controllable")}</span>'
                                )
                                handoff = (
                                    f" &nbsp;|&nbsp; <code>{tr.sender_resource or '-'}</code> &rarr; "
                                    f"<code>{tr.receiver_resource or '-'}</code>"
                                    if (tr.sender_resource or tr.receiver_resource)
                                    else ""
                                )
                                st.markdown(
                                    f"<code>{tr.trigger}</code>{handoff} &nbsp; {badge}",
                                    unsafe_allow_html=True,
                                )
                    else:
                        st.info(t("no_enabled_transitions"))
                else:
                    st.write(t("current_state_md", state=order.current_config.get("state")))
                    if isinstance(model, PDA):
                        st.write(t("lifo_stack_md"), order.current_config.get("stack"))
                    if model.is_accepted(order.current_config):
                        st.success(t("accepted_formal_ok"))

                    enabled_ev = (
                        model.get_enabled_actions(order.current_config)
                        if order.status == OrderStatus.ACTIVE
                        else []
                    )
                    if enabled_ev:
                        for ev in enabled_ev:
                            if st.button(
                                t("trigger_btn", event=ev),
                                key=f"ev_{ev}",
                                type="primary",
                                use_container_width=True,
                            ):
                                try:
                                    step_res = engine.evolve_order(active_order_id, ev)
                                    st.session_state.last_step = step_res
                                    st.session_state.exec_error = None
                                    st.rerun()
                                except WorkflowDomainError as err:
                                    st.session_state.exec_error = str(err)
                                    st.rerun()
                    else:
                        st.info(t("no_enabled_events"))

                if order.status == OrderStatus.ACTIVE and model.is_accepted(order.current_config):
                    st.divider()
                    if st.button(t("close_accepted_order_btn"), use_container_width=True):
                        engine.close_order(active_order_id)
                        st.rerun()

            with sub_batch:
                st.caption(t("batch_caption"))
                with st.form("unified_batch_form"):
                    raw_pattern = st.text_area(
                        t("batch_sequence_label"),
                        placeholder="REQ_QUOTE -> STOCK_OK -> CLIENT_ACCEPT_STOCK -> RESERVE_PT -> PAYMENT_OK -> DELIVER_STOCK",
                        height=110,
                    )
                    run_batch_btn = st.form_submit_button(
                        t("execute_batch_btn"), type="primary", use_container_width=True
                    )

                if run_batch_btn:
                    ev_list = parse_batch_pattern(raw_pattern)
                    if not ev_list:
                        st.warning(t("batch_empty_warning"))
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
                        st.success(t("batch_accepted", steps=br["completed_steps"]))
                    elif not br["all_succeeded"]:
                        st.error(t("batch_blocked", failed_step=br["failed_step"], error=br["error"]))
                    else:
                        st.warning(t("batch_partial", steps=br["completed_steps"], status=br["status"]))

        # Pestañas inferiores a ancho completo: auditoría delta, diagnóstico CPM y marcado disperso
        st.divider()
        tab_audit, tab_diag, tab_marking = st.tabs(
            [
                t("tab_audit"),
                t("tab_diag"),
                t("tab_marking"),
            ]
        )

        with tab_audit:
            if order.history:
                audit_rows = [
                    {
                        t("col_step"): idx,
                        t("col_symbol"): h.symbol,
                        t("col_delta"): str(h.delta),
                        t("col_sender"): h.sender or "-",
                        t("col_receiver"): h.receiver or "-",
                        t("col_timestamp"): h.timestamp.isoformat(timespec="seconds"),
                    }
                    for idx, h in enumerate(order.history, start=1)
                ]
                st.dataframe(audit_rows, use_container_width=True, hide_index=True)
            else:
                st.caption(t("no_deltas_yet"))

        with tab_diag:
            if is_petri:
                cp = diag_bundle["critical_path"]
                dg = diag_bundle["diagnostics"]
                d1, d2, d3 = st.columns(3)
                d1.metric(t("metric_cpm_lead"), f"{cp['lead_time']:.1f} min")
                d2.metric(t("metric_real_elapsed"), f"{dg['total_elapsed_seconds']:.2f} s")
                d3.metric(t("metric_root_cause"), dg["primary_cause"])

                st.caption(
                    t(
                        "caption_bottleneck",
                        transition=dg["bottleneck_transition"] or t("none_value"),
                        duration=dg["total_nominal_duration"],
                    )
                )
                if dg["findings"]:
                    st.dataframe(dg["findings"], use_container_width=True, hide_index=True)
                if dg["active_watchdog_alerts"]:
                    st.warning(t("watchdog_alerts_warning"))
                    st.dataframe(dg["active_watchdog_alerts"], use_container_width=True, hide_index=True)
            else:
                c1, c2 = st.columns(2)
                c1.metric(t("metric_total_steps"), diag_bundle["total_steps"])
                c2.metric(t("metric_real_elapsed"), f"{diag_bundle['total_elapsed_seconds']:.2f} s")

        with tab_marking:
            st.json(order.current_config)
