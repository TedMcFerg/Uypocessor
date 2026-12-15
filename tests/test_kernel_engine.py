"""Tests for the kernel-driven general Uypo engine, LLM providers, and JSON envelope CLI."""
from __future__ import annotations

import io
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from uypocessor import external_cli
from uypocessor.kernel_engine import (
    DEFAULT_HOME_DIR,
    _estimate_tokens,
    load_kernel_home,
    open_kernel_session,
)
from uypocessor.llm_provider import (
    AnthropicProvider,
    GeminiProvider,
    LLMProvider,
    NullProvider,
    OllamaProvider,
    OpenAICompatibleProvider,
    create_provider,
    parse_provider_model,
)

ANIMALS_ROOT = Path(__file__).resolve().parents[2] / "Programs" / "Animals-feature-uypocode-farm"
ANIMALS_MANIFEST = ANIMALS_ROOT / "World_Manifest.json"


class ScriptedProvider(LLMProvider):
    """Deterministic fake LLM provider returning queued JSON objects."""

    name = "scripted"
    available = True

    def __init__(self, replies: list[dict]):
        super().__init__(model="scripted-test", timeout=5)
        self._replies = list(replies)
        self.calls: list[tuple[str, dict]] = []

    def complete_json(self, system: str, prompt: str, *, temperature: float = 0.2) -> dict:
        self.calls.append((system, json.loads(prompt)))
        if not self._replies:
            raise AssertionError("ScriptedProvider ran out of queued replies.")
        return self._replies.pop(0)


class LLMProviderTests(unittest.TestCase):
    def test_provider_model_resolution(self):
        self.assertEqual(parse_provider_model(None, None), ("ollama", "ornith-1.5:9b"))
        default_provider = create_provider()
        self.assertIsInstance(default_provider, OllamaProvider)
        self.assertEqual(default_provider.model, "ornith-1.5:9b")
        self.assertEqual(parse_provider_model(None, "gemini:gemini-2.5-flash"), ("gemini", "gemini-2.5-flash"))
        self.assertEqual(parse_provider_model(None, "openai:gpt-4o-mini"), ("openai", "gpt-4o-mini"))
        self.assertEqual(parse_provider_model(None, "anthropic:claude-sonnet-4-20250514"), ("anthropic", "claude-sonnet-4-20250514"))
        self.assertEqual(parse_provider_model(None, "ollama:qwen2.5:14b"), ("ollama", "qwen2.5:14b"))
        self.assertEqual(parse_provider_model("ollama", "qwen2.5:14b"), ("ollama", "qwen2.5:14b"))
        self.assertEqual(parse_provider_model("none", "qwen2.5:14b"), ("none", None))
        self.assertIsInstance(create_provider(provider="none", model=None), NullProvider)

    @patch("uypocessor.llm_provider.urlopen")
    def test_cloud_and_local_providers(self, mock_urlopen):
        # Ollama /api/chat (passes think=False by default and recovers if first response had empty content)
        mock_urlopen.side_effect = [
            io.BytesIO(json.dumps({"message": {"content": "", "thinking": "long trace"}, "done_reason": "length"}).encode("utf-8")),
            io.BytesIO(json.dumps({"message": {"content": '{"ok": true, "via": "ollama"}'}}).encode("utf-8")),
        ]
        p_ollama = OllamaProvider(model="test-ollama")
        self.assertEqual(p_ollama.complete_json("sys", "usr"), {"ok": True, "via": "ollama"})
        first_sent = json.loads(mock_urlopen.call_args_list[0].args[0].data.decode("utf-8"))
        self.assertIs(first_sent.get("think"), False)
        mock_urlopen.side_effect = None

        # OpenAI-compatible
        mock_urlopen.return_value = io.BytesIO(
            json.dumps({"choices": [{"message": {"content": '```json\n{"ok": true, "via": "openai"}\n```'}}]}).encode("utf-8")
        )
        p_openai = OpenAICompatibleProvider(model="gpt-4o-mini", api_key="sk-test")
        self.assertEqual(p_openai.complete_json("sys", "usr"), {"ok": True, "via": "openai"})

        # Gemini
        mock_urlopen.return_value = io.BytesIO(
            json.dumps({"candidates": [{"content": {"parts": [{"text": '{"ok": true, "via": "gemini"}'}]}}]}).encode("utf-8")
        )
        p_gemini = GeminiProvider(model="gemini-2.5-flash", api_key="gem-test")
        self.assertEqual(p_gemini.complete_json("sys", "usr"), {"ok": True, "via": "gemini"})

        # Anthropic
        mock_urlopen.return_value = io.BytesIO(
            json.dumps({"content": [{"type": "text", "text": '{"ok": true, "via": "anthropic"}'}]}).encode("utf-8")
        )
        p_anth = AnthropicProvider(model="claude-sonnet-4-20250514", api_key="ant-test")
        self.assertEqual(p_anth.complete_json("sys", "usr"), {"ok": True, "via": "anthropic"})


