"""Exercise the launcher with real Compose config and no engine writes."""

import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
DIGEST = "sha256:" + "0" * 64
REVISION_LABEL = "org.conceptflowai.openai-key-revision"
RELOAD_SERVICES = ("api", "runtime", "planning", "web")
DOCKER_SHIM = """
import json
import os
import subprocess
import sys
from pathlib import Path

args = sys.argv[1:]
docker = json.loads(os.environ['FIXTURE_DOCKER'])
trace = Path('docker.jsonl')
with trace.open('a') as log:
    print(json.dumps(args), file=log)

if args[0] == 'compose' and 'config' in args:
    os.execvp(docker[0], docker + args)
if args[:2] == ['image', 'inspect']:
    if os.environ['FIXTURE_IMAGES_PRESENT'] == 'false':
        sys.exit('image is missing')
    if '--format' in args:
        print(os.environ['FIXTURE_IMAGE_ID'])
elif args[0] == 'build' or (args[0] == 'compose' and 'build' in args):
    pass
elif args[0] == 'compose' and 'up' in args:
    config_command = docker + args[:args.index('up')] + ['config', '--format', 'json']
    Path('startup.json').write_bytes(subprocess.check_output(config_command))
elif args[0] == 'compose' and ('rm' in args or 'down' in args):
    pass
else:
    sys.exit(f'unexpected Docker command: {args}')
"""


