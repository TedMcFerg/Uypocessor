"""Regression coverage using the original v6 sources and a fresh database per console."""
from pathlib import Path
import sys
import tempfile
import unittest

from uypocessor.evaluator import UypoStall, to_plain_data
from uypocessor.processor import Processor, ProjectError
from uypocessor.uypo_loader import UypoLoader
from uypocessor.uypo_writer import format_program

ROOT = Path(__file__).resolve().parents[1]
V6 = ROOT / "Uypo-cessor"
MASTER = ROOT / "dictionaries/core/master_dictionary_v7.uypo"
sys.path.insert(0, str(V6))
try:
    from processor import UypoProcessor, extract_uypocode_from_markdown
    from uypo_parser import _SELFTEST_SAMPLES, UypoParser as V6Parser
finally:
    sys.path.pop(0)


class MasterV7(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.parser = V6Parser()
        cls.loader = UypoLoader()
        cls.loader.scan()
        cls.current = cls.loader.parser

    def old_console(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        legacy = UypoProcessor(str(Path(folder.name) / "test.db"), ollama_model=None)
        self.addCleanup(legacy.db.conn.close)
        self.assertTrue(legacy.load_path(str(MASTER)))
        self.assertEqual(legacy.drain()[-1]["result"]["registered_dictionary"], "Master_Dictionary@7.0.0")
        return legacy

    def submit(self, legacy, source):
        self.assertTrue(legacy.ingest(source, from_file=True))
        results = legacy.drain()
        for result in results:
            self.assertEqual(result["status"], "Done", str(result)[:350])
        return results[-1]

    def test_original_v6_sources_and_round_trip(self):
        samples = dict(_SELFTEST_SAMPLES)
        # These nine files contain v6 parser examples, including independent
        # snippets. Parsing them together does not execute handbook examples.
        for name in [
            "Uypocode_Master_Dictionary_v0_6.md", "Persistence_Bridge.md",
            "Uypocode_Character_Suit_Dictionary v1.md", "uypocode_processor_kernel_bootstrap.md",
            "uypocode_memory_store_dictionary_v1_0.md", "uypocode_attention_router_dictionary_v1_0.md",
            "uypocode_evidence_and_inquiry_dictionary_v1_0.md", "uypocode_test_harness_dictionary_v1_0.md",
            "readme.md",
        ]:
            samples[name] = extract_uypocode_from_markdown((V6 / name).read_text(encoding="utf-8"))
        for name, source in samples.items():
            with self.subTest(name=name):
                self.assertTrue(source.strip())
                self.assertTrue(self.parser.parse_canonical(source).ok)
                parsed = self.current.parse(source, mode="Strict")
                self.assertTrue(parsed.ok, parsed.stall)
                rendered = format_program(parsed.program)
                reparsed = self.current.parse(rendered, mode="Strict")
                self.assertTrue(reparsed.ok, reparsed.stall)

    def test_same_master_and_tank_program_on_both_runtimes(self):
        legacy = self.old_console()
        self.submit(legacy, 'Import Master_Dictionary@"7.0.0"')
        tank = extract_uypocode_from_markdown((V6 / "readme.md").read_text(encoding="utf-8"))
        with Processor() as p:
            # The v6 console has a flat registry. Selective import provides
            # the same spellings to the shared code on a scoped processor.
            imports = 'Import Master_Dictionary@"7.0.0".{Specification, Operations, Check_Import, Diagnose}'
            self.assertTrue(p.execute(imports).ok)
            expected = self.submit(legacy, tank)["emitted"]
            actual = p.execute(tank)
            self.assertTrue(actual.ok, actual.stall)
            self.assertEqual(list(actual.emitted), expected)
            self.assertEqual(expected, [{"Level": {"From": 2, "To": 7}}])
            for source in [
                'Specification()', 'Operations("Number")',
                'Check_Import("Meter", ["1.0.0", "1.1.0"], "1.0.0")',
                'Diagnose("6.0", "Open", "Call", "Instance", "Absent", "Missing_Field")',
                'Diagnose("7.0", "Open", "Call", "Instance", "Absent", "Missing_Field")',
                'T.Level', 'Other := T.Copy()\nOther.Level = 5\n[T.Level, Other.Level]',
                'T.Restore(Base)\nT.Level', '[3, 9].At(1)', '[3, 9].At(8).Try(17)',
                '"12.5".To_Number().Min(13).Max(1).To_Text()', '(1 / 0).Try(23)',
            ]:
                with self.subTest(source=source):
                    expected = self.submit(legacy, source)["result"]
                    actual = p.execute(source)
                    self.assertTrue(actual.ok, actual.stall)
                    self.assertEqual(actual.value, expected)

    def test_same_review_sequence_on_both_runtimes(self):
        legacy = self.old_console()
        self.submit(legacy, 'Import Master_Dictionary@"7.0.0"')
        # Named constructors and Each are supported by both consoles.
        # These evidence records are fixtures, never executable code.
        source = """
            Request := Relation_Request.New(Receiver_Type = "Lib.Meter", Member = "Can_Read",
                Call_Source = "A.Can_Read()", Intent = "Check visibility",
                Example = "public meter", Counterexample = "private meter")
            Draft := Candidate.New(Candidate_ID = "c", Request = Request, Source = "fixture",
                Origin = "Human", Effect = "Read", Base_Revision = 1, Context_ID = "lab")
            Initial := Next_Step(Draft, [], 1, "lab")
            Evidence := []
            Required_Checks("Read").Each(K) {
                Evidence = Evidence.Append(Check.New(Candidate_ID = "c", Trial_ID = "trial",
                    Kind = K, Passed = True, Evidence_ID = "proof/" + K))
            }
            Ready := Next_Step(Draft, Evidence, 1, "lab")
            Verdict := Review.New(Candidate_ID = "c", Trial_ID = "trial", Decision = "Accept", Reviewer = "tester")
            [Initial, Ready, Next_Step(Draft, Evidence, 1, "lab", Verdict)]
        """
        expected = self.submit(legacy, source)["result"]
        self.assertEqual(expected, ["Run_Checks", "Request_Review", "Request_Installation"])
        with Processor() as p:
            imports = 'Import Master_Dictionary@"7.0.0".{Relation_Request, Candidate, Check, Review, Next_Step, Required_Checks}'
            result = p.execute(imports + "\n" + source)
            self.assertTrue(result.ok, result.stall)
            self.assertEqual(result.value, expected)

    def test_existing_v6_dictionaries_with_v7(self):
        paths = [V6 / f"uypocode_{n}_dictionary_v1_0.md" for n in
                 ("attention_router", "memory_store", "evidence_and_inquiry", "test_harness")]
        loader = UypoLoader([*paths, MASTER], parser=self.current, allow_markdown=True)
        loader.scan()
        self.assertFalse(loader.parse_errors)
        result = loader.evaluator.eval_source("""
            Import Master_Dictionary@"7.0.0" as M
            Import Attention_Router@"1.0.0" as A
            Import Memory_Store@"1.0.0" as B
            Import Evidence_And_Inquiry@"1.0.0" as E
            Import Test_Harness@"1.0.0" as T
            [A.Default_Attention_Window(125).Token_Budget, B.Default_Memory_Bank().Current_Tick,
                E.Valid_Claim_Statuses().Contains("Supported"),
                T.Assert_Eq(M.Source_Profile("6.0").Legacy, True).Passed]
        """, mode="Strict")
        self.assertNotIsInstance(result, UypoStall, str(result))
        self.assertEqual(to_plain_data(result), [125, 0, True, True])

    def test_versioned_module_import_and_replay(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "dictionaries").mkdir()
            source = '''Dictionary Measurements {
                Version = "1.2.0"
                Language = "6.0"
                Exports = All
            }
            Structure Reading {
                Value
                Scale = 2
                Boundary: Text = "lab"
            }
            Relation Reading.Scaled() -> Number : Read {
                Self.Value * Self.Scale
            }
            Function Empty() -> Null { Null }'''
            self.assertTrue(self.parser.parse_canonical(source).ok)
            file = root / "dictionaries" / "measurements.uypo"
            file.write_text(source, encoding="utf-8")
            with Processor(root) as p:
                result = p.execute('''Import Measurements@"1.2.0" as Lab
                    Import Master_Dictionary@"7.0.0" as M
                    Sample := Lab.Reading.New(Value = 3)
                    [Sample.Boundary, Sample.Scaled(), Lab.Empty(), M.Specification().Target]''')
                self.assertTrue(result.ok, result.stall)
                self.assertEqual(result.value, ["lab", 6, None, "7.0.0"])
            with Processor(root) as p:
                self.assertEqual(p.execute("Sample.Scaled()").value, 6)
                self.assertEqual(p.execute('Import Measurements@"2.0.0"').stall["reason"], "Version_Mismatch")
            file.write_text(source.replace('"6.0"', '"8.0"'), encoding="utf-8")
            with self.assertRaisesRegex(ProjectError, "Unsupported Language"):
                Processor(root)

    def test_module_local_recovery_and_export_defaults(self):
        legacy = self.old_console()
        body = 'Function Lookup(R: Record) { R.Get("Reading").Try(12) }'
        self.submit(legacy, body)
        expected = self.submit(legacy, '[Lookup((Units = "kg")), Lookup((Reading = Null))]')["result"]
        self.assertEqual(expected, [12, None])
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for name, language, exports in [
                ("Earlier", "6.0", ""), ("Hidden", "6.0", "Exports = []"),
                ("Current", "6.1", "Exports = [Lookup]"),
            ]:
                module = f'Dictionary {name} {{\nLanguage = "{language}"\n{exports}\n{body}\n}}'
                (root / f"{name}.uypo").write_text(module, encoding="utf-8")
            with Processor(dictionary_paths=[root]) as p:
                result = p.execute('''Import Earlier as A
                    Import Hidden as B
                    Import Current as C
                    Absent := (Units = "kg")
                    [A.Lookup(Absent), A.Lookup((Reading = Null)), C.Lookup(Absent), Absent.Get("Reading")]''')
                self.assertTrue(result.ok, result.stall)
                self.assertEqual(result.value, expected + [None, None])
                self.assertEqual(p.execute("B.Lookup(Absent)").stall["reason"], "Private_Symbol")

    def test_v6_recovery_and_quoted_calls_are_lazy(self):
        with Processor() as p:
            result = p.execute('''
                Proposal := Semantic_Proposal(Source_Text = "shift", Confidence = "Medium",
                    Candidate = -> Loop.Attenuate(Host.Emit("must stay inert")))
                Question := Productive_Stall(Reason = "Pending", Yield = "observe")
                [Proposal.Confidence, Proposal.Candidate, False.Must("present"),
                    Question.Try(42).Reason, 8.Try(Host.Emit("unused")), Null.Try(1)]
            ''')
            self.assertTrue(result.ok, result.stall)
            self.assertEqual(result.emitted, ())
            self.assertEqual(result.value[0], "Medium")
            self.assertEqual(result.value[1]["target"], 'Loop.Attenuate(Host.Emit("must stay inert"))')
            self.assertEqual(result.value[2:], [False, "Pending", 8, None])
            self.assertEqual(p.execute('Null.Must("missing")').stall["reason"], "Requirement_Unmet")
            self.assertEqual(p.execute("[1].At(-1)").stall["reason"], "Index_Out_Of_Bounds")
            self.assertEqual(p.execute("[1].Get(2, 12)").value, 12)

    def test_v6_precise_english_and_rollback(self):
        with Processor() as p:
            p.execute("Structure Tank { Level: Number }")
            for line in [
                "Create T as a new Tank with Level = 2.", "Save snapshot of T as Base.",
                "Set Level of T to 10.", 'Require that T.Level >= 0, otherwise "Negative stock".',
                "Set T's Level to 4.", "Restore T from Base.", "Inspect T.",
            ]:
                result = p.execute(line, guided=True)
                self.assertTrue(result.ok, result.stall)
                self.assertEqual(result.surface, "Precise_English")
            self.assertEqual(result.value["Fields"]["Level"], 2)
            caught = p.execute('''Alias := T
                Try { Transaction { T.Delete()
                    Must False Else "cancel" } } On_Stall { It.Reason }
                Alias.Level''')
            self.assertEqual(caught.value, 2, caught.stall)
            self.assertTrue(p.execute("T.Delete()").ok)
            self.assertEqual(p.execute("Alias.Level").stall["reason"], "Deleted_Instance")

    def test_original_master_pin_replays_without_changing_new_projects(self):
        key = ("Master_Dictionary", "7.0.0")
        query = 'M.Diagnose("6.1", "Open", "Call", "Instance", "Absent").Action'
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / "prior.db"
            with Processor(db=db) as old:
                archive = UypoLoader([ROOT / "compat/master_dictionary_v7_6747a12.uypo"], parser=old.parser)
                archive.scan()
                old.loader.index[key] = archive.index[key]
                old.loader.by_name[key[0]] = archive.by_name[key[0]]
                self.assertTrue(old.execute('Import Master_Dictionary@"7.0.0" as M').ok)
                self.assertEqual(old.execute(query).value, "Propagate_Stall")
            with Processor(db=db) as reopened:
                self.assertEqual(reopened.execute(query).value, "Propagate_Stall")
                self.assertEqual(reopened.loader.index[key].sha256, archive.index[key].sha256)
            with Processor() as new:
                self.assertTrue(new.execute('Import Master_Dictionary@"7.0.0" as M').ok)
                self.assertEqual(new.execute(query).value, "Suggest_Existing_Composition")

    def test_release_contract(self):
        with Processor() as p:
            demo = p.run(ROOT / "examples/master_v7.uypo")
            self.assertTrue(demo.ok, demo.stall)
            self.assertEqual(demo.value["Legacy"], "Suggest_Existing_Composition")
            self.assertEqual(demo.value["Open"], "Request_Relation_Draft")
            source = (ROOT / "tests/v7_contract.uypo").read_text(encoding="utf-8")
            # Exercise the original draft cases against the released pin as well.
            result = p.execute(source.replace('@"7.0.0-draft.1"', '@"7.0.0"'))
            self.assertTrue(result.ok, result.stall)
            self.assertEqual(result.value["Passed_Count"], 5)
            self.assertEqual(sum(len(case["Checks"]) for case in result.value["Results"]), 37)
            for version in ("6.0", "6.1", "7.0"):
                verdict = p.execute(f'M.Diagnose("{version}", "Open", "Call", "Instance", "Absent")')
                expected = "Request_Relation_Draft" if version == "7.0" else "Suggest_Existing_Composition"
                self.assertEqual(verdict.value["Action"], expected)
            known = p.execute('M.Diagnose("7.0", "Open", "Call", "Instance", "Callable", "Insufficient_Water")')
            self.assertEqual(known.value["Action"], "Propagate_Stall")
            self.assertEqual(known.value["Original_Reason"], "Insufficient_Water")
            denied = p.execute('M.Diagnose("7.0", "Open", "Call", "Instance", "Absent", "Missing_Capability")')
            self.assertEqual(denied.value["Action"], "Propagate_Stall")
            for source, reason in [
                ('M.Check_Access("Read", "Write", [], [])', "Effect_Violation"),
                ('M.Check_Access("Write", "Read", ["Clock"], [])', "Missing_Capability"),
                ('M.Check_Access("Write", "Read", ["Emit"], ["Emit"], True)', "External_In_Transaction"),
                ('M.Check_Import("A", ["1", "2"])', "Ambiguous_Version"),
                ('M.Check_Import("A", ["1"], "2")', "Version_Mismatch"),
                ('M.Source_Profile("8.0")', "Unsupported_Language"),
            ]:
                with self.subTest(source=source):
                    self.assertEqual(p.execute(source).stall["reason"], reason)
