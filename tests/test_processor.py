import io
import json
import shutil
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

from uypocessor.__main__ import console, main
from uypocessor.processor import Processor, ProjectError

ROOT = Path(__file__).resolve().parents[1]
GREENHOUSE = ROOT / "examples" / "greenhouse"


class ProcessorTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.db = self.root / "journal.db"

    def test_reopen_and_restore(self):
        with Processor(GREENHOUSE, db=self.db) as p:
            self.assertEqual(p.revision, 1)
            run = p.run("scripts/water.uypo")
            self.assertTrue(run.ok, run.stall)
            self.assertEqual(run.value["Changes"]["Liters"], {"From": 40, "To": 22})
            identity = p.execute("[Tank.Instance_ID, Before.Snapshot_ID]").value
        with Processor(GREENHOUSE, db=self.db) as p:
            self.assertEqual(p.revision, 3)
            self.assertEqual(p.execute("[Tank.Instance_ID, Before.Snapshot_ID]").value, identity)
            failed = p.run("scripts/shortage.uypo")
            self.assertEqual(failed.stall["reason"], "Insufficient_Water")
            self.assertEqual(p.execute("[Tank.Liters, Tank.Runs]").value, [22, 1])
            self.assertTrue(p.execute('Import Persistence_Bridge@"2.0.0" as DB').ok)
            wrong = p.execute("Other := Garden.Reservoir.New(9)\nDB.Restore_Checked(Other, Before, Before.Schema_Version)")
            self.assertEqual(wrong.stall["reason"], "Instance_Mismatch")
            restored = p.execute("DB.Restore_Checked(Tank, Before, Before.Schema_Version)\nTank.Liters")
            self.assertEqual(restored.value, 40)

    def test_file_rollback_includes_functions_imports_and_output(self):
        with Processor(db=self.db) as p:
            self.assertEqual(p.execute('Host.Emit("first")\nX := 5').emitted, ("first",))
            failure = p.execute("""
                Import Systems as S
                X = 13
                Host.Emit("discard me")
                Function Half(N: Number) -> Number { N / 2 }
                Transaction { Must False Else "halt" }
                X = 100
            """)
            self.assertEqual(failure.stall["reason"], "halt")
            self.assertEqual(failure.emitted, ())
            self.assertEqual(p.revision, 1)
            self.assertNotIn("Systems", p.workspace.modules)
            self.assertNotIn("Half", p.workspace.root_env.bindings)
            self.assertEqual(p.execute("X").value, 5)
        with Processor(db=self.db) as p:
            self.assertEqual(p.execute("X").emitted, ())
            self.assertEqual(p.revision, 3)

    def test_alias_selective_private_and_no_transitive_leak(self):
        with Processor() as p:
            self.assertTrue(p.execute("Import Processor_Kernel as K").ok)
            self.assertIn("Computer_Basics", p.workspace.modules)
            self.assertEqual(p.execute("Computer_Basics").stall["reason"], "Undefined_Symbol")
            self.assertEqual(p.execute("Processor_Kernel").stall["reason"], "Undefined_Symbol")
            self.assertEqual(p.execute("K.Check_Gate").stall["reason"], "Private_Symbol")
            self.assertTrue(p.execute('Import Systems@"0.1.0".{Stock}').ok)
            self.assertEqual(p.execute('Stock.New("bin", "parts", 4).Level').value, 4)
            self.assertNotIn("Systems", p.workspace.root_env.bindings)
            self.assertEqual(p.execute("Import Recursion as K").stall["reason"], "Import_Conflict")
            schema = p.schema(max_chars=12000)
            self.assertNotIn("Function Validate_Stock", schema)
            self.assertNotIn("Function Transfer", schema)
            self.assertNotIn("Function Check_Gate", schema)
            self.assertIn("Structure Stock", schema)
            self.assertLessEqual(len(p.schema(max_chars=90)), 90)

    def test_stalls_leave_processor_usable(self):
        with Processor(max_steps=100) as p:
            for source, reason in [
                ('Import Missing@"1.0.0"', "Missing_Module"),
                ('Import Systems@"9.0.0"', "Version_Mismatch"),
                ("While True { 0 }", "Step_Budget_Exceeded"),
                ("Break", "Invalid_Control_Flow"),
                ("1 := 4", "Invalid_Bind_Target"),
                ('Structure Tank { Level: Number }\nT := Tank.New("ten")', "Type_Mismatch"),
                ("Function F(A: Number) { A }\nF(1, A = 2)", "Duplicate_Argument"),
            ]:
                with self.subTest(source=source):
                    result = p.execute(source)
                    self.assertFalse(result.ok)
                    self.assertEqual(result.stall["reason"], reason)
                    self.assertEqual(p.revision, 0)
            self.assertEqual(p.execute("2 + 2").value, 4)

    def test_preview_sketch_and_precise_english(self):
        with Processor(db=self.db) as p:
            loose = "Structure Table : legs=4, top=flat"
            self.assertFalse(p.execute(loose).ok)
            sketch = p.execute(loose, guided=True)
            self.assertEqual(sketch.surface, "Loose_Sketch")
            self.assertEqual(sketch.value["fields"], {"legs": 4, "top": "flat"})
            self.assertTrue(p.execute("Save Size = 5", guided=True).ok)
            trial = p.execute("Increase Size by 8", guided=True, preview=True)
            self.assertEqual(trial.value, 13)
            self.assertEqual(trial.surface, "Precise_English")
        with Processor(db=self.db) as p:
            self.assertEqual(p.execute("Size").value, 5)

    def test_drift_does_not_reinterpret_history(self):
        project = self.root / "app"
        shutil.copytree(GREENHOUSE, project, ignore=shutil.ignore_patterns(".uypocessor"))
        with Processor(project) as p:
            self.assertTrue(p.run("scripts/water.uypo").ok)
        d = project / "dictionaries" / "irrigation.uypo"
        original = d.read_text()
        d.write_text(original.replace("Beds * Per_Bed", "Beds + Per_Bed"))
        with self.assertRaisesRegex(ProjectError, "changed Irrigation"):
            Processor(project)
        d.write_text(original)
        start = project / "start.uypo"
        start.write_text(start.read_text().replace("40", "50"))
        with self.assertRaisesRegex(ProjectError, "start.uypo changed"):
            Processor(project)
        with Processor(project, db=":memory:") as p:
            self.assertEqual(p.execute("Tank.Liters").value, 50)

    def test_version_choices_and_cycles(self):
        def write(name, version, extra=""):
            path = self.root / f"{name}-{version}.uypo"
            path.write_text(extra + f'Dictionary {name} {{ Version = "{version}" }}\n')

        write("Color", "1.0.0")
        write("Color", "2.0.0")
        write("A", "1.0.0", "Import B\n")
        write("B", "1.0.0", "Import A\n")
        with Processor(dictionary_paths=[self.root]) as p:
            self.assertEqual(p.execute("Import A").stall["reason"], "Circular_Dependency")
            self.assertEqual(p.execute("Import Color").stall["reason"], "Ambiguous_Version")
            self.assertTrue(p.execute('Import Color@"1.0.0"').ok)
        (self.root / "dupe.uypo").write_text('Dictionary Color { Version = "1.0.0" }')
        with self.assertRaisesRegex(ProjectError, "Duplicate_Module"):
            Processor(dictionary_paths=[self.root])

    def test_pending_draft_requires_confirm_and_current_workspace(self):
        with Processor(db=self.db) as p, Processor(db=self.db) as other:
            p.execute("N := 1")
            trial = p.execute("N = 17", preview=True)
            other.execute("N = 3")
            self.assertEqual(p.execute("N = 17", expected_revision=trial.revision).stall["reason"], "Stale_Proposal")
            self.assertEqual(p.execute("N").value, 3)
            response = json.dumps({"response": json.dumps({"source": "N = 10"})}).encode()
            for action, n in [(":reject", 3), (":accept", 10)]:
                with patch("uypocessor.__main__.urlopen", return_value=io.BytesIO(response)), \
                     patch("builtins.input", side_effect=[":ask update N", action, ":q"]), \
                     redirect_stdout(io.StringIO()):
                    console(p, model="stub")
                self.assertEqual(p.execute("N").value, n)

    def test_preview_and_accept_share_instance_identity(self):
        with Processor(GREENHOUSE, db=self.db) as p:
            source = "New_Tank := Garden.Reservoir.New(2)\nNew_Tank.Instance_ID"
            trial = p.execute(source, preview=True)
            self.assertTrue(trial.ok, trial.stall)
            self.assertNotIn("New_Tank", p.workspace.root_env.bindings)
            applied = p.execute(source, expected_revision=trial.revision)
            self.assertEqual(applied.value, trial.value)

    def test_discovery_cannot_boot_a_project(self):
        (self.root / "start.uypo").write_text('Must False Else "do not run"')
        with redirect_stdout(io.StringIO()) as stdout:
            self.assertEqual(main(["--project", str(self.root), "--list-dicts", "--json"]), 0)
        self.assertTrue(json.loads(stdout.getvalue())["ok"])
        self.assertFalse((self.root / ".uypocessor").exists())

    def test_batch_json(self):
        args = ["--project", str(GREENHOUSE), "--db", str(self.db), "--json", "--run"]
        for script, code in [("water", 0), ("shortage", 1)]:
            with redirect_stdout(io.StringIO()) as stdout:
                self.assertEqual(main([*args, f"scripts/{script}.uypo"]), code)
            result = json.loads(stdout.getvalue())
            self.assertEqual(result["ok"], code == 0)
            self.assertEqual(result["revision"], 2)

    def test_independent_release_plan(self):
        with Processor() as p:
            r = p.run(ROOT / "examples/release_plan.uypo")
            self.assertEqual(r.value["Layers"], [["write notes", "build"], ["verify"], ["publish"]])
            self.assertEqual(p.execute("P.Plan(Tasks, Tasks.Map(T => T.ID)).Complete").value, True)
            self.assertEqual(p.execute('P.Plan(Tasks, ["publish"])').stall["reason"], "Incomplete_Prerequisites")
