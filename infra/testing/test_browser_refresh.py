"""Offline source/asset refresh tests; no Docker, TCP listeners or real processes."""

import json
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import browser_fixture as fixture

IDENTIFIER = "a" * 32


class BrowserRefreshTests(unittest.TestCase):
    def test_ready_http_timeout_covers_configured_probe_and_stays_inside_deadline(self):
        opener = Mock()
        response = Mock()
        response.__enter__ = Mock(return_value=response)
        response.__exit__ = Mock(return_value=False)
        opener.open.return_value = response
        with (
            patch.object(fixture.urllib.request, "build_opener", return_value=opener),
            patch.object(fixture.json, "load", return_value={"status": "ready"}),
            patch.object(fixture, "process_owned", return_value=True),
        ):
            fixture.wait_api_ready(
                {"run_id": IDENTIFIER, "processes": []},
                Path("/private/fixture"),
                time.monotonic() + 30,
            )
            self.assertEqual(opener.open.call_args.kwargs["timeout"], 12)
            fixture.wait_api_ready(
                {"run_id": IDENTIFIER, "processes": []},
                Path("/private/fixture"),
                time.monotonic() + 2,
            )
            self.assertLessEqual(opener.open.call_args.kwargs["timeout"], 2)

    def test_source_retarget_keeps_secrets_and_rejects_runtime_or_schema_changes(self):
        with tempfile.TemporaryDirectory() as directory:
            old, new = Path(directory) / "old", Path(directory) / "new"
            for root in (old, new):
                root.mkdir()
                (root / "CHECKPOINT.json").write_text(
                    json.dumps({"files": {"src/conceptflowai/api/workflows.py": "old"}})
                )
            config = {
                "source_root": str(old),
                "source_sha256": "old",
                "environments": {
                    "api": {"PYTHONPATH": str(old / "src"), "DATABASE_URL": "private-fixture-value"}
                },
            }
            result = fixture.refresh_config(config, new, "new")
            self.assertEqual(result["environments"]["api"]["DATABASE_URL"], "private-fixture-value")
            self.assertEqual(result["environments"]["api"]["PYTHONPATH"], str(new / "src"))
            self.assertEqual(config["source_root"], str(old))
            (new / "CHECKPOINT.json").write_text(
                json.dumps(
                    {
                        "files": {
                            "src/conceptflowai/api/workflows.py": "new",
                            "src/conceptflowai/api/app.py": "new",
                        }
                    }
                )
            )
            self.assertEqual(
                fixture.refresh_config(config, new, "approved")["source_sha256"], "approved"
            )
            for path in (
                "src/conceptflowai/runtime/worker.py",
                "migrations/versions/unapproved.py",
                "packages/workflow-schema/node-manifests.json",
            ):
                (new / "CHECKPOINT.json").write_text(json.dumps({"files": {path: "changed"}}))
                with self.assertRaisesRegex(fixture.FixtureError, "SOURCE_SCOPE_INVALID"):
                    fixture.refresh_config(config, new, "new")

    def test_foreign_api_is_rejected_before_signal_or_snapshot(self):
        private = fixture.STATE_ROOT / f"cfa-browser-{IDENTIFIER}"
        state = {
            "run_id": IDENTIFIER,
            "status": "ready",
            "processes": [{"role": "api", "pid": 123}],
        }
        with (
            patch.object(fixture, "state_directory", return_value=private),
            patch.object(fixture, "read_private", return_value=state),
            patch.object(fixture, "process_owned", return_value=False),
            patch.object(fixture, "stop_process") as stop,
            patch.object(fixture, "stage_assets") as stage,
        ):
            with self.assertRaisesRegex(fixture.FixtureError, "OWNERSHIP_INVALID"):
                fixture.refresh_api_assets(private, Path("/source"), Path("/assets"))
            stop.assert_not_called()
            stage.assert_not_called()

    def test_only_api_changes_and_failed_readiness_restores_prior_snapshot(self):
        for fail in (False, True):
            with self.subTest(fail=fail), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                private, source, previous, build = (
                    root / name
                    for name in (f"cfa-browser-{IDENTIFIER}", "source", "previous", "build")
                )
                for path in (
                    private,
                    source,
                    previous,
                    build / "assets",
                    private / "assets/assets",
                ):
                    path.mkdir(parents=True, exist_ok=True)
                for path in (source, previous):
                    (path / "CHECKPOINT.json").write_text('{"files":{}}')
                (private / "assets/index.html").write_text("old index")
                (private / "assets/assets/old.js").write_text("old")
                (build / "index.html").write_text("new index")
                (build / "assets/new.js").write_text("new")
                old_hash = fixture.stage_assets(private / "assets")
                config = {
                    "run_id": IDENTIFIER,
                    "source_root": str(previous),
                    "source_sha256": "old",
                    "environments": {
                        "api": {
                            "PYTHONPATH": str(previous / "src"),
                            "DATABASE_URL": "same-private-fixture-value",
                        }
                    },
                }
                old_api = {"role": "api", "pid": 123, "identity": "old-api"}
                runtime = {"role": "runtime", "pid": 999, "identity": "same-runtime"}
                state = {
                    "run_id": IDENTIFIER,
                    "status": "ready",
                    "source_root": str(previous),
                    "source_sha256": "old",
                    "assets_sha256": old_hash,
                    "processes": [old_api, runtime],
                }
                fixture.write_private(private / "state.json", state)
                fixture.write_private(private / "process-config.json", config)
                listeners = [Mock(), Mock()]
                try:
                    with (
                        patch.object(fixture, "state_directory", return_value=private),
                        patch.object(fixture, "process_owned", return_value=True),
                        patch.object(
                            fixture,
                            "validate_checkpoint",
                            side_effect=lambda path, expected=source: (
                                "new" if path == expected else "old"
                            ),
                        ),
                        patch.object(fixture, "stop_process", return_value=True) as stop,
                        patch.object(
                            fixture,
                            "start_process",
                            side_effect=[{"role": "api", "pid": 456}, {"role": "api", "pid": 789}],
                        ) as start,
                        patch.object(fixture, "reserve_api_listeners", return_value=listeners),
                        patch.object(fixture, "process_identity", return_value=None),
                        patch.object(
                            fixture,
                            "wait_api_ready",
                            side_effect=[fixture.FixtureError("BROWSER_API_READY_TIMEOUT"), None]
                            if fail
                            else [None],
                        ),
                        patch.object(
                            fixture,
                            "Docker",
                            side_effect=AssertionError("refresh must not touch Docker"),
                        ),
                    ):
                        result = fixture.refresh_api_assets(private, source, build)
                    current = fixture.read_private(private / "state.json")
                    actual_config = fixture.read_private(private / "process-config.json")
                    self.assertEqual(current["processes"][1], runtime)
                    self.assertEqual(
                        actual_config["environments"]["api"]["DATABASE_URL"],
                        "same-private-fixture-value",
                    )
                    self.assertTrue(
                        all(call.args[0]["role"] == "api" for call in stop.call_args_list)
                    )
                    self.assertTrue(all(call.args[0] == "api" for call in start.call_args_list))
                    self.assertEqual(current["status"], "ready", result)
                    if fail:
                        self.assertTrue(result["rollback_ready"])
                        self.assertEqual(current["source_sha256"], "old")
                        self.assertEqual(current["assets_sha256"], old_hash)
                        self.assertEqual((private / "assets/index.html").read_text(), "old index")
                        self.assertEqual(actual_config, config)
                    else:
                        self.assertEqual(result["status"], "ready", result)
                        self.assertEqual(current["source_sha256"], "new")
                        self.assertEqual((private / "assets/index.html").read_text(), "new index")
                    for listener in listeners:
                        listener.close.assert_called_once()
                finally:
                    for path in private.rglob("*"):
                        if path.is_dir():
                            path.chmod(0o700)


if __name__ == "__main__":
    unittest.main()
