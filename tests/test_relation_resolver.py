"""Regression tests for lookup evidence and the v7 opt-in boundary."""
import io
import json
import tempfile
import unittest
from contextlib import redirect_stdout
from dataclasses import FrozenInstanceError
from pathlib import Path

from uypocessor.__main__ import main
from uypocessor.evaluator import UypoEvaluator
from uypocessor.processor import Processor
from uypocessor.relation_resolver import RelationResolver

GREENHOUSE = Path(__file__).resolve().parents[1] / "examples" / "greenhouse"


class ResolverTests(unittest.TestCase):
    def greenhouse(self):
        return self.enterContext(Processor(GREENHOUSE, db=":memory:", language="7.0", mode="Open"))

    def test_capture_and_rollback(self):
        p = self.greenhouse()
        revision = p.revision
        tank_id = p.workspace.root_env.bindings["Tank"].instance_id
        result = p.execute('''Tank.Water(1, 2)
            Tank.Can_Water(Beds, Per_Bed = Rate + 1)''')
        self.assertFalse(result.ok)
        self.assertEqual(result.stall["reason"], "Missing_Field")
        self.assertNotIn("resolution", result.stall)
        r = result.resolution
        self.assertEqual(r.original_reason, result.stall["reason"])
        self.assertEqual((r.form, r.observation, r.action), ("Call", "Missing_Relation", "Request_Relation_Draft"))
        self.assertEqual((r.receiver_type, r.owner_version), ("Irrigation.Reservoir", "1.0.0"))
        self.assertEqual((r.member, r.receiver_id), ("Can_Water", tank_id))
        self.assertEqual((r.span.line, r.span.col), (2, 13))
        self.assertEqual(r.call_source, "Tank.Can_Water(Beds, Per_Bed = Rate + 1)")
        self.assertEqual([(a.kind, a.name, a.source) for a in r.arguments],
                         [("pos", None, "Beds"), ("named", "Per_Bed", "Rate + 1")])
        self.assertEqual((r.base_revision, p.revision), (revision, revision))
        with self.assertRaises(FrozenInstanceError):
            r.member = "Other"
        self.assertEqual(p.execute("[Tank.Liters, Tank.Runs]").value, [40, 0])
        self.assertFalse(p.workspace.proposals)

    def test_first_missing_site_and_trailing_blocks(self):
        p = self.greenhouse()
        for source, observed in [
            ("Tank.Can_Water", "Tank.Can_Water"),
            ("Tank.Pump.Start(1)", "Tank.Pump"),
            ("Tank.Can_Water(1).Other()", "Tank.Can_Water(1)"),
            ("Tank.Water(Tank.Capacity(), 3)", "Tank.Capacity()"),
        ]:
            with self.subTest(source=source):
                r = p.execute(source).resolution
                self.assertEqual(r.call_source, observed)
                if "(" in observed:
                    self.assertEqual(r.action, "Request_Relation_Draft")
                else:
                    self.assertEqual((r.form, r.observation, r.action),
                                     ("Member", "Missing_Field", "Request_Clarification"))
        for source in ["Tank.Plan { Missing() }", "Tank.Plan(2) { Missing() }"]:
            r = p.execute(source).resolution
            self.assertEqual(r.form, "Call")
            self.assertEqual(r.arguments[-1].kind, "block")
            self.assertIn("Missing()", r.call_source)
        self.assertEqual(p.execute("Tank.Filtered(X => X > 3)").resolution.arguments[0].kind, "lambda")

    def test_no_generation_from_other_failures(self):
        p = self.greenhouse()
        for source, reason in [
            ("Tank.Water(100, 3)", "Insufficient_Water"),
            ("Tank.Water(0, 3)", "Invalid_Beds"),
            ("Tank.Water(1)", "Missing_Argument"),
            ("Tank.Liters()", "Not_Callable"),
            ("Garden.Private()", "Private_Symbol"),
            ("Unknown.Wish()", "Undefined_Symbol"),
            ("(Liters = 3).Can_Water()", "Missing_Field"),
            ('Stall(Reason = "Missing_Field")', "Missing_Field"),
            ("Tank.Delete()\nTank.Missing()", "Deleted_Instance"),
        ]:
            with self.subTest(source=source):
                result = p.execute(source)
                self.assertEqual(result.stall["reason"], reason)
                self.assertIsNone(result.resolution)
        for source in ("Tank.DeepCopy()", "Tank.Missing(X = 1, X = 2)"):
            self.assertEqual(p.execute(source).resolution.action, "Propagate_Stall")
        for source in ("Tank.Inspect()", "Tank.Water(1, 1)", "Tank.Miss().Try(2)", "-> Tank.Miss()"):
            result = p.execute(source, preview=True)
            self.assertTrue(result.ok, result.stall)
            self.assertIsNone(result.resolution)

    def test_receiver_once_and_arguments_never(self):
        p = self.greenhouse()
        result = p.execute('''
            Structure Tracker { Count: Number = 0 }
            Relation Tracker.Next() : Write {
                Self.Count = Self.Count + 1
                Self
            }
            Counter := Tracker.New()
            Counter.Next().Absent(Counter.Next(), Host.Emit("unused")).Try(0)
            Counter.Count
        ''')
        self.assertTrue(result.ok, result.stall)
        self.assertEqual((result.value, result.emitted, result.resolution), (1, (), None))
        r = p.execute("Counter.Next().Absent(1 / 0)").resolution
        self.assertEqual(r.receiver_type, "Session.Tracker")
        self.assertEqual(r.arguments[0].source, "1 / 0")
        self.assertEqual(p.execute("Counter.Count").value, 1)

    def test_modes_and_profiles(self):
        # One parser shared across isolated workspaces. No implicit v7 upgrade.
        project = self.greenhouse()
        self.assertTrue(project.execute('Import Master_Dictionary@"7.0.0" as M').ok)
        parser = project.parser
        for language in ("6.0", "6.1", "7.0"):
            for mode in ("Strict", "Guided", "Open"):
                with self.subTest(language=language, mode=mode):
                    ev = UypoEvaluator(parser=parser, resolver=RelationResolver(language, mode))
                    missing = ev.eval_source("Structure ItemBox { N: Number = 1 }\nItemBox.New().Count()")
                    expected = "Suggest_Existing_Composition"
                    if mode == "Strict":
                        expected = "Propagate_Stall"
                    elif language == "7.0" and mode == "Open":
                        expected = "Request_Relation_Draft"
                    self.assertEqual(missing.resolution.action, expected)
                    for site, form in [("ItemBox.New().Count", "Member"), ("ItemBox.New().Count()", "Call")]:
                        actual = ev.eval_source(site).resolution
                        policy = project.execute(
                            f'M.Diagnose("{language}", "{mode}", "{form}", "Instance", "Absent", "Missing_Field")'
                        )
                        self.assertTrue(policy.ok, policy.stall)
                        self.assertEqual((actual.observation, actual.action),
                                         (policy.value["Observation"], policy.value["Action"]))
        with self.assertRaises(ValueError):
            RelationResolver("8.0", "Open")
        with self.assertRaises(ValueError):
            RelationResolver("7.0", "Unknown")

    def test_legacy_dictionary_and_deferred_code_keep_their_scope(self):
        with tempfile.TemporaryDirectory() as tmp:
            Path(tmp, "legacy.uypo").write_text('''Dictionary Legacy {
                Language = "6.0"
                Mode = Open
                Exports = [Probe, Later]
                Function Probe(T) : Read { T.Missing() }
                Function Later(T) { Code := { T.Missing() }
                    Code }
            }''', encoding="utf-8")
            with Processor(GREENHOUSE, db=":memory:", dictionary_paths=[tmp], language="7.0", mode="Open") as p:
                self.assertTrue(p.execute("Import Legacy as L").ok)
                for expr in ("L.Probe(Tank)", "L.Later(Tank).Run()"):
                    r = p.execute(expr).resolution
                    self.assertEqual((r.language, r.caller, r.action), ("6.0", "Legacy", "Suggest_Existing_Composition"))
                    self.assertEqual(r.member, "Missing")
                self.assertEqual(p.execute("Tank.Again()").resolution.action, "Request_Relation_Draft")

    def test_second_domain_inheritance_and_transaction(self):
        p = self.greenhouse()
        result = p.execute('''Import Systems@"0.1.0" as S
            Bin := S.Default_Stock("Bin", "parts", 12)
            Structure Parent { Value: Number = 5 }
            Relation Parent.Amount() : Read { Self.Value }
            Structure Child extends Parent { Label: Text = "sample" }
            C := Child.New()
            C.Amount()''')
        self.assertTrue(result.ok, result.stall)
        self.assertEqual(result.value, 5)
        r = p.execute("Transaction { Bin.Can_Dispatch(2) }", preview=True).resolution
        self.assertTrue(r.in_transaction)
        self.assertEqual((r.receiver_type, r.owner_version), ("Systems.Stock", "0.1.0"))
        self.assertEqual(r.action, "Request_Relation_Draft")
        self.assertEqual(p.execute("Bin.Level").value, 12)

    def test_cli_default_and_explicit_opt_out(self):
        for options, action in [([], "Request_Relation_Draft"),
                                (["--language", "6.1", "--mode", "Strict"], "Propagate_Stall")]:
            with redirect_stdout(io.StringIO()) as output:
                status = main(["--project", str(GREENHOUSE), "--db", ":memory:", "--json",
                               "--no-ollama", "--eval", "Tank.Can_Water(6, 3)", *options])
            data = json.loads(output.getvalue())
            self.assertEqual(status, 1)
            self.assertEqual(data["resolution"]["action"], action)
            self.assertEqual(data["stall"]["reason"], "Missing_Field")
