"""No-Docker safety checks for the isolated integration harness."""

import importlib.util
import json
import os
import sys
import tempfile
import unittest
from copy import deepcopy
from pathlib import Path
from unittest.mock import patch


def module(name: str, filename: str):
    specification = importlib.util.spec_from_file_location(name, Path(__file__).with_name(filename))
    assert specification and specification.loader
    result = importlib.util.module_from_spec(specification)
    sys.modules[name] = result
    specification.loader.exec_module(result)
    return result


host = module("isolated_harness_host", "isolated_integration.py")
runner = module("isolated_harness_runner", "runner.py")
RUN_ID = "a" * 32


def beta_evidence():
    return {
        "format": "conceptflowai-beta-workload-v1",
        "status": "passed",
        "tenants": 3,
        "report_runs": 30,
        "runtime_workers": 2,
        "crud_operations": 100,
        "csv_data_rows": 200,
        "cross_actor_checks": 60,
        "cross_actor_denials": 60,
        "provider_calls": 0,
        "availability_claim": False,
        "elapsed_seconds": 100.5,
        "peak_process_tree_rss_bytes": 1024,
        "metrics": {
            name: {"count": count, "p50": 1.0, "p95": 2.0, "max": 3.0, "errors": 0}
            for name, count in (("crud_ms", 100), ("run_ms", 30), ("queue_age_ms", 30))
        },
    }


