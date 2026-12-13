"""Black-box v7 trials, plus fault injection at the evaluator boundary."""
from contextlib import redirect_stderr, redirect_stdout
from dataclasses import replace
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from uypocessor.__main__ import console
from uypocessor.evaluator import UypoEvaluator
from uypocessor.processor import Processor
from uypocessor.relation_validator import ValidationError

PROJECT = Path(__file__).resolve().parents[1] / "examples/greenhouse"
CALL = "Tank.Can_Water(6, 3)"
HEADER = "Relation Irrigation.Reservoir.Can_Water(Beds: Number, Per_Bed: Number) -> Boolean : Read"
SOURCE = HEADER + " { Self.Liters >= Garden.Required(Beds, Per_Bed) }"
CONTRACT = dict(intent="Check available water.", example="18 liters covers six beds at three liters.",
                counterexample="17 liters falls short.")
YES = dict(fields={"Liters": 18}, args=[6, 3], expected=True)
NO = dict(fields={"Liters": 17}, args={"Per_Bed": 3, "Beds": 6}, expected=False)
CASES = dict(example=YES, counterexample=NO)


class ValidationTests(unittest.TestCase):
    def open(self, project=PROJECT, db=":memory:"):
        return self.enterContext(Processor(project, db=db, language="7.0", mode="Open"))

    def draft(self, p, source=SOURCE):
        return p.generate_relation(p.execute(CALL), source=source, **CONTRACT)

    def test_review_matches_dictionary_and_live_workspace_is_unchanged(self):
        p = self.open()
        self.assertTrue(p.execute("Alias := Tank\nCheckpoint := Tank.Snapshot()").ok)
        candidate = self.draft(p)
        before = p.workspace
        revision = p.revision
        trial = p.validate_relation(candidate, **CASES)
        self.assertIs(before, p.workspace)
        self.assertIs(before.root_env.bindings["Alias"], before.root_env.bindings["Tank"])
        self.assertEqual(before.root_env.bindings["Alias"].fields["Liters"], 40)
        self.assertEqual(p.db.execute("SELECT COUNT(*) FROM uypo_programs").fetchone()[0], revision)
        self.assertEqual(trial.next_step, "Request_Review")
        self.assertEqual(tuple(c.kind for c in trial.checks), candidate.required_checks)
        self.assertEqual(len({c.evidence_id for c in trial.checks}), 8)
        self.assertEqual({c.trial_id for c in trial.checks}, {trial.trial_id})
        repeated = p.validate_relation(candidate, **CASES)
        self.assertNotEqual(repeated.trial_id, trial.trial_id)
        self.assertTrue({c.evidence_id for c in trial.checks}.isdisjoint(
            c.evidence_id for c in repeated.checks))

        def args(data):
            return ", ".join(f"{key} = {json.dumps(value) if not isinstance(value, bool) else value}"
                             for key, value in data.items())
        record = candidate.to_dict()
        request = record.pop("Request")
        checks = ", ".join(f"M.Check.New({args(c.to_dict())})" for c in trial.checks)
        result = p.execute(f'''Import Master_Dictionary@"7.0.0" as M
            R := M.Relation_Request.New({args(request)})
            C := M.Candidate.New(Request = R, {args(record)})
            M.Next_Step(C, [{checks}], {revision}, "{candidate.context_id}")''', preview=True)
        self.assertTrue(result.ok, result.stall)
        self.assertEqual(result.value, trial.next_step)
        self.assertEqual(p.execute(CALL).stall["reason"], "Missing_Field")

    def test_evidence_rejects_modified_mixed_and_missing_records(self):
        p = self.open()
        c = self.draft(p)
        first = p.validate_relation(c, **CASES)
        second = p.validate_relation(c, **CASES)
        self.assertTrue(first.verify_evidence(c))
        for changes in [dict(evidence=first.evidence.replace('"Liters":18', '"Liters":19')),
                        dict(checks=first.checks[:-1]), dict(trial_id="changed"),
                        dict(checks=first.checks[:-1] + second.checks[-1:]),
                        dict(checks=(replace(first.checks[0], passed=False),) + first.checks[1:])]:
            self.assertFalse(replace(first, **changes).verify_evidence(c))

    def test_wrong_answer_type_and_runtime_stall(self):
        p = self.open()
        for source, failed in [(SOURCE.replace(">=", ">"), "Example"),
                               (HEADER + " { True }", "Counterexample"),
                               (SOURCE.replace("Boolean", "Number"), "Signature"),
                               (HEADER + " { 1 / 0 }", "Example"),
                               (HEADER + " { 1 }", "Example")]:
            with self.subTest(source=source):
                trial = p.validate_relation(self.draft(p, source), **CASES)
                self.assertEqual(trial.next_step, "Revise")
                self.assertFalse(trial.to_dict()["evidence"]["outcomes"][failed])
        self.assertEqual(p.revision, 1)

    def test_invalid_fixtures_are_never_programs(self):
        p = self.open()
        c = self.draft(p)
        with patch.object(p, "_preview_loader") as preview:
            for bad in [{}, dict(YES, setup="Tank.Delete()"), dict(YES, fields={"Unknown": 2}),
                        dict(YES, fields={"Liters": True}), dict(YES, args=[6, "3"]),
                        dict(YES, args=[6]), dict(YES, expected=float("nan")),
                        dict(NO, expected=True), dict(YES, expected=False)]:
                with self.subTest(bad=bad), self.assertRaises(ValidationError):
                    p.validate_relation(c, example=bad, counterexample=NO)
            preview.assert_not_called()

    def test_pure_repeats_inputs_with_changed_state_and_identity(self):
        p = self.open(None)
        self.assertTrue(p.execute("Structure Box { Size: Number }\nB := Box.New(3)").ok)
        c = p.generate_relation(p.execute("B.Double(2)"), intent="Double a number",
                                example="2 gives 4", counterexample="3 gives 6", max_effect="Pure",
                                source="Relation Box.Double(N: Number) -> Number : Pure { N * 2 }")
        cases = dict(example=dict(args=[2], fields={"Size": 1}, expected=4),
                     counterexample=dict(args=[3], fields={"Size": 9}, expected=6))
        trial = p.validate_relation(c, **cases)
        self.assertEqual(trial.next_step, "Request_Review")
        self.assertEqual(len(trial.checks), 9)
        self.assertEqual(trial.checks[-1].kind, "Independent_Of_State")
        rows = trial.to_dict()["evidence"]["first"]
        self.assertEqual([r["observation"]["value"] for r in rows], [4, 6, 4, 6])
        self.assertNotEqual(rows[0]["before"], rows[2]["before"])
        def reads_receiver(ev, method, args):
            return args[0] * 2 if method.receiver.fields["Size"] == (1 if args[0] == 2 else 9) else 0
        with patch.object(UypoEvaluator, "call_callable", reads_receiver):
            failure = p.validate_relation(c, **cases)
        self.assertEqual(failure.next_step, "Revise")
        self.assertFalse(failure.checks[-1].passed)

    def test_transitive_effects_blocked_before_execution(self):
        p = self.open()
        self.assertTrue(p.execute('''Function Hidden(N: Number) -> Number : Pure { Tank.Liters + N }
            Function Wrapped(N: Number) -> Number : Pure { Hidden(N) }
            Function Writes(N: Number) -> Number : Read { Tank.Liters = N
                N }
            Function Emits(N: Number) -> Number : Pure { Host.Emit(N)
                N }''').ok)
        with patch.object(p, "_preview_loader") as preview:
            for name in ("Wrapped", "Writes", "Emits"):
                c = self.draft(p, HEADER + " { Self.Liters >= " + name + "(Beds * Per_Bed) }")
                trial = p.validate_relation(c, **CASES)
                self.assertEqual(trial.next_step, "Revise")
                self.assertFalse(trial.to_dict()["evidence"]["outcomes"]["Effects"])
                self.assertIn("blocked", trial.to_dict()["evidence"])
            preview.assert_not_called()

    def test_no_mutation_catches_changes_to_other_aliases(self):
        p = self.open()
        self.assertTrue(p.execute("Other := Garden.Reservoir.New(12)\nAlias := Other").ok)
        c = self.draft(p)
        original = UypoEvaluator.call_callable
        def mutate(ev, *args):
            ev.workspace.root_env.bindings["Alias"].fields["Liters"] = 0
            return original(ev, *args)
        with patch.object(UypoEvaluator, "call_callable", mutate):
            trial = p.validate_relation(c, **CASES)
        self.assertEqual(trial.next_step, "Revise")
        self.assertFalse(trial.to_dict()["evidence"]["outcomes"]["No_Mutation"])
        self.assertEqual(p.workspace.root_env.bindings["Other"].fields["Liters"], 12)

    def test_replay_detects_divergence_and_uses_fresh_workspaces(self):
        p = self.open()
        c = self.draft(p)
        workspaces = []
        def inconsistent(ev, *args):
            workspaces.append(ev.workspace)
            return len(workspaces) == 1
        with patch.object(UypoEvaluator, "call_callable", inconsistent):
            trial = p.validate_relation(c, **CASES)
        self.assertEqual(len({id(w) for w in workspaces}), 4)
        self.assertTrue(all(w is not p.workspace and not w.host.granted_capabilities for w in workspaces))
        self.assertFalse(trial.to_dict()["evidence"]["outcomes"]["Replay"])
        self.assertEqual(trial.next_step, "Revise")

    def test_edited_or_stale_candidates_rejected_before_activation(self):
        p = self.open()
        c = self.draft(p)
        with patch.object(p, "_preview_loader") as preview:
            for change in [dict(candidate_id="made-up"), dict(required_checks=()),
                           dict(request=replace(c.request, intent="Consume water")),
                           dict(effect="Pure"), dict(source=SOURCE + "\nTank.Delete()"),
                           dict(source=c.source.replace(">=", ">")), dict(origin="Ollama/other")]:
                with self.assertRaises(ValidationError):
                    p.validate_relation(replace(c, **change), **CASES)
            p.workspace.host.granted_capabilities.add("Other")
            with self.assertRaises(ValidationError):
                p.validate_relation(c, **CASES)
            self.assertTrue(p.execute(SOURCE).ok)
            with self.assertRaises(ValidationError):
                p.validate_relation(c, **CASES)
            preview.assert_not_called()

    def test_second_writer_invalidates_trial_before_evidence_is_returned(self):
        with tempfile.TemporaryDirectory() as folder:
            db = Path(folder) / "test.db"
            p, other = self.open(db=db), self.open(db=db)
            c = self.draft(p)
            original = p._preview_loader
            def advance():
                loader = original()
                if preview.call_count == 4:
                    self.assertTrue(other.execute("Tank.Liters = 11").ok)
                return loader
            with patch.object(p, "_preview_loader", side_effect=advance) as preview:
                with self.assertRaisesRegex(ValidationError, "Stale"):
                    p.validate_relation(c, **CASES)

    def test_ollama_candidate_validates_without_a_second_request(self):
        p = self.open()
        with patch("uypocessor.relation_generator._ollama", return_value=SOURCE) as model:
            candidate = p.generate_relation(p.execute(CALL), model="test", **CONTRACT)
            self.assertEqual(p.validate_relation(candidate, **CASES).next_step, "Request_Review")
            model.assert_called_once()

    def test_console_cannot_install_a_successful_trial(self):
        p = self.open()
        commands = [CALL, ":relation " + json.dumps(dict(CONTRACT, source=SOURCE)),
                    ":validate " + json.dumps(CASES), ":accept", ":reject",
                    ":validate " + json.dumps(CASES), ":quit"]
        out, err = io.StringIO(), io.StringIO()
        with patch("builtins.input", side_effect=commands), redirect_stdout(out), redirect_stderr(err):
            console(p)
        self.assertIn('"next_step": "Request_Review"', out.getvalue())
        self.assertIn("No pending draft.", out.getvalue())
        self.assertIn("First request a relation draft", err.getvalue())
        self.assertEqual(p.execute(CALL).stall["reason"], "Missing_Field")
