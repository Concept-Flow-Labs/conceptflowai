"""Purpose-separated code proposals retain consent, provenance and manual approval."""

from __future__ import annotations

import copy
import json
from dataclasses import replace
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import MagicMock
from uuid import uuid4

import pytest

from conceptflowai.config import PlanningWorkerSettings, Settings
from conceptflowai.nodes.registry import installed_kernel
from conceptflowai.planning.domain import PlanningCompileError, model_output_schema, result_hash
from conceptflowai.planning.functions import (
    CONNECTED_FUNCTION_VERSION,
    DIRECT_FUNCTION_VERSION,
    FUNCTION_PROMPT_VERSION,
    FUNCTION_REVIEW_VERSION,
    GUIDED_FUNCTION_V2,
    GUIDED_FUNCTION_VERSION,
    LEGACY_REQUIREMENTS_VERSION,
    LEGACY_REVIEW_VERSION,
    REQUIREMENTS_PROMPT_VERSION,
    SCHEMA_INFERENCE_VERSION,
    compile_function_candidate,
    function_prompt_hash,
    function_request,
    function_version,
    partial_function_source,
)
from conceptflowai.planning.provider_types import ModelReply, Usage
from conceptflowai.planning.repository import (
    PlanningClaim,
    PlanningJobRecord,
    PlanningJobs,
    PlanningRepository,
    PlanningSubmission,
)
from conceptflowai.planning.service import (
    ClarificationRequest,
    PlanningRequest,
    PlanningService,
    PlanningServiceError,
)
from conceptflowai.planning.worker import PlanningWorker
from conceptflowai.workflows.documents import (
    admit_draft,
    canonical_hash,
    empty_definition,
    publication_issues,
)
from conceptflowai.workflows.repository import WorkflowRepository
from conceptflowai.workflows.validation import workflow_definition_hash
from tests.unit.test_connector_workflow import definition as connector_definition
from tests.unit.test_planning_configuration import planning_configuration, synthetic_policy

IMAGE = "sha256:" + "a" * 64
SOURCE = "def main(**kwargs):\n    return kwargs['x'] + 1\n"
SCHEMA = {
    "type": "object",
    "properties": {"x": {"type": "integer"}},
    "required": ["x"],
    "additionalProperties": False,
}


LABEL = "Increment integer"
GENERATED_CONFIG = {"source": SOURCE, "input_schema": SCHEMA, "output_schema": {"type": "integer"}}
CANDIDATE = {**GENERATED_CONFIG, "label": LABEL}


def envelope(candidate: Any, *, mode: str = "create", token: str | None = None) -> dict[str, Any]:
    return {
        "response_schema_version": "1.0",
        "kind": "proposal",
        "summary": "Update the selected Action.",
        "questions": [],
        "blockers": [],
        "assumptions": ["Manual review before application."],
        "capabilities_needed": ["model.permission.is.not.authority"],
        "proposed_change": {
            "mode": mode,
            "payload_json": json.dumps(candidate),
            "draft_edit_token": token,
        },
    }


def submit(state: Any, value: PlanningRequest | None = None) -> PlanningSubmission:
    state.service.accept(state.user_id, state.workspace_id, value or state.value, "synthetic-key")
    return cast(PlanningSubmission, state.repository.accept.call_args.args[4])


def test_generate_a_function_before_saving_the_workflow() -> None:
    state = state_with_function()
    request = state.value.model_copy(
        update={
            "workflow_id": None,
            "draft_edit_token": None,
            "unsaved_definition": state.current,
        }
    )
    submission = submit(state, request)
    assert submission.target_workflow_id is None
    assert submission.expected_draft_edit_token is None
    state.workflows.get.assert_not_called()
    result = compile_function_candidate(
        json.dumps(envelope(CANDIDATE, mode="patch")), submission.input_payload
    )
    assert result.proposal is not None
    config = result.proposal.definition["nodes"][0]["config"]
    assert config["source"] == SOURCE
    assert config["approved_source_hash"] == ""


def state_with_function() -> Any:
    configuration = planning_configuration(planning_providers=(synthetic_policy(),))
    repository = MagicMock(spec=PlanningRepository)
    repository.replay.return_value = None
    workflows = MagicMock(spec=WorkflowRepository)
    settings = SimpleNamespace(
        **configuration.model_dump(),
        provider_policies=configuration.provider_policies,
    )
    state = SimpleNamespace(
        service=PlanningService(cast(Settings, settings), repository, workflows, {}),
        repository=repository,
        workflows=workflows,
        user_id=uuid4(),
        workspace_id=uuid4(),
    )
    state.service.settings.python_nodes_enabled = True
    state.service.settings.sandbox_image_digest = IMAGE
    state.service.implementations = installed_kernel(
        python_image_digest=IMAGE
    ).installed_implementations()
    state.workflow_id, state.token = uuid4(), str(uuid4())
    graph = empty_definition(state.workflow_id, "Synthetic workflow", "")
    graph["description"] = "PRIVATE_SURROUNDING_DESCRIPTION"
    graph["input_schema"] = {
        "type": "object",
        "properties": {"payload": SCHEMA},
        "required": ["payload"],
        "additionalProperties": False,
    }
    graph["nodes"] = [
        {
            "id": "code",
            "type": "python.function",
            "type_version": "1.0.0",
            "label": "PRIVATE_NODE_LABEL",
            "config": {
                "source": "# PRIVATE_EXISTING_SOURCE\ndef main(inputs): return inputs",
                "input_schema": copy.deepcopy(SCHEMA),
                "output_schema": copy.deepcopy(SCHEMA),
                "approved_source_hash": "f" * 64,
            },
            "inputs": {"value": {"source": "input", "pointer": "/payload"}},
        }
    ]
    graph["entry_node_id"], graph["edges"] = "code", []
    graph["outputs"] = {"result": {"source": "node", "node_id": "code", "pointer": "/value"}}
    graph["ui"] = {"positions": {"code": {"x": 23, "y": 42}}}
    state.current = admit_draft(graph, state.workflow_id)
    state.workflows.get.return_value = (
        SimpleNamespace(workspace_id=state.workspace_id),
        SimpleNamespace(definition=state.current, draft_edit_token=state.token),
    )
    state.value = PlanningRequest(
        provider="openai",
        model="exact-synthetic-model",
        allow_external_processing=True,
        purpose="python_function",
        node_id="code",
        workflow_id=state.workflow_id,
        draft_edit_token=state.token,
        artifact_id=None,
        sheet_name=None,
        header_row=1,
        prompt="Increment the declared integer field.",
    )
    return state


