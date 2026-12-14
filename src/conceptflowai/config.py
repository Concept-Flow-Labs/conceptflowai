"""Validated deployment configuration; secret-bearing values never appear in reprs."""

import re
from pathlib import Path
from typing import Literal, Self
from urllib.parse import urlsplit
from uuid import UUID

from pydantic import Field, PostgresDsn, RedisDsn, SecretStr, field_validator, model_validator
from pydantic_settings import (
    BaseSettings,
    DotEnvSettingsSource,
    PydanticBaseSettingsSource,
    SettingsConfigDict,
)

from conceptflowai.connections.configuration import ConnectionConfiguration
from conceptflowai.delivery.configuration import DeliveryConfiguration
from conceptflowai.planning.configuration import MODEL_ID_PATTERN, PlanningConfiguration
from conceptflowai.planning.environment import API_CREDENTIAL_MARKER, SharedPlanningDefaults
from conceptflowai.planning.provider_types import ProviderProfile
from conceptflowai.runtime.model_policy import DEFAULT_AI_NODE_ROUTE, AiNodeRoute
from conceptflowai.scheduling.configuration import SchedulingConfiguration


class ArtifactConfiguration(BaseSettings):
    local_storage_directory: Path | None = None
    local_storage_signing_key: SecretStr | None = Field(default=None, repr=False)
    local_storage_public_origin: str = "http://localhost:8000"
    object_store_endpoint: str | None = None
    object_store_region: str = "us-east-1"
    object_store_bucket: str | None = None
    object_store_access_key: SecretStr | None = None
    object_store_secret_key: SecretStr | None = None
    object_store_timeout_seconds: float = Field(default=5, gt=0, le=10)
    upload_max_bytes: int = Field(default=26_214_400, gt=0, le=26_214_400)
    table_max_rows: int = Field(default=10_000, gt=0, le=10_000)
    artifact_upload_ttl_seconds: int = Field(default=900, ge=60, le=900)
    artifact_download_ttl_seconds: int = Field(default=60, ge=1, le=300)
    artifact_retention_days: int = Field(default=7, ge=1, le=30)
    artifact_orphan_grace_seconds: int = Field(default=3600, ge=1800, le=86_400)
    artifact_preview_rows: int = Field(default=20, ge=1, le=100)
    artifact_preview_max_bytes: int = Field(default=65_536, ge=1024, le=262_144)
    artifact_max_columns: int = Field(default=200, ge=1, le=200)
    artifact_max_field_characters: int = Field(default=10_000, ge=1, le=10_000)
    artifact_lease_seconds: int = Field(default=120, ge=30, le=600)
    artifact_max_scan_attempts: int = Field(default=3, ge=1, le=3)
    artifact_poll_seconds: float = Field(default=1, ge=0.1, le=10)
    artifact_cleanup_interval_seconds: int = Field(default=60, ge=10, le=3600)

    def require_object_store(self) -> None:
        if self.local_storage_directory is not None:
            import base64

            if self.local_storage_signing_key is None:
                raise ValueError("Local private storage requires its signing key")
            try:
                key = base64.b64decode(
                    self.local_storage_signing_key.get_secret_value(), validate=True
                )
                if len(key) != 32:
                    raise ValueError
            except ValueError:
                raise ValueError("Use a base64 32-byte local-storage key") from None
            origin = urlsplit(self.local_storage_public_origin)
            _ = origin.port
            if (
                origin.scheme not in {"http", "https"}
                or origin.hostname not in {"localhost", "127.0.0.1", "::1"}
                or origin.username is not None
                or origin.password is not None
                or origin.path not in {"", "/"}
                or origin.query
                or origin.fragment
            ):
                raise ValueError("Local storage must use an exact loopback origin")
            if any(
                (
                    self.object_store_endpoint,
                    self.object_store_bucket,
                    self.object_store_access_key,
                    self.object_store_secret_key,
                )
            ):
                raise ValueError("Choose one private storage profile")
            return
        if self.local_storage_signing_key is not None:
            raise ValueError("Local storage requires its private directory")
        if not all(
            (
                self.object_store_endpoint,
                self.object_store_bucket,
                self.object_store_access_key,
                self.object_store_secret_key,
            )
        ):
            raise ValueError(
                "Private artifacts require the endpoint, bucket and storage credentials"
            )
        assert self.object_store_endpoint and self.object_store_bucket
        assert self.object_store_access_key and self.object_store_secret_key
        if (
            not self.object_store_access_key.get_secret_value().strip()
            or not self.object_store_secret_key.get_secret_value().strip()
        ):
            raise ValueError("Object-store credentials must not be empty")
        endpoint = urlsplit(self.object_store_endpoint)
        _ = endpoint.port
        if (
            endpoint.scheme not in {"http", "https"}
            or endpoint.hostname not in {"localhost", "127.0.0.1", "::1", "objectstore"}
            or endpoint.username is not None
            or endpoint.password is not None
            or endpoint.path not in {"", "/"}
            or endpoint.query
            or endpoint.fragment
        ):
            raise ValueError("Use the configured local HTTP(S) object-store origin")
        if not re.fullmatch(r"[a-z0-9][a-z0-9-]{1,61}[a-z0-9]", self.object_store_bucket):
            raise ValueError("Use a 3–63 character lowercase object-store bucket name")
        if not re.fullmatch(r"[a-z0-9-]{1,32}", self.object_store_region):
            raise ValueError("Use a valid object-store region")
        if self.artifact_orphan_grace_seconds <= self.artifact_upload_ttl_seconds:
            raise ValueError("Orphan grace must exceed the upload URL lifetime")


