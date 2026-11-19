"""Finite local IO lifetime without claiming cancellation of remote acceptance."""

from __future__ import annotations

import asyncio
import re
from collections.abc import Callable, Coroutine
from dataclasses import dataclass
from typing import Any

from conceptflowai.delivery.mail_types import DeliveryOutcome, DeliveryReceipt

_SAFE_ID = re.compile(r"^[A-Za-z0-9._:@<>+\-/=]{1,255}$")


def safe_identifier(value: Any) -> str | None:
    return (
        value
        if isinstance(value, str) and "://" not in value and _SAFE_ID.fullmatch(value)
        else None
    )


def stopped(check: Callable[[], bool] | None) -> bool:
    if check is None:
        return False
    try:
        return check()
    except Exception:
        return True


@dataclass
class SendState:
    possible_commit: bool = False
    receipt: DeliveryReceipt | None = None


def uncertain(state: SendState, code: str) -> DeliveryReceipt:
    if state.receipt is not None:
        return state.receipt
    return DeliveryReceipt(
        DeliveryOutcome.INDETERMINATE if state.possible_commit else DeliveryOutcome.NOT_ACCEPTED,
        code=code,
    )


def sync_send(awaitable: Coroutine[Any, Any, DeliveryReceipt]) -> DeliveryReceipt:
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(awaitable)
    awaitable.close()
    return DeliveryReceipt(DeliveryOutcome.NOT_ACCEPTED, code="MAIL_ASYNC_CONTEXT")


async def bounded_send(
    operation: Coroutine[Any, Any, DeliveryReceipt],
    *,
    state: SendState,
    timeout_seconds: float,
    cancelled: Callable[[], bool] | None,
) -> DeliveryReceipt:
    if stopped(cancelled):
        operation.close()
        return uncertain(state, "MAIL_CANCELLED")
    task = asyncio.create_task(operation)
    try:
        async with asyncio.timeout(timeout_seconds):
            while not task.done():
                await asyncio.wait({task}, timeout=0.05)
                if task.done():
                    break
                if stopped(cancelled):
                    return uncertain(state, "MAIL_CANCELLED")
            return await task
    except TimeoutError:
        return uncertain(state, "MAIL_TIMEOUT")
    except asyncio.CancelledError:
        return uncertain(state, "MAIL_CANCELLED")
    finally:
        if not task.done():
            task.cancel()
        await asyncio.gather(task, return_exceptions=True)
