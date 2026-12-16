# SPDX-License-Identifier: AGPL-3.0-or-later
"""
`slipstage push`: pushes the built disk to a registry.
"""

import asyncio
from pathlib import Path

import typer

from slipstage.cli.follow import spinner
from slipstage.cli.utilities import ARCH, project, settings_of
from slipstage.enums import Arch
from slipstage.logger import log_to_file
from slipstage.manifest import Manifest
from slipstage.settings import Settings
from slipstage.stages import export, push


def push_command(
    context: typer.Context,
    repository: str = typer.Argument(help="Where to push, such as ghcr.io/owner/name."),
    *,
    tag: list[str] | None = typer.Option(None, "--tag", "-t", help="A tag besides the version. Repeat for more."),
    arch: Arch | None = ARCH,
    merge: list[str] | None = typer.Option(
        None, "--merge", help="Merge this pushed tag or digest, instead of pushing. Repeat for each."
    ),
) -> None:
    """
    Push the disk in the current folder, or merge the pushed disks of several architectures, and print the reference.
    """
    if merge:
        pushed = asyncio.run(push.merge(push.target(repository, tag or [], merge)))
    else:
        settings = settings_of(context, arch=arch)
        manifest = project(settings.arch)
        tags = push.with_version(manifest.version, tag or [], settings.arch)
        if not tags:
            msg = "the manifest has no version to use as the tag, so give one"
            raise typer.BadParameter(msg, param_hint="--tag")
        target = push.target(repository, tags)
        log_to_file(manifest.slug)
        pushed = asyncio.run(_push(manifest, target, settings))
    # The reference that pulls exactly this
    typer.echo(f"{pushed.repository}@{pushed.digest}")


async def _push(manifest: Manifest, target: push.Target, settings: Settings) -> push.Pushed:
    """
    Push the exported disk.
    """
    with spinner("push", logged=settings.debug):
        return await push.run(manifest, await export.find(manifest, Path()), target)


__all__ = ["push_command"]