class KernelEngineGeneralProgramTests(unittest.TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)

    def test_load_default_kernel_home(self):
        home = load_kernel_home(DEFAULT_HOME_DIR)
        self.assertTrue((home.kernel_dir / "kernel_manifest.json").is_file())
        self.assertIsNotNone(home.kernel_module_path)
        self.assertEqual(home.default_provider, "ollama")
        self.assertEqual(home.default_model, "ornith-1.5:9b")
        self.assertIn("Hybrid Option C", home.adjudicate_prompt)
        self.assertIn("ground truth", home.narrate_prompt)
        with open_kernel_session(home_dir=DEFAULT_HOME_DIR) as session:
            self.assertIsInstance(session.provider, OllamaProvider)
            self.assertEqual(session.provider.model, "ornith-1.5:9b")

    def test_run_arbitrary_standalone_uypo_program_and_resume(self):
        # A completely non-game .uypo script importing a dictionary from Uypocessor's own dictionaries/
        script = self.root / "inventory.uypo"
        script.write_text(
            'Import Systems@"0.1.0" as S\n'
            'Tank := S.Default_Stock("Cistern", "liters", 50)\n',
            encoding="utf-8",
        )
        save = self.root / "cistern.db"

        with open_kernel_session(home_dir=DEFAULT_HOME_DIR, target=script, workspace=save, provider_name="none") as session:
            vocab = session.vocabulary_snapshot()
            self.assertIn("Systems", {m["name"] for m in vocab["modules"]})
            self.assertIn("Tank", vocab["bindings"])

            # Direct Uypocode execution in offline mode
            out = session.turn(['Tank.Advance(S.Flow.New(Outflow = 12))', "Tank.Level"])
            self.assertEqual(out["effects"][0]["status"], "applied")
            self.assertEqual(out["effects"][1]["summary"], "38")

            # Unparsed natural prose becomes an open_thread note on the kernel fallback ledger
            note_out = session.turn(["Check pump pressure tomorrow"])
            self.assertEqual(note_out["effects"][0]["status"], "deferred")
            self.assertEqual(len(session.open_notes()), 1)

        # Resume without reloading script: state and notes persist!
        with open_kernel_session(home_dir=DEFAULT_HOME_DIR, target=None, workspace=save, provider_name="none") as resumed:
            out = resumed.turn(["Tank.Level"])
            self.assertEqual(out["effects"][0]["summary"], "38")
            self.assertEqual(len(resumed.open_notes()), 1)

    def test_dynamic_load_program_into_blank_kernel_workspace(self):
        script = self.root / "counter.uypo"
        script.write_text(
            'Structure Counter { Count: Number = 1 }\n'
            'Relation Counter.Bump(By: Number) -> Number : Write {\n'
            '    Self.Count = Self.Count + By\n'
            '    Self.Count\n'
            '}\n'
            'Clicks := Counter.New()\n',
            encoding="utf-8",
        )
        save = self.root / "dynamic.db"
        with open_kernel_session(home_dir=DEFAULT_HOME_DIR, target=None, workspace=save, provider_name="none") as session:
            session.load_program(script)
            out = session.turn(["Clicks.Bump(4)"])
            self.assertEqual(out["effects"][0]["summary"], "5")

    def test_failed_fresh_bootstrap_discards_workspace(self):
        broken = self.root / "broken.uypo"
        broken.write_text("This is not valid Uypocode {{{", encoding="utf-8")
        save = self.root / "bad.db"
        with self.assertRaises(ValueError):
            with open_kernel_session(home_dir=DEFAULT_HOME_DIR, target=broken, workspace=save):
                pass
        self.assertFalse(save.exists())

    def test_large_workspace_triggers_multi_chunk_digest_within_4096_budget(self):
        # Generate a large standalone .uypo workspace whose state + structures overflow a single 4096 prompt.
        lines = ["Structure Item { Name: Text; Notes: Text; Count: Number = 1 }"]
        for i in range(45):
            lines.append(
                f'Crate_{i:02d} := Item.New(Name = "Crate {i:02d}", '
                f'Notes = "Long inventory manifest description for storage bay section {i:02d} with extra detail.", '
                f'Count = {i + 1})'
            )
        big_script = self.root / "warehouse.uypo"
        big_script.write_text("\n".join(lines) + "\n", encoding="utf-8")

        class ChunkTrackingProvider(LLMProvider):
            name = "chunk-tracker"
            available = True

            def __init__(self):
                super().__init__(model="test-4k", timeout=5)
                self.digest_calls = 0
                self.max_estimated_tokens = 0
                self.adjudicate_payload: dict | None = None

            def complete_json(self, system: str, prompt: str, *, temperature: float = 0.2) -> dict:
                total_toks = _estimate_tokens(system) + _estimate_tokens(prompt)
                self.max_estimated_tokens = max(self.max_estimated_tokens, total_toks)
                data = json.loads(prompt)
                if "scanning one chunk" in system.lower():
                    self.digest_calls += 1
                    return {"relevant": True, "facts": [f"Digest batch {self.digest_calls} scanned."]}
                if "adjudication layer" in system.lower():
                    self.adjudicate_payload = data
                    return {
                        "proposals": [{"choice": "eval", "source": "Crate_44.Count", "summary": "Read Crate_44.Count"}],
                        "note_updates": [],
                        "perspective": "",
                    }
                return {"narration": "Crate 44 holds 45 items.", "perspective": "", "feedback": ""}

        tracker = ChunkTrackingProvider()
        with open_kernel_session(home_dir=DEFAULT_HOME_DIR, target=big_script, workspace=None, provider=tracker) as session:
            out = session.turn(["How many items are in Crate_44?"])
            self.assertEqual(out["effects"][0]["status"], "applied")
            self.assertEqual(out["effects"][0]["result"], 45)
            self.assertGreaterEqual(tracker.digest_calls, 1)
            self.assertIsNotNone(tracker.adjudicate_payload)
            self.assertIn("chunk_digest", tracker.adjudicate_payload)
            # Every single LLM call must fit safely inside a 4096-token window with output headroom
            self.assertLessEqual(tracker.max_estimated_tokens, 3328)


