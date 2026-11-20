"""Every execution test uses an injected provider; none reads keys or sends IO."""

import json
import os
import stat
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from unittest.mock import Mock

import pytest
from pydantic import SecretStr

from conceptflowai.planning import live_evaluation as module
from conceptflowai.planning.configuration import ModelPolicy, PlanningConfiguration, ProviderPolicy
from conceptflowai.planning.evaluation import EDIT_FIXTURE
from conceptflowai.planning.live_evaluation import (
    BudgetLedger,
    EvaluationError,
    EvaluationLimits,
    evaluate_live,
)
from conceptflowai.planning.prompts import request_for
from conceptflowai.planning.provider_types import (
    ModelReply,
    ModelRequest,
    ProviderError,
    ProviderProfile,
    Usage,
)
from conceptflowai.planning.provider_wire import request_body
from conceptflowai.planning.providers import HttpPlanningProvider
from tests.unit.test_planning_domain import definition, response

NOW = datetime(2026, 11, 20, 12, tzinfo=UTC)
MODEL = ModelPolicy(
    id="fixture-model",
    label="Fixture",
    input_microusd_per_million=100_000,
    output_microusd_per_million=500_000,
)


def settings(**changes: Any) -> PlanningConfiguration:
    policy = ProviderPolicy(
        id="fixture",
        label="Fixture",
        profile=ProviderProfile.OPENAI_RESPONSES,
        endpoint="https://api.openai.com/v1/responses",
        allowed_origins=("https://api.openai.com",),
        models=(MODEL,),
        api_key=SecretStr("fixture-only-token"),
    )
    return PlanningConfiguration(
        _env_file=None, openai_api_key=None, planning_providers=(policy,), **changes
    )


@pytest.fixture(autouse=True)
def forbid_network(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        HttpPlanningProvider, "generate", Mock(side_effect=AssertionError("No live IO in tests"))
    )


def reply(text: str | None = None, usage: Usage | None = None) -> ModelReply:
    return ModelReply(
        text or json.dumps(response(definition())), usage or Usage(100, 20, 120), "resolved-fixture"
    )


def run(
    tmp_path: Path,
    *,
    replies: list[object] | None = None,
    limits: EvaluationLimits | None = None,
    execute: bool = True,
) -> tuple[dict[str, Any], Mock, Mock, Path]:
    provider = Mock()
    provider.generate.side_effect = replies or [reply()]
    factory = Mock(return_value=provider)
    output = tmp_path / "checkpoint.json"
    report = evaluate_live(
        settings(),
        "fixture",
        "fixture-model",
        limits or EvaluationLimits(),
        execute=execute,
        output=output,
        ledger_path=tmp_path / "budget.json",
        provider_factory=factory,
        now=lambda: NOW,
    )
    return report, provider, factory, output


def test_default_dry_run_is_one_case_without_provider_or_budget_access(tmp_path: Path) -> None:
    report, provider, factory, output = run(tmp_path, execute=False)
    factory.assert_not_called()
    provider.generate.assert_not_called()
    assert not (tmp_path / "budget.json").exists()
    assert stat.S_IMODE(output.stat().st_mode) == 0o600
    assert report["mode"] == "plan_only" and len(report["selected_case_ids"]) == 1
    assert report["missing_case_ids"] and report["release_gate"] == "incomplete"
    assert not report["live_provider_verified"]
    assert report["prompt_hash"] and report["schema_hash"] and report["catalog_hash"]