class ArtifactWorkerSettings(ArtifactConfiguration):
    model_config = SettingsConfigDict(
        env_file=".env.artifacts",
        extra="forbid",
        hide_input_in_errors=True,
        frozen=True,
    )
    artifact_database_url: SecretStr
    object_store_access_key: SecretStr | None = Field(
        default=None,
        validation_alias="OBJECT_STORE_WORKER_ACCESS_KEY",
    )
    object_store_secret_key: SecretStr | None = Field(
        default=None,
        validation_alias="OBJECT_STORE_WORKER_SECRET_KEY",
    )

    @model_validator(mode="after")
    def validate_worker(self) -> Self:
        PostgresDsn(self.artifact_database_url.get_secret_value())
        if urlsplit(self.artifact_database_url.get_secret_value()).scheme not in {
            "postgres",
            "postgresql",
            "postgresql+psycopg",
        }:
            raise ValueError("Use the PostgreSQL psycopg driver for artifact validation")
        self.require_object_store()
        return self


class AiNodeConfiguration(BaseSettings):
    ai_node_model: str | None = Field(default=None, max_length=200, pattern=MODEL_ID_PATTERN)
    ai_node_route: AiNodeRoute | None = None

    @model_validator(mode="after")
    def validate_ai_node(self) -> Self:
        if self.ai_node_route and not self.ai_node_model:
            raise ValueError("An AI Node provider requires AI_NODE_MODEL")
        if (
            self.ai_node_model
            and self.ai_node_route is None
            and not re.fullmatch(
                r"[A-Za-z0-9][A-Za-z0-9._-]*-[0-9]{4}-[0-9]{2}-[0-9]{2}", self.ai_node_model
            )
        ):
            raise ValueError("AI Nodes using the default OpenAI route require a dated model ID")
        return self

    @property
    def ai_node_external_processing(self) -> bool:
        return (self.ai_node_route or DEFAULT_AI_NODE_ROUTE).external_processing

    def active_ai_node_model(self, allow_external: bool) -> str | None:
        return (
            self.ai_node_model if allow_external or not self.ai_node_external_processing else None
        )


class RedisConfiguration(BaseSettings):
    """Local fixture endpoint, with explicit overrides for Redis-backed services."""

    redis_url: SecretStr | None = SecretStr("redis://localhost:56379/0")

    @field_validator("redis_url")
    @classmethod
    def validate_redis_url(cls, value: SecretStr | None) -> SecretStr | None:
        if value is not None:
            RedisDsn(value.get_secret_value())
        return value

    def require_redis_url(self) -> str:
        if self.redis_url is None:
            raise ValueError("A Redis-backed service requires REDIS_URL")
        return self.redis_url.get_secret_value()


