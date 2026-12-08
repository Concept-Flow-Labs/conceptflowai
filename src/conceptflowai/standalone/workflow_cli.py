"""Offline workflow authoring commands."""

import argparse
import contextlib
import json
import runpy
import sys
from dataclasses import asdict
from pathlib import Path

from conceptflowai.sdk import Workflow, WorkflowDocumentError, validate_definition
from conceptflowai.workflows.validation import MAX_DOCUMENT_BYTES


def workflow_command(command: str, path: Path) -> int:
    if not path.is_file():
        print("Choose a local workflow file.", file=sys.stderr)
        return 2
    if command == "validate":
        try:
            with path.open("rb") as stream:
                data = stream.read(MAX_DOCUMENT_BYTES + 1)
            if len(data) > MAX_DOCUMENT_BYTES:
                raise ValueError
            result = validate_definition(json.loads(data.decode("utf-8")))
        except (OSError, ValueError, RecursionError):
            print("Read a UTF-8 workflow JSON file within 1 MiB.", file=sys.stderr)
            return 2
        print(
            json.dumps(
                {"valid": result.valid, "issues": [asdict(issue) for issue in result.issues]}
            )
        )
        return 0 if result.valid else 2
    try:
        with contextlib.redirect_stdout(sys.stderr):
            workflow = runpy.run_path(str(path)).get("workflow")
        if not isinstance(workflow, Workflow):
            print("Define a Workflow named workflow in the Python file.", file=sys.stderr)
            return 2
        definition = workflow.compile()
    except WorkflowDocumentError as error:
        print(
            json.dumps(
                {"code": error.code, "issues": [asdict(issue) for issue in error.issues]},
            ),
            file=sys.stderr,
        )
        return 2
    except (OSError, ImportError, SyntaxError, ValueError, TypeError):
        print("Could not load the Python workflow file.", file=sys.stderr)
        return 2
    print(json.dumps(definition, indent=2, sort_keys=True, ensure_ascii=False))
    return 0


def add_workflow_commands(parser: argparse.ArgumentParser) -> None:
    subcommands = parser.add_subparsers(dest="workflow_command", required=True)
    subcommands.add_parser("compile", help="Compile a Python workflow to JSON").add_argument(
        "path", type=Path
    )
    subcommands.add_parser("validate", help="Validate a workflow JSON file locally").add_argument(
        "path", type=Path
    )
