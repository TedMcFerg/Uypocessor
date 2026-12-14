"""Regression tests for evaluator effects, transactions, writer/parser edge cases, and built-in hardening."""
from contextlib import redirect_stderr, redirect_stdout
from http.client import HTTPException
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from uypocessor.__main__ import console, draft
from uypocessor.evaluator import UypoEvaluator, UypoStall
from uypocessor.processor import Processor
from uypocessor.uypo_loader import UypoLoader
from uypocessor.uypo_parser import UypoParser
from uypocessor.uypo_writer import format_node

ROOT = Path(__file__).resolve().parents[1]
GREENHOUSE = ROOT / "examples" / "greenhouse"


class EffectAndTransactionTests(unittest.TestCase):
    def test_restore_enforces_read_only_and_effect_scopes(self):
        with Processor() as p:
            setup = p.execute("""
                Structure Sealed : Read_Only { Level: Number }
                Structure Tank { Level: Number }
                S := Sealed.New(10)
                S_Snap := S.Snapshot()
                T := Tank.New(10)
                T_Snap := T.Snapshot()
                T.Level = 20
                Function Pure_Restore(X: Tank, Snap: Snapshot) -> Tank : Pure {
                    X.Restore(Snap)
                }
                Function Read_Restore(X: Tank, Snap: Snapshot) -> Tank : Read {
                    X.Restore(Snap)
                }
                Function Write_Restore(X: Tank, Snap: Snapshot) -> Tank : Write {
                    X.Restore(Snap)
                }
            """)
            self.assertTrue(setup.ok, setup.stall)
            self.assertEqual(p.execute("S.Restore(S_Snap)").stall["reason"], "Read_Only_Mutation")
            self.assertEqual(p.execute("Pure_Restore(T, T_Snap)").stall["reason"], "Effect_Violation")
            self.assertEqual(p.execute("Read_Restore(T, T_Snap)").stall["reason"], "Effect_Violation")
            self.assertEqual(p.execute("T.Level").value, 20)
            ok = p.execute("Write_Restore(T, T_Snap)\nT.Level")
            self.assertTrue(ok.ok, ok.stall)
            self.assertEqual(ok.value, 10)

    def test_sketch_and_outer_variable_effect_checks(self):
        with Processor() as p:
            setup = p.execute("""
                Count := 1
                Sketch Draft : Legs = 4
                Function Mutate_Outer() -> Number : Pure {
                    Count = 99
                    Count
                }
                Function Mutate_Sketch(S: Sketch) -> Number : Read {
                    S.Legs = 8
                    S.Legs
                }
                Function Local_Work() -> Number : Pure {
                    Local := 0
                    Sketch Temp : Legs = 2
                    Temp.Legs = 4
                    [1, 2, 3].Each(N) { Local = Local + N }
                    Local + Temp.Legs
                }
            """)
            self.assertTrue(setup.ok, setup.stall)
            self.assertEqual(p.execute("Mutate_Outer()").stall["reason"], "Effect_Violation")
            self.assertEqual(p.execute("Mutate_Sketch(Draft)").stall["reason"], "Effect_Violation")
            self.assertEqual(p.execute("[Count, Draft.Legs]").value, [1, 4])
            self.assertEqual(p.execute("Local_Work()").value, 10)

    def test_monotonic_frame_id_blocks_factory_returned_instance_in_pure_scope(self):
        with Processor() as p:
            setup = p.execute("""
                Structure Box { Value: Number }
                Relation Box.Set_Value(V: Number) -> Number : Write {
                    Self.Value = V
                    Self.Value
                }
                Function Make_Box(V: Number) -> Box : Pure {
                    Box.New(V)
                }
                Function Sneaky_Pure(B: Box) -> Number : Pure {
                    B.Set_Value(99)
                }
                Function Local_Write_In_Pure() -> Number : Pure {
                    Local := Box.New(1)
                    Local.Set_Value(5)
                }
                B := Make_Box(10)
            """)
            self.assertTrue(setup.ok, setup.stall)
            self.assertEqual(p.execute("Sneaky_Pure(B)").stall["reason"], "Effect_Violation")
            self.assertEqual(p.execute("B.Value").value, 10)
            self.assertEqual(p.execute("Local_Write_In_Pure()").value, 5)

    def test_transaction_rolls_back_top_level_closure_sketch_and_registry(self):
        with Processor() as p:
            result = p.execute("""
                Function Make_Counter() -> Logic {
                    N := 0
                    {
                        N = N + 1
                        N
                    }
                }
                Counter := Make_Counter()
                Sketch Note : Status = "open"
                Alias := Note
                Aborted := Transaction {
                    Counter.Run()
                    Note.Status = "closed"
                    Import Systems@"0.1.0" as S
                    Structure Ghost { X: Number }
                    Relation Ghost.Ping() -> Number : Pure { 1 }
                    Must False Else "Abort_All"
                }
                (
                    Reason = Aborted.Reason,
                    Next_Count = Counter.Run(),
                    Note_Status = Note.Status,
                    Alias_Status = Alias.Status
                )
            """)
            self.assertTrue(result.ok, result.stall)
            self.assertEqual(
                result.value,
                {"Reason": "Abort_All", "Next_Count": 1, "Note_Status": "open", "Alias_Status": "open"},
            )
            self.assertNotIn("Systems", p.workspace.modules)
            self.assertNotIn("Ghost", p.workspace.structures)
            self.assertNotIn(("Ghost", "Ping"), p.workspace.relations)


