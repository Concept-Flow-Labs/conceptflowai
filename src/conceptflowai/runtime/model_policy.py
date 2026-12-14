"""Operator-owned destination metadata for published AI Nodes."""

from pydantic import Field, model_validator

from conceptflowai.planning.configuration import ProviderDestination
from conceptflowai.planning.provider_types import ProviderProfile

AI_NODE_POLICY = "openai-responses-v1"
AI_NODE_ENDPOINT = "https://api.openai.com/v1/responses"


class AiNodeRoute(ProviderDestination):
    reported_model: str | None = Field(
        default=None, max_length=200, pattern=r"^[A-Za-z0-9][A-Za-z0-9._:/@+\-]*$"
    )

    @model_validator(mode="after")
    def validate_route(self) -> "AiNodeRoute":
        # Validate the endpoint and protocol without using a worker credential.
        self.adapter("credential-placeholder")
        return self


DEFAULT_AI_NODE_ROUTE = AiNodeRoute(
    id="openai",
    profile=ProviderProfile.OPENAI_RESPONSES,
    endpoint=AI_NODE_ENDPOINT,
    allowed_origins=("https://api.openai.com",),
)