class Settings(
    AiNodeConfiguration,
    ArtifactConfiguration,
    PlanningConfiguration,
    DeliveryConfiguration,
    SchedulingConfiguration,
    ConnectionConfiguration,
    RedisConfiguration,
):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="forbid",
        case_sensitive=False,
        hide_input_in_errors=True,
        frozen=True,
    )

    app_env: Literal["development", "test"] = "development"
    web_assets_directory: Path | None = None
    app_public_origin: str = "http://localhost:8000"
    api_public_origin: str = "http://localhost:8000"
    database_url: SecretStr
    dependency_timeout_seconds: float = Field(default=2.0, gt=0, le=10)
    artifacts_enabled: bool = False
    # Accept the obsolete environment key so existing local env files can load.
    report_nodes_enabled: bool = Field(default=False, exclude=True)
    python_nodes_enabled: bool = False
    connectors_enabled: bool = False
    connector_broker_digest: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")
    connector_socket_path: Path | None = None
    json_triggers_enabled: bool = False
    sandbox_policy_version: Literal["python-function-v1", "python-native-local-v1"] = (
        "python-function-v1"
    )
    sandbox_socket_path: Path | None = None
    sandbox_image_digest: str | None = Field(default=None, pattern=r"^sha256:[0-9a-f]{64}$")
    workspace_deletion_requests_enabled: bool = False
    backup_retention_notice: str = Field(
        default="Backup erasure is not configured. "
        "The operator must verify retention and completion.",
        min_length=1,
        max_length=1000,
    )
    run_artifact_max_bytes: int = Field(default=104_857_600, ge=1, le=104_857_600)
    graph_max_nodes: int = Field(default=100, gt=0, le=100)
    graph_max_edges: int = Field(default=200, ge=0, le=200)
    step_inline_json_max_bytes: int = Field(default=262_144, gt=0, le=262_144)
    run_active_timeout_seconds: int = Field(default=1800, gt=0, le=1800)
    runtime_max_active_runs: int = Field(default=10, ge=1, le=10)
    oidc_issuer_url: str | None = None
    oidc_client_id: str | None = Field(default=None, min_length=1, max_length=200)
    oidc_client_secret: SecretStr | None = None
    auth_session_ttl_seconds: int = Field(default=28_800, ge=60, le=86_400)
    auth_login_ttl_seconds: int = Field(default=600, ge=60, le=600)
    auth_request_timeout_seconds: float = Field(default=5.0, gt=0, le=10)

    @model_validator(mode="after")
    def validate_deployment(self) -> Self:
        if self.connectors_enabled and not self.connector_broker_digest:
            raise ValueError("Connectors require the reviewed connector broker digest")
        if self.connectors_enabled and not self.connector_socket_path:
            raise ValueError("Connectors require the separate credential broker socket")
        if self.connections_enabled and not self.artifacts_enabled:
            raise ValueError("Connection imports require private artifacts")
        if self.schedules_enabled and not (self.json_triggers_enabled):
            raise ValueError("Schedules require JSON triggers")
        if self.python_nodes_enabled and not (
            self.sandbox_socket_path and self.sandbox_image_digest
        ):
            raise ValueError("Python functions require a pinned image and isolated broker socket")
        if self.json_triggers_enabled and not (
            self.python_nodes_enabled or self.connectors_enabled
        ):
            raise ValueError("JSON triggers require a Python or connector JSON execution profile")
        if self.artifacts_enabled:
            self.require_object_store()
        PostgresDsn(self.database_url.get_secret_value())
        if urlsplit(self.database_url.get_secret_value()).scheme not in {
            "postgres",
            "postgresql",
            "postgresql+psycopg",
        }:
            raise ValueError("DATABASE_URL must use postgres, postgresql or postgresql+psycopg")
        for origin in (self.app_public_origin, self.api_public_origin):
            parsed = urlsplit(origin)
            # Accessing port rejects nonnumeric and out-of-range URL ports.
            _ = parsed.port
            if (
                parsed.scheme not in {"http", "https"}
                or not parsed.hostname
                or parsed.username is not None
                or parsed.password is not None
                or parsed.path not in {"", "/"}
                or parsed.query
                or parsed.fragment
            ):
                raise ValueError(
                    "Public origins must contain only an HTTP(S) scheme, host and port"
                )
            if parsed.hostname not in {"localhost", "127.0.0.1", "::1"}:
                raise ValueError("This foundation supports local development and tests only")
        if self.app_public_origin.rstrip("/") != self.api_public_origin.rstrip("/"):
            raise ValueError("The application and API must use the same public origin")
        if bool(self.oidc_issuer_url) != bool(self.oidc_client_id):
            raise ValueError("Set both OIDC_ISSUER_URL and OIDC_CLIENT_ID to enable sign-in")
        if self.oidc_issuer_url:
            issuer = urlsplit(self.oidc_issuer_url)
            _ = issuer.port
            if (
                issuer.scheme not in {"http", "https"}
                or issuer.hostname not in {"localhost", "127.0.0.1", "::1"}
                or issuer.username is not None
                or issuer.password is not None
                or issuer.query
                or issuer.fragment
                or self.oidc_issuer_url.endswith("/")
            ):
                raise ValueError("Use an exact local HTTP(S) OIDC issuer URL without credentials")
        if self.oidc_client_secret is not None and not self.oidc_issuer_url:
            raise ValueError("OIDC_CLIENT_SECRET requires an enabled issuer and client")
        return self

    @property
    def oidc_redirect_uri(self) -> str:
        return self.api_public_origin.rstrip("/") + "/api/v1/auth/callback"


