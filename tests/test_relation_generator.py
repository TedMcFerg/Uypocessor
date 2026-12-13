"""Offline tests of the v7 candidate boundary. Never require a model server."""
from contextlib import redirect_stderr, redirect_stdout
from dataclasses import FrozenInstanceError, replace
import io
import json
import shutil
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from uypocessor.__main__ import console
from uypocessor.processor import Processor
from uypocessor.relation_generator import GenerationError

GREENHOUSE = Path(__file__).resolve().parents[1] / "examples" / "greenhouse"
CALL = "Tank.Can_Water(6, 3)"
HEADER = "Relation Irrigation.Reservoir.Can_Water(Beds: Number, Per_Bed: Number) -> Boolean : Read"
SOURCE = HEADER + " { Self.Liters >= Garden.Required(Beds, Per_Bed) }"
CONTRACT = dict(intent="Check supply without consuming water.",
                example="18 liters covers six beds at three liters each.",
                counterexample="17 liters falls short for the same six beds.")
PROVIDER = "uypocessor.relation_generator.HTTPConnection"


class GeneratorTests(unittest.TestCase):
    def open(self, project=GREENHOUSE, db=":memory:", language="7.0", mode="Open"):
        return self.enterContext(Processor(project, db=db, language=language, mode=mode))

    def test_human_candidate_is_inert_and_matches_dictionary(self):
        p = self.open()
        before = p.revision
        failure = p.execute(CALL)
        with patch(PROVIDER) as transport, patch.object(p.loader.evaluator, "eval_program") as evaluate:
            draft = p.generate_relation(failure, **CONTRACT, source=SOURCE)
            evaluate.assert_not_called()
            transport.assert_not_called()
        self.assertEqual((draft.base_revision, draft.origin, draft.effect), (before, "Human", "Read"))
        self.assertEqual(draft.request.receiver_type, "Irrigation.Reservoir")
        self.assertEqual(draft.request.call_source, CALL)
        self.assertEqual(p.revision, before)
        self.assertNotIn(("Irrigation.Reservoir", "Can_Water"), p.workspace.relations)
        self.assertEqual(p.workspace.proposals, [])
        with self.assertRaises(FrozenInstanceError):
            draft.source = ""
        # Pass the candidate as data only to the actual master dictionary.
        record = draft.to_dict()
        args = ", ".join(f"{k} = {json.dumps(v)}" for k, v in record.pop("Request").items())
        values = ", ".join(f"{k} = {json.dumps(v)}" for k, v in record.items())
        probe = p.execute(f'''Import Master_Dictionary@"7.0.0" as M
            R := M.Relation_Request.New({args})
            C := M.Candidate.New(Request = R, {values})
            [M.Next_Step(C, [], {before}, "{draft.context_id}"), M.Required_Checks(C.Effect)]''', preview=True)
        self.assertTrue(probe.ok, probe.stall)
        self.assertEqual(probe.value, ["Run_Checks", list(draft.required_checks)])
        self.assertEqual(p.execute(CALL).resolution.observation, "Missing_Relation")

    def test_identity_and_manual_revision(self):
        p = self.open()
        failure = p.execute(CALL)
        first = p.generate_relation(failure, source=SOURCE, **CONTRACT)
        same = p.generate_relation(failure, source="// style only\n" + SOURCE.replace(">=", "  >=  "), **CONTRACT)
        self.assertEqual(first, same)
        for changes in [dict(intent="Other intent"), dict(counterexample="Different test"),
                        dict(source=SOURCE.replace(">=", ">"))]:
            changed = p.generate_relation(failure, **(dict(CONTRACT, source=SOURCE) | changes))
            self.assertNotEqual(changed.candidate_id, first.candidate_id)
        with patch("uypocessor.relation_generator._ollama", return_value=SOURCE):
            model = p.generate_relation(failure, model="local-model", **CONTRACT)
        self.assertEqual(first.context_id, model.context_id)
        self.assertNotEqual(first.candidate_id, model.candidate_id)

    def test_ollama_gets_contract_and_public_signatures_only(self):
        p = self.open()
        self.assertTrue(p.execute('Import Systems as S\nSecret := "UNRELATED-VALUE"').ok)
        with patch(PROVIDER) as connect:
            http = connect.return_value
            response = http.getresponse.return_value
            response.status = 200
            response.read.return_value = json.dumps({"response": json.dumps({"source": SOURCE})}).encode()
            failure = p.execute(CALL)
            connect.assert_not_called()
            candidate = p.generate_relation(failure, model="local-model", **CONTRACT)
            connect.assert_called_once_with("127.0.0.1", 11434, timeout=60)
            http.request.assert_called_once()
            self.assertEqual(http.request.call_args.args[:2], ("POST", "/api/generate"))
            data = json.loads(http.request.call_args.args[2])
            self.assertEqual(data["model"], "local-model")
            prompt = data["prompt"]
            for useful in ("Garden.Required", "Irrigation.Reservoir.Can_Water", "Sensor_Access",
                           "Tank.Liters >= Garden.Required(6, 3)", CONTRACT["counterexample"]):
                self.assertIn(useful, prompt)
            for excluded in ("Validate_Stock", "UNRELATED-VALUE", "Self.Water(", "Invalid_Beds",
                             failure.resolution.receiver_id, str(GREENHOUSE)):
                self.assertNotIn(excluded, prompt)
            self.assertEqual(candidate.origin, "Ollama/local-model")
            http.close.assert_called_once()

    def test_provider_failure_is_bounded_and_never_retried(self):
        p = self.open()
        failure = p.execute(CALL)
        for response_body in [b"bad", b"{}", b"x"*131073, b'{"response":"{}"}',
                              json.dumps({"response": json.dumps({"source": SOURCE, "approved": True})}).encode(),
                              json.dumps({"response": json.dumps({"source": SOURCE + "\nTank.Delete()"})}).encode()]:
            with self.subTest(size=len(response_body)), patch(PROVIDER) as connect:
                response = connect.return_value.getresponse.return_value
                response.status = 200
                response.read.return_value = response_body
                with self.assertRaises(GenerationError):
                    p.generate_relation(failure, model="local", **CONTRACT)
                connect.return_value.request.assert_called_once()
                connect.return_value.close.assert_called_once()
        self.assertEqual(p.revision, failure.revision)

    def test_refuse_ineligible_or_incomplete_requests_before_provider(self):
        p = self.open()
        with patch(PROVIDER) as connect:
            for code in ("Tank.Liters", "Tank.Unknown", "Tank.Water(100, 3)", "Tank.Missing(Host.Emit(1))",
                         "Transient := Garden.Reservoir.New(3)\nTransient.Test()"):
                with self.subTest(code=code), self.assertRaises(GenerationError):
                    p.generate_relation(p.execute(code), model="local", **CONTRACT)
            failure = p.execute(CALL)
            for changes in [dict(intent=" "), dict(example=CONTRACT["counterexample"]), dict(max_effect="Write"),
                            dict(source=SOURCE), dict(model=None)]:
                with self.assertRaises(GenerationError):
                    p.generate_relation(failure, **(dict(CONTRACT, model="local") | changes))
            with self.assertRaises(GenerationError):
                p.generate_relation(replace(failure), model="local", **CONTRACT)
            for lang, mode in [("6.0", "Open"), ("6.1", "Open"), ("7.0", "Guided"), ("7.0", "Strict")]:
                other = self.open(language=lang, mode=mode)
                with self.assertRaises(GenerationError):
                    other.generate_relation(other.execute(CALL), model="local", **CONTRACT)
            connect.assert_not_called()

    def test_reject_wrong_shape_effect_or_scope(self):
        p = self.open()
        failure = p.execute("Tank.Can_Water(6, Per_Bed = Rate)")
        for source in [
            "not valid input here!", SOURCE + '\nHost.Emit("extra")', SOURCE + "\n" + SOURCE,
            SOURCE.replace("Irrigation.", "Garden."), SOURCE.replace("Can_Water", "Water"),
            SOURCE.replace("Per_Bed", "Rate"), SOURCE.replace("Beds: Number", "Beds: Text"),
            SOURCE.replace(": Read", ": Write"), SOURCE.replace(": Read", ': Read, External("Emit")'),
            SOURCE.replace(": Read", ": Pure"), SOURCE.replace("Self.Liters", "Tank.Liters"),
            HEADER + " { Self.Water(Beds, Per_Bed) }", HEADER + " { Self.Liters = 0 }",
            HEADER + ' { Host.Emit("bad") }', HEADER + " { Function Hidden() { 1 }\nTrue }",
            HEADER + " { Garden.Private(Beds) }", HEADER + " { Self.Unknown }",
            HEADER + " { Self.Can_Water(Beds, Per_Bed) }",
        ]:
            with self.subTest(source=source), self.assertRaises(GenerationError):
                p.generate_relation(failure, source=source, **CONTRACT)
        self.assertEqual(p.revision, failure.revision)
        self.assertEqual(p.generate_relation(failure, source=SOURCE, **CONTRACT).effect, "Read")

    def test_pure_session_and_other_domain(self):
        p = self.open(None)
        self.assertTrue(p.execute("Structure Box { Size: Number }\nB := Box.New(3)").ok)
        failure = p.execute("B.Double(2)")
        draft = p.generate_relation(failure, intent="Double input", example="2 gives 4",
                                    counterexample="2 never gives 5", max_effect="Pure",
                                    source="Relation Box.Double(N: Number) -> Number : Pure { N * 2 }")
        self.assertEqual(draft.request.receiver_type, "Session.Box")
        self.assertIn("Independent_Of_State", draft.required_checks)
        with self.assertRaises(GenerationError):
            p.generate_relation(failure, **CONTRACT, max_effect="Pure",
                                source="Relation Box.Double(N: Number) -> Number : Read { Self.Size * N }")
        self.assertTrue(p.execute('Import Systems as S\nBin := S.Default_Stock("Bin", "parts", 12)').ok)
        stock = p.generate_relation(p.execute("Bin.Has_Stock(5)"), intent="Check inventory",
                                    example="5 meets 5", counterexample="4 falls short",
                                    source="Relation Systems.Stock.Has_Stock(N: Number) -> Boolean : Read { Self.Level >= N }")
        self.assertEqual(stock.request.receiver_type, "Systems.Stock")

    def test_stale_context_and_other_writers(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / "project.db"
            p, other = self.open(db=db), self.open(db=db)
            failure = p.execute(CALL)
            def write_during_generation(*_):
                self.assertTrue(other.execute("Tank.Liters = 4").ok)
                return SOURCE
            with patch("uypocessor.relation_generator._ollama", side_effect=write_during_generation):
                with self.assertRaisesRegex(GenerationError, "Stale"):
                    p.generate_relation(failure, model="local", **CONTRACT)
            with patch(PROVIDER) as connect, self.assertRaises(GenerationError):
                p.generate_relation(failure, model="local", **CONTRACT)
            connect.assert_not_called()
            next_failure = p.execute(CALL)
            def change_grant(*_):
                p.workspace.host.granted_capabilities.add("Clock")
                return SOURCE
            with patch("uypocessor.relation_generator._ollama", side_effect=change_grant):
                with self.assertRaisesRegex(GenerationError, "context changed"):
                    p.generate_relation(next_failure, model="local", **CONTRACT)

    def test_changed_dictionary_blocks_provider_before_request(self):
        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp) / "greenhouse"
            shutil.copytree(GREENHOUSE, project)
            p = self.open(project)
            failure = p.execute(CALL)
            with (project / "dictionaries/irrigation.uypo").open("a", encoding="utf-8") as f:
                f.write("\n// another version on disk\n")
            with patch(PROVIDER) as connect, self.assertRaisesRegex(GenerationError, "changed on disk"):
                p.generate_relation(failure, model="local", **CONTRACT)
            connect.assert_not_called()

    def test_candidate_survives_a_separate_trusted_preview_only(self):
        p = self.open()
        failure = p.execute(CALL)
        source = HEADER + " { Need := Garden.Required(Beds, Per_Bed)\nSelf.Liters >= Need }"
        candidate = p.generate_relation(failure, **CONTRACT, source=source)
        # An explicitly authored, trusted fixture. The generator never runs this.
        probe = candidate.source + """
            Enough := Garden.Reservoir.New(18)
            Short := Garden.Reservoir.New(17)
            [Enough.Can_Water(6, 3), Short.Can_Water(6, 3), Short.Can_Water(4, 3),
                Enough.Can_Water(7, 3), Enough.Liters, Short.Liters]"""
        result = p.execute(probe, preview=True)
        self.assertTrue(result.ok, result.stall)
        self.assertEqual(result.value, [True, False, True, False, 18, 17])
        self.assertEqual(p.revision, failure.revision)
        self.assertEqual(p.execute(CALL).stall["reason"], "Missing_Field")

    def test_console_candidates_cannot_be_accepted_as_programs(self):
        p = self.open()
        out = io.StringIO()
        commands = [CALL, ":relation " + json.dumps(dict(CONTRACT, source=SOURCE)), ":accept", ":quit"]
        with patch("builtins.input", side_effect=commands), redirect_stdout(out), redirect_stderr(io.StringIO()):
            console(p)
        self.assertIn('"next_step": "Run_Checks"', out.getvalue())
        self.assertIn("No pending draft.", out.getvalue())
        self.assertEqual(p.revision, 1)
        self.assertEqual(p.execute(CALL).stall["reason"], "Missing_Field")
