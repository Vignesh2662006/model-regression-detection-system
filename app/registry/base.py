"""Base types and adapter interface for external Docker container registries."""
from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass

from app.core.validators import (
    ValidationFailure,
    validate_digest,
    validate_image_repository,
    validate_image_tag,
)


class RegistryError(RuntimeError):
    """Raised when registry authentication, reference parsing, or metadata lookup fails."""


@dataclass(frozen=True)
class RegistryCredentials:
    username: str
    secret: str
    registry_host: str


@dataclass(frozen=True)
class ImageReference:
    registry_host: str
    repository: str
    tag: str | None = None
    digest: str | None = None

    @property
    def is_digest_pinned(self) -> bool:
        return bool(self.digest)

    @property
    def full_repository(self) -> str:
        repo = self.repository
        if self.registry_host and not repo.startswith(f"{self.registry_host}/"):
            return f"{self.registry_host}/{repo}"
        return repo

    @property
    def pull_reference(self) -> str:
        base = self.full_repository
        if self.digest:
            return f"{base}@{self.digest}"
        if self.tag:
            return f"{base}:{self.tag}"
        return f"{base}:latest"


def parse_image_reference(
    repository: str,
    *,
    tag: str | None = None,
    digest: str | None = None,
    default_host: str = "",
) -> ImageReference:
    """Validate and construct a canonical ImageReference (digest takes precedence over tag)."""
    repo = repository.strip()
    inline_digest: str | None = None
    inline_tag: str | None = None

    if "@sha256:" in repo:
        repo, raw_d = repo.split("@", 1)
        inline_digest = raw_d
    elif ":" in repo.rsplit("/", 1)[-1]:
        repo, inline_tag = repo.rsplit(":", 1)

    try:
        clean_repo = validate_image_repository(repo)
        final_digest = validate_digest(digest or inline_digest) if (digest or inline_digest) else None
        final_tag = validate_image_tag(tag or inline_tag) if (tag or inline_tag) else None
    except ValidationFailure as exc:
        raise RegistryError(str(exc)) from exc

    first_segment = clean_repo.split("/", 1)[0]
    if "." in first_segment or ":" in first_segment or first_segment == "localhost":
        host = first_segment
    else:
        host = default_host

    return ImageReference(
        registry_host=host,
        repository=clean_repo,
        tag=final_tag,
        digest=final_digest,
    )


class RegistryAdapter(ABC):
    registry_type: str
    default_host: str

    @abstractmethod
    def normalize_reference(
        self,
        repository: str,
        *,
        tag: str | None = None,
        digest: str | None = None,
    ) -> ImageReference:
        """Validate and normalize an image reference for this registry."""

    @abstractmethod
    def build_login_host(self, credentials: RegistryCredentials | None = None) -> str:
        """Return the Docker registry hostname passed to `docker login`."""

    def validate_credentials(self, credentials: RegistryCredentials | None) -> None:
        if credentials is None:
            return
        if not credentials.username or not credentials.secret:
            raise RegistryError(f"Incomplete credentials for registry {self.registry_type}")
