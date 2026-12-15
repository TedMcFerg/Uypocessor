"""Tests for the Uypocessor Machine Interface (Python API, JSON stdio, NDJSON stream, external_cli)."""
from __future__ import annotations

from contextlib import redirect_stdout
import io
import json
from pathlib import Path
import shutil
from tempfile import TemporaryDirectory
import unittest

from uypocessor import MachineInterface, dispatch_machine_request
from uypocessor.__main__ import main as cli_main
from uypocessor.external_cli import dispatch_envelope
from uypocessor.kernel_engine import DEFAULT_HOME_DIR
from uypocessor.machine_interface import (
    MACHINE_INTERFACE_VERSION,
    main as machine_cli_main,
    run_machine_stdio,
)


def _create_isolated_home(tmp_path: Path) -> Path:
    """Create a minimal writable kernel home copy for scaffolding & workspace tests."""
    home = tmp_path / "home"
    shutil.copytree(DEFAULT_HOME_DIR / "kernel", home / "kernel")
    shutil.copytree(DEFAULT_HOME_DIR / "kernels", home / "kernels")
    shutil.copytree(DEFAULT_HOME_DIR / "dictionaries", home / "dictionaries")
    (home / "uypos").mkdir(parents=True, exist_ok=True)
    (home / "workspace").mkdir(parents=True, exist_ok=True)
    # Local catalog JSON so catalog tests run deterministically offline
    local_cat = home / "catalog"
    local_cat.mkdir(parents=True, exist_ok=True)
    (local_cat / "Dictionary_of_Dictionaries.json").write_text(
        json.dumps({
            "Edition": "0.2.0-test",
            "Modules": [
                {
                    "Name": "Systems",
                    "Version": "0.1.0",
                    "Root": "Processor",
                    "Path": "dictionaries/modeling/systems.uypo",
                    "Exports": ["Stock", "Flow", "Default_Stock"],
                    "Topics": ["systems", "feedback"],
                    "Summary": "Stocks and flows.",
                }
            ],
            "References": [
                {
                    "Name": "Guide",
                    "Root": "Folder",
                    "Path": "guide.md",
                    "Topics": ["boot", "guide"],
                    "Summary": "Reference guide.",
                }
            ],
            "Section_Index": [
                {"Name": "Guide", "Path": "guide.md", "Sections": [{"Line": 4, "Title": "Machine Interface"}]}
            ],
            "Call_Index": [
                {"Key": "Systems@0.1.0", "Signatures": ["Function Default_Stock(Name: Text) -> Stock : Pure"]}
            ],
        }),
        encoding="utf-8",
    )
    return home


