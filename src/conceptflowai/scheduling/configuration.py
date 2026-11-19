"""Server-owned admission bounds for fresh inputs and recurring runs."""

from pydantic import Field
from pydantic_settings import BaseSettings


class SchedulingConfiguration(BaseSettings):
    schedules_enabled: bool = False
    scheduler_max_bindings_per_workspace: int = Field(default=20, ge=1, le=100)
    input_collection_max_items: int = Field(default=1000, ge=1, le=10_000)
    scheduler_misfire_grace_seconds: int = Field(default=900, ge=0, le=900)
