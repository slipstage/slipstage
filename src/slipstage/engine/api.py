# SPDX-License-Identifier: AGPL-3.0-or-later
"""
aiodocker's client with the engine requests it doesn't offer. They work the same on Docker and Podman.
"""

from collections.abc import AsyncGenerator, AsyncIterator, Mapping
from contextlib import asynccontextmanager, closing
from typing import Any

from aiodocker import Docker, DockerError
from aiodocker.jsonstream import json_stream_stream
from aiohttp import ClientResponse, StreamReader
from aiohttp.connector import Connection


class Api(Docker):
    """
    A client for either engine. Each request raises DockerError if the engine refuses it.
    """

    @asynccontextmanager
    async def build(self, params: Mapping[str, str], context: bytes) -> AsyncGenerator[AsyncIterator[dict[str, Any]]]:
        """
        Build a tar `context` and yield the engine's messages. `images.build()` can't pass `version` or `jobs`.
        """
        headers = {"Content-Type": "application/x-tar"}
        async with self._open("build", "POST", params=dict(params), data=context, headers=headers) as response:
            yield json_stream_stream(response)

    @asynccontextmanager
    async def archive(self, container: str, path: str) -> AsyncGenerator[StreamReader]:
        """
        Stream `path` from `container` as a tar. `get_archive()` reads it all into memory, too much for a disk.
        """
        # Docker gzips the archive if the client accepts it, on one core and slower than everything after it
        headers = {"Accept-Encoding": "identity"}
        url = f"containers/{container}/archive"
        async with self._open(url, "GET", params={"path": path}, headers=headers) as response:
            yield response.content

    @asynccontextmanager
    async def upgrade(self, path: str, protocol: str, headers: Mapping[str, str]) -> AsyncGenerator[Connection]:
        """
        Switch a connection to `protocol` and yield it.
        """
        headers = {**headers, "Connection": "Upgrade", "Upgrade": protocol}
        async with self._open(path, "POST", headers=headers, timeout=None) as response:
            if response.connection is None:
                msg = f"/{path} didn't switch to {protocol}"
                raise DockerError(response.status, msg)
            yield response.connection

    @asynccontextmanager
    async def _open(self, path: str, method: str, **options: Any) -> AsyncGenerator[ClientResponse]:
        """
        Make a request and close its response, even half read: Docker can't remove a container until then.
        """
        async with self._query(path, method, **options) as response:
            with closing(response):
                yield response


__all__ = ["Api"]
