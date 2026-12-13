"""Prove that discovery reuses visible declarations and never acts on a suggestion."""
import io
import json
import tempfile
import unittest
from contextlib import redirect_stdout
from dataclasses import FrozenInstanceError
from pathlib import Path

from uypocessor.__main__ import main
from uypocessor.processor import Processor

GREENHOUSE = Path(__file__).resolve().parents[1] / "examples" / "greenhouse"


class DiscoveryTests(unittest.TestCase):
    def open(self, project=GREENHOUSE, mode="Open", language="7.0", **kwargs):
        return self.enterContext(Processor(project, db=":memory:", language=language, mode=mode, **kwargs))

    def test_guard_uses_alias_named_parameters_and_live_inputs(self):
        p = self.open()
        before = p.revision
        result = p.execute("Tank.Can_Water(Per_Bed = Rate, Beds = Beds)")
        self.assertEqual(result.stall["reason"], "Missing_Field")
        self.assertEqual(result.resolution.action, "Request_Relation_Draft")
        self.assertEqual(result.discovery.status, "Review_Suggestions")
        hit, = result.discovery.suggestions
        self.assertEqual((hit.kind, hit.origin, hit.version, hit.effect),
                         ("Precondition", "Irrigation.Reservoir.Water", "1.0.0", "Read"))
        self.assertEqual(hit.expression, "Tank.Liters >= Garden.Required(Beds, Rate)")
        with self.assertRaises(FrozenInstanceError):
            hit.expression = "True"
        self.assertEqual(p.revision, before)
        self.assertEqual(p.execute("[Tank.Liters, Tank.Runs]", preview=True).value, [40, 0])
        for beds, liters, expected in [(6, 18, True), (6, 17, False), (4, 12, True), (7, 18, False)]:
            probe = f"Beds = {beds}\nTank.Liters = {liters}\n{hit.expression}"
            self.assertIs(p.execute(probe, preview=True).value, expected)
        self.assertEqual(p.execute("Beds = 0\n" + hit.expression, preview=True).stall["reason"], "Invalid_Beds")
        self.assertEqual(p.revision, before)
        self.assertFalse(p.workspace.proposals)

    def test_selective_imports_and_shadowing(self):
        p = self.open(None)
        setup = '''Import Systems.{Stock}
            Bin := Stock.New("Bin", "parts", 5)'''
        self.assertTrue(p.execute(setup).ok)
        self.assertEqual(p.execute("Bin.Assess_Supply(4)").discovery.status, "No_Match")
        self.assertTrue(p.execute("Import Systems.{Assess_Supply}").ok)
        result = p.execute("Bin.Assess_Supply(4..9)")
        hit, = result.discovery.suggestions
        self.assertEqual(hit.expression, "Assess_Supply(Bin, 4..9)")
        self.assertEqual(p.execute(hit.expression, preview=True).value["Status"], "Uncertain")
        shadowed = p.execute('''Function Query(Assess_Supply) : Read { Bin.Assess_Supply(2) }
            Query(0)''')
        self.assertEqual(shadowed.discovery.status, "No_Match")
        self.assertEqual(p.execute("Bin.Validate_Stock()").discovery.status, "No_Match")

    def test_stock_function_and_related_result(self):
        p = self.open()
        self.assertTrue(p.execute('Import Systems as Depot\nBin := Depot.Default_Stock("Bin", "parts", 6)').ok)
        for source, kind in [("Bin.Assess_Supply(4)", "Function"), ("Bin.Can_Dispatch(4)", "Related")]:
            hit, = p.execute(source).discovery.suggestions
            self.assertEqual((hit.kind, hit.expression), (kind, "Depot.Assess_Supply(Bin, 4)"))
        self.assertEqual(p.execute("Bin.Assess_Supply(4, 8)").discovery.status, "No_Match")
        self.assertEqual(p.execute("Bin.Assess_Supply(Other = 3)").discovery.status, "No_Match")
        self.assertEqual(p.execute('Bin.Assess_Supply("four")').discovery.status, "No_Match")
        self.assertEqual(p.execute("Bin.Transfer(Bin, 1)").discovery.status, "No_Match")
        self.assertEqual(p.execute("Tank.Get_Liters()").discovery.suggestions[0].expression, "Tank.Liters")

    def test_session_guards_overrides_effects_and_types(self):
        p = self.open(None)
        setup = p.execute('''Structure Bin { Level: Number }
            Structure Crate extends Bin { Unit: Text = "each" }
            Relation Bin.Take(Count: Number) : Write {
                Must Self.Level >= Count Else "Short"
                Self.Level = Self.Level - Count
            }
            Relation Bin.Count_Units(Scale: Number = 1) : Read { Self.Level * Scale }
            Relation Bin.Change_Value() : Write { Self.Level = 0 }
            Relation Bin.Report_Count() : Read, External("Emit") { Host.Emit(Self.Level) }
            Box := Crate.New(Level = 10)''')
        self.assertTrue(setup.ok, setup.stall)
        hit, = p.execute("Box.Can_Take(Count = 3)").discovery.suggestions
        self.assertEqual(hit.expression, "Box.Level >= 3")
        self.assertEqual(p.execute("Box.Count()").discovery.suggestions[0].expression, "Box.Count_Units()")
        for source in ("Box.Change()", "Box.Report()", "Box.Count(1, 2)", "Box.Can_Take(True)"):
            self.assertEqual(p.execute(source).discovery.status, "No_Match", source)
        self.assertTrue(p.execute("Relation Crate.Count_Units() : Write { Self.Level = 0 }").ok)
        self.assertEqual(p.execute("Box.Count()").discovery.status, "No_Match")
        self.assertEqual(p.execute("Box.Level").value, 10)

    def test_private_helper_and_missing_capabilities(self):
        with tempfile.TemporaryDirectory() as path:
            for name, requires, exports in [("Local", "[]", "[Meter]"),
                                            ("Remote", '["Clock"]', "[Meter, Cost]")]:
                Path(path, name + ".uypo").write_text(f'''Dictionary {name} {{
                    Version = "2.0.0"
                    Requires = {requires}
                    Exports = {exports}
                    Structure Meter {{ Credit: Number }}
                    Function Cost(N: Number) : Pure {{ N + 1 }}
                    Relation Meter.Spend(N: Number) : Write {{
                        Price := Cost(N)
                        Must Self.Credit >= Price Else "Low"
                        Self.Credit = Self.Credit - Price
                    }}
                }}''', encoding="utf-8")
            p = self.open(None, dictionary_paths=[path])
            for name in ("Local", "Remote"):
                result = p.execute(f'Import {name} as A\nX := A.Meter.New(2)\nX.Can_Spend(1)')
                self.assertEqual(result.discovery.status, "No_Match", result.stall)
                self.assertNotIn("Cost", str(result.discovery))

    def test_never_runs_arguments_or_changes_the_original_stall(self):
        p = self.open()
        for source in ('Tank.Can_Water(Host.Emit("never"), 1)', 'Tank.Can_Water(Unknown, 1)',
                       'Tank.Can_Water(Tank.Water(2, 3), 1)', 'Tank.Can_Water { Unknown() }',
                       'Garden.Reservoir.New(5).Can_Water(1, 2)'):
            result = p.execute(source)
            self.assertEqual(result.discovery.status, "Needs_Context", source)
            self.assertEqual(result.stall["reason"], "Missing_Field")
            self.assertEqual(result.emitted, ())
        for code in ("Tank.Can_Water", "Tank.Water(100, 3)", "Tank.Can_Water(6, 3).Try(0)",
                     "Tank.Can_Water(X = 1, X = 2)", "Tank.Liters", 'Stall(Reason = "Missing_Field")'):
            self.assertIsNone(p.execute(code).discovery, code)
        self.assertEqual(p.execute("[Tank.Liters, Tank.Runs]").value, [40, 0])

    def test_legacy_and_strict_modes(self):
        strict = self.open(mode="Strict")
        self.assertIsNone(strict.execute("Tank.Can_Water(6, 3)").discovery)
        guided = self.open(mode="Guided", language="6.0")
        result = guided.execute("Tank.Can_Water(6, 3)")
        self.assertEqual(result.resolution.action, "Suggest_Existing_Composition")
        self.assertEqual(result.discovery.suggestions[0].expression, "Tank.Liters >= Garden.Required(6, 3)")

    def test_rank_alias_types_duplicates_and_limit(self):
        p = self.open(None)
        setup = p.execute("""Import Systems as Depot
            Bin := Depot.Default_Stock("Bin", "parts", 5)
            Function Count(B: Depot.Stock) -> Number : Read { B.Level }
            Alternate := Count
            Function Count_A(B: Depot.Stock) -> Number : Read { B.Level }
            Function Count_B(B: Depot.Stock) -> Number : Read { B.Level }
            Function Count_C(B: Depot.Stock) -> Number : Read { B.Level }
            Function Count_D(B: Depot.Stock) -> Number : Read { B.Level }
            Function Count_E(B: Depot.Stock) -> Number : Read { B.Level }""")
        self.assertTrue(setup.ok, setup.stall)
        first = p.execute("Bin.Count()").discovery
        self.assertEqual(first, p.execute("Bin.Count()", preview=True).discovery)
        self.assertEqual(len(first.suggestions), 5)
        self.assertEqual([s.origin for s in first.suggestions],
                         ["Count", "Count_A", "Count_B", "Count_C", "Count_D"])

    def test_pure_caller_and_unimported_dependencies(self):
        with tempfile.TemporaryDirectory() as path:
            Path(path, "facade.uypo").write_text('''Import Systems as PrivateDepot
                Dictionary Facade {
                    Exports = [Make]
                    Function Make() { PrivateDepot.Default_Stock("Bin", "parts", 6) }
                }''', encoding="utf-8")
            p = self.open(None, dictionary_paths=[path])
            self.assertTrue(p.execute("Import Facade as F\nBin := F.Make()").ok)
            self.assertEqual(p.execute("Bin.Assess_Supply(1)").discovery.status, "No_Match")
            self.assertTrue(p.execute("Import Systems as S").ok)
            result = p.execute("Function CheckBin() : Pure { Bin.Assess_Supply(1) }\nCheckBin()")
            self.assertEqual(result.discovery.status, "No_Match")

    def test_cli(self):
        with redirect_stdout(io.StringIO()) as out:
            status = main(["--project", str(GREENHOUSE), "--db", ":memory:", "--json", "--language", "7.0",
                           "--mode", "Open", "--eval", "Tank.Can_Water(6, 3)"])
        result = json.loads(out.getvalue())
        self.assertEqual(status, 1)
        self.assertEqual(result["discovery"]["suggestions"][0]["expression"], "Tank.Liters >= Garden.Required(6, 3)")
        self.assertNotIn("discovery", result["stall"])
