"""Factory for resolving Docker registry adapters and local references."""
from __future__ import annotations

from app.registry.base import (
    ImageReference,
    RegistryAdapter,
    RegistryCredentials,
    RegistryError,
    parse_image_reference,
)
from app.registry.dockerhub import DockerHubAdapter
from app.registry.ecr import ECRAdapter
from app.registry.ghcr import GHCRAdapter


class LocalRegistryAdapter(RegistryAdapter):
    """Used exclusively for local dev / E2E tests when WORKER_ALLOW_LOCAL_IMAGES=true."""

    registry_type = "local"
    default_host = ""

    def normalize_reference(
        self,
        repository: str,
        *,
        tag: str | None = None,
        digest: str | None = None,
    ) -> ImageReference:
        return parse_image_reference(repository, tag=tag, digest=digest, default_host="")

    def build_login_host(self, credentials: RegistryCredentials | None = None) -> str:
        return ""


_ADAPTERS: dict[str, RegistryAdapter] = {
    "ghcr": GHCRAdapter(),
    "dockerhub": DockerHubAdapter(),
    "ecr": ECRAdapter(),
    "local": LocalRegistryAdapter(),
}


def get_registry_adapter(registry_type: str) -> RegistryAdapter:
    key = (registry_type or "").strip().lower()
    adapter = _ADAPTERS.get(key)
    if adapter is None:
        supported = ", ".join(sorted(_ADAPTERS))
        raise RegistryError(f"Unsupported registry_type {registry_type!r}. Supported: {supported}")
    return adapter
