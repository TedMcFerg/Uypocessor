"""Multi-folder mounting, persistence, undo/snapshot, and Open-mode diagnostics tests."""

from __future__ import annotations

from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from uypocessor import ProjectError, Uypocessor


IRRIGATION_DICT = """
Dictionary Irrigation {
    "Simple greenhouse tank and watering rules."
    Version = "1.0.0"
    Language = "6.1"
    Mode = Strict
    Exports = [Reservoir, Required]

    Structure Reservoir {
        Liters: Number = 40
    }

    Function Required(Beds: Number, Per_Bed: Number) -> Number : Pure {
        Beds * Per_Bed
    }

    Relation Reservoir.Water(Beds: Number, Per_Bed: Number) -> Record : Write {
        Needed := Required(Beds, Per_Bed)
        Must Self.Liters >= Needed Else "Insufficient_Water"
        Self.Liters = Self.Liters - Needed
        Host.Emit("Watered beds")
        (Used = Needed, Left = Self.Liters)
    }
}
"""

START_SCRIPT = """
Import Irrigation@"1.0.0" as G
Tank := G.Reservoir.New(Liters = 40)
"""


class SessionAndFoldersTests(unittest.TestCase):
    def _make_mounted_folders(self, root: Path) -> tuple[Path, Path]:
        project = root / "project"
        shared = root / "shared_dicts"
        project.mkdir()
        shared.mkdir()
        (shared / "irrigation.uypo").write_text(IRRIGATION_DICT, encoding="utf-8")
        (project / "start.uypo").write_text(START_SCRIPT, encoding="utf-8")
        (project / "water.uypo").write_text("Tank.Water(6, 3)\n", encoding="utf-8")
        (project / "shortage.uypo").write_text("Tank.Water(2, 3)\nTank.Water(20, 3)\n", encoding="utf-8")
        return project, shared

    def test_multi_folder_persistence_preview_query_undo_and_snapshots(self) -> None:
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            project, shared = self._make_mounted_folders(root)
            db_path = root / "state.db"

            with Uypocessor(folders=[project, shared], db=db_path) as proc:
                # Booted from start.uypo, discovered dictionary from second folder
                dicts = proc.list_dicts()
                self.assertEqual([d["name"] for d in dicts], ["Irrigation"])
                self.assertIn("Reservoir", proc.describe_dict("Irrigation") or "")
                self.assertEqual(proc.query("Tank.Liters").value, 40)

                # Preview does not mutate or increment revision
                rev0 = proc.revision
                prev = proc.preview("Tank.Water(6, 3)")
                self.assertTrue(prev.ok)
                self.assertEqual(prev.value, {"Used": 18, "Left": 22})
                self.assertEqual(proc.revision, rev0)
                self.assertEqual(proc.query("Tank.Liters").value, 40)

                # Save snapshot before watering
                snap = proc.snapshot("full_tank")
                self.assertEqual(snap["revision"], rev0)

                # Run valid script
                run_ok = proc.run("water.uypo")
                self.assertTrue(run_ok.ok)
                self.assertEqual(run_ok.value, {"Used": 18, "Left": 22})
                self.assertEqual(run_ok.emitted, ("Watered beds",))
                self.assertEqual(proc.query("Tank.Liters").value, 22)

                # Failing multi-step script rolls back its first withdrawal too
                short = proc.run("shortage.uypo")
                self.assertFalse(short.ok)
                self.assertEqual(short.stall["reason"], "Insufficient_Water")
                self.assertEqual(proc.query("Tank.Liters").value, 22)

                # Reopen DB in a fresh instance: state replays deterministically
                with Uypocessor(folders=[project, shared], db=db_path) as proc2:
                    self.assertEqual(proc2.query("Tank.Liters").value, 22)
                    # Undo rolls back water.uypo
                    undone = proc2.undo()
                    self.assertTrue(undone.ok)
                    self.assertEqual(proc2.query("Tank.Liters").value, 40)
                    # Cannot undo boot start.uypo
                    self.assertFalse(proc2.undo().ok)

                # Restore snapshot after new changes
                proc.execute("Tank.Water(5, 2)")
                self.assertEqual(proc.query("Tank.Liters").value, 30)
                restored = proc.restore("full_tank")
                self.assertTrue(restored.ok)
                self.assertEqual(proc.query("Tank.Liters").value, 40)

    def test_open_mode_captures_missing_relation_vs_strict(self) -> None:
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            project, shared = self._make_mounted_folders(root)

            with Uypocessor(folders=[project, shared], language="7.0", mode="Open") as proc:
                miss = proc.execute("Tank.Can_Water(6, 3)")
                self.assertFalse(miss.ok)
                self.assertIsNotNone(miss.missing_relation)
                mr = miss.missing_relation
                self.assertEqual(mr["observation"], "Missing_Relation")
                self.assertEqual(mr["action"], "Request_Relation_Draft")
                self.assertEqual(mr["receiver_type"], "Irrigation.Reservoir")
                self.assertEqual(mr["member"], "Can_Water")
                self.assertEqual(mr["arity"], 2)

            with Uypocessor(folders=[project, shared], language="7.0", mode="Strict") as strict_proc:
                miss = strict_proc.execute("Tank.Can_Water(6, 3)")
                self.assertFalse(miss.ok)
                self.assertEqual(miss.missing_relation["action"], "Propagate_Stall")

    def test_tampered_dictionary_fails_closed_on_replay(self) -> None:
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            project, shared = self._make_mounted_folders(root)
            db_path = root / "state.db"

            with Uypocessor(folders=[project, shared], db=db_path) as proc:
                self.assertTrue(proc.execute("Tank.Water(1, 2)").ok)

            # Mutate dictionary source on disk
            dict_file = shared / "irrigation.uypo"
            dict_file.write_text(dict_file.read_text(encoding="utf-8") + "\n// tampered\n", encoding="utf-8")

            with self.assertRaises(ProjectError):
                Uypocessor(folders=[project, shared], db=db_path)


if __name__ == "__main__":
    unittest.main()
