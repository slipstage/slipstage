# SPDX-License-Identifier: AGPL-3.0-or-later
"""Pushing to a registry, against a fake one."""

import base64
import hashlib
import json
from dataclasses import dataclass, field
from http import HTTPStatus
from pathlib import Path

import pytest
import pytest_asyncio
from aiohttp import web
from conftest import SVG, MakeManifest, write_slip
from pytest_aiohttp import AiohttpServer
from yarl import URL

from slipstage.enums import Arch
from slipstage.errors import PushError, RegistryError
from slipstage.registry import Repository, retry
from slipstage.stages import push
from slipstage.stages.export import Slip

LOGIN = "Basic " + base64.b64encode(b"alice:secret").decode()


@dataclass
class FakeRegistry:
    """A registry that wants a login and keeps what is pushed. Uploads go to `storage`, if it's set."""

    blobs: dict[str, bytes] = field(default_factory=dict)
    manifests: dict[str, bytes] = field(default_factory=dict)
    requests: list[str] = field(default_factory=list)
    storage: URL | None = None
    storage_logins: list[str | None] = field(default_factory=list)
    failures: int = 0
    digest: str | None = None

    async def handle(self, request: web.Request) -> web.Response:
        self.requests.append(f"{request.method} {request.path}")
        if request.headers.get("Authorization") != LOGIN:
            return web.Response(status=HTTPStatus.UNAUTHORIZED, headers={"WWW-Authenticate": 'Basic realm="x"'})
        if self.failures:
            self.failures -= 1
            return web.Response(status=HTTPStatus.SERVICE_UNAVAILABLE)
        match request.method, request.path.rsplit("/", 2)[1:]:
            case "HEAD" | "GET", [_, name]:
                found = (self.blobs | self.manifests).get(name)
                return web.Response(body=found, status=HTTPStatus.OK if found else HTTPStatus.NOT_FOUND)
            case "POST", _:
                upload = str(self.storage / "upload") if self.storage else "/upload"
                return web.Response(status=HTTPStatus.ACCEPTED, headers={"Location": upload})
            case "PUT", ["manifests", tag]:
                data = await request.read()
                self.manifests |= {tag: data, sha256(data): data}
                return self.stored(data)
            case _:
                return await self.upload(request)

    async def upload(self, request: web.Request) -> web.Response:
        self.storage_logins.append(request.headers.get("Authorization"))
        data = await request.read()
        self.blobs[request.query["digest"]] = data
        return self.stored(data)

    def stored(self, data: bytes) -> web.Response:
        digest = self.digest or f"sha256:{hashlib.sha256(data).hexdigest()}"
        return web.Response(status=HTTPStatus.CREATED, headers={"Docker-Content-Digest": digest})


