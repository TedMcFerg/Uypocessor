"""Disposable v7 relation trials. No approval, installation or retry of a failed call."""
from __future__ import annotations

from dataclasses import dataclass
import json
from typing import TYPE_CHECKING
import uuid

from . import relation_generator as gen
from .evaluator import (
    BoundMethod, RelationDef, UypoRecord, UypoStall, stable_ids, to_plain_data, uypo_equals,
    _BreakSignal, _SkipSignal,
)
from .relation_discovery import visible_functions
from .uypo_writer import format_node

if TYPE_CHECKING:
    from .processor import Processor


class ValidationError(ValueError):
    """Invalid or stale inputs cannot produce evidence."""


@dataclass(frozen=True)
class Check:
    candidate_id: str
    trial_id: str
    kind: str
    passed: bool
    evidence_id: str

    def to_dict(self):
        return {"Candidate_ID": self.candidate_id, "Trial_ID": self.trial_id,
                "Kind": self.kind, "Passed": self.passed, "Evidence_ID": self.evidence_id}


@dataclass(frozen=True)
class Trial:
    candidate_id: str
    trial_id: str
    checks: tuple[Check, ...]
    evidence: str  # Canonical JSON, immutable even when a test returns a list or record.

    def verify_evidence(self, candidate: gen.Candidate) -> bool:
        """Detect missing, modified or mixed evidence. This does not authenticate a reviewer."""
        if (self.candidate_id != candidate.candidate_id or not self.trial_id
                or tuple(c.kind for c in self.checks) != candidate.required_checks):
            return False
        try:
            evidence = json.loads(self.evidence)
            digest = gen._digest(evidence)
            return (evidence["candidate_id"] == self.candidate_id
                    and evidence["trial_id"] == self.trial_id
                    and set(evidence["outcomes"]) == set(candidate.required_checks)
                    and all(c.trial_id == self.trial_id and c.candidate_id == self.candidate_id
                            and c.passed is evidence["outcomes"][c.kind]
                            and c.evidence_id == gen._digest([digest, c.kind]) for c in self.checks))
        except (ValueError, TypeError, KeyError, RecursionError):
            return False

    @property
    def next_step(self):
        if not self.checks or any(not c.passed for c in self.checks):
            return "Revise"
        return "Request_Review"

    def to_dict(self):
        return dict(candidate_id=self.candidate_id, trial_id=self.trial_id,
                    checks=[c.to_dict() for c in self.checks],
                    evidence=json.loads(self.evidence), next_step=self.next_step)


def _verify(processor, candidate):
    """Reconstruct the contract and canonical source without consulting a model."""
    if not isinstance(candidate, gen.Candidate) or not isinstance(candidate.request, gen.RelationRequest):
        raise ValidationError("Expected a generated Candidate.")
    req = candidate.request
    origin = candidate.origin
    if not isinstance(origin, str) or not (origin == "Human" or (
            origin.startswith("Ollama/") and origin[7:].strip() and len(origin) <= 263)):
        raise ValidationError("Unknown candidate origin.")
    try:
        draft = gen.generate_relation(processor, processor.last_relation_miss, source=candidate.source,
                                      intent=req.intent, example=req.example,
                                      counterexample=req.counterexample, max_effect=req.max_effect)
    except gen.GenerationError as exc:
        raise ValidationError(str(exc)) from exc
    expected = gen._identify(draft.request, draft.source, origin, draft.effect, draft.base_revision,
                             draft.context_id, draft.required_checks)
    if type(candidate.base_revision) is not int or candidate != expected:
        raise ValidationError("Candidate identity or workspace context no longer matches.")


def _audit(processor, candidate, decl, receiver):
    """Extend the generator's closed syntax subset to every reachable helper."""
    ws = processor.workspace
    fields = processor.loader.evaluator._collect_struct_fields(receiver.struct_def)
    methods = {"Self." + name: ws.resolve_relation(receiver.struct_def, name)
               for _, name in ws.relations if name not in fields}
    checked = set()

    def inspect_call(name, op):
        if op is None:
            if name == "Format":
                raise gen.GenerationError("Dynamic format strings are outside the trial subset.")
            return
        if id(op) in checked:
            return
        checked.add(id(op))
        if (op.effects not in (("Read",), ("Pure",)) or op.external_caps
                or any(p.default is not None for p in op.decl.params)):
            raise gen.GenerationError(f"Unsupported effect or default in {name}.")
        audit(op.decl, op.env, op.effects[0], isinstance(op, RelationDef))

    def audit(body, env, effect, method):
        ops = {format_node(alias): fn for alias, fn in visible_functions(env)}
        if method:
            ops.update({k: v for k, v in methods.items() if v})
        gen._screen_body(body, effect, {"fields": fields if method else {}}, ops, env,
                         inspect_call=inspect_call)

    audit(decl, ws.root_env, candidate.effect, True)