class WriterAndParserTests(unittest.TestCase):
    def test_precedence_round_trip_preserves_meaning(self):
        parser = UypoParser()
        evaluator = UypoEvaluator(parser=parser)
        cases = [
            ("not (False and True)", True),
            ("not (True or False)", False),
            ("-(3 + 4)", -7),
            ("(-5).Abs()", 5),
            ("(2 + 3).To_Text()", "5"),
            ("(not False) == True", True),
            ("-(-4)", 4),
            ("10 - (4 - 1)", 7),
        ]
        for source, expected in cases:
            with self.subTest(source=source):
                parsed = parser.parse_strict(source)
                self.assertTrue(parsed.ok, parsed.stall)
                rendered = format_node(parsed.program.statements[0])
                reparsed = parser.parse_strict(rendered)
                self.assertTrue(reparsed.ok, f"{rendered}: {reparsed.stall}")
                self.assertEqual(format_node(reparsed.program.statements[0]), rendered)
                self.assertEqual(evaluator.eval_program(reparsed.program), expected)

    def test_relation_generator_accepts_parenthesized_unary_expressions(self):
        with Processor(GREENHOUSE, db=":memory:", language="7.0", mode="Open") as p:
            failure = p.execute("Tank.Can_Water(6, 3)")
            source = (
                "Relation Irrigation.Reservoir.Can_Water(Beds: Number, Per_Bed: Number) -> Boolean : Read {\n"
                "    not (Self.Liters < Garden.Required(Beds, Per_Bed) or Beds <= 0)\n"
                "}"
            )
            candidate = p.generate_relation(
                failure,
                intent="Check water using negated disjunction.",
                example="18 liters suffices.",
                counterexample="17 liters falls short.",
                source=source,
            )
            self.assertIn("not (", candidate.source)
            trial = p.validate_relation(
                candidate,
                example={"fields": {"Liters": 18}, "args": [6, 3], "expected": True},
                counterexample={"fields": {"Liters": 17}, "args": [6, 3], "expected": False},
            )
            self.assertEqual(trial.next_step, "Request_Review")

    def test_when_negative_number_patterns_with_whitespace_and_comments(self):
        ev = UypoEvaluator()
        res = ev.eval_source(
            """
            Function Classify(N: Number) -> Text : Pure {
                When N {
                    - 5 => "minus_five"
                    - /* comment */ 3 .. - 1 => "small_neg"
                    Else => "other"
                }
            }
            [Classify(-5), Classify(-2), Classify(0)]
            """,
            mode="Strict",
        )
        self.assertEqual(res, ["minus_five", "small_neg", "other"])

    def test_parse_file_handles_utf8_bom_and_loader_sorts_semver(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            bom_file = root / "bom.uypo"
            bom_file.write_bytes("\ufeffX := 42\nX\n".encode("utf-8"))
            parsed = UypoParser().parse_file(bom_file, mode="Strict")
            self.assertTrue(parsed.ok, parsed.stall)

            (root / "v9.uypo").write_text('Dictionary Ver { Version = "9.0.0" }\n', encoding="utf-8")
            (root / "v10.uypo").write_text('Dictionary Ver { Version = "10.0.0" }\n', encoding="utf-8")
            loader = UypoLoader(search_paths=[root])
            loader.scan()
            self.assertEqual([d.version for d in loader.by_name["Ver"]], ["10.0.0", "9.0.0"])


class BuiltinAndCliHardeningTests(unittest.TestCase):
    def test_format_blocks_attribute_and_index_traversal(self):
        ev = UypoEvaluator()
        self.assertEqual(ev.eval_source('Format("Hi {0} ({Name}) {{ok}}", "Ada", Name = "dev")', mode="Strict"),
                         "Hi Ada (dev) {ok}")
        self.assertEqual(ev.eval_source('Format("{0:.2f}", 3.14159)', mode="Strict"), "3.14")
        for expr in [
            'Format("{0.__class__}", "x")',
            'Format("{0[0]}", "x")',
            'Format("{0!r}", "x")',
        ]:
            with self.subTest(expr=expr):
                out = ev.eval_source(expr, mode="Strict")
                self.assertIsInstance(out, str)
                self.assertNotIn("class 'str'", out)

    def test_builtin_and_method_type_errors_stall_cleanly(self):
        ev = UypoEvaluator()
        cases = [
            ('"abc"[True]', "Type_Error"),
            ('"abc"[1.5]', "Type_Error"),
            ('"abc"["0"]', "Type_Error"),
            ("[1, 2].Get()", "Invalid_Arguments"),
            ("[1, 2].Get(True)", "Type_Error"),
            ('[1, 2].Get("0")', "Type_Error"),
            ('[1, 2].Slice("a")', "Type_Error"),
            ('"abc".Slice("a")', "Type_Error"),
            ("Min([])", "Invalid_Arguments"),
            ("Max([])", "Invalid_Arguments"),
            ('Min(1, "a")', "Type_Error"),
            ("Min(True, 0)", "Type_Error"),
            ('Round(1.5, "x")', "Type_Error"),
            ('(1.5).Round("x")', "Type_Error"),
            ('Approx("a", "b")', "Type_Error"),
            ('Band("X", "a", "b")', "Type_Error"),
        ]
        for expr, expected_reason in cases:
            with self.subTest(expr=expr):
                res = ev.eval_source(expr, mode="Strict")
                self.assertIsInstance(res, UypoStall, f"{expr} returned {res!r}")
                self.assertEqual(res.reason, expected_reason)

    def test_cli_draft_bounds_response_size_and_console_catches_http_exception(self):
        with Processor() as p:
            oversized = b"x" * 131073
            with patch("uypocessor.__main__.urlopen", return_value=io.BytesIO(oversized)):
                with self.assertRaisesRegex(ValueError, "too large"):
                    draft(p, "stub", "set x")

            err = io.StringIO()
            with patch("uypocessor.__main__.urlopen", side_effect=HTTPException("bad status line")), \
                 patch("builtins.input", side_effect=[":ask set x", ":q"]), \
                 redirect_stdout(io.StringIO()), redirect_stderr(err):
                self.assertEqual(console(p, model="stub"), 0)
            self.assertIn("Unable to complete command", err.getvalue())


if __name__ == "__main__":
    unittest.main()