@pytest_asyncio.fixture
async def registry(aiohttp_server: AiohttpServer, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> FakeRegistry:
    """A fake registry that is ghcr.io to slipstage, with a login for it."""
    fake = FakeRegistry()
    app = web.Application()
    app.router.add_route("*", "/{path:.*}", fake.handle)
    server = await aiohttp_server(app)
    monkeypatch.setattr(Repository, "origin", lambda _: server.make_url("").origin())
    auth = tmp_path / "auth.json"
    auth.write_text(json.dumps({"auths": {"ghcr.io": {"auth": LOGIN.removeprefix("Basic ")}}}))
    monkeypatch.setenv("REGISTRY_AUTH_FILE", str(auth))
    monkeypatch.setattr(retry, "RETRY_DELAYS", (0, 0))
    return fake


@pytest.fixture
def slip(tmp_path: Path) -> Slip:
    path = write_slip(tmp_path / "my-os.slip", b"raw disk")
    return Slip.model_validate(
        {"path": path, "digest": sha256(path.read_bytes()), "size": path.stat().st_size, "disk_size": 8}
    )


def sha256(data: bytes) -> str:
    return f"sha256:{hashlib.sha256(data).hexdigest()}"


REPOSITORY = "ghcr.io/owner/my-os"
TARGET = push.target(REPOSITORY, ["1.0", "latest"])
PLATFORM = b'{"architecture":"amd64","os":"linux"}'
CONFIG = sha256(PLATFORM)


async def test_pushes_the_disk_and_tags_it_last(
    registry: FakeRegistry, slip: Slip, make_manifest: MakeManifest
) -> None:
    pushed = await push.run(make_manifest(version="1.0", license="MIT"), slip, TARGET)
    assert registry.blobs == {CONFIG: PLATFORM, slip.digest: slip.path.read_bytes()}
    assert registry.manifests["1.0"] == registry.manifests["latest"]
    assert pushed.digest == sha256(registry.manifests["latest"])
    assert registry.requests[-2:] == [f"PUT /v2/owner/my-os/manifests/{tag}" for tag in ("1.0", "latest")]
    manifest = json.loads(registry.manifests["latest"])
    assert manifest["artifactType"] == "application/vnd.slipstage"
    assert manifest["config"]["mediaType"] == "application/vnd.oci.image.config.v1+json"
    assert manifest["layers"][0]["annotations"] == {
        "org.opencontainers.image.title": "my-os.slip",
        "io.github.slipstage.title": "my-os.slip",
        "io.github.slipstage.role": "disk",
        "io.github.slipstage.disk.size": "8",
    }
    assert manifest["annotations"] == {
        "io.github.slipstage.name": "My OS",
        "io.github.slipstage.description": "test",
        "io.github.slipstage.version": "1.0",
        "io.github.slipstage.license": "MIT",
        "io.github.slipstage.requirements.memory": str(4 * 10**9),
        "io.github.slipstage.requirements.storage": str(25 * 10**9),
    }


async def test_pushes_the_logo_keywords_and_requirements(
    registry: FakeRegistry, slip: Slip, make_manifest: MakeManifest, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # push reads the logo from the current folder. Named .png, but an SVG
    monkeypatch.chdir(tmp_path)
    (tmp_path / "logo.png").write_bytes(SVG)
    manifest = make_manifest(
        summary="A desktop", logo="logo.png", keywords=["gnome", "tiling wm"], requirements={"memory": "8GiB"}
    )
    await push.run(manifest, slip, TARGET)
    pushed = json.loads(registry.manifests["latest"])
    [logo] = pushed["layers"][1:]
    assert (logo["mediaType"], logo["annotations"]) == ("image/svg+xml", {"io.github.slipstage.role": "logo"})
    assert registry.blobs[logo["digest"]] == SVG
    assert (
        pushed["annotations"]
        | {
            "io.github.slipstage.summary": "A desktop",
            "io.github.slipstage.keywords": "gnome, tiling wm",
            "io.github.slipstage.requirements.memory": str(8 << 30),
            "io.github.slipstage.requirements.storage": str(25 * 10**9),
        }
        == pushed["annotations"]
    )


async def test_merges_by_the_platform_each_slip_has(
    registry: FakeRegistry, slip: Slip, make_manifest: MakeManifest
) -> None:
    digests: dict[str, str] = {}
    for arch in Arch:
        manifest = make_manifest(version="1.0", description=f"for {arch}", arch=arch)
        # The tag says nothing about the architecture
        pushed = await push.run(manifest, slip, push.target(REPOSITORY, [f"build-{len(digests)}"]))
        digests[arch] = pushed.digest
    merged = await push.merge(push.target(REPOSITORY, ["latest"], ["build-0", digests[Arch.ARM64]]))
    assert registry.manifests["1.0"] == registry.manifests["latest"]
    assert merged.tags == ["1.0", "latest"]
    assert merged.digest == sha256(registry.manifests["latest"])
    assert json.loads(registry.manifests["latest"]) == {
        "schemaVersion": 2,
        "mediaType": "application/vnd.oci.image.index.v1+json",
        "artifactType": "application/vnd.slipstage",
        "manifests": [
            {
                "mediaType": "application/vnd.oci.image.manifest.v1+json",
                "digest": digests[arch],
                "size": len(registry.manifests[f"build-{number}"]),
                "platform": {"architecture": arch, "os": "linux"},
                "artifactType": "application/vnd.slipstage",
            }
            for number, arch in enumerate(("amd64", "arm64"))
        ],
        # The descriptions differ, so the index has none
        "annotations": {
            "io.github.slipstage.name": "My OS",
            "io.github.slipstage.version": "1.0",
            "io.github.slipstage.requirements.memory": str(4 * 10**9),
            "io.github.slipstage.requirements.storage": str(25 * 10**9),
        },
    }


async def test_tags_nothing_if_the_sources_do_not_go_together(
    registry: FakeRegistry, slip: Slip, make_manifest: MakeManifest
) -> None:
    await push.run(make_manifest(), slip, push.target(REPOSITORY, ["one", "two"]))
    await push.merge(push.target(REPOSITORY, ["index"], ["one"]))
    old = json.loads(registry.manifests["one"])
    old["config"]["mediaType"] = "application/vnd.oci.empty.v1+json"
    registry.manifests["old"] = json.dumps(old).encode()
    for source, error, message in [
        ("missing", RegistryError, "missing: 404"),
        ("index", RegistryError, "isn't a single artifact"),
        ("old", PushError, "no slip with an architecture at old"),
        ("two", PushError, "same architecture"),
    ]:
        with pytest.raises(error, match=message):
            await push.merge(push.target(REPOSITORY, ["merged"], ["one", source]))
    assert "merged" not in registry.manifests


async def test_merge_wants_a_tag_without_a_shared_version(
    registry: FakeRegistry, slip: Slip, make_manifest: MakeManifest
) -> None:
    for arch, version in zip(Arch, ("1.0", "2.0"), strict=True):
        await push.run(make_manifest(version=version, arch=arch), slip, push.target(REPOSITORY, [arch]))
    with pytest.raises(PushError, match="share no version"):
        await push.merge(push.target(REPOSITORY, [], list(Arch)))
    assert (await push.merge(push.target(REPOSITORY, ["latest"], list(Arch)))).tags == ["latest"]


def test_a_version_becomes_a_valid_tag() -> None:
    assert push.with_version("1.0~beta^2", ["latest"], Arch.ARM64) == ["1.0-beta-2-arm64", "latest"]


async def test_refuses_a_platform_that_is_not_what_was_pushed(
    registry: FakeRegistry, slip: Slip, make_manifest: MakeManifest
) -> None:
    await push.run(make_manifest(), slip, push.target(REPOSITORY, ["one"]))
    registry.blobs[CONFIG] = b'{"architecture":"arm64","os":"linux"}'
    with pytest.raises(RegistryError, match="holds something else"):
        await push.merge(push.target(REPOSITORY, ["merged"], ["one"]))


def test_rejects_a_bad_source() -> None:
    with pytest.raises(PushError, match=r"'\.\./other'"):
        push.target(REPOSITORY, ["1.0"], ["../other"])


async def test_skips_blobs_the_registry_has(registry: FakeRegistry, slip: Slip, make_manifest: MakeManifest) -> None:
    registry.blobs = {CONFIG: PLATFORM, slip.digest: slip.path.read_bytes()}
    await push.run(make_manifest(), slip, TARGET)
    assert not [call for call in registry.requests if call.startswith("POST")]


async def test_keeps_the_login_from_other_hosts(
    registry: FakeRegistry, slip: Slip, make_manifest: MakeManifest, aiohttp_server: AiohttpServer
) -> None:
    storage = web.Application()
    storage.router.add_put("/upload", registry.upload)
    registry.storage = (await aiohttp_server(storage)).make_url("")
    await push.run(make_manifest(), slip, TARGET)
    assert registry.storage_logins == [None, None]


async def test_does_not_log_in_to_other_hosts(
    registry: FakeRegistry, slip: Slip, make_manifest: MakeManifest, aiohttp_server: AiohttpServer
) -> None:
    async def challenge(_: web.Request) -> web.Response:
        return web.Response(status=HTTPStatus.UNAUTHORIZED, headers={"WWW-Authenticate": "Basic"})

    storage = web.Application()
    storage.router.add_put("/upload", challenge)
    registry.storage = (await aiohttp_server(storage)).make_url("")
    with pytest.raises(RegistryError, match="slipstage only sends one to"):
        await push.run(make_manifest(), slip, TARGET)


async def test_tries_again_when_the_registry_is_busy(
    registry: FakeRegistry, slip: Slip, make_manifest: MakeManifest
) -> None:
    registry.failures = 2
    assert await push.run(make_manifest(), slip, TARGET)


async def test_gives_up_on_a_registry_that_stays_busy(
    registry: FakeRegistry, slip: Slip, make_manifest: MakeManifest
) -> None:
    registry.failures = 3
    with pytest.raises(RegistryError, match="503 Service Unavailable"):
        await push.run(make_manifest(), slip, TARGET)


async def test_refuses_a_blob_stored_under_another_digest(
    registry: FakeRegistry, slip: Slip, make_manifest: MakeManifest
) -> None:
    registry.digest = "sha256:other"
    with pytest.raises(RegistryError, match="stored sha256:other"):
        await push.run(make_manifest(), slip, TARGET)


async def test_reports_a_registry_that_is_down(
    slip: Slip, make_manifest: MakeManifest, monkeypatch: pytest.MonkeyPatch, unused_tcp_port: int
) -> None:
    monkeypatch.setattr(Repository, "origin", lambda _: URL(f"http://127.0.0.1:{unused_tcp_port}"))
    monkeypatch.setattr(retry, "RETRY_DELAYS", ())
    with pytest.raises(RegistryError, match=r"127\.0\.0\.1"):
        await push.run(make_manifest(), slip, TARGET)


@pytest.mark.usefixtures("registry")
async def test_reports_a_disk_that_is_gone(slip: Slip, make_manifest: MakeManifest) -> None:
    slip.path.unlink()
    with pytest.raises(PushError, match="No such file"):
        await push.run(make_manifest(), slip, TARGET)