def test_known_usage_settles_actual_and_fixture_evidence_never_claims_live_quality(
    tmp_path: Path,
) -> None:
    report, provider, _, _ = run(tmp_path)
    assert provider.generate.call_count == 1
    assert report["charged_tokens"] == 120 and report["charged_cost_microusd"] == 20
    assert report["results"][0]["verdict"]["passed"]
    assert report["results"][0]["context_hash"]
    assert report["results"][0]["attempts"][0]["response_hash"]
    assert report["results"][0]["attempts"][0]["compiled_result_hash"]
    assert report["evidence"] == "injected_provider_test" and not report["live_provider_verified"]
    assert report["manual_review_status"] == "pending" and report["release_gate"] == "incomplete"
    packet = json.loads(provider.generate.call_args.args[0].messages[0].content)
    assert set(packet) == {
        "user_request",
        "data_context",
        "installed_catalog",
        "graph_schema",
    }
    assert "sample" not in packet and "expected" not in packet
    assert "East,A,10.10,2,USD" not in provider.generate.call_args.args[0].messages[0].content
    assert len(report["missing_case_ids"]) == 99


def test_schema_repairs_are_bounded_and_never_feed_oracle_labels(tmp_path: Path) -> None:
    limits = EvaluationLimits(max_repairs=2, max_tokens=200_000, max_cost_microusd=200_000)
    report, provider, _, _ = run(
        tmp_path, replies=[reply("bad-json"), reply("bad-json"), reply()], limits=limits
    )
    assert provider.generate.call_count == 3 and report["results"][0]["verdict"]["passed"]
    repair = provider.generate.call_args.args[0].messages[-1].content
    assert "validation_issues" in repair and "WRONG_CALCULATION" not in repair
    assert len(report["results"][0]["attempts"]) == 3


def test_evaluator_rejects_unexpected_prompt_context_before_dispatch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def extra_context(*args: Any, **kwargs: Any) -> ModelRequest:
        request = request_for(*args, **kwargs)
        first = request.messages[0]
        packet = json.loads(first.content)
        packet["example_graph"] = {"name": "Unrequested content"}
        return replace(request, messages=(replace(first, content=json.dumps(packet)),))

    monkeypatch.setattr(module, "request_for", extra_context)
    provider = Mock()
    with pytest.raises(EvaluationError, match="EVAL_SYNTHETIC_PIN_CHANGED"):
        evaluate_live(
            settings(),
            "fixture",
            "fixture-model",
            EvaluationLimits(),
            execute=True,
            output=tmp_path / "checkpoint.json",
            ledger_path=tmp_path / "budget.json",
            provider_factory=Mock(return_value=provider),
        )
    provider.generate.assert_not_called()


def test_valid_semantic_failure_is_not_repaired_against_ground_truth(tmp_path: Path) -> None:
    graph = definition()
    graph["nodes"][1]["config"]["metrics"][0]["operation"] = "max"
    report, provider, _, _ = run(tmp_path, replies=[reply(json.dumps(response(graph)))])
    assert provider.generate.call_count == 1
    assert report["results"][0]["verdict"]["failures"] == ("WRONG_CALCULATION",)


@pytest.mark.parametrize(
    "error",
    [
        ProviderError("PROVIDER_TIMEOUT", retryable=True),
        ProviderError("PROVIDER_UNAUTHORIZED", usage_unknown=False),
        ProviderError("PROVIDER_RATE_LIMIT", retryable=True, usage_unknown=False),
    ],
)
def test_provider_failures_never_retry_even_if_marked_retryable(
    tmp_path: Path, error: ProviderError
) -> None:
    report, provider, _, _ = run(tmp_path, replies=[error])
    assert provider.generate.call_count == 1 and report["stop_reason"] == error.code
    assert report["charged_tokens"] == (40_000 if error.usage_unknown else 0)
    assert report["charged_cost_microusd"] == (20_000 if error.usage_unknown else 0)


def test_partial_nonfinal_usage_retains_the_entire_reservation(tmp_path: Path) -> None:
    error = ProviderError("PROVIDER_INTERRUPTED", usage=Usage(100, 0, 100), usage_unknown=True)
    report, provider, _, _ = run(tmp_path, replies=[error])
    usage = report["results"][0]["attempts"][0]["usage"]
    assert provider.generate.call_count == 1 and usage["settlement"] == "UNKNOWN"
    assert usage["charged_tokens"] == 40_000 and usage["charged_cost_microusd"] == 20_000
    assert usage["counters"]["total_tokens"] == 100 and not usage["usage_final"]


