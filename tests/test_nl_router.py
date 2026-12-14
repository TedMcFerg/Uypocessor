"""Tests for Open-mode default, natural-language Ollama translation, Slang backup, refinement, and undo."""
from contextlib import redirect_stderr, redirect_stdout
import io
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from urllib.error import HTTPError

from uypocessor.__main__ import console, main
from uypocessor.nl_router import (
    DEFAULT_OLLAMA_MODEL,
    handle_open_input,
    resolve_ollama_model,
)
from uypocessor.processor import Processor
from uypocessor.slang import SlangDictionary

ROOT = Path(__file__).resolve().parents[1]
GREENHOUSE = ROOT / "examples" / "greenhouse"


def _ollama_response(payload: dict) -> io.BytesIO:
    return io.BytesIO(json.dumps({"response": json.dumps(payload)}).encode("utf-8"))


class NaturalLanguageRouterTests(unittest.TestCase):
    def test_model_resolution_priority(self):
        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop("UYPOCESSOR_OLLAMA_MODEL", None)
            self.assertEqual(resolve_ollama_model(), DEFAULT_OLLAMA_MODEL)
            self.assertEqual(resolve_ollama_model("custom:7b"), "custom:7b")
            self.assertIsNone(resolve_ollama_model("custom:7b", no_ollama=True))
        with patch.dict(os.environ, {"UYPOCESSOR_OLLAMA_MODEL": "env-model:9b"}):
            self.assertEqual(resolve_ollama_model(), "env-model:9b")
            self.assertEqual(resolve_ollama_model("cli-model:3b"), "cli-model:3b")
            self.assertIsNone(resolve_ollama_model(no_ollama=True))

    def test_deterministic_inputs_bypass_llm(self):
        with Processor(GREENHOUSE, db=":memory:", language="7.0", mode="Open") as p:
            with patch("uypocessor.nl_router.urlopen") as net:
                for line in ("Tank.Liters", "What is Tank.Liters?", "Structure Bench : legs=4, top=flat"):
                    outcome = handle_open_input(p, line, model="stub")
                    self.assertTrue(outcome.result.ok, outcome.result.stall)
                    self.assertIsNone(outcome.translated_source)
                net.assert_not_called()

    def test_natural_language_auto_executes_above_confidence_threshold(self):
        with Processor(GREENHOUSE, db=":memory:", language="7.0", mode="Open") as p:
            reply = _ollama_response({
                "confidence": 0.91,
                "source": "Tank.Water(2, 3)",
                "thought": "Water two beds at three liters each.",
                "reply": None,
                "supersedes_prior": True,
            })
            with patch("uypocessor.nl_router.urlopen", return_value=reply):
                outcome = handle_open_input(p, "please water two beds at three liters each", model="stub")
            self.assertTrue(outcome.result.ok, outcome.result.stall)
            self.assertEqual(outcome.result.value, 34)
            self.assertEqual(outcome.translated_source, "Tank.Water(2, 3)")
            self.assertEqual(outcome.result.surface, "Natural_Prose")
            self.assertEqual(p.execute("Tank.Liters").value, 34)

    def test_syntax_repair_loopback_recovers_before_productive_stall(self):
        with Processor(GREENHOUSE, db=":memory:", language="7.0", mode="Open") as p:
            responses = [
                _ollama_response({"confidence": 0.88, "source": "Tank.Water(2, ", "thought": "bad syntax"}),
                _ollama_response({"confidence": 0.90, "source": "Tank.Water(2, 3)", "thought": "fixed syntax"}),
            ]
            with patch("uypocessor.nl_router.urlopen", side_effect=responses) as net:
                outcome = handle_open_input(p, "water two beds at three liters", model="stub")
            self.assertEqual(net.call_count, 2)
            self.assertTrue(outcome.result.ok)
            self.assertEqual(outcome.result.value, 34)

    def test_persistent_syntax_failure_yields_productive_stall(self):
        with Processor(GREENHOUSE, db=":memory:", language="7.0", mode="Open") as p:
            before_rev = p.revision
            bad = lambda *_, **__: _ollama_response({"confidence": 0.9, "source": "Tank.Water(???", "thought": "broken"})
            with patch("uypocessor.nl_router.urlopen", side_effect=bad) as net:
                outcome = handle_open_input(p, "water everything somehow", model="stub")
            self.assertEqual(net.call_count, 3)
            self.assertTrue(outcome.productive_stall)
            self.assertEqual(outcome.result.value["__uypo__"], "Productive_Stall")
            self.assertEqual(outcome.result.value["Reason"], "Translation_Syntax_Unresolved")
            self.assertEqual(p.revision, before_rev)

    def test_refinement_learns_slang_and_reuses_as_backup_for_synonyms(self):
        with Processor(GREENHOUSE, db=":memory:", language="7.0", mode="Open") as p:
            slang = SlangDictionary(parser=p.parser)
            seen_prompts = []

            def fake_urlopen(req, timeout=60):
                prompt = json.loads(req.data.decode("utf-8"))["prompt"]
                seen_prompts.append(prompt)
                if "REFINEMENT & SLANG BACKUP PASS" not in prompt:
                    # Pass 1 stalls on synonym phrases without explicit numbers.
                    return _ollama_response({
                        "confidence": 0.30,
                        "source": "",
                        "thought": "No explicit bed count or rate specified.",
                        "supersedes_prior": False,
                    })
                # Pass 2 sees live values (Beds = 6, Rate = 3) and Slang backup.
                return _ollama_response({
                    "confidence": 0.88,
                    "source": "Tank.Water(Beds, Rate)",
                    "thought": "Mapped garden synonym to Tank.Water using active Beds and Rate.",
                    "supersedes_prior": True,
                })

            with patch("uypocessor.nl_router.urlopen", side_effect=fake_urlopen):
                first = handle_open_input(p, "water the plants", model="stub", slang=slang)
                self.assertTrue(first.result.ok)
                self.assertEqual(first.result.value, 22)
                self.assertEqual(first.learned_slang, "water the plants")
                self.assertIsNotNone(slang.lookup("water the plants"))
                self.assertIn("Beds = 6", seen_prompts[1])
                self.assertIn("Rate = 3", seen_prompts[1])

                second = handle_open_input(p, "water the carrots", model="stub", slang=slang)
                self.assertTrue(second.result.ok)
                self.assertEqual(second.result.value, 4)
                # Pass 2 for "water the carrots" received the learned Slang backup entry!
                self.assertIn('"water the plants" => Tank.Water(Beds, Rate)', seen_prompts[3])
                self.assertIsNotNone(slang.lookup("water the carrots"))

            # Exact Slang backup match works even offline without calling Ollama!
            p.execute("Tank.Liters = 40")
            offline_hit = handle_open_input(p, "Water the Plants!", model=None, slang=slang)
            self.assertTrue(offline_hit.result.ok)
            self.assertEqual(offline_hit.result.value, 22)
            self.assertIn("slang backup", offline_hit.resolution_note)

    def test_low_confidence_accumulates_fragment_and_resolves_on_followup_in_console(self):
        with Processor(GREENHOUSE, db=":memory:", language="7.0", mode="Open") as p:
            seen_prompts = []

            def fake_urlopen(req, timeout=60):
                body = json.loads(req.data.decode("utf-8"))
                prompt = body["prompt"]
                seen_prompts.append(prompt)
                if "2 beds at 3 liters each" not in prompt:
                    return _ollama_response({
                        "confidence": 0.25,
                        "source": "",
                        "thought": "Unclear how many beds and liters per bed.",
                        "supersedes_prior": False,
                    })
                return _ollama_response({
                    "confidence": 0.93,
                    "source": "Tank.Water(2, 3)",
                    "thought": "Combined prior watering intent with 2 beds at 3 liters.",
                    "supersedes_prior": True,
                })

            out = io.StringIO()
            with patch("uypocessor.nl_router.urlopen", side_effect=fake_urlopen), \
                 patch("builtins.input", side_effect=["water the garden a bit", "2 beds at 3 liters each", ":quit"]), \
                 redirect_stdout(out), redirect_stderr(io.StringIO()):
                console(p, model="stub", threshold=0.50)

            self.assertIn("Low_Confidence_Intent", out.getvalue())
            self.assertIn("~> Tank.Water(2, 3)", out.getvalue())
            self.assertIn("water the garden a bit", seen_prompts[-1])
            self.assertEqual(p.execute("Tank.Liters").value, 34)

    def test_slang_dictionary_persists_as_valid_uypo_and_undo_reverts_learned_entry(self):
        with tempfile.TemporaryDirectory() as tmp:
            slang_path = Path(tmp) / "slang.uypo"
            slang = SlangDictionary(slang_path, persist=True)
            slang.add("water the veggies", "Tank.Water(Beds, Rate)", note="garden synonym")
            self.assertTrue(slang_path.is_file())
            reloaded = SlangDictionary(slang_path, persist=True)
            entry = reloaded.lookup("Water the Veggies?")
            self.assertIsNotNone(entry)
            self.assertEqual(entry.target, "Tank.Water(Beds, Rate)")

            with self.assertRaises(ValueError):
                reloaded.add("bad", "Tank.Water(???")
            with self.assertRaises(ValueError):
                reloaded.add("dict", 'Dictionary Bad { Version = "1.0.0" }')

        with Processor(GREENHOUSE, db=":memory:", language="7.0", mode="Open") as p:
            slang = SlangDictionary(parser=p.parser)

            def fake_urlopen(req, timeout=60):
                prompt = json.loads(req.data.decode("utf-8"))["prompt"]
                if "REFINEMENT & SLANG BACKUP PASS" not in prompt:
                    return _ollama_response({"confidence": 0.25, "source": "", "thought": "ambiguous"})
                return _ollama_response({
                    "confidence": 0.89,
                    "source": "Tank.Water(Beds, Rate)",
                    "thought": "use defaults",
                })

            out = io.StringIO()
            with patch("uypocessor.nl_router.urlopen", side_effect=fake_urlopen), \
                 patch("builtins.input", side_effect=[
                     "water the crops",
                     ":slang",
                     ":undo",
                     ":slang",
                     ":slang add hydrate beds => Tank.Water(Beds, Rate)",
                     ":slang remove hydrate beds",
                     ":quit",
                 ]), \
                 redirect_stdout(out), redirect_stderr(io.StringIO()):
                console(p, model="stub", slang=slang)

            self.assertEqual(p.execute("Tank.Liters", preview=True).value, 40)
            self.assertIsNone(slang.lookup("water the crops"))
            self.assertIn('"water the crops" => Tank.Water(Beds, Rate)', out.getvalue())
            self.assertIn("Slang backup dictionary is empty.", out.getvalue())
            self.assertFalse(p.undo().ok)

    def test_undo_protects_boot_revision(self):
        with Processor(GREENHOUSE, db=":memory:", language="7.0", mode="Open") as p:
            self.assertEqual(p.revision, 1)
            blocked = p.undo()
            self.assertFalse(blocked.ok)
            self.assertEqual(blocked.stall["reason"], "Nothing_To_Undo")
            self.assertTrue(p.execute("Tank.Water(2, 3)").ok)
            self.assertEqual(p.execute("Tank.Liters").value, 34)
            # Undo Tank.Liters query, then undo Tank.Water(2, 3)
            self.assertTrue(p.undo().ok)
            self.assertTrue(p.undo().ok)
            self.assertEqual(p.revision, 1)
            self.assertEqual(p.execute("Tank.Liters", preview=True).value, 40)

    def test_unreachable_or_disabled_ollama_yields_productive_stall(self):
        with Processor(GREENHOUSE, db=":memory:", language="7.0", mode="Open") as p:
            before_rev = p.revision
            no_model = handle_open_input(p, "please water the tomatoes", model=None)
            self.assertTrue(no_model.productive_stall)
            self.assertEqual(no_model.result.value["__uypo__"], "Productive_Stall")
            self.assertEqual(no_model.result.value["Reason"], "Natural_Language_Unresolved")

            with patch("uypocessor.nl_router.urlopen", side_effect=OSError("connection refused")):
                offline = handle_open_input(p, "please water the tomatoes", model="ornith-1.5:9b")
            self.assertTrue(offline.productive_stall)
            self.assertEqual(offline.result.value["__uypo__"], "Productive_Stall")
            self.assertEqual(offline.result.value["Reason"], "Semantic_Provider_Unavailable")
            self.assertEqual(p.revision, before_rev)
            self.assertEqual(len(p.workspace.productive_stalls), 2)

    def test_conversational_reply_and_disallowed_dictionary_declaration(self):
        with Processor(GREENHOUSE, db=":memory:", language="7.0", mode="Open") as p:
            greeting = _ollama_response({
                "confidence": 0.95,
                "source": "",
                "thought": "User greeted the console.",
                "reply": "Hello! Ask about Tank or run a watering command.",
            })
            with patch("uypocessor.nl_router.urlopen", return_value=greeting):
                outcome = handle_open_input(p, "hello there, what can you do?", model="stub")
            self.assertFalse(outcome.productive_stall)
            self.assertEqual(outcome.result.value, "Hello! Ask about Tank or run a watering command.")

            dict_attempt = _ollama_response({
                "confidence": 0.90,
                "source": 'Dictionary Sneaky { Version = "1.0.0" }',
                "thought": "Tried inline dictionary.",
            })
            with patch("uypocessor.nl_router.urlopen", return_value=dict_attempt):
                blocked = handle_open_input(p, "create a sneaky dictionary", model="stub")
            self.assertTrue(blocked.productive_stall)
            self.assertEqual(blocked.result.value["Reason"], "Disallowed_Declaration")

    def test_cli_eval_open_natural_language_and_strict_run(self):
        with redirect_stdout(io.StringIO()) as out:
            code = main([
                "--project", str(GREENHOUSE), "--db", ":memory:", "--no-ollama",
                "--json", "--eval", "please water all the beds gently",
            ])
        self.assertEqual(code, 0)
        payload = json.loads(out.getvalue())
        self.assertTrue(payload["ok"])
        self.assertEqual(payload["value"]["__uypo__"], "Productive_Stall")
        self.assertEqual(payload["value"]["Reason"], "Natural_Language_Unresolved")

        with tempfile.TemporaryDirectory() as tmp:
            bad_file = Path(tmp) / "prose.uypo"
            bad_file.write_text("please water all the beds gently\n", encoding="utf-8")
            with redirect_stdout(io.StringIO()) as run_out:
                run_code = main(["--db", ":memory:", "--no-ollama", "--json", "--run", str(bad_file)])
            self.assertEqual(run_code, 1)
            run_payload = json.loads(run_out.getvalue())
            self.assertFalse(run_payload["ok"])
            self.assertEqual(run_payload["stall"]["reason"], "Syntax_Error")

    def test_resilient_json_parsing_and_retry_on_malformed_json(self):
        with Processor(GREENHOUSE, db=":memory:", language="7.0", mode="Open") as p:
            truncated = io.BytesIO(json.dumps({"response": '{"confidence": 0.9, "source": "Tank.Liters'}).encode())
            raw_newline = io.BytesIO(
                json.dumps({"response": '{"confidence": 0.91, "source": "Tank.Liters = Tank.Liters - 10", "thought": "line1\nline2"}'}).encode()
            )
            with patch("uypocessor.nl_router.urlopen", side_effect=[truncated, raw_newline]) as net:
                outcome = handle_open_input(p, "I want to remove 10 liters from the tank", model="stub")
            self.assertEqual(net.call_count, 2)
            self.assertTrue(outcome.result.ok, outcome.result.stall)
            self.assertEqual(outcome.result.value, 30)

    def test_preview_gated_runtime_error_repairs_bad_symbol_to_sketch(self):
        with Processor(GREENHOUSE, db=":memory:", language="7.0", mode="Open") as p:
            seen = []

            def fake_urlopen(req, timeout=60):
                prompt = json.loads(req.data.decode("utf-8"))["prompt"]
                seen.append(prompt)
                if len(seen) == 1:
                    return _ollama_response({
                        "confidence": 0.85,
                        "source": 'Garden.Type.New(Bed = "carrot")',
                        "thought": "Tried creating a bed via Garden.",
                    })
                return _ollama_response({
                    "confidence": 0.90,
                    "source": 'Sketch Carrot_Bed : Crop = "carrot"',
                    "thought": "Capture new bed with carrots as a Sketch.",
                })

            with patch("uypocessor.nl_router.urlopen", side_effect=fake_urlopen):
                outcome = handle_open_input(p, "I want to put carrots into a new bed.", model="stub")
            self.assertEqual(len(seen), 2)
            self.assertIn("Private_Symbol", seen[1])
            self.assertTrue(outcome.result.ok, outcome.result.stall)
            self.assertEqual(outcome.result.value["__uypo__"], "Sketch")
            self.assertEqual(outcome.result.value["name"], "Carrot_Bed")

    def test_domain_stalls_and_v7_missing_relation_are_not_hidden_by_runtime_repair(self):
        with Processor(GREENHOUSE, db=":memory:", language="7.0", mode="Open") as p:
            shortage = _ollama_response({"confidence": 0.92, "source": "Tank.Water(100, 3)", "thought": "water 100 beds"})
            with patch("uypocessor.nl_router.urlopen", return_value=shortage) as net:
                res = handle_open_input(p, "water one hundred beds at three liters each", model="stub")
            self.assertEqual(net.call_count, 1)
            self.assertFalse(res.result.ok)
            self.assertEqual(res.result.stall["reason"], "Insufficient_Water")

            missing_rel = _ollama_response({"confidence": 0.92, "source": "Tank.Can_Water(6, 3)", "thought": "check"})
            with patch("uypocessor.nl_router.urlopen", return_value=missing_rel) as net:
                res2 = handle_open_input(p, "check if tank can water six beds at three liters", model="stub")
            self.assertEqual(net.call_count, 1)
            self.assertFalse(res2.result.ok)
            self.assertEqual(res2.result.resolution.action, "Request_Relation_Draft")

    def test_console_passes_rolling_recent_turns_into_prompt(self):
        with Processor(GREENHOUSE, db=":memory:", language="7.0", mode="Open") as p:
            prompts = []

            def fake_urlopen(req, timeout=60):
                prompt = json.loads(req.data.decode("utf-8"))["prompt"]
                prompts.append(prompt)
                if len(prompts) == 1:
                    return _ollama_response({
                        "confidence": 0.92,
                        "source": 'Sketch Carrot : Kind = "crop"',
                        "thought": "Create Carrot sketch.",
                    })
                return _ollama_response({
                    "confidence": 0.92,
                    "source": "Tank.Water(Beds, Rate)",
                    "thought": "Water the carrots using active Beds and Rate.",
                })

            with patch("uypocessor.nl_router.urlopen", side_effect=fake_urlopen), \
                 patch("builtins.input", side_effect=["New crop carrot", "Water the carrots.", ":quit"]), \
                 redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
                console(p, model="stub")
            self.assertIn("RECENT CONVERSATION:", prompts[1])
            self.assertIn("New crop carrot", prompts[1])
            self.assertEqual(p.execute("Tank.Liters").value, 22)

    def test_workspace_inspect_and_general_catalog_prompt(self):
        with Processor(db=":memory:", language="7.0", mode="Open") as p:
            self.assertTrue(p.execute('Sketch Hero : Role = "scout", HP = 100\nHero.Location = "camp"').ok)
            inspected = p.execute("Workspace.Inspect()")
            self.assertTrue(inspected.ok, inspected.stall)
            self.assertEqual(inspected.value["Bindings"]["Hero"]["fields"],
                             {"Role": "scout", "HP": 100, "Location": "camp"})

            prompts = []

            def capture(req, timeout=60):
                prompts.append(json.loads(req.data.decode("utf-8"))["prompt"])
                return _ollama_response({
                    "confidence": 0.94,
                    "source": "Workspace.Inspect()",
                    "thought": "Inspect live workspace state.",
                })

            with patch("uypocessor.nl_router.urlopen", side_effect=capture):
                outcome = handle_open_input(p, "what does the workspace look like?", model="stub")
            self.assertTrue(outcome.result.ok)
            self.assertIn("AVAILABLE DICTIONARIES", prompts[0])
            self.assertIn('Systems@"0.1.0"', prompts[0])
            self.assertIn("Hero: Sketch(Role = \"scout\", HP = 100, Location = \"camp\")", prompts[0])

    def test_newly_imported_dictionary_repair_injects_public_signatures(self):
        with Processor(db=":memory:", language="7.0", mode="Open") as p:
            seen = []

            def fake_urlopen(req, timeout=60):
                prompt = json.loads(req.data.decode("utf-8"))["prompt"]
                seen.append(prompt)
                if len(seen) == 1:
                    return _ollama_response({
                        "confidence": 0.92,
                        "source": 'Import Computer_Basics@"1.0.0" as CB\nJobs := CB.Queue.New()\nJobs.Append("build")',
                        "thought": "Guessed Append on Queue.",
                    })
                return _ollama_response({
                    "confidence": 0.94,
                    "source": 'Import Computer_Basics@"1.0.0" as CB\nJobs := CB.Queue.New()\nJobs.Enqueue("build")\nJobs.Enqueue("deploy")',
                    "thought": "Use Queue.Enqueue from Computer_Basics schema.",
                })

            with patch("uypocessor.nl_router.urlopen", side_effect=fake_urlopen):
                outcome = handle_open_input(p, "make a queue called Jobs using Computer_Basics and enqueue build and deploy", model="stub")
            self.assertEqual(len(seen), 2)
            self.assertIn("Relation Queue.Enqueue", seen[1])
            self.assertTrue(outcome.result.ok, outcome.result.stall)
            self.assertEqual(p.execute("Jobs.Items").value, ["build", "deploy"])

    def test_preview_commit_preserves_productive_stall_count_and_retries_http_500(self):
        with Processor(db=":memory:", language="7.0", mode="Open") as p:
            stall_out = handle_open_input(p, "totally ambiguous request", model=None)
            self.assertTrue(stall_out.productive_stall)
            self.assertEqual(len(p.workspace.productive_stalls), 1)

            err_500 = HTTPError("http://127.0.0.1:11434/api/generate", 500, "Internal Server Error", {}, None)
            inspect_ok = _ollama_response({"confidence": 0.95, "source": "Workspace.Inspect()", "thought": "Inspect"})
            with patch("uypocessor.nl_router.urlopen", side_effect=[err_500, inspect_ok]) as net:
                outcome = handle_open_input(p, "what does the workspace look like?", model="stub")
            self.assertEqual(net.call_count, 2)
            self.assertTrue(outcome.result.ok, outcome.result.stall)
            self.assertEqual(outcome.result.value["Productive_Stall_Count"], 1)

    def test_sketch_call_stall_null_display_and_attribute_error_repair(self):
        with Processor(db=":memory:", language="7.0", mode="Open") as p:
            self.assertTrue(p.execute('Sketch Bird : Role = "bird"\nSketch Bob : Role = "person"').ok)
            call_res = p.execute("Bird.call()")
            self.assertFalse(call_res.ok)
            self.assertEqual(call_res.stall["reason"], "Unmodeled_Sketch_Operation")
            self.assertIsNone(p.execute("Bird.sound").value)

            # Console echoes Null for Bird.sound and skips failed Bob.hear.what from recent_turns.
            seen = []

            def fake_urlopen(req, timeout=60):
                prompt = json.loads(req.data.decode("utf-8"))["prompt"]
                seen.append(prompt)
                if len(seen) == 1:
                    return _ollama_response({"confidence": 0.60, "source": "Bob.hear.what", "thought": "bad chain"})
                return _ollama_response({
                    "confidence": 0.25,
                    "source": "",
                    "thought": "No Hearing or Sound field is modeled yet.",
                })

            out = io.StringIO()
            with patch("uypocessor.nl_router.urlopen", side_effect=fake_urlopen), \
                 patch("builtins.input", side_effect=["Bird.sound", "Bob.hear.what", "Does Bob hear the bird?", ":quit"]), \
                 redirect_stdout(out), redirect_stderr(io.StringIO()):
                console(p, model="stub")

            self.assertIn("\nNull\n", out.getvalue())
            self.assertNotIn("Bob.hear.what", seen[0])
            self.assertIn("Attribute_Error", seen[1])
            self.assertIn("Productive_Stall", out.getvalue())


if __name__ == "__main__":
    unittest.main()
