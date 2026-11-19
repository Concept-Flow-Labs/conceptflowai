"""Fresh loopback-only Silo IAM action probe; no development service access."""

import json
import logging
import secrets
import subprocess
import tempfile
import time
from pathlib import Path
from typing import cast
from uuid import uuid4

import boto3
from botocore.config import Config
from botocore.exceptions import ClientError

from conceptflowai.artifacts.storage import S3Storage
from conceptflowai.operations import restore_drill as native

ROOT = Path(__file__).resolve().parents[2]


def classify_failure(output: bytes) -> str:
    lowered = output.lower()
    if b"s3:getbucketacl" in lowered and any(
        token in lowered for token in (b"unsupported", b"invalid action", b"not supported")
    ):
        return "SILO_UNSUPPORTED_GET_BUCKET_ACL_ACTION"
    return "SILO_POLICY_COMMAND_FAILED"


def main() -> int:
    logging.disable(logging.CRITICAL)
    identifier = uuid4().hex
    fixture = native._DockerFixture(identifier, time.monotonic() + 180)
    evidence: dict[str, object] = {"probe_id": identifier, "status": "failed"}
    clients = []
    try:
        image, _, _ = native._image(fixture)
        volume = fixture.create("volume", "policy-probe-data")
        server, admin = native._server(
            fixture,
            image,
            "policy-probe",
            volume,
            "cfa" + secrets.token_hex(10),
            secrets.token_urlsafe(40),
        )
        clients.append(admin)
        fixture.raw_command(
            [
                "container",
                "exec",
                server.identifier,
                "/bin/sh",
                "-ec",
                'mcli alias set proof http://127.0.0.1:9000 "$MINIO_ROOT_USER" '
                '"$MINIO_ROOT_PASSWORD" >/dev/null',
            ]
        )
        bucket = "conceptflowai-test-" + identifier
        admin.create_bucket(Bucket=bucket)
        admin.put_bucket_versioning(Bucket=bucket, VersioningConfiguration={"Status": "Enabled"})
        key = f"artifacts/{uuid4()}/{uuid4()}"
        version = admin.put_object(Bucket=bucket, Key=key, Body=b"synthetic")["VersionId"]
        policy_results = {}
        with tempfile.TemporaryDirectory(prefix="cfa-silo-policy-") as directory:
            temporary = Path(directory)
            temporary.chmod(0o700)
            for kind in ("connection", "operations"):
                document = json.loads(
                    (ROOT / "infra/compose/object-store" / f"{kind}-policy.json").read_text()
                )
                for mode in ("original", "without-acl-action"):
                    policy = json.loads(json.dumps(document))
                    if mode != "original":
                        for statement in policy["Statement"]:
                            statement["Action"] = [
                                action
                                for action in statement["Action"]
                                if action != "s3:GetBucketAcl"
                            ]
                    path = temporary / "policy.json"
                    path.write_text(json.dumps(policy))
                    fixture.command(
                        ["container", "cp", str(path), server.identifier + ":/probe-policy.json"]
                    )
                    if not fixture.owned(server):
                        raise native.NativeRestoreError("NATIVE_RESOURCE_OWNERSHIP_FAILED")
                    result = subprocess.run(
                        [
                            "docker",
                            "container",
                            "exec",
                            server.identifier,
                            "mcli",
                            "admin",
                            "policy",
                            "create",
                            "proof",
                            f"proof-{kind}",
                            "/probe-policy.json",
                        ],
                        capture_output=True,
                        timeout=15,
                        check=False,
                        env=fixture.environment,
                    )
                    policy_results[kind + ":" + mode] = (
                        "accepted"
                        if result.returncode == 0
                        else classify_failure(result.stdout + result.stderr)
                    )
                user, secret = "cfa" + secrets.token_hex(8), secrets.token_urlsafe(30)
                fixture.raw_command(
                    [
                        "container",
                        "exec",
                        "--env=PROBE_USER",
                        "--env=PROBE_SECRET",
                        server.identifier,
                        "/bin/sh",
                        "-ec",
                        'mcli admin user add proof "$PROBE_USER" "$PROBE_SECRET" >/dev/null\n'
                        f"mcli admin policy attach proof proof-{kind} "
                        '--user "$PROBE_USER" >/dev/null',
                    ],
                    environment={"PROBE_USER": user, "PROBE_SECRET": secret},
                )
                client = boto3.client(
                    "s3",
                    endpoint_url="http://127.0.0.1:9000",
                    region_name="us-east-1",
                    aws_access_key_id=user,
                    aws_secret_access_key=secret,
                    config=Config(
                        signature_version="s3v4", retries={"total_max_attempts": 1}, proxies={}
                    ),
                )
                endpoint = cast(native._S3Internals, client)._endpoint
                endpoint.http_session.close()
                endpoint.http_session = native._DockerLoopbackSession(fixture, server)
                clients.append(client)
                storage = S3Storage("http://127.0.0.1:9000", "us-east-1", bucket, user, secret)
                storage._client.close()
                storage._client = client
                storage.check_ready()
                policy_results[kind + ":private-readiness"] = "passed"
                try:
                    client.get_object(Bucket=bucket, Key=key, VersionId=version)
                except ClientError as error:
                    assert error.response["ResponseMetadata"]["HTTPStatusCode"] == 403
                else:
                    raise RuntimeError("unexpected object-read permission")
                policy_results[kind + ":object-read-denied"] = True
                if kind == "connection":
                    try:
                        client.delete_object(Bucket=bucket, Key=key, VersionId=version)
                    except ClientError as error:
                        assert error.response["ResponseMetadata"]["HTTPStatusCode"] == 403
                    else:
                        raise RuntimeError("unexpected source delete permission")
                    policy_results[kind + ":version-delete-denied"] = True
        evidence.update(status="passed", policies=policy_results)
    except Exception as error:
        evidence["code"] = (
            error.code
            if isinstance(error, native.NativeRestoreError)
            else "SILO_POLICY_PROBE_FAILED"
        )
    finally:
        for client in clients:
            client.close()
        evidence["resources_removed"] = fixture.cleanup()
        if not evidence["resources_removed"]:
            evidence["status"] = "failed"
    path = Path(f"/private/tmp/cfa-silo-policy-probe-{identifier}.json")
    native._write_evidence(path, evidence)
    print(json.dumps(evidence, sort_keys=True))
    return 0 if evidence["status"] == "passed" else 1


if __name__ == "__main__":
    raise SystemExit(main())
