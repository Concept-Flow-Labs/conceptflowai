"""Native profile probes the durable database queue without requiring Redis."""

from conceptflowai.api.health import DependencyName, InfrastructureProbe


class NativeInfrastructureProbe(InfrastructureProbe):
    dependency_names: tuple[DependencyName, ...] = ("database", "queue")

    async def queue(self) -> None:
        await self.database()
