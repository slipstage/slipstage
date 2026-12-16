# SPDX-License-Identifier: AGPL-3.0-or-later
"""
`requirements`: what a computer needs to run the system, as a game's store page lists it.

In slipstage.yaml, with the least that can be asked for:

    requirements:
      memory: 4GB
      storage: 25GB
"""

from typing import Final

from pydantic import ByteSize, Field, ValidationInfo, field_validator
from pydantic_core import PydanticCustomError

from slipstage.manifest.base import Model

MEMORY: Final = ByteSize(4 * 10**9)
STORAGE: Final = ByteSize(25 * 10**9)


class Requirements(Model):
    """
    The least a computer needs. Every slip also needs UEFI firmware.
    """

    memory: ByteSize = Field(default=MEMORY, description="RAM")
    storage: ByteSize = Field(default=STORAGE, description="space to install to, more than the disk itself")

    @field_validator("memory", "storage")
    @classmethod
    def _enough(cls, size: ByteSize, info: ValidationInfo) -> ByteSize:
        """
        Reject less than the default, which is the least a slip needs.
        """
        least = MEMORY if info.field_name == "memory" else STORAGE
        if size < least:
            kind, message = "too_small", "at least {gb} GB"
            raise PydanticCustomError(kind, message, {"gb": least // 10**9})
        return size
