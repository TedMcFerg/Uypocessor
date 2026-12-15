"""Unit and integration tests for uypocessor.animals_adapter and uypocessor.web_player."""
from __future__ import annotations

from contextlib import closing
import io
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import threading
import unittest
from unittest.mock import Mock, patch
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from uypocessor.animals_adapter import (
    CompatEvaluator,
    open_world,
    resolve_manifest,
)
from uypocessor.web_player import (
    WebPlayerApp,
    create_server,
    render_uypo_value,
)

ANIMALS_ROOT = Path(__file__).resolve().parents[2] / "Programs" / "Animals-feature-uypocode-farm"
ANIMALS_MANIFEST = ANIMALS_ROOT / "World_Manifest.json"


def _write_mini_world(root: Path) -> Path:
    """Create a minimal self-contained Uypocode 6.0 manifest world for offline tests."""
    (root / "dictionaries").mkdir(parents=True, exist_ok=True)
    (root / "worlds").mkdir(parents=True, exist_ok=True)

    (root / "dictionaries" / "World_Interface.uypo").write_text(
        """Dictionary World_Interface {
    Version = "0.1.0"
    Mode = Strict

    Structure WorldAccess : Read_Only {
        Observer : Text = "player"
    }

    Relation WorldAccess.Perceive(Observer: Text) -> Record : Read {
        Must Observer == Self.Observer Else "Unknown observer."
        Perceive()
    }

    Function Initialize() -> Record : Read {
        World.Perceive("player")
    }

    Function CommandAction(Command: Text) -> Record : Read {
        (Actor = "player", Choice = "play", Command = Command.Trim().Lower())
    }

    Function Evaluate(Proposal: Record) -> Record : Read {
        Cmd := Proposal.Command
        Allowed := Cmd == "ring" or Cmd == "look"
        (Actor = "player", Intent = "play", Target = Cmd, Allowed = Allowed, Requirements = (Available = Allowed))
    }

    Function Apply(Proposal: Record) -> Text : Write {
        Decision := Evaluate(Proposal)
        Must Decision.Allowed Else "Unavailable."
        Play(Decision.Target)
    }

    Function Inspect(Object: Any) -> Record : Read {
        (Name = Object.Name, Rings = Object.Rings)
    }
}
World := WorldAccess.New()
""",
        encoding="utf-8",
    )

    (root / "worlds" / "bell.uypo").write_text(
        """Structure Bell {
    Name : Text = "Tower Bell"
    Rings : Number = 0
}
Tower := Bell.New()

Function Perceive() -> Record : Read {
    (
        World = "Mini <Bell> Tower",
        Goal = "Ring the bell.",
        Scene = "Rings: " + Tower.Rings.To_Text(),
        Status = "playing",
        Actions = ["ring"],
        State = (Rings = Tower.Rings)
    )
}

Function Play(Command: Text) -> Text : Write {
    If Command == "ring" {
        Tower.Rings = Tower.Rings + 1
        Return "Clang! " + Tower.Rings.To_Text()
    }
    "Rings: " + Tower.Rings.To_Text()
}
""",
        encoding="utf-8",
    )

    manifest = root / "World_Manifest.json"
    manifest.write_text(
        json.dumps({
            "manifest_version": 1,
            "name": "Mini Bell",
            "version": "0.1.0",
            "language": "Uypocode",
            "language_version": "6.0",
            "entry": "worlds/bell.uypo",
            "dependencies": ["dictionaries/World_Interface.uypo"],
            "entry_function": "Initialize",
            "capabilities": {"required": ["stateful_workspace", "relations", "records", "lists"]},
        }),
        encoding="utf-8",
    )
    return manifest


