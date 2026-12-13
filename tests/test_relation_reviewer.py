"""Review genuine v7 trials without installing or re-executing candidates."""
from contextlib import redirect_stderr, redirect_stdout
from dataclasses import replace
import io
import json
from pathlib import Path
import shutil
import sqlite3
import tempfile
import unittest
from unittest.mock import Mock, patch

from uypocessor.__main__ import console
from uypocessor.processor import Processor
from uypocessor.relation_generator import _digest
from uypocessor.relation_reviewer import ReviewError, review_relation, verify_for_installation
from uypocessor.relation_validator import validate_relation

PROJECT = Path(__file__).resolve().parents[1] / "examples/greenhouse"
CALL = "Tank.Can_Water(6, 3)"
SOURCE = """Relation Irrigation.Reservoir.Can_Water(Beds: Number, Per_Bed: Number) -> Boolean : Read {
    Self.Liters >= Garden.Required(Beds, Per_Bed)
}"""
CONTRACT = dict(intent="Check water without using it.", example="18 liters suffices.",
                counterexample="17 liters falls short.", source=SOURCE)
CASES = dict(example=dict(fields={"Liters": 18}, args=[6, 3], expected=True),
             counterexample=dict(fields={"Liters": 17}, args=[6, 3], expected=False))


def arguments(record):
    return ", ".join(f"{name} = {value if isinstance(value, bool) else json.dumps(value)}"
                     for name, value in record.items())


