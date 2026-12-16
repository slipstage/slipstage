# SPDX-License-Identifier: AGPL-3.0-or-later
"""
`links`: snapcraft-style URLs. Each key takes one URL or a list.

In slipstage.yaml:

    links:
      website: https://example.com
      source-code: https://github.com/example/os
      contact: [me@example.com, https://example.com/team]
"""

from pydantic import EmailStr, Field, HttpUrl, field_validator

from slipstage.manifest.base import Model


class Links(Model):
    """
    URLs about the system that installers can show.
    """

    website: list[HttpUrl] = Field(default_factory=list, min_length=1)
    source_code: list[HttpUrl] = Field(
        default_factory=list,
        min_length=1,
        alias="source-code",
        description="the first one also becomes org.opencontainers.image.source, which GitHub links packages with",
    )
    issues: list[HttpUrl] = Field(default_factory=list, min_length=1)
    contact: list[EmailStr | HttpUrl] = Field(default_factory=list, min_length=1)
    changelog: list[HttpUrl] = Field(default_factory=list, min_length=1)

    @field_validator("*", mode="before")
    @classmethod
    def _one_or_many(cls, value: object) -> object:
        """
        Wrap a single URL in a list.
        """
        return [value] if isinstance(value, str) else value
