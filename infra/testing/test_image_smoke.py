"""Offline smoke safety checks; no Docker commands or TCP connections."""

import hashlib
import io
import json
import os
import stat
import subprocess
import tempfile
import time
import unittest
from copy import deepcopy
from email.message import Message
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import image_smoke as smoke

IMAGE = "sha256:" + "b" * 64
IDENTIFIER = "a" * 32
CONTAINER = "c" * 64
STATUS = "NoNewPrivs:\t1\nCapEff:\t0000000000000000\nCapBnd:\t0000000000000000\n"


def manifest():
    checksum = "d" * 64
    return {
        "format": smoke.FORMAT,
        "application_version": "0.1.0",
        "python_version": "3.13.18",
        "schema_revision": "0017_workflow_lifecycle",
        "source": {"__init__.py": checksum},
        "migrations": {"env.py": checksum},
        "static": {"index.html": checksum},
        "contracts": {"workflow.schema.json": checksum},
        "kernel_pins": {key: {} for key in smoke.EXPECTED_KERNELS},
        "locked_packages": {"conceptflowai": "0.1.0"},
        "uv_lock_sha256": checksum,
        "pnpm_lock_sha256": checksum,
    }


class ImageSmokeTests(unittest.TestCase):
    def test_manifest_requires_exact_versioned_kernel_set(self):
        for replacement in (
            {str(index): {} for index in range(6)},
            {key: {} for key in smoke.EXPECTED_KERNELS if key != "table.aggregate@1.1.0"},
            {**manifest()["kernel_pins"], "table.aggregate@99.0.0": {}},
        ):
            with self.subTest(keys=sorted(replacement)):
                value = manifest()
                value["kernel_pins"] = replacement
                with self.assertRaises(smoke.SmokeError):
                    smoke.validate_manifest(value)

    def test_default_plan_does_not_import_or_launch_docker_or_network(self):
        with patch.object(smoke.socket, "socket", side_effect=AssertionError("offline")):
            result = smoke.plan()
        self.assertEqual(result["container"]["published_ports"], 0)
        self.assertEqual(result["container"]["mounts"], 0)
        self.assertIn("--network=none", result["container"]["flags"])
        self.assertIn("503 expected", result["readiness"])

    def test_manifest_rejects_paths_that_escape_or_hide_files_and_extra_fields(self):
        for name in ("../private", "/etc/passwd", ".env", "folder/../file", "folder\\file", "a//b"):
            document = manifest()
            document["source"] = {name: "d" * 64}
            with self.assertRaises(smoke.SmokeError):
                smoke.validate_manifest(document)
        document = manifest()
        document["private_url"] = "never accepted"
        with self.assertRaises(smoke.SmokeError):
            smoke.validate_manifest(document)

    def test_private_manifest_is_exclusive_mode0600_and_hardlinks_are_rejected(self):
        with tempfile.TemporaryDirectory() as temporary:
            directory = Path(temporary).resolve()
            target = directory / "manifest.json"
            smoke.write_private_manifest(target, manifest())
            self.assertEqual(stat.S_IMODE(target.stat().st_mode), 0o600)
            self.assertEqual(smoke.read_private_manifest(target), manifest())
            with self.assertRaises(FileExistsError):
                smoke.write_private_manifest(target, manifest())
            os.link(target, directory / "alias.json")
            with self.assertRaises(smoke.SmokeError):
                smoke.read_private_manifest(target)

    def test_manifest_file_symlinks_and_nonprivate_directories_fail(self):
        with tempfile.TemporaryDirectory() as temporary:
            directory = Path(temporary).resolve()
            target = directory / "manifest.json"
            target.symlink_to(directory / "other.json")
            with self.assertRaises(OSError):
                smoke.write_private_manifest(target, manifest())
            directory.chmod(0o755)
            with self.assertRaises(smoke.SmokeError):
                smoke.write_private_manifest(directory / "new.json", manifest())

    def test_private_manifest_fifo_is_rejected_without_waiting_for_a_writer(self):
        with tempfile.TemporaryDirectory() as temporary:
            target = Path(temporary).resolve() / "fifo.json"
            os.mkfifo(target, 0o600)
            with self.assertRaisesRegex(smoke.SmokeError, "SMOKE_MANIFEST_FILE_INVALID"):
                smoke.read_private_manifest(target)

    def test_container_boundary_requires_real_nonroot_readonly_no_caps_loopback(self):
        smoke.verify_container_boundary(10001, 10001, STATUS, True, {"lo"}, {"PATH"})
        for args in (
            (0, 0, STATUS, True, {"lo"}, set()),
            (10001, 10001, STATUS.replace("NoNewPrivs:\t1", "NoNewPrivs:\t0"), True, {"lo"}, set()),
            (
                10001,
                10001,
                STATUS.replace("CapEff:\t0000000000000000", "CapEff:\t0000000000000001"),
                True,
                {"lo"},
                set(),
            ),
            (10001, 10001, STATUS, False, {"lo"}, set()),
            (10001, 10001, STATUS, True, {"lo", "eth0"}, set()),
            (10001, 10001, STATUS, True, {"lo"}, {"OPENAI_API_KEY"}),
            (10001, 10001, STATUS, True, {"lo"}, {"openai_api_key"}),
            (10001, 10001, STATUS, True, {"lo"}, {"RUNTIME_DATABASE_URL"}),
        ):
            with self.subTest(args=args), self.assertRaises(smoke.SmokeError):
                smoke.verify_container_boundary(*args)

    def test_inventory_detects_changed_source_and_symlink(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source = root / "module.py"
            source.write_text("source")
            expected = {"module.py": hashlib.sha256(b"source").hexdigest()}
            smoke.verify_inventory(root, expected, "CHANGED")
            source.write_text("changed")
            with self.assertRaisesRegex(smoke.SmokeError, "CHANGED"):
                smoke.verify_inventory(root, expected, "CHANGED")

            source.unlink()
            (root / "other.py").write_text("source")
            source.symlink_to(root / "other.py")
            with self.assertRaisesRegex(smoke.SmokeError, "SMOKE_FILE_INVALID"):
                smoke.verify_inventory(root, expected, "CHANGED")

    def test_only_known_inert_kernel_tunnels_are_allowed_in_network_none(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            for name, hardware in (("tunl0", "768"), ("ip6tnl0", "769")):
                directory = root / name
                directory.mkdir()
                for field, value in {
                    "type": hardware,
                    "flags": "0x80",
                    "operstate": "down",
                }.items():
                    (directory / field).write_text(value)
            smoke.verify_container_boundary(
                10001,
                10001,
                STATUS,
                True,
                {"lo", "tunl0", "ip6tnl0"},
                set(),
                network_directory=root,
            )
            for field, invalid in (("type", "1"), ("flags", "0x81"), ("operstate", "up")):
                file = root / "tunl0" / field
                original = file.read_text()
                file.write_text(invalid)
                with self.assertRaisesRegex(smoke.SmokeError, "SMOKE_NETWORK_NAMESPACE_INVALID"):
                    smoke.verify_container_boundary(
                        10001, 10001, STATUS, True, {"lo", "tunl0"}, set(), network_directory=root
                    )
                file.write_text(original)

    def test_exact_inventory_rejects_additional_served_files_and_only_ignores_explicit_caches(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / "index.html").write_text("index")
            expected = smoke.file_map(root)
            smoke.verify_inventory(root, expected, "CHANGED")
            (root / "assets").mkdir()
            extra = root / "assets/unreviewed.txt"
            extra.write_text("unexpected public data")
            with self.assertRaisesRegex(smoke.SmokeError, "CHANGED"):
                smoke.verify_inventory(root, expected, "CHANGED")
            extra.unlink()
            (root / "__pycache__").mkdir()
            (root / "__pycache__/extra.pyc").write_bytes(b"cache")
            with self.assertRaisesRegex(smoke.SmokeError, "CHANGED"):
                smoke.verify_inventory(root, expected, "CHANGED")
            smoke.verify_inventory(root, expected, "CHANGED", ignore_python_caches=True)

    def test_inventory_rejects_nonregular_files_instead_of_omitting_them(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / "index.html").write_text("index")
            os.mkfifo(root / "unreviewed.fifo", 0o600)
            with self.assertRaisesRegex(smoke.SmokeError, "SMOKE_FILE_INVALID"):
                smoke.file_map(root)

    def test_http_checks_use_held_internal_socket_and_always_stop_server(self):
        self._http_check(remove_header=False)

    def test_http_check_failure_still_closes_listener_and_stops_server(self):
        self._http_check(remove_header=True)

    def _http_check(self, *, remove_header):
        bodies = {
            "index.html": b"<html>smoke</html>",
            "assets/app.js": b"js",
            "assets/app.css": b"css",
            "assets/THIRD_PARTY_NOTICES.txt": b"notices",
        }
        expected = {key: hashlib.sha256(value).hexdigest() for key, value in bodies.items()}
        listener = Mock()
        listener.getsockname.return_value = ("127.0.0.1", 12345)
        server = Mock(started=True, should_exit=False)
        server.run.return_value = None
        visited = []

        def response(url, timeout):
            self.assertEqual(timeout, 3)
            self.assertTrue(url.startswith("http://127.0.0.1:12345/"))
            route = url.removeprefix("http://127.0.0.1:12345")
            visited.append(route)
            status = {
                "/": 303,
                "/health/ready": 503,
                "/api/v1/auth/session": 401,
                "/api/v1/workspaces": 401,
                "/app/assets/smoke-missing.js": 404,
            }.get(route, 200)
            body = b"{}"
            if route in {"/app", "/app/workflows/smoke", "/app/runs/smoke"}:
                body = bodies["index.html"]
            elif route.startswith("/app/assets/") and status == 200:
                body = bodies[route.removeprefix("/app/")]
            elif route == "/api/v1/capabilities":
                body = json.dumps(
                    {
                        "executable_node_types": [],
                        "features": {"execution": False, "ai_planning": False, "live_email": False},
                    }
                ).encode()
            headers = Message()
            for name, value in {
                "location": "/app",
                "cache-control": "no-store",
                "x-content-type-options": "nosniff",
                "referrer-policy": "same-origin",
                "content-security-policy": (
                    "script-src 'self'; object-src 'none'; frame-ancestors 'none'"
                ),
                "content-type": "text/plain",
            }.items():
                if not (remove_header and name == "x-content-type-options"):
                    headers[name] = value
            result = io.BytesIO(body)
            result.status = status
            result.headers = headers
            return result

        opener = Mock()
        opener.open.side_effect = response
        with (
            patch.object(smoke.socket, "socket", return_value=listener),
            patch("uvicorn.Server", return_value=server),
            patch("uvicorn.Config"),
            patch.object(smoke.urllib.request, "build_opener", return_value=opener),
        ):
            if remove_header:
                with self.assertRaisesRegex(smoke.SmokeError, "SMOKE_SECURITY_HEADERS_FAILED"):
                    smoke.http_checks(object(), expected)
            else:
                report = smoke.http_checks(object(), expected)
                self.assertFalse(report["healthy_dependency_evidence"])
                self.assertEqual(report["static_files"], 4)
                self.assertIn("/api/v1/workspaces", visited)
        self.assertTrue(server.should_exit)
        listener.bind.assert_called_once_with(("127.0.0.1", 0))
        listener.close.assert_called_once()

    def _execute(
        self,
        temporary,
        *,
        raw_error=None,
        removed=True,
        mutate=None,
        start_status=0,
        inside_error=None,
    ):
        from conceptflowai.operations import restore_drill as native

        root = Path(temporary).resolve()
        document = manifest()
        source = root / "manifest.json"
        smoke.write_private_manifest(source, document)
        evidence = root / "evidence.json"
        fixture = Mock(environment={"DOCKER_HOST": "unix:///fixture.sock"})
        fixture.command.return_value = json.dumps({"Id": IMAGE, "Config": {"User": "10001:10001"}})
        container = native._Resource(
            "container", f"cfa-restore-{IDENTIFIER}-image-smoke", "image-smoke", CONTAINER
        )
        fixture.container.return_value = container
        fixture.owned.return_value = True

        def inspect(resource, template):
            result = {
                "Id": CONTAINER,
                "Image": IMAGE,
                "Config": {"User": "10001:10001", "Cmd": fixture.container.call_args.args[3]},
                "HostConfig": {
                    "NetworkMode": "none",
                    "ReadonlyRootfs": True,
                    "CapDrop": ["ALL"],
                    "SecurityOpt": ["no-new-privileges:true"],
                    "Tmpfs": {"/tmp": "rw,nosuid,noexec,size=16m"},
                },
                "Mounts": [],
            }
            if mutate:
                mutate(result)
            return json.dumps(result)

        fixture.inspect.side_effect = inspect
        checksum = hashlib.sha256(smoke.canonical(document)).hexdigest()
        output = smoke.canonical(
            {
                "format": smoke.FORMAT,
                "status": "passed",
                "uid": 10001,
                "gid": 10001,
                "manifest_sha256": checksum,
                "schema_revision": document["schema_revision"],
                "kernel_pins": document["kernel_pins"],
                "installed_packages": [{"name": "conceptflowai", "version": "0.1.0"}],
                "http": {"healthy_dependency_evidence": False, "external_provider_calls": 0},
            }
        )
        if inside_error:
            output = smoke.canonical(
                {"format": smoke.FORMAT, "status": "failed", "code": inside_error}
            )
        fixture.start_probe = Mock(return_value=(start_status, output), side_effect=raw_error)
        fixture.state.return_value = {
            "Running": False,
            "ExitCode": 1 if start_status else 0,
            "OOMKilled": False,
            "Dead": False,
        }
        if isinstance(removed, BaseException):
            fixture.cleanup.side_effect = removed
        else:
            fixture.cleanup.return_value = removed
        with (
            patch.object(smoke, "prepare_manifest", return_value=document),
            patch.object(smoke, "uuid4", return_value=SimpleNamespace(hex=IDENTIFIER)),
            patch.object(native, "_DockerFixture", return_value=fixture),
            patch.object(smoke, "start_attached", fixture.start_probe),
        ):
            report = smoke.execute(IMAGE, source, evidence)
        return report, fixture, json.loads(evidence.read_text()), document

    def test_execute_uses_existing_owned_fixture_and_only_public_stdin(self):
        with tempfile.TemporaryDirectory() as temporary:
            report, fixture, evidence, document = self._execute(temporary)
        self.assertEqual(report["status"], "passed")
        self.assertTrue(report["resources_removed"])
        self.assertEqual(fixture.container.call_args.args[:2], ("image-smoke", IMAGE))
        arguments = fixture.container.call_args.args[2]
        self.assertIn("--network=none", arguments)
        self.assertIn("--read-only", arguments)
        self.assertFalse(
            any(value.startswith(("--mount", "--env", "--publish")) for value in arguments)
        )
        self.assertEqual(fixture.start_probe.call_args.args[2], document)
        fixture.cleanup.assert_called_once()
        self.assertEqual(evidence["image_id"], IMAGE)

    def test_failed_execution_redacts_arbitrary_errors_and_still_cleans_owned_container(self):
        with tempfile.TemporaryDirectory() as temporary:
            report, fixture, evidence, _ = self._execute(
                temporary, raw_error=RuntimeError("private credential never export")
            )
        self.assertEqual(report["status"], "failed")
        self.assertEqual(report["code"], "SMOKE_EXECUTION_FAILED")
        self.assertNotIn("private credential", json.dumps(evidence))
        fixture.cleanup.assert_called_once()

    def test_cleanup_failure_cannot_report_a_passing_smoke(self):
        with tempfile.TemporaryDirectory() as temporary:
            report, _, evidence, _ = self._execute(temporary, removed=False)
        self.assertEqual(report["status"], "failed")
        self.assertEqual(evidence["code"], "SMOKE_CLEANUP_INCOMPLETE")

    def test_unavailable_cleanup_is_retained_as_incomplete_without_private_error(self):
        with tempfile.TemporaryDirectory() as temporary:
            report, _, evidence, _ = self._execute(
                temporary, removed=RuntimeError("private Docker configuration never export")
            )
        self.assertEqual(report["status"], "failed")
        self.assertFalse(report["resources_removed"])
        self.assertEqual(evidence["code"], "SMOKE_CLEANUP_INCOMPLETE")
        self.assertNotIn("private Docker", json.dumps(evidence))

    def test_unexpected_container_authority_fails_before_start(self):
        with tempfile.TemporaryDirectory() as temporary:
            report, fixture, _, _ = self._execute(
                temporary, mutate=lambda document: document["HostConfig"].update(Privileged=True)
            )
        self.assertEqual(report["status"], "failed")
        fixture.start_probe.assert_not_called()
        fixture.cleanup.assert_called_once()

    def test_changed_prepared_inputs_and_image_tags_fail_before_fixture_creation(self):
        from conceptflowai.operations import restore_drill as native

        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            source = root / "manifest.json"
            smoke.write_private_manifest(source, manifest())
            changed = deepcopy(manifest())
            changed["application_version"] = "0.2.0"
            with patch.object(native, "_DockerFixture") as fixture:
                with self.assertRaisesRegex(smoke.SmokeError, "SMOKE_EXACT_IMAGE_ID_REQUIRED"):
                    smoke.execute("conceptflowai-api:dev", source, root / "evidence.json")
                with (
                    patch.object(smoke, "prepare_manifest", return_value=changed),
                    self.assertRaisesRegex(smoke.SmokeError, "SMOKE_PREPARED_INPUTS_CHANGED"),
                ):
                    smoke.execute(IMAGE, source, root / "evidence.json")
            fixture.assert_not_called()

    def test_nonzero_start_retains_classified_failure_and_actual_exit_states(self):
        with tempfile.TemporaryDirectory() as temporary:
            report, fixture, evidence, _ = self._execute(
                temporary, start_status=1, inside_error="SMOKE_STATIC_CHANGED"
            )
        self.assertEqual(report["status"], "failed")
        self.assertEqual(report["code"], "SMOKE_STATIC_CHANGED")
        self.assertEqual(evidence["docker_start_exit_code"], 1)
        self.assertEqual(evidence["container_state"]["ExitCode"], 1)
        self.assertEqual(evidence["report"]["status"], "failed")
        fixture.cleanup.assert_called_once()

    def test_nonzero_start_cannot_pass_even_when_stdout_claims_success(self):
        with tempfile.TemporaryDirectory() as temporary:
            report, _, evidence, _ = self._execute(temporary, start_status=1)
        self.assertEqual(report["status"], "failed")
        self.assertEqual(report["code"], "SMOKE_CONTAINER_EXIT_INVALID")
        self.assertEqual(evidence["docker_start_exit_code"], 1)

    def test_unrecognized_failed_report_cannot_export_private_error_body(self):
        with tempfile.TemporaryDirectory() as temporary:
            report, _, evidence, _ = self._execute(
                temporary, start_status=1, inside_error="PRIVATE_VALUE_NEVER_EXPORT"
            )
        self.assertEqual(report["code"], "SMOKE_IMAGE_REPORT_INVALID")
        self.assertNotIn("PRIVATE_VALUE", json.dumps(evidence))

    def test_fixed_start_command_retains_nonzero_stdout_and_suppresses_stderr(self):
        fixture = Mock(
            environment={"DOCKER_HOST": "unix:///fixture.sock"}, deadline=time.monotonic() + 30
        )
        fixture.owned.return_value = True
        container = SimpleNamespace(identifier=CONTAINER)
        payload = smoke.canonical(
            {"format": smoke.FORMAT, "status": "failed", "code": "SMOKE_FAILED"}
        )
        with patch.object(
            smoke.subprocess, "run", return_value=Mock(returncode=1, stdout=payload)
        ) as run:
            status, output = smoke.start_attached(fixture, container, manifest())
        self.assertEqual((status, output), (1, payload))
        self.assertEqual(
            run.call_args.args[0],
            ["docker", "container", "start", "--attach", "--interactive", CONTAINER],
        )
        self.assertEqual(run.call_args.kwargs["input"], smoke.canonical(manifest()) + b"\n")
        self.assertIs(run.call_args.kwargs["stderr"], subprocess.DEVNULL)
        self.assertFalse(run.call_args.kwargs["check"])

    def test_start_stdout_bound_and_timeout_fail_without_raw_diagnostics(self):
        fixture = Mock(environment={}, deadline=time.monotonic() + 30)
        fixture.owned.return_value = True
        container = SimpleNamespace(identifier=CONTAINER)
        with (
            patch.object(
                smoke.subprocess,
                "run",
                return_value=Mock(returncode=1, stdout=b"x" * (smoke.MAX_REPORT_BYTES + 1)),
            ),
            self.assertRaisesRegex(smoke.SmokeError, "SMOKE_REPORT_LIMIT"),
        ):
            smoke.start_attached(fixture, container, manifest())
        with (
            patch.object(
                smoke.subprocess, "run", side_effect=subprocess.TimeoutExpired("private", 1)
            ),
            self.assertRaisesRegex(smoke.SmokeError, "SMOKE_START_TIMEOUT"),
        ):
            smoke.start_attached(fixture, container, manifest())

    def test_safe_diagnostics_never_include_messages_locals_or_full_paths(self):
        try:
            raise ValueError("private message and DSN must never be exported")
        except ValueError as error:
            diagnostic = smoke.failure_diagnostic(error)
        self.assertEqual(diagnostic["kind"], "ValueError")
        self.assertEqual(diagnostic["origin"]["file"], "test_image_smoke.py")
        self.assertEqual(
            diagnostic["origin"]["function"],
            "test_safe_diagnostics_never_include_messages_locals_or_full_paths",
        )
        self.assertTrue(smoke.valid_diagnostic(diagnostic))
        self.assertNotIn("private message", json.dumps(diagnostic))
        self.assertNotIn(str(Path(__file__).parent), json.dumps(diagnostic))
        invalid = deepcopy(diagnostic)
        invalid["origin"]["file"] = "/private/secret.py"
        self.assertFalse(smoke.valid_diagnostic(invalid))

    def test_native_safe_error_codes_are_preserved_without_raw_docker_output(self):
        from conceptflowai.operations import restore_drill as native

        with tempfile.TemporaryDirectory() as temporary:
            report, fixture, evidence, _ = self._execute(
                temporary, raw_error=native.NativeRestoreError("NATIVE_DOCKER_UNAVAILABLE")
            )
        self.assertEqual(report["status"], "failed")
        self.assertEqual(report["code"], "NATIVE_DOCKER_UNAVAILABLE")
        self.assertTrue(smoke.valid_diagnostic(evidence["diagnostic"]))
        fixture.cleanup.assert_called_once()


if __name__ == "__main__":
    unittest.main()