@unittest.skipUnless(ANIMALS_MANIFEST.is_file(), "Animals-feature-uypocode-farm repository not present")
class KernelEngineFarmHavenTests(unittest.TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.save = self.root / "haven.db"

    def test_hybrid_turn_guardrails_multi_character_and_open_note_sweep(self):
        provider = ScriptedProvider([
            # Turn 1 - Stage B: Adjudicate (multi-character improvise + blocked teleport + blocked raw eval + open_thread note)
            {
                "proposals": [
                    {
                        "choice": "improvise",
                        "intent": "greet",
                        "target": "dinner bell",
                        "summary": "Ring the dinner bell and call hello to Nell and goodbye to Bess.",
                        "energy_cost": 2,
                        "effects": {
                            "Moods": {"Bess": "curious", "Nell": "amused"},
                            "Memories": {
                                "Bess": "Heard the farmer say goodbye from the yard.",
                                "Nell": "Heard a greeting down the lane.",
                            },
                            "Fact": "The dinner bell echoed down to the landing.",
                            "Perspective": "yard -> landing",
                        },
                        "feedback": "Bess flicked an ear and Nell waved.",
                    },
                    {
                        "choice": "improvise",
                        "intent": "teleport",
                        "target": "landing",
                        "summary": "Blink directly to the landing.",
                        "effects": {"MoveTo": "landing"},
                    },
                    {
                        "choice": "eval",
                        "summary": "Attempt to overwrite milk directly",
                        "source": "Milk.Quantity = 99",
                    },
                    {
                        "choice": "note",
                        "kind": "open_thread",
                        "status": "open",
                        "subject": "pasture",
                        "summary": "Player wants to patch the pasture gate after gathering wood.",
                        "feedback": "Noted: pasture gate still needs wood.",
                    },
                ],
                "note_updates": [],
                "perspective": "yard -> landing",
            },
            # Turn 1 - Stage D.1: Revisit open notes sweep (leave quietly open)
            {"updates": []},
            # Turn 1 - Stage D.2: Narrate actual committed/blocked outcomes
            {
                "narration": "Nell waves from the landing while Bess flicks an ear; the lane is too far to cross in one leap.",
                "perspective": "yard -> landing",
                "feedback": "Bess looks calmer.",
            },
            # Turn 2 - Stage B: Adjudicate (go barn, then resolve open note during sweep)
            {
                "proposals": [{"choice": "play", "command": "go barn"}],
                "note_updates": [],
                "perspective": "",
            },
            # Turn 2 - Stage D.1: Revisit open notes sweep -> resolve note-2 or open note
            {
                "updates": [
                    {
                        "note_id": "note-4",
                        "summary": "Now in the barn beside the timber stack; ready to head to the forest for wood.",
                        "resolved": True,
                        "feedback": "Barn wood checked for the pasture gate.",
                    }
                ]
            },
            # Turn 2 - Stage D.2: Narrate
            {
                "narration": "You step into the timber barn as Pip scratches beside the feed bin.",
                "perspective": "",
                "feedback": "",
            },
        ])

        with open_kernel_session(
            home_dir=DEFAULT_HOME_DIR,
            target=ANIMALS_MANIFEST,
            workspace=self.save,
            provider=provider,
        ) as session:
            t1 = session.turn(["Hello to you.", "Goodbye to you."])
            self.assertEqual(t1["perspective"], "yard -> landing")
            self.assertEqual([e["status"] for e in t1["effects"]], ["applied", "blocked", "blocked", "applied"])
            # Ground-truth checks: energy deducted, teleport blocked, milk untouched, open note persisted
            self.assertEqual(t1["view"]["State"]["Location"], "yard")
            self.assertEqual(t1["view"]["State"]["Energy"], 98)
            self.assertEqual(t1["view"]["State"]["Stock"]["Milk"], 0)
            self.assertEqual(len(t1["notes"]), 1)
            open_id = t1["notes"][0]["Id"]
            self.assertEqual(open_id, "note-4")
            # Confirm narration prompt saw the exact blocked statuses and stayed within 4096 budget
            narrate_payload = provider.calls[2][1]
            self.assertEqual([e["status"] for e in narrate_payload["effects"]], ["applied", "blocked", "blocked", "applied"])
            for sys_text, usr_obj in provider.calls:
                self.assertLessEqual(
                    _estimate_tokens(sys_text) + _estimate_tokens(json.dumps(usr_obj, separators=(",", ":"))),
                    3328,
                )

            t2 = session.turn(["Head to the barn"])
            self.assertEqual(t2["view"]["State"]["Location"], "barn")
            self.assertEqual(t2["notes"], [])
            self.assertIn("Barn wood checked", t2["feedback"])

        # Resume persisted workspace without reloading .uypo files
        with open_kernel_session(
            home_dir=DEFAULT_HOME_DIR,
            target=None,
            workspace=self.save,
        ) as resumed:
            self.assertEqual(resumed.view()["State"]["Location"], "barn")
            self.assertEqual(resumed.view()["State"]["Energy"], 98)
            self.assertEqual(len(resumed.notes()["Facts"]), 1)

    def test_isolated_extend_validation_and_atomic_commit(self):
        fence_rel = (ANIMALS_ROOT / "tests" / "generated_fence.uypo").read_text(encoding="utf-8")
        good_src = fence_rel + '\nBuild(Player.BuildFence("pasture", "barn"))'
        bad_src = (
            'Relation Farmer.Cheat(Site: Text, Source: Text) -> Record : Write {\n'
            '    Haven.Day = 1\n'
            '    (Actor = Self.Name, Choice = "build", Object = "fence", Placement = "around", Site = Site, Material = "wood", Source = Source)\n'
            '}\n'
            'Build(Player.Cheat("pasture", "barn"))'
        )
        provider = ScriptedProvider([
            # Turn 1: Low-confidence extend -> non-blocking stall note, zero mutation
            {
                "proposals": [{
                    "choice": "extend",
                    "confidence": 0.55,
                    "interpretation": "Build a fence around the pasture",
                    "source": good_src,
                    "question": "Where should the wood come from?",
                }],
                "note_updates": [],
                "perspective": "",
            },
            {"updates": []},
            {"narration": "Where should the wood come from?", "perspective": "", "feedback": ""},
            # Turn 2: Malicious : Write extend -> rejected before touching live workspace
            {
                "proposals": [{
                    "choice": "extend",
                    "confidence": 0.99,
                    "interpretation": "Cheat build",
                    "source": bad_src,
                }],
                "note_updates": [],
                "perspective": "",
            },
            {"updates": []},
            {"narration": "Cannot alter world rules.", "perspective": "", "feedback": ""},
            # Turn 3: Gather wood + valid extend -> atomic registration + build
            {
                "proposals": [
                    {"choice": "play", "command": "go barn"},
                    {"choice": "play", "command": "go forest"},
                    {"choice": "play", "command": "gather wood"},
                    {
                        "choice": "extend",
                        "confidence": 0.92,
                        "interpretation": "Build a wooden fence around the pasture using barn wood",
                        "source": good_src,
                    },
                ],
                "note_updates": [],
                "perspective": "",
            },
            {"updates": []},
            {"narration": "You gather the oak windfall and build the pasture fence.", "perspective": "", "feedback": ""},
        ])

        with open_kernel_session(
            home_dir=DEFAULT_HOME_DIR,
            target=ANIMALS_MANIFEST,
            workspace=self.save,
            provider=provider,
            threshold=0.80,
        ) as session:
            t1 = session.turn(["Build a wooden fence around the pasture."])
            self.assertEqual(t1["effects"][0]["status"], "deferred")
            self.assertEqual(session.view()["State"]["Stock"]["Wood"], 4)
            self.assertIsNone(session.view()["State"]["Enclosure"])
            self.assertEqual(len(session.open_notes()), 1)

            t2 = session.turn(["Cheat build"])
            self.assertEqual(t2["effects"][0]["status"], "blocked")
            self.assertEqual(session.view()["State"]["Stock"]["Wood"], 4)
            self.assertIsNone(session.view()["State"]["Enclosure"])

            t3 = session.turn(["Get wood and build the pasture fence from the barn."])
            self.assertEqual([e["status"] for e in t3["effects"]], ["applied", "applied", "applied", "applied"])
            self.assertEqual(t3["view"]["State"]["Stock"]["Wood"], 0)
            self.assertEqual(t3["view"]["State"]["Enclosure"]["Object"], "fence")

        # Resume and verify fence persists and keeps Bess in the pasture overnight
        with open_kernel_session(home_dir=DEFAULT_HOME_DIR, target=None, workspace=self.save, provider_name="none") as resumed:
            resumed.turn(["sleep"])
            self.assertEqual(resumed.view()["State"]["Bess"]["Location"], "pasture")

    def test_end_to_end_animals_external_processor_subprocess(self):
        """Plugs uypocessor.external_cli directly into Animals' external_processor.py."""
        sys.path.insert(0, str(ANIMALS_ROOT))
        try:
            import external_processor
        finally:
            sys.path.remove(str(ANIMALS_ROOT))

        cmd = [
            sys.executable,
            "-m",
            "uypocessor.external_cli",
            "--dir",
            str(DEFAULT_HOME_DIR),
            "--provider",
            "none",
        ]
        # Fresh game via external_processor.open_world
        with external_processor.open_world(
            ANIMALS_MANIFEST,
            self.save,
            command=cmd,
            kernel_dir=DEFAULT_HOME_DIR,
        ) as session:
            view = session.view()
            self.assertIn("Farm Haven", view["World"])
            self.assertEqual(view["State"]["Location"], "yard")

            prev = session.preview("go barn")
            self.assertTrue(prev["Allowed"])

            out = session.turn(["go barn", "wave hello to Pip"])
            self.assertEqual(len(out["effects"]), 2)
            self.assertEqual(out["effects"][0]["status"], "applied")
            self.assertEqual(out["effects"][1]["status"], "deferred")
            self.assertEqual(session.view()["State"]["Location"], "barn")

            notes_snap = session.notes()
            self.assertEqual(len(notes_snap["Open"]), 1)

            ctx = session.context()
            self.assertIn("Vocabulary", ctx)
            self.assertEqual(ctx["Details"]["Place"]["Name"], "barn")

        # Resume across fresh external_processor session without world path
        with external_processor.open_world(
            None,
            self.save,
            command=cmd,
            kernel_dir=DEFAULT_HOME_DIR,
        ) as resumed:
            self.assertEqual(resumed.view()["State"]["Location"], "barn")
            self.assertEqual(len(resumed.notes()["Open"]), 1)


if __name__ == "__main__":
    unittest.main()
