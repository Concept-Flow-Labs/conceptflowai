"""Exercise a freshly pip-installed wheel and its workers outside the checkout."""

from __future__ import annotations

import json
import os
import selectors
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit
from uuid import uuid4

import httpx

from conceptflowai.sandbox import source_hash
from conceptflowai.standalone.sandbox import NativeRunner
from conceptflowai.workflows.documents import empty_definition


class LocalApp:
    def __init__(self, client: httpx.Client, origin: httpx.URL) -> None:
        self.client = client
        self.origin = origin

    def request(self, method: str, target: str, status: int, **kwargs: Any) -> httpx.Response:
        url = self.origin.join(target)
        if url.scheme != self.origin.scheme or url.netloc != self.origin.netloc:
            raise RuntimeError("The local application returned a foreign URL")
        # Browsers send Secure cookies to localhost. Model that exception only
        # for the disposable origin and keep credentials out of assertion output.
        headers = dict(kwargs.pop("headers", {}))
        headers["Cookie"] = "; ".join(
            f"{cookie.name}={cookie.value}" for cookie in self.client.cookies.jar
        )
        if method == "POST":
            headers.update({"Origin": str(self.origin), "Idempotency-Key": uuid4().hex})
        response = self.client.request(method, url, headers=headers, **kwargs)
        if response.status_code != status:
            raise RuntimeError(
                f"{method} {url.path}: expected {status}, got {response.status_code}"
            )
        return response

    def login(self) -> str:
        redirect = self.request("GET", "/api/v1/auth/login", 303).headers["location"]
        form = self.request("GET", redirect, 200)
        assert 'name="password"' in form.text
        assert "The default username is" not in form.text and "conceptflowai login" not in form.text
        font_url = "/app/assets/space-grotesk-latin-wght-normal.woff2"
        assert f'url("{font_url}")' in form.text
        font = self.request("GET", font_url, 200)
        assert font.headers["content-type"] == "font/woff2" and font.content.startswith(b"wOF2")
        state = parse_qs(urlsplit(redirect).query)["state"][0]
        callback = self.request(
            "POST",
            "/api/v1/local-auth/login",
            303,
            data={"state": state, "username": "admin", "password": "admin"},
        )
        self.request("GET", callback.headers["location"], 303)
        session = self.request("GET", "/api/v1/auth/session", 200).json()
        self.client.headers["X-CSRF-Token"] = session["csrf_token"]
        (workspace,) = self.request("GET", "/api/v1/workspaces", 200).json()
        assert workspace["role"] == "owner"
        return str(workspace["id"])

    def wait_for(self, path: str, state: str, pending: set[str]) -> dict[str, Any]:
        deadline = time.monotonic() + 60
        while time.monotonic() < deadline:
            item: dict[str, Any] = self.request("GET", path, 200).json()
            if item["state"] == state:
                return item
            if item["state"] not in pending:
                raise RuntimeError(f"{path} ended in state {item['state']}")
            time.sleep(0.25)
        raise RuntimeError(f"Timed out waiting for {path} to reach {state}")

    def run_function_download(self, workspace: str) -> None:
        graph = empty_definition(uuid4(), "Download check")
        source = 'def main(inputs):\n    return {"filename": "output.txt", "content": "Ready"}'
        graph["entry_node_id"] = "output"
        graph["policy"]["max_attempts"] = 1
        graph["nodes"] = [
            {
                "id": "output",
                "type": "python.function",
                "type_version": "1.0.0",
                "label": "Output",
                "inputs": {"value": {"source": "input", "pointer": ""}},
                "config": {
                    "source": source,
                    "approved_source_hash": source_hash(source),
                    "input_schema": graph["input_schema"],
                    "output_schema": {
                        "type": "object",
                        "properties": {
                            "filename": {"type": "string"},
                            "content": {"type": "string"},
                        },
                        "required": ["filename", "content"],
                        "additionalProperties": False,
                    },
                },
            }
        ]
        graph["outputs"] = {"result": {"source": "node", "node_id": "output", "pointer": "/value"}}
        graph["ui"] = {"result_download_format": "file"}
        published, path = self.publish_and_run(workspace, graph, {})
        assert published["definition"]["ui"]["result_download_format"] == "file"
        assert self.request("GET", path + "/result/json", 200).json()["content"] == "Ready"
        assert self.request("GET", path + "/result/pdf", 200).content.startswith(b"%PDF-")
        file = self.request("GET", path + "/result/file", 200)
        assert file.headers["content-disposition"] == 'attachment; filename="output.txt"'
        assert file.content == b"Ready"
        print("Published Python workflow completed and all three result downloads passed.")

    def publish_and_run(
        self, workspace: str, graph: dict[str, Any], inputs: dict[str, Any]
    ) -> tuple[dict[str, Any], str]:
        created = self.request(
            "POST",
            f"/api/v1/workspaces/{workspace}/workflows",
            201,
            json={"name": graph["name"], "definition": graph},
        )
        workflow = "/api/v1/workflows/" + created.json()["workflow"]["id"]
        published = self.request(
            "POST", workflow + "/publish", 201, headers={"If-Match": created.headers["etag"]}
        ).json()
        run = self.request(
            "POST",
            workflow + "/runs",
            202,
            json={"revision": published["revision"], "inputs": inputs},
        ).json()
        path = "/api/v1/runs/" + run["id"]
        self.wait_for(path, "SUCCEEDED", {"ACCEPTED", "RUNNING", "QUEUED"})
        return published, path

    def check_retired_reports(self, workspace: str) -> None:
        assert self.request("GET", "/api/v1/templates", 200).json() == []
        fixture = (
            Path(__file__).resolve().parents[2]
            / "tests/fixtures/workflow_templates/csv-sales-totals.v1.0.0.json"
        )
        package = json.loads(fixture.read_text())
        retired = self.request(
            "POST",
            "/api/v1/templates/4e9e88f0-62d2-5d39-9260-fc675b31d31c/instantiate",
            404,
            json={
                "workspace_id": workspace,
                "name": "Wheel check",
                "reviewed_hash": package["document_hash"],
            },
        )
        assert retired.json()["error"]["code"] == "TEMPLATE_NOT_FOUND"
        response = self.request(
            "POST",
            f"/api/v1/workspaces/{workspace}/workflows",
            422,
            json={"name": "Retired report", "definition": package["definition"]},
        )
        assert response.json()["error"]["code"] == "WORKFLOW_NODE_RETIRED"


