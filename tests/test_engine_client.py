# SPDX-License-Identifier: AGPL-3.0-or-later

import io
import sys
import tarfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from aiodocker import DockerContextError, DockerError
from conftest import FakeEngine
from pytest_subprocess import FakeProcess
from pytest_subprocess.utils import Any

from slipstage.engine import client, endpoints
from slipstage.engine.cleanup import remove
from slipstage.engine.tar import pack
from slipstage.enums import Engine
from slipstage.errors import EngineError, EngineUnreachableError

type Fake = tuple[FakeEngine, str]

INSPECT: list[str | Any] = ["podman", "machine", "inspect", FakeProcess.any()]


async def test_connects_to_the_engine_asked_for(fake_engine: Fake) -> None:
    async with client.connect(Engine.PODMAN, fake_engine[1]) as connection:
        assert (connection.engine, connection.version) == (Engine.PODMAN, "5.8")


async def test_refuses_another_engine(fake_engine: Fake) -> None:
    with pytest.raises(EngineError, match=r"asked for docker, but .* is podman 5\.8"):
        async with client.connect(Engine.DOCKER, fake_engine[1]):
            pass


async def test_reports_an_engine_that_does_not_answer(unused_tcp_port: int) -> None:
    with pytest.raises(EngineUnreachableError, match="isn't answering at"):
        async with client.connect(Engine.PODMAN, f"http://127.0.0.1:{unused_tcp_port}"):
            pass


async def test_tries_rootless_docker_last(monkeypatch: pytest.MonkeyPatch) -> None:
    rootless = Mock()
    docker = Mock(side_effect=[AssertionError("no endpoint"), rootless])
    monkeypatch.setattr(client, "Api", docker)
    monkeypatch.setattr(client, "docker_url", lambda: "unix:///run/user/1000/docker.sock")
    assert client._client(Engine.DOCKER, None) is rootless
    docker.assert_called_with(url="unix:///run/user/1000/docker.sock")


@pytest.mark.parametrize(
    ("error", "raised", "message"),
    [
        (DockerContextError("bad context"), EngineError, "context is broken: bad context"),
        (ValueError("no endpoint"), EngineUnreachableError, "podman isn't answering"),
    ],
)
def test_reports_a_client_that_cannot_be_made(
    monkeypatch: pytest.MonkeyPatch, error: Exception, raised: type[Exception], message: str
) -> None:
    monkeypatch.setattr(client, "Api", Mock(side_effect=error))
    with pytest.raises(raised, match=message):
        client._client(Engine.PODMAN, None)


@pytest.mark.parametrize(("uid", "socket"), [(0, "/run/podman"), (1000, "/run/user/1000/podman")])
async def test_podman_socket_on_linux(monkeypatch: pytest.MonkeyPatch, uid: int, socket: str) -> None:
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr("os.geteuid", lambda: uid)
    monkeypatch.setattr(endpoints, "user_runtime_path", lambda: Path("/run/user/1000"))
    assert await endpoints.podman_url() == f"unix://{socket}/podman.sock"


@pytest.mark.parametrize(
    ("platform", "printed", "url"),
    [
        ("win32", r"\\.\pipe\podman-machine-default", "npipe:////./pipe/podman-machine-default"),
        ("darwin", "/tmp/podman.sock", "unix:///tmp/podman.sock"),
    ],
)
async def test_podman_machine_elsewhere(
    monkeypatch: pytest.MonkeyPatch, fp: FakeProcess, platform: str, printed: str, url: str
) -> None:
    fp.register(INSPECT, stdout=printed)
    monkeypatch.setattr(endpoints, "sys", SimpleNamespace(platform=platform))
    assert await endpoints.podman_url() == url


async def test_reports_a_missing_podman_machine(monkeypatch: pytest.MonkeyPatch, fp: FakeProcess) -> None:
    fp.register(INSPECT, returncode=125, stderr="no machine")
    monkeypatch.setattr(sys, "platform", "darwin")
    with pytest.raises(EngineUnreachableError, match="no machine"):
        await endpoints.podman_url()


async def test_rootless_docker_socket(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, fake_engine: Fake) -> None:
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr(endpoints, "user_runtime_path", lambda: tmp_path)
    assert endpoints.docker_url() is None
    monkeypatch.setattr(Path, "is_socket", lambda _: True)
    assert endpoints.docker_url() == f"unix://{tmp_path}/docker.sock"


async def test_failed_cleanup_only_warns() -> None:
    async def deletion() -> None:
        raise DockerError(500, "busy")

    await remove("container x", deletion())


def test_pack_makes_a_ustar_archive() -> None:
    packed = pack({"a.txt": b"first", "sub/b.txt": b"second"})
    assert packed[257:262] == b"ustar"
    with tarfile.open(fileobj=io.BytesIO(packed)) as archive:
        assert archive.getnames() == ["a.txt", "sub/b.txt"]