def main() -> None:
    docker, *docker_args = sys.argv[1:] or ["docker"]
    docker_path = shutil.which(docker)
    assert docker_path is not None
    with tempfile.TemporaryDirectory() as temp:
        fixture = Path(temp)
        compose_dir = fixture / "infra/compose"
        compose_dir.mkdir(parents=True)
        for name in (
            "dev.sh",
            "contributor.yml",
            "contributor-python.yml",
            "contributor-ai-node.yml",
            "development.yml",
        ):
            shutil.copy2(ROOT / "infra/compose" / name, compose_dir)
        launcher = compose_dir / "dev.sh"
        shim = fixture / "docker"
        shim.write_text(f"#!{sys.executable}\n{DOCKER_SHIM}")
        shim.chmod(0o755)
        environment = {
            **os.environ,
            "PATH": f"{fixture}{os.pathsep}{os.environ['PATH']}",
            "COMPOSE_PROFILES": "",
            "FIXTURE_DOCKER": json.dumps([docker_path, *docker_args]),
            "FIXTURE_IMAGE_ID": DIGEST,
            "FIXTURE_IMAGES_PRESENT": "true",
        }
        for variable in (
            "CFA_DEV_AI_NODE_MODEL",
            "CFA_DEV_RELOAD",
            "OPENAI_API_KEY",
            "PLANNING_ENABLED",
            "PLANNING_EXTERNAL_PROCESSING_ALLOWED",
        ):
            environment.pop(variable, None)

        dotenv = fixture / ".env"
        trace = fixture / "docker.jsonl"
        startup = fixture / "startup.json"

        def run(*args: str) -> tuple[list[list[str]], dict[str, Any]]:
            trace.unlink(missing_ok=True)
            result = subprocess.run(
                [launcher, *args], cwd=fixture, env=environment, capture_output=True, check=True
            )
            rendered = startup.read_text()
            for secret in (b"fixture-key-a", b"fixture-key-b", b"fixture-shell-key"):
                assert secret not in result.stdout + result.stderr + rendered.encode()
            commands = [json.loads(line) for line in trace.read_text().splitlines()]
            startup_commands = [
                command for command in commands if command[0] == "compose" and "up" in command
            ]
            assert len(startup_commands) == 1
            assert "--remove-orphans" in startup_commands[0]
            assert not any("--force-recreate" in command for command in commands)
            return commands, json.loads(rendered)

        dotenv.write_text("OPENAI_API_KEY='fixture-key-a'\n")
        commands, original = run("up-python")
        assert any(command[0] == "build" for command in commands)
        assert any(command[-3:] == ["build", "web", "sandbox"] for command in commands)
        assert original["services"]["sandbox"]["environment"]["SANDBOX_IMAGE_DIGEST"] == DIGEST
        first_revision = original["services"]["planning"]["labels"][REVISION_LABEL]
        assert len(first_revision) == 64

        def api_args(config: dict[str, Any]) -> list[str]:
            api = config["services"]["api"]
            program, flags, script, separator, uvicorn, *arguments = api["command"]
            assert uvicorn == "uvicorn"
            return json.loads(
                subprocess.check_output(
                    [
                        program,
                        flags,
                        script.replace("$$", "$"),
                        separator,
                        sys.executable,
                        "-c",
                        "import json,sys; print(json.dumps(sys.argv[1:]))",
                        *arguments,
                    ],
                    env={**environment, "CFA_DEV_RELOAD": api["environment"]["CFA_DEV_RELOAD"]},
                )
            )

        for name in RELOAD_SERVICES:
            assert original["services"][name]["environment"]["CFA_DEV_RELOAD"] == "true"
        assert api_args(original)[-3:] == ["--reload", "--reload-dir", "/workspace/src"]

        dotenv.write_text('OPENAI_API_KEY="fixture-key-a"\n# unrelated edit\n')
        commands, repeated = run("up-python", "--wait-timeout", "30", "--no-build")
        assert all("build" not in command for command in commands)
        assert commands[-1][-3:] == ["--wait-timeout", "30", "--no-build"]
        assert repeated == original

        dotenv.write_text('OPENAI_API_KEY="fixture-key-a"\nCFA_DEV_RELOAD=false\n')
        _, quiet = run("up-python", "--no-build")
        for name in RELOAD_SERVICES:
            assert quiet["services"][name]["environment"]["CFA_DEV_RELOAD"] == "false"
        assert quiet["services"]["runtime"]["stop_signal"] == "SIGINT"
        assert api_args(quiet) == api_args(original)[:-3]
        assert quiet["services"]["planning"]["labels"][REVISION_LABEL] == first_revision

        environment["CFA_DEV_AI_NODE_MODEL"] = "fixture-dated-model"
        _, quiet_ai = run("up-python", "--no-build")
        runtime = quiet_ai["services"]["runtime"]
        assert runtime["environment"]["CFA_DEV_RELOAD"] == "false"
        assert runtime["stop_signal"] == "SIGINT"
        assert runtime["secrets"][0]["source"] == "openai_api_key"
        del environment["CFA_DEV_AI_NODE_MODEL"]

        environment["CFA_DEV_RELOAD"] = "true"
        _, restored = run("up-python", "--no-build")
        assert restored == original
        del environment["CFA_DEV_RELOAD"]

        dotenv.write_text("OPENAI_API_KEY=fixture-key-b\n")
        _, rotated = run("up-python", "--no-build")
        assert rotated["services"]["planning"]["labels"][REVISION_LABEL] != first_revision
        assert rotated["services"]["api"] == original["services"]["api"]

        environment["OPENAI_API_KEY"] = "fixture-shell-key"
        commands, plain = run("up", "--no-build")
        assert all("build" not in command for command in commands)
        assert "sandbox" not in plain["services"]
        assert plain["services"]["planning"]["labels"][REVISION_LABEL] not in (
            first_revision,
            rotated["services"]["planning"]["labels"][REVISION_LABEL],
        )
        assert not any("rm" in command for command in commands)

        dotenv.write_text("PLANNING_ENABLED=false\n")
        commands, disabled = run("up-python", "--no-build")
        assert "planning" not in disabled["services"]
        assert commands[-2][-6:] == ["--profile", "openai", "rm", "--stop", "--force", "planning"]

        trace.unlink()
        subprocess.run([launcher, "down"], cwd=fixture, env=environment, check=True)
        assert json.loads(trace.read_text())[-6:] == [
            "--profile",
            "openai",
            "--profile",
            "checks",
            "down",
            "--remove-orphans",
        ]

        environment["FIXTURE_IMAGES_PRESENT"] = "false"
        trace.unlink()
        failure = subprocess.run(
            [launcher, "up-python", "--no-build"],
            cwd=fixture,
            env=environment,
            capture_output=True,
            check=False,
        )
        assert failure.returncode != 0
        assert b"Rerun without --no-build" in failure.stderr
        assert '"up"' not in trace.read_text()
    print("Contributor launcher checks passed.")


if __name__ == "__main__":
    main()
