# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Build a Containerfile through the engine's `/build` API. The same request works on Docker and Podman.
"""

import base64
import json
from collections.abc import AsyncGenerator

from aiodocker import DockerError

from slipstage.engine.buildkit.control_pb2 import StatusResponse
from slipstage.engine.client import Connection
from slipstage.engine.session import session
from slipstage.engine.tar import pack
from slipstage.errors import BuildError
from slipstage.logger import command_output, logger


async def build(connection: Connection, containerfile: str, tag: str, *, no_cache: bool = False) -> AsyncGenerator[str]:
    """
    Build `containerfile` as `tag`, yielding each step as it starts and then its output. Raises BuildError.
    """
    # Each engine ignores the other's parameters, so one request works on both
    parameters = {
        "version": "2",  # BuildKit on Docker; Podman always uses buildah
        "pull": "1",  # tags like :latest move
        "jobs": "0",  # Podman builds every ready stage in parallel
        "rm": "1",
        "forcerm": "1",  # buildah removes its containers even after a failure
        "dockerfile": "Containerfile",
        "t": tag,
        "nocache": "1" if no_cache else "0",
        # Docker gzips new layers by default, for a push that never comes: the disk stage only mounts the image
        "outputs": json.dumps([{"Type": "moby", "Attrs": {"compression": "uncompressed"}}]),
    }
    logger.info("building {} with {}", tag, connection.engine)
    logger.debug("build parameters: {}", parameters)
    context = pack({"Containerfile": containerfile.encode()})
    # BuildKit resends a step whenever it changes, so each name is shown only once
    started: set[str] = set()
    try:
        async with (
            session(connection) as identifier,
            connection.docker.build(parameters | {"session": identifier}, context) as messages,
        ):
            # Build errors arrive in the stream of a 200 response, and are raised as DockerStreamError
            async for message in messages:
                match message:
                    case {"stream": str(text)}:
                        lines = text.splitlines()
                    case {"id": "moby.buildkit.trace", "aux": str(trace)}:
                        lines = _progress(StatusResponse.FromString(base64.b64decode(trace)), started)
                    case _:
                        lines = []
                for line in lines:
                    command_output.debug("{}", line)  # Pass the line as an argument so loguru leaves its braces alone
                    yield line
    except DockerError as exc:
        raise BuildError(exc.message.strip()) from exc  # Podman's message ends with a newline
    logger.info("built {}", tag)


def _progress(status: StatusResponse, started: set[str]) -> list[str]:
    """
    Turn BuildKit progress into lines. A step's name appears once, when it starts, followed by its output.
    """
    lines = []
    for vertex in status.vertexes:
        if vertex.HasField("started") and vertex.digest not in started:
            started.add(vertex.digest)
            lines.append(vertex.name)
    for log in status.logs:
        lines += log.msg.decode(errors="replace").splitlines()
    return lines