def connect_upstream(state: Any, output_schema: dict[str, Any]) -> dict[str, Any]:
    upstream: dict[str, Any] = copy.deepcopy(state.current["nodes"][0])
    upstream["id"] = "upstream"
    upstream["config"]["output_schema"] = output_schema
    state.current["entry_node_id"] = upstream["id"]
    state.current["nodes"].insert(0, upstream)
    state.current["nodes"][1]["inputs"]["value"] = {
        "source": "node",
        "node_id": upstream["id"],
        "pointer": "/value",
    }
    state.current["edges"] = [{"from": "upstream", "to": "code", "port": "success"}]
    return upstream


def proposed(state: Any, candidate: dict[str, Any] = CANDIDATE) -> tuple[dict[str, Any], Any]:
    submission = submit(state, state.value)
    payload = submission.input_payload
    result = compile_function_candidate(
        json.dumps(envelope(candidate, mode="patch", token=state.token)), payload
    )
    return payload, result


def application(state: Any = None, candidate: dict[str, Any] = CANDIDATE) -> Any:
    state = state or state_with_function()
    state.payload, state.result = proposed(state, candidate)
    state.stored = state.result.model_dump()
    state.expected_hash = result_hash(state.result)
    state.job_id = uuid4()
    state.job = SimpleNamespace(
        workflow_id=state.workflow_id,
        target_workflow_id=state.workflow_id,
        prompt_version=function_version(state.payload),
        prompt_hash=function_prompt_hash(function_version(state.payload)),
        schema_hash=canonical_hash(model_output_schema()),
        catalog_hash=state.payload["catalog"]["registry_hash"],
        context_hash=canonical_hash(state.payload["context"]),
        input_hash=canonical_hash(state.payload),
        expected_draft_edit_token=state.token,
        result_hash=state.expected_hash,
    )
    state.repository.get.return_value = state.job
    state.repository.input_payload.return_value = state.payload
    state.writes = []

    def apply(_user: Any, _job: Any, _version: Any, _hash: Any, prepare: Any) -> Any:
        value = prepare(state.workflow_id, state.current, state.stored)
        state.writes.append(value)
        return value

    state.repository.apply_proposal.side_effect = apply
    return state


def test_generation_wire_contains_only_approved_description_schemas_and_token() -> None:
    state = state_with_function()
    payload, _ = proposed(state)
    payload["clarifications"] = [
        {
            "questions": [{"label": "PRIVATE_OLD_QUESTION"}],
            "answers": {"behavior": "Increment once"},
        }
    ]
    outgoing = function_request(
        payload, model="synthetic", max_output_tokens=1000, timeout_seconds=10
    )
    packet = json.loads(outgoing.messages[0].content)
    assert set(packet) == {
        "description",
        "input_schema",
        "output_schema",
        "draft_edit_token",
        "connections",
    }
    assert "Never ask the user for schemas" in outgoing.instructions
    assert "output_schema and label" in outgoing.instructions
    assert "Increment once" not in str(outgoing)
    assert packet["input_schema"] == SCHEMA
    assert packet["connections"] == {"input": SCHEMA, "outputs": [], "workflow_input": False}
    assert "PRIVATE_" not in str(outgoing)
    assert "node_id" not in packet and "definition" not in packet
    submission = state.repository.accept.call_args.args[4]
    assert submission.prompt_version == FUNCTION_PROMPT_VERSION
    assert submission.prompt_hash == function_prompt_hash()
    assert submission.consent_scope["function_description_and_schemas"] is True
    assert submission.consent_scope["connected_schemas"] is True
    assert submission.consent_scope["current_draft"] is False
    assert submission.consent_scope["file_rows"] is False


def test_generation_saves_an_action_label_with_source_and_schemas_and_clears_approval() -> None:
    state = application()
    actual = state.service.apply(state.user_id, state.job_id, 1, state.expected_hash)
    expected = copy.deepcopy(state.current)
    expected["nodes"][0]["config"].update(**GENERATED_CONFIG, approved_source_hash="")
    expected["nodes"][0]["label"] = LABEL
    expected = admit_draft(expected, state.workflow_id)
    assert actual == expected
    assert state.result.proposal.definition_hash == workflow_definition_hash(expected)
    assert len(state.writes) == 1
    assert state.current["nodes"][0]["config"]["source"] != SOURCE