def _value(v):
    """Fixtures contain data only. Never parse user input as a test program."""
    if isinstance(v, list):
        return [_value(x) for x in v]
    if isinstance(v, dict) and all(isinstance(k, str) for k in v):
        return UypoRecord({k: _value(x) for k, x in v.items()})
    if v is None or type(v) in (str, int, float, bool):
        return v
    raise ValidationError("Expected a JSON value.")


def _matches(ev, value, annotation):
    for option in annotation.options:
        if value is None and option.nullable:
            return True
        if ev._check_is_type(value, option.name):
            if not option.type_args:
                return True
            if (option.name == "List" and len(option.type_args) == 1
                    and all(_matches(ev, x, option.type_args[0]) for x in value)):
                return True
    return False


def _fixture(ev, receiver, decl, case):
    if (not isinstance(case, dict) or set(case) - {"args", "fields", "expected"}
            or "expected" not in case or not isinstance(case.get("fields", {}), dict)):
        raise ValidationError("Use expected, optional args and optional receiver fields.")
    params = decl.params
    args = case.get("args", [])
    if isinstance(args, list) and len(args) == len(params):
        args = {p.name: v for p, v in zip(params, args)}
    if not isinstance(args, dict) or set(args) != {p.name for p in params}:
        raise ValidationError("Supply all arguments by position or by name.")
    values = [_value(args[p.name]) for p in params]
    for p, value in zip(params, values):
        if not _matches(ev, value, p.type_expr):
            raise ValidationError(f"Invalid argument type for {p.name}.")
    schema = ev._collect_struct_fields(receiver.struct_def)
    overrides = {}
    for name, raw in case.get("fields", {}).items():
        value = _value(raw)
        if name not in schema or not _matches(ev, value, schema[name].type_expr):
            raise ValidationError(f"Unknown field or invalid value for {name}.")
        overrides[name] = value
    return values, overrides, _value(case["expected"])


def _state(ws, args):
    """Hash the registry and bindings, including alias targets and snapshot contents."""
    envs = {"": ws.root_env, **{name: m.env for name, m in ws.modules.items()}}
    return gen._digest(to_plain_data({
        "bindings": {name: env.bindings for name, env in envs.items()},
        "instances": ws.instances, "snapshots": {k: s.fields for k, s in ws.snapshots.items()},
        "structures": ws.structures, "relations": ws.relations, "arguments": args,
        "emitted": ws.host.emitted, "proposals": ws.proposals,
        "productive_stalls": ws.productive_stalls,
    }))


def _probe(processor, candidate, program, case, alternate=None):
    loader = processor._preview_loader()
    ev, ws = loader.evaluator, loader.workspace
    receiver = ws.instances[processor.last_relation_miss.resolution.receiver_id]
    member = candidate.request.member
    if member in receiver.fields or ws.resolve_relation(receiver.struct_def, member):
        raise ValidationError("Relation collision during replay.")
    decl, = program.statements
    args, overrides, expected = _fixture(ev, receiver, decl, case)
    if alternate is not None:
        # Hold the arguments fixed, swap the fixture state and change receiver identity.
        _, overrides, _ = _fixture(ev, receiver, decl, alternate)
        del ws.instances[receiver.instance_id]
        receiver.instance_id = uuid.uuid5(uuid.NAMESPACE_URL, candidate.candidate_id).hex
        ws.instances[receiver.instance_id] = receiver
    receiver.fields.update(overrides)
    with stable_ids(candidate.candidate_id[:32]):
        op = ev.eval_program(program)
        if not isinstance(op, RelationDef) or ws.resolve_relation(receiver.struct_def, member) is not op:
            raise ValidationError("Declaration did not resolve on the trial receiver.")
        before = _state(ws, args)
        try:
            result = ev.call_callable(BoundMethod(receiver, member), args)
            if isinstance(result, UypoStall):
                observation = {"stall": result.reason}
            else:
                observation = {"value": to_plain_data(result), "type": ev._value_type_name(result),
                               "typed": _matches(ev, result, decl.return_type),
                               "matches": uypo_equals(result, expected)}
            gen._digest(observation)
        except (_BreakSignal, _SkipSignal):
            observation = {"stall": "Invalid_Control_Flow"}
        except (ArithmeticError, LookupError, TypeError, ValueError, RecursionError) as exc:
            observation = {"error": type(exc).__name__}
        return dict(observation=observation, before=before, after=_state(ws, args))


