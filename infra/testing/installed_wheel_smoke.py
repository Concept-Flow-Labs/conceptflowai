"""Exercise a freshly pip-installed wheel and its workers outside the checkout."""

from __future__ import annotations

import hashlib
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
        assert published["definition"]["ui"]["result_download_format"] == "file"
        run = self.request(
            "POST", workflow + "/runs", 202, json={"revision": published["revision"], "inputs": {}}
        ).json()
        path = "/api/v1/runs/" + run["id"]
        self.wait_for(path, "SUCCEEDED", {"ACCEPTED", "RUNNING", "QUEUED"})
        assert self.request("GET", path + "/result/json", 200).json()["content"] == "Ready"
        assert self.request("GET", path + "/result/pdf", 200).content.startswith(b"%PDF-")
        file = self.request("GET", path + "/result/file", 200)
        assert file.headers["content-disposition"] == 'attachment; filename="output.txt"'
        assert file.content == b"Ready"
        print("Published Python workflow completed and all three result downloads passed.")

    def run_report(self, workspace: str) -> None:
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
        draft = self.request(
            "POST",
            f"/api/v1/workspaces/{workspace}/workflows",
            201,
            json={"name": "Wheel check", "definition": package["definition"]},
        )
        workflow = "/api/v1/workflows/" + draft.json()["workflow"]["id"]
        revision = self.request(
            "POST", workflow + "/publish", 201, headers={"If-Match": draft.headers["etag"]}
        ).json()["revision"]
        data = b"region,product,revenue\nNorth,Apples,0.10\nNorth,,0.20\n"
        upload = self.request(
            "POST",
            "/api/v1/artifacts/uploads",
            201,
            json={
                "workspace_id": workspace,
                "file_name": "wheel-check.csv",
                "media_type": "text/csv",
                "size_bytes": len(data),
                "sha256": hashlib.sha256(data).hexdigest(),
            },
        ).json()
        self.request(
            "PUT", upload["upload_url"], 204, headers=upload["upload_headers"], content=data
        )
        artifact = "/api/v1/artifacts/" + upload["artifact"]["id"]
        self.request("POST", artifact + "/complete", 202)
        self.wait_for(artifact, "READY", {"SCAN_PENDING", "SCANNING"})
        run = self.request(
            "POST",
            workflow + "/runs",
            202,
            json={"revision": revision, "inputs": {"sales_file": upload["artifact"]["id"]}},
        ).json()
        run_path = "/api/v1/runs/" + run["id"]
        result = self.wait_for(run_path, "SUCCEEDED", {"ACCEPTED", "RUNNING", "QUEUED"})
        steps = self.request("GET", run_path + "/steps", 200).json()
        assert len(steps) == 4 and all(step["state"] == "SUCCEEDED" for step in steps)
        aggregate = next(step for step in steps if step["node_id"] == "aggregate")
        detail = self.request("GET", run_path + "/steps/" + aggregate["id"], 200).json()
        assert detail["output"]["metrics"] == [{"revenue_total": "0.30", "product_count": 1}]
        download = self.request(
            "GET", "/api/v1/artifacts/" + result["outputs"]["report"] + "/download", 200
        )
        downloaded = self.request("GET", download.json()["url"], 200)
        assert downloaded.content.startswith(b"%PDF-")
        assert downloaded.headers["content-disposition"].endswith(
            "filename*=UTF-8''workflow-report.pdf"
        )


def smoke(directory: Path) -> None:
    launcher = Path(sys.executable).with_name("conceptflowai")
    app_home = directory / "app"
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
            app.run_report(workspace)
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
        print(f"CPython {sys.version.split()[0]}: authenticated CSV-to-PDF workflow passed.")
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