def compile_graph(launcher: Path, directory: Path) -> dict[str, Any]:
    project = directory / "workflow.py"
    project.write_text(
        """from conceptflowai.sdk import Workflow
workflow = Workflow(
    "wheel/map", name="Field mapping check",
    input_schema={
        "type": "object",
        "properties": {"label": {"type": "string"}, "count": {"type": "integer"}},
        "required": ["label", "count"],
        "additionalProperties": False,
    },
).map_fields("rename", fields={"name": "label"})
""",
        encoding="utf-8",
    )
    compiled = directory / "workflow.json"
    with compiled.open("w", encoding="utf-8") as output:
        subprocess.run(
            [str(launcher), "workflow", "compile", str(project)],
            cwd=directory,
            stdout=output,
            check=True,
            timeout=15,
        )
    checked = subprocess.run(
        [str(launcher), "workflow", "validate", str(compiled)],
        cwd=directory,
        capture_output=True,
        check=True,
        timeout=15,
    )
    assert json.loads(checked.stdout) == {"valid": True, "issues": []}
    print("Installed workflow SDK compiled and validated the graph.")
    graph: dict[str, Any] = json.loads(compiled.read_text(encoding="utf-8"))
    return graph


def smoke(directory: Path) -> None:
    launcher = Path(sys.executable).with_name("conceptflowai")
    graph = compile_graph(launcher, directory)
    app_home = directory / "app"
    descriptor = os.open(directory / ".env", os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
        stream.write(f"DATABASE_URL={os.environ['CFA_SMOKE_DATABASE_URL']}\n")
    subprocess.run(
        [str(launcher), "init-db", "--home", str(app_home)],
        cwd=directory,
        check=True,
        timeout=120,
    )
    command = [
        str(launcher),
        "start",
        "--home",
        str(app_home),
        "--port",
        "0",
        "--no-browser",
        "--json",
    ]
    if sys.platform == "darwin":
        command.extend(["--python", "required"])
    process = subprocess.Popen(
        command,
        cwd=directory,
        env={"PATH": os.defpath, "LANG": "C", "TMPDIR": str(directory)},
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        text=True,
    )
    try:
        assert process.stdout is not None
        with selectors.DefaultSelector() as selector:
            selector.register(process.stdout, selectors.EVENT_READ)
            if not selector.select(timeout=120):
                raise RuntimeError("Installed application timed out during startup")
            line = process.stdout.readline()
        if not line:
            raise RuntimeError("Installed application exited before becoming ready")
        ready = json.loads(line)
        assert ready["state"] == "ready" and ready["home"] == str(app_home)
        status = subprocess.run(
            [str(launcher), "status", "--home", str(app_home)],
            cwd=directory,
            capture_output=True,
            check=True,
            timeout=15,
        )
        current = json.loads(status.stdout)
        assert current["state"] == "ready" and current["url"] == ready["url"]
        url = httpx.URL(ready["url"])
        assert url.scheme == "http" and url.host == "localhost" and url.port and url.path == "/app/"
        origin = httpx.URL(f"http://localhost:{url.port}")
        with httpx.Client(trust_env=False, timeout=15) as client:
            app = LocalApp(client, origin)
            assert "text/html" in app.request("GET", "/app/", 200).headers["Content-Type"]
            workspace = app.login()
            app.check_retired_reports(workspace)
            _, mapping_run = app.publish_and_run(workspace, graph, {"label": "record", "count": 3})
            assert app.request("GET", mapping_run + "/result/json", 200).json() == {
                "name": "record"
            }
            if ready["python"]:
                app.run_function_download(workspace)
        if ready["python"]:
            runner = NativeRunner(directory / "function-check")
            result = runner.execute(
                "def main(inputs):\n    return inputs['value'] * 2", {"value": 21}
            )
            assert result == 42
            print("Isolated Python runner returned 42.")
        else:
            print("Host confinement unavailable. The Python runner check was skipped.")
        print(f"CPython {sys.version.split()[0]}: authenticated Map Fields workflow passed.")
    finally:
        if process.poll() is None:
            process.terminate()
        try:
            process.wait(timeout=90)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()
            raise
        if process.stdout is not None:
            process.stdout.close()
    if process.returncode:
        raise RuntimeError(
            f"Installed application shutdown failed with exit code {process.returncode}"
        )


if __name__ == "__main__":
    # Short, private paths also fit PostgreSQL's Unix socket filename limits.
    with tempfile.TemporaryDirectory(prefix="cfa-smoke-", dir=Path("/tmp").resolve()) as temp:
        smoke(Path(temp))