def test_unknown_cost_also_retains_token_bound_and_stops(tmp_path: Path) -> None:
    report, provider, _, _ = run(
        tmp_path, replies=[reply(usage=Usage(100, 20, 120, cache_write_tokens=5))]
    )
    assert provider.generate.call_count == 1 and report["stop_reason"] == "EVAL_USAGE_UNKNOWN"
    assert report["charged_tokens"] == 40_000 and report["charged_cost_microusd"] == 20_000


def test_overage_records_actual_and_blocks_further_daily_admissions(tmp_path: Path) -> None:
    report, _, _, _ = run(tmp_path, replies=[reply(usage=Usage(40_001, 0, 40_001))])
    assert report["charged_tokens"] == 40_001 and report["stop_reason"] == "EVAL_USAGE_OVERAGE"
    with (
        BudgetLedger(
            tmp_path / "budget.json", settings(), EvaluationLimits(), lambda: NOW
        ).locked() as ledger,
        pytest.raises(EvaluationError, match="EVAL_BUDGET_EXHAUSTED"),
    ):
        ledger.reserve()


def test_crashed_reservation_remains_shared_across_sessions_and_policy_versions(
    tmp_path: Path,
) -> None:
    config = settings(planning_daily_tokens=40_000)
    path = tmp_path / "budget.json"
    with BudgetLedger(path, config, EvaluationLimits(), lambda: NOW).locked() as ledger:
        reservation = ledger.reserve()
    changed = config.model_copy(update={"planning_policy_version": "new-version"})
    with BudgetLedger(path, changed, EvaluationLimits(), lambda: NOW).locked() as ledger:
        assert reservation in ledger.data["reservations"]
        with pytest.raises(EvaluationError, match="EVAL_BUDGET_EXHAUSTED"):
            ledger.reserve()


def test_utc_midnight_keeps_old_unknown_charge_and_opens_new_period(tmp_path: Path) -> None:
    config = settings(planning_daily_tokens=40_000)
    path = tmp_path / "budget.json"
    with BudgetLedger(path, config, EvaluationLimits(), lambda: NOW).locked() as ledger:
        identifier = ledger.reserve()
    with BudgetLedger(
        path, config, EvaluationLimits(), lambda: NOW + timedelta(days=1)
    ).locked() as ledger:
        ledger.reserve()
        assert identifier in ledger.data["reservations"] and len(ledger.data["windows"]) == 2


def test_nonblocking_lock_prevents_concurrent_admission(tmp_path: Path) -> None:
    path = tmp_path / "budget.json"
    with (
        BudgetLedger(path, settings(), EvaluationLimits(), lambda: NOW).locked(),
        pytest.raises(EvaluationError, match="EVAL_BUDGET_BUSY"),
        BudgetLedger(path, settings(), EvaluationLimits(), lambda: NOW).locked(),
    ):
        pass


@pytest.mark.parametrize("content", [b"", b'{"payload":', b'{"checksum":"bad","payload":{}}'])
def test_partial_or_empty_existing_ledger_fails_closed(tmp_path: Path, content: bytes) -> None:
    path = tmp_path / "budget.json"
    path.write_bytes(content)
    path.chmod(0o600)
    with (
        pytest.raises(EvaluationError, match="EVAL_LEDGER_INVALID"),
        BudgetLedger(path, settings(), EvaluationLimits(), lambda: NOW).locked(),
    ):
        pass


