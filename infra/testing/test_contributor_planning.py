"""Check the contributor planning configuration without an engine or provider call."""

import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
DIGEST = "sha256:" + "0" * 64
FIXTURE_KEY = "unused-contributor-test-key"


def main() -> None:
    with tempfile.TemporaryDirectory() as temp:
        dotenv = Path(temp) / ".env"
        command = [
            *(sys.argv[1:] or ["docker"]),
            "compose",
            "--env-file",
            str(dotenv),
            "-f",
            "infra/compose/contributor.yml",
            "-f",
            "infra/compose/contributor-python.yml",
            "--profile",
            "identity",
        ]
        environment = {
            **os.environ,
            "COMPOSE_PROFILES": "",
            "CFA_SANDBOX_IMAGE_ID": DIGEST,
        }
        environment.pop("OPENAI_API_KEY", None)
        environment.pop("PLANNING_ENABLED", None)
        dotenv.write_text("")
        inactive = json.loads(
            subprocess.check_output(
                [*command, "config", "--format", "json"], cwd=ROOT, env=environment
            )
        )
        assert "planning" not in inactive["services"]
        assert not inactive["services"]["api"]["environment"]["OPENAI_API_KEY"]

        dotenv.write_text(f"OPENAI_API_KEY={FIXTURE_KEY}\nPLANNING_ENABLED=false\n")
        rendered = subprocess.check_output(
            [*command, "--profile", "openai", "config", "--format", "json"],
            cwd=ROOT,
            env=environment,
            text=True,
        )
        assert FIXTURE_KEY not in rendered
        active = json.loads(rendered)
        api = active["services"]["api"]
        worker = active["services"]["planning"]
        assert api["environment"]["OPENAI_API_KEY"] == "worker-only"
        assert "OPENAI_API_KEY" not in worker["environment"]
        assert api["environment"]["PLANNING_ENABLED"] == worker["environment"]["PLANNING_ENABLED"]
        assert worker["environment"]["PLANNING_ENABLED"] == "false"
        assert worker["environment"]["SANDBOX_IMAGE_DIGEST"] == DIGEST
        assert {name for name, service in active["services"].items() if service.get("secrets")} == {
            "planning"
        }
        assert active["secrets"]["openai_api_key"]["environment"] == "OPENAI_API_KEY"
    print("Contributor planning configuration passed.")


if __name__ == "__main__":
    main()
