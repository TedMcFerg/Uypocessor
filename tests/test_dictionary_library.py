"""Run from the repository root with python -m unittest discover -s tests -v."""

import unittest
from dataclasses import fields, is_dataclass
from pathlib import Path
from uypocessor.evaluator import UypoStall, to_plain_data
from uypocessor.uypo_loader import UypoLoader
from uypocessor.uypo_writer import format_program

ROOT = Path(__file__).resolve().parents[1]
MODULES = {
    "Master_Dictionary": "7.0.0",
    "Dependency_Planning": "1.0.0",
    "Character_Suit": "1.0.0",
    "Memory_Store": "1.0.0",
    "Emotions": "1.0.0",
    "Attention_Router": "1.0.0",
    "Computer_Basics": "1.0.0",
    "Host_Broker": "2.0.0",
    "Persistence_Bridge": "2.0.0",
    "State_Machine": "1.0.0",
    "Policy_Engine": "1.0.0",
    "Processor_Kernel": "0.1.0",
    "Test_Harness": "1.0.0",
    "Evidence_And_Inquiry": "1.0.0",
    "Entity_Epistemics": "0.1.0",
    "Systems": "0.1.0",
    "Recursion": "0.1.0",
    "Time_And_Schedules": "1.0.0",
    "Spatial_Graph": "1.0.0",
    "Units_And_Quantities": "1.0.0",
    "Transformation_And_Recipes": "1.0.0",
    "Ledger_And_Exchange": "1.0.0",
    "Social_Relations": "1.0.0",
    "Goal_Deliberation": "1.0.0",
    "Decision_Matrix": "1.0.0",
}


def syntax(value):
    """Ignore source positions, but catch grouping changes that still parse."""
    if is_dataclass(value):
        return type(value), tuple(
            syntax(getattr(value, f.name)) for f in fields(value) if f.name != "span"
        )
    if isinstance(value, (list, tuple)):
        return tuple(map(syntax, value))
    return value


