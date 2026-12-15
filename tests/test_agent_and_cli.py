"""Mock-LLM Agent loop and CLI / NDJSON --stdio tests."""

from __future__ import annotations

from contextlib import redirect_stdout
import io
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any, Sequence
import unittest
from unittest.mock import patch

from uypocessor import Agent, LLMProvider, Uypocessor
from uypocessor.__main__ import main as cli_main


class FakeLLM(LLMProvider):
    """Scripted offline LLM provider for deterministic agent tests."""

    name = "fake"

    def __init__(self, responses: list[dict[str, Any]]) -> None:
        super().__init__(model="fake-1")
        self._responses = list(responses)
        self.calls: list[tuple[str, list[dict[str, str]]]] = []

    def complete_json(
        self,
        system: str,
        messages: Sequence[dict[str, str]],
        *,
        temperature: float = 0.2,
    ) -> dict[str, Any]:
        self.calls.append((system, list(messages)))
        if not self._responses:
            return {"action": "final", "reply": "done"}
        return self._responses.pop(0)


SHOP_DICT = """
Dictionary Shop {
    "Minimal inventory tracker."
    Version = "1.0.0"
    Language = "6.1"
    Mode = Strict
    Exports = [Bin]

    Structure Bin {
        Count: Number = 10
    }

    Relation Bin.Take(N: Number) -> Number : Write {
        Must N > 0 Else "Invalid_Count"
        Must Self.Count >= N Else "Out_Of_Stock"
        Self.Count = Self.Count - N
        Self.Count
    }
}
"""


class AgentAndCLITests(unittest.TestCase):
    def test_agent_explores_previews_executes_and_replies(self) -> None:
        with TemporaryDirectory() as tmp:
            folder = Path(tmp)
            (folder / "shop.uypo").write_text(SHOP_DICT, encoding="utf-8")
            (folder / "start.uypo").write_text(
                'Import Shop@"1.0.0" as S\nCrate := S.Bin.New(Count = 12)\n',
                encoding="utf-8",
            )

            llm = FakeLLM(
                [
                    {"action": "describe_dict", "args": {"name": "Shop"}, "thought": "Inspect signatures"},
                    {"action": "preview", "args": {"source": "Crate.Take(4)"}, "thought": "Verify safely"},
                    {"action": "execute", "args": {"source": "Crate.Take(4)"}, "thought": "Commit change"},
                    {"action": "final", "reply": "Took 4 items; 8 remain in Crate."},
                ]
            )

            with Uypocessor(folders=[folder]) as proc:
                agent = Agent(proc, llm, max_turns=6)
                res = agent.run("Take 4 items from the crate.")
                self.assertTrue(res.ok)
                self.assertEqual(res.reply, "Took 4 items; 8 remain in Crate.")
                self.assertEqual([s.tool for s in res.steps], ["describe_dict", "preview", "execute"])
                self.assertEqual(proc.query("Crate.Count").value, 8)

    def test_agent_preview_only_never_commits(self) -> None:
        with TemporaryDirectory() as tmp:
            folder = Path(tmp)
            (folder / "shop.uypo").write_text(SHOP_DICT, encoding="utf-8")
            (folder / "start.uypo").write_text(
                'Import Shop@"1.0.0" as S\nCrate := S.Bin.New(Count = 12)\n',
                encoding="utf-8",
            )

            llm = FakeLLM(
                [
                    {"action": "execute", "args": {"source": "Crate.Take(5)"}},
                    {"action": "final", "reply": "Previewed taking 5; would leave 7."},
                ]
            )

            with Uypocessor(folders=[folder]) as proc:
                agent = Agent(proc, llm, auto_commit=False)
                res = agent.run("Take 5 items")
                self.assertTrue(res.ok)
                self.assertTrue(res.steps[0].result.get("preview_only"))
                # State stayed unchanged at 12
                self.assertEqual(proc.query("Crate.Count").value, 12)

    def test_cli_eval_and_stdio_pipe(self) -> None:
        out = io.StringIO()
        with redirect_stdout(out):
            code = cli_main(["--eval", "A := 6; A * 7", "--json"])
        self.assertEqual(code, 0)
        payload = json.loads(out.getvalue())
        self.assertTrue(payload["ok"])
        self.assertEqual(payload["value"], 42)

        # NDJSON --stdio round-trip
        stdin_lines = "\n".join(
            [
                json.dumps({"id": 1, "op": "eval", "source": "X := 10"}),
                json.dumps({"id": 2, "op": "preview", "source": "X = 99; X"}),
                json.dumps({"id": 3, "op": "query", "source": "X"}),
                json.dumps({"id": 4, "op": "snapshot", "label": "ten"}),
                json.dumps({"id": 5, "op": "eval", "source": "X = 25; X"}),
                json.dumps({"id": 6, "op": "restore", "snapshot": "ten"}),
                json.dumps({"id": 7, "op": "query", "source": "X"}),
            ]
        ) + "\n"
        out2 = io.StringIO()
        with patch("sys.stdin", io.StringIO(stdin_lines)), redirect_stdout(out2):
            code2 = cli_main(["--stdio"])
        self.assertEqual(code2, 0)
        responses = [json.loads(line) for line in out2.getvalue().splitlines() if line.strip()]
        self.assertEqual(len(responses), 7)
        self.assertEqual(responses[1]["value"], 99)   # preview saw 99
        self.assertEqual(responses[2]["value"], 10)   # query still sees 10
        self.assertEqual(responses[4]["value"], 25)   # committed 25
        self.assertEqual(responses[6]["value"], 10)   # restored back to 10


if __name__ == "__main__":
    unittest.main()
