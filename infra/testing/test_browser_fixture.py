"""Offline boundary checks; never starts Docker, a database or a host API."""

import hashlib
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch
from uuid import uuid4

import browser_fixture as fixture

RUN_ID = "a" * 32


def container() -> dict:
    return {
        "HostConfig": {
            "NetworkMode": f"cfa-browser-{RUN_ID}-network",
            "RestartPolicy": {"Name": "no"},
            "PortBindings": {"5432/tcp": [{"HostIp": "127.0.0.1", "HostPort": "0"}]},
        },
        "Mounts": [
            {
                "Type": "volume",
                "RW": True,
                "Destination": "/data",
                "Name": f"cfa-browser-{RUN_ID}-pgdata",
            }
        ],
        "NetworkSettings": {"Ports": {"5432/tcp": [{"HostIp": "127.0.0.1", "HostPort": "34567"}]}},
    }


class BrowserSafetyTests(unittest.TestCase):
    def test_stable_worker_entrypoint_can_spawn_an_importable_target(self):
        with tempfile.TemporaryDirectory() as location:
            module = "cfa_public_spawn_" + uuid4().hex
            (Path(location) / (module + ".py")).write_text(
                "import multiprocessing\ndef target():\n    pass\ndef main():\n"
                '    process = multiprocessing.get_context("spawn").Process(target=target)\n'
                "    process.start()\n    process.join(timeout=5)\n"
                "    if process.is_alive():\n        process.kill()\n"
                "        process.join(timeout=2)\n"
                "        return 1\n    return process.exitcode\n"
            )
            try:
                with (
                    patch.dict(fixture.WORKER_MODULES, {"runtime": module}),
                    patch.object(sys, "path", [location, *sys.path]),
                    patch.object(sys, "argv", list(sys.argv)),
                ):
                    self.assertEqual(fixture.worker_main("runtime"), 0)
            finally:
                sys.modules.pop(module, None)

    def test_runtime_restart_refuses_foreign_process_before_signalling(self):
        private = fixture.STATE_ROOT / f"cfa-browser-{RUN_ID}"
        state = {
            "run_id": RUN_ID,
            "status": "ready",
            "source_root": "/approved/source",
            "source_sha256": "a" * 64,
            "processes": [{"role": "runtime", "pid": 123}],
        }
        with (
            patch.object(fixture, "state_directory", return_value=private),
            patch.object(fixture, "read_private", return_value=state),
            patch.object(fixture, "validate_checkpoint", return_value="a" * 64),
            patch.object(fixture, "process_owned", return_value=False),
            patch.object(fixture, "stop_process") as stop,
        ):
            with self.assertRaisesRegex(fixture.FixtureError, "OWNERSHIP_INVALID"):
                fixture.restart_runtime(private)
            stop.assert_not_called()

    def test_browser_stages_only_the_iam_files_and_credentials_of_running_workers(self):
        self.assertEqual(
            set(fixture.BROWSER_POLICY_FILES),
            {"api-policy.json", "worker-policy.json", "runtime-policy.json", "cors.xml"},
        )
        self.assertFalse(
            any(
                "CONNECTION" in key or "OPERATIONS" in key
                for key in fixture.BROWSER_STORAGE_ENV_KEYS
            )
        )
        steps = fixture.isolated.bootstrap_steps(profile="browser", operations=True)
        self.assertEqual(len(steps), 14)
        self.assertNotIn("connection-policy.json", json.dumps(steps))
        self.assertNotIn("operations-policy.json", json.dumps(steps))

    def test_state_updates_are_atomic_for_concurrent_child_readers(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "state.json"
            fixture.write_private(path, {"old": True})
            replace = os.replace

            def commit(source, destination):
                self.assertEqual(fixture.read_private(path), {"old": True})
                self.assertEqual(Path(source).stat().st_mode & 0o777, 0o600)
                replace(source, destination)

            with patch.object(fixture.os, "replace", side_effect=commit):
                fixture.write_private(path, {"new": True})
            self.assertEqual(fixture.read_private(path), {"new": True})
            self.assertEqual(list(Path(directory).glob("*.tmp")), [])

    def test_published_port_profile_requires_local_desktop_with_fixed_loopback_engine(self):
        fixture.validate_engine("28.0.0", "Docker Desktop", "linux")
        fixture.validate_engine("29.1.3+desktop.1", "Docker Desktop", "linux")
        for version, system, os_type in (
            ("27.9.9", "Docker Desktop", "linux"),
            ("28.0.0-rc1", "Docker Desktop", "linux"),
            ("not-a-version", "Docker Desktop", "linux"),
            ("29.1.3", "Ubuntu", "linux"),
            ("29.1.3", "Docker Desktop", "windows"),
        ):
            with self.assertRaisesRegex(fixture.FixtureError, "LOCAL_DESKTOP_ENGINE_28_REQUIRED"):
                fixture.validate_engine(version, system, os_type)

    def test_repeated_stop_never_signals_a_reused_pid_or_touches_docker(self):
        private = fixture.STATE_ROOT / f"cfa-browser-{RUN_ID}"
        with (
            patch.object(fixture, "state_directory", return_value=private),
            patch.object(
                fixture,
                "read_private",
                return_value={
                    "run_id": RUN_ID,
                    "status": "stopped",
                    "processes": [{"pid": 123, "role": "api"}],
                },
            ),
            patch.object(
                fixture, "stop_process", side_effect=AssertionError("must not signal old PID")
            ),
            patch.object(fixture, "Docker", side_effect=AssertionError("already cleaned")),
        ):
            self.assertEqual(fixture.stop(private)["status"], "stopped")

    def test_private_state_location_does_not_depend_on_inherited_tmpdir(self):
        path = fixture.STATE_ROOT / f"cfa-browser-{uuid4().hex}"
        path.mkdir(mode=0o700)
        try:
            with patch.object(tempfile, "gettempdir", return_value="/some/other/location"):
                self.assertEqual(fixture.state_directory(path), path)
        finally:
            path.rmdir()

    def test_incomplete_process_cleanup_keeps_resource_inventory_explicit(self):
        private = fixture.STATE_ROOT / f"cfa-browser-{RUN_ID}"
        resource = f"cfa-browser-{RUN_ID}-postgres"
        state = {
            "run_id": RUN_ID,
            "status": "ready",
            "processes": [{"pid": 123, "role": "relay"}],
            "resources": [{"kind": "container", "role": "postgres", "name": resource}],
        }
        with (
            patch.object(fixture, "state_directory", return_value=private),
            patch.object(fixture, "read_private", return_value=state),
            patch.object(fixture, "stop_process", return_value=False),
            patch.object(fixture, "write_private"),
            patch.object(
                fixture, "Docker", side_effect=AssertionError("process cleanup is pending")
            ),
        ):
            result = fixture.stop(private)
        self.assertEqual(result["status"], "cleanup_incomplete")
        self.assertEqual(result["remaining_processes"], ["relay"])
        self.assertEqual(result["remaining_resources"], [resource])

    def test_default_plan_cannot_start_processes_or_docker(self):
        with (
            patch.object(fixture.subprocess, "run", side_effect=AssertionError("offline")),
            patch.object(fixture.subprocess, "Popen", side_effect=AssertionError("offline")),
        ):
            self.assertEqual(fixture.main([]), 0)
        plan = fixture.plan()
        self.assertEqual(plan["api_bind"], ["127.0.0.1:8000", "[::1]:8000"])
        self.assertIn("ZERO Docker", plan["backing_ports"])
        self.assertEqual(plan["no_workers"], ["connections", "planning", "mail", "purge"])
        self.assertNotIn(".env", json.dumps(plan))

    def test_only_ephemeral_loopback_publications_and_owned_volumes_are_allowed(self):
        network = fixture.Resource("network", f"cfa-browser-{RUN_ID}-network", "network")
        volume = fixture.Resource("volume", f"cfa-browser-{RUN_ID}-pgdata", "pgdata")
        value = container()
        self.assertEqual(fixture.validate_container(value, network, {"/data": volume}, 5432), 34567)
        for mutate in (
            lambda value: value["HostConfig"].update(NetworkMode="bridge"),
            lambda value: value["HostConfig"].update(Binds=["/project:/data"]),
            lambda value: value["HostConfig"].update(Privileged=True),
            lambda value: value["HostConfig"]["PortBindings"]["5432/tcp"][0].update(
                HostIp="0.0.0.0"
            ),
            lambda value: value["NetworkSettings"]["Ports"]["5432/tcp"][0].update(HostIp="0.0.0.0"),
            lambda value: value["NetworkSettings"]["Ports"]["5432/tcp"][0].update(HostPort="55432"),
            lambda value: value["Mounts"][0].update(Name="development-volume"),
            lambda value: value["Mounts"][0].update(Type="bind"),
            lambda value: value["HostConfig"]["PortBindings"].update(
                {"9001/tcp": [{"HostIp": "127.0.0.1", "HostPort": "34568"}]}
            ),
        ):
            value = container()
            mutate(value)
            with self.assertRaises(fixture.FixtureError):
                fixture.validate_container(value, network, {"/data": volume}, 5432)

    def test_resource_cleanup_requires_exact_uuid_name_and_both_labels(self):
        resource = fixture.Resource("network", f"cfa-browser-{RUN_ID}-network", "network")
        document = {
            "Name": resource.name,
            "Labels": {fixture.LABEL: RUN_ID, fixture.ROLE_LABEL: "network"},
        }
        self.assertTrue(fixture.owned(document, resource, RUN_ID))
        self.assertFalse(fixture.owned(document, resource, "b" * 32))
        document["Labels"][fixture.ROLE_LABEL] = "postgres"
        self.assertFalse(fixture.owned(document, resource, RUN_ID))
        docker = fixture.Docker(RUN_ID)
        docker.resources = [resource]
        with (
            patch.object(docker, "inspect", return_value=document),
            patch.object(docker, "command") as command,
        ):
            self.assertEqual(docker.cleanup(), [resource.name])
        command.assert_not_called()

    def test_private_configuration_rejects_symlinks_and_public_permissions(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "config.json"
            fixture.write_private(path, {"synthetic": "private"})
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)
            self.assertEqual(fixture.read_private(path), {"synthetic": "private"})
            link = Path(directory) / "link.json"
            link.symlink_to(path)
            with self.assertRaises(OSError):
                fixture.read_private(link)
            path.chmod(0o644)
            with self.assertRaises(fixture.FixtureError):
                fixture.read_private(path)

    def test_assets_are_snapshot_read_only_and_exclude_environment_or_links(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "dist"
            (source / "assets").mkdir(parents=True)
            (source / "index.html").write_text("<html></html>")
            (source / "assets/app.js").write_text("export {}")
            (source / "assets/THIRD_PARTY_NOTICES.txt").write_text("Fixture dependency notice")
            digest = fixture.stage_assets(source, root / "snapshot")
            self.assertEqual(len(digest), 64)
            self.assertEqual((root / "snapshot/assets/app.js").stat().st_mode & 0o777, 0o444)
            self.assertEqual(
                (root / "snapshot/assets/THIRD_PARTY_NOTICES.txt").read_text(),
                "Fixture dependency notice",
            )
            self.assertEqual(
                (root / "snapshot/assets/THIRD_PARTY_NOTICES.txt").stat().st_mode & 0o777, 0o444
            )
            (source / ".env").write_text("never-copy")
            with self.assertRaises(fixture.FixtureError):
                fixture.stage_assets(source, root / "rejected")
            (source / ".env").unlink()
            (source / "assets/arbitrary.txt").write_text("not an approved asset")
            with self.assertRaises(fixture.FixtureError):
                fixture.stage_assets(source, root / "unapproved-text")
            (source / "assets/arbitrary.txt").unlink()
            (source / "assets/link.js").symlink_to(source / "assets/app.js")
            with self.assertRaises(fixture.FixtureError):
                fixture.stage_assets(source, root / "linked")
            for path in (root / "snapshot/assets", root / "snapshot"):
                path.chmod(0o700)

    def test_source_requires_independent_checkpoint_hashes_and_exact_current_head(self):
        self.assertEqual(fixture.HEAD, "0020_workflow_deletion")
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            (root / "migrations/versions").mkdir(parents=True)
            (root / "src").mkdir()
            (root / "packages").mkdir()
            (root / "uv.lock").write_bytes((fixture.ROOT / "uv.lock").read_bytes())
            migration = root / "migrations/versions/0020_workflow_deletion.py"
            migration.write_text(
                f"revision: str = '{fixture.HEAD}'\ndown_revision: str | None = None\n"
            )
            files = {
                str(path.relative_to(root)): hashlib.sha256(path.read_bytes()).hexdigest()
                for path in (migration, root / "uv.lock")
            }
            (root / "CHECKPOINT.json").write_text(json.dumps({"files": files}))
            self.assertEqual(len(fixture.validate_checkpoint(root)), 64)
            (root / "src/unrecorded.py").write_text("pass")
            with self.assertRaisesRegex(fixture.FixtureError, "UNTRACKED"):
                fixture.validate_checkpoint(root)
            (root / "src/unrecorded.py").unlink()
            migration.write_text("revision = '0015_source_polling'\ndown_revision = None\n")
            files[str(migration.relative_to(root))] = hashlib.sha256(
                migration.read_bytes()
            ).hexdigest()
            (root / "CHECKPOINT.json").write_text(json.dumps({"files": files}))
            with self.assertRaisesRegex(fixture.FixtureError, "HEAD_INVALID"):
                fixture.validate_checkpoint(root)
            migration.write_text("revision = '0017_future'\ndown_revision = None\n")
            with self.assertRaisesRegex(fixture.FixtureError, "CHANGED"):
                fixture.validate_checkpoint(root)

    def test_each_host_process_receives_only_its_private_role_and_no_provider_or_admin_keys(self):
        passwords = {
            name: "synthetic-private"
            for name in ("conceptflowai", "redis", *fixture.ROLES.values())
        }
        storage = {
            name: "synthetic-private"
            for name in (
                "api_user",
                "api_secret",
                "artifact_user",
                "artifact_secret",
                "runtime_user",
                "runtime_secret",
            )
        }
        environments = fixture.role_environments(
            RUN_ID,
            Path("/source"),
            Path("/private"),
            {"postgres": 34567, "redis": 34568, "silo": 34569},
            passwords,
            storage,
        )
        api = environments["api"]
        self.assertEqual(api["CONNECTION_PROVIDERS"], "[]")
        self.assertEqual(api["PLANNING_ENABLED"], "false")
        self.assertEqual(api["DELIVERY_ENABLED"], "false")
        self.assertEqual(api["WORKSPACE_DELETION_REQUESTS_ENABLED"], "true")
        for role in fixture.PROCESS_ROLES:
            self.assertNotIn("MIGRATION_DATABASE_URL", environments[role])
            self.assertNotIn("OPERATIONS_DATABASE_URL", environments[role])
            self.assertNotIn("CONNECTION_DATABASE_URL", environments[role])
            self.assertNotIn("OPENAI_API_KEY", environments[role])
            self.assertNotIn("MINIO_ROOT_PASSWORD", environments[role])
        self.assertNotIn("OBJECT_STORE_SECRET_KEY", environments["scheduler"])
        with self.assertRaises(fixture.FixtureError):
            fixture.role_environments(
                RUN_ID,
                Path("/source"),
                Path("/private"),
                {"postgres": 55432, "redis": 34568, "silo": 34569},
                passwords,
                storage,
            )

    def test_process_identity_ignores_scheduler_status_but_fences_pid_reuse(self):
        responses = [
            Mock(returncode=0, stdout=f"{status} Thu Nov 19 12:00:00 2026 /python command".encode())
            for status in ("R", "Ss")
        ]
        with patch.object(fixture.subprocess, "run", side_effect=responses):
            self.assertEqual(fixture.process_identity(123), fixture.process_identity(123))
        private = Path("/private/fixture")
        identity = (
            f"Thu Nov19 /python {fixture.SCRIPT} _child --run-id {RUN_ID} "
            f"--state-dir {private} --role api"
        )
        record = {"role": "api", "pid": 123, "identity": identity}
        with (
            patch.object(fixture, "process_identity", return_value=identity),
            patch.object(fixture.os, "getpgid", return_value=123),
        ):
            self.assertTrue(fixture.process_owned(record, RUN_ID, private))
            self.assertFalse(fixture.process_owned(record, "b" * 32, private))
        with (
            patch.object(fixture, "process_identity", return_value="another process"),
            patch.object(fixture.os, "killpg") as kill,
        ):
            self.assertFalse(fixture.stop_process(record, RUN_ID, private, 0))
        kill.assert_not_called()

    def test_child_revalidates_private_config_against_exact_role_ports_and_provider_gate(self):
        source, private = Path("/source"), fixture.STATE_ROOT / f"cfa-browser-{RUN_ID}"
        ports = {"postgres": 34567, "redis": 34568, "silo": 34569}
        passwords = {name: "b" * 48 for name in ("conceptflowai", "redis", *fixture.ROLES.values())}
        storage = {
            name: "synthetic-private"
            for name in (
                "api_user",
                "api_secret",
                "artifact_user",
                "artifact_secret",
                "runtime_user",
                "runtime_secret",
            )
        }
        environments = fixture.role_environments(RUN_ID, source, private, ports, passwords, storage)
        for role in fixture.PROCESS_ROLES:
            fixture.validate_process_environment(
                role, environments[role], RUN_ID, source, private, ports
            )
        for update in (
            {
                "DATABASE_URL": "postgresql://conceptflowai_app:"
                + "b" * 48
                + "@127.0.0.1:55432/conceptflowai"
            },
            {
                "DATABASE_URL": "postgresql://conceptflowai:"
                + "b" * 48
                + "@127.0.0.1:34567/conceptflowai"
            },
            {"REDIS_URL": "redis://:" + "b" * 48 + "@127.0.0.1:56379/0"},
            {"OBJECT_STORE_ENDPOINT": "http://localhost:9000"},
            {"WEB_ASSETS_DIRECTORY": "/other/assets"},
            {"PLANNING_ENABLED": "true"},
            {"CONNECTION_PROVIDERS": '[{"unreviewed":true}]'},
            {"OPERATIONS_DATABASE_URL": "postgresql://private"},
        ):
            with self.assertRaises(fixture.FixtureError):
                fixture.validate_process_environment(
                    "api", environments["api"] | update, RUN_ID, source, private, ports
                )

    def test_unrecorded_child_is_closed_if_identity_cannot_be_established(self):
        process = Mock(pid=123)
        with (
            patch.object(fixture.subprocess, "Popen", return_value=process),
            patch.object(fixture, "process_identity", return_value=None),
            self.assertRaises(fixture.FixtureError),
        ):
            fixture.start_process("artifact", RUN_ID, Path("/private/fixture"))
        process.terminate.assert_called_once()
        process.wait.assert_called_once_with(timeout=3)


if __name__ == "__main__":
    with patch.dict(os.environ, {}, clear=True):
        unittest.main()