class RuntimeWorkerSettings(ArtifactConfiguration, AiNodeConfiguration, RedisConfiguration):
    """Separate least-privileged runtime process; never load the API environment."""

    model_config = SettingsConfigDict(
        env_file=".env.runtime",
        extra="forbid",
        hide_input_in_errors=True,
        frozen=True,
    )
    runtime_database_url: SecretStr
    ai_node_api_key: SecretStr | None = Field(default=None, repr=False)
    planning_external_processing_allowed: bool = True
    planning_external_workspace_denylist: tuple[UUID, ...] = ()
    # Accept the obsolete environment key so existing local env files can load.
    report_nodes_enabled: bool = Field(default=False, exclude=True)
    python_nodes_enabled: bool = False
    connectors_enabled: bool = False
    connector_broker_digest: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")
    connector_socket_path: Path | None = None
    sandbox_policy_version: Literal["python-function-v1", "python-native-local-v1"] = (
        "python-function-v1"
    )
    sandbox_socket_path: Path | None = None
    sandbox_image_digest: str | None = Field(default=None, pattern=r"^sha256:[0-9a-f]{64}$")
    run_artifact_max_bytes: int = Field(default=104_857_600, ge=1, le=104_857_600)
    object_store_access_key: SecretStr | None = Field(
        default=None, validation_alias="OBJECT_STORE_RUNTIME_ACCESS_KEY"
    )
    object_store_secret_key: SecretStr | None = Field(
        default=None, validation_alias="OBJECT_STORE_RUNTIME_SECRET_KEY"
    )
    runtime_lease_seconds: int = Field(default=30, ge=5, le=120)
    runtime_heartbeat_seconds: float = Field(default=5, ge=0.1, le=30)
    runtime_poll_seconds: float = Field(default=1, ge=0.1, le=10)
    runtime_worker_slots: int = Field(default=4, ge=1, le=8)
    runtime_reconcile_interval_seconds: float = Field(default=5, ge=0.1, le=60)
    runtime_outbox_lease_seconds: int = Field(default=30, ge=5, le=120)
    runtime_shutdown_grace_seconds: float = Field(default=2, ge=0.1, le=10)
    step_inline_json_max_bytes: int = Field(default=262_144, gt=0, le=262_144)

    @model_validator(mode="after")
    def validate_runtime_worker(self) -> Self:
        if self.active_ai_node_model(self.planning_external_processing_allowed):
            route = self.ai_node_route or DEFAULT_AI_NODE_ROUTE
            key = self.ai_node_api_key.get_secret_value() if self.ai_node_api_key else None
            if key == API_CREDENTIAL_MARKER or (
                key is None
                and (route.external_processing or route.profile != ProviderProfile.OLLAMA_CHAT)
            ):
                raise ValueError("AI Nodes require a runtime model credential")
            route.adapter(key)
        if self.connectors_enabled and not self.connector_broker_digest:
            raise ValueError("Connectors require the reviewed connector broker digest")
        if self.connectors_enabled and not self.connector_socket_path:
            raise ValueError("Connectors require the separate credential broker socket")
        if self.python_nodes_enabled and not (
            self.sandbox_socket_path and self.sandbox_image_digest
        ):
            raise ValueError("Python functions require a pinned image and isolated broker socket")
        PostgresDsn(self.runtime_database_url.get_secret_value())
        if urlsplit(self.runtime_database_url.get_secret_value()).scheme not in {
            "postgres",
            "postgresql",
            "postgresql+psycopg",
        }:
            raise ValueError("Use the PostgreSQL psycopg driver for the runtime worker")
        if self.runtime_heartbeat_seconds * 2 >= self.runtime_lease_seconds:
            raise ValueError("Runtime heartbeats must be shorter than half the lease")
        return self


