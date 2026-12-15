"""Automated integration tests for the universal Uypocessor architecture.

Verifies the long-term acceptance criterion:
A developer can create a brand-new, non-game application using ONLY `.uypo`
files, dictionaries, and an `app_manifest.json` — without modifying a single
line of Uypocessor's Python source — while keeping full backwards compatibility
with legacy v1 `World_Manifest.json` applications (Animals & Offline).
"""
from __future__ import annotations

import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from uypocessor import (
    AppManifest,
    EngineResult,
    GenericAppAdapter,
    MachineInterface,
    ProcessorEngine,
    WorldInterfaceAdapter,
    load_app_manifest,
    open_engine,
    register_adapter,
    resolve_path_config,
)
from uypocessor.registry import discover_apps, discover_uypos

ECOSYSTEM_ROOT = Path(__file__).resolve().parents[2]
UYPOCESSER_ROOT = Path(__file__).resolve().parents[1]
ANIMALS_MANIFEST = ECOSYSTEM_ROOT / "Programs" / "Animals-feature-uypocode-farm" / "World_Manifest.json"
OFFLINE_MANIFEST = ECOSYSTEM_ROOT / "Programs" / "Offline" / "World_Manifest.json"


def _create_greenhouse_inventory_app(root: Path) -> Path:
    """Create a completely novel, non-game application using ONLY .uypo files + app_manifest.json.

    Uses:
    - A shared library dictionary (`Computer_Basics@1.0.0`)
    - A local application dictionary (`dictionaries/lending_rules.uypo`)
    - Custom initialization, view, context, preview, and command functions
    - ZERO World_Interface bindings and ZERO Python modifications to Uypocessor
    """
    (root / "dictionaries").mkdir(parents=True, exist_ok=True)

    (root / "dictionaries" / "lending_rules.uypo").write_text(
        """Dictionary Lending_Rules {
    "Local rules for a pure-Uypocode library lending desk application."
    Version = "1.0.0"
    Language = "6.1"
    Mode = Strict
    Depends = []
    Requires = []
    Exports = [Catalog_Item, Desk_State, New_Desk, Validate_Action]

    Structure Catalog_Item {
        Code: Text
        Title: Text
        Copies: Number = 1
        Checked_Out: Number = 0
    }

    Structure Desk_State {
        Branch: Text = "Unset"
        Items: List = []
        Audit_Count: Number = 0
    }

    Function New_Desk(Branch: Text) -> Desk_State : Pure {
        Desk_State.New(
            Branch = Branch,
            Items = [
                Catalog_Item.New(Code = "uypo-101", Title = "Uypocode Handbook", Copies = 3, Checked_Out = 0),
                Catalog_Item.New(Code = "sys-202", Title = "Systems Thinking", Copies = 1, Checked_Out = 0)
            ],
            Audit_Count = 0
        )
    }

    Function Validate_Action(Desk: Desk_State, Cmd: Text) -> Record : Read {
        Clean := Cmd.Trim().Lower()
        If Clean == "checkout uypo-101" {
            Item := Desk.Items.At(0)
            Available := Item.Copies - Item.Checked_Out
            Return (Allowed = Available > 0, Reason = If Available > 0 { "ok" } Else { "no_copies" })
        }
        If Clean == "return uypo-101" {
            Item := Desk.Items.At(0)
            Return (Allowed = Item.Checked_Out > 0, Reason = If Item.Checked_Out > 0 { "ok" } Else { "none_checked_out" })
        }
        If Clean == "audit" {
            Return (Allowed = True, Reason = "ok")
        }
        (Allowed = False, Reason = "unknown_command")
    }
}
""",
        encoding="utf-8",
    )

    (root / "app.uypo").write_text(
        """Import Computer_Basics@"1.0.0" as CB
Import Lending_Rules@"1.0.0" as LR

Desk := LR.New_Desk("Pending")
Hold_Queue := CB.Queue.New()

Function InitDesk(BranchName: Text) -> Record : Write {
    Desk.Branch = BranchName
    ViewDesk()
}

Function ViewDesk() -> Record : Read {
    Book0 := Desk.Items.At(0)
    (
        App = "Library Lending Desk",
        Status = "ready",
        Branch = Desk.Branch,
        Actions = ["checkout uypo-101", "return uypo-101", "audit"],
        State = (
            Branch = Desk.Branch,
            Available_Handbook = Book0.Copies - Book0.Checked_Out,
            Checked_Out_Handbook = Book0.Checked_Out,
            Audit_Count = Desk.Audit_Count,
            Hold_Queue_Size = Hold_Queue.Items.Length()
        )
    )
}

Function ContextDesk() -> Record : Read {
    (
        App = "Library Lending Desk",
        Branch = Desk.Branch,
        State = ViewDesk().State
    )
}

Function CanRun(Cmd: Text) -> Record : Read {
    LR.Validate_Action(Desk, Cmd)
}

Function RunCommand(Cmd: Text) -> Text : Write {
    Check := LR.Validate_Action(Desk, Cmd)
    Must Check.Allowed Else Check.Reason
    Clean := Cmd.Trim().Lower()
    If Clean == "checkout uypo-101" {
        Book0 := Desk.Items.At(0)
        Book0.Checked_Out = Book0.Checked_Out + 1
        Return "Checked out Uypocode Handbook."
    }
    If Clean == "return uypo-101" {
        Book0 := Desk.Items.At(0)
        Book0.Checked_Out = Book0.Checked_Out - 1
        Return "Returned Uypocode Handbook."
    }
    If Clean == "audit" {
        Desk.Audit_Count = Desk.Audit_Count + 1
        Return "Audit #" + Desk.Audit_Count.To_Text() + " recorded."
    }
    "Unsupported"
}
""",
        encoding="utf-8",
    )

    manifest_path = root / "app_manifest.json"
    manifest_path.write_text(
        json.dumps(
            {
                "manifest_version": 2,
                "id": "library_lending_desk",
                "name": "Library Lending Desk",
                "version": "1.0.0",
                "description": "Zero-Python-modification reference app built from .uypo files and a manifest.",
                "kind": "app",
                "language": {"name": "Uypocode", "version": "6.1", "mode": "Strict"},
                "kernel": {
                    "profile": "strict",
                    "provider": "none",
                    "max_steps": 40000,
                },
                "dictionaries": {
                    "paths": ["dictionaries"],
                    "preload": [],
                    "imports": ["Computer_Basics@1.0.0", "Lending_Rules@1.0.0"],
                    "allow_shared_library": True,
                },
                "entry": {
                    "files": ["app.uypo"],
                    "init_function": "InitDesk",
                    "init_args": ["Central Library"],
                },
                "interface": {
                    "adapter": "generic",
                    "view_function": "ViewDesk",
                    "context_function": "ContextDesk",
                    "command_function": "RunCommand",
                    "preview_function": "CanRun",
                },
                "capabilities": {
                    "required": ["stateful_workspace", "records", "lists", "persistent_workspace"],
                    "optional": ["snapshots"],
                },
                "persistence": {
                    "backend": "sqlite_journal",
                    "default_workspace": "data/desk.db",
                    "auto_resume": True,
                },
                "ui": {
                    "render_html": False,
                    "theme": "catalog_light",
                    "palette": {"accent": "#2d6a4f"},
                },
                "tags": ["library", "reference"],
            },
            indent=2,
        ),
        encoding="utf-8",
    )
    return manifest_path