class MachineInterfaceAPITests(unittest.TestCase):
    def test_discovery_inspection_and_kernel_switching(self):
        with MachineInterface(home_dir=DEFAULT_HOME_DIR, provider_name="none") as m:
            ping = m.ping()
            self.assertTrue(ping["pong"])
            self.assertEqual(ping["kernel"], "general")
            self.assertEqual(ping["interface_version"], MACHINE_INTERFACE_VERSION)

            caps = m.capabilities()
            self.assertEqual(caps["interface"], "machine")
            for expected_action in (
                "status",
                "list_kernels",
                "inspect_kernel",
                "switch_kernel",
                "list_uypos",
                "inspect_uypo",
                "list_workspaces",
                "inspect_workspace",
                "list_dicts",
                "catalog",
                "scaffold",
                "open_session",
                "turn",
                "eval",
                "run",
                "batch",
                "shutdown",
            ):
                self.assertIn(expected_action, caps["actions"])

            status = m.status()
            self.assertEqual(status["kernel"]["id"], "general")
            self.assertEqual(status["llm"]["provider"], "none")
            self.assertGreaterEqual(status["counts"]["kernels"], 5)
            self.assertGreaterEqual(status["counts"]["uypos"], 9)

            kernels = m.list_kernels()
            active = [k for k in kernels if k["is_active"]]
            self.assertEqual(len(active), 1)
            self.assertEqual(active[0]["id"], "general")

            switched = m.switch_kernel("strict")
            self.assertEqual(switched["previous_kernel"], "general")
            self.assertEqual(switched["active_kernel"], "strict")

            detail = m.inspect_kernel("strict")
            self.assertEqual(detail["id"], "strict")
            self.assertTrue(detail["is_active"])
            self.assertIn("manifest", detail)

            # Filter Uypos
            strict_uypos = m.list_uypos(kernel="strict", query="systems")
            self.assertTrue(any(u["id"] == "uypos/systems_workshop" for u in strict_uypos))

            inspected = m.inspect_uypo("uypos/systems_workshop")
            self.assertEqual(inspected["id"], "uypos/systems_workshop")
            self.assertTrue(inspected["is_file"])

            dicts = m.list_dicts()
            self.assertTrue(any(d["name"] == "Systems" for d in dicts))

    def test_catalog_scaffolding_and_workspace_inspection_in_isolated_home(self):
        with TemporaryDirectory() as tmp:
            home = _create_isolated_home(Path(tmp))
            with MachineInterface(home_dir=home, provider_name="none") as m:
                # Catalog command string & structured subactions
                cat_status = m.catalog_query("status")
                self.assertEqual(cat_status["subaction"], "status")
                self.assertEqual(cat_status["result"]["version"], "0.2.0-test")

                cat_search = m.catalog_query(subaction="search", query="feedback")
                self.assertEqual(len(cat_search["result"]), 1)
                self.assertEqual(cat_search["result"][0]["Name"], "Systems")

                cat_loc = m.catalog_query(subaction="locate", query="machine interface")
                self.assertEqual(cat_loc["result"][0]["Line"], 4)

                cat_prov = m.catalog_query(subaction="providers", symbol="Stock")
                self.assertEqual(cat_prov["result"][0]["Name"], "Systems")

                cat_ops = m.catalog_query(subaction="operations", symbol="Default_Stock")
                self.assertEqual(cat_ops["result"][0]["Owner"], "Systems@0.1.0")

                # Scaffold dictionary, uypo, and kernel
                d_res = m.scaffold("dictionary", name="Solar_Arrays", category="modeling", summary="Panels.")
                self.assertTrue(d_res["parsed"])
                self.assertTrue(Path(d_res["path"]).is_file())

                u_res = m.scaffold("uypo", slug="solar_check", title="Solar Check", preferred_kernel="strict")
                self.assertTrue(u_res["parsed"])
                self.assertTrue(Path(u_res["path"]).is_file())

                k_res = m.scaffold("kernel", kernel_id="solar_sim", name="Solar Sim", provider="none")
                self.assertTrue(Path(k_res["path"]).is_file())
                self.assertTrue(any(k["id"] == "solar_sim" for k in m.list_kernels()))

                # Open session on scaffolded Uypo and save to workspace, then inspect workspace
                ws_file = home / "workspace" / "solar_session.db"
                opened = m.open_session(target="uypos/solar_check", workspace=ws_file, use_preferred_kernel=True)
                self.assertEqual(opened["kernel"], "strict")
                self.assertIn("view", opened)
                vocab = m.vocabulary()
                self.assertIn("bindings", vocab)
                self.assertIn("Counter", vocab["bindings"])
                m.close_session()

                workspaces = m.list_workspaces()
                self.assertTrue(any(w["name"] == "solar_session" for w in workspaces))

                ws_info = m.inspect_workspace("solar_session")
                self.assertTrue(ws_info["exists"])
                self.assertGreater(ws_info["size_bytes"], 0)
                self.assertTrue(ws_info["tables"])

    def test_direct_processor_eval_run_schema_and_errors(self):
        with MachineInterface(home_dir=DEFAULT_HOME_DIR, provider_name="none") as m:
            eval_resp = m.dispatch({
                "id": "eval-1",
                "action": "eval",
                "source": 'Import Systems@"0.1.0" as S\nS.Default_Stock("Tank", "L", 25).Level',
            })
            self.assertTrue(eval_resp["ok"])
            self.assertEqual(eval_resp["id"], "eval-1")
            self.assertEqual(eval_resp["data"]["value"], 25)

            run_resp = m.dispatch({
                "action": "run",
                "path": "examples/release_plan.uypo",
            })
            self.assertTrue(run_resp["ok"])
            self.assertTrue(run_resp["data"]["ok"])

            schema_resp = m.dispatch({"action": "schema", "project": "examples/greenhouse"})
            self.assertTrue(schema_resp["ok"])
            self.assertIn("Tank", schema_resp["data"]["schema"])

            # Error handling preserves correlation id and structured code
            bad = m.dispatch({"id": "err-42", "action": "unknown_op"})
            self.assertFalse(bad["ok"])
            self.assertEqual(bad["id"], "err-42")
            self.assertEqual(bad["error"]["code"], "Unsupported_Action")

            bad_json = m.dispatch_json("{not valid json")
            self.assertFalse(bad_json["ok"])
            self.assertEqual(bad_json["error"]["code"], "Invalid_JSON")


