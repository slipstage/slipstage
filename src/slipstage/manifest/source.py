# SPDX-License-Identifier: AGPL-3.0-or-later
"""
`from`: the base image.

In slipstage.yaml:

    from:
      distro: debian  # debian, ubuntu, fedora or archlinux
      release: lts    # lts, latest or devel
"""

from typing import Self, override

from pydantic import model_validator
from pydantic_core import PydanticCustomError

from slipstage.distros import DISTROS, BaseDistro
from slipstage.enums import Distro, Registry, Release
from slipstage.manifest.base import Model


class Source(Model):
    """
    The base image, given as a distro and a release channel.
    """

    distro: Distro
    release: Release

    @model_validator(mode="after")
    def _found(self) -> Self:
        """
        Reject a release the distro isn't published for.
        """
        if self.release not in self.base.releases:
            kind, message = "Not-Found", "{distro}:{release} not found; {distro} has {releases}"
            raise PydanticCustomError(
                kind,
                message,
                {
                    "distro": str(self.distro),
                    "releases": ", ".join(r for r in Release if r in self.base.releases),
                    "release": str(self.release),
                },
            )
        return self

    @property
    def base(self) -> BaseDistro:
        """
        The distro's entry in `slipstage.distros`.
        """
        return DISTROS[self.distro]

    def reference(self, registry: Registry) -> str:
        """
        Return the image reference to pull from `registry`.
        """
        return self.base.image(self.release, registry)

    @override
    def __str__(self) -> str:
        return f"{self.distro}:{self.release}"
