# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Connect to a container engine and confirm which engine answered.
"""

import sys
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from typing import Any

from aiodocker import DockerContextError, DockerError
from pydantic import BaseModel, ConfigDict

from slipstage.engine.api import Api
from slipstage.engine.endpoints import docker_url, podman_url
from slipstage.enums import Engine
from slipstage.errors import EngineError, EngineUnreachableError
from slipstage.logger import logger


class Connection(BaseModel):
    """
    An open connection with its aiodocker client, engine and version.
    """

    model_config = ConfigDict(frozen=True, arbitrary_types_allowed=True)

    docker: Api
    engine: Engine
    version: str


@asynccontextmanager
async def connect(engine: Engine, url: str | None = None) -> AsyncGenerator[Connection]:
    """
    Connect to `engine` at `url` or its default. Raises EngineUnreachableError, or EngineError if another answers.
    """
    if url is None and engine is Engine.PODMAN:
        url = await podman_url()
    logger.debug("connecting to {} at {}", engine, url or "its default endpoint")
    docker = _client(engine, url)
    async with docker:
        try:
            version = await docker.version()
        except DockerError as exc:
            raise EngineUnreachableError(_unreachable(engine, url)) from exc
        answered = _answered(version)
        if answered is not engine:
            msg = f"asked for {engine}, but {url or 'the default endpoint'} is {answered} {version['Version']}"
            raise EngineError(msg)
        logger.info("connected to {} {}", engine, version["Version"])
        logger.debug("{} api {}", engine, version["ApiVersion"])
        yield Connection(docker=docker, engine=engine, version=version["Version"])


def _client(engine: Engine, url: str | None) -> Api:
    """
    Create the aiodocker client. Without a URL, Docker falls back to the rootless socket.
    """
    try:
        # Like the docker CLI: DOCKER_HOST, the current context, then the rootful socket
        return Api(url=url)
    except DockerContextError as exc:
        msg = f"docker's current context is broken: {exc.message}"
        raise EngineError(msg) from exc
    # aiodocker found no endpoint. It raises AssertionError on Linux and ValueError elsewhere
    except (ValueError, AssertionError) as exc:
        # Try rootless Docker last, so DOCKER_HOST, a context or a rootful daemon take priority
        if engine is Engine.DOCKER and url is None and (rootless := docker_url()):
            logger.debug("aiodocker found no docker; trying rootless docker at {}", rootless)
            return Api(url=rootless)
        raise EngineUnreachableError(_unreachable(engine, url)) from exc


def _answered(version: dict[str, Any]) -> Engine:
    """
    Tell which engine sent this `/version` response. Podman lists a `Podman Engine` component and Docker doesn't.
    """
    names = {component.get("Name") for component in version.get("Components", [])}
    return Engine.PODMAN if "Podman Engine" in names else Engine.DOCKER


def _unreachable(engine: Engine, url: str | None) -> str:
    """
    Return the message for an engine that didn't answer, with a hint on starting it.
    """
    where = f" at {url}" if url else ""
    match engine:
        case Engine.DOCKER:
            hint = "is Docker Desktop, the docker service, or rootless docker running?"
        case Engine.PODMAN if sys.platform == "linux":
            hint = "start its socket with `systemctl --user start podman.socket`"
        case Engine.PODMAN:
            hint = "start it with `podman machine start`"
    return f"{engine} isn't answering{where}: {hint}"
