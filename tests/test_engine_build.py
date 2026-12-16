# SPDX-License-Identifier: AGPL-3.0-or-later

import base64
import io
import json
import tarfile

import pytest
from conftest import FakeEngine

from slipstage.engine.build import build
from slipstage.engine.buildkit.control_pb2 import StatusResponse
from slipstage.engine.client import Connection
from slipstage.errors import BuildError

type Fake = tuple[FakeEngine, str]


def stream(*messages: object) -> bytes:
    return b"".join(json.dumps(message).encode() + b"\r\n" for message in messages)


def progress() -> dict[str, str]:
    status = StatusResponse()
    status.vertexes.add(digest="digest", name="RUN install").started.seconds = 1
    status.logs.add(msg=b"one\ntwo\n")
    return {"id": "moby.buildkit.trace", "aux": base64.b64encode(status.SerializeToString()).decode()}


async def test_sends_the_containerfile_and_parameters(fake_engine: Fake, connection: Connection) -> None:
    fake, _ = fake_engine
    fake.answers["POST /build"] = stream({"stream": "STEP 1\n"})
    assert [line async for line in build(connection, "FROM scratch", "demo", no_cache=True)] == ["STEP 1"]
    assert fake.queries["POST /build"] == {
        "version": "2",
        "pull": "1",
        "jobs": "0",
        "rm": "1",
        "forcerm": "1",
        "dockerfile": "Containerfile",
        "t": "demo",
        "nocache": "1",
        "outputs": '[{"Type": "moby", "Attrs": {"compression": "uncompressed"}}]',
        "session": "",
    }
    with tarfile.open(fileobj=io.BytesIO(fake.bodies["POST /build"])) as context:
        sent = context.extractfile("Containerfile")
        assert sent is not None
        assert sent.read() == b"FROM scratch"


async def test_names_each_buildkit_step_once(fake_engine: Fake, connection: Connection) -> None:
    fake_engine[0].answers["POST /build"] = stream(progress(), {"ignored": "message"}, progress())
    lines = [line async for line in build(connection, "FROM scratch", "demo")]
    assert lines == ["RUN install", "one", "two", "one", "two"]


@pytest.mark.parametrize("answer", [500, stream({"error": "failed with 500\n"})], ids=["refused", "in the stream"])
async def test_reports_a_failed_build(fake_engine: Fake, connection: Connection, answer: object) -> None:
    fake_engine[0].answers["POST /build"] = answer
    with pytest.raises(BuildError, match=r"failed with 500$"):
        _ = [line async for line in build(connection, "FROM scratch", "demo")]