def review_state() -> Any:
    state = state_with_function()
    state.value = state.value.model_copy(
        update={"purpose": "python_source_review", "review_source": "def main(x)\n return {'x':x}"}
    )
    return state


def test_review_only_sends_submitted_code_and_declared_schemas() -> None:
    state = review_state()
    submission = submit(state, state.value)
    outgoing = function_request(
        submission.input_payload, model="synthetic", max_output_tokens=1000, timeout_seconds=10
    )
    assert json.loads(outgoing.messages[0].content) == {
        "source": state.value.review_source,
        "input_schema": SCHEMA,
        "output_schema": SCHEMA,
        "draft_edit_token": state.token,
    }
    assert "PRIVATE_" not in str(outgoing)
    assert '"label":"Action name"' in outgoing.instructions
    assert state.value.prompt not in str(outgoing)
    assert submission.prompt_version == FUNCTION_REVIEW_VERSION
    assert submission.consent_scope["function_source_and_schemas"] is True
    assert submission.consent_scope["function_description_and_schemas"] is False
    assert submission.consent_scope["prompt"] is False
    assert submission.consent_scope["current_draft"] is False


@pytest.mark.parametrize(
    "changes, code",
    [
        ({"allow_external_processing": False}, "PLANNING_CONSENT_REQUIRED"),
        ({"purpose": "python_function"}, "PYTHON_REVIEW_CONTEXT_INVALID"),
        ({"review_source": None}, "PYTHON_REVIEW_CONTEXT_INVALID"),
        ({"draft_edit_token": "stale"}, "PLANNING_DRAFT_CONFLICT"),
    ],
)
def test_review_rejects_unconsented_or_stale_context(changes: Any, code: str) -> None:
    state = review_state()
    with pytest.raises(PlanningServiceError, match=code):
        submit(state, state.value.model_copy(update=changes))
    state.repository.accept.assert_not_called()


@pytest.mark.parametrize(
    "source", [" ", "å" * 8193, "-----BEGIN PRIVATE KEY-----", "sk-" + "a" * 20]
)
def test_review_rejects_empty_oversized_or_credential_shaped_source(source: str) -> None:
    state = review_state()
    with pytest.raises(ValueError):
        type(state.value).model_validate({**state.value.model_dump(), "review_source": source})


@pytest.mark.parametrize(
    "candidate, code",
    [
        ({"source": "def main(x)\n return x", "label": LABEL}, "PYTHON_REVIEW_INVALID"),
        ({"source": "def main(y):\n    return y\n", "label": LABEL}, "PYTHON_REVIEW_INVALID"),
        (CANDIDATE, "PYTHON_GENERATION_INVALID"),
        ({"source": SOURCE, "approved_source_hash": "a" * 64}, "PYTHON_GENERATION_INVALID"),
    ],
)
def test_review_cannot_save_invalid_code_change_schemas_or_grant_approval(
    candidate: dict[str, Any], code: str
) -> None:
    state = review_state()
    submission = submit(state, state.value)
    with pytest.raises(PlanningCompileError, match=code):
        compile_function_candidate(
            json.dumps(envelope(candidate, mode="patch", token=state.token)),
            submission.input_payload,
        )


def test_apply_review_saves_checked_source_and_label_and_clears_approval() -> None:
    reviewed = "def main(x):\n    return {'x': x}\n"
    state = application(review_state(), {"source": reviewed, "label": "  Wrap integer  "})
    saved = state.service.apply(state.user_id, state.job_id, 1, state.expected_hash)
    expected = copy.deepcopy(state.current)
    expected["nodes"][0]["config"].update(source=reviewed, approved_source_hash="")
    expected["nodes"][0]["label"] = "Wrap integer"
    assert saved == expected
    assert len(state.writes) == 1


@pytest.mark.parametrize("label", [None, "", " ", 42, "Two\nLines", "Unsafe\x00", "a" * 81])
def test_generation_rejects_an_invalid_action_label(label: Any) -> None:
    state = state_with_function()
    with pytest.raises(PlanningCompileError, match="PYTHON_GENERATION_INVALID"):
        proposed(state, {**CANDIDATE, "label": label})


@pytest.mark.parametrize("review", [False, True])
def test_new_action_proposals_require_a_label_but_pinned_proposals_can_omit_it(
    review: bool,
) -> None:
    state = review_state() if review else state_with_function()
    config = {"source": SOURCE} if review else GENERATED_CONFIG
    payload = submit(state, state.value).input_payload
    reply = json.dumps(envelope(config, mode="patch", token=state.token))
    with pytest.raises(PlanningCompileError, match="PYTHON_GENERATION_INVALID"):
        compile_function_candidate(reply, payload)

    payload["function_prompt_version"] = (
        LEGACY_REVIEW_VERSION if review else DIRECT_FUNCTION_VERSION
    )
    result = compile_function_candidate(reply, payload)
    assert result.proposal is not None
    assert result.proposal.definition["nodes"][0]["label"] == state.current["nodes"][0]["label"]
    assert result.proposal.operations[0]["changes"] == {**config, "approved_source_hash": ""}


@pytest.mark.parametrize(
    "field",
    [
        "prompt_version",
        "prompt_hash",
        "schema_hash",
        "catalog_hash",
        "context_hash",
        "input_hash",
        "workflow_id",
        "target_workflow_id",
        "expected_draft_edit_token",
        "result_hash",
    ],
)
def test_apply_revalidates_every_function_job_pin(field: str) -> None:
    state = application()
    # Keep function dispatch visible when testing the dedicated version verifier.
    if field == "prompt_version":
        state.job.prompt_version = "wrong-purpose"
    else:
        setattr(state.job, field, uuid4() if field.endswith("workflow_id") else "stale")
    with pytest.raises(PlanningServiceError):
        state.service.apply(state.user_id, state.job_id, 1, state.expected_hash)
    assert not state.writes


