"""GitHub Container Registry (GHCR) adapter."""
from __future__ import annotations

from app.registry.base import (
    ImageReference,
    RegistryAdapter,
    RegistryCredentials,
    parse_image_reference,
)


class GHCRAdapter(RegistryAdapter):
    registry_type = "ghcr"
    default_host = "ghcr.io"

    def normalize_reference(
        self,
        repository: str,
        *,
        tag: str | None = None,
        digest: str | None = None,
    ) -> ImageReference:
        ref = parse_image_reference(
            repository,
            tag=tag,
            digest=digest,
            default_host=self.default_host,
        )
        # Ensure lowercase repository path (required by GHCR / OCI distribution spec)
        return ImageReference(
            registry_host=self.default_host,
            repository=ref.repository.lower(),
            tag=ref.tag,
            digest=ref.digest,
        )

    def build_login_host(self, credentials: RegistryCredentials | None = None) -> str:
        if credentials and credentials.registry_host:
            return credentials.registry_host
        return self.default_host
