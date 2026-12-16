# SPDX-License-Identifier: AGPL-3.0-or-later
"""The build stage: the image it makes and the step it blames for an error."""

import json
from collections.abc import Callable

import pytest
from aiohttp import web
from conftest import FakeEngine, MakeManifest
from pytest_aiohttp import AiohttpServer

from slipstage.engine.client import Connection
from slipstage.enums import Registry
from slipstage.errors import BuildError
from slipstage.logger import logger
from slipstage.manifest import Manifest
from slipstage.plugins import snap
from slipstage.plugins.base import Run
from slipstage.stages import build
from slipstage.stages.build.render import stages

type Fake = tuple[FakeEngine, str]


@pytest.fixture
def manifest(make_manifest: MakeManifest) -> Manifest:
    """Steps in two stages. The first one's command begins the second one's, and the third one's has quotes."""
    return make_manifest(
        build={
            "tools": {"plugin": "apt", "packages": ["git"]},
            "more": {"plugin": "apt", "packages": ["git-lfs"]},
            "quoted": {"plugin": "apt", "packages": ["curl"], "environment": {"GREETING": 'say "hi"'}},
            "apps": {"plugin": "snap", "packages": ["firefox"]},
        }
    )


def command_of(manifest: Manifest, what: str) -> str:
    """The command of the RUN called `what`, as engines print it."""
    runs = [run for stage in stages(manifest) for run in stage.instructions if isinstance(run, Run)]
    return next(" ".join(run.command) for run in runs if run.what == what)


def podman(command: str) -> str:
    return f'building at STEP "RUN {command}": while running runtime: exit status 100'


def docker(command: str) -> str:
    return f"process {json.dumps(command)} did not complete successfully: exit code: 100"


@pytest.mark.parametrize("error", [podman, docker])
@pytest.mark.parametrize("step", ["build.tools", "build.more", "build.quoted", "build.apps", "esp"])
def test_failed_step_is_the_one_in_the_error(manifest: Manifest, step: str, error: Callable[[str], str]) -> None:
    assert build.failed_step(error(command_of(manifest, step)), manifest) == step


def test_failed_step_is_unknown_for_other_errors(manifest: Manifest) -> None:
    assert build.failed_step("no space left on device", manifest) is None


async def test_run_names_the_step_that_failed(fake_engine: Fake, connection: Connection, manifest: Manifest) -> None:
    message = podman(command_of(manifest, "build.more"))
    fake_engine[0].answers["POST /build"] = json.dumps({"error": message}).encode()
    with pytest.raises(BuildError, match=r"^build\.more: .*exit status 100") as caught:
        _ = [line async for line in build.run(connection, manifest, Registry.GHCR)]
    assert caught.value.step == "build.more"


async def test_run_passes_on_errors_outside_a_step(
    fake_engine: Fake, connection: Connection, manifest: Manifest
) -> None:
    fake_engine[0].answers["POST /build"] = json.dumps({"error": "no space left on device"}).encode()
    with pytest.raises(BuildError, match=r"^no space left on device$") as caught:
        _ = [line async for line in build.run(connection, manifest, Registry.GHCR)]
    assert caught.value.step is None


@pytest.mark.parametrize("no_cache", [False, True])
async def test_run_builds_the_system_image(
    fake_engine: Fake, connection: Connection, manifest: Manifest, no_cache: bool
) -> None:
    fake, _ = fake_engine
    fake.answers["POST /build"] = b'{"stream": "STEP 1/2\\nSTEP 2/2\\n"}'
    output = [line async for line in build.run(connection, manifest, Registry.QUAY, no_cache=no_cache)]
    assert output == ["STEP 1/2", "STEP 2/2"]
    assert fake.queries["POST /build"]["t"] == build.image(manifest) == "localhost/slipstage/my-os"
    assert fake.queries["POST /build"]["nocache"] == str(int(no_cache))
    assert b"quay.io/" in fake.bodies["POST /build"]


async def test_skips_snaps_the_store_does_not_have(
    aiohttp_server: AiohttpServer, monkeypatch: pytest.MonkeyPatch, make_manifest: MakeManifest
) -> None:
    async def info(request: web.Request) -> web.Response:
        assert request.query["architecture"] == "arm64"
        match request.match_info["name"]:
            case "hwctl":
                return web.json_response({"channel-map": []})
            case "busy":
                return web.Response(status=503)
            case "gone":
                return web.Response(status=404)
            case _:
                return web.json_response({"channel-map": [{"revision": 1}]})

    store = web.Application()
    store.router.add_get("/{name}", info)
    monkeypatch.setattr(snap, "STORE", (await aiohttp_server(store)).make_url(""))
    warnings: list[str] = []
    logger.enable("slipstage")
    logger.add(lambda message: warnings.append(message.record["message"]), level="WARNING")
    manifest = make_manifest(
        arch="arm64",
        build={
            # A deb, so not the snap that's missing
            "tools": {"plugin": "apt", "packages": ["hwctl"]},
            "apps": {"plugin": "snap", "packages": ["firefox//edge", "hwctl", "busy"]},
            "more": {"plugin": "snap", "packages": ["gone//stable"]},
        },
    )
    found = await build.available(manifest)
    assert {name: step.packages for name, step in found.build.items()} == {
        "tools": ["hwctl"],
        "apps": ["firefox//edge", "busy"],
    }
    assert warnings == [
        "build.apps: skipping hwctl, which isn't available for arm64",
        "build.more: skipping gone//stable, which isn't available for arm64",
    ]


async def test_keeps_every_snap_if_the_store_is_down(manifest: Manifest) -> None:
    assert await build.available(manifest) == manifest