@pytest.mark.parametrize(
    "change",
    ["other_node", "extra_operation", "approval", "schema", "label", "layout", "binding", "token"],
)
def test_apply_rejects_tampered_review_or_unrelated_changes(change: str) -> None:
    state = application()
    proposal = state.stored["proposal"]
    if change == "other_node":
        proposal["operations"][0]["node_id"] = "other"
    elif change == "extra_operation":
        proposal["operations"].append({"op": "rename_workflow", "name": "unreviewed"})
    elif change == "approval":
        proposal["operations"][0]["changes"]["approved_source_hash"] = "a" * 64
    elif change == "schema":
        proposal["operations"][0]["changes"]["output_schema"] = {"type": "string"}
    elif change == "label":
        proposal["definition"]["nodes"][0]["label"] = "Unreviewed label"
    elif change == "layout":
        proposal["definition"]["ui"] = {}
    elif change == "binding":
        proposal["definition"]["nodes"][0]["inputs"]["value"] = {
            "source": "literal",
            "value": {"x": 8},
        }
    else:
        proposal["draft_edit_token"] = "stale"
    from conceptflowai.planning.domain import PlanningResultView

    state.expected_hash = result_hash(PlanningResultView.model_validate(state.stored))
    state.job.result_hash = state.expected_hash
    with pytest.raises(PlanningServiceError):
        state.service.apply(state.user_id, state.job_id, 1, state.expected_hash)
    assert not state.writes


@pytest.mark.parametrize(
    "change",
    [
        {"workflow_id": None},
        {"node_id": None},
        {"node_id": "wrong"},
        {"sheet_name": "Private worksheet"},
        {"header_row": 2},
        {"artifact_id": uuid4()},
    ],
)
def test_generation_rejects_wrong_scope_before_file_capture_or_budget(
    change: dict[str, Any],
) -> None:
    state = state_with_function()
    value = state.value.model_copy(update=change)
    with pytest.raises(PlanningServiceError):
        submit(state, value)
    state.repository.accept.assert_not_called()


@pytest.mark.parametrize(
    "candidate",
    [
        {"source": SOURCE},
        {**CANDIDATE, "input_schema": {"type": "string"}},
        {**CANDIDATE, "output_schema": {"$ref": "file:///private"}},
        {**CANDIDATE, "source": "def main(: PRIVATE"},
        {"source": SOURCE, "approved_source_hash": "a" * 64},
        [{"op": "remove_node", "node_id": "code"}],
        {"source": "async def main(inputs): pass"},
    ],
)
def test_compiler_rejects_non_source_contract_or_bad_signature(candidate: Any) -> None:
    state = state_with_function()
    submission = submit(state, state.value)
    with pytest.raises(PlanningCompileError):
        compile_function_candidate(
            json.dumps(envelope(candidate, mode="patch", token=state.token)),
            submission.input_payload,
        )


def test_unsafe_model_questions_are_not_offered_to_user() -> None:
    state = state_with_function()
    submission = submit(state, state.value)
    candidate = envelope(None, mode="patch", token=state.token)
    candidate.update(
        kind="clarification",
        proposed_change=None,
        questions=[{"id": "key", "label": "Enter your API key", "choices": [], "required": True}],
    )
    with pytest.raises(PlanningCompileError) as failure:
        compile_function_candidate(json.dumps(candidate), submission.input_payload)
    assert failure.value.code == "PLANNING_UNSAFE_QUESTION"


def test_action_can_report_an_unsupported_capability_without_questions() -> None:
    state = state_with_function()
    payload = submit(state, state.value).input_payload
    candidate = envelope(None, mode="patch", token=state.token)
    candidate.update(
        kind="unsupported",
        proposed_change=None,
        blockers=["This Action cannot open files from the host."],
    )
    result = compile_function_candidate(json.dumps(candidate), payload)
    assert result.kind == "unsupported" and not result.questions
    assert result.blockers == candidate["blockers"]


def test_partial_source_decodes_only_the_nested_python_string() -> None:
    source = 'def main(inputs):\n    return "雪\\path"'
    wire = json.dumps(envelope({"source": source}))
    previews = [partial_function_source(wire[:i]) for i in range(len(wire) + 1)]
    assert all(value is None or source.startswith(value) for value in previews)
    assert "def main(" in previews
    assert previews[-1] == source
    assert partial_function_source('{"summary":"private"}') is None
    assert partial_function_source(json.dumps(envelope({"source": "bad\x00"}))) is None


