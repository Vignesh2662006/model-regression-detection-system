"""Docker Hub registry adapter."""
from __future__ import annotations

from app.registry.base import (
    ImageReference,
    RegistryAdapter,
    RegistryCredentials,
    parse_image_reference,
)


class DockerHubAdapter(RegistryAdapter):
    registry_type = "dockerhub"
    default_host = "docker.io"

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
        return ImageReference(
            registry_host=ref.registry_host or self.default_host,
            repository=ref.repository,
            tag=ref.tag,
            digest=ref.digest,
        )

    def build_login_host(self, credentials: RegistryCredentials | None = None) -> str:
        if credentials and credentials.registry_host:
            return credentials.registry_host
        return "https://index.docker.io/v1/"
