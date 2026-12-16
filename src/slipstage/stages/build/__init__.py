# SPDX-License-Identifier: AGPL-3.0-or-later
"""
The build stage. Builds the manifest's Containerfile as `localhost/slipstage/<slug>`.
"""

import json
from collections.abc import AsyncGenerator

from slipstage.engine.build import build
from slipstage.engine.client import Connection
from slipstage.enums import Registry
from slipstage.errors import BuildError
from slipstage.logger import logger
from slipstage.manifest import Manifest
from slipstage.plugins import in_use
from slipstage.plugins.base import Run
from slipstage.stages.build.constants import REPOSITORY
from slipstage.stages.build.render import render, stages


def image(manifest: Manifest) -> str:
    """
    Return the system image name.
    """
    return f"{REPOSITORY}/{manifest.slug}"


def failed_step(message: str, manifest: Manifest) -> str | None:
    """
    Return the `what` of the RUN that caused a build error, such as `build.tools`.
    """
    for stage in stages(manifest):
        for instruction in stage.instructions:
            if not isinstance(instruction, Run):
                continue
            command = " ".join(instruction.command)
            # Podman quotes it verbatim, Docker as JSON; the closing quote stops a match on a longer command
            if f'{command}"' in message or json.dumps(command, ensure_ascii=False) in message:
                return instruction.what
    return None


async def available(manifest: Manifest) -> Manifest:
    """
    Return the manifest without the packages its architecture doesn't have, warning about each.
    """
    steps = dict(manifest.build)
    for plugin, own in in_use(manifest):
        missing = await plugin.missing(manifest, own)
        for name, step in own.items():
            for package in step.packages:
                if package in missing:
                    logger.warning("build.{}: skipping {}, which isn't available for {}", name, package, manifest.arch)
            packages = [package for package in step.packages if package not in missing]
            steps[name] = steps[name].model_copy(update={"packages": packages})
    return manifest.model_copy(update={"build": {name: step for name, step in steps.items() if step.packages}})


async def run(
    connection: Connection, manifest: Manifest, registry: Registry, *, no_cache: bool = False
) -> AsyncGenerator[str]:
    """
    Build the system image and yield its output. A BuildError names the failing step.
    """
    manifest = await available(manifest)
    containerfile = render(manifest, connection.engine, registry)
    try:
        async for line in build(connection, containerfile, image(manifest), no_cache=no_cache):
            yield line
    except BuildError as exc:
        step = failed_step(str(exc), manifest)
        if step is None:
            raise
        raise BuildError(str(exc), step=step) from exc