@pytest.mark.parametrize("mode", ["streaming", "batch", "review", "requirements", "guided"])
def test_worker_generates_function_without_sending_saved_source_or_other_graph_data(
    mode: str,
) -> None:
    review, streaming = mode == "review", mode == "streaming"
    state = review_state() if review else state_with_function()
    if mode in {"requirements", "guided"}:
        state.value = state.value.model_copy(
            update={
                "purpose": "python_requirements"
                if mode == "requirements"
                else "guided_python_function"
            }
        )
    submission = submit(state, state.value)
    settings = PlanningWorkerSettings(
        _env_file=None,
        planning_database_url="postgresql://fixture:fixture@localhost/fixture",
        planning_providers=state.service.settings.planning_providers,
        planning_enabled=True,
        openai_api_key=None,
        python_nodes_enabled=True,
        sandbox_image_digest=IMAGE,
    )
    job = SimpleNamespace(
        **vars(submission),
        id=uuid4(),
        workspace_id=state.workspace_id,
        workflow_id=state.workflow_id,
        input_hash=canonical_hash(submission.input_payload),
    )
    claim = PlanningClaim(
        cast(PlanningJobRecord, job), uuid4(), uuid4(), 1, submission.input_payload
    )
    jobs = MagicMock(spec=PlanningJobs)
    jobs.claim.return_value = claim
    jobs.heartbeat.return_value = jobs.mark_dispatched.return_value = jobs.complete.return_value = (
        True
    )
    provider = MagicMock()
    provider.capabilities.native_streaming = streaming or mode in {"requirements", "guided"}
    response = envelope(
        {"source": SOURCE, "label": LABEL} if review else CANDIDATE,
        mode="patch",
        token=state.token,
    )
    if mode == "requirements":
        response.update(
            kind="clarification",
            summary="Confirm the requested result.",
            proposed_change=None,
            questions=[
                {
                    "id": "output",
                    "label": "Which result should be returned?",
                    "choices": [],
                    "required": True,
                }
            ],
        )
    reply = ModelReply(
        json.dumps(response),
        Usage(10, 10, 20),
        "synthetic",
        "exact-synthetic-model",
    )
    provider.generate.return_value = reply

    def stream(_request: Any, *, on_delta: Any, cancelled: Any) -> ModelReply:
        cut = reply.text.index("main(") + len("main(")
        on_delta(reply.text[:cut])
        jobs.preview.assert_called_once_with(job.id, claim.lease_token, "def main(")
        jobs.complete.assert_not_called()
        on_delta(reply.text[cut:])
        return reply

    provider.stream.side_effect = stream
    worker = PlanningWorker(settings, jobs, provider_factory=lambda _: provider)
    assert worker.once()
    if not streaming:
        jobs.preview.assert_not_called()
        provider.stream.assert_not_called()
        provider.generate.assert_called_once()
    jobs.complete.assert_called_once()
    if mode == "requirements":
        assert jobs.complete.call_args.args[2] == "CLARIFICATION"
        assert jobs.complete.call_args.args[3]["questions"][0]["id"] == "output"
        assert jobs.complete.call_args.args[3]["proposal"] is None
        assert "PRIVATE_" not in str(provider.generate.call_args.args[0])
        return
    assert jobs.complete.call_args.args[2] == "PROPOSAL"
    assert jobs.complete.call_args.args[3]["proposal"]["definition"]["nodes"][0]["label"] == LABEL
    assert "PRIVATE_" not in str(
        (provider.stream if streaming else provider.generate).call_args.args[0]
    )
    if review:
        sent = provider.generate.call_args.args[0]
        assert json.loads(sent.messages[0].content)["source"] == state.value.review_source
    assert (
        jobs.complete.call_args.args[3]["proposal"]["operations"][0]["changes"][
            "approved_source_hash"
        ]
        == ""
    )


@pytest.mark.parametrize("failure", ["schema_question", "scalar_signature"])
def test_worker_repairs_invalid_function_proposal(failure: str) -> None:
    state = state_with_function()
    valid = CANDIDATE
    expected_error, expected_issue, expected_path = (
        "ACTION_PROPOSAL_REQUIRED",
        "ACTION_PROPOSAL_REQUIRED",
        "/",
    )
    if failure == "scalar_signature":
        connect_upstream(state, {"type": "string"})
        state.value = state.value.model_copy(
            update={
                "purpose": "guided_python_function",
                "prompt": "Count the characters in the previous step's text.",
            }
        )
        valid = {
            "source": "def main(inputs):\n    return len(inputs)\n",
            "input_schema": {"type": "string"},
            "output_schema": {"type": "integer"},
            "label": "Count characters",
        }
        expected_error, expected_issue, expected_path = (
            "PYTHON_GENERATION_INVALID",
            "PYTHON_SIGNATURE_INVALID",
            "/source/line/1/column/1",
        )
    submission = submit(state, state.value)
    payload = submission.input_payload
    job = cast(
        PlanningJobRecord,
        SimpleNamespace(
            **vars(submission),
            id=uuid4(),
            workspace_id=state.workspace_id,
            workflow_id=state.workflow_id,
            input_hash=canonical_hash(payload),
        ),
    )
    claim = PlanningClaim(job, uuid4(), uuid4(), 1, payload)
    jobs = MagicMock(spec=PlanningJobs)
    jobs.claim.return_value = claim
    jobs.heartbeat.return_value = jobs.mark_dispatched.return_value = True
    provider = MagicMock()
    provider.capabilities.native_streaming = False
    if failure == "scalar_signature":
        invalid = envelope(
            {**valid, "source": "def main(text):\n    return len(text)\n"},
            mode="patch",
            token=state.token,
        )
    else:
        invalid = envelope(None, mode="patch", token=state.token)
        invalid.update(
            kind="clarification",
            proposed_change=None,
            questions=[
                {
                    "id": "input",
                    "label": "What is the input schema?",
                    "choices": [],
                    "required": True,
                }
            ],
        )
    provider.generate.side_effect = [
        ModelReply(json.dumps(candidate), Usage(10, 10, 20), "fixture", submission.model)
        for candidate in (invalid, envelope(valid, mode="patch", token=state.token))
    ]
    settings = SimpleNamespace(
        **vars(state.service.settings), planning_lease_seconds=90, planning_heartbeat_seconds=5
    )
    worker = PlanningWorker(
        cast(PlanningWorkerSettings, settings), jobs, provider_factory=lambda _: provider
    )

    assert worker.once()
    jobs.complete.assert_not_called()
    args, retry = jobs.fail.call_args
    assert args == (job.id, claim.lease_token, expected_error)
    assert retry["retryable"] is True
    jobs.claim.return_value = replace(claim, checkpoint=retry["checkpoint"], lease_epoch=2)

    assert worker.once()
    repair = provider.generate.call_args.args[0]
    assert json.loads(repair.messages[-1].content) == {
        "issues": [{"code": expected_issue, "path": expected_path}]
    }
    completed = jobs.complete.call_args.args
    assert completed[2] == "PROPOSAL" and not completed[3]["questions"]
    changes = completed[3]["proposal"]["operations"][0]["changes"]
    assert changes == {key: value for key, value in valid.items() if key != "label"} | {
        "approved_source_hash": ""
    }
    if failure == "scalar_signature":
        assert "def main(inputs):" in repair.instructions
        assert json.loads(repair.messages[0].content)["connections"]["input"] == {"type": "string"}


