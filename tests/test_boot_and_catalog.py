"""Tests for the Dictionary of Dictionaries bridge, kernel registry, Uypos discovery, and Boot Launcher."""
from __future__ import annotations

from contextlib import redirect_stdout
import io
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from uypocessor.__main__ import main as cli_main
from uypocessor.boot_launcher import run_boot_launcher
from uypocessor.catalog_bridge import (
    DEFAULT_EXTERNAL_CATALOG,
    CatalogDatabase,
    execute_catalog_command,
    resolve_catalog_location,
)
from uypocessor.kernel_engine import DEFAULT_HOME_DIR, load_kernel_home, open_kernel_session
from uypocessor.registry import (
    discover_kernels,
    discover_uypos,
    scaffold_dictionary,
    scaffold_kernel,
    scaffold_uypo,
)
from uypocessor.uypo_parser import UypoParser


class CatalogBridgeTests(unittest.TestCase):
    def test_local_catalog_takes_priority_over_external(self):
        with TemporaryDirectory() as tmp:
            home = Path(tmp)
            local_cat = home / "catalog"
            local_cat.mkdir(parents=True)
            (local_cat / "Dictionary_of_Dictionaries.json").write_text(
                json.dumps({
                    "Edition": "0.2.0-local",
                    "Modules": [{"Name": "Local_Mod", "Version": "1.0.0", "Root": "Processor", "Path": "local.uypo", "Exports": ["Ping"], "Topics": ["local"], "Summary": "Local test"}],
                    "References": [{"Name": "Local_Ref", "Root": "Folder", "Path": "ref.md", "Topics": ["guide"], "Summary": "Local ref"}],
                    "Section_Index": [{"Name": "Local_Ref", "Path": "ref.md", "Sections": [{"Line": 12, "Title": "Boot Flow"}]}],
                    "Call_Index": [{"Key": "Local_Mod@1.0.0", "Signatures": ["Function Ping() -> Boolean : Pure"]}],
                }),
                encoding="utf-8",
            )
            loc = resolve_catalog_location(home_root=home, manifest_paths=["catalog", str(DEFAULT_EXTERNAL_CATALOG)])
            self.assertEqual(loc.source_kind, "local_catalog")
            self.assertEqual(loc.root, local_cat.resolve())

            cat = CatalogDatabase(loc)
            summary = cat.summary()
            self.assertTrue(summary["available"])
            self.assertEqual(summary["version"], "0.2.0-local")
            self.assertEqual(summary["module_count"], 1)
            self.assertEqual(summary["folder_count"], 1)
            self.assertEqual(len(cat.search("local")), 2)
            self.assertEqual(cat.locate("boot flow")[0]["Line"], 12)
            self.assertEqual(cat.providers("Ping")[0]["Name"], "Local_Mod")
            self.assertEqual(cat.operations("Ping")[0]["Owner"], "Local_Mod@1.0.0")

    @unittest.skipUnless(
        (DEFAULT_EXTERNAL_CATALOG / "Dictionary_of_Dictionaries.uypo").is_file(),
        "External Dictionary of Dictionaries not present on this machine.",
    )
    def test_external_uypo_catalog_queries_in_isolation(self):
        cat = CatalogDatabase.open(home_root=DEFAULT_HOME_DIR)
        self.assertTrue(cat.available)
        summary = cat.summary()
        self.assertGreaterEqual(summary["module_count"], 10)
        self.assertGreaterEqual(summary["folder_count"], 4)

        folder = cat.folder()
        self.assertTrue(any(d.get("Name") == "Ted" for d in folder))

        located = cat.locate("virtual shadow", "Ted")
        self.assertTrue(located)

        providers = cat.providers("Clamp")
        owner_names = {entry.get("Name") for entry in providers}
        self.assertIn("Emotions", owner_names)
        self.assertIn("Computer_Basics", owner_names)

        ops = cat.operations("Stock.Project")
        self.assertTrue(any("Systems@" in str(hit.get("Owner")) for hit in ops))

        preview = cat.preview("Systems", "0.1.0")
        self.assertEqual(preview["Target"]["Name"], "Systems")
        self.assertEqual(preview["Target"]["Version"], "0.1.0")

        action, data = execute_catalog_command(cat, "versions Master_Dictionary")
        self.assertEqual(action, "versions")
        self.assertTrue(data)


