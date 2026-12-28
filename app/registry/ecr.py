"""AWS Elastic Container Registry (ECR) extensible adapter placeholder.

Full IAM / STS `get_authorization_token` integration requires boto3 + IAM role configuration.
The adapter interface is wired into the factory so ECR can be enabled without changing callers.
"""
from __future__ import annotations

from app.registry.base import (
    ImageReference,
    RegistryAdapter,
    RegistryCredentials,
    RegistryError,
    parse_image_reference,
)


class ECRAdapter(RegistryAdapter):
    registry_type = "ecr"
    default_host = ""

    def normalize_reference(
        self,
        repository: str,
        *,
        tag: str | None = None,
        digest: str | None = None,
    ) -> ImageReference:
        ref = parse_image_reference(repository, tag=tag, digest=digest)
        if not ref.registry_host or ".amazonaws.com" not in ref.registry_host:
            raise RegistryError(
                "AWS ECR repository must include registry host (e.g. <acct>.dkr.ecr.<region>.amazonaws.com/<repo>)"
            )
        return ref

    def build_login_host(self, credentials: RegistryCredentials | None = None) -> str:
        if credentials and credentials.registry_host:
            return credentials.registry_host
        raise RegistryError("AWS ECR login host requires an explicit registry_host credential")
