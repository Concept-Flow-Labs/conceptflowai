"""Opt-in synthetic planning evaluation, with private checkpoints and shared budgets.

No workspace, database, artifact or connector is read. Dry runs never construct a
provider. Unknown/crashed reservations are never automatically released. This is
an evaluation accounting bound, not a provider billing guarantee or human review.
"""

from __future__ import annotations

import argparse
import fcntl
import hashlib
import json
import os
import re
import stat
import sys
from collections.abc import Callable, Iterator
from contextlib import contextmanager, suppress
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

from pydantic_settings import SettingsConfigDict

from conceptflowai.nodes.registry import installed_kernel
from conceptflowai.planning.configuration import ModelPolicy, PlanningConfiguration, ProviderPolicy
from conceptflowai.planning.domain import (
    PROMPT_VERSION,
    PlanningCompileError,
    compile_candidate,
    model_output_schema,
)
from conceptflowai.planning.evaluation import (
    EDIT_FIXTURE,
    HISTORICAL_EDIT_FIXTURE,
    case_context,
    evaluate_case,
)
from conceptflowai.planning.evaluation_scope import scope_annotation
from conceptflowai.planning.prompts import (
    catalog_snapshot,
    prompt_hash,
    provider_catalog,
    request_for,
)
from conceptflowai.planning.provider_types import (
    MAX_OUTPUT_BYTES,
    ModelReply,
    ModelRequest,
    PlanningProvider,
    ProviderError,
    Usage,
)
from conceptflowai.planning.provider_wire import request_body
from conceptflowai.planning.service import policy_hash
from conceptflowai.planning.worker import configured_provider, priced_usage
from conceptflowai.workflows.documents import PatchRequest, admit_draft, canonical_hash
from conceptflowai.workflows.validation import workflow_schema

ROOT = Path(__file__).resolve().parents[3]
DIRECTORY = ROOT / ".cache/planning-evaluation"
CORPUS = "tests/fixtures/planning_cases.v2.json"
CORPUS_HASH = "2b17fd78ab74e68e9218dd678c164e0a87ad50dc01e25512f83967c3ef2f21fa"
BASE_HASH = "70b882f38596169f39af5844e7232e5fc7bcf9794b1165f8c48d96cec26074fe"
RESERVE_TOKENS = 40_000
RESERVE_COST = 20_000
MAX_LEDGER_BYTES = 2_097_152
MAX_CHECKPOINT_BYTES = 33_554_432
ProviderFactory = Callable[[ProviderPolicy], PlanningProvider]


class EvaluationError(Exception):
    """Safe fixed classifications; never wrap a provider body or key."""


class EvaluationSettings(PlanningConfiguration):
    model_config = SettingsConfigDict(
        env_file=ROOT / ".env", extra="ignore", hide_input_in_errors=True
    )


@dataclass(frozen=True)
class EvaluationLimits:
    max_cases: int = 1
    start_at: int = 0
    max_repairs: int = 2
    max_tokens: int = RESERVE_TOKENS
    max_cost_microusd: int = RESERVE_COST

    def __post_init__(self) -> None:
        for value, lower, upper in (
            (self.max_cases, 1, 100),
            (self.start_at, 0, 99),
            (self.max_repairs, 0, 2),
            (self.max_tokens, 1, 500_000),
            (self.max_cost_microusd, 1, 1_000_000),
        ):
            if type(value) is not int or not lower <= value <= upper:
                raise EvaluationError("EVAL_LIMIT_INVALID")


def _json(value: object) -> bytes:
    return json.dumps(
        value, ensure_ascii=True, sort_keys=True, separators=(",", ":"), allow_nan=False
    ).encode()


def _pairs(items: list[tuple[str, Any]]) -> dict[str, Any]:
    if len(dict(items)) != len(items):
        raise EvaluationError("EVAL_FILE_INVALID")
    return dict(items)