class KernelRegistryAndUyposTests(unittest.TestCase):
    def test_discover_builtin_kernels_and_load_profiles(self):
        profiles = discover_kernels(DEFAULT_HOME_DIR)
        ids = [p.id for p in profiles]
        self.assertEqual(ids[0], "general")
        for expected in ("strict", "builder", "world", "inquiry"):
            self.assertIn(expected, ids)

        strict_home = load_kernel_home(DEFAULT_HOME_DIR, kernel_name="strict")
        self.assertEqual(strict_home.kernel_id, "strict")
        self.assertEqual(strict_home.default_provider, "none")
        self.assertIsNotNone(strict_home.kernel_module_path)
        self.assertTrue(strict_home.adjudicate_prompt)

        inquiry_home = load_kernel_home(DEFAULT_HOME_DIR, kernel_name="inquiry")
        self.assertEqual(inquiry_home.kernel_id, "inquiry")
        self.assertEqual(inquiry_home.max_chunk_passes, 10)

        with self.assertRaises(ValueError):
            load_kernel_home(DEFAULT_HOME_DIR, kernel_name="does_not_exist")

    def test_discover_and_run_starter_uypos(self):
        uypos = discover_uypos(DEFAULT_HOME_DIR)
        by_id = {u.id: u for u in uypos}
        for expected_id in (
            "uypos/systems_workshop",
            "uypos/dependency_studio",
            "uypos/inquiry_notebook",
            "uypos/route_scheduler",
            "uypos/craft_and_schedule",
            "uypos/approval_workflow",
            "uypos/access_guard",
            "uypos/escrow_pact",
            "uypos/mission_planner",
        ):
            self.assertIn(expected_id, by_id)

        self.assertEqual(by_id["uypos/systems_workshop"].preferred_kernel, "strict")
        self.assertEqual(by_id["uypos/inquiry_notebook"].preferred_kernel, "inquiry")
        self.assertEqual(by_id["uypos/route_scheduler"].preferred_kernel, "strict")
        self.assertEqual(by_id["uypos/craft_and_schedule"].preferred_kernel, "strict")
        self.assertEqual(by_id["uypos/approval_workflow"].preferred_kernel, "strict")
        self.assertEqual(by_id["uypos/access_guard"].preferred_kernel, "strict")
        self.assertEqual(by_id["uypos/escrow_pact"].preferred_kernel, "strict")
        self.assertEqual(by_id["uypos/mission_planner"].preferred_kernel, "strict")

        # Execute each starter Uypo cleanly inside the strict deterministic kernel
        for expected_id in (
            "uypos/systems_workshop",
            "uypos/dependency_studio",
            "uypos/inquiry_notebook",
            "uypos/route_scheduler",
            "uypos/craft_and_schedule",
            "uypos/approval_workflow",
            "uypos/access_guard",
            "uypos/escrow_pact",
            "uypos/mission_planner",
        ):
            entry = by_id[expected_id]
            with open_kernel_session(
                home_dir=DEFAULT_HOME_DIR,
                kernel_name="strict",
                target=entry.path,
                provider_name="none",
            ) as session:
                view = session.view()
                self.assertIn("World", view)

    def test_scaffold_dictionary_uypo_and_kernel(self):
        parser = UypoParser()
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            dict_path = scaffold_dictionary(
                root,
                "Time_And_Schedules",
                category="modeling",
                summary="Clocks and cooldowns.",
            )
            self.assertTrue(dict_path.is_file())
            parser.parse(dict_path.read_text(encoding="utf-8"))

            uypo_path = scaffold_uypo(
                root,
                "morning_check",
                title="Morning Check",
                description="Quick stock check.",
                preferred_kernel="strict",
            )
            self.assertTrue(uypo_path.is_file())
            parser.parse(uypo_path.read_text(encoding="utf-8"))
            discovered_uypos = discover_uypos(root)
            self.assertEqual(len(discovered_uypos), 1)
            self.assertEqual(discovered_uypos[0].title, "Morning Check")

            kernel_path = scaffold_kernel(
                root,
                "lab_sim",
                name="Lab Sim Kernel",
                provider="none",
            )
            self.assertTrue(kernel_path.is_file())
            discovered_kernels = discover_kernels(root)
            self.assertTrue(any(k.id == "lab_sim" for k in discovered_kernels))