@pytest.mark.parametrize(
    "field", [None, "prompt_hash", "input_hash", "context_hash", "catalog_hash"]
)
def test_function_clarification_keeps_purpose_and_exact_captured_schema_pins(
    field: str | None,
) -> None:
    state = application()
    del state.payload["function_prompt_version"]
    state.job.prompt_version = CONNECTED_FUNCTION_VERSION
    state.job.prompt_hash = function_prompt_hash(CONNECTED_FUNCTION_VERSION)
    state.job.input_hash = canonical_hash(state.payload)
    state.job.id, state.job.workspace_id = state.job_id, state.workspace_id
    state.job.state, state.job.result_kind = "SUCCEEDED", "CLARIFICATION"
    state.job.result = {
        "questions": [
            {"id": "behavior", "label": "How should x change?", "choices": [], "required": True}
        ]
    }
    state.job.provider, state.job.model = "openai", "exact-synthetic-model"
    value = ClarificationRequest.model_validate(
        {"answers": [{"question_id": "behavior", "value": "Increment x once."}]}
    )
    if field:
        setattr(state.job, field, "stale")
        with pytest.raises(PlanningServiceError) as failure:
            state.service.clarify(state.user_id, state.job_id, value, "followup")
        assert failure.value.code == "PYTHON_GENERATION_CONTEXT_CHANGED"
    else:
        state.service.clarify(state.user_id, state.job_id, value, "followup")
        submission = state.repository.accept.call_args.args[4]
        assert submission.prompt_version == CONNECTED_FUNCTION_VERSION
        outgoing = function_request(
            submission.input_payload,
            model=state.job.model,
            max_output_tokens=1000,
            timeout_seconds=10,
        )
        assert "Increment x once." in outgoing.messages[0].content
        assert "PRIVATE_" not in str(outgoing)


@pytest.mark.parametrize(
    "field",
    [
        "input_hash",
        "prompt_version",
        "prompt_hash",
        "catalog_hash",
        "context_hash",
        "consent_scope",
    ],
)
def test_function_worker_rejects_changed_durable_context_before_dispatch(field: str) -> None:
    state = review_state() if field == "consent_scope" else state_with_function()
    submission = submit(state, state.value)
    job = SimpleNamespace(
        **vars(submission),
        id=uuid4(),
        workspace_id=state.workspace_id,
        workflow_id=state.workflow_id,
        input_hash=canonical_hash(submission.input_payload),
    )
    setattr(job, field, {} if field == "consent_scope" else "stale")
    claim = PlanningClaim(
        cast(PlanningJobRecord, job), uuid4(), uuid4(), 1, submission.input_payload
    )
    jobs = MagicMock(spec=PlanningJobs)
    jobs.claim.return_value = claim
    settings = SimpleNamespace(
        **vars(state.service.settings), planning_lease_seconds=90, planning_heartbeat_seconds=5
    )
    factory = MagicMock(side_effect=AssertionError("No provider should be constructed"))
    worker = PlanningWorker(cast(PlanningWorkerSettings, settings), jobs, provider_factory=factory)
    assert worker.once()
    assert jobs.fail.call_args.args[2] == "PLANNING_CONTEXT_CHANGED"
    factory.assert_not_called()
    jobs.mark_dispatched.assert_not_called()


def test_function_schemas_with_remote_refs_or_examples_never_reach_provider() -> None:
    state = state_with_function()
    state.current["nodes"][0]["config"]["input_schema"] = {
        "$ref": "https://private.example/schema",
        "examples": ["PRIVATE_EXAMPLE"],
    }
    with pytest.raises(PlanningServiceError) as failure:
        submit(state, state.value)
    assert failure.value.code == "PYTHON_GENERATION_CONTEXT_INVALID"
    state.repository.accept.assert_not_called()