class DictionaryLibrary(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.library = UypoLoader()
        cls.library.scan()

    def setUp(self):
        self.loader = UypoLoader(parser=self.library.parser)
        self.loader.index = self.library.index.copy()
        self.loader.by_name = self.library.by_name.copy()

    def run_code(self, source):
        value = self.loader.evaluator.eval_source(source, mode="Strict")
        self.assertNotIsInstance(value, UypoStall, str(value))
        return to_plain_data(value)

    def expect_stall(self, source, reason):
        value = self.loader.evaluator.eval_source(source, mode="Strict")
        self.assertIsInstance(value, UypoStall)
        self.assertEqual(value.reason, reason)

    def test_discovery_pins_exports_and_round_trip(self):
        self.assertFalse(self.library.parse_errors)
        for name, version in MODULES.items():
            with self.subTest(module=name):
                desc = self.loader.index[name, version]
                self.assertEqual((desc.file_kind, desc.language), ("dictionary", "6.1"))
                self.assertTrue(all(dep.version for dep in desc.dependencies))
                parsed = self.loader.parser.parse(format_program(desc.program), mode="Strict")
                self.assertTrue(parsed.ok, parsed.stall)
                self.assertTrue(syntax(desc.program.statements) == syntax(parsed.program.statements))
                receipt = self.loader.load_module(name, version=version)
                self.assertTrue(receipt.ok, receipt.stall)
                module = self.loader.workspace.modules[name]
                self.assertTrue(module.exports)
                self.assertTrue(module.boundary["Does_Not_Grant"])
                for symbol in module.exports:
                    self.assertIn(symbol, module.env.bindings, symbol)
                self.assertEqual(self.loader.load_module(name).loaded_order, ())
        self.assertFalse(self.loader.workspace.instances)
        self.assertFalse(self.loader.workspace.proposals)
        self.assertFalse(self.loader.workspace.stalls)

    def test_native_cases(self):
        receipt = self.loader.run_file(ROOT / "tests/dictionary_cases.uypo")
        report = self.loader.workspace.root_env.bindings.get("Report")
        self.assertTrue(receipt.ok, (receipt.stall, to_plain_data(report)))
        self.assertTrue(report.fields["All_Passed"])
        self.assertGreaterEqual(report.fields["Total_Cases"], 13)

    def test_expanded_native_cases(self):
        receipt = self.loader.run_file(ROOT / "tests/expanded_dictionary_cases.uypo")
        report = self.loader.workspace.root_env.bindings.get("Report")
        self.assertTrue(receipt.ok, (receipt.stall, to_plain_data(report)))
        self.assertTrue(report.fields["All_Passed"])
        self.assertGreaterEqual(report.fields["Total_Cases"], 10)

    def test_farm_haven(self):
        receipt = self.loader.run_file(ROOT / "examples/farm_haven_fence.uypo")
        self.assertTrue(receipt.ok, receipt.stall)
        self.assertEqual(to_plain_data(receipt.result), {
            "Estimate": "Uncertain", "Panels": 11, "Audit": "Supported",
            "Installed": 44, "Left_In_Barn": 2,
        })

    def test_farm_haven_shortage(self):
        source = (ROOT / "examples/farm_haven_fence.uypo").read_text(encoding="utf-8")
        self.expect_stall(source.replace("Starting_Count := 46", "Starting_Count := 43"), "Falsifier_Triggered")
        self.assertEqual(self.run_code("[Barn.Level, Fence.Level, Claim.Status]"), [43, 0, "Refuted"])

    def test_harness_rejects_false_positives(self):
        report = self.run_code("""
            Import Test_Harness as T
            Suite := T.Default_Test_Suite("Failures")
            Suite.Add_Case(T.Test_Case.New("empty", "No checks", { [] }))
            Suite.Add_Case(T.Test_Case.New("wrong", "Wrong kind", { True }))
            Suite.Add_Case(T.Test_Case.New("raised", "Unexpected", { 1 / 0 }))
            Suite.Add_Case(T.Test_Case.New("returned", "Returned", { Stall("Fault") }))
            Suite.Add_Case(T.Test_Case.New("mixed", "One false", { [T.Assert_True(True), T.Assert_Eq(1, True)] }))
            Suite.Add_Case(T.Test_Case.New("good", "Keep going", { T.Assert_Eq(1, 1) }))
            Suite.Run_Suite()
        """)
        self.assertEqual((report["Passed_Count"], report["Failed_Count"], report["Stall_Errors"]), (1, 5, 2))
        self.assertFalse(report["All_Passed"])
        self.assertEqual(self.run_code("Suite.Stop_On_Failure = True\nSuite.Run_Suite().Total_Cases"), 1)

    def test_routing(self):
        self.run_code("Import Processor_Kernel as K")
        for score, risk, decision in [
            (0.8, "low", "auto_commit"), (0.8, "structural", "queue_proposal"),
            (0.45, "medium", "soft_disambiguate"), (0.1, "critical", "hard_hold"),
            (0.44, "low", "productive_stall")
        ]:
            self.assertEqual(self.run_code(f'K.Classify({score}, "{risk}")')["Decision"], decision)
        self.expect_stall('K.Classify(0.9, "typo")', "Unknown_Risk")
        self.expect_stall("K.Classify(1.1)", "Confidence_Out_Of_Range")

    def test_focus_rollback_keeps_test_bindings_live(self):
        self.run_code("""
            Import Test_Harness as T
            Import Processor_Kernel as K
            Import Systems
            P := K.Default_Processor(120)
            P.Attention_Window.Lock_Focus(True)
            X := 1
            Probe := T.Test_Case.New("probe", "Captured variable", { T.Assert_Eq(X, 7) })
        """)
        self.expect_stall('P.Focus_Dictionary("Systems", 80)', "Focus_Locked")
        self.assertTrue(self.run_code("X = 7\nProbe.Body.Run().Passed"))
        self.assertTrue(self.run_code("P.Attention_Window.Pointer.Locked"))

    def test_host_grants(self):
        self.run_code("Import Host_Broker as B")
        self.assertEqual(self.run_code("B.Default_Manifest().Granted"), ["Emit"])
        self.expect_stall('B.Check_Capability("File_Write")', "Missing_Capability")