class SchedulerWorkerSettings(SchedulingConfiguration, AiNodeConfiguration):
    """Admission-only worker: no storage, session or provider credentials."""

    model_config = SettingsConfigDict(
        env_file=".env.scheduler", extra="forbid", hide_input_in_errors=True, frozen=True
    )
    scheduler_database_url: SecretStr
    python_nodes_enabled: bool = False
    connectors_enabled: bool = False
    connector_broker_digest: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")
    json_triggers_enabled: bool = False
    sandbox_policy_version: Literal["python-function-v1", "python-native-local-v1"] = (
        "python-function-v1"
    )
    sandbox_image_digest: str | None = Field(default=None, pattern=r"^sha256:[0-9a-f]{64}$")
    # Accept the obsolete environment key so existing local env files can load.
    report_nodes_enabled: bool = Field(default=False, exclude=True)
    scheduler_poll_seconds: float = Field(default=1, ge=0.1, le=10)
    scheduler_batch_size: int = Field(default=20, ge=1, le=100)
    runtime_max_active_runs: int = Field(default=10, ge=1, le=10)
    run_artifact_max_bytes: int = Field(default=104_857_600, ge=1, le=104_857_600)
    run_active_timeout_seconds: int = Field(default=1800, ge=1, le=1800)
    step_inline_json_max_bytes: int = Field(default=262_144, ge=1, le=262_144)

    @model_validator(mode="after")
    def validate_scheduler_worker(self) -> Self:
        if self.connectors_enabled and not self.connector_broker_digest:
            raise ValueError("Connectors require the reviewed connector broker digest")
        PostgresDsn(self.scheduler_database_url.get_secret_value())
        if urlsplit(self.scheduler_database_url.get_secret_value()).scheme not in {
            "postgres",
            "postgresql",
            "postgresql+psycopg",
        }:
            raise ValueError("Use the PostgreSQL psycopg driver for the scheduler")
        if self.schedules_enabled and not (self.json_triggers_enabled):
            raise ValueError("Schedules require JSON triggers")
        if self.python_nodes_enabled and not self.sandbox_image_digest:
            raise ValueError("Configure the same reviewed Python image pin as the API and runtime")
        return self


class ConnectionWorkerSettings(ArtifactConfiguration, ConnectionConfiguration):
    """Source-only worker: separate database principal and PUT-only storage identity."""

    model_config = SettingsConfigDict(
        env_file=".env.connections", extra="forbid", hide_input_in_errors=True, frozen=True
    )
    connection_database_url: SecretStr
    connection_poll_seconds: float = Field(default=1, ge=0.1, le=10)
    connection_heartbeat_seconds: float = Field(default=5, ge=0.1, le=15)
    object_store_access_key: SecretStr | None = Field(
        default=None, validation_alias="OBJECT_STORE_CONNECTION_ACCESS_KEY"
    )
    object_store_secret_key: SecretStr | None = Field(
        default=None, validation_alias="OBJECT_STORE_CONNECTION_SECRET_KEY"
    )

    @model_validator(mode="after")
    def validate_connection_worker(self) -> Self:
        PostgresDsn(self.connection_database_url.get_secret_value())
        if urlsplit(self.connection_database_url.get_secret_value()).scheme not in {
            "postgres",
            "postgresql",
            "postgresql+psycopg",
        }:
            raise ValueError("Use the PostgreSQL psycopg driver for connection imports")
        if self.connection_heartbeat_seconds * 2 >= self.connection_lease_seconds:
            raise ValueError("Source heartbeats must be shorter than half the lease")
        if self.connections_enabled:
            self.require_object_store()
        return self


class OperationsWorkerSettings(ArtifactConfiguration):
    """Explicit local operator process; never loads API or provider environments."""

    model_config = SettingsConfigDict(
        env_file=".env.operations", extra="forbid", hide_input_in_errors=True, frozen=True
    )
    operations_database_url: SecretStr
    operations_purge_enabled: bool = False
    erasure_journal_directory: Path | None = None
    erasure_journal_key_path: Path | None = Field(default=None, repr=False)
    erasure_journal_key_id: str = Field(
        default="local-operator-v1", pattern=r"^[A-Za-z0-9._-]{1,100}$"
    )
    operations_lease_seconds: int = Field(default=60, ge=30, le=60)
    object_store_access_key: SecretStr | None = Field(
        default=None, validation_alias="OBJECT_STORE_OPERATIONS_ACCESS_KEY"
    )
    object_store_secret_key: SecretStr | None = Field(
        default=None, validation_alias="OBJECT_STORE_OPERATIONS_SECRET_KEY"
    )

    @model_validator(mode="after")
    def validate_operations_worker(self) -> Self:
        value = self.operations_database_url.get_secret_value()
        PostgresDsn(value)
        parsed = urlsplit(value)
        if (
            parsed.scheme not in {"postgres", "postgresql", "postgresql+psycopg"}
            or parsed.hostname not in {"localhost", "127.0.0.1", "::1"}
            or parsed.username != "conceptflowai_purge_operator"
        ):
            raise ValueError("Use the separate restricted local operations database principal")
        return self


