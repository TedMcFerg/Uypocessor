"""End-to-end tests for the dynamic v7 relation generation lifecycle and three domain demos."""
from __future__ import annotations

from contextlib import redirect_stderr, redirect_stdout
import hashlib
import io
import json
from pathlib import Path
import shutil
import tempfile
import unittest
from unittest.mock import patch

from uypocessor.__main__ import console
from uypocessor.processor import Processor
from uypocessor.relation_installer import InstallationError, KernelInstallPolicy, _call_has_side_effect_args
from uypocessor.relation_revision import RevisionError

GREENHOUSE_PROJECT = Path(__file__).resolve().parents[1] / "examples/greenhouse"

GREENHOUSE_CAN_WATER_SRC = """Relation Irrigation.Reservoir.Can_Water(Beds: Number, Per_Bed: Number) -> Boolean : Read {
    Self.Liters >= Garden.Required(Beds, Per_Bed)
}"""

GREENHOUSE_CAN_WATER_V2_SRC = """Relation Irrigation.Reservoir.Can_Water(Beds: Number, Per_Bed: Number) -> Boolean : Read {
    Self.Liters >= Garden.Required(Beds, Per_Bed) + 2
}"""

GREENHOUSE_CAN_WATER_DOUBLE_SRC = """Relation Irrigation.Reservoir.Can_Water_Double(Beds: Number, Per_Bed: Number) -> Boolean : Read {
    Self.Can_Water(Beds * 2, Per_Bed)
}"""

FARM_DICT = """// @uypo-kind: dictionary
Dictionary Farm {
    "Farm construction materials and timber calculations."
    Version = "1.0.0"
    Language = "6.1"
    Mode = Strict
    Depends = []
    Requires = []
    Exports = [Workshop, Fence_Timber, Fence_Nails]

    Structure Workshop {
        Timber: Number
        Nails: Number
        Built_Fences: Number = 0
    }

    Function Fence_Timber(Length: Number) -> Number : Pure {
        Must Length > 0 Else "Invalid_Length"
        Length * 2
    }

    Function Fence_Nails(Length: Number) -> Number : Pure {
        Must Length > 0 Else "Invalid_Length"
        Length * 6
    }

    Relation Workshop.Build_Fence(Length: Number) -> Number : Write {
        Need_Timber := Fence_Timber(Length)
        Need_Nails := Fence_Nails(Length)
        Must Self.Timber >= Need_Timber Else "Insufficient_Timber"
        Must Self.Nails >= Need_Nails Else "Insufficient_Nails"
        Self.Timber = Self.Timber - Need_Timber
        Self.Nails = Self.Nails - Need_Nails
        Self.Built_Fences = Self.Built_Fences + 1
        Self.Built_Fences
    }
}
"""

FARM_STARTUP = """Import Farm@"1.0.0" as Homestead
Shop := Homestead.Workshop.New(Timber = 20, Nails = 60)
"""

FARM_CAN_BUILD_SRC = """Relation Farm.Workshop.Can_Build_Fence(Length: Number) -> Boolean : Read {
    Self.Timber >= Homestead.Fence_Timber(Length) and Self.Nails >= Homestead.Fence_Nails(Length)
}"""

SPATIAL_DICT = """// @uypo-kind: dictionary
Dictionary Spatial_Env {
    "Grid spatial environment with Manhattan distance and battery navigation."
    Version = "1.0.0"
    Language = "6.1"
    Mode = Strict
    Depends = []
    Requires = []
    Exports = [Rover, Manhattan]

    Structure Rover {
        X: Number
        Y: Number
        Battery: Number
    }

    Function Manhattan(X1: Number, Y1: Number, X2: Number, Y2: Number) -> Number : Pure {
        Abs(X1 - X2) + Abs(Y1 - Y2)
    }

    Relation Rover.Move_To(Target_X: Number, Target_Y: Number) -> Number : Write {
        Cost := Manhattan(Self.X, Self.Y, Target_X, Target_Y)
        Must Self.Battery >= Cost Else "Out_Of_Battery"
        Self.X = Target_X
        Self.Y = Target_Y
        Self.Battery = Self.Battery - Cost
        Self.Battery
    }
}
"""

