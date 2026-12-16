# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Repositories and tags.
"""

from typing import Annotated, Any

from pydantic import BaseModel, ConfigDict, Field, model_validator
from yarl import URL

from slipstage.registry.constants import (
    DOCKER_HUB,
    DOCKER_HUB_API,
    NAME_PATTERN,
    REFERENCE_PATTERN,
    REGISTRY_PATTERN,
    TAG_PATTERN,
)

type Tag = Annotated[str, Field(pattern=TAG_PATTERN)]
type Reference = Annotated[str, Field(pattern=REFERENCE_PATTERN)]
"""
A tag or a digest.
"""


class Repository(BaseModel):
    """
    A repository such as `ghcr.io/owner/name`.
    """

    model_config = ConfigDict(frozen=True)

    registry: str = Field(pattern=REGISTRY_PATTERN)
    name: str = Field(pattern=NAME_PATTERN)

    @model_validator(mode="before")
    @classmethod
    def _parse(cls, value: Any) -> Any:
        """
        Split `registry/name`.
        """
        if not isinstance(value, str):
            return value
        match value.partition("/"):
            case (host, "/", name) if "." in host or ":" in host or host == "localhost":
                return {"registry": host.lower(), "name": name}
            case _:
                msg = f"{value!r} has no registry: write it out, as in ghcr.io/owner/name"
                raise ValueError(msg)

    def origin(self) -> URL:
        """
        The registry's API origin.
        """
        host = DOCKER_HUB_API if self.registry == DOCKER_HUB else self.registry
        return URL(f"https://{host}")

    def __str__(self) -> str:
        return f"{self.registry}/{self.name}"


__all__ = ["Reference", "Repository", "Tag"]
