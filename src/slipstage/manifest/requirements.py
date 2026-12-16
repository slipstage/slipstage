# SPDX-License-Identifier: AGPL-3.0-or-later
"""
`requirements`: what a computer needs to run the system, as a game's store page lists it.

In slipstage.yaml, with the least that can be asked for:

    requirements:
      memory: 4GiB
      storage: 25GiB
"""

from typing import Final

from pydantic import ByteSize, Field

from slipstage.manifest.base import Model

MEMORY: Final = ByteSize(4 << 30)
STORAGE: Final = ByteSize(25 << 30)


class Requirements(Model):
    """
    The least a computer needs. Every slip also needs UEFI firmware.
    """

    memory: ByteSize = Field(default=MEMORY, ge=MEMORY, description="RAM")
    storage: ByteSize = Field(default=STORAGE, ge=STORAGE, description="space to install to, more than the disk itself")