class ReviewTests(unittest.TestCase):
    def open(self, project=PROJECT, db=":memory:", **kwargs):
        return self.enterContext(Processor(project, db=db, language="7.0", mode="Open", **kwargs))

    def prepare(self, p, source=SOURCE):
        candidate = p.generate_relation(p.execute(CALL), **dict(CONTRACT, source=source))
        return candidate, validate_relation(p, candidate, **CASES)

    def test_explicit_decisions_match_v7_without_execution(self):
        for decision, expected in [("Accept", "Request_Installation"), ("Reject", "Rejected")]:
            with self.subTest(decision=decision):
                identity = Mock(return_value="reviewer-42")
                p = self.open(reviewer_identity=identity)
                c, t = self.prepare(p)
                original = p.workspace
                with patch.object(p, "_evaluate") as evaluate, patch(
                        "uypocessor.relation_generator._ollama") as model:
                    result = p.review_relation(c, t, decision=decision)
                    evaluate.assert_not_called()
                    model.assert_not_called()
                identity.assert_called_once_with(c, t, decision)
                self.assertEqual(result.next_step, expected)
                self.assertEqual(result.review.reviewer, "reviewer-42")
                with p.db:
                    p.db.execute("BEGIN IMMEDIATE")
                    self.assertEqual(verify_for_installation(p, c, t, result.review), decision == "Accept")
                self.assertIs(p.workspace, original)
                self.assertEqual(original.root_env.bindings["Tank"].fields["Liters"], 40)
                self.assertNotIn(("Irrigation.Reservoir", "Can_Water"), original.relations)
                self.assertEqual(p.db.execute("SELECT COUNT(*) FROM uypo_programs").fetchone()[0], 1)
                record = c.to_dict()
                request = record.pop("Request")
                checks = ", ".join(f"M.Check.New({arguments(k.to_dict())})" for k in t.checks)
                probe = p.execute(f'''Import Master_Dictionary@"7.0.0" as M
                    R := M.Relation_Request.New({arguments(request)})
                    C := M.Candidate.New(Request = R, {arguments(record)})
                    V := M.Review.New({arguments(result.review.to_dict())})
                    M.Next_Step(C, [{checks}], {p.revision}, "{c.context_id}", V)''', preview=True)
                self.assertTrue(probe.ok, probe.stall)
                self.assertEqual(probe.value, expected)
                self.assertEqual(p.execute(CALL).stall["reason"], "Missing_Field")

    def test_no_default_decision_or_unverified_reviewer(self):
        provider = Mock()
        p = self.open(reviewer_identity=provider)
        c, t = self.prepare(p)
        for bad in [None, "", True, "accept", "Accept someone"]:
            with self.assertRaises(ReviewError):
                p.review_relation(c, t, decision=bad)
        provider.assert_not_called()
        for value in [None, "", " ", "alice\nbob", " alice", False]:
            provider.return_value = value
            with self.assertRaises(ReviewError):
                p.review_relation(c, t, decision="Accept")
            self.assertFalse(p.db.in_transaction)
        provider.side_effect = RuntimeError("unavailable")
        with self.assertRaises(ReviewError):
            p.review_relation(c, t, decision="Reject")
        provider.side_effect = None
        provider.return_value = "authorized"
        self.assertEqual(p.review_relation(c, t, decision="Reject").next_step, "Rejected")

    def test_failed_trial_has_no_acceptance_even_with_rehashed_checks(self):
        p = self.open()
        c, t = self.prepare(p, SOURCE.replace(">=", ">"))
        evidence = json.loads(t.evidence)
        evidence["outcomes"]["Example"] = True
        digest = _digest(evidence)
        forged = replace(t, evidence=json.dumps(evidence), checks=tuple(
            replace(k, passed=True, evidence_id=_digest([digest, k.kind])) for k in t.checks))
        self.assertTrue(forged.verify_evidence(c))
        self.assertEqual(forged.next_step, "Request_Review")
        with self.assertRaises(ReviewError):
            p.review_relation(c, forged, decision="Accept")
        result = p.review_relation(c, t, decision="Accept")
        self.assertEqual(result.to_dict(), {"next_step": "Revise", "review": None})
        self.assertEqual(p.review_relation(c, t, decision="Reject").next_step, "Rejected")

    def test_superseded_and_mixed_trials_cannot_be_reviewed(self):
        p = self.open()
        c, old = self.prepare(p)
        current = p.validate_relation(c, **CASES)
        for candidate, trial in [
            (c, old), (c, replace(current, checks=old.checks)), (c, replace(current, checks=())),
            (c, replace(current, evidence="{}")), (replace(c, source=SOURCE + "\nTank.Delete()"), current),
            (replace(c, required_checks=()), current), (None, current), (c, None),
        ]:
            with self.assertRaises(ReviewError):
                p.review_relation(candidate, trial, decision="Accept")
        review_relation(p, c, current, decision="Reject")
        for decision in ("Accept", "Reject"):
            with self.assertRaisesRegex(ReviewError, "already"):
                p.review_relation(c, current, decision=decision)
        fresh = p.validate_relation(c, **CASES)
        self.assertEqual(p.review_relation(c, fresh, decision="Accept").next_step, "Request_Installation")

    def test_session_scope_and_new_submission(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / "project.db"
            p = self.open(db=db)
            c, t = self.prepare(p)
            other = self.open(db=db)
            same, new_trial = self.prepare(other)
            self.assertEqual(c, same)
            with self.assertRaises(ReviewError):
                other.review_relation(c, t, decision="Accept")
            with self.assertRaises(ReviewError):
                p.review_relation(c, new_trial, decision="Reject")
            p.execute(CALL)
            with self.assertRaises(ReviewError):
                p.review_relation(c, t, decision="Accept")

    def test_review_rechecks_current_context_and_pinned_dictionary(self):
        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp) / "project"
            shutil.copytree(PROJECT, project)
            p = self.open(project)
            c, t = self.prepare(p)
            grants = p.workspace.host.granted_capabilities
            grants.add("Clock")
            self.assertEqual(p.review_relation(c, t, decision="Accept").next_step, "Stale")
            grants.remove("Clock")
            fields = p.workspace.root_env.bindings["Tank"].fields
            fields["Liters"] = 7
            self.assertEqual(p.review_relation(c, t, decision="Accept").next_step, "Stale")
            fields["Liters"] = 40
            with (project / "dictionaries/irrigation.uypo").open("a", encoding="utf-8") as f:
                f.write("\n// different source\n")
            result = p.review_relation(c, t, decision="Accept")
            self.assertEqual(result.to_dict(), {"next_step": "Stale", "review": None})
            self.assertEqual(p.review_relation(c, t, decision="Reject").next_step, "Rejected")

    def test_second_writer_and_lock_during_authorization(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / "project.db"
            other = self.open(db=db)
            other.db.execute("PRAGMA busy_timeout=0")
            def identity(*_):
                with self.assertRaises(sqlite3.OperationalError):
                    other.db.execute("BEGIN IMMEDIATE")
                return "local"
            p = self.open(db=db, reviewer_identity=identity)
            c, t = self.prepare(p)
            self.assertTrue(other.execute("Tank.Liters = 7").ok)
            result = p.review_relation(c, t, decision="Accept")
            self.assertEqual(result.to_dict(), {"next_step": "Stale", "review": None})
            self.assertFalse(p.db.in_transaction)
            self.assertTrue(other.execute("Tank.Liters = 8").ok)

    def test_verify_for_installation_binds_identity_and_evidence_under_lock(self):
        provider = Mock(return_value="alice")
        p = self.open(reviewer_identity=provider)
        c, t = self.prepare(p)
        verdict = p.review_relation(c, t, decision="Accept").review
        with self.assertRaises(ReviewError):
            verify_for_installation(p, c, t, verdict)
        with p.db:
            p.db.execute("BEGIN IMMEDIATE")
            self.assertTrue(verify_for_installation(p, c, t, verdict))
            for change in [dict(reviewer="bob"), dict(decision="Reject"), dict(trial_id="different")]:
                self.assertFalse(verify_for_installation(p, c, t, replace(verdict, **change)))
            self.assertFalse(verify_for_installation(p, c, replace(t, checks=()), verdict))
            provider.return_value = "bob"
            self.assertFalse(verify_for_installation(p, c, t, verdict))
            provider.return_value = "alice"
            p.workspace.host.granted_capabilities.clear()
            self.assertFalse(verify_for_installation(p, c, t, verdict))

    def test_discard_clears_session_authority(self):
        p = self.open()
        c, trial = self.prepare(p)
        result = p.review_relation(c, trial, decision="Accept")
        p.discard_relation_review()
        with p.db:
            p.db.execute("BEGIN IMMEDIATE")
            self.assertFalse(verify_for_installation(p, c, trial, result.review))
        with self.assertRaises(ReviewError):
            p.review_relation(c, trial, decision="Accept")

    def test_nine_pure_checks_are_required(self):
        p = self.open(None)
        self.assertTrue(p.execute("Structure Box { Size: Number }\nB := Box.New(3)").ok)
        c = p.generate_relation(p.execute("B.Double(2)"), intent="Double the input", example="2 gives 4",
                                counterexample="3 gives 6", max_effect="Pure",
                                source="Relation Box.Double(N: Number) -> Number : Pure { N * 2 }")
        t = p.validate_relation(c, example={"args": [2], "expected": 4},
                                counterexample={"args": [3], "expected": 6})
        self.assertEqual(t.checks[-1].kind, "Independent_Of_State")
        with self.assertRaises(ReviewError):
            p.review_relation(c, replace(t, checks=t.checks[:-1]), decision="Accept")
        self.assertEqual(p.review_relation(c, t, decision="Accept").next_step, "Request_Installation")

    def test_console_separates_discard_review_and_legacy_accept(self):
        p = self.open(reviewer_identity=lambda *_: "local reviewer")
        draft, validate = ":relation " + json.dumps(CONTRACT), ":validate " + json.dumps(CASES)
        commands = [CALL, draft, ":review Accept", validate, ":reject", ":review Accept",
                    draft, validate, ":review Reject", validate, ":review Accept", ":accept", ":quit"]
        out, err = io.StringIO(), io.StringIO()
        with patch("builtins.input", side_effect=commands), redirect_stdout(out), redirect_stderr(err):
            console(p)
        self.assertEqual(err.getvalue().count("First validate"), 2)
        self.assertEqual(out.getvalue().count('"next_step": "Rejected"'), 1)
        self.assertEqual(out.getvalue().count('"next_step": "Request_Installation"'), 1)
        self.assertIn('"Reviewer": "local reviewer"', out.getvalue())
        self.assertIn("No pending draft.", out.getvalue())
        self.assertEqual(p.execute(CALL).stall["reason"], "Missing_Field")
