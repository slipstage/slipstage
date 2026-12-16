# SPDX-License-Identifier: AGPL-3.0-or-later
"""
The snap plugin, which seeds snaps for snapd to install on first boot.
"""

from collections.abc import Iterator, Mapping
from typing import ClassVar, override

from slipstage.enums import PluginName, Tool
from slipstage.errors import Problem
from slipstage.manifest import Manifest, Step
from slipstage.plugins.base import SYSTEM, Copy, Instruction, Mount, Plugin, Run, Stage, step_loc
from slipstage.plugins.base.system import install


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