class BootLauncherAndCLITests(unittest.TestCase):
    def test_boot_launcher_interactive_flow(self):
        inputs = iter([
            "3",                       # Switch Kernel
            "strict",                  # Select strict kernel
            "1",                       # Run a Uypo
            "uypos/systems_workshop",  # Launch Systems Workshop Uypo
            ":kernels",                # List kernels in-session
            ":uypos",                  # List uypos in-session
            ":quit",                   # Exit session back to boot menu
            "2",                       # Resume Workspace
            "0",                       # Go back
            "0",                       # Quit boot launcher
        ])
        outputs: list[str] = []

        code = run_boot_launcher(
            home_dir=DEFAULT_HOME_DIR,
            provider_name="none",
            ask=lambda _prompt: next(inputs),
            show=outputs.append,
        )
        self.assertEqual(code, 0)
        joined = "\n".join(outputs)
        self.assertIn("[1] Run a Uypo", joined)
        self.assertIn("[2] Resume Workspace", joined)
        self.assertIn("[3] Switch Kernel", joined)
        self.assertIn("[0] Quit", joined)
        # Ensure streamlined human boot menu omits advanced/clutter items
        self.assertNotIn("Query Catalog DB", joined)
        self.assertNotIn("Bare Kernel Console", joined)
        self.assertNotIn("Create Add-on", joined)
        self.assertNotIn("Discovered    :", joined)
        self.assertIn("Switched active kernel to 'strict'", joined)
        self.assertIn("[Kernel: strict", joined)
        self.assertIn("Systems Workshop", joined)

    def test_direct_uypocode_and_unreachable_ollama_fallback(self):
        from uypocessor.llm_provider import LLMProvider

        class RefusedOllamaProvider(LLMProvider):
            name = "ollama"
            available = True

            def __init__(self):
                super().__init__(model="ornith-1.5:9b", timeout=5)
                self.calls = 0

            def complete_json(self, system: str, prompt: str, *, temperature: float = 0.2) -> dict:
                self.calls += 1
                raise RuntimeError(
                    "LLM network request failed: <urlopen error [WinError 10061] "
                    "No connection could be made because the target machine actively refused it>"
                )

        prov = RefusedOllamaProvider()
        with open_kernel_session(
            home_dir=DEFAULT_HOME_DIR,
            kernel_name="general",
            provider=prov,
        ) as session:
            # Direct Uypocode executes deterministically with ZERO LLM calls
            out = session.turn(["X := 2 + 3", "X * 4"])
            self.assertEqual(prov.calls, 0)
            self.assertEqual(out["effects"][1]["summary"], "20")

            # Natural language with Ollama refused degrades gracefully once, then stays cleanly offline
            nl_out = session.turn(["What should I build next?"])
            self.assertEqual(prov.calls, 1)
            self.assertIn("offline mode", nl_out.get("feedback", "").lower())

            # Subsequent turn does NOT retry dead Ollama or repeat the notice
            nl_out2 = session.turn(["Another offline input"])
            self.assertEqual(prov.calls, 1)
            self.assertNotIn("offline mode", nl_out2.get("feedback", "").lower())

    def test_ollama_auto_start_model_fallback_and_llm_settings_menu(self):
        from unittest.mock import patch
        from uypocessor.boot_launcher import BootState, _prepare_session_llm
        from uypocessor.llm_provider import (
            load_llm_settings,
            resolve_installed_ollama_model,
            save_llm_settings,
        )

        # 1. Model resolution falls back to installed model when default isn't pulled
        self.assertEqual(resolve_installed_ollama_model("ornith-1.5:9b", ["qwen2.5:7b", "llama3:8b"]), "qwen2.5:7b")
        self.assertEqual(resolve_installed_ollama_model("qwen2.5:14b", ["qwen2.5:7b", "llama3:8b"]), "qwen2.5:7b")
        self.assertEqual(resolve_installed_ollama_model("llama3:8b", ["qwen2.5:7b", "llama3:8b"]), "llama3:8b")

        # 2. Settings persistence roundtrip
        with TemporaryDirectory() as tmp:
            save_llm_settings(tmp, {"provider": "gemini", "model": "gemini-2.5-flash", "auto_start_ollama": False})
            loaded = load_llm_settings(tmp)
            self.assertEqual(loaded["provider"], "gemini")
            self.assertEqual(loaded["model"], "gemini-2.5-flash")
            self.assertFalse(loaded["auto_start_ollama"])

        # 3. _prepare_session_llm auto-starts Ollama and selects installed local model
        home = load_kernel_home(DEFAULT_HOME_DIR)
        state = BootState(
            home_dir=DEFAULT_HOME_DIR,
            kernel_id=home.kernel_id,
            home=home,
            catalog=CatalogDatabase.open(home_root=home.root),
            auto_start_ollama=True,
        )
        msgs: list[str] = []
        with patch("uypocessor.boot_launcher.check_ollama_status", return_value={"running": False, "models": [], "cli_path": "ollama", "base": "http://127.0.0.1:11434"}), \
             patch("uypocessor.boot_launcher.ensure_ollama_running", return_value={"running": True, "models": ["qwen2.5-coder:7b"], "cli_path": "ollama", "started": True}) as mock_start:
            prov, mod = _prepare_session_llm(state, kernel_id="general", show=msgs.append)
            mock_start.assert_called_once()
            self.assertEqual(prov, "ollama")
            self.assertEqual(mod, "qwen2.5-coder:7b")
            self.assertTrue(any("Starting local Ollama" in m for m in msgs))

        # 4. When Ollama isn't installed at all, falls back cleanly to ("none", None)
        msgs2: list[str] = []
        with patch("uypocessor.boot_launcher.check_ollama_status", return_value={"running": False, "models": [], "cli_path": None, "base": "http://127.0.0.1:11434"}):
            prov2, mod2 = _prepare_session_llm(state, kernel_id="general", show=msgs2.append)
            self.assertEqual((prov2, mod2), ("none", None))

    def test_cli_list_kernels_uypos_and_catalog_json(self):
        buf = io.StringIO()
        with redirect_stdout(buf):
            code = cli_main(["--list-kernels", "--json"])
        self.assertEqual(code, 0)
        payload = json.loads(buf.getvalue())
        self.assertTrue(payload["ok"])
        self.assertTrue(any(item["id"] == "strict" for item in payload["value"]))

        buf = io.StringIO()
        with redirect_stdout(buf):
            code = cli_main(["--list-uypos", "--json"])
        self.assertEqual(code, 0)
        payload = json.loads(buf.getvalue())
        self.assertTrue(payload["ok"])
        self.assertTrue(any(item["id"] == "uypos/systems_workshop" for item in payload["value"]))

        buf = io.StringIO()
        with redirect_stdout(buf):
            code = cli_main(["--catalog", "status", "--json"])
        self.assertEqual(code, 0)
        payload = json.loads(buf.getvalue())
        self.assertTrue(payload["ok"])
        self.assertIn("available", payload["value"])


if __name__ == "__main__":
    unittest.main()
