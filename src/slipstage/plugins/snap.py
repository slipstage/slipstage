# SPDX-License-Identifier: AGPL-3.0-or-later
"""
The snap plugin, which seeds snaps for snapd to install on first boot.
"""

import asyncio
from collections.abc import Iterator, Mapping
from http import HTTPStatus
from typing import ClassVar, Final, override

from aiohttp import ClientError, ClientSession, ClientTimeout
from pydantic import BaseModel, Field
from yarl import URL

from slipstage.enums import PluginName, Tool
from slipstage.errors import Problem
from slipstage.logger import logger
from slipstage.manifest import Manifest, Step
from slipstage.plugins.base import SYSTEM, Copy, Instruction, Mount, Plugin, Run, Stage, step_loc
from slipstage.plugins.base.system import install

STORE: Final = URL("https://api.snapcraft.io/v2/snaps/info")


class _Info(BaseModel):
    """
    The snap store's answer for one snap and architecture.
    """

    releases: list[object] = Field(alias="channel-map")


class SnapPlugin(Plugin):
    """
    Seeds each snap step with a separate `snap prepare-image --append` in its own stage, so each is cached.
    """

    name: ClassVar[PluginName] = PluginName.SNAP
    # The plugin's stage, the seed it writes under /out, and the seed's snaps collected from the download cache
    stage: ClassVar[str] = "snaps"
    seed: ClassVar[str] = "/var/lib/snapd/seed"
    collected: ClassVar[str] = "/snaps"

    @override
    def rules(self, manifest: Manifest, steps: Mapping[str, Step]) -> Iterator[Problem]:
        if not manifest.from_.base.snapd:
            first = next(iter(steps))
            message = f"snap steps need snapd, which {manifest.from_.distro} doesn't package itself"
            yield Problem(loc=step_loc(first), message=message)

    @override
    async def missing(self, manifest: Manifest, steps: Mapping[str, Step]) -> set[str]:
        packages = sorted({package for step in steps.values() for package in step.packages})
        query = {"architecture": str(manifest.arch), "fields": "revision"}

        async def released(package: str) -> bool:
            name = package.partition("//")[0]
            async with store.get(STORE / name, params=query) as response:
                match response.status:
                    case HTTPStatus.OK:
                        return bool(_Info.model_validate_json(await response.read()).releases)
                    case status:
                        # Only a 404 says there's no such snap
                        return status != HTTPStatus.NOT_FOUND

        async with ClientSession(headers={"Snap-Device-Series": "16"}, timeout=ClientTimeout(total=30)) as store:
            try:
                found = await asyncio.gather(*map(released, packages))
            except (ClientError, TimeoutError) as exc:
                logger.warning("can't ask the snap store which snaps there are for {}: {}", manifest.arch, exc)
                return set()
        return {package for package, there in zip(packages, found, strict=True) if not there}

    @override
    def new(self, manifest: Manifest, steps: Mapping[str, Step]) -> Stage:
        downloads = Mount(target=f"/out{self.seed}/snaps", cache=f"slipstage-snaps-{manifest.arch}")
        prepare = ["snap", "prepare-image", "--classic", "--append", f"--arch={manifest.arch}"]
        model = ["/usr/share/snapd/models/generic-classic.model", "/out"]
        # First boot installs no snaps without snapd's own. A step can still list it, to pick a channel
        instructions: list[Instruction] = [
            Run(
                what="snapd's own snap, which first boot needs to install the others",
                argv=[*prepare, "--snap=snapd", *model],
                mounts=[downloads],
            )
        ]
        for name, step in steps.items():
            # slipstage.yaml writes a channel as name//channel, and prepare-image expects name=channel
            snaps = [f"--snap={snap.replace('//', '=', 1)}" for snap in step.packages]
            argv = [*prepare, *snaps, *model]
            instructions.append(Run(what=f"build.{name}", argv=argv, env=step.environment, mounts=[downloads]))
        # The cache also holds other builds' snaps, so take only the ones seed.yaml lists
        collect = f"mkdir {self.collected}; cp $(sed -n 's/^ *file: //p' ../seed.yaml) {self.collected}"
        instructions.append(
            Run(
                what="the seed's snaps, from the download cache",
                argv=[f"cd {downloads.target}; {collect}"],
                shell=True,
                mounts=[downloads],
            )
        )
        # A tools image: the renderer pins it to the build host's platform, so it runs natively
        return Stage(
            name=self.stage,
            from_=Tool.SNAP_PREPARE_IMAGE,
            about=f"snap steps, making /out{self.seed} and {self.collected}",
            instructions=instructions,
        )

    @override
    def end(self, manifest: Manifest, steps: Mapping[str, Step]) -> list[Instruction]:
        instructions: list[Instruction] = [
            install(manifest, ["snapd"], what="snapd: installs the seeded snaps on first boot", stage=SYSTEM)
        ]
        if manifest.from_.base.snap_link:
            link = ["ln", "-sfn", "/var/lib/snapd/snap", "/snap"]
            instructions.append(Run(what=f"snapd on {manifest.from_.distro}: classic snaps need /snap", argv=link))
        return [
            *instructions,
            Copy(stage=self.stage, source=f"/out{self.seed}", target=self.seed),
            Copy(stage=self.stage, source=self.collected, target=f"{self.seed}/snaps"),
        ]