class PlanningWorkerSettings(PlanningConfiguration, AiNodeConfiguration):
    """Separate worker principal and explicitly configured model credentials."""

    model_config = SettingsConfigDict(
        env_file=".env.planning",
        extra="forbid",
        hide_input_in_errors=True,
        frozen=True,
    )
    planning_database_url: SecretStr
    # Accept the obsolete environment key so existing local env files can load.
    report_nodes_enabled: bool = Field(default=False, exclude=True)
    python_nodes_enabled: bool = False
    connectors_enabled: bool = False
    connector_broker_digest: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")
    sandbox_policy_version: Literal["python-function-v1", "python-native-local-v1"] = (
        "python-function-v1"
    )
    sandbox_image_digest: str | None = Field(default=None, pattern=r"^sha256:[0-9a-f]{64}$")
    planning_poll_seconds: float = Field(default=1, ge=0.1, le=10)
    planning_lease_seconds: int = Field(default=90, ge=10, le=120)
    planning_heartbeat_seconds: float = Field(default=5, ge=0.1, le=30)

    @classmethod
    def settings_customise_sources(
        cls,
        settings_cls: type[BaseSettings],
        init_settings: PydanticBaseSettingsSource,
        env_settings: PydanticBaseSettingsSource,
        dotenv_settings: PydanticBaseSettingsSource,
        file_secret_settings: PydanticBaseSettingsSource,
    ) -> tuple[PydanticBaseSettingsSource, ...]:
        sources = super().settings_customise_sources(
            settings_cls, init_settings, env_settings, dotenv_settings, file_secret_settings
        )
        if isinstance(dotenv_settings, DotEnvSettingsSource) and dotenv_settings.env_file == (
            ".env.planning"
        ):
            return (*sources, SharedPlanningDefaults(settings_cls, {}))
        return sources

    @model_validator(mode="after")
    def validate_planning_worker(self) -> Self:
        if self.connectors_enabled and not self.connector_broker_digest:
            raise ValueError("Connectors require the reviewed connector broker digest")
        PostgresDsn(self.planning_database_url.get_secret_value())
        if urlsplit(self.planning_database_url.get_secret_value()).scheme not in {
            "postgres",
            "postgresql",
            "postgresql+psycopg",
        }:
            raise ValueError("Use the PostgreSQL psycopg driver for planning")
        if self.planning_heartbeat_seconds * 2 >= self.planning_lease_seconds:
            raise ValueError("Planning heartbeat must be shorter than half the lease")
        return self


class DeliveryWorkerSettings(DeliveryConfiguration):
    model_config = SettingsConfigDict(
        env_file=".env.delivery",
        extra="forbid",
        hide_input_in_errors=True,
        frozen=True,
    )
    delivery_database_url: SecretStr
    app_public_origin: str = "http://localhost:8000"
    delivery_poll_seconds: float = Field(default=1, ge=0.1, le=10)
    delivery_lease_seconds: int = Field(default=90, ge=10, le=120)
    delivery_heartbeat_seconds: float = Field(default=5, ge=0.1, le=30)

    @model_validator(mode="after")
    def validate_delivery_worker(self) -> Self:
        PostgresDsn(self.delivery_database_url.get_secret_value())
        if urlsplit(self.delivery_database_url.get_secret_value()).scheme not in {
            "postgres",
            "postgresql",
            "postgresql+psycopg",
        }:
            raise ValueError("Use the PostgreSQL psycopg driver for delivery")
        origin = urlsplit(self.app_public_origin)
        _ = origin.port
        if (
            origin.scheme not in {"http", "https"}
            or origin.hostname not in {"localhost", "127.0.0.1", "::1"}
            or origin.username is not None
            or origin.password is not None
            or origin.path not in {"", "/"}
            or origin.query
            or origin.fragment
        ):
            raise ValueError("Use the local application's exact HTTP(S) origin")
        if self.delivery_heartbeat_seconds * 2 >= self.delivery_lease_seconds:
            raise ValueError("Delivery heartbeat must be shorter than half the lease")
        return self
