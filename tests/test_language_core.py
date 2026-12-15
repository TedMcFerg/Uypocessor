"""Core language, parser, writer, evaluator, and extension hook tests."""

from __future__ import annotations

import unittest

from uypocessor import UypoParser, UypoWriter, Uypocessor, format_program


class LanguageCoreTests(unittest.TestCase):
    def test_parser_and_writer_roundtrip(self) -> None:
        parser = UypoParser()
        writer = UypoWriter(parser=parser)
        src = """
Structure Counter {
    Value: Number = 0
}
Relation Counter.Add(Amount: Number) -> Number : Write {
    Must Amount >= 0 Else "Negative_Amount"
    Self.Value = Self.Value + Amount
    Self.Value
}
"""
        formatted, prog = writer.verify_and_format(src)
        self.assertEqual(len(prog.statements), 2)
        reparsed = parser.parse_strict(formatted)
        self.assertTrue(reparsed.ok)
        self.assertEqual(format_program(reparsed.program), formatted)

    def test_transaction_rollback_and_effects(self) -> None:
        with Uypocessor() as proc:
            setup = """
Structure Vault {
    Coins: Number = 10
}
Relation Vault.Spend(N: Number) -> Number : Write {
    Self.Coins = Self.Coins - N
    Must Self.Coins >= 0 Else "Overdraft"
    Self.Coins
}
Function Peek(V: Vault) -> Number : Pure {
    V.Coins = 999
    V.Coins
}
V := Vault.New(Coins = 10)
"""
            self.assertTrue(proc.execute(setup).ok)

            # Pure function must reject field mutation
            pure_res = proc.execute("Peek(V)")
            self.assertFalse(pure_res.ok)
            self.assertEqual(proc.query("V.Coins").value, 10)

            # Transaction rolls back partial mutation on stall
            tx_res = proc.execute("Transaction { V.Spend(4); V.Spend(9) }")
            self.assertFalse(tx_res.ok)
            self.assertEqual(proc.query("V.Coins").value, 10)

            # Valid spend commits
            ok_res = proc.execute("V.Spend(4)")
            self.assertTrue(ok_res.ok)
            self.assertEqual(ok_res.value, 6)
            self.assertEqual(proc.query("V.Coins").value, 6)

    def test_imprecision_and_sketch_shorthand(self) -> None:
        with Uypocessor(mode="Open") as proc:
            # Ranges & spreads
            r = proc.execute("Demand := 40..48; Demand.Center")
            self.assertTrue(r.ok)
            self.assertEqual(r.value, 44.0)

            # Open-mode loose sketch shorthand compiles cleanly and replays strictly
            s = proc.execute("Table : legs=4, top=flat")
            self.assertTrue(s.ok)
            self.assertEqual(s.surface, "Loose_Sketch")
            self.assertEqual(proc.query("Table.legs").value, 4)
            self.assertEqual(proc.query("Table.top").value, "flat")

    def test_optional_extension_and_tool_hooks(self) -> None:
        with Uypocessor() as proc:
            proc.register_extension(
                "Double",
                lambda evaluator, pos, named: pos[0] * 2,
            )
            proc.register_tool(
                "Ping",
                lambda args: f"pong:{args.get('msg', '')}",
            )
            res = proc.execute("Workspace.Double(21)")
            self.assertTrue(res.ok)
            self.assertEqual(res.value, 42)

            tool_res = proc.execute('Host.Invoke_Tool("Ping", (msg = "hi"))')
            self.assertTrue(tool_res.ok)
            self.assertEqual(tool_res.value, "pong:hi")

    def test_emit_buffering(self) -> None:
        with Uypocessor() as proc:
            res = proc.execute('Host.Emit("hello"); 123')
            self.assertTrue(res.ok)
            self.assertEqual(res.value, 123)
            self.assertEqual(res.emitted, ("hello",))


if __name__ == "__main__":
    unittest.main()