def test_partial_writes_are_completed_or_fail_explicitly(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    original = os.write
    monkeypatch.setattr(os, "write", lambda fd, data: original(fd, data[: max(1, len(data) // 2)]))
    with module._checkpoint(tmp_path / "partial.json") as descriptor:
        module._write(descriptor, {"bounded": "data"}, 1000)
    assert json.loads((tmp_path / "partial.json").read_text()) == {"bounded": "data"}
    monkeypatch.setattr(os, "write", lambda *_: 0)
    with (
        module._checkpoint(tmp_path / "failed.json") as descriptor,
        pytest.raises(EvaluationError, match="EVAL_FILE_WRITE_FAILED"),
    ):
        module._write(descriptor, {"bounded": "data"}, 1000)


def test_symlink_hardlink_and_broad_file_permissions_are_refused(tmp_path: Path) -> None:
    original = tmp_path / "original"
    original.write_text("preserved")
    original.chmod(0o600)
    linked = tmp_path / "budget.json"
    linked.symlink_to(original)
    with (
        pytest.raises(EvaluationError),
        BudgetLedger(linked, settings(), EvaluationLimits(), lambda: NOW).locked(),
    ):
        pass
    linked.unlink()
    os.link(original, linked)
    with (
        pytest.raises(EvaluationError, match="EVAL_FILE_PERMISSIONS"),
        BudgetLedger(linked, settings(), EvaluationLimits(), lambda: NOW).locked(),
    ):
        pass
    linked.unlink()
    original.chmod(0o644)
    with (
        pytest.raises(EvaluationError, match="EVAL_FILE_PERMISSIONS"),
        BudgetLedger(original, settings(), EvaluationLimits(), lambda: NOW).locked(),
    ):
        pass
    assert original.read_text() == "preserved"


def test_symlink_or_world_readable_directory_is_refused(tmp_path: Path) -> None:
    actual = tmp_path / "actual"
    actual.mkdir(mode=0o700)
    link = tmp_path / "link"
    link.symlink_to(actual, target_is_directory=True)
    with pytest.raises(EvaluationError), module._checkpoint(link / "output.json"):
        pass
    actual.chmod(0o755)
    with (
        pytest.raises(EvaluationError, match="EVAL_DIRECTORY_PERMISSIONS"),
        module._checkpoint(actual / "output.json"),
    ):
        pass


def test_checkpoint_never_overwrites_existing_file(tmp_path: Path) -> None:
    path = tmp_path / "checkpoint.json"
    path.write_text("keep")
    with pytest.raises(EvaluationError, match="EVAL_CHECKPOINT_UNAVAILABLE"):
        run(tmp_path, execute=False)
    assert path.read_text() == "keep"


def test_stdout_summary_and_errors_exclude_responses_prompts_and_exception_text(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    report, _, _, _ = run(tmp_path, replies=[ProviderError("private-key-value")])
    assert report["stop_reason"] == "EVAL_PROVIDER_FAILURE"
    public = json.dumps(module.safe_summary(report))
    assert "private-key-value" not in public and "Sum revenue by region" not in public
    monkeypatch.setattr(
        module, "EvaluationSettings", Mock(side_effect=ValueError("private-api-key"))
    )
    assert module.main(["--provider", "fixture", "--model", "fixture-model"]) == 3
    assert "private-api-key" not in capsys.readouterr().err


@pytest.mark.parametrize(
    "changes",
    [
        {"max_cases": 0},
        {"max_cases": 101},
        {"max_repairs": 3},
        {"max_tokens": 500_001},
        {"max_cost_microusd": 1_000_001},
        {"max_cases": True},
    ],
)
def test_cli_limits_have_hard_ceilings(changes: dict[str, int]) -> None:
    with pytest.raises(EvaluationError, match="EVAL_LIMIT_INVALID"):
        replace(EvaluationLimits(), **changes)


def test_preflight_refuses_unknown_or_under_reserved_prices_without_factory(tmp_path: Path) -> None:
    for index, model in enumerate(
        (
            MODEL.model_copy(
                update={"input_microusd_per_million": None, "output_microusd_per_million": None}
            ),
            MODEL.model_copy(update={"output_microusd_per_million": 500_001}),
        )
    ):
        config = settings()
        policy = config.planning_providers[0].model_copy(update={"models": (model,)})
        config = config.model_copy(update={"planning_providers": (policy,)})
        factory = Mock()
        result = evaluate_live(
            config,
            "fixture",
            "fixture-model",
            EvaluationLimits(),
            execute=True,
            output=tmp_path / f"price-{index}.json",
            ledger_path=tmp_path / "budget.json",
            provider_factory=factory,
        )
        assert result["stop_reason"] in {"EVAL_PRICES_REQUIRED", "EVAL_PRICE_EXCEEDS_RESERVATION"}
        factory.assert_not_called()
    assert not (tmp_path / "budget.json").exists()


def test_configured_daily_cost_ceiling_is_shared_across_new_invocations(tmp_path: Path) -> None:
    config = settings(planning_daily_cost_microusd=20_000)
    path = tmp_path / "budget.json"
    with BudgetLedger(path, config, EvaluationLimits(), lambda: NOW).locked() as ledger:
        identifier = ledger.reserve()
        ledger.settle(identifier, Usage(100, 20, 120), MODEL, final=True)
    with (
        BudgetLedger(path, config, EvaluationLimits(), lambda: NOW).locked() as ledger,
        pytest.raises(EvaluationError, match="EVAL_BUDGET_EXHAUSTED"),
    ):
        ledger.reserve()


def test_invalid_output_is_still_graded_if_budget_blocks_its_repair(tmp_path: Path) -> None:
    report, provider, _, _ = run(tmp_path, replies=[reply("bad-json")])
    assert provider.generate.call_count == 1
    assert report["stop_reason"] == "EVAL_BUDGET_EXHAUSTED"
    assert report["results"][0]["verdict"]["output_valid"] is False
    assert module.safe_summary(report)["first_attempt_passes"] == 0


@pytest.mark.parametrize("relative", [module.CORPUS, EDIT_FIXTURE])
def test_changed_synthetic_inputs_are_rejected_before_any_provider_or_checkpoint(
    tmp_path: Path,
    relative: str,
) -> None:
    import shutil

    for original in (module.CORPUS, EDIT_FIXTURE):
        target = tmp_path / original
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(module.ROOT / original, target)
    path = tmp_path / relative
    changed = json.loads(path.read_text())
    if "cases" in changed:
        changed["cases"][0]["prompt"] = "private fixture change"
    else:
        changed["name"] = "private fixture change"
    path.write_text(json.dumps(changed))
    factory = Mock()
    with pytest.raises(EvaluationError, match="EVAL_SYNTHETIC_PIN_CHANGED"):
        evaluate_live(
            settings(),
            "fixture",
            "fixture-model",
            EvaluationLimits(),
            execute=True,
            output=tmp_path / "checkpoint.json",
            root=tmp_path,
            ledger_path=tmp_path / "budget.json",
            provider_factory=factory,
        )
    factory.assert_not_called()
    assert not (tmp_path / "checkpoint.json").exists()


def test_all100_pinned_case_contexts_fit_wire_without_oracle_rows_or_live_claims(
    tmp_path: Path,
) -> None:
    value = response(None)
    value.update(kind="unsupported", proposed_change=None, blockers=["Fixture-only response."])
    provider = Mock()
    provider.generate.return_value = reply(json.dumps(value), Usage(0, 0, 0))
    report = evaluate_live(
        settings(),
        "fixture",
        "fixture-model",
        EvaluationLimits(max_cases=100, max_tokens=500_000, max_cost_microusd=1_000_000),
        execute=True,
        output=tmp_path / "all-cases.json",
        ledger_path=tmp_path / "budget.json",
        provider_factory=Mock(return_value=provider),
        now=lambda: NOW,
    )
    assert provider.generate.call_count == 100
    assert len(report["results"]) == 100 and not report["missing_case_ids"]
    assert not report["live_provider_verified"] and report["manual_review_status"] == "pending"
    for call in provider.generate.call_args_list:
        packet = json.loads(call.args[0].messages[0].content)
        assert "sample" not in packet and "expected" not in packet
        assert set(packet["data_context"]) <= {
            "workflow_id",
            "definition",
            "draft_edit_token",
            "columns",
            "source_format",
            "sheet_name",
            "header_row",
        }


def test_repairs_shrink_before_reservation_when_wire_bounds_reject_large_candidate(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    original = request_body

    def bounded(profile, request, **kwargs):  # type: ignore[no-untyped-def]
        if any(
            message.role == "assistant" and len(message.content) > 100
            for message in request.messages
        ):
            raise ProviderError("REQUEST_INVALID", usage_unknown=False)
        return original(profile, request, **kwargs)

    monkeypatch.setattr(module, "request_body", bounded)
    report, provider, _, _ = run(
        tmp_path,
        replies=[reply("x" * 8000), reply()],
        limits=EvaluationLimits(max_tokens=100_000, max_cost_microusd=100_000),
    )
    assert provider.generate.call_count == 2 and report["results"][0]["verdict"]["passed"]
    assert len(provider.generate.call_args.args[0].messages[1].content) <= 100


def test_cache_write_ceiling_prices_actual_counter_shape_and_keeps_old_unknown_charge(
    tmp_path: Path,
) -> None:
    counters = Usage(5110, 741, 5851, cached_input_tokens=0, cache_write_tokens=5107)
    path = tmp_path / "budget.json"
    # Simulate the already-completed historical attempt under its original policy.
    with BudgetLedger(path, settings(), EvaluationLimits(), lambda: NOW).locked() as ledger:
        identifier = ledger.reserve()
        old = ledger.settle(identifier, counters, MODEL, final=True)
        assert old["settlement"] == "UNKNOWN"
    new_model = MODEL.model_copy(update={"cache_write_microusd_per_million": 250_000})
    config = settings()
    config = config.model_copy(
        update={
            "planning_providers": (
                config.planning_providers[0].model_copy(update={"models": (new_model,)}),
            )
        }
    )
    with BudgetLedger(path, config, EvaluationLimits(), lambda: NOW).locked() as ledger:
        window = ledger.data["windows"][NOW.date().isoformat()]
        assert window["charged_tokens"] == 40_000 and window["charged_cost"] == 20_000
    provider = Mock()
    provider.generate.return_value = reply(usage=counters)
    report = evaluate_live(
        config,
        "fixture",
        "fixture-model",
        EvaluationLimits(),
        execute=True,
        output=tmp_path / "new-policy.json",
        ledger_path=path,
        provider_factory=Mock(return_value=provider),
        now=lambda: NOW,
    )
    assert report["charged_tokens"] == 5851 and report["charged_cost_microusd"] == 1648
    assert report["results"][0]["verdict"]["passed"]
    with BudgetLedger(path, config, EvaluationLimits(), lambda: NOW).locked() as ledger:
        window = ledger.data["windows"][NOW.date().isoformat()]
        assert window["charged_tokens"] == 40_000 + 5851
        assert window["charged_cost"] == 20_000 + 1648


def test_unknown_cache_price_preserves_returned_semantic_evidence_without_retry(
    tmp_path: Path,
) -> None:
    report, provider, _, _ = run(
        tmp_path, replies=[reply(usage=Usage(100, 20, 120, cache_write_tokens=5))]
    )
    assert report["stop_reason"] == "EVAL_USAGE_UNKNOWN" and provider.generate.call_count == 1
    assert report["results"][0]["verdict"]["passed"]
    assert report["results"][0]["attempts"][0]["compiled_result_hash"]
    assert len(report["missing_case_ids"]) == 99