def _check_property(processor, candidate, program, decl, prop_spec):
    """Run one deterministic property-based check in isolated preview workspaces.

    Supported property kinds:
    - ``{"name": ..., "kind": "always_typed", "cases": [{"fields": ..., "args": ...}, ...]}``
    - ``{"name": ..., "kind": "monotonic_bool", "cases": [...]}`` (False -> True non-decreasing sequence)
    - ``{"name": ..., "kind": "monotonic_number", "cases": [...]}`` (non-decreasing numeric outputs)
    - ``{"name": ..., "kind": "symmetric", "pairs": [[case_a, case_b], ...]}`` (f(a) == f(b))
    - ``{"name": ..., "kind": "non_negative", "cases": [...]}`` (numeric output >= 0)
    """
    if not isinstance(prop_spec, dict) or not isinstance(prop_spec.get("kind"), str):
        raise ValidationError("Property test must be a dict with 'kind'.")
    kind = prop_spec["kind"]
    name = str(prop_spec.get("name") or kind)

    def eval_case(raw_case):
        probe_case = {"fields": raw_case.get("fields", {}), "args": raw_case.get("args", []), "expected": None}
        row = _probe(processor, candidate, program, probe_case)
        return row

    if kind == "symmetric":
        pairs = prop_spec.get("pairs")
        if not isinstance(pairs, list) or not pairs:
            raise ValidationError("Symmetric property requires nonempty 'pairs'.")
        obs_rows = []
        passed = True
        for pair in pairs:
            if not isinstance(pair, list) or len(pair) != 2:
                raise ValidationError("Each symmetric pair must have 2 cases.")
            ra, rb = eval_case(pair[0]), eval_case(pair[1])
            obs_rows.append({"a": ra, "b": rb})
            va, vb = ra["observation"], rb["observation"]
            if (ra["before"] != ra["after"] or rb["before"] != rb["after"]
                    or not va.get("typed") or not vb.get("typed")
                    or va.get("value") != vb.get("value")):
                passed = False
        return {"name": name, "kind": kind, "passed": passed, "rows": obs_rows}

    cases = prop_spec.get("cases")
    if not isinstance(cases, list) or not cases:
        raise ValidationError(f"Property {kind!r} requires nonempty 'cases'.")
    rows = [eval_case(c) for c in cases]
    no_mut = all(r["before"] == r["after"] for r in rows)
    all_typed = all(r["observation"].get("typed", False) for r in rows)
    vals = [r["observation"].get("value") for r in rows]

    if kind == "always_typed":
        ok = no_mut and all_typed
    elif kind == "monotonic_bool":
        ok = no_mut and all_typed and all(isinstance(v, bool) for v in vals) and all(
            (not vals[i]) or vals[i + 1] for i in range(len(vals) - 1)
        )
    elif kind == "monotonic_number":
        ok = no_mut and all_typed and all(isinstance(v, (int, float)) and not isinstance(v, bool) for v in vals) and all(
            vals[i] <= vals[i + 1] for i in range(len(vals) - 1)
        )
    elif kind == "non_negative":
        ok = no_mut and all_typed and all(
            isinstance(v, (int, float)) and not isinstance(v, bool) and v >= 0 for v in vals
        )
    else:
        raise ValidationError(f"Unsupported property test kind: {kind!r}")
    return {"name": name, "kind": kind, "passed": ok, "rows": rows}


