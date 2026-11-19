"""Narrow node file capabilities; infrastructure clients stay in the worker parent."""

from dataclasses import dataclass, field
from typing import Any, Protocol


@dataclass(frozen=True)
class ArtifactData:
    artifact_id: str
    media_type: str
    profile: str
    file_name: str
    data: bytes = field(repr=False)


class ArtifactIO(Protocol):
    def read(self, artifact_id: str) -> ArtifactData: ...

    def write(
        self,
        output_name: str,
        media_type: str,
        file_name: str,
        data: bytes,
        preview: dict[str, Any],
    ) -> str: ...

    def metadata(self) -> dict[str, Any]: ...
