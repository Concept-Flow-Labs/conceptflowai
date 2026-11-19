"""Fresh-input policy and source contracts reject ambiguous recurring authority."""

import copy
import json
from dataclasses import replace
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest

from conceptflowai.scheduling.models import InputCollection
from conceptflowai.scheduling.repository import (
    CollectionSpec,
    SchedulingInputError,
    _source,
    _validate_collection,
)

FIXTURE = (
    Path(__file__).resolve().parents[2]
    / "packages/workflow-schema/fixtures/sales-report.valid.json"
)
COLUMNS = ("region", "product", "revenue")


def collection(**changes: Any) -> InputCollection:
    values = {
        "id": uuid4(),
        "workspace_id": uuid4(),
        "owner_user_id": uuid4(),
        "name": "Incoming",
        "source_format": "csv",
        "required_columns": list(COLUMNS),
        "sheet_name": None,
        "header_row": 1,
        "max_size_bytes": 26214400,
        "policy_hash": "a" * 64,
        "policy_version": 1,
        "state": "ACTIVE",
        "state_version": 1,
    }
    values.update(changes)
    return InputCollection(**values)


@pytest.mark.parametrize(
    "changes",
    [
        {"name": " "},
        {"name": "n" * 201},
        {"source_format": "pdf"},
        {"required_columns": ("region", "region")},
        {"required_columns": ("",)},
        {"required_columns": ("column" * 40,)},
        {"required_columns": tuple(str(i) for i in range(201))},
        {"max_size_bytes": 0},
        {"max_size_bytes": 26214401},
        {"max_size_bytes": True},
        {"header_row": True},
        {"header_row": 2},
        {"sheet_name": "Data"},
        {"source_format": "xlsx"},
        {"source_format": "xlsx", "sheet_name": ""},
        {"source_format": "xlsx", "sheet_name": "s" * 32},
        {"source_format": "xlsx", "sheet_name": "Data", "header_row": 21},
    ],
)
def test_collection_policy_is_bounded_and_exact(changes: dict[str, Any]) -> None:
    with pytest.raises(SchedulingInputError) as caught:
        _validate_collection(
            replace(CollectionSpec("Incoming", required_columns=COLUMNS), **changes)
        )
    assert caught.value.code == "COLLECTION_POLICY_INVALID"


def test_source_selection_is_exact_and_never_rewrites_graph() -> None:
    document = json.loads(FIXTURE.read_text())
    before = copy.deepcopy(document)
    assert _source(document, collection()) == ("parse", "/sales_file")
    assert document == before
    document["nodes"][0]["type"] = "file.read_xlsx"
    document["nodes"][0]["config"].update(sheet_name="Monthly", header_row=3)
    selected = collection(source_format="xlsx", sheet_name="Monthly", header_row=3)
    assert _source(document, selected) == ("parse", "/sales_file")
    for changes in (
        {"source_format": "csv", "sheet_name": None, "header_row": 1},
        {"sheet_name": "Other"},
        {"header_row": 1},
    ):
        with pytest.raises(SchedulingInputError):
            _source(
                document,
                collection(
                    **(
                        {"source_format": "xlsx", "sheet_name": "Monthly", "header_row": 3}
                        | changes
                    )
                ),
            )


@pytest.mark.parametrize(
    "mutation",
    ["duplicate", "literal", "nested", "other_entry", "other_input", "other_artifact", "columns"],
)
def test_ambiguous_or_incompatible_source_cannot_gain_recurring_authority(mutation: str) -> None:
    document = json.loads(FIXTURE.read_text())
    policy = collection()
    if mutation == "duplicate":
        document["nodes"].append(copy.deepcopy(document["nodes"][0]))
    elif mutation == "literal":
        document["nodes"][0]["inputs"]["artifact_id"] = {"source": "literal", "value": str(uuid4())}
    elif mutation == "nested":
        document["nodes"][0]["inputs"]["artifact_id"]["pointer"] = "/files/source"
    elif mutation == "other_entry":
        document["entry_node_id"] = "aggregate"
    elif mutation == "other_input":
        document["input_schema"]["properties"]["other"] = {"type": "string"}
    elif mutation == "other_artifact":
        document["nodes"][-1]["inputs"]["artifact_id"] = {
            "source": "literal",
            "value": str(uuid4()),
        }
    elif mutation == "columns":
        policy.required_columns = ["region"]
    with pytest.raises(SchedulingInputError):
        _source(document, policy)