def validate_relation(processor: Processor, candidate: gen.Candidate, *, example: dict,
                      counterexample: dict, boundaries: list[dict] | tuple[dict, ...] = (),
                      properties: list[dict] | tuple[dict, ...] = ()) -> Trial:
    """Check a generated candidate against independent, explicit JSON fixtures, boundaries, and properties."""
    processor._review_receipt = None
    _verify(processor, candidate)
    parsed = processor.parser.parse(candidate.source, mode="Strict")
    decl, = parsed.program.statements
    receiver = processor.workspace.instances[processor.last_relation_miss.resolution.receiver_id]
    ev = processor.loader.evaluator
    cases = [example, counterexample]
    boundary_list = list(boundaries or ())
    property_list = list(properties or ())
    try:
        a, b = [_fixture(ev, receiver, decl, case) for case in cases]
        for bcase in boundary_list:
            if not isinstance(bcase, dict):
                raise ValidationError("Each boundary fixture must be a JSON object.")
            _fixture(ev, receiver, decl, {k: v for k, v in bcase.items() if k != "label"})
        cases = json.loads(json.dumps(cases, allow_nan=False))
        boundary_list = json.loads(json.dumps(boundary_list, allow_nan=False))
        property_list = json.loads(json.dumps(property_list, allow_nan=False))
    except (TypeError, ValueError, RecursionError) as exc:
        raise ValidationError(str(exc)) from exc
    if (uypo_equals(a[0], b[0]) and uypo_equals(UypoRecord(receiver.fields | a[1]),
                                               UypoRecord(receiver.fields | b[1]))):
        raise ValidationError("Provide two distinct test inputs.")
    if uypo_equals(a[2], b[2]):
        raise ValidationError("Provide contrasting expected results.")

    trial_id = uuid.uuid4().hex
    passed = dict.fromkeys(candidate.required_checks, False)
    passed.update(Single_Declaration=True, Signature=True, No_Collision=True)
    evidence = dict(candidate_id=candidate.candidate_id, trial_id=trial_id, fixtures=cases)
    if boundary_list:
        evidence["boundaries"] = boundary_list
    if property_list:
        evidence["properties"] = property_list
    try:
        _audit(processor, candidate, decl, receiver)
    except (gen.GenerationError, RecursionError) as exc:
        evidence["blocked"] = str(exc) or "Helper graph too deep."
    else:
        passed["Effects"] = True

        def run():
            rows = [_probe(processor, candidate, parsed.program, case) for case in cases]
            if candidate.effect == "Pure":
                rows.extend(_probe(processor, candidate, parsed.program, case, other)
                            for case, other in zip(cases, reversed(cases)))
            return rows

        try:
            first, replay = run(), run()
            boundary_first = [
                _probe(processor, candidate, parsed.program, {k: v for k, v in bc.items() if k != "label"})
                for bc in boundary_list
            ]
            boundary_replay = [
                _probe(processor, candidate, parsed.program, {k: v for k, v in bc.items() if k != "label"})
                for bc in boundary_list
            ]
            prop_first = [_check_property(processor, candidate, parsed.program, decl, ps) for ps in property_list]
            prop_replay = [_check_property(processor, candidate, parsed.program, decl, ps) for ps in property_list]
        except ValueError as exc:
            raise ValidationError(str(exc)) from exc
        evidence.update(first=first, replay=replay)
        if boundary_list:
            evidence.update(boundary_first=boundary_first, boundary_replay=boundary_replay)
        if property_list:
            evidence.update(property_first=prop_first, property_replay=prop_replay)
        replay_ok = (
            gen._digest(first) == gen._digest(replay)
            and gen._digest(boundary_first) == gen._digest(boundary_replay)
            and gen._digest(prop_first) == gen._digest(prop_replay)
        )
        passed["Replay"] = replay_ok
        passed["No_Mutation"] = (
            all(r["before"] == r["after"] for r in first + replay + boundary_first + boundary_replay)
        )
        for index, kind in enumerate(("Example", "Counterexample")):
            results = [rows[index]["observation"] for rows in (first, replay)]
            passed[kind] = all(r.get("matches", False) for r in results)
            passed["Signature"] &= all(r.get("typed", False) for r in results)
        if boundary_list:
            b_ok = all(
                r["observation"].get("matches", False) and r["observation"].get("typed", False)
                for r in boundary_first + boundary_replay
            )
            passed["Example"] &= b_ok
            passed["Signature"] &= b_ok
        if property_list:
            p_ok = all(pr["passed"] for pr in prop_first + prop_replay)
            passed["Example"] &= p_ok
        if candidate.effect == "Pure":
            passed["Independent_Of_State"] = all(
                "value" in row["observation"] and row["observation"] == other["observation"]
                for rows in (first, replay) for row, other in zip(rows[:2], rows[2:]))
    _verify(processor, candidate)
    evidence["outcomes"] = passed
    digest = gen._digest(evidence)
    checks = tuple(Check(candidate.candidate_id, trial_id, kind, ok, gen._digest([digest, kind]))
                   for kind, ok in passed.items())
    trial = Trial(candidate.candidate_id, trial_id, checks,
                  json.dumps(evidence, sort_keys=True, allow_nan=False, separators=(",", ":")))
    if not trial.verify_evidence(candidate):
        raise ValidationError("Inconsistent trial evidence.")
    processor._remember_trial(candidate, trial)
    return trial
