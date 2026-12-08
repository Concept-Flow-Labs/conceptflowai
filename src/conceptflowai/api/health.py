"""Bounded probes for the infrastructure used by the API foundation."""

import asyncio
from collections.abc import Awaitable
from typing import Literal, Protocol, cast

import psycopg
from pydantic import BaseModel
from redis.asyncio import Redis

from conceptflowai.artifacts.storage import ObjectStorage
from conceptflowai.config import Settings

type DependencyName = Literal["database", "redis", "queue", "object_store"]
type DependencyStatus = Literal["ok", "unavailable"]
REQUIRED_SCHEMA_REVISION = "0024_dag_worker_gate"


class Readiness(BaseModel):
    status: Literal["ready", "not_ready"]
    checks: dict[DependencyName, DependencyStatus]


class DependencyProbe(Protocol):
    async def database(self) -> None: ...

    async def redis(self) -> None: ...


class InfrastructureProbe:
    dependency_names: tuple[DependencyName, ...] = ("database", "redis")

    def __init__(self, settings: Settings) -> None:
        self.settings = settings

    async def database(self) -> None:
        dsn = self.settings.database_url.get_secret_value().replace(
            "postgresql+psycopg://", "postgresql://", 1
        )
        async with await psycopg.AsyncConnection.connect(
            dsn,
            connect_timeout=max(1, int(self.settings.dependency_timeout_seconds)),
        ) as connection:
            await connection.execute("SELECT 1")
            if any(
                (
                    self.settings.oidc_issuer_url,
                    self.settings.artifacts_enabled,
                    self.settings.python_nodes_enabled,
                    self.settings.connectors_enabled,
                    self.settings.ai_node_model,
                    self.settings.planning_enabled,
                    self.settings.delivery_enabled,
                    self.settings.schedules_enabled,
                    self.settings.connections_enabled,
                    self.settings.workspace_deletion_requests_enabled,
                )
            ):
                cursor = await connection.execute("SELECT public.conceptflowai_schema_revision()")
                if await cursor.fetchone() != (REQUIRED_SCHEMA_REVISION,):
                    raise ValueError("The configured application schema is not ready")

    async def redis(self) -> None:
        async with Redis.from_url(
            self.settings.redis_url.get_secret_value(),
            socket_connect_timeout=self.settings.dependency_timeout_seconds,
            socket_timeout=self.settings.dependency_timeout_seconds,
        ) as connection:
            await cast(Awaitable[bool], connection.ping())


async def check_readiness(
    probe: DependencyProbe,
    timeout_seconds: float,
    storage: ObjectStorage | None = None,
) -> Readiness:
    async def check(name: DependencyName) -> tuple[DependencyName, DependencyStatus]:
        try:
            async with asyncio.timeout(timeout_seconds):
                if name == "object_store" and storage is not None:
                    await asyncio.to_thread(storage.check_ready)
                else:
                    await getattr(probe, name)()
        except Exception:
            # Dependency errors can contain connection strings. Return only safe state.
            return name, "unavailable"
        return name, "ok"

    selected = getattr(probe, "dependency_names", ("database", "redis"))
    names: list[DependencyName] = (
        list(selected) if isinstance(selected, tuple) else ["database", "redis"]
    )
    if storage is not None:
        names.append("object_store")
    checks = dict(await asyncio.gather(*(check(name) for name in names)))
    status: Literal["ready", "not_ready"] = (
        "ready" if all(value == "ok" for value in checks.values()) else "not_ready"
    )
    return Readiness(status=status, checks=checks)
