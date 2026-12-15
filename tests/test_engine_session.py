# SPDX-License-Identifier: AGPL-3.0-or-later
"""The BuildKit session, called over its upgraded connection by a gRPC client, as BuildKit does."""

import asyncio
from collections.abc import AsyncGenerator
from contextlib import suppress

import pytest
import pytest_asyncio
from aiodocker import DockerError
from google.protobuf.empty_pb2 import Empty
from grpclib.client import Channel, UnaryUnaryMethod
from grpclib.const import Status
from grpclib.exceptions import GRPCError
from grpclib.health.v1.health_grpc import HealthStub
from grpclib.health.v1.health_pb2 import HealthCheckRequest

from slipstage.engine.api import Api
from slipstage.engine.client import Connection
from slipstage.engine.session import session
from slipstage.enums import Engine


class FakeDocker:
    """Upgrades its first connection, the session, and passes the second one, a gRPC client's, through to it."""

    request = b""
    answer = b"HTTP/1.1 101 Switching Protocols\r\nConnection: Upgrade\r\nUpgrade: h2c\r\n\r\n"
    session: tuple[asyncio.StreamReader, asyncio.StreamWriter] | None = None

    async def handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        if self.session is None:
            self.request = await reader.readuntil(b"\r\n\r\n")
            writer.write(self.answer)
            self.session = reader, writer
            return
        await asyncio.gather(self.copy(reader, self.session[1]), self.copy(self.session[0], writer))

    @staticmethod
    async def copy(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        with suppress(ConnectionError):
            while data := await reader.read(2**16):
                writer.write(data)
        writer.close()


@pytest_asyncio.fixture
async def docker() -> AsyncGenerator[tuple[FakeDocker, int, Connection]]:
    fake = FakeDocker()
    server = await asyncio.start_server(fake.handle, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    client = Api(url=f"http://127.0.0.1:{port}", api_version="v1.44")
    async with server:
        async with client:
            yield fake, port, Connection(docker=client, engine=Engine.DOCKER, version="29")
        if fake.session is not None:
            fake.session[1].close()


async def test_session_answers_health_checks_and_no_logins(docker: tuple[FakeDocker, int, Connection]) -> None:
    fake, port, connection = docker
    async with session(connection) as identifier, Channel("127.0.0.1", port) as channel:
        assert b"POST /v1.44/session " in fake.request
        assert f"X-Docker-Expose-Session-Uuid: {identifier}".encode() in fake.request
        await HealthStub(channel).Check(HealthCheckRequest())
        login = UnaryUnaryMethod(channel, "/moby.filesync.v1.Auth/Credentials", Empty, Empty)
        with pytest.raises(GRPCError) as caught:
            await login(Empty())
        assert caught.value.status is Status.UNIMPLEMENTED


async def test_session_hangs_up_when_the_build_ends(docker: tuple[FakeDocker, int, Connection]) -> None:
    fake, _, connection = docker
    async with session(connection):
        pass
    assert fake.session is not None
    async with asyncio.timeout(5):
        await fake.session[0].read()


async def test_session_needs_an_upgraded_connection(docker: tuple[FakeDocker, int, Connection]) -> None:
    fake, _, connection = docker
    fake.answer = b"HTTP/1.1 200 OK\r\nContent-Length: 0\r\n\r\n"
    with pytest.raises(DockerError, match="/session didn't switch to h2c"):
        async with session(connection):
            pass
