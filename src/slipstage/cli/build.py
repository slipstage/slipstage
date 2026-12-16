# SPDX-License-Identifier: AGPL-3.0-or-later
"""
`slipstage build`: builds the system, writes it to a disk and exports that.
"""

import asyncio
from pathlib import Path
from typing import Final

import typer

from slipstage.cli.follow import follow, spinner
from slipstage.cli.utilities import ARCH, ENGINE, project, setting, settings_of
from slipstage.engine.client import connect
from slipstage.enums import Arch, Engine, Registry
from slipstage.logger import log_to_file
from slipstage.manifest import Manifest
from slipstage.settings import Settings
from slipstage.stages import build, disk, export

REGISTRY: Final = setting("registry", "--registry")


def build_command(
    context: typer.Context,
    *,
    engine: Engine = ENGINE,
    registry: Registry = REGISTRY,
    arch: Arch | None = ARCH,
    no_cache: bool = setting("no_cache", "--no-cache/--cache"),
) -> None:
    """
    Build the disk into the current folder and print its name.
    """
    settings = settings_of(context, engine=engine, registry=registry, arch=arch, no_cache=no_cache)
    manifest = project(settings.arch)
    log_to_file(manifest.slug)
    typer.echo(asyncio.run(_build(manifest, settings)))


async def _build(manifest: Manifest, settings: Settings) -> Path:
    """
    Run the stages and return the exported file.
    """
    async with connect(settings.engine, settings.engine_url) as connection:
        output = build.run(connection, manifest, settings.registry, no_cache=settings.no_cache)
        await follow("build", output, logged=settings.debug)
        async with disk.new(connection, manifest, settings.registry) as volume:
            await follow("disk", disk.run(connection, manifest, volume), logged=settings.debug)
            with spinner("export", logged=settings.debug):
                exported = await export.run(connection, manifest, volume, Path())
    return exported.path


__all__ = ["build_command"]
