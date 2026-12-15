# SPDX-License-Identifier: AGPL-3.0-or-later
"""
The client session BuildKit needs to pull images during a build.
"""

from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from uuid import uuid4

from aiohttp.connector import Connection as HttpConnection
from google.protobuf.empty_pb2 import Empty
from grpclib.const import Cardinality, Handler, Status
from grpclib.exceptions import GRPCError
from grpclib.health.service import Health
from grpclib.server import Server, Stream

from slipstage.engine.client import Connection
from slipstage.enums import Engine


class _Anonymous:
    """
    BuildKit's `Auth` service without any logins, so it pulls anonymously.
    """

    def __mapping__(self) -> dict[str, Handler]:
        # grpclib answers an unknown method without a content-type, which BuildKit takes for a broken session
        return {
            f"/moby.filesync.v1.Auth/{method}": Handler(self.refuse, Cardinality.UNARY_UNARY, Empty, Empty)
            for method in ("Credentials", "GetTokenAuthority")
        }

    async def refuse(self, _stream: Stream[Empty, Empty]) -> None:
        raise GRPCError(Status.UNIMPLEMENTED)


class _Server(Server):
    """
    A gRPC server on one upgraded connection, whose bytes aiohttp passes to `feed_data`. BuildKit is the client.
    """

    def __init__(self, connection: HttpConnection) -> None:
        super().__init__([_Anonymous(), Health()])
        self.http2 = self._protocol_factory()
        assert connection.transport is not None
        assert connection.protocol is not None
        self.http2.connection_made(connection.transport)
        connection.protocol.set_parser(self, None)

    def feed_data(self, data: bytes) -> tuple[bool, bytes]:
        self.http2.data_received(data)
        return False, b""

    def feed_eof(self) -> None:
        self.http2.connection_lost(None)


@asynccontextmanager
async def session(connection: Connection) -> AsyncGenerator[str]:
    """
    Keep a session open and yield its ID for the build. Podman needs none, so its ID is empty.
    """
    if connection.engine is Engine.PODMAN:
        yield ""
        return
    identifier = uuid4().hex
    async with connection.docker.upgrade("session", "h2c", {"X-Docker-Expose-Session-Uuid": identifier}) as upgraded:
        _Server(upgraded)
        yield identifier


__all__ = ["session"]