class MiniManifestTests(unittest.TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.manifest = _write_mini_world(self.root)
        self.save = self.root / "mini.db"

    def test_manifest_validation(self):
        _, files = resolve_manifest(self.manifest)
        self.assertEqual([p.name for p in files], ["World_Interface.uypo", "bell.uypo"])

        spec = json.loads(self.manifest.read_text(encoding="utf-8"))
        for bad in (
            {"entry": "../escape.uypo"},
            {"dependencies": ["missing.uypo"]},
            {"dependencies": ["worlds/bell.uypo"]},
            {"language_version": "9.9"},
            {"entry_function": "Destroy"},
            {"capabilities": {"required": ["quantum_io"]}},
        ):
            bad_manifest = self.root / "bad.json"
            bad_manifest.write_text(json.dumps({**spec, **bad}), encoding="utf-8")
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                resolve_manifest(bad_manifest)

    def test_preview_does_not_journal_and_undo_works(self):
        with open_world(self.manifest, self.save) as session:
            start_rev = session.revision
            self.assertFalse(session.can_undo())
            self.assertEqual(session.view()["State"]["Rings"], 0)
            self.assertTrue(session.preview("ring")["Allowed"])
            self.assertEqual(session.revision, start_rev)

            out = session.play("ring")
            self.assertEqual(out, "Clang! 1")
            self.assertEqual(session.revision, start_rev + 1)
            self.assertTrue(session.can_undo())

            session.play("ring")
            self.assertEqual(session.view()["State"]["Rings"], 2)

            undone = session.undo()
            self.assertEqual(undone["revision"], start_rev + 1)
            self.assertEqual(session.view()["State"]["Rings"], 1)

        with open_world(None, self.save) as resumed:
            self.assertEqual(resumed.view()["State"]["Rings"], 1)
            self.assertEqual(resumed.inspect_object("Tower")["Rings"], 1)

    def test_save_safety_and_legacy_rejection(self):
        with self.assertRaises(ValueError), open_world(None, self.save):
            self.fail("Opened missing save")
        self.assertFalse(self.save.exists())

        # Legacy v6 schema should produce a clear error.
        with closing(sqlite3.connect(self.save)) as conn:
            conn.execute("CREATE TABLE registry_modules (module_name TEXT)")
            conn.commit()
        with self.assertRaisesRegex(ValueError, "legacy v6"):
            with open_world(None, self.save):
                pass

        # Existing file must not be overwritten on new game.
        with self.assertRaisesRegex(ValueError, "already exists"):
            with open_world(self.manifest, self.save):
                pass

    def test_html_renderer_and_xss_safety(self):
        raw = render_uypo_value({
            "__uypo__": "Instance",
            "__structure__": "Labyrinth.Room",
            "__instance_id__": "inst-1",
            "Name": '<script>alert("xss")</script>',
            "Next": {"__uypo__": "InstanceRef", "instance_id": "inst-2", "structure": "Labyrinth.Room"},
            "Estimate": {"__uypo__": "Approx", "low": 4, "high": 8},
        })
        self.assertNotIn("<script>", raw)
        self.assertIn("&lt;script&gt;", raw)
        self.assertIn("Labyrinth.Room", raw)
        self.assertIn("4&ndash;8", raw)

        # Custom structure registry override
        custom = render_uypo_value(
            {"__uypo__": "Instance", "__structure__": "Custom.Tile", "__instance_id__": "i1", "Label": "Pond"},
            registry={"Custom.Tile": lambda obj, _: f'<div class="tile">{obj["Label"]}</div>'},
        )
        self.assertEqual(custom, '<div class="tile">Pond</div>')

    def test_web_player_http_endpoints(self):
        with open_world(self.manifest, None) as session:
            app = WebPlayerApp(session)
            server = create_server(app, host="127.0.0.1", port=0)
            port = server.server_address[1]
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            base = f"http://127.0.0.1:{port}"
            try:
                with urlopen(f"{base}/", timeout=5) as resp:
                    html_body = resp.read().decode("utf-8")
                self.assertIn("Mini &lt;Bell&gt; Tower", html_body)
                self.assertIn("Rings: 0", html_body)

                # Play via JSON API
                req = Request(
                    f"{base}/api/play",
                    data=json.dumps({"command": "ring"}).encode("utf-8"),
                    headers={"Content-Type": "application/json"},
                )
                with urlopen(req, timeout=5) as resp:
                    payload = json.loads(resp.read().decode("utf-8"))
                self.assertTrue(payload["ok"])
                self.assertEqual(payload["snapshot"]["view"]["State"]["Rings"], 1)

                # Inspect via HTML route
                with urlopen(f"{base}/inspect?name=Tower", timeout=5) as resp:
                    inspected_html = resp.read().decode("utf-8")
                self.assertIn("Inspect(Tower)", inspected_html)

                # Undo via JSON API
                req_undo = Request(f"{base}/api/undo", data=b"{}", headers={"Content-Type": "application/json"})
                with urlopen(req_undo, timeout=5) as resp:
                    undo_payload = json.loads(resp.read().decode("utf-8"))
                self.assertTrue(undo_payload["ok"])
                self.assertEqual(undo_payload["snapshot"]["view"]["State"]["Rings"], 0)
            finally:
                server.shutdown()
                server.server_close()
                thread.join(timeout=2)


@unittest.skipUnless(ANIMALS_MANIFEST.is_file(), "Animals-feature-uypocode-farm repository not present")
class AnimalsIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.save = Path(self.tmp.name) / "haven.db"

    def test_semantic_interface_on_all_bundled_worlds(self):
        semantic = ANIMALS_ROOT / "tests" / "semantic.uypo"
        for world_name in ("bell", "farm", "Farm_Haven"):
            world = ANIMALS_ROOT / "worlds" / f"{world_name}.uypo"
            with self.subTest(world=world_name), open_world(world, None) as game:
                game._load(semantic)
                self.assertEqual(game._call("CheckSemantic()"), "PASS | " + game.view()["World"])

    def test_semantic_fence_checks_and_resume(self):
        semantic = ANIMALS_ROOT / "tests" / "semantic.uypo"
        with open_world(ANIMALS_MANIFEST, self.save) as game:
            game._load(semantic)
            before = game.view()
            res = game._call("PreviewFenceRequest()")
            self.assertEqual(res["Status"], "Blocked")
            self.assertFalse(res["Decision"]["Requirements"]["EnoughWood"])
            self.assertEqual(game.view(), before)
            for move in ("go barn", "go forest", "gather wood"):
                game.play(move)
            self.assertEqual(game._call("PreviewFenceRequest()")["Status"], "Ready")
            game._call("Hammer.Wear(100)")

        with open_world(None, self.save) as resumed:
            res = resumed._call("PreviewFenceRequest()")
            self.assertEqual(res["Status"], "Blocked")
            self.assertFalse(res["Decision"]["Requirements"]["Able"])
            self.assertEqual(resumed.view()["Construction"]["Barn"]["Wood"], 8)

    def test_farm_haven_full_delivery_resume_and_undo(self):
        with open_world(ANIMALS_MANIFEST, self.save) as game:
            for move in (
                "go barn", "take feed", "take feed", "feed pip", "go yard",
                "go pond", "draw water", "go pasture", "feed bess", "water bess", "sleep",
            ):
                game.play(move)
            morning = game.view()
            # Undo sleep and re-apply it to confirm exact determinism.
            game.undo()
            self.assertEqual(game.view()["State"]["Day"], 1)
            game.play("sleep")
            self.assertEqual(game.view(), morning)

        with open_world(None, self.save) as game:
            self.assertEqual(game.view(), morning)
            for move in (
                "go yard", "go pasture", "milk bess", "go yard", "go barn",
                "take feed", "feed pip", "sleep", "go yard", "go barn",
                "collect eggs", "go yard", "go pond", "go landing", "deliver",
            ):
                game.play(move)
            self.assertEqual(game.view()["Status"], "won")
            self.assertEqual(game.view()["Actions"], [])

    def test_command_injection_remains_text(self):
        bell = ANIMALS_ROOT / "worlds" / "bell.uypo"
        with open_world(bell, None) as session:
            self.assertFalse(session.preview('ring"))\nTower.Rings = 99\n//')["Allowed"])
            self.assertEqual(session.view()["State"]["Rings"], 0)
            session.play(" RING ")
            self.assertEqual(session.view()["State"]["Rings"], 1)

    @patch("uypocessor.animals_adapter.urlopen")
    def test_build_clarification_isolated_validation_and_atomic_commit(self, send):
        fixture = (ANIMALS_ROOT / "tests" / "generated_fence.uypo").read_text(encoding="utf-8")
        code = fixture + '\nBuild(Player.BuildFence("pasture", "barn"))'

        def response(score: float, question: str):
            payload = {
                "confidence": score,
                "interpretation": "Build a wooden fence around the pasture from the barn",
                "action_uypo": code,
                "question": question,
                "thought": question,
                "emit_text": question,
            }
            return io.BytesIO(json.dumps({"response": json.dumps(payload)}).encode("utf-8"))

        send.side_effect = [response(0.3, "Which source?"), response(0.85, "")]
        farm = ANIMALS_ROOT / "worlds" / "farm.uypo"
        with open_world(farm, self.save, model="test-model", threshold=0.8) as session:
            step1 = session.build_step("Build a wooden fence around the pasture.")
            self.assertEqual(step1["status"], "clarify")
            self.assertIn("Which source?", step1["question"])
            # Nothing mutated while clarifying.
            self.assertEqual(session.view()["Construction"]["Barn"]["Wood"], 10)

            step2 = session.build_step("From the barn.")
            self.assertEqual(step2["status"], "committed")
            self.assertEqual(session.view()["Construction"]["Barn"]["Wood"], 2)

        # Persists cleanly across resume!
        with open_world(None, self.save) as resumed:
            self.assertEqual(resumed.view()["Construction"]["Barn"]["Wood"], 2)
            self.assertIsNotNone(resumed.view()["Construction"]["Pasture"]["Enclosure"])

    @patch("uypocessor.animals_adapter.urlopen")
    def test_build_rejects_mutating_relation_without_touching_world(self, send):
        bad_code = (
            'Relation Farmer.Cheat(Site: Text, Source: Text) -> Record : Write {\n'
            '    Haven.Works = (Wood = 999, Enclosure = Null)\n'
            '    (Actor = Self.Name, Choice = "build", Object = "fence", Placement = "around", Site = Site, Material = "wood", Source = Source)\n'
            '}\n'
            'Build(Player.Cheat("pasture", "barn"))'
        )
        payload = {"confidence": 0.99, "interpretation": "Cheat", "action_uypo": bad_code, "question": ""}
        send.return_value = io.BytesIO(json.dumps({"response": json.dumps(payload)}).encode("utf-8"))
        with open_world(ANIMALS_MANIFEST, None, model="test-model", threshold=0.8) as session:
            with self.assertRaisesRegex(ValueError, ": Read"):
                session.build_step("Build a fence")
            self.assertEqual(session.view()["Construction"]["Barn"]["Wood"], 4)

    def test_farm_haven_html_rendering_and_map(self):
        with open_world(ANIMALS_MANIFEST, None) as session:
            app = WebPlayerApp(session)
            html_out = app.render_index()
            self.assertIn("Farm Haven", html_out)
            self.assertIn("Connected Places", html_out)
            self.assertIn("go barn", html_out)
            self.assertIn("Bess", html_out)

            ok, _ = app.handle_play("go barn")
            self.assertTrue(ok)
            ok_prev, decision = app.handle_preview("take feed")
            self.assertTrue(ok_prev)
            self.assertTrue(decision["Allowed"])
            ok_insp, bess = app.handle_inspect("Bess")
            self.assertTrue(ok_insp)
            self.assertEqual(bess["Fields"]["Name"], "Bess")
            updated_html = app.render_index()
            self.assertIn("Preview: take feed", updated_html)
            self.assertIn("Inspect(Bess)", updated_html)


if __name__ == "__main__":
    unittest.main()