def test_worker_reports_unknown_action_prompt_before_contacting_a_provider() -> None:
    state = state_with_function()
    submission = submit(state, state.value)
    payload = {**submission.input_payload, "function_prompt_version": "future-action-prompt"}
    job = SimpleNamespace(**vars(submission), id=uuid4(), workspace_id=state.workspace_id)
    jobs = MagicMock(spec=PlanningJobs)
    jobs.claim.return_value = PlanningClaim(
        cast(PlanningJobRecord, job), uuid4(), uuid4(), 1, payload
    )
    settings = SimpleNamespace(
        **vars(state.service.settings), planning_lease_seconds=90, planning_heartbeat_seconds=5
    )
    factory = MagicMock()
    worker = PlanningWorker(cast(PlanningWorkerSettings, settings), jobs, provider_factory=factory)
    assert worker.once()
    assert jobs.fail.call_args.args[2] == "PLANNING_WORKER_UPDATE_REQUIRED"
    factory.assert_not_called()
    jobs.mark_dispatched.assert_not_called()


@pytest.mark.parametrize("unfinished_connector", [False, True])
def test_inferred_entry_fields_populate_a_blank_manual_run_form(
    unfinished_connector: bool,
) -> None:
    state = state_with_function()
    graph = state.current
    graph["input_schema"] = {
        "type": "object",
        "properties": {},
        "required": [],
        "additionalProperties": False,
    }
    graph["nodes"][0]["config"]["input_schema"] = graph["input_schema"]
    graph["nodes"][0]["inputs"]["value"]["pointer"] = ""
    if unfinished_connector:
        graph["nodes"].append(connector_definition()["nodes"][0])
    state = application(state)
    applied = state.service.apply(state.user_id, state.job_id, 1, state.expected_hash)
    assert applied["input_schema"] == SCHEMA
    assert state.result.proposal.operations[1] == {"op": "set_input_schema", "schema": SCHEMA}
    if unfinished_connector:
        assert applied["nodes"][1] == graph["nodes"][1]
        assert applied["edges"] == graph["edges"]
        assert applied["connection_bindings"] == graph["connection_bindings"]
        assert {issue.code for issue in publication_issues(applied).issues} >= {
            "CONNECTOR_CONNECTION_REQUIRED",
            "UNREACHABLE_NODE",
        }


def test_preexisting_function_job_still_compiles_its_pinned_source_only_response() -> None:
    state = state_with_function()
    payload = submit(state, state.value).input_payload
    del payload["function_prompt_version"]
    del payload["infer_schemas"]
    del payload["connections"]
    legacy = {"source": "def main(inputs): return inputs"}
    result = compile_function_candidate(
        json.dumps(envelope(legacy, mode="patch", token=state.token)), payload
    )
    assert result.proposal is not None
    assert result.proposal.operations[0]["changes"] == {**legacy, "approved_source_hash": ""}


def test_preexisting_schema_inference_job_keeps_its_provider_packet() -> None:
    state = state_with_function()
    payload = submit(state, state.value).input_payload
    del payload["function_prompt_version"]
    del payload["connections"]
    assert function_version(payload) == SCHEMA_INFERENCE_VERSION
    wire = function_request(payload, model="synthetic", max_output_tokens=1000, timeout_seconds=10)
    assert "connections" not in json.loads(wire.messages[0].content)
    result = compile_function_candidate(
        json.dumps(envelope(GENERATED_CONFIG, mode="patch", token=state.token)), payload
    )
    assert result.proposal is not None


def test_incomplete_workflow_input_does_not_prevent_action_generation() -> None:
    state = state_with_function()
    state.current["input_schema"]["properties"] = None
    payload, result = proposed(state)
    assert payload["connections"]["input"] is None
    assert result.proposal is not None


@pytest.mark.parametrize("incompatible", [None, "input", "output"])
def test_generation_enforces_both_sides_of_a_connection(incompatible: str | None) -> None:
    state = state_with_function()
    connector = connector_definition()["nodes"][0]
    connector["inputs"] = {"value": {"source": "node", "node_id": "code", "pointer": "/value"}}
    state.current["nodes"].append(connector)
    state.current["edges"].append({"from": "code", "to": "request", "port": "success"})
    payload = submit(state, state.value).input_payload
    packet = function_request(
        payload, model="synthetic", max_output_tokens=1000, timeout_seconds=10
    )
    expected = connector["config"]["input_schema"]
    assert json.loads(packet.messages[0].content)["connections"] == {
        "input": SCHEMA,
        "outputs": [{"path": "", "schema": expected}],
        "workflow_input": False,
    }
    candidate = {**CANDIDATE, "output_schema": expected}
    candidate["source"] = "def main(**kwargs):\n    return {'path': str(kwargs['x'])}\n"
    if incompatible == "input":
        candidate["input_schema"] = {**SCHEMA, "properties": {"x": {"type": "string"}}}
    if incompatible == "output":
        candidate = CANDIDATE
    reply = json.dumps(envelope(candidate, mode="patch", token=state.token))
    if incompatible:
        with pytest.raises(PlanningCompileError) as failure:
            compile_function_candidate(reply, payload)
        assert failure.value.code == "ACTION_SCHEMA_INCOMPATIBLE"
        assert failure.value.issues[0].path == f"/{incompatible}_schema"
    else:
        result = compile_function_candidate(reply, payload)
        assert result.proposal is not None
        assert result.proposal.definition["nodes"][1] == connector