SPATIAL_STARTUP = """Import Spatial_Env@"1.0.0" as Grid
Bot := Grid.Rover.New(X = 0, Y = 0, Battery = 10)
"""

SPATIAL_CAN_REACH_SRC = """Relation Spatial_Env.Rover.Can_Reach(Target_X: Number, Target_Y: Number) -> Boolean : Read {
    Self.Battery >= Grid.Manhattan(Self.X, Self.Y, Target_X, Target_Y)
}"""


def _file_sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _create_project(root: Path, dict_filename: str, dict_source: str, startup_source: str) -> Path:
    (root / "dictionaries").mkdir(parents=True, exist_ok=True)
    (root / "dictionaries" / dict_filename).write_text(dict_source, encoding="utf-8")
    (root / "start.uypo").write_text(startup_source, encoding="utf-8")
    return root


class RelationLifecycleTests(unittest.TestCase):
    def _open(self, project: Path, db: str | Path = ":memory:", **kwargs) -> Processor:
        kwargs.setdefault("reviewer_identity", lambda *_: "reviewer-alice")
        return self.enterContext(Processor(project, db=db, language="7.0", mode="Open", **kwargs))

    def _prepare_greenhouse(self, proc: Processor, source: str = GREENHOUSE_CAN_WATER_SRC):
        miss = proc.execute("Tank.Can_Water(6, 3)")
        self.assertFalse(miss.ok)
        self.assertIsNotNone(miss.resolution)
        cand = proc.generate_relation(
            miss,
            intent="Check whether the reservoir has enough water without mutating it.",
            example="18 liters suffices for 6 beds at 3 liters/bed.",
            counterexample="17 liters falls short for 6 beds at 3 liters/bed.",
            source=source,
        )
        trial = proc.validate_relation(
            cand,
            example={"fields": {"Liters": 18}, "args": [6, 3], "expected": True},
            counterexample={"fields": {"Liters": 17}, "args": [6, 3], "expected": False},
        )
        return miss, cand, trial

    def test_full_nine_state_lifecycle_and_provenance(self):
        tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        project = tmp / "greenhouse"
        shutil.copytree(GREENHOUSE_PROJECT, project)
        orig_dict = project / "dictionaries" / "irrigation.uypo"
        orig_hash = _file_sha256(orig_dict)

        p = self._open(project, db=tmp / "ws.db")
        # 1. Unknown + Discovered (via discovery search on loaded/available dicts)
        miss, cand, trial = self._prepare_greenhouse(p)
        self.assertEqual(p.pending_relation_status()["state"], "Validated")
        # 2. Reviewed
        rev = p.review_relation(cand, trial, decision="Accept")
        self.assertEqual(rev.next_step, "Request_Installation")
        self.assertEqual(p.pending_relation_status()["state"], "Reviewed")
        # 3. Installed -> Active + Retry
        inst = p.install_relation(cand, trial, rev.review, retry=True)
        self.assertTrue(inst.ok)
        self.assertEqual(inst.state, "Active")
        self.assertIsNotNone(inst.relation)
        self.assertEqual(inst.relation.version, 1)
        self.assertEqual(inst.relation.extension_dict, "Workspace_Extensions")
        self.assertEqual(inst.relation.review["Reviewer"], "reviewer-alice")
        self.assertIn("Irrigation", inst.relation.dependencies["modules"])
        self.assertEqual(inst.retry_result.ok, True)
        self.assertEqual(inst.retry_result.value, True)
        # Original dictionary on disk is untouched
        self.assertEqual(_file_sha256(orig_dict), orig_hash)
        # 4. Deprecated (still callable)
        dep = p.deprecate_relation("Irrigation.Reservoir.Can_Water", reason="Replaced soon")
        self.assertEqual(dep.state, "Deprecated")
        still_works = p.execute("Tank.Can_Water(6, 3)")
        self.assertTrue(still_works.ok)
        self.assertEqual(still_works.value, True)
        # 5. Revoked (no longer callable)
        revoked = p.revoke_relation("Irrigation.Reservoir.Can_Water", reason="Retired")
        self.assertTrue(revoked["ok"])
        after_revoke = p.execute("Tank.Can_Water(6, 3)")
        self.assertFalse(after_revoke.ok)
        self.assertEqual(after_revoke.stall["reason"], "Missing_Field")

        # Verify lifecycle audit trail covers Unknown -> Proposed -> Validated -> Reviewed -> Installed -> Active -> Deprecated -> Revoked
        states = [ev.state for ev in p.relation_events("Irrigation.Reservoir.Can_Water")]
        for required_state in ("Unknown", "Proposed", "Validated", "Reviewed", "Installed", "Active", "Deprecated", "Revoked"):
            self.assertIn(required_state, states, f"Missing lifecycle state {required_state} in {states}")

    def test_kernel_policy_blocks_unauthorized_and_silent_overwrite(self):
        p = self._open(GREENHOUSE_PROJECT)
        _, cand, trial = self._prepare_greenhouse(p)

        # Cannot install without review when policy requires it
        with self.assertRaises(InstallationError):
            p.install_relation(cand, trial, None)

        # Rejected verdict cannot install
        rej = p.review_relation(cand, trial, decision="Reject")
        with self.assertRaises(InstallationError):
            p.install_relation(cand, trial, rej.review)

        # Re-validate and accept, then test effect restriction
        trial2 = p.validate_relation(
            cand,
            example={"fields": {"Liters": 18}, "args": [6, 3], "expected": True},
            counterexample={"fields": {"Liters": 17}, "args": [6, 3], "expected": False},
        )
        acc = p.review_relation(cand, trial2, decision="Accept")
        with self.assertRaises(InstallationError):
            p.install_relation(cand, trial2, acc.review, policy=KernelInstallPolicy(allowed_effects=("Pure",)))

        # Install legitimately first
        ok_inst = p.install_relation(cand, trial2, acc.review)
        self.assertTrue(ok_inst.ok)

        # Cannot silently overwrite an existing dictionary relation or structure field
        self.assertIn(("Irrigation.Reservoir", "Water"), p.workspace.relations)
        # Re-installing same relation through install_relation fails because receipt is consumed & relation exists
        with self.assertRaises(InstallationError):
            p.install_relation(cand, trial2, acc.review)

    def test_boundary_and_property_based_validation(self):
        p = self._open(GREENHOUSE_PROJECT)
        miss = p.execute("Tank.Can_Water(6, 3)")
        cand = p.generate_relation(
            miss,
            intent="Check if reservoir can water beds",
            example="18 liters suffices",
            counterexample="17 liters falls short",
            source=GREENHOUSE_CAN_WATER_SRC,
        )
        good_trial = p.validate_relation(
            cand,
            example={"fields": {"Liters": 18}, "args": [6, 3], "expected": True},
            counterexample={"fields": {"Liters": 17}, "args": [6, 3], "expected": False},
            boundaries=[
                {"label": "exact_threshold", "fields": {"Liters": 18}, "args": [6, 3], "expected": True},
                {"label": "zero_liters", "fields": {"Liters": 0}, "args": [1, 1], "expected": False},
                {"label": "large_demand", "fields": {"Liters": 1000}, "args": [100, 10], "expected": True},
            ],
            properties=[
                {
                    "name": "liters_monotonic",
                    "kind": "monotonic_bool",
                    "cases": [
                        {"fields": {"Liters": v}, "args": [6, 3]}
                        for v in (0, 10, 17, 18, 25, 100)
                    ],
                },
                {
                    "name": "boolean_return_type",
                    "kind": "always_typed",
                    "cases": [
                        {"fields": {"Liters": 5}, "args": [1, 5]},
                        {"fields": {"Liters": 4}, "args": [1, 5]},
                    ],
                },
            ],
        )
        self.assertEqual(good_trial.next_step, "Request_Review")
        ev_data = json.loads(good_trial.evidence)
        self.assertEqual(len(ev_data["boundary_first"]), 3)
        self.assertEqual(len(ev_data["property_first"]), 2)
        self.assertTrue(all(p["passed"] for p in ev_data["property_first"]))

        # Failing boundary must reject acceptance (next_step == "Revise")
        bad_trial = p.validate_relation(
            cand,
            example={"fields": {"Liters": 18}, "args": [6, 3], "expected": True},
            counterexample={"fields": {"Liters": 17}, "args": [6, 3], "expected": False},
            boundaries=[
                {"label": "impossible_boundary", "fields": {"Liters": 1}, "args": [6, 3], "expected": True},
            ],
        )
        self.assertEqual(bad_trial.next_step, "Revise")
        self.assertEqual(p.review_relation(cand, bad_trial, decision="Accept").next_step, "Revise")

    def test_retry_side_effect_guard_and_no_duplicate_retry(self):
        p = self._open(GREENHOUSE_PROJECT)
        # Verify nested calls in argument position are flagged as potential side effects
        self.assertTrue(_call_has_side_effect_args(p, "Tank.Can_Water(Garden.Required(2, 3), 3)"))
        self.assertFalse(_call_has_side_effect_args(p, "Tank.Can_Water(6, 3)"))

        # Verify duplicate retry guard blocks re-executing an already retried unresolved call
        _, cand, trial = self._prepare_greenhouse(p)
        rev = p.review_relation(cand, trial, decision="Accept")
        retry_key = f"{cand.candidate_id}:{cand.request.call_source}"
        p._retried_calls.add(retry_key)
        with self.assertRaises(InstallationError) as ctx:
            p.install_relation(cand, trial, rev.review, retry=True)
        self.assertIn("already retried", str(ctx.exception).lower())
        # Relation itself IS installed and works on explicit call
        explicit = p.execute("Tank.Can_Water(6, 3)")
        self.assertTrue(explicit.ok)
        self.assertEqual(explicit.value, True)

    def test_revision_rollback_and_restart_survival(self):
        tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        db = tmp / "rev.db"
        p1 = self._open(GREENHOUSE_PROJECT, db=db)
        _, cand, trial = self._prepare_greenhouse(p1)
        rev = p1.review_relation(cand, trial, decision="Accept")
        inst = p1.install_relation(cand, trial, rev.review)
        self.assertTrue(inst.ok)

        # At 40 liters, 10 beds * 4 = 40 -> True under v1 (>=)
        self.assertEqual(p1.execute("Tank.Can_Water(10, 4)").value, True)

        # Revise to v2 (requires 2-liter safety buffer)
        revised = p1.revise_relation(
            "Irrigation.Reservoir.Can_Water",
            GREENHOUSE_CAN_WATER_V2_SRC,
            example={"fields": {"Liters": 20}, "args": [6, 3], "expected": True},
            counterexample={"fields": {"Liters": 19}, "args": [6, 3], "expected": False},
            boundaries=[{"label": "exact_buffer", "fields": {"Liters": 20}, "args": [6, 3], "expected": True}],
            reason="Add 2L pump safety margin",
            actor="engineer-bob",
        )
        self.assertTrue(revised["ok"])
        self.assertEqual(revised["new_relation"]["version"], 2)
        self.assertEqual(p1.execute("Tank.Can_Water(10, 4)").value, False)
        self.assertEqual(p1.execute("Tank.Can_Water(9, 4)").value, True)
        p1.close()

        # Reopen after restart -> v2 must still be active
        p2 = self._open(GREENHOUSE_PROJECT, db=db)
        self.assertEqual(p2.execute("Tank.Can_Water(10, 4)").value, False)
        self.assertEqual(p2.execute("Tank.Can_Water(9, 4)").value, True)

        # Roll back to v1 -> v2 revoked, v1 active again
        rb = p2.rollback_relation("Irrigation.Reservoir.Can_Water", target_version=1, reason="Revert margin")
        self.assertTrue(rb["ok"])
        self.assertEqual(rb["restored"]["version"], 1)
        self.assertEqual(p2.execute("Tank.Can_Water(10, 4)").value, True)
        p2.close()

        # Reopen again after rollback -> v1 persists across restart
        p3 = self._open(GREENHOUSE_PROJECT, db=db)
        self.assertEqual(p3.execute("Tank.Can_Water(10, 4)").value, True)
        versions = p3.relation_registry.versions("Irrigation.Reservoir.Can_Water")
        self.assertEqual([(v.version, v.state) for v in versions], [(1, "Active"), (2, "Revoked")])

    def test_revocation_cascades_to_dependent_relations_across_restart(self):
        tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        db = tmp / "cascade.db"
        p1 = self._open(GREENHOUSE_PROJECT, db=db)

        # Install Can_Water
        _, c1, t1 = self._prepare_greenhouse(p1)
        r1 = p1.review_relation(c1, t1, decision="Accept")
        self.assertTrue(p1.install_relation(c1, t1, r1.review).ok)

        # Install Can_Water_Double depending on Self.Can_Water
        miss2 = p1.execute("Tank.Can_Water_Double(3, 3)")
        c2 = p1.generate_relation(
            miss2,
            intent="Check whether the reservoir can water twice as many beds.",
            example="18 liters suffices for double of 3 beds at 3L.",
            counterexample="17 liters falls short for double of 3 beds at 3L.",
            source=GREENHOUSE_CAN_WATER_DOUBLE_SRC,
        )
        t2 = p1.validate_relation(
            c2,
            example={"fields": {"Liters": 18}, "args": [3, 3], "expected": True},
            counterexample={"fields": {"Liters": 17}, "args": [3, 3], "expected": False},
        )
        r2 = p1.review_relation(c2, t2, decision="Accept")
        inst2 = p1.install_relation(c2, t2, r2.review, retry=True)
        self.assertTrue(inst2.ok)
        self.assertIn("Irrigation.Reservoir.Can_Water", inst2.relation.dependencies["relations"])
        self.assertEqual(inst2.retry_result.value, True)

        # Revoke base relation -> dependent must cascade-invalidate
        revoked = p1.revoke_relation("Irrigation.Reservoir.Can_Water", reason="Base contract changed", cascade_dependents=True)
        self.assertEqual(len(revoked["invalidated_dependents"]), 1)
        self.assertEqual(revoked["invalidated_dependents"][0]["relation_key"], "Irrigation.Reservoir.Can_Water_Double")
        self.assertEqual(p1.execute("Tank.Can_Water(6, 3)").stall["reason"], "Missing_Field")
        self.assertEqual(p1.execute("Tank.Can_Water_Double(3, 3)").stall["reason"], "Missing_Field")
        p1.close()

        # Both remain revoked after restart
        p2 = self._open(GREENHOUSE_PROJECT, db=db)
        self.assertEqual(p2.execute("Tank.Can_Water(6, 3)").stall["reason"], "Missing_Field")
        self.assertEqual(p2.execute("Tank.Can_Water_Double(3, 3)").stall["reason"], "Missing_Field")

    def test_operational_metrics_and_portable_dictionary_export(self):
        tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        db = tmp / "metrics.db"
        p1 = self._open(GREENHOUSE_PROJECT, db=db)
        _, cand, trial = self._prepare_greenhouse(p1)
        rev = p1.review_relation(cand, trial, decision="Accept")
        self.assertTrue(p1.install_relation(cand, trial, rev.review).ok)

        # 2 successful calls + 1 runtime failure (Beds = 0 fails Must Beds > 0 inside Required)
        self.assertTrue(p1.execute("Tank.Can_Water(6, 3)").ok)
        self.assertTrue(p1.execute("Tank.Can_Water(20, 3)").ok)
        fail = p1.execute("Tank.Can_Water(0, 3)")
        self.assertFalse(fail.ok)

        m = p1.relation_metrics("Irrigation.Reservoir.Can_Water")
        self.assertIsNotNone(m)
        self.assertEqual(m.success_count, 2)
        self.assertEqual(m.failure_count, 1)
        self.assertEqual(m.total_uses, 3)
        self.assertGreater(m.total_steps, 0)
        self.assertGreaterEqual(m.total_ms, 0.0)
        self.assertEqual(m.last_error, "Invalid_Beds")

        # Export to portable .uypo dictionary
        export_path = tmp / "learned_irrigation.uypo"
        exported = p1.export_relations(
            "Learned_Irrigation",
            output_path=export_path,
            description="Portable exported greenhouse relations.",
        )
        self.assertTrue(export_path.is_file())
        self.assertEqual(exported["count"], 1)
        parsed = p1.parser.parse(export_path.read_text(encoding="utf-8"), mode="Strict")
        self.assertTrue(parsed.ok, parsed.stall)
        p1.close()

        # Verify operational metrics survive restart
        p2 = self._open(GREENHOUSE_PROJECT, db=db)
        m2 = p2.relation_metrics("Irrigation.Reservoir.Can_Water")
        self.assertEqual(m2.success_count, 2)
        self.assertEqual(m2.failure_count, 1)

        # Verify exported portable dictionary loads in a brand-new project with empty relation registry
        fresh_proj = tmp / "fresh_greenhouse"
        shutil.copytree(GREENHOUSE_PROJECT, fresh_proj)
        shutil.copy2(export_path, fresh_proj / "dictionaries" / "learned_irrigation.uypo")
        p_fresh = self._open(fresh_proj, db=":memory:")
        self.assertEqual(p_fresh.list_installed_relations(), [])
        imp = p_fresh.execute('Import Learned_Irrigation@"1.0.0" as Learned')
        self.assertTrue(imp.ok, imp.stall)
        call_res = p_fresh.execute("Tank.Can_Water(6, 3)")
        self.assertTrue(call_res.ok, call_res.stall)
        self.assertEqual(call_res.value, True)

    def test_console_lifecycle_commands(self):
        tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        export_file = tmp / "exported_rel.uypo"
        p = self._open(GREENHOUSE_PROJECT, db=tmp / "console.db")
        contract = {
            "intent": "Check water without mutating reservoir.",
            "example": "18 liters suffices.",
            "counterexample": "17 liters falls short.",
            "source": GREENHOUSE_CAN_WATER_SRC,
        }
        cases = {
            "example": {"fields": {"Liters": 18}, "args": [6, 3], "expected": True},
            "counterexample": {"fields": {"Liters": 17}, "args": [6, 3], "expected": False},
        }
        commands = [
            "Tank.Can_Water(6, 3)",
            ":pending",
            ":relation " + json.dumps(contract),
            ":validate " + json.dumps(cases),
            ":review Accept",
            ":pending",
            ":install --retry",
            ":relations",
            ":history Irrigation.Reservoir.Can_Water",
            f":export-relations Console_Export {export_file}",
            ":revoke Irrigation.Reservoir.Can_Water Cleanup",
            ":relations all",
            ":quit",
        ]
        out, err = io.StringIO(), io.StringIO()
        with patch("builtins.input", side_effect=commands), redirect_stdout(out), redirect_stderr(err):
            console(p)
        stdout = out.getvalue()
        self.assertIn('"console_ready_to_install": true', stdout)
        self.assertIn('"retry_value": true', stdout)
        self.assertIn("Irrigation.Reservoir.Can_Water v1 [Active]", stdout)
        self.assertIn('"state": "Installed"', stdout)
        self.assertTrue(export_file.is_file())
        self.assertIn("Irrigation.Reservoir.Can_Water v1 [Revoked]", stdout)

    # ------------------------------------------------------------------
    # Three unrelated domain demonstrations (LLM proposal -> install ->
    # restart -> subsequent execution with ZERO LLM requests)
    # ------------------------------------------------------------------

    def test_demo_1_greenhouse_can_water_survives_restart_without_llm(self):
        """Domain 1: Greenhouse acquiring Irrigation.Reservoir.Can_Water."""
        tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        db = tmp / "demo_greenhouse.db"

        p1 = self._open(GREENHOUSE_PROJECT, db=db)
        miss = p1.execute("Tank.Can_Water(6, 3)")
        self.assertFalse(miss.ok)
        self.assertEqual(miss.resolution.action, "Request_Relation_Draft")

        with patch("uypocessor.relation_generator._ollama", return_value=GREENHOUSE_CAN_WATER_SRC) as llm:
            cand = p1.generate_relation(
                miss,
                intent="Check whether the reservoir has enough water for the requested beds without consuming it.",
                example="18 liters suffices for 6 beds at 3 liters per bed.",
                counterexample="17 liters falls short for 6 beds at 3 liters per bed.",
                model="qwen2.5-coder:7b",
            )
            self.assertEqual(llm.call_count, 1)
        self.assertEqual(cand.origin, "Ollama/qwen2.5-coder:7b")

        trial = p1.validate_relation(
            cand,
            example={"fields": {"Liters": 18}, "args": [6, 3], "expected": True},
            counterexample={"fields": {"Liters": 17}, "args": [6, 3], "expected": False},
            boundaries=[{"label": "exact_fit", "fields": {"Liters": 18}, "args": [6, 3], "expected": True}],
        )
        self.assertEqual(trial.next_step, "Request_Review")
        rev = p1.review_relation(cand, trial, decision="Accept")
        inst = p1.install_relation(cand, trial, rev.review, retry=True)
        self.assertTrue(inst.ok)
        self.assertEqual(inst.retry_result.value, True)
        p1.close()

        # Restart processor and forbid any LLM calls
        p2 = self._open(GREENHOUSE_PROJECT, db=db)
        with patch("uypocessor.relation_generator._ollama", side_effect=AssertionError("LLM must not be called!")) as no_llm:
            r_yes = p2.execute("Tank.Can_Water(6, 3)")
            r_no = p2.execute("Tank.Can_Water(20, 3)")
            self.assertTrue(r_yes.ok, r_yes.stall)
            self.assertEqual(r_yes.value, True)
            self.assertTrue(r_no.ok, r_no.stall)
            self.assertEqual(r_no.value, False)
            self.assertEqual(no_llm.call_count, 0)

    def test_demo_2_farm_construction_relation_survives_restart_without_llm(self):
        """Domain 2: Farm workshop acquiring Farm.Workshop.Can_Build_Fence."""
        tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        project = _create_project(tmp / "farm", "farm.uypo", FARM_DICT, FARM_STARTUP)
        db = tmp / "demo_farm.db"

        p1 = self._open(project, db=db)
        miss = p1.execute("Shop.Can_Build_Fence(5)")
        self.assertFalse(miss.ok)
        self.assertEqual(miss.resolution.action, "Request_Relation_Draft")

        with patch("uypocessor.relation_generator._ollama", return_value=FARM_CAN_BUILD_SRC) as llm:
            cand = p1.generate_relation(
                miss,
                intent="Check whether the workshop has enough timber and nails to build a fence of the given length.",
                example="20 timber and 60 nails suffice for length 10.",
                counterexample="19 timber and 60 nails fall short for length 10.",
                model="qwen2.5-coder:7b",
            )
            self.assertEqual(llm.call_count, 1)

        trial = p1.validate_relation(
            cand,
            example={"fields": {"Timber": 20, "Nails": 60}, "args": [10], "expected": True},
            counterexample={"fields": {"Timber": 19, "Nails": 60}, "args": [10], "expected": False},
            boundaries=[
                {"label": "short_nails", "fields": {"Timber": 20, "Nails": 59}, "args": [10], "expected": False},
                {"label": "length_one", "fields": {"Timber": 2, "Nails": 6}, "args": [1], "expected": True},
            ],
            properties=[
                {
                    "name": "timber_monotonic",
                    "kind": "monotonic_bool",
                    "cases": [
                        {"fields": {"Timber": v, "Nails": 60}, "args": [10]}
                        for v in (0, 10, 19, 20, 40)
                    ],
                },
            ],
        )
        self.assertEqual(trial.next_step, "Request_Review")
        rev = p1.review_relation(cand, trial, decision="Accept")
        inst = p1.install_relation(cand, trial, rev.review, retry=True)
        self.assertTrue(inst.ok)
        self.assertEqual(inst.retry_result.value, True)
        p1.close()

        # Restart processor and execute with zero LLM requests
        p2 = self._open(project, db=db)
        with patch("uypocessor.relation_generator._ollama", side_effect=AssertionError("LLM must not be called!")) as no_llm:
            ok_10 = p2.execute("Shop.Can_Build_Fence(10)")
            too_long = p2.execute("Shop.Can_Build_Fence(15)")
            self.assertTrue(ok_10.ok, ok_10.stall)
            self.assertEqual(ok_10.value, True)
            self.assertTrue(too_long.ok, too_long.stall)
            self.assertEqual(too_long.value, False)
            self.assertEqual(no_llm.call_count, 0)

    def test_demo_3_spatial_navigation_relation_survives_restart_without_llm(self):
        """Domain 3: Spatial environment acquiring Spatial_Env.Rover.Can_Reach."""
        tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        project = _create_project(tmp / "spatial", "spatial_env.uypo", SPATIAL_DICT, SPATIAL_STARTUP)
        db = tmp / "demo_spatial.db"

        p1 = self._open(project, db=db)
        miss = p1.execute("Bot.Can_Reach(3, 4)")
        self.assertFalse(miss.ok)
        self.assertEqual(miss.resolution.action, "Request_Relation_Draft")

        with patch("uypocessor.relation_generator._ollama", return_value=SPATIAL_CAN_REACH_SRC) as llm:
            cand = p1.generate_relation(
                miss,
                intent="Check whether the rover has enough battery to reach the target coordinates by Manhattan distance.",
                example="Battery 7 at (0, 0) reaches (3, 4).",
                counterexample="Battery 6 at (0, 0) cannot reach (3, 4).",
                model="qwen2.5-coder:7b",
            )
            self.assertEqual(llm.call_count, 1)

        trial = p1.validate_relation(
            cand,
            example={"fields": {"X": 0, "Y": 0, "Battery": 7}, "args": [3, 4], "expected": True},
            counterexample={"fields": {"X": 0, "Y": 0, "Battery": 6}, "args": [3, 4], "expected": False},
            boundaries=[
                {"label": "negative_coords", "fields": {"X": 1, "Y": 1, "Battery": 5}, "args": [-1, -2], "expected": True},
                {"label": "same_spot_zero_battery", "fields": {"X": 2, "Y": 2, "Battery": 0}, "args": [2, 2], "expected": True},
            ],
        )
        self.assertEqual(trial.next_step, "Request_Review")
        rev = p1.review_relation(cand, trial, decision="Accept")
        inst = p1.install_relation(cand, trial, rev.review, retry=True)
        self.assertTrue(inst.ok)
        self.assertEqual(inst.retry_result.value, True)
        p1.close()

        # Restart processor and execute with zero LLM requests
        p2 = self._open(project, db=db)
        with patch("uypocessor.relation_generator._ollama", side_effect=AssertionError("LLM must not be called!")) as no_llm:
            near = p2.execute("Bot.Can_Reach(4, 6)")
            far = p2.execute("Bot.Can_Reach(8, 8)")
            self.assertTrue(near.ok, near.stall)
            self.assertEqual(near.value, True)
            self.assertTrue(far.ok, far.stall)
            self.assertEqual(far.value, False)
            self.assertEqual(no_llm.call_count, 0)


if __name__ == "__main__":
    unittest.main()
