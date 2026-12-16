# SPDX-License-Identifier: AGPL-3.0-or-later
"""
OCI descriptors, manifests and indexes.
"""

import hashlib
from typing import Annotated, Self

from pydantic import BaseModel, ConfigDict, Field
from pydantic.alias_generators import to_camel

from slipstage.enums import Arch
from slipstage.registry.constants import (
    DIGEST_PATTERN,
    INDEX_MEDIA_TYPE,
    MANIFEST_MEDIA_TYPE,
)

type Digest = Annotated[str, Field(pattern=DIGEST_PATTERN)]


class _Content(BaseModel):
    """
    Frozen, with OCI's camelCase names.
    """

    model_config = ConfigDict(
        frozen=True, alias_generator=to_camel, validate_by_name=True, validate_by_alias=True, serialize_by_alias=True
    )

    def body(self) -> bytes:
        """
        The content as JSON; push and digest these same bytes.
        """
        return self.model_dump_json(exclude_none=True).encode()


class Platform(_Content):
    """
    What an artifact is for: its config, as `oras push --artifact-platform` writes it, and its entry in an index.
    """

    architecture: Arch
    os: str = "linux"


class Descriptor(_Content):
    """
    An OCI content descriptor.
    """

    media_type: str
    digest: Digest
    size: int = Field(ge=0)
    platform: Platform | None = None
    artifact_type: str | None = None
    annotations: dict[str, str] | None = None

    @classmethod
    def of(cls, data: bytes, media_type: str) -> Self:
        """
        Describe `data`.
        """
        return cls(media_type=media_type, digest=f"sha256:{hashlib.sha256(data).hexdigest()}", size=len(data))


class Manifest(_Content):
    """
    An OCI artifact manifest.
    """

    schema_version: int = 2
    media_type: str = MANIFEST_MEDIA_TYPE
    artifact_type: str
    config: Descriptor
    layers: list[Descriptor] = Field(min_length=1)
    annotations: dict[str, str] | None = None


class Index(_Content):
    """
    An OCI index: the same artifact for each platform.
    """

    schema_version: int = 2
    media_type: str = INDEX_MEDIA_TYPE
    artifact_type: str
    manifests: list[Descriptor] = Field(min_length=1)
    annotations: dict[str, str] | None = None


__all__ = ["Descriptor", "Digest", "Index", "Manifest", "Platform"]