@contextmanager
def _directory(path: Path, *, create: bool, private: bool = True) -> Iterator[int]:
    """Walk by directory descriptors, rejecting symlinks including parent links."""
    path = path.absolute()
    if ".." in path.parts:
        raise EvaluationError("EVAL_PATH_INVALID")
    descriptor = os.open(path.anchor, os.O_RDONLY | os.O_DIRECTORY)
    try:
        for part in path.parts[1:]:
            if create:
                with suppress(FileExistsError):
                    os.mkdir(part, 0o700, dir_fd=descriptor)
            child = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=descriptor)
            os.close(descriptor)
            descriptor = child
        details = os.fstat(descriptor)
        if private and (details.st_uid != os.getuid() or stat.S_IMODE(details.st_mode) != 0o700):
            raise EvaluationError("EVAL_DIRECTORY_PERMISSIONS")
        yield descriptor
    except OSError:
        raise EvaluationError("EVAL_PATH_UNAVAILABLE") from None
    finally:
        os.close(descriptor)


def _private(descriptor: int, maximum: int) -> None:
    value = os.fstat(descriptor)
    if (
        not stat.S_ISREG(value.st_mode)
        or value.st_uid != os.getuid()
        or value.st_nlink != 1
        or stat.S_IMODE(value.st_mode) != 0o600
        or value.st_size > maximum
    ):
        raise EvaluationError("EVAL_FILE_PERMISSIONS")


def _write(descriptor: int, value: object, maximum: int) -> None:
    data = _json(value) + b"\n"
    if len(data) > maximum:
        raise EvaluationError("EVAL_FILE_LIMIT")
    os.lseek(descriptor, 0, os.SEEK_SET)
    offset = 0
    while offset < len(data):
        written = os.write(descriptor, data[offset:])
        if written <= 0:
            raise EvaluationError("EVAL_FILE_WRITE_FAILED")
        offset += written
    os.ftruncate(descriptor, len(data))
    os.fsync(descriptor)


@contextmanager
def _checkpoint(path: Path) -> Iterator[int]:
    with _directory(path.parent, create=True) as parent:
        descriptor = -1
        try:
            descriptor = os.open(
                path.name, os.O_RDWR | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=parent
            )
            _private(descriptor, MAX_CHECKPOINT_BYTES)
            os.fsync(parent)
            yield descriptor
        except OSError:
            raise EvaluationError("EVAL_CHECKPOINT_UNAVAILABLE") from None
        finally:
            if descriptor >= 0:
                os.close(descriptor)