class SafetyTests(unittest.TestCase):
    def test_browser_iam_scope_is_explicit_and_leaves_normal_full_scope_unchanged(self):
        browser = host.bootstrap_steps(operations=True, profile="browser")
        self.assertEqual(len(browser), 14)
        self.assertEqual(
            [step for step, _ in browser if step.endswith("_attach")],
            ["api_attach", "artifact_worker_attach", "runtime_attach"],
        )
        self.assertFalse(any(name.startswith(("source_", "operations_")) for name, _ in browser))
        self.assertNotIn("conceptflowai-object-local-secret", json.dumps(browser))
        self.assertIn("$OBJECT_STORE_WORKER_SECRET_KEY", json.dumps(browser))
        self.assertEqual(len(host.bootstrap_steps(operations=True, profile="normal")), 20)
        with self.assertRaises(host.HarnessError):
            host.fixture_environment(
                RUN_ID, "browser"
            )  # IAM scope is not an integration test profile

    def test_beta_export_accepts_only_observed_numeric_schema_and_complete_pass_counts(self):
        document = beta_evidence()
        self.assertEqual(host.validate_beta_evidence(document), document)
        for mutate in (
            lambda doc: doc.update(private_url="postgresql://private"),
            lambda doc: doc.update(availability_claim=True),
            lambda doc: doc.update(provider_calls=1),
            lambda doc: doc.update(tenants=True),
            lambda doc: doc.update(report_runs=29),
            lambda doc: doc.update(status=[]),
            lambda doc: doc.update(elapsed_seconds=float("nan")),
            lambda doc: doc.update(elapsed_seconds=10**10000),
            lambda doc: doc["metrics"]["crud_ms"].update(errors=1),
            lambda doc: doc["metrics"]["run_ms"].update(p50=4),
            lambda doc: doc["metrics"]["queue_age_ms"].update(max="secret"),
        ):
            bad = deepcopy(document)
            mutate(bad)
            with self.assertRaisesRegex(host.HarnessError, "^HARNESS_BETA_EVIDENCE_INVALID$"):
                host.validate_beta_evidence(bad)
        partial = deepcopy(document)
        partial.update(
            status="failed",
            report_runs=0,
            tenants=0,
            crud_operations=0,
            cross_actor_checks=0,
            cross_actor_denials=0,
        )
        for value in partial["metrics"].values():
            value.update(count=0, p50=0, p95=0, max=0)
        self.assertEqual(host.validate_beta_evidence(partial)["status"], "failed")

    def test_beta_evidence_is_validated_privately_before_bounded_canonical_export(self):
        with tempfile.TemporaryDirectory() as directory:
            private = Path(directory) / "private.json"
            destination = Path(directory) / "public.json"
            private.write_text(json.dumps(beta_evidence()))
            self.assertEqual(host.export_beta_evidence(private, destination)["status"], "passed")
            self.assertEqual(destination.stat().st_mode & 0o777, 0o600)
            destination.unlink()
            for text in ('{"status":"passed","status":"failed"}', "x" * 65537):
                private.write_text(text)
                with self.assertRaises(host.HarnessError):
                    host.export_beta_evidence(private, destination)
                self.assertFalse(destination.exists())

    def test_database_profile_has_no_silo_or_iam_and_uses_a_fixed_test_file_allowlist(self):
        environment = host.fixture_environment(RUN_ID, "database")
        self.assertEqual(environment["CFA_BETA_WORKLOAD"], "0")
        arguments = runner.test_arguments(environment)
        self.assertEqual(arguments[: len(runner.DATABASE_TEST_FILES)], runner.DATABASE_TEST_FILES)
        self.assertIn("tests/integration/test_generated_artifact_trigger.py", arguments)
        self.assertIn("tests/integration/test_workflow_portability.py", arguments)
        self.assertIn("tests/integration/test_workflow_library.py", arguments)
        self.assertIn("tests/integration/test_workflow_lifecycle.py", arguments)
        self.assertIn("tests/integration/test_workflow_lifecycle_migration.py", arguments)
        self.assertIn("tests/integration/test_template_catalog.py", arguments)
        self.assertIn("tests/integration/test_workspace_purge.py", arguments)
        self.assertIn("tests/integration/test_source_polling.py", arguments)
        self.assertIn("tests/integration/test_connector_repository.py", arguments)
        for filename in (
            "test_delivery_api.py",
            "test_report_journey.py",
            "test_archived_report.py",
            "test_portable_report.py",
            "test_template_report.py",
            "test_global_report.py",
            "test_object_storage.py",
            "test_connection_journey.py",
        ):
            self.assertNotIn(f"tests/integration/{filename}", arguments)
        plan = host.plan(RUN_ID, "database")
        self.assertNotIn("silo", plan["images"])
        self.assertEqual(len(plan["containers"]), 3)
        self.assertEqual(len(plan["volumes"]), 2)
        self.assertEqual(plan["host_ports"], [])
        with (
            tempfile.TemporaryDirectory() as directory,
            patch.object(host, "Docker") as constructor,
            patch.object(host, "stage_context", return_value=[]),
            patch.object(
                host,
                "local_images",
                return_value={
                    "base": "sha256:" + "1" * 64,
                    "postgres": "sha256:" + "2" * 64,
                    "redis": "sha256:" + "3" * 64,
                },
            ),
            patch.object(host, "wait_ready"),
            patch.object(host, "bootstrap_silo", side_effect=AssertionError("IAM must not run")),
        ):
            docker = constructor.return_value
            docker.resources = []
            docker.require_owned.return_value = {"Id": "sha256:" + "1" * 64}
            docker.volume.side_effect = lambda role: host.Resource(
                "volume", f"cfa-it-{RUN_ID}-{role}", role
            )
            docker.container.side_effect = lambda role, *args, **kwargs: host.Resource(
                "container", f"cfa-it-{RUN_ID}-{role}", role
            )
            docker.command.return_value = "0"
            docker.cleanup.return_value = []
            evidence = Path(directory) / "evidence"
            self.assertEqual(
                host.execute(RUN_ID, evidence, "database"), 1
            )  # no fabricated test result
            summary = json.loads((evidence / "harness-summary.json").read_text())
            self.assertEqual(summary["phase"], "sanitized-evidence-export")
            self.assertEqual(
                [call.args[0] for call in docker.volume.call_args_list], ["pgdata", "redisdata"]
            )
            self.assertEqual(
                [call.args[0] for call in docker.container.call_args_list],
                ["postgres", "redis", "runner"],
            )

    def test_beta_profile_requires_explicit_flag_and_runs_only_the_fixed_beta_file(self):
        normal = host.fixture_environment(RUN_ID)
        self.assertEqual(normal["CFA_BETA_WORKLOAD"], "0")
        self.assertIn(
            "--ignore=tests/integration/test_beta_workload.py", runner.test_arguments(normal)
        )
        beta = host.fixture_environment(RUN_ID, "beta")
        self.assertEqual(beta["CFA_BETA_WORKLOAD"], "1")
        self.assertEqual(runner.test_arguments(beta)[0], "tests/integration/test_beta_workload.py")
        self.assertNotIn("tests/integration", runner.test_arguments(beta))
        self.assertEqual(host.plan(RUN_ID, "beta")["profile"], "beta")
        for environment in (
            normal | {"CFA_BETA_WORKLOAD": "1"},
            beta | {"CFA_BETA_WORKLOAD": "0"},
            normal | {"CFA_ISOLATED_PROFILE": "arbitrary-path"},
        ):
            with self.assertRaises(runner.HarnessError):
                runner.test_arguments(environment)
        with self.assertRaises(host.HarnessError):
            host.fixture_environment(RUN_ID, "arbitrary-path")

    def test_bootstrap_steps_use_only_loopback_and_keep_operations_opt_in(self):
        manual = host.bootstrap_steps()
        self.assertEqual(len(manual), 17)
        self.assertEqual(len(host.bootstrap_steps(operations=True)), 20)
        text = " ".join(command for _, command in manual)
        self.assertIn("http://127.0.0.1:9000", text)
        self.assertNotIn("objectstore:", text)
        self.assertNotIn("OPERATIONS", text)
        self.assertIn('"$OBJECT_STORE_CONNECTION_SECRET_KEY"', text)
        self.assertEqual(len({step for step, _ in manual}), 17)

    def test_beta_bootstrap_creates_only_the_three_used_identities(self):
        normal = host.bootstrap_steps(operations=True)
        self.assertEqual(len(normal), 20)
        for operations in (False, True):
            beta = host.bootstrap_steps(profile="beta", operations=operations)
            expected = [
                (step, command)
                for step, command in normal
                if not step.startswith(("source_", "operations_"))
            ]
            self.assertEqual(beta, expected)
            self.assertEqual(len(beta), 14)
            self.assertEqual(
                [step for step, _ in beta if step.endswith("_user")],
                ["api_user", "artifact_worker_user", "runtime_user"],
            )
            commands = " ".join(command for _, command in beta)
            self.assertNotIn("connection-policy.json", commands)
            self.assertNotIn("operations-policy.json", commands)
            self.assertNotIn("OBJECT_STORE_CONNECTION", commands)
            self.assertNotIn("OBJECT_STORE_OPERATIONS", commands)

    def test_bootstrap_rejects_arbitrary_profiles_before_docker_io(self):
        with (
            tempfile.TemporaryDirectory() as directory,
            patch.object(host, "Docker") as constructor,
        ):
            for profile in ("database", "arbitrary-path", "../beta"):
                with self.assertRaisesRegex(host.HarnessError, "^HARNESS_PROFILE_INVALID$"):
                    host.bootstrap_silo(
                        constructor.return_value,
                        host.Resource("container", f"cfa-it-{RUN_ID}-silo", "silo"),
                        Path(directory),
                        lambda *_: None,
                        profile=profile,
                    )
            constructor.return_value.require_owned.assert_not_called()
            constructor.return_value.command.assert_not_called()

    def test_execution_passes_the_explicit_profile_to_iam_bootstrap(self):
        for profile in ("normal", "beta"):
            with (
                self.subTest(profile=profile),
                tempfile.TemporaryDirectory() as directory,
                patch.object(host, "Docker") as constructor,
                patch.object(host, "stage_context", return_value=[]),
                patch.object(
                    host,
                    "local_images",
                    return_value={role: "sha256:" + "1" * 64 for role in host.IMAGES},
                ),
                patch.object(host, "wait_ready"),
                patch.object(
                    host, "bootstrap_silo", side_effect=host.HarnessError("HARNESS_TEST_STOP")
                ) as bootstrap,
            ):
                docker = constructor.return_value
                docker.resources = []
                docker.require_owned.return_value = {"Id": "sha256:" + "1" * 64}
                docker.volume.side_effect = lambda role: host.Resource(
                    "volume", f"cfa-it-{RUN_ID}-{role}", role
                )
                docker.container.side_effect = lambda role, *args, **kwargs: host.Resource(
                    "container", f"cfa-it-{RUN_ID}-{role}", role
                )
                docker.command.return_value = "0"
                docker.cleanup.return_value = []
                evidence = Path(directory) / "evidence"
                self.assertEqual(host.execute(RUN_ID, evidence, profile), 1)
                self.assertEqual(bootstrap.call_args.kwargs["profile"], profile)
                summary = json.loads((evidence / "harness-summary.json").read_text())
                self.assertEqual(summary["code"], "HARNESS_TEST_STOP")

    def test_bootstrap_timeout_reports_only_the_fixed_step_without_secret_output(self):
        docker = host.Docker(RUN_ID)
        silo = host.Resource("container", f"cfa-it-{RUN_ID}-silo", "silo")
        progress = []
        with (
            tempfile.TemporaryDirectory() as directory,
            patch.object(host.Docker, "require_owned"),
            patch.object(
                host.Docker,
                "command",
                side_effect=[
                    "",
                    host.HarnessError("HARNESS_DOCKER_COMMAND_TIMED_OUT"),
                ],
            ) as command,
            self.assertRaisesRegex(host.HarnessError, "^HARNESS_BOOTSTRAP_ALIAS_TIMED_OUT$"),
        ):
            host.bootstrap_silo(
                docker, silo, Path(directory), lambda step, state: progress.append((step, state))
            )
        self.assertEqual(progress, [("alias", "started")])
        self.assertLessEqual(command.call_args.kwargs["timeout"], 45)

    def test_docker_timeout_discards_partial_private_output(self):
        docker = host.Docker(RUN_ID)
        with (
            patch.object(
                host.subprocess,
                "run",
                side_effect=host.subprocess.TimeoutExpired(
                    "private arguments", 15, output=b"never-export-private-key"
                ),
            ),
            self.assertRaisesRegex(host.HarnessError, "^HARNESS_DOCKER_COMMAND_TIMED_OUT$"),
        ):
            docker.command(["container", "exec", "fixture"])

    def test_bootstrap_failure_classification_never_exports_provider_output(self):
        private = b"password=never-export postgresql://user:private@127.0.0.1/db"
        self.assertEqual(
            host.docker_failure_code(private + b" Unsupported action s3:GetBucketAcl"),
            "HARNESS_SILO_UNSUPPORTED_GET_BUCKET_ACL_ACTION",
        )
        self.assertEqual(
            host.docker_failure_code(private + b" unrelated provider failure"),
            "HARNESS_DOCKER_COMMAND_FAILED",
        )
        self.assertEqual(
            host.docker_failure_code(b"x" * 65_536 + b"Unsupported action s3:GetBucketAcl"),
            "HARNESS_DOCKER_COMMAND_FAILED",
        )

    def test_plan_never_invokes_subprocess(self):
        with patch("subprocess.run", side_effect=AssertionError("Docker must not run")):
            plan = host.plan(RUN_ID)
        self.assertEqual(plan["host_ports"], [])
        self.assertFalse(plan["docker_socket_in_runner"])
        self.assertIn("postgres=none", plan["network"])

    def test_environment_uses_only_private_loopback(self):
        environment = host.fixture_environment(RUN_ID)
        with patch.object(runner.Path, "exists", return_value=False):
            runner.validate_environment(environment)
        self.assertNotIn("55432", " ".join(environment.values()))
        self.assertEqual(environment["REDIS_URL"], "redis://127.0.0.1:56379/0")
        first = environment["SCHEDULER_DATABASE_URL"]
        self.assertNotEqual(first, host.fixture_environment(RUN_ID)["SCHEDULER_DATABASE_URL"])
        self.assertEqual(
            runner.DATABASE_ROLES["CONNECTOR_DATABASE_URL"], "conceptflowai_connector_worker"
        )
        self.assertNotEqual(
            environment["CONNECTOR_DATABASE_URL"],
            host.fixture_environment(RUN_ID)["CONNECTOR_DATABASE_URL"],
        )

    def test_development_database_or_docker_opt_in_rejected(self):
        for key, value in (
            (
                "MIGRATION_DATABASE_URL",
                "postgresql://conceptflowai:fixture@127.0.0.1:55432/conceptflowai",
            ),
            (
                "SCHEDULER_DATABASE_URL",
                "postgresql://conceptflowai:fixture@127.0.0.1:5432/conceptflowai",
            ),
            ("REDIS_URL", "redis://127.0.0.1:6379/0"),
            ("OBJECT_STORE_ENDPOINT", "http://objectstore:9000"),
            ("CFA_NATIVE_SILO_RESTORE", "1"),
        ):
            with self.subTest(key=key):
                environment = host.fixture_environment(RUN_ID) | {key: value}
                with self.assertRaises(runner.HarnessError):
                    runner.validate_environment(environment)

    def test_linux_worker_process_tool_is_required_before_bootstrap(self):
        with (
            patch.object(runner.Path, "exists", return_value=False),
            patch.object(runner.shutil, "which", return_value=None),
            self.assertRaisesRegex(runner.HarnessError, "HARNESS_PROCESS_TOOLS_MISSING"),
        ):
            runner.validate_environment(host.fixture_environment(RUN_ID))

    def test_private_environment_permissions_and_no_overwrite(self):
        with tempfile.TemporaryDirectory() as directory:
            complete = Path(directory) / "complete.env"
            host.write_private_environment(complete, host.fixture_environment(RUN_ID))
            self.assertIn("AWS_EC2_METADATA_DISABLED=true", complete.read_text())
            path = Path(directory) / "fixture.env"
            host.write_private_environment(path, {"PASSWORD": "fixture"})
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)
            with self.assertRaises(FileExistsError):
                host.write_private_environment(path, {})
            with self.assertRaises(host.HarnessError):
                host.write_private_environment(Path(directory) / "bad.env", {"PASSWORD": "x\ny"})

    def test_redacts_derived_database_urls_and_standalone_secrets(self):
        environment = host.fixture_environment(RUN_ID)
        secret = environment["POSTGRES_PASSWORD"]
        diagnostic = (
            environment["MIGRATION_DATABASE_URL"].replace(
                "/conceptflowai", "/conceptflowai_test_123"
            )
            + f" password={secret} secret={environment['OBJECT_STORE_SECRET_KEY']}"
        )
        safe = runner.redact(diagnostic, environment)
        self.assertNotIn(secret, safe)
        self.assertNotIn(environment["OBJECT_STORE_SECRET_KEY"], safe)
        self.assertNotIn("postgresql://", safe)

    def test_exact_resource_name_and_both_labels_required(self):
        resource = host.Resource("container", f"cfa-it-{RUN_ID}-runner", "runner")
        document = {
            "Name": "/" + resource.name,
            "Config": {
                "Labels": {
                    host.LABEL: RUN_ID,
                    host.ROLE_LABEL: "runner",
                }
            },
        }
        self.assertTrue(host.owned(document, resource, RUN_ID))
        document["Config"]["Labels"][host.LABEL] = "b" * 32
        self.assertFalse(host.owned(document, resource, RUN_ID))
        document["Config"]["Labels"][host.LABEL] = RUN_ID
        document["Name"] = "/development"
        self.assertFalse(host.owned(document, resource, RUN_ID))

    def test_base_alias_pins_resolved_identity_without_owning_shared_image(self):
        identifier = "sha256:" + "1" * 64
        alias = host.Resource(
            "image-tag", f"cfa-it-{RUN_ID}-base:temporary", "base-alias", identifier
        )
        document = {"Id": identifier, "RepoTags": [alias.name, "conceptflowai-api:dev"]}
        self.assertTrue(host.owned(document, alias, RUN_ID))
        self.assertFalse(host.owned(document | {"Id": "sha256:" + "2" * 64}, alias, RUN_ID))
        self.assertFalse(host.owned(document, alias, "b" * 32))
        docker = host.Docker(RUN_ID)
        docker.resources = [alias]
        with (
            patch.object(host.Docker, "inspect", side_effect=[document, None]),
            patch.object(host.Docker, "command") as command,
        ):
            self.assertEqual(docker.cleanup(), [])
        command.assert_called_once_with(["image", "rm", "--no-prune", alias.name], timeout=45)

    def test_base_alias_cleanup_refuses_last_tag(self):
        alias = host.Resource(
            "image-tag", f"cfa-it-{RUN_ID}-base:temporary", "base-alias", "sha256:" + "1" * 64
        )
        docker = host.Docker(RUN_ID)
        docker.resources = [alias]
        with (
            patch.object(
                host.Docker,
                "inspect",
                return_value={"Id": alias.identifier, "RepoTags": [alias.name]},
            ),
            patch.object(host.Docker, "command") as command,
        ):
            self.assertEqual(docker.cleanup(), [alias.name])
        command.assert_not_called()

    def test_one_cleanup_deadline_caps_every_subprocess(self):
        docker = host.Docker(RUN_ID)
        docker.cleanup_deadline = 100
        with (
            patch.object(host.time, "monotonic", return_value=98.5),
            patch.object(host.subprocess, "run") as command,
        ):
            command.return_value.returncode = 0
            command.return_value.stdout = b""
            docker.command(["volume", "ls"], timeout=45)
        self.assertEqual(command.call_args.kwargs["timeout"], 1.5)
        with (
            patch.object(host.time, "monotonic", return_value=100),
            patch.object(host.subprocess, "run") as command,
            self.assertRaises(host.HarnessError),
        ):
            docker.command(["volume", "ls"])
        command.assert_not_called()

    def test_bind_mount_anonymous_volume_or_port_rejected(self):
        baseline = {"HostConfig": {"NetworkMode": "none"}, "Mounts": []}
        host.validate_container(baseline, network="none", mounts={})
        cases = [
            {"HostConfig": {"NetworkMode": "bridge"}, "Mounts": []},
            {"HostConfig": {"NetworkMode": "none", "PortBindings": {"5432/tcp": []}}},
            {"HostConfig": {"NetworkMode": "none", "Binds": ["/project:/app"]}},
            baseline
            | {
                "Mounts": [
                    {"Type": "volume", "Name": "anonymous", "Destination": "/data", "RW": True}
                ]
            },
            baseline | {"Mounts": [{"Type": "bind", "Source": "/var/run/docker.sock", "RW": True}]},
        ]
        for document in cases:
            with self.subTest(document=document), self.assertRaises(host.HarnessError):
                host.validate_container(document, network="none", mounts={})

    def test_context_excludes_local_env_and_dependencies(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "root"
            destination = Path(directory) / "context"
            for name in host.CONTEXT_FILES:
                path = root / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text("fixture")
            for name in host.CONTEXT_ROOTS:
                (root / name).mkdir(exist_ok=True)
            for name in (
                "src/.env.private",
                "packages/node_modules/secret.pem",
                "apps/web/package.json",
                "apps/web/dist/index.html",
                ".env",
                ".git/config",
            ):
                path = root / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text("never-copy")
            (root / "src/example.py").write_text("pass\n")
            copied = host.stage_context(destination, root=root)
            self.assertIn("src/example.py", copied)
            self.assertIn("hatch_build.py", copied)
            self.assertFalse(any("node_modules" in name or ".env" in name for name in copied))
            self.assertFalse(any(name.startswith("apps/") for name in copied))
            (root / "src/link.py").symlink_to(root / ".env")
            with self.assertRaises(host.HarnessError):
                host.stage_context(Path(directory) / "second", root=root)

    def test_runner_build_reuses_base_image_assets_before_the_noneditable_install(self):
        dockerfile = Path(__file__).with_name("runner.Dockerfile").read_text()
        install = dockerfile.index("uv sync --locked --group dev --no-editable")
        before_install = dockerfile[:install]
        copied = [
            argument
            for line in before_install.splitlines()
            if line.startswith("COPY ")
            for argument in line.split()[1:-1]
        ]
        self.assertIn("hatch_build.py", host.CONTEXT_FILES)
        self.assertIn("hatch_build.py", copied)
        self.assertIn("COPY infra ./infra", before_install)
        self.assertIn("mkdir -p apps/web", before_install)
        self.assertIn("cp -R /app/web apps/web/dist", before_install)
        self.assertNotIn("apps", host.CONTEXT_ROOTS)
        self.assertFalse(any(name.startswith("apps/") for name in host.CONTEXT_FILES))

    def test_cleanup_does_not_remove_unowned_resource(self):
        docker = host.Docker(RUN_ID)
        resource = host.Resource("container", f"cfa-it-{RUN_ID}-runner", "runner")
        docker.resources = [resource]
        with (
            patch.object(host.Docker, "inspect", return_value={"Name": resource.name}),
            patch.object(host.Docker, "command") as command,
        ):
            self.assertEqual(docker.cleanup(), [resource.name])
            command.assert_not_called()

    def test_cleanup_reports_unavailable_daemon(self):
        docker = host.Docker(RUN_ID)
        resource = host.Resource("volume", f"cfa-it-{RUN_ID}-pgdata", "pgdata")
        docker.resources = [resource]
        with patch.object(host.Docker, "command", side_effect=host.HarnessError("unavailable")):
            self.assertEqual(docker.cleanup(), [resource.name])

    def test_native_restore_and_oidc_are_explicitly_excluded(self):
        self.assertIn(
            "--ignore=tests/integration/test_native_silo_restore.py", runner.TEST_ARGUMENTS
        )
        self.assertIn("--ignore=tests/integration/test_local_oidc.py", runner.TEST_ARGUMENTS)
        self.assertEqual(runner.TEST_ARGUMENTS[2], "integration and not oidc")


if __name__ == "__main__":
    # These tests must remain offline and must never invoke real Docker.
    with patch.dict(os.environ, {"CFA_NATIVE_SILO_RESTORE": "0", "CFA_TEST_OIDC": "0"}):
        unittest.main()