def test_guided_requirements_asks_questions_and_confirms_without_code() -> None:
    state = state_with_function()
    state.value = state.value.model_copy(update={"purpose": "python_requirements"})
    payload = submit(state, state.value).input_payload
    assert function_version(payload) == REQUIREMENTS_PROMPT_VERSION
    wire = function_request(payload, model="synthetic", max_output_tokens=1000, timeout_seconds=10)
    assert "Technical Manager" in wire.instructions
    assert json.loads(wire.messages[0].content) == {
        "description": state.value.prompt,
        "receives_previous_step_output": False,
        "clarifications": [],
    }
    proposal = envelope(CANDIDATE, mode="patch", token=state.token)
    with pytest.raises(PlanningCompileError, match="ACTION_REQUIREMENTS_RESPONSE_INVALID"):
        compile_function_candidate(json.dumps(proposal), payload)
    reply = {
        **proposal,
        "kind": "clarification",
        "summary": "Confirm the output.",
        "questions": [
            {
                "id": "output",
                "label": "What should the Action return?",
                "choices": [],
                "required": True,
            }
        ],
        "proposed_change": None,
    }
    result = compile_function_candidate(json.dumps(reply), payload)
    assert result.questions[0].id == "output" and result.proposal is None
    reply.update(
        kind="explanation", questions=[], summary="Take an integer and return it plus one."
    )
    result = compile_function_candidate(json.dumps(reply), payload)
    assert result.kind == "explanation" and result.proposal is None


@pytest.mark.parametrize(
    ("label", "choices"),
    [
        ("What key should contain the output?", []),
        ("What is the input schema?", []),
        ("Should this Action return the count?", ["As an integer", "As a plain string"]),
        ("Which field should this Action use?", []),
    ],
)
def test_guided_requirements_retries_implementation_questions(
    label: str, choices: list[str]
) -> None:
    state = state_with_function()
    state.value = state.value.model_copy(update={"purpose": "python_requirements"})
    payload = submit(state, state.value).input_payload
    reply = {
        **envelope(CANDIDATE, mode="patch", token=state.token),
        "kind": "clarification",
        "summary": "Check expected behavior.",
        "questions": [{"id": "output", "label": label, "choices": choices, "required": True}],
        "proposed_change": None,
    }
    with pytest.raises(
        PlanningCompileError, match="ACTION_REQUIREMENTS_TECHNICAL_QUESTION"
    ) as failure:
        compile_function_candidate(json.dumps(reply), payload)
    assert failure.value.issues[0].path == "/questions/0"
    legacy = {**payload, "function_prompt_version": LEGACY_REQUIREMENTS_VERSION}
    assert compile_function_candidate(json.dumps(reply), legacy).kind == "clarification"


@pytest.mark.parametrize("version", [GUIDED_FUNCTION_V2, GUIDED_FUNCTION_VERSION])
def test_later_action_uses_the_upstream_output_when_generating_code(version: str) -> None:
    state = state_with_function()
    upstream = connect_upstream(state, SCHEMA)
    state.value = state.value.model_copy(update={"purpose": "python_requirements"})
    requirements = submit(state, state.value).input_payload
    wire = function_request(
        requirements, model="synthetic", max_output_tokens=1000, timeout_seconds=10
    )
    assert json.loads(wire.messages[0].content)["receives_previous_step_output"] is True
    assert "input_schema" not in wire.messages[0].content
    state.value = state.value.model_copy(update={"purpose": "guided_python_function"})
    payload = submit(state, state.value).input_payload
    payload["function_prompt_version"] = version
    result = compile_function_candidate(
        json.dumps(envelope(CANDIDATE, mode="patch", token=state.token)), payload
    )
    wire = function_request(payload, model="synthetic", max_output_tokens=1000, timeout_seconds=10)
    packet = json.loads(wire.messages[0].content)
    assert packet["connections"]["input"] == upstream["config"]["output_schema"]
    assert "output_schema" not in packet
    assert ("def main(inputs):" in wire.instructions) == (version == GUIDED_FUNCTION_VERSION)
    assert result.proposal is not None
    assert result.proposal.definition["nodes"][0] == upstream
    assert result.proposal.definition["nodes"][1]["config"]["input_schema"] == SCHEMA


def test_guided_generation_repairs_only_bijective_field_renames() -> None:
    state = state_with_function()
    state.value = state.value.model_copy(update={"purpose": "guided_python_function"})
    target = copy.deepcopy(state.current["nodes"][0])
    target.update(
        id="next", inputs={"value": {"source": "node", "node_id": "code", "pointer": "/value"}}
    )
    state.current["nodes"].append(target)
    state.current["edges"].append({"from": "code", "to": "next", "port": "success"})
    target["config"]["input_schema"] = {
        **SCHEMA,
        "properties": {"customer_id": {"type": "integer"}},
        "required": ["customer_id"],
    }
    candidate: dict[str, Any] = {
        **CANDIDATE,
        "source": "def main(x):\n    return {'customerId': x}\n",
        "output_schema": {
            **SCHEMA,
            "properties": {"customerId": {"type": "integer"}},
            "required": ["customerId"],
        },
    }
    payload, result = proposed(state, candidate)
    assert function_version(payload) == GUIDED_FUNCTION_VERSION
    assert result.proposal is not None
    bridge = next(
        node for node in result.proposal.definition["nodes"] if node["id"].startswith("schema_")
    )
    assert bridge["config"]["output_schema"]["required"] == ["customer_id"]
    namespace: dict[str, Any] = {}
    exec(bridge["config"]["source"], namespace)
    assert namespace["main"](customerId=13) == {"customer_id": 13}
    assert any(change.kind == "schema_mapping" for change in result.proposal.changes)
    candidate["output_schema"]["properties"]["customerId"] = {"type": "string"}
    with pytest.raises(PlanningCompileError, match="ACTION_SCHEMA_INCOMPATIBLE"):
        proposed(state, candidate)