class BudgetLedger:
    """One flock covers a run; concurrent evaluators fail busy instead of overspend.

    A partial JSON write fails closed on the next run. Reservations are persisted
    before dispatch; a process crash retains them without guessing zero usage.
    """

    def __init__(
        self,
        path: Path,
        settings: PlanningConfiguration,
        limits: EvaluationLimits,
        now: Callable[[], datetime],
    ) -> None:
        self.path, self.settings, self.limits, self.now = path, settings, limits, now
        self.descriptor = -1
        self.data: dict[str, Any] = {}
        self.run_tokens = self.run_cost = 0

    @contextmanager
    def locked(self) -> Iterator[BudgetLedger]:
        with _directory(self.path.parent, create=True) as parent:
            try:
                try:
                    self.descriptor = os.open(
                        self.path.name,
                        os.O_RDWR | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                        0o600,
                        dir_fd=parent,
                    )
                    created = True
                except FileExistsError:
                    self.descriptor = os.open(
                        self.path.name, os.O_RDWR | os.O_NOFOLLOW, dir_fd=parent
                    )
                    created = False
                _private(self.descriptor, MAX_LEDGER_BYTES)
                try:
                    fcntl.flock(self.descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except BlockingIOError:
                    raise EvaluationError("EVAL_BUDGET_BUSY") from None
                size = os.fstat(self.descriptor).st_size
                if size:
                    raw = os.read(self.descriptor, MAX_LEDGER_BYTES + 1)
                    envelope = json.loads(raw, object_pairs_hook=_pairs)
                    if (
                        not isinstance(envelope, dict)
                        or set(envelope) != {"checksum", "payload"}
                        or envelope["checksum"]
                        != hashlib.sha256(_json(envelope["payload"])).hexdigest()
                    ):
                        raise EvaluationError("EVAL_LEDGER_INVALID")
                    self.data = envelope["payload"]
                    self._validate()
                else:
                    if not created:
                        raise EvaluationError("EVAL_LEDGER_INVALID")
                    self.data = {"version": 1, "windows": {}, "reservations": {}}
                    self._save()
                    os.fsync(parent)
                yield self
            except (OSError, ValueError, TypeError, KeyError, RecursionError):
                raise EvaluationError("EVAL_LEDGER_INVALID") from None
            finally:
                if self.descriptor >= 0:
                    os.close(self.descriptor)
                    self.descriptor = -1

    def _validate(self) -> None:
        data = self.data
        if (
            not isinstance(data, dict)
            or set(data) != {"version", "windows", "reservations"}
            or data["version"] != 1
            or not isinstance(data["windows"], dict)
            or not isinstance(data["reservations"], dict)
            or len(data["windows"]) > 3660
            or len(data["reservations"]) > 10_000
        ):
            raise EvaluationError("EVAL_LEDGER_INVALID")
        sums: dict[str, int] = {}
        for key, record in data["reservations"].items():
            if (
                re.fullmatch(r"[0-9a-f]{32}", key) is None
                or not isinstance(record, dict)
                or set(record) != {"day"}
                or record["day"] not in data["windows"]
            ):
                raise EvaluationError("EVAL_LEDGER_INVALID")
            sums[record["day"]] = sums.get(record["day"], 0) + 1
        fields = {
            "token_limit",
            "cost_limit",
            "reserved_tokens",
            "reserved_cost",
            "charged_tokens",
            "charged_cost",
            "blocked",
        }
        for day, record in data["windows"].items():
            if (
                not isinstance(day, str)
                or datetime.strptime(day, "%Y-%m-%d").strftime("%Y-%m-%d") != day
                or not isinstance(record, dict)
                or set(record) != fields
                or any(
                    type(record[name]) is not int or not 0 <= record[name] <= 10**15
                    for name in fields - {"blocked"}
                )
                or type(record["blocked"]) is not bool
                or not 1 <= record["token_limit"] <= 500_000
                or not 1 <= record["cost_limit"] <= 1_000_000
                or record["reserved_tokens"] != sums.get(day, 0) * RESERVE_TOKENS
                or record["reserved_cost"] != sums.get(day, 0) * RESERVE_COST
            ):
                raise EvaluationError("EVAL_LEDGER_INVALID")

    def _save(self) -> None:
        _write(
            self.descriptor,
            {"payload": self.data, "checksum": hashlib.sha256(_json(self.data)).hexdigest()},
            MAX_LEDGER_BYTES,
        )

    def reserve(self) -> str:
        day = self.now().astimezone(UTC).date().isoformat()
        tokens = min(self.settings.planning_daily_tokens, 500_000)
        cost = min(self.settings.planning_daily_cost_microusd, 1_000_000)
        window = self.data["windows"].setdefault(
            day,
            dict(
                token_limit=tokens,
                cost_limit=cost,
                reserved_tokens=0,
                reserved_cost=0,
                charged_tokens=0,
                charged_cost=0,
                blocked=False,
            ),
        )
        window["token_limit"] = min(window["token_limit"], tokens)
        window["cost_limit"] = min(window["cost_limit"], cost)
        if (
            window["blocked"]
            or self.run_tokens + RESERVE_TOKENS > self.limits.max_tokens
            or self.run_cost + RESERVE_COST > self.limits.max_cost_microusd
            or window["charged_tokens"] + window["reserved_tokens"] + RESERVE_TOKENS
            > window["token_limit"]
            or window["charged_cost"] + window["reserved_cost"] + RESERVE_COST
            > window["cost_limit"]
        ):
            raise EvaluationError("EVAL_BUDGET_EXHAUSTED")
        if len(self.data["reservations"]) >= 10_000 or len(self.data["windows"]) > 3660:
            raise EvaluationError("EVAL_LEDGER_LIMIT")
        identifier = uuid4().hex
        self.data["reservations"][identifier] = {"day": day}
        window["reserved_tokens"] += RESERVE_TOKENS
        window["reserved_cost"] += RESERVE_COST
        self._save()
        return identifier

    def settle(
        self,
        reservation: str,
        usage: Usage | None,
        model: ModelPolicy,
        *,
        final: bool,
        known_no_usage: bool = False,
    ) -> dict[str, Any]:
        if known_no_usage:
            usage, final = Usage(0, 0, 0), True
        counters = asdict(usage) if usage is not None else {}
        valid = (usage is None or usage.valid) and all(
            value is None or type(value) is int and 0 <= value <= 10**12
            for value in counters.values()
        )
        if usage is not None and usage.complete:
            assert (
                usage.input_tokens is not None
                and usage.output_tokens is not None
                and usage.total_tokens is not None
            )
            valid = valid and usage.total_tokens >= usage.input_tokens + usage.output_tokens
            valid = valid and (usage.cached_input_tokens or 0) <= usage.input_tokens
        complete = bool(valid and usage is not None and usage.complete and final)
        lower_tokens = max(
            [0, *(value for value in counters.values() if type(value) is int and value >= 0)]
        )
        if (
            usage is not None
            and type(usage.input_tokens) is int
            and type(usage.output_tokens) is int
        ):
            lower_tokens = max(lower_tokens, usage.input_tokens + usage.output_tokens)
        priced = priced_usage(usage, model, final=complete) if valid and usage is not None else None
        known_cost = priced.cost_microusd if priced else None
        known = complete and known_cost is not None
        lower_price = (
            priced_usage(usage, model, final=True).cost_microusd
            if valid and usage is not None and usage.complete
            else None
        )
        charged_tokens = lower_tokens if known else max(RESERVE_TOKENS, lower_tokens)
        charged_cost = known_cost if known else max(RESERVE_COST, lower_price or 0)
        assert charged_cost is not None
        anomaly = charged_tokens > RESERVE_TOKENS or charged_cost > RESERVE_COST
        window = self.data["windows"][self.data["reservations"][reservation]["day"]]
        window["reserved_tokens"] -= RESERVE_TOKENS
        window["reserved_cost"] -= RESERVE_COST
        window["charged_tokens"] += charged_tokens
        window["charged_cost"] += charged_cost
        window["blocked"] = window["blocked"] or anomaly or not valid
        del self.data["reservations"][reservation]
        self.run_tokens += charged_tokens
        self.run_cost += charged_cost
        self._save()
        return {
            "counters": counters,
            "usage_final": final,
            "settlement": "KNOWN" if known else "UNKNOWN",
            "charged_tokens": charged_tokens,
            "charged_cost_microusd": charged_cost,
            "anomaly": anomaly,
        }


def _synthetic(root: Path) -> tuple[dict[str, Any], dict[str, Any]]:
    values = []
    for relative, digest in ((CORPUS, CORPUS_HASH), (EDIT_FIXTURE, BASE_HASH)):
        path = root / relative
        with _directory(path.parent, create=False, private=False) as parent:
            descriptor = os.open(path.name, os.O_RDONLY | os.O_NOFOLLOW, dir_fd=parent)
            try:
                if not stat.S_ISREG(os.fstat(descriptor).st_mode):
                    raise EvaluationError("EVAL_CORPUS_INVALID")
                raw = os.read(descriptor, 262_145)
            finally:
                os.close(descriptor)
        if len(raw) > 262_144 or hashlib.sha256(raw).hexdigest() != digest:
            raise EvaluationError("EVAL_SYNTHETIC_PIN_CHANGED")
        values.append(json.loads(raw, object_pairs_hook=_pairs))
    corpus, base = values
    if (
        corpus.get("synthetic_only") is not True
        or len(corpus.get("cases", [])) != 100
        or any(
            case["context"].get("base_fixture") not in (None, HISTORICAL_EDIT_FIXTURE)
            for case in corpus["cases"]
        )
    ):
        raise EvaluationError("EVAL_CORPUS_INVALID")
    return corpus, base


def _policy(
    settings: PlanningConfiguration, provider_id: str, model_id: str
) -> tuple[ProviderPolicy, ModelPolicy]:
    # This local copy enables selection only; deployment flags/environment are untouched.
    enabled = settings.model_copy(update={"planning_enabled": True})
    for provider in enabled.provider_policies():
        if provider.id == provider_id:
            for model in provider.models:
                if model.id == model_id:
                    return provider, model
    raise EvaluationError("EVAL_PROVIDER_NOT_CONFIGURED")


def _pricing(model: ModelPolicy) -> None:
    if model.input_microusd_per_million is None or model.output_microusd_per_million is None:
        raise EvaluationError("EVAL_PRICES_REQUIRED")
    rate = max(
        model.input_microusd_per_million,
        model.output_microusd_per_million,
        model.cached_input_microusd_per_million or 0,
        model.cache_write_microusd_per_million or 0,
    )
    if (RESERVE_TOKENS * rate + 999_999) // 1_000_000 > RESERVE_COST:
        raise EvaluationError("EVAL_PRICE_EXCEEDS_RESERVATION")


def _repair(error: PlanningCompileError, text: str) -> dict[str, Any]:
    candidate = text.encode("utf-8", errors="replace")[:8000].decode("utf-8", errors="ignore")
    issues = [{"code": issue.code, "path": issue.path} for issue in error.issues[:20]]
    return {"candidate": candidate, "issues": issues or [{"code": error.code, "path": "/"}]}


def _bounded_request(
    payload: dict[str, Any],
    provider: ProviderPolicy,
    model: str,
    settings: PlanningConfiguration,
    repairs: tuple[dict[str, Any], ...],
) -> ModelRequest:
    while True:
        request = request_for(
            payload,
            model=model,
            max_output_tokens=settings.planning_max_output_tokens,
            timeout_seconds=settings.planning_timeout_seconds,
            repairs=repairs,
        )
        try:
            request_body(
                provider.profile,
                request,
                reasoning_effort=provider.reasoning_effort,
                endpoint=provider.endpoint,
            )
        except ProviderError:
            if not repairs or not repairs[0]["candidate"]:
                raise EvaluationError("EVAL_REQUEST_INVALID") from None
            repairs = (
                {
                    **repairs[0],
                    "candidate": repairs[0]["candidate"][: len(repairs[0]["candidate"]) // 2],
                },
            )
        else:
            return request


def evaluate_live(
    settings: PlanningConfiguration,
    provider_id: str,
    model_id: str,
    limits: EvaluationLimits,
    *,
    execute: bool = False,
    output: Path,
    root: Path = ROOT,
    ledger_path: Path = DIRECTORY / "budget.v1.json",
    provider_factory: ProviderFactory = configured_provider,
    now: Callable[[], datetime] = lambda: datetime.now(UTC),
) -> dict[str, Any]:
    """Only this explicit execution boundary can call a configured provider."""
    if output.absolute() == ledger_path.absolute():
        raise EvaluationError("EVAL_PATH_INVALID")
    corpus, base = _synthetic(root)
    cases = corpus["cases"][limits.start_at : limits.start_at + limits.max_cases]
    provider_policy, model = _policy(settings, provider_id, model_id)
    implementations = installed_kernel().installed_implementations()
    catalog = catalog_snapshot(implementations)
    repairs_allowed = min(limits.max_repairs, settings.planning_max_attempts - 1)
    report: dict[str, Any] = {
        "evaluation_schema_version": "1.0",
        "mode": "live_execution" if execute else "plan_only",
        "run_id": uuid4().hex,
        "created_at": now().astimezone(UTC).isoformat(),
        "provider": provider_id,
        "model": model_id,
        "provider_profile": provider_policy.profile.value,
        "prompt_version": PROMPT_VERSION,
        "prompt_hash": prompt_hash(),
        "schema_hash": canonical_hash(model_output_schema()),
        "catalog_hash": catalog["registry_hash"],
        "corpus_hash": CORPUS_HASH,
        "corpus_profile": corpus["profile"],
        "corpus_schema_version": corpus["schema_version"],
        "scope_annotation": scope_annotation(corpus["cases"]),
        "base_fixture_hash": BASE_HASH,
        "model_policy_hash": policy_hash(provider_policy, model),
        "limits": asdict(limits),
        "selected_case_ids": [case["id"] for case in cases],
        "corpus_cases": 100,
        "missing_case_ids": [case["id"] for case in corpus["cases"]],
        "evidence": "plan_only"
        if not execute
        else "live_provider_run"
        if provider_factory is configured_provider
        else "injected_provider_test",
        "results": [],
        "stop_reason": None,
        "live_provider_verified": False,
        "manual_review_status": "pending",
        "release_gate": "incomplete",
        "charged_tokens": 0,
        "charged_cost_microusd": 0,
    }
    with _checkpoint(output) as checkpoint:
        _write(checkpoint, report, MAX_CHECKPOINT_BYTES)
        if not execute:
            return report
        try:
            _pricing(model)
            provider = provider_factory(provider_policy)
        except EvaluationError as error:
            report["stop_reason"] = str(error)
            _write(checkpoint, report, MAX_CHECKPOINT_BYTES)
            return report
        except ValueError:
            report["stop_reason"] = "EVAL_PROVIDER_CONFIGURATION"
            _write(checkpoint, report, MAX_CHECKPOINT_BYTES)
            return report
        ledger = BudgetLedger(ledger_path, settings, limits, now)
        with ledger.locked():
            for case in cases:
                context = case_context(case, root)
                if context.definition is not None and context.definition != admit_draft(
                    base, context.workflow_id
                ):
                    raise EvaluationError("EVAL_SYNTHETIC_PIN_CHANGED")
                payload = {
                    "prompt": case["prompt"],
                    "context": {
                        "workflow_id": str(context.workflow_id),
                        "definition": context.definition,
                        "draft_edit_token": context.draft_edit_token,
                        "columns": list(context.columns),
                        "source_format": context.source_format,
                        "sheet_name": context.sheet_name,
                        "header_row": context.header_row,
                    },
                    "catalog": catalog,
                    "patch_schema": PatchRequest.model_json_schema(),
                }
                record: dict[str, Any] = {
                    "case_id": case["id"],
                    "context_hash": canonical_hash(payload["context"]),
                    "attempts": [],
                    "verdict": None,
                }
                report["results"].append(record)
                repairs: tuple[dict[str, Any], ...] = ()
                for number in range(repairs_allowed + 1):
                    request = _bounded_request(
                        payload, provider_policy, model_id, settings, repairs
                    )
                    packet = json.loads(request.messages[0].content)
                    expected_packet = {
                        "user_request": case["prompt"],
                        "data_context": payload["context"],
                        "installed_catalog": provider_catalog(catalog),
                    }
                    if context.definition is None:
                        expected_packet["graph_schema"] = workflow_schema()
                    else:
                        expected_packet["patch_schema"] = payload["patch_schema"]
                    if packet != expected_packet:
                        raise EvaluationError("EVAL_SYNTHETIC_PIN_CHANGED")
                    try:
                        reservation = ledger.reserve()
                    except EvaluationError as error:
                        report["stop_reason"] = str(error)
                        break
                    attempt: dict[str, Any] = {
                        "number": number + 1,
                        "reservation_id": reservation,
                        "request_hash": canonical_hash(asdict(request)),
                        "state": "RESERVED",
                        "usage": None,
                        "response": None,
                        "error_code": None,
                    }
                    record["attempts"].append(attempt)
                    _write(checkpoint, report, MAX_CHECKPOINT_BYTES)
                    reply: ModelReply | None = None
                    try:
                        reply = provider.generate(request)
                    except ProviderError as error:
                        attempt["error_code"] = (
                            error.code
                            if re.fullmatch(r"[A-Z][A-Z0-9_]{0,63}", error.code)
                            else "EVAL_PROVIDER_FAILURE"
                        )
                        attempt["usage"] = ledger.settle(
                            reservation,
                            error.usage,
                            model,
                            final=not error.usage_unknown,
                            known_no_usage=not error.usage_unknown and error.usage is None,
                        )
                    except (Exception, KeyboardInterrupt):
                        attempt["error_code"] = "EVAL_PROVIDER_INTERRUPTED"
                        attempt["usage"] = ledger.settle(reservation, None, model, final=False)
                    else:
                        attempt["usage"] = ledger.settle(
                            reservation, reply.usage, model, final=True
                        )
                        attempt["resolved_model"] = reply.model[:200]
                        attempt["provider_request_id"] = reply.request_id
                        if len(reply.text.encode("utf-8", errors="replace")) > MAX_OUTPUT_BYTES:
                            attempt["error_code"] = "EVAL_OUTPUT_TOO_LARGE"
                        else:
                            attempt["response"] = reply.text
                            attempt["response_hash"] = hashlib.sha256(
                                reply.text.encode("utf-8", errors="surrogatepass")
                            ).hexdigest()
                            report["live_provider_verified"] = (
                                provider_factory is configured_provider
                            )
                    attempt["state"] = "SETTLED"
                    report["charged_tokens"] = ledger.run_tokens
                    report["charged_cost_microusd"] = ledger.run_cost
                    usage = attempt["usage"]
                    invalid: PlanningCompileError | None = None
                    if reply is not None and attempt["response"] is not None:
                        try:
                            compiled = compile_candidate(reply.text, context, implementations)
                            attempt["compiled_result_hash"] = canonical_hash(
                                compiled.model_dump(mode="json")
                            )
                        except PlanningCompileError as error:
                            invalid = error
                            attempt["validation_code"] = error.code
                        verdict = evaluate_case(case, reply.text, root)
                        attempt["verdict"] = {**asdict(verdict), "passed": verdict.passed}
                        record["verdict"] = attempt["verdict"]
                        if case["id"] in report["missing_case_ids"]:
                            report["missing_case_ids"].remove(case["id"])
                        _write(checkpoint, report, MAX_CHECKPOINT_BYTES)
                    if attempt["error_code"] or usage["settlement"] != "KNOWN" or usage["anomaly"]:
                        report["stop_reason"] = attempt["error_code"] or (
                            "EVAL_USAGE_OVERAGE" if usage["anomaly"] else "EVAL_USAGE_UNKNOWN"
                        )
                        _write(checkpoint, report, MAX_CHECKPOINT_BYTES)
                        break
                    if invalid is not None and number < repairs_allowed:
                        assert reply is not None
                        repairs = (_repair(invalid, reply.text),)
                        continue
                    break
                if report["stop_reason"]:
                    break
    return report


def safe_summary(report: dict[str, Any]) -> dict[str, Any]:
    results = report["results"]
    verdicts = [item["verdict"] for item in results if item["verdict"] is not None]
    return {
        "mode": report["mode"],
        "provider": report["provider"],
        "model": report["model"],
        "selected_cases": len(report["selected_case_ids"]),
        "evaluated_cases": len(verdicts),
        "deterministic_passes": sum(item["passed"] for item in verdicts),
        "first_attempt_passes": sum(
            bool(item["attempts"] and item["attempts"][0].get("verdict", {}).get("passed"))
            for item in results
        ),
        "repair_calls": sum(max(0, len(item["attempts"]) - 1) for item in results),
        "charged_tokens": report["charged_tokens"],
        "charged_cost_microusd": report["charged_cost_microusd"],
        "stop_reason": report["stop_reason"],
        "manual_review_status": "pending",
        "release_gate": "incomplete",
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--provider", required=True)
    parser.add_argument("--model", required=True)
    parser.add_argument("--execute", action="store_true")
    parser.add_argument("--max-cases", type=int, default=1)
    parser.add_argument(
        "--start-at", type=int, default=0, help="Zero-based offset into the pinned100-case corpus"
    )
    parser.add_argument("--max-repairs", type=int, default=2)
    parser.add_argument("--max-tokens", type=int, default=RESERVE_TOKENS)
    parser.add_argument("--max-cost-microusd", type=int, default=RESERVE_COST)
    parser.add_argument("--output", type=Path)
    arguments = parser.parse_args(argv)
    try:
        settings = EvaluationSettings()
        limits = EvaluationLimits(
            arguments.max_cases,
            arguments.start_at,
            arguments.max_repairs,
            arguments.max_tokens,
            arguments.max_cost_microusd,
        )
        report = evaluate_live(
            settings,
            arguments.provider,
            arguments.model,
            limits,
            execute=arguments.execute,
            output=arguments.output or DIRECTORY / ("checkpoint-" + uuid4().hex + ".json"),
        )
        print(json.dumps(safe_summary(report), sort_keys=True))
        if not arguments.execute:
            return 0
        verdicts = [
            record["verdict"] for record in report["results"] if record["verdict"] is not None
        ]
        if any(not verdict["passed"] for verdict in verdicts):
            return 1
        return 2  # Coverage and human review are always incomplete at this boundary.
    except (Exception, KeyboardInterrupt):
        print(
            "AI evaluation stopped safely; inspect configuration and the private checkpoint.",
            file=sys.stderr,
        )
        return 3


if __name__ == "__main__":
    raise SystemExit(main())
