"""Check the opt-in v7 proposal against the unmodified v6.1 runner."""
from pathlib import Path
import unittest

from uypocessor.processor import Processor
from uypocessor.uypo_parser import RelationDecl
from uypocessor.uypo_writer import format_program

ROOT = Path(__file__).resolve().parents[1]
DRAFT = ROOT / "drafts" / "v7"
CASES = ROOT / "tests" / "v7_contract.uypo"


class MasterDictionaryDraft(unittest.TestCase):
    def test_contract_and_round_trip(self):
        with Processor(dictionary_paths=[DRAFT]) as p:
            descriptor = p.loader.index["Master_Dictionary", "7.0.0-draft.1"]
            self.assertEqual(descriptor.language, "6.1")
            self.assertEqual(descriptor.dependencies, ())
            formatted = format_program(descriptor.program)
            parsed = p.parser.parse(formatted, mode="Strict")
            self.assertTrue(parsed.ok, parsed.stall)
            self.assertEqual(format_program(parsed.program), formatted)
            result = p.run(CASES)
            self.assertTrue(result.ok, result.stall)
            self.assertEqual(result.value["Passed_Count"], 5)
            self.assertTrue(result.value["All_Passed"])
            module = p.workspace.modules["Master_Dictionary"]
            self.assertFalse(set(module.exports) - module.env.bindings.keys())
            self.assertEqual(p.execute("M.Specification().Target").value, descriptor.version)

    def test_one_proposed_relation_in_disposable_previews(self):
        project = ROOT / "examples" / "greenhouse"
        with Processor(project, db=":memory:", dictionary_paths=[DRAFT]) as p:
            # Reproduce the ambiguous v6.1 symptom before supplying the missing call.
            for text in ("Tank.Can_Water", "Tank.Can_Water(6, 3)"):
                self.assertEqual(p.execute(text).stall["reason"], "Missing_Field")
            self.assertEqual(p.execute("Tank.Water(100, 3)").stall["reason"], "Insufficient_Water")
            cases = p.run(CASES)
            self.assertTrue(cases.ok, cases.stall)
            source = p.workspace.root_env.bindings["Source"]
            parsed = p.parser.parse(source, mode="Strict")
            self.assertTrue(parsed.ok, parsed.stall)
            declaration, = parsed.program.statements
            self.assertIsInstance(declaration, RelationDecl)
            self.assertEqual(declaration.target_path, ("Irrigation", "Reservoir", "Can_Water"))
            self.assertEqual([m.name for m in declaration.modifiers], ["Read"])

            revision = p.revision
            # Use a second instance to catch a candidate that accidentally reads Tank.
            probe = source + """
                Enough := Garden.Reservoir.New(18)
                Short := Garden.Reservoir.New(17)
                [Enough.Can_Water(6, 3), Short.Can_Water(6, 3), Tank.Can_Water(6, 3),
                    Enough.Liters, Short.Liters, Tank.Liters, Enough.Runs, Short.Runs, Tank.Runs]
            """
            for _ in range(2):
                trial = p.execute(probe, preview=True)
                self.assertTrue(trial.ok, trial.stall)
                self.assertEqual(trial.value, [True, False, True, 18, 17, 40, 0, 0, 0])
                self.assertEqual(trial.emitted, ())
                self.assertEqual(p.revision, revision)
            invalid = p.execute(source + "\nTank.Can_Water(0, 3)", preview=True)
            self.assertEqual(invalid.stall["reason"], "Invalid_Beds")
            self.assertNotIn("Enough", p.workspace.root_env.bindings)
            self.assertEqual(p.execute("Tank.Can_Water(6, 3)").stall["reason"], "Missing_Field")
            self.assertEqual(p.execute("[Tank.Liters, Tank.Runs]").value, [40, 0])