class MachineStdioAndIntegrationTests(unittest.TestCase):
    def test_persistent_ndjson_stream_rpc(self):
        requests = "\n".join([
            json.dumps({"id": 1, "action": "ping"}),
            json.dumps({"id": 2, "action": "switch_kernel", "kernel": "strict"}),
            json.dumps({"id": 3, "action": "open_session", "target": "uypos/systems_workshop"}),
            json.dumps({"id": 4, "action": "view"}),
            json.dumps({"id": 5, "action": "shutdown"}),
            json.dumps({"id": 6, "action": "ping"}),  # Ignored after shutdown
        ]) + "\n"
        out = io.StringIO()
        with MachineInterface(home_dir=DEFAULT_HOME_DIR, provider_name="none") as m:
            rc = run_machine_stdio(m, stdin=io.StringIO(requests), stdout=out, stream=True)
        self.assertEqual(rc, 0)
        lines = [json.loads(line) for line in out.getvalue().splitlines() if line.strip()]
        self.assertEqual(len(lines), 5)
        self.assertTrue(all(resp["ok"] for resp in lines))
        self.assertEqual(lines[1]["data"]["active_kernel"], "strict")
        self.assertIn("view", lines[3]["data"])
        self.assertTrue(lines[4]["data"]["shutdown"])

    def test_single_request_batch_and_cli_flags(self):
        batch_req = json.dumps([
            {"id": "a", "action": "ping"},
            {"id": "b", "action": "list_kernels"},
        ])
        out = io.StringIO()
        with MachineInterface(home_dir=DEFAULT_HOME_DIR, provider_name="none") as m:
            rc = run_machine_stdio(m, stdin=io.StringIO(batch_req), stdout=out, stream=False)
        self.assertEqual(rc, 0)
        payload = json.loads(out.getvalue())
        self.assertTrue(payload["ok"])
        self.assertEqual(payload["action"], "batch")
        self.assertEqual(payload["data"]["count"], 2)

        # CLI via `python -m uypocessor --machine --action capabilities`
        buf = io.StringIO()
        with redirect_stdout(buf):
            rc = cli_main(["--machine", "--no-ollama", "--action", "capabilities"])
        self.assertEqual(rc, 0)
        cli_payload = json.loads(buf.getvalue())
        self.assertTrue(cli_payload["ok"])
        self.assertEqual(cli_payload["action"], "capabilities")

        # CLI via `python -m uypocessor --machine --request ...`
        buf = io.StringIO()
        with redirect_stdout(buf):
            rc = cli_main([
                "--machine",
                "--no-ollama",
                "--request",
                json.dumps({"id": "req-1", "action": "list_uypos", "kind": "app"}),
            ])
        self.assertEqual(rc, 0)
        req_payload = json.loads(buf.getvalue())
        self.assertTrue(req_payload["ok"])
        self.assertEqual(req_payload["id"], "req-1")
        self.assertTrue(all(u["kind"] == "app" for u in req_payload["data"]))

        # Dedicated `python -m uypocessor.machine_interface --no-ollama --action status`
        buf = io.StringIO()
        with redirect_stdout(buf):
            rc = machine_cli_main(["--no-ollama", "--action", "status"])
        self.assertEqual(rc, 0)
        st_payload = json.loads(buf.getvalue())
        self.assertTrue(st_payload["ok"])
        self.assertEqual(st_payload["data"]["kernel"]["id"], "general")

    def test_external_cli_dispatch_envelope_routes_machine_actions(self):
        resp = dispatch_envelope(
            {"id": "ext-1", "action": "capabilities"},
            default_home=DEFAULT_HOME_DIR,
            default_provider="none",
        )
        self.assertTrue(resp["ok"])
        self.assertEqual(resp["id"], "ext-1")
        self.assertIn("list_kernels", resp["data"]["actions"])

        st = dispatch_envelope(
            {"action": "status"},
            default_home=DEFAULT_HOME_DIR,
            default_provider="none",
        )
        self.assertTrue(st["ok"])
        self.assertEqual(st["data"]["kernel"]["id"], "general")

        # Stateless helper
        one = dispatch_machine_request(
            {"action": "list_kernels"},
            home_dir=DEFAULT_HOME_DIR,
            provider_name="none",
        )
        self.assertTrue(one["ok"])
        self.assertTrue(any(k["id"] == "general" for k in one["data"]))


if __name__ == "__main__":
    unittest.main()
