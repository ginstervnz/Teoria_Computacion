"""
Validador en dos niveles (sintáctico y ontológico) para especificaciones YAML bilingües.

Niveles de validación aplicados antes de instanciar cualquier objeto de dominio:
  1. SYNTACTIC   : Gramática YAML, estructura de mapeo raíz, claves obligatorias y tipos.
  2. ONTOLOGICAL : Coherencia matemática e integridad referencial (disjunción P ∩ T = ∅,
                   bipartición de arcos, existencia de lugares/recursos, determinismo,
                   pertenencia a Q/Sigma/Gamma y validez de restricciones GMEC).
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal
import yaml

from unified_engine.domain.models import VALID_PLACE_TYPES, WorkflowDomainError

DetectedModelType = Literal["DFA", "PDA", "PETRI", "SUPERVISED_PETRI"]
ValidationLevel = Literal["SYNTACTIC", "ONTOLOGICAL"]

PLACE_TYPE_ALIASES: Mapping[str, str] = {
    "process": "process",
    "proceso": "process",
    "resource": "resource",
    "recurso": "resource",
    "monitor": "monitor",
}

GMEC_KEYS: tuple[str, ...] = (
    "constraints",
    "gmec_constraints",
    "restricciones_gmec",
    "supervisores_gmec",
)


class ValidationError(WorkflowDomainError):
    """Se lanza cuando una especificación YAML incumple el nivel sintáctico u ontológico."""

    def __init__(
        self,
        level: ValidationLevel,
        errors: list[str],
        warnings: list[str] | None = None,
    ) -> None:
        self.level: ValidationLevel = level
        self.errors: list[str] = list(errors)
        self.warnings: list[str] = list(warnings or ())
        bullet_list = "\n  - ".join(self.errors)
        super().__init__(f"[VALIDATION ERROR - {self.level}]\n  - {bullet_list}")


@dataclass(frozen=True)
class ValidationReport:
    """Resultado de validación con la especificación normalizada lista para instanciación."""

    detected_type: DetectedModelType
    normalized_spec: dict[str, Any]
    warnings: list[str] = field(default_factory=list)


class WorkflowValidator:
    """Validador estructural (sintáctico) y semántico (ontológico) para especificaciones YAML."""

    @classmethod
    def validate_file(cls, yaml_path: str | Path) -> ValidationReport:
        path = Path(yaml_path)
        if not path.is_file():
            raise ValidationError("SYNTACTIC", [f"YAML file not found: '{path}'."])
        content = path.read_text(encoding="utf-8")
        return cls.validate_yaml(content, source_name=path.stem)

    @classmethod
    def validate_yaml(
        cls,
        yaml_content: str,
        source_name: str = "workflow_model",
    ) -> ValidationReport:
        try:
            raw_spec = yaml.safe_load(yaml_content)
        except yaml.YAMLError as exc:
            raise ValidationError("SYNTACTIC", [f"Malformed YAML syntax/indentation: {exc}"]) from exc

        if not isinstance(raw_spec, Mapping):
            raise ValidationError(
                "SYNTACTIC",
                ["Root YAML document must be a key-value mapping (dict)."],
            )

        return cls.validate_dict(raw_spec, source_name=source_name)

    @classmethod
    def validate_dict(
        cls,
        spec: Mapping[str, Any],
        source_name: str = "workflow_model",
    ) -> ValidationReport:
        detected = cls.detect_model_type(spec)
        warnings: list[str] = []

        if detected in ("PETRI", "SUPERVISED_PETRI"):
            normalized = cls._validate_petri_syntactic(spec, detected, source_name, warnings)
            cls._validate_petri_ontological(normalized, warnings)
        else:
            is_pda = detected == "PDA"
            normalized = cls._validate_automata_syntactic(spec, is_pda, source_name, warnings)
            cls._validate_automata_ontological(normalized, is_pda, warnings)

        return ValidationReport(
            detected_type=detected,
            normalized_spec=normalized,
            warnings=warnings,
        )

    @staticmethod
    def detect_model_type(spec: Mapping[str, Any]) -> DetectedModelType:
        """Autodetecta DFA, PDA, PetriNet o SupervisedPetriNet según las claves bilingües del YAML."""
        is_petri = any(
            k in spec
            for k in ("places", "lugares", "transiciones_petri", "arcs", "arcos")
        )
        if is_petri:
            has_gmec = any(bool(spec.get(k)) for k in GMEC_KEYS)
            return "SUPERVISED_PETRI" if has_gmec else "PETRI"

        is_pda = any(
            k in spec
            for k in (
                "stack_alphabet",
                "alfabeto_pila",
                "initial_stack_symbol",
                "simbolo_inicial_pila",
                "transiciones_pda",
            )
        )
        return "PDA" if is_pda else "DFA"

    @staticmethod
    def _extract_identity(spec: Mapping[str, Any], fallback: str) -> tuple[str, str]:
        res = spec.get("resource") or spec.get("recurso")
        explicit_id = spec.get("id") or spec.get("process") or spec.get("proceso")
        explicit_name = spec.get("name") or spec.get("nombre")

        if isinstance(res, Mapping):
            model_id = str(explicit_id or res.get("id") or fallback)
            model_name = str(explicit_name or res.get("name") or res.get("nombre") or model_id)
        elif res is not None:
            model_id = str(explicit_id or res)
            model_name = str(explicit_name or model_id)
        else:
            model_id = str(explicit_id or fallback)
            model_name = str(explicit_name or model_id)

        return model_id.strip(), model_name.strip()

    # =========================================================================
    # VALIDACIÓN SINTÁCTICA Y ONTOLÓGICA: DFA / PDA
    # =========================================================================

    @classmethod
    def _validate_automata_syntactic(
        cls,
        spec: Mapping[str, Any],
        is_pda: bool,
        source_name: str,
        warnings: list[str],
    ) -> dict[str, Any]:
        errors: list[str] = []
        model_id, model_name = cls._extract_identity(spec, source_name)
        if not model_id:
            errors.append("Model identifier ('id', 'process', or 'resource') cannot be empty.")

        init_state = spec.get("initial_state", spec.get("estado_inicial"))
        if not isinstance(init_state, str) or not init_state.strip():
            errors.append("Missing or non-string 'initial_state' / 'estado_inicial'.")

        raw_states = spec.get("states", spec.get("estados"))
        if raw_states is not None and not isinstance(raw_states, list):
            errors.append("'states' / 'estados' must be a list.")

        raw_ef = spec.get("final_states", spec.get("estados_finales"))
        if raw_ef is not None and not isinstance(raw_ef, (list, Mapping)):
            errors.append("'final_states' / 'estados_finales' must be a list or mapping.")

        raw_events = spec.get("events", spec.get("eventos", spec.get("alphabet", spec.get("alfabeto"))))
        if raw_events is not None:
            if not isinstance(raw_events, list) or len(raw_events) == 0:
                errors.append("'events' / 'eventos' must be a non-empty list when provided.")
            else:
                for idx, ev in enumerate(raw_events, start=1):
                    if isinstance(ev, Mapping):
                        if not ev.get("id"):
                            errors.append(f"Event #{idx} is missing required key 'id'.")
                        ctrl = ev.get("controllable", ev.get("controlable"))
                        if ctrl is not None and not isinstance(ctrl, bool):
                            errors.append(
                                f"Event '{ev.get('id', idx)}' controllability flag must be a boolean."
                            )
                    elif not isinstance(ev, str) or not ev.strip():
                        errors.append(f"Event #{idx} must be a non-empty string or mapping with 'id'.")

        raw_trans = spec.get(
            "transitions",
            spec.get("transiciones_pda", spec.get("transiciones")),
        )
        if not isinstance(raw_trans, list) or len(raw_trans) == 0:
            errors.append("Automaton requires a non-empty 'transitions' / 'transiciones' list.")
        else:
            for idx, tr in enumerate(raw_trans, start=1):
                if not isinstance(tr, Mapping):
                    errors.append(f"Transition #{idx} must be a mapping.")
                    continue
                src = tr.get("from", tr.get("de", tr.get("origen")))
                ev = tr.get("event", tr.get("evento", tr.get("trigger")))
                dst = tr.get("to", tr.get("a", tr.get("destino")))
                if not isinstance(src, str) or not src:
                    errors.append(f"Transition #{idx} is missing string 'from' / 'de'.")
                if not isinstance(ev, str) or not ev:
                    errors.append(f"Transition #{idx} is missing string 'event' / 'evento'.")
                if not isinstance(dst, str) or not dst:
                    errors.append(f"Transition #{idx} is missing string 'to' / 'a'.")

                if is_pda:
                    top = tr.get("stack_top", tr.get("tope_pila"))
                    if not isinstance(top, str) or not top:
                        errors.append(
                            f"PDA transition #{idx} requires string 'stack_top' / 'tope_pila'."
                        )
                    push_val = tr.get("push", tr.get("apilar", []))
                    if not isinstance(push_val, list) or not all(
                        isinstance(sym, str) and sym for sym in push_val
                    ):
                        errors.append(
                            f"PDA transition #{idx} 'push' / 'apilar' must be a list of non-empty strings."
                        )

        if is_pda:
            z0 = spec.get("initial_stack_symbol", spec.get("simbolo_inicial_pila"))
            gamma = spec.get("stack_alphabet", spec.get("alfabeto_pila"))
            if not isinstance(z0, str) or not z0.strip():
                errors.append(
                    "PDA requires non-empty string 'initial_stack_symbol' / 'simbolo_inicial_pila'."
                )
            if not isinstance(gamma, list) or len(gamma) == 0 or not all(
                isinstance(s, str) and s for s in gamma
            ):
                errors.append(
                    "PDA requires non-empty string list 'stack_alphabet' / 'alfabeto_pila'."
                )

        if errors:
            raise ValidationError("SYNTACTIC", errors, warnings)

        # Construye el diccionario canónico normalizado para el Nivel 2 (validación ontológica)
        states_declared = raw_states is not None
        states_list: list[str] = []
        marked_from_states: list[str] = []
        if isinstance(raw_states, list):
            for idx, st in enumerate(raw_states, start=1):
                if isinstance(st, Mapping):
                    sid = st.get("id")
                    if not isinstance(sid, str) or not sid:
                        errors.append(f"State #{idx} mapping must define a string 'id'.")
                        continue
                    states_list.append(sid)
                    if st.get("marked") is True or st.get("final") is True:
                        marked_from_states.append(sid)
                elif isinstance(st, str) and st:
                    states_list.append(st)
                else:
                    errors.append(f"State #{idx} must be a string or mapping with 'id'.")

        final_states: list[str] = list(marked_from_states)
        if isinstance(raw_ef, list):
            for f_item in raw_ef:
                if not isinstance(f_item, str) or not f_item:
                    errors.append("All entries in 'final_states' must be non-empty strings.")
                elif f_item not in final_states:
                    final_states.append(f_item)
        elif isinstance(raw_ef, Mapping):
            for key in ("exito", "falla", "success", "failure"):
                sub = raw_ef.get(key)
                if sub is not None:
                    if not isinstance(sub, list) or not all(isinstance(x, str) and x for x in sub):
                        errors.append(f"'estados_finales.{key}' must be a list of strings.")
                    else:
                        for x in sub:
                            if x not in final_states:
                                final_states.append(x)

        if errors:
            raise ValidationError("SYNTACTIC", errors, warnings)

        norm_transitions: list[dict[str, Any]] = []
        assert isinstance(raw_trans, list)
        for tr in raw_trans:
            entry: dict[str, Any] = {
                "from": str(tr.get("from", tr.get("de", tr.get("origen")))),
                "event": str(tr.get("event", tr.get("evento", tr.get("trigger")))),
                "to": str(tr.get("to", tr.get("a", tr.get("destino")))),
            }
            if is_pda:
                entry["stack_top"] = str(tr.get("stack_top", tr.get("tope_pila")))
                entry["push"] = [str(s) for s in tr.get("push", tr.get("apilar", []))]
            norm_transitions.append(entry)

        events_declared = raw_events is not None
        alphabet: list[str] = []
        controllable_events: list[str] = []
        if isinstance(raw_events, list):
            for ev in raw_events:
                if isinstance(ev, Mapping):
                    ev_id = str(ev["id"])
                    is_ctrl = bool(ev.get("controllable", ev.get("controlable", True)))
                else:
                    ev_id = str(ev)
                    is_ctrl = True
                alphabet.append(ev_id)
                if is_ctrl:
                    controllable_events.append(ev_id)

        return {
            "id": model_id,
            "name": model_name,
            "version": str(spec.get("version", "1.0")),
            "description": str(spec.get("description") or spec.get("descripcion") or ""),
            "states": states_list,
            "states_declared": states_declared,
            "initial_state": str(init_state),
            "final_states": final_states,
            "alphabet": alphabet,
            "events_declared": events_declared,
            "controllable_events": controllable_events if events_declared else None,
            "transitions": norm_transitions,
            "stack_alphabet": [
                str(s) for s in (spec.get("stack_alphabet", spec.get("alfabeto_pila")) or [])
            ],
            "initial_stack_symbol": (
                str(spec.get("initial_stack_symbol", spec.get("simbolo_inicial_pila")))
                if is_pda
                else None
            ),
        }

    @staticmethod
    def _validate_automata_ontological(
        norm: dict[str, Any],
        is_pda: bool,
        warnings: list[str],
    ) -> None:
        errors: list[str] = []
        q0: str = norm["initial_state"]
        final_states: list[str] = norm["final_states"]
        transitions: list[dict[str, Any]] = norm["transitions"]

        if norm["states_declared"]:
            raw_q: list[str] = norm["states"]
            if len(raw_q) != len(set(raw_q)):
                errors.append("Duplicate state identifiers declared in 'states' / 'estados'.")
            q_set = set(raw_q)
            if q0 not in q_set:
                errors.append(f"Initial state '{q0}' is not in declared state set Q.")
            for fs in final_states:
                if fs not in q_set:
                    errors.append(f"Final state '{fs}' is not in declared state set Q.")
            for idx, tr in enumerate(transitions, start=1):
                if tr["from"] not in q_set:
                    errors.append(f"Transition #{idx}: source state '{tr['from']}' is not in Q.")
                if tr["to"] not in q_set:
                    errors.append(f"Transition #{idx}: target state '{tr['to']}' is not in Q.")
        else:
            inferred = [q0] + final_states + [
                st for tr in transitions for st in (tr["from"], tr["to"])
            ]
            norm["states"] = list(dict.fromkeys(inferred))
            q_set = set(norm["states"])
            warnings.append(
                "State list 'states'/'estados' was omitted; inferred Q from q0, F, and transitions."
            )

        if not final_states:
            errors.append("Automaton must define at least one accepting/marked final state (F != empty).")

        if norm["events_declared"]:
            alpha: list[str] = norm["alphabet"]
            if len(alpha) != len(set(alpha)):
                errors.append("Duplicate event identifiers declared in 'events' / 'eventos'.")
            sigma = set(alpha)
            for idx, tr in enumerate(transitions, start=1):
                if tr["event"] not in sigma:
                    errors.append(
                        f"Transition #{idx}: event '{tr['event']}' is not declared in alphabet Sigma."
                    )
        else:
            inferred_alpha = list(dict.fromkeys(tr["event"] for tr in transitions))
            norm["alphabet"] = inferred_alpha
            norm["controllable_events"] = list(inferred_alpha)
            warnings.append("Event list 'events'/'eventos' was omitted; inferred Sigma from transitions.")

        # Verificación de determinismo sobre delta (pares (q, e) o tripletas (q, e, Z))
        seen_keys: set[tuple[str, ...]] = set()
        adjacency: dict[str, set[str]] = {s: set() for s in q_set}
        for idx, tr in enumerate(transitions, start=1):
            det_key = (
                (tr["from"], tr["event"], tr["stack_top"])
                if is_pda
                else (tr["from"], tr["event"])
            )
            if det_key in seen_keys:
                errors.append(
                    f"Determinism violation at transition #{idx}: duplicate rule for {det_key}."
                )
            seen_keys.add(det_key)
            if tr["from"] in adjacency:
                adjacency[tr["from"]].add(tr["to"])

        # Coherencia del alfabeto de pila Gamma y símbolo base Z0 para PDA
        if is_pda:
            raw_gamma: list[str] = norm["stack_alphabet"]
            if len(raw_gamma) != len(set(raw_gamma)):
                errors.append("Duplicate symbols declared in 'stack_alphabet' / 'alfabeto_pila'.")
            gamma = set(raw_gamma)
            z0 = norm["initial_stack_symbol"]
            if z0 not in gamma:
                errors.append(f"Initial stack symbol '{z0}' is not in stack alphabet Gamma.")
            for idx, tr in enumerate(transitions, start=1):
                if tr["stack_top"] not in gamma:
                    errors.append(
                        f"PDA transition #{idx}: stack_top '{tr['stack_top']}' is not in Gamma."
                    )
                for sym in tr["push"]:
                    if sym not in gamma:
                        errors.append(
                            f"PDA transition #{idx}: pushed symbol '{sym}' is not in Gamma."
                        )

        # Alcanzabilidad estructural desde q0 y detección de bloqueos (deadlocks en estados no finales)
        if q0 in q_set:
            visited: set[str] = {q0}
            queue: list[str] = [q0]
            while queue:
                curr = queue.pop(0)
                for nxt in adjacency.get(curr, ()):
                    if nxt not in visited:
                        visited.add(nxt)
                        queue.append(nxt)

            unreachable = q_set - visited
            if unreachable:
                warnings.append(f"Unreachable states from '{q0}': {sorted(unreachable)}.")

            final_set = set(final_states)
            for st in visited:
                if len(adjacency.get(st, ())) == 0 and st not in final_set:
                    errors.append(
                        f"Structural deadlock: reachable state '{st}' has no outgoing transitions and is not in F."
                    )

        if errors:
            raise ValidationError("ONTOLOGICAL", errors, warnings)

    # =========================================================================
    # VALIDACIÓN SINTÁCTICA Y ONTOLÓGICA: REDES DE PETRI / SCT
    # =========================================================================

    @classmethod
    def _validate_petri_syntactic(
        cls,
        spec: Mapping[str, Any],
        detected: DetectedModelType,
        source_name: str,
        warnings: list[str],
    ) -> dict[str, Any]:
        errors: list[str] = []
        model_id, model_name = cls._extract_identity(spec, source_name)
        if not model_id:
            errors.append("Petri Net identifier ('id', 'process', or 'resource') cannot be empty.")

        raw_places = spec.get("places", spec.get("lugares"))
        if not isinstance(raw_places, list) or len(raw_places) == 0:
            errors.append("Petri Net requires a non-empty 'places' / 'lugares' list.")

        raw_m0 = spec.get("initial_marking", spec.get("marcado_inicial"))
        if raw_m0 is not None and not isinstance(raw_m0, Mapping):
            errors.append("'initial_marking' / 'marcado_inicial' must be a mapping {place_id: tokens}.")

        raw_mf = spec.get("final_marking", spec.get("marcado_final"))
        if raw_mf is not None and not isinstance(raw_mf, Mapping):
            errors.append("'final_marking' / 'marcado_final' must be a mapping {place_id: tokens}.")

        raw_trans = spec.get(
            "transitions",
            spec.get("transiciones_petri", spec.get("transiciones")),
        )
        if not isinstance(raw_trans, list) or len(raw_trans) == 0:
            errors.append("Petri Net requires a non-empty 'transitions' / 'transiciones' list.")

        has_arcs_key = "arcs" in spec or "arcos" in spec
        raw_arcs = spec.get("arcs", spec.get("arcos"))
        if has_arcs_key and (not isinstance(raw_arcs, list) or len(raw_arcs) == 0):
            errors.append("'arcs' / 'arcos' must be a non-empty list when provided.")

        raw_resources = spec.get("resources", spec.get("recursos"))
        if raw_resources is not None and not isinstance(raw_resources, list):
            errors.append("'resources' / 'recursos' must be a list when provided.")

        raw_constraints: list[Any] = []
        for k in GMEC_KEYS:
            if k in spec and spec[k] is not None:
                if not isinstance(spec[k], list):
                    errors.append(f"'{k}' must be a list of GMEC constraint mappings.")
                else:
                    raw_constraints.extend(spec[k])

        if errors:
            raise ValidationError("SYNTACTIC", errors, warnings)

        # Valida la forma estructural de lugares, recursos, transiciones, arcos y monitores GMEC
        m0_map: dict[str, Any] = dict(raw_m0 or {})
        mf_map: dict[str, Any] = dict(raw_mf or {})
        resource_place_hints: set[str] = set()
        norm_resources: list[dict[str, Any]] = []
        resources_declared = raw_resources is not None

        if isinstance(raw_resources, list):
            for idx, res in enumerate(raw_resources, start=1):
                if isinstance(res, str) and res.strip():
                    r_id = res.strip()
                    resource_place_hints.add(r_id)
                    norm_resources.append(
                        {"id": r_id, "name": r_id, "resource_type": "equipment", "capacity": 1}
                    )
                elif isinstance(res, Mapping):
                    r_id_raw = res.get("id", res.get("codigo"))
                    if not isinstance(r_id_raw, str) or not r_id_raw.strip():
                        errors.append(f"Resource #{idx} must define a non-empty string 'id'.")
                        continue
                    r_id = r_id_raw.strip()
                    cap = res.get("capacity", res.get("capacidad", 1))
                    if isinstance(cap, bool) or not isinstance(cap, int):
                        errors.append(f"Resource '{r_id}' capacity must be an integer.")
                        continue
                    norm_resources.append(
                        {
                            "id": r_id,
                            "name": str(res.get("name") or res.get("nombre") or r_id),
                            "resource_type": str(
                                res.get("resource_type")
                                or res.get("type")
                                or res.get("tipo")
                                or "equipment"
                            ),
                            "capacity": cap,
                        }
                    )
                else:
                    errors.append(f"Resource #{idx} must be a string ID or mapping.")

        norm_places: list[dict[str, Any]] = []
        assert isinstance(raw_places, list)
        for idx, pl in enumerate(raw_places, start=1):
            if isinstance(pl, str) and pl.strip():
                p_id = pl.strip()
                p_type = "resource" if p_id in resource_place_hints else "process"
                init_tok = m0_map.get(p_id, 0)
                if isinstance(init_tok, bool) or not isinstance(init_tok, int):
                    errors.append(f"Initial tokens for place '{p_id}' must be an integer.")
                    continue
                norm_places.append(
                    {
                        "id": p_id,
                        "name": p_id,
                        "place_type": p_type,
                        "initial_tokens": init_tok,
                        "is_final": False,
                    }
                )
            elif isinstance(pl, Mapping):
                p_id_raw = pl.get("id")
                if not isinstance(p_id_raw, str) or not p_id_raw.strip():
                    errors.append(f"Place #{idx} must define a non-empty string 'id'.")
                    continue
                p_id = p_id_raw.strip()
                raw_ptype = str(
                    pl.get("place_type")
                    or pl.get("type")
                    or pl.get("tipo")
                    or ("resource" if p_id in resource_place_hints else "process")
                ).lower()
                mapped_type = PLACE_TYPE_ALIASES.get(raw_ptype, raw_ptype)
                if mapped_type not in VALID_PLACE_TYPES:
                    errors.append(
                        f"Place '{p_id}' has invalid place_type '{raw_ptype}' "
                        f"(expected process, resource, or monitor)."
                    )

                init_tok = pl.get("initial_tokens", pl.get("tokens_iniciales", m0_map.get(p_id, 0)))
                if isinstance(init_tok, bool) or not isinstance(init_tok, int):
                    errors.append(f"Place '{p_id}' initial_tokens must be an integer.")
                    continue

                is_fin = pl.get("is_final", pl.get("final", pl.get("marked", False)))
                if not isinstance(is_fin, bool):
                    errors.append(f"Place '{p_id}' final/is_final flag must be a boolean.")
                    continue

                norm_places.append(
                    {
                        "id": p_id,
                        "name": str(pl.get("name") or pl.get("nombre") or p_id),
                        "place_type": mapped_type,
                        "initial_tokens": init_tok,
                        "is_final": is_fin,
                    }
                )
            else:
                errors.append(f"Place #{idx} must be a string ID or mapping.")

        # Sincroniza capacidades inferidas de recursos a partir de initial_tokens cuando se declaran por nombre
        place_tok_lookup = {p["id"]: p["initial_tokens"] for p in norm_places}
        known_res_ids = {r["id"] for r in norm_resources}
        for r in norm_resources:
            if r["id"] in resource_place_hints and place_tok_lookup.get(r["id"], 0) > 1:
                r["capacity"] = place_tok_lookup[r["id"]]
        for p in norm_places:
            if p["place_type"] == "resource" and p["id"] not in known_res_ids:
                norm_resources.append(
                    {
                        "id": p["id"],
                        "name": p["name"],
                        "resource_type": "equipment",
                        "capacity": max(1, p["initial_tokens"]),
                    }
                )
                known_res_ids.add(p["id"])

        norm_transitions: list[dict[str, Any]] = []
        assert isinstance(raw_trans, list)
        for idx, tr in enumerate(raw_trans, start=1):
            if not isinstance(tr, Mapping):
                errors.append(f"Transition #{idx} must be a mapping.")
                continue
            t_id_raw = tr.get("id")
            if not isinstance(t_id_raw, str) or not t_id_raw.strip():
                errors.append(f"Transition #{idx} must define a non-empty string 'id'.")
                continue
            t_id = t_id_raw.strip()

            ctrl = tr.get("is_controllable", tr.get("controllable", tr.get("controlable", True)))
            if not isinstance(ctrl, bool):
                errors.append(f"Transition '{t_id}' controllability flag must be a boolean.")

            dur = tr.get(
                "nominal_duration",
                tr.get("duracion_nominal", tr.get("duracion", tr.get("duration", 0.0))),
            )
            if isinstance(dur, bool) or not isinstance(dur, (int, float)):
                errors.append(f"Transition '{t_id}' nominal_duration must be numeric.")

            raw_pre = tr.get("pre")
            raw_post = tr.get("post")
            if raw_pre is not None and not isinstance(raw_pre, Mapping):
                errors.append(f"Transition '{t_id}' 'pre' must be a mapping {{place_id: weight}}.")
            if raw_post is not None and not isinstance(raw_post, Mapping):
                errors.append(f"Transition '{t_id}' 'post' must be a mapping {{place_id: weight}}.")

            if not has_arcs_key and raw_pre is None and raw_post is None:
                errors.append(
                    f"Transition '{t_id}' must define 'pre'/'post' mappings when top-level 'arcs'/'arcos' is absent."
                )

            sender = tr.get(
                "sender_resource",
                tr.get("recurso_emisor", tr.get("emisor", tr.get("sender"))),
            )
            receiver = tr.get(
                "receiver_resource",
                tr.get("recurso_receptor", tr.get("receptor", tr.get("receiver"))),
            )
            target_trig = tr.get(
                "target_process_trigger",
                tr.get("trigger_proceso_destino", tr.get("proceso_destino_trigger")),
            )

            norm_transitions.append(
                {
                    "id": t_id,
                    "name": str(tr.get("name") or tr.get("nombre") or t_id),
                    "trigger": str(tr.get("trigger") or tr.get("evento") or t_id),
                    "pre": dict(raw_pre or {}),
                    "post": dict(raw_post or {}),
                    "sender_resource": str(sender) if sender is not None else None,
                    "receiver_resource": str(receiver) if receiver is not None else None,
                    "nominal_duration": float(dur) if isinstance(dur, (int, float)) else 0.0,
                    "is_controllable": bool(ctrl) if isinstance(ctrl, bool) else True,
                    "target_process_trigger": str(target_trig) if target_trig is not None else None,
                }
            )

        norm_arcs: list[dict[str, Any]] = []
        if isinstance(raw_arcs, list):
            for idx, arc in enumerate(raw_arcs, start=1):
                if not isinstance(arc, Mapping):
                    errors.append(f"Arc #{idx} must be a mapping.")
                    continue
                src = arc.get("from", arc.get("de", arc.get("origen")))
                dst = arc.get("to", arc.get("a", arc.get("destino")))
                w = arc.get("weight", arc.get("peso", 1))
                if not isinstance(src, str) or not src:
                    errors.append(f"Arc #{idx} is missing string 'from' / 'de'.")
                if not isinstance(dst, str) or not dst:
                    errors.append(f"Arc #{idx} is missing string 'to' / 'a'.")
                if isinstance(w, bool) or not isinstance(w, int):
                    errors.append(f"Arc #{idx} weight/peso must be an integer.")
                norm_arcs.append({"from": src, "to": dst, "weight": w})

        norm_constraints: list[dict[str, Any]] = []
        for idx, c in enumerate(raw_constraints, start=1):
            if not isinstance(c, Mapping):
                errors.append(f"GMEC constraint #{idx} must be a mapping.")
                continue
            c_id = c.get("id")
            weights = c.get("weights", c.get("pesos_L", c.get("pesos")))
            bound = c.get("bound", c.get("cota_b", c.get("cota")))
            if not isinstance(c_id, str) or not c_id.strip():
                errors.append(f"GMEC constraint #{idx} requires a non-empty string 'id'.")
            if not isinstance(weights, Mapping) or len(weights) == 0:
                errors.append(
                    f"GMEC constraint '{c_id or idx}' requires a non-empty 'weights' / 'pesos_L' mapping."
                )
            if isinstance(bound, bool) or not isinstance(bound, int):
                errors.append(
                    f"GMEC constraint '{c_id or idx}' requires an integer 'bound' / 'cota_b'."
                )
            norm_constraints.append(
                {
                    "id": str(c_id).strip() if isinstance(c_id, str) else "",
                    "weights": dict(weights) if isinstance(weights, Mapping) else {},
                    "bound": bound,
                    "description": str(c.get("description") or c.get("descripcion") or ""),
                }
            )

        if errors:
            raise ValidationError("SYNTACTIC", errors, warnings)

        return {
            "id": model_id,
            "name": model_name,
            "model_type": detected,
            "version": str(spec.get("version", "1.0")),
            "description": str(spec.get("description") or spec.get("descripcion") or ""),
            "places": norm_places,
            "initial_marking_map": m0_map,
            "final_marking": mf_map,
            "transitions": norm_transitions,
            "arcs": norm_arcs,
            "resources": norm_resources,
            "resources_declared": resources_declared,
            "constraints": norm_constraints,
        }

    @staticmethod
    def _validate_petri_ontological(
        norm: dict[str, Any],
        warnings: list[str],
    ) -> None:
        errors: list[str] = []

        place_ids: list[str] = [p["id"] for p in norm["places"]]
        if len(place_ids) != len(set(place_ids)):
            errors.append("Duplicate place IDs found in 'places' / 'lugares'.")
        place_set = set(place_ids)
        place_types = {p["id"]: p["place_type"] for p in norm["places"]}

        for p in norm["places"]:
            if p["initial_tokens"] < 0:
                errors.append(
                    f"Place '{p['id']}' initial_tokens must be >= 0 (got {p['initial_tokens']})."
                )

        for p_id, tok in norm["initial_marking_map"].items():
            if p_id not in place_set:
                errors.append(
                    f"'initial_marking' / 'marcado_inicial' references unknown place '{p_id}'."
                )
            elif isinstance(tok, bool) or not isinstance(tok, int) or tok < 0:
                errors.append(f"Initial marking for place '{p_id}' must be a non-negative integer.")

        for p_id, tok in norm["final_marking"].items():
            if p_id not in place_set:
                errors.append(
                    f"'final_marking' / 'marcado_final' references unknown place '{p_id}'."
                )
            elif isinstance(tok, bool) or not isinstance(tok, int) or tok < 0:
                errors.append(f"Final marking for place '{p_id}' must be a non-negative integer.")

        trans_ids: list[str] = [t["id"] for t in norm["transitions"]]
        if len(trans_ids) != len(set(trans_ids)):
            errors.append("Duplicate transition IDs found in 'transitions' / 'transiciones'.")
        trans_set = set(trans_ids)

        overlap_pt = place_set & trans_set
        if overlap_pt:
            errors.append(
                f"Disjointness violation (P intersect T != empty): shared IDs {sorted(overlap_pt)}."
            )

        res_ids = [r["id"] for r in norm["resources"]]
        if len(res_ids) != len(set(res_ids)):
            errors.append("Duplicate resource IDs found in 'resources' / 'recursos'.")
        res_set = set(res_ids)
        for r in norm["resources"]:
            if r["capacity"] < 1:
                errors.append(f"Resource '{r['id']}' capacity must be >= 1 (got {r['capacity']}).")

        # Valida mapas dispersos pre/post y referencias a recursos emisor/receptor en cada transición
        trans_by_id = {t["id"]: t for t in norm["transitions"]}
        for t in norm["transitions"]:
            tid = t["id"]
            if t["nominal_duration"] < 0:
                errors.append(f"Transition '{tid}' nominal_duration cannot be negative.")

            for direction in ("pre", "post"):
                for p_id, w in t[direction].items():
                    if p_id not in place_set:
                        errors.append(
                            f"Transition '{tid}' {direction}-arc references undefined place '{p_id}'."
                        )
                    elif isinstance(w, bool) or not isinstance(w, int) or w <= 0:
                        errors.append(
                            f"Transition '{tid}' {direction}-arc weight for '{p_id}' must be an integer > 0."
                        )

            for role_key in ("sender_resource", "receiver_resource"):
                ref_res = t[role_key]
                if ref_res is not None and ref_res not in res_set:
                    errors.append(
                        f"Transition '{tid}' {role_key} '{ref_res}' is not declared in 'resources' / 'recursos'."
                    )

        # Valida bipartición estricta (P x T) U (T x P) de la lista de arcos y los pliega en pre/post dispersos
        for idx, arc in enumerate(norm["arcs"], start=1):
            src, dst, w = arc["from"], arc["to"], arc["weight"]
            if w <= 0:
                errors.append(f"Arc #{idx} ('{src}' -> '{dst}') weight must be > 0 (got {w}).")
                continue

            if src in place_set and dst in trans_set:
                trans_by_id[dst]["pre"][src] = trans_by_id[dst]["pre"].get(src, 0) + w
            elif src in trans_set and dst in place_set:
                trans_by_id[src]["post"][dst] = trans_by_id[src]["post"].get(dst, 0) + w
            elif src in place_set and dst in place_set:
                errors.append(
                    f"Arc #{idx} ('{src}' -> '{dst}') violates Petri Net bipartiteness (Place -> Place)."
                )
            elif src in trans_set and dst in trans_set:
                errors.append(
                    f"Arc #{idx} ('{src}' -> '{dst}') violates Petri Net bipartiteness (Transition -> Transition)."
                )
            else:
                missing = [n for n in (src, dst) if n not in place_set and n not in trans_set]
                errors.append(
                    f"Arc #{idx} ('{src}' -> '{dst}') references undefined node(s): {missing}."
                )

        # Verifica que ninguna transición quede aislada sin arcos de entrada ni salida
        for t in norm["transitions"]:
            if not t["pre"] and not t["post"]:
                errors.append(
                    f"Transition '{t['id']}' is disconnected (both 'pre' and 'post' are empty)."
                )

        # Exige al menos una condición de aceptación (lugar final o marcado objetivo explícito)
        has_final_place = any(p["is_final"] for p in norm["places"])
        has_final_marking = any(v > 0 for v in norm["final_marking"].values())
        if not has_final_place and not has_final_marking:
            errors.append(
                "Petri Net must declare at least one final place ('final: true') or non-empty 'final_marking'."
            )

        # Valida integridad referencial de las restricciones GMEC (solo lugares de planta)
        seen_c_ids: set[str] = set()
        for c in norm["constraints"]:
            cid = c["id"]
            if cid in seen_c_ids:
                errors.append(f"Duplicate GMEC constraint ID '{cid}'.")
            seen_c_ids.add(cid)
            if cid in place_set or cid in trans_set:
                errors.append(
                    f"GMEC monitor ID '{cid}' collides with an existing place or transition."
                )
            if c["bound"] < 0:
                errors.append(f"GMEC constraint '{cid}' bound must be >= 0 (got {c['bound']}).")

            non_zero_count = 0
            for p_id, w in c["weights"].items():
                if p_id not in place_set:
                    errors.append(
                        f"GMEC constraint '{cid}' references undefined place '{p_id}'."
                    )
                elif place_types.get(p_id) == "monitor":
                    errors.append(
                        f"GMEC constraint '{cid}' cannot reference another monitor place '{p_id}'."
                    )
                elif isinstance(w, bool) or not isinstance(w, int):
                    errors.append(
                        f"GMEC constraint '{cid}' weight for '{p_id}' must be an integer."
                    )
                elif w != 0:
                    non_zero_count += 1

            if non_zero_count == 0:
                errors.append(
                    f"GMEC constraint '{cid}' must have at least one non-zero weight."
                )

        if errors:
            raise ValidationError("ONTOLOGICAL", errors, warnings)