class UniversalArchitectureTests(unittest.TestCase):
    def test_zero_python_modification_new_application_lifecycle(self):
        """A brand-new non-game app runs end-to-end using ONLY .uypo + dictionaries + app_manifest.json."""
        with TemporaryDirectory() as tmp:
            app_root = Path(tmp) / "library_desk"
            app_root.mkdir()
            manifest_path = _create_greenhouse_inventory_app(app_root)
            db_path = Path(tmp) / "desk_state.db"

            # 1. Validate standardized v2 manifest parsing
            manifest = load_app_manifest(manifest_path)
            self.assertIsInstance(manifest, AppManifest)
            self.assertEqual(manifest.manifest_version, 2)
            self.assertEqual(manifest.id, "library_lending_desk")
            self.assertEqual(manifest.kernel.profile, "strict")
            self.assertEqual(manifest.entry.init_function, "InitDesk")
            self.assertEqual(manifest.interface.command_function, "RunCommand")
            self.assertEqual(manifest.dictionaries.imports, ("Computer_Basics@1.0.0", "Lending_Rules@1.0.0"))

            # 2. Boot via common ProcessorEngine interface — manifest selects strict kernel & GenericAppAdapter
            with open_engine(manifest_path, workspace=db_path) as engine:
                self.assertIsInstance(engine, ProcessorEngine)
                self.assertEqual(engine.kernel_id, "strict")
                self.assertIsInstance(engine.adapter, GenericAppAdapter)
                self.assertFalse(engine.session.has_world_interface)

                # InitDesk("Central Library") ran automatically from manifest entry spec
                view = engine.view()
                self.assertEqual(view["App"], "Library Lending Desk")
                self.assertEqual(view["Branch"], "Central Library")
                self.assertEqual(view["State"]["Available_Handbook"], 3)
                self.assertEqual(view["State"]["Audit_Count"], 0)

                # Preview uses manifest interface.preview_function ("CanRun") without mutating state
                self.assertTrue(engine.preview("checkout uypo-101")["Allowed"])
                self.assertFalse(engine.preview("return uypo-101")["Allowed"])
                self.assertEqual(engine.view()["State"]["Available_Handbook"], 3)

                # Snapshot checkpoint before mutating
                snap = engine.snapshot("before_checkout")
                self.assertTrue(snap.ok)

                # Handle commands through manifest interface.command_function ("RunCommand")
                res1 = engine.handle_input("checkout uypo-101")
                self.assertIsInstance(res1, EngineResult)
                self.assertTrue(res1.ok)
                self.assertIn("Checked out", res1.narration)
                self.assertEqual(engine.view()["State"]["Available_Handbook"], 2)

                # Direct Uypocode expression evaluation (preview & commit) works alongside command handler
                ev_prev = engine.evaluate('Hold_Queue.Enqueue("Patron_A")', preview=True)
                self.assertTrue(ev_prev.ok)
                self.assertEqual(engine.view()["State"]["Hold_Queue_Size"], 0)  # preview did not commit

                ev_commit = engine.evaluate('Hold_Queue.Enqueue("Patron_A")', preview=False)
                self.assertTrue(ev_commit.ok)
                self.assertEqual(engine.view()["State"]["Hold_Queue_Size"], 1)

                # Fast read-only query() inspects live state without cloning or committing
                q_res = engine.query("Hold_Queue.Items.Length()")
                self.assertTrue(q_res.ok)
                self.assertEqual(q_res.value, 1)

                # Undo rolls back last committed mutation
                undone = engine.undo()
                self.assertTrue(undone.ok)
                self.assertEqual(engine.view()["State"]["Hold_Queue_Size"], 0)
                self.assertEqual(engine.view()["State"]["Available_Handbook"], 2)

                # Restore returns to snapshot before checkout
                restored = engine.restore("before_checkout")
                self.assertTrue(restored.ok)
                self.assertEqual(engine.view()["State"]["Available_Handbook"], 3)

                # Commit two turns so persistence across reopen can be verified
                self.assertTrue(engine.handle_input("checkout uypo-101").ok)
                self.assertTrue(engine.handle_input("audit").ok)
                self.assertEqual(engine.view()["State"]["Available_Handbook"], 2)
                self.assertEqual(engine.view()["State"]["Audit_Count"], 1)

            # 3. Reopen the saved SQLite workspace without passing target — manifest hooks & state persist!
            with open_engine(None, workspace=db_path, kernel_name="strict") as resumed:
                self.assertIsNotNone(resumed.manifest)
                self.assertEqual(resumed.manifest.id, "library_lending_desk")
                rview = resumed.view()
                self.assertEqual(rview["Branch"], "Central Library")
                self.assertEqual(rview["State"]["Available_Handbook"], 2)
                self.assertEqual(rview["State"]["Audit_Count"], 1)
                self.assertTrue(resumed.handle_input("return uypo-101").ok)
                self.assertEqual(resumed.view()["State"]["Available_Handbook"], 3)

    def test_manifest_validation_rejects_escape_and_missing_imports(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp) / "bad_app"
            root.mkdir()
            (root / "app.uypo").write_text("X := 1\n", encoding="utf-8")
            (Path(tmp) / "outside.uypo").write_text("Y := 2\n", encoding="utf-8")

            # Path traversal outside root rejected
            m_path = root / "app_manifest.json"
            m_path.write_text(
                json.dumps({"manifest_version": 2, "name": "Bad", "entry": "../outside.uypo"}),
                encoding="utf-8",
            )
            with self.assertRaises(ValueError):
                load_app_manifest(m_path)

            # Unsupported capability rejected
            m_path.write_text(
                json.dumps({
                    "manifest_version": 2,
                    "name": "BadCap",
                    "entry": "app.uypo",
                    "capabilities": {"required": ["teleport_laser"]},
                }),
                encoding="utf-8",
            )
            with self.assertRaises(ValueError):
                load_app_manifest(m_path)

            # Missing declared dictionary import fails closed on boot
            m_path.write_text(
                json.dumps({
                    "manifest_version": 2,
                    "name": "MissingDict",
                    "entry": "app.uypo",
                    "dictionaries": {"imports": ["Nonexistent_Mod@9.9.9"]},
                }),
                encoding="utf-8",
            )
            with self.assertRaisesRegex(ValueError, "Nonexistent_Mod@9.9.9"):
                with open_engine(m_path, provider_name="none"):
                    pass

    def test_portable_path_config_and_ecosystem_discovery(self):
        with TemporaryDirectory() as tmp:
            extra_dict = Path(tmp) / "custom_dicts"
            extra_app_root = Path(tmp) / "custom_apps"
            app_dir = extra_app_root / "desk_app"
            extra_dict.mkdir()
            app_dir.mkdir(parents=True)
            _create_greenhouse_inventory_app(app_dir)

            env_patch = {
                "UYPOCESSOR_DICT_PATHS": str(extra_dict),
                "UYPOCESSOR_APP_PATHS": str(extra_app_root),
            }
            with patch.dict(os.environ, env_patch, clear=False):
                cfg = resolve_path_config(UYPOCESSER_ROOT)
                self.assertIn(extra_dict.resolve(), cfg.dictionary_paths)
                self.assertIn(extra_app_root.resolve(), cfg.app_paths)

                apps = discover_apps(UYPOCESSER_ROOT)
                ids = {entry.id for entry in apps}
                self.assertIn("custom_apps/desk_app", ids)
                self.assertIn("uypos/systems_workshop", ids)
                if ANIMALS_MANIFEST.is_file():
                    self.assertIn("programs/Animals-feature-uypocode-farm", ids)
                if OFFLINE_MANIFEST.is_file():
                    self.assertIn("programs/Offline", ids)

                # MachineInterface inspects v2 app_manifest.json cleanly
                with MachineInterface(home_dir=UYPOCESSER_ROOT, provider_name="none") as machine:
                    info = machine.inspect_uypo(app_dir / "app_manifest.json")
                    self.assertEqual(info["id"], "library_lending_desk")
                    self.assertEqual(info["kind"], "app")
                    self.assertEqual(info["preferred_kernel"], "strict")
                    self.assertIn("manifest", info)

    def test_custom_adapter_registration(self):
        class EchoAdapter(GenericAppAdapter):
            name = "test_echo_adapter"

            def view(self, session):
                base = super().view(session)
                base["EchoAdapterActive"] = True
                return base

        register_adapter(EchoAdapter())
        with TemporaryDirectory() as tmp:
            script = Path(tmp) / "tiny.uypo"
            script.write_text("Counter := 42\n", encoding="utf-8")
            with open_engine(script, provider_name="none", adapter="test_echo_adapter") as engine:
                self.assertEqual(engine.adapter.name, "test_echo_adapter")
                view = engine.view()
                self.assertTrue(view["EchoAdapterActive"])
                self.assertEqual(view["State"]["Counter"], 42)

    @unittest.skipUnless(ANIMALS_MANIFEST.is_file(), "Animals repository not present")
    def test_backwards_compatibility_animals_v1_manifest_via_engine(self):
        manifest = load_app_manifest(ANIMALS_MANIFEST)
        self.assertEqual(manifest.manifest_version, 1)
        self.assertEqual(manifest.name, "Farm Haven")

        with open_engine(ANIMALS_MANIFEST, provider_name="none") as engine:
            self.assertIsInstance(engine.adapter, WorldInterfaceAdapter)
            view = engine.view()
            self.assertIn("Farm Haven", view["World"])
            self.assertTrue(engine.preview("go barn")["Allowed"])
            res = engine.handle_input("go barn")
            self.assertTrue(res.ok)
            self.assertEqual(engine.view()["State"]["Location"], "barn")
            self.assertTrue(engine.undo().ok)
            self.assertEqual(engine.view()["State"]["Location"], "yard")

    @unittest.skipUnless(OFFLINE_MANIFEST.is_file(), "Offline repository not present")
    def test_backwards_compatibility_offline_v1_manifest_via_engine(self):
        manifest = load_app_manifest(OFFLINE_MANIFEST)
        self.assertEqual(manifest.manifest_version, 1)
        self.assertEqual(manifest.name, "Offline")
        self.assertTrue(manifest.ui.render_html)
        self.assertEqual(manifest.ui.renderer_function, "RenderPlaceHtml")

        with open_engine(OFFLINE_MANIFEST, provider_name="none") as engine:
            self.assertIsInstance(engine.adapter, WorldInterfaceAdapter)
            self.assertEqual(engine.view()["State"]["PotableWaterL"], 20)
            res = engine.handle_input("fill tubs")
            self.assertTrue(res.ok)
            self.assertEqual(engine.view()["State"]["PotableWaterL"], 200)
            self.assertTrue(engine.undo().ok)
            self.assertEqual(engine.view()["State"]["PotableWaterL"], 20)

            # Natural-language phrases match live Suggestions/Actions offline without needing Ollama
            radio = engine.handle_input("Listen to the radio")
            self.assertTrue(radio.ok)
            self.assertEqual(radio.effects[0]["status"], "applied")
            tubs = engine.handle_input("fill the bathtubs")
            self.assertTrue(tubs.ok)
            self.assertEqual(tubs.effects[0]["status"], "applied")
            self.assertEqual(engine.view()["State"]["PotableWaterL"], 200)
            upstairs = engine.handle_input("go upstairs")
            self.assertTrue(upstairs.ok)
            self.assertEqual(upstairs.effects[0]["status"], "applied")


if __name__ == "__main__":
    unittest.main()
