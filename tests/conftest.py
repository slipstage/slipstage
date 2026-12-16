# SPDX-License-Identifier: AGPL-3.0-or-later

import json
import re
from collections.abc import AsyncGenerator, Callable, Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest
import pytest_asyncio
from aiohttp import web
from pytest_aiohttp import AiohttpServer
from pyzstd import SeekableZstdFile
from yarl import URL

from slipstage.engine.api import Api
from slipstage.engine.client import Connection
from slipstage.enums import Engine
from slipstage.logger import logger
from slipstage.manifest import Manifest
from slipstage.plugins import snap

type MakeManifest = Callable[..., Manifest]


# A logo
SVG = b'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 1 1"/>\n'


def write_slip(path: Path, disk: bytes) -> Path:
    """Write `disk` as a slip, which is seekable zstd."""
    with SeekableZstdFile(path, "w") as file:
        file.write(disk)
    return path


@pytest.fixture(autouse=True)
def isolated(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Iterator[None]:
    """Keep the user's logins, settings and logs out of the tests, and the tests out of them."""
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    for name in ("REGISTRY_AUTH_FILE", "XDG_RUNTIME_DIR", "DOCKER_CONFIG", "DOCKER_HOST", "XDG_STATE_HOME"):
        monkeypatch.delenv(name, raising=False)
    for name in ("DEBUG", "ENGINE", "ENGINE_URL", "REGISTRY", "ARCH", "NO_CACHE"):
        monkeypatch.delenv(f"SLIPSTAGE_{name}", raising=False)
    # Nothing answers there, so builds keep all their snaps
    monkeypatch.setattr(snap, "STORE", URL("http://127.0.0.1:1"))
    yield
    logger.remove()
    logger.disable("slipstage")


@pytest.fixture
def make_manifest() -> MakeManifest:
    """Make a manifest from a minimal valid one and the fields a test is about."""

    def make(**fields: Any) -> Manifest:
        minimal = {
            "name": "My OS",
            "description": "test",
            "from": {"distro": "debian", "release": "lts"},
        }
        return Manifest.model_validate(minimal | fields)

    return make


@dataclass
class FakeEngine:
    """An HTTP server answering like a container engine. Records each request as `METHOD path`, without the version."""

    answers: dict[str, Any]
    requests: list[str] = field(default_factory=list)
    queries: dict[str, dict[str, str]] = field(default_factory=dict)
    bodies: dict[str, bytes] = field(default_factory=dict)

    async def handle(self, request: web.Request) -> web.Response:
        call = f"{request.method} {re.sub(r'^/v[0-9.]+', '', request.path)}"
        self.requests.append(call)
        self.queries[call] = dict(request.query)
        self.bodies[call] = await request.read()
        match self.answers.get(call):
            case None:
                return self.json({"message": f"no answer for {call}"}, status=500)
            case int(status):
                return self.json({"message": f"failed with {status}"}, status=status)
            case bytes(body):
                return web.Response(body=body, content_type="text/plain")
            case answer:
                return self.json(answer)

    @staticmethod
    def json(answer: object, status: int = 200) -> web.Response:
        """Engines send no charset, and aiodocker only reads errors as JSON without one."""
        return web.Response(
            body=json.dumps(answer).encode(), status=status, headers={"Content-Type": "application/json"}
        )


VERSION = {"Version": "5.8", "ApiVersion": "1.44", "Components": [{"Name": "Podman Engine"}]}


@pytest_asyncio.fixture
async def fake_engine(aiohttp_server: AiohttpServer) -> AsyncGenerator[tuple[FakeEngine, str]]:
    """A fake engine and its URL."""
    fake = FakeEngine(answers={"GET /version": VERSION})
    app = web.Application(client_max_size=2**24)
    app.router.add_route("*", "/{path:.*}", fake.handle)
    server = await aiohttp_server(app)
    yield fake, str(server.make_url("")).rstrip("/")


@pytest_asyncio.fixture
async def connection(fake_engine: tuple[FakeEngine, str]) -> AsyncGenerator[Connection]:
    """A connection to the fake engine."""
    docker = Api(url=fake_engine[1])
    async with docker:
        yield Connection(docker=docker, engine=Engine.PODMAN, version="5.8")
