# SPDX-License-Identifier: AGPL-3.0-or-later
"""The stages that use an engine, against a fake one."""

import errno
import hashlib
import io
import json
import tarfile
from pathlib import Path

import pytest
from conftest import FakeEngine, MakeManifest
from pyzstd import SeekableZstdFile

from slipstage.engine.client import Connection
from slipstage.enums import Registry
from slipstage.errors import DiskError, EngineError, ExportError
from slipstage.stages import clean, disk, export

type Fake = tuple[FakeEngine, str]

DISK = disk.Disk(volume="volume-1", tools="tools")
CONTAINER = "/containers/container-1"


@pytest.fixture
def repart(fake_engine: Fake) -> FakeEngine:
    """An engine whose containers run systemd-repart successfully."""
    fake, _ = fake_engine
    fake.answers |= {
        "POST /containers/create": {"Id": "container-1"},
        f"GET {CONTAINER}/json": {"Id": "container-1", "Config": {"Tty": True}},
        f"PUT {CONTAINER}/archive": b"",
        f"POST {CONTAINER}/start": b"",
        f"GET {CONTAINER}/logs": b'[{"label":"root","raw_size":1024}]',
        f"POST {CONTAINER}/wait": {"StatusCode": 0},
        f"DELETE {CONTAINER}": b"",
    }
    return fake


async def test_disk_volume_lasts_as_long_as_its_context(
    fake_engine: Fake, connection: Connection, make_manifest: MakeManifest
) -> None:
    fake, _ = fake_engine
    fake.answers |= {
        "POST /images/create": {"status": "pulled"},
        "POST /volumes/create": {"Name": "volume-1"},
        "DELETE /volumes/volume-1": b"",
    }
    async with disk.new(connection, make_manifest(), Registry.QUAY) as created:
        assert created == disk.Disk(volume="volume-1", tools="quay.io/slipstage/images/systemd-repart:latest")
        assert "DELETE /volumes/volume-1" not in fake.requests
    assert fake.requests[-1] == "DELETE /volumes/volume-1"
    assert json.loads(fake.bodies["POST /volumes/create"])["Labels"] == {"slipstage": "my-os"}


async def test_disk_reports_tools_that_cannot_be_pulled(
    fake_engine: Fake, connection: Connection, make_manifest: MakeManifest
) -> None:
    fake_engine[0].answers["POST /images/create"] = 500
    with pytest.raises(DiskError, match="failed with 500"):
        async with disk.new(connection, make_manifest(), Registry.GHCR):
            pass


async def test_disk_runs_repart_on_the_system_image(
    repart: FakeEngine, connection: Connection, make_manifest: MakeManifest
) -> None:
    assert [line async for line in disk.run(connection, make_manifest(), DISK)]
    config = json.loads(repart.bodies["POST /containers/create"])
    assert "--architecture=x86-64" in config["Cmd"]
    assert config["HostConfig"]["NetworkMode"] == "none"
    assert config["HostConfig"]["Mounts"] == [
        {"Type": "image", "Source": "localhost/slipstage/my-os", "Target": "/run/slipstage/root"},
        {"Type": "volume", "Source": "volume-1", "Target": "/run/slipstage/out"},
    ]
    with tarfile.open(fileobj=io.BytesIO(repart.bodies[f"PUT {CONTAINER}/archive"])) as sent:
        assert sorted(sent.getnames()) == [
            "run/slipstage/repart.d/10-esp.conf",
            "run/slipstage/repart.d/20-root.conf",
        ]
    assert repart.requests[-1] == f"DELETE {CONTAINER}"


async def test_disk_removes_the_container_when_repart_fails(
    repart: FakeEngine, connection: Connection, make_manifest: MakeManifest
) -> None:
    repart.answers[f"POST {CONTAINER}/wait"] = {"StatusCode": 7}
    with pytest.raises(DiskError, match="exited with 7"):
        _ = [line async for line in disk.run(connection, make_manifest(), DISK)]
    assert repart.requests[-1] == f"DELETE {CONTAINER}"


async def test_export_compresses_the_disk(
    repart: FakeEngine, connection: Connection, make_manifest: MakeManifest, tmp_path: Path
) -> None:
    raw = b"disk" * 100_000
    archive = io.BytesIO()
    with tarfile.open(fileobj=archive, mode="w") as tar:
        member = tarfile.TarInfo("disk.raw")
        member.size = len(raw)
        tar.addfile(member, io.BytesIO(raw))
    repart.answers[f"GET {CONTAINER}/archive"] = archive.getvalue()
    manifest = make_manifest(version="1.0")
    out = tmp_path / "out"

    exported = await export.run(connection, manifest, DISK, out)

    assert [path.name for path in out.iterdir()] == ["my-os_1.0_amd64.slip"]
    with SeekableZstdFile(exported.path) as written:
        assert written.read() == raw
    assert exported.disk_digest == f"sha256:{hashlib.sha256(raw).hexdigest()}"
    assert exported.digest == f"sha256:{hashlib.sha256(exported.path.read_bytes()).hexdigest()}"
    assert repart.queries[f"GET {CONTAINER}/archive"] == {"path": "/run/slipstage/out/disk.raw"}
    assert repart.requests[-1] == f"DELETE {CONTAINER}"
    found = await export.find(manifest, out)
    assert (found.digest, found.disk_size) == (exported.digest, len(raw))


async def test_export_leaves_nothing_behind_when_it_fails(
    repart: FakeEngine, connection: Connection, make_manifest: MakeManifest, tmp_path: Path
) -> None:
    empty = io.BytesIO()
    tarfile.open(fileobj=empty, mode="w").close()
    repart.answers[f"GET {CONTAINER}/archive"] = empty.getvalue()
    out = tmp_path / "out"
    with pytest.raises(ExportError, match="holds no file"):
        await export.run(connection, make_manifest(), DISK, out)
    assert list(out.iterdir()) == []
    assert repart.requests[-1] == f"DELETE {CONTAINER}"


async def test_export_removes_a_half_written_file(
    repart: FakeEngine,
    connection: Connection,
    make_manifest: MakeManifest,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    archive = io.BytesIO()
    with tarfile.open(fileobj=archive, mode="w") as tar:
        tar.addfile(tarfile.TarInfo("disk.raw"))
    repart.answers[f"GET {CONTAINER}/archive"] = archive.getvalue()

    def full(_body: object, partial: Path) -> None:
        partial.write_bytes(b"half")
        raise OSError(errno.ENOSPC, "No space left on device")

    monkeypatch.setattr(export, "_compress", full)
    out = tmp_path / "out"
    with pytest.raises(ExportError, match="No space left"):
        await export.run(connection, make_manifest(), DISK, out)
    assert list(out.iterdir()) == []


async def test_find_wants_a_built_disk(make_manifest: MakeManifest, tmp_path: Path) -> None:
    with pytest.raises(ExportError, match="build it first"):
        await export.find(make_manifest(), tmp_path)
    (tmp_path / "my-os_amd64.slip").write_bytes(b"not zstd")
    with pytest.raises(ExportError, match="isn't a slip"):
        await export.find(make_manifest(), tmp_path)


@pytest.fixture
def leftovers(fake_engine: Fake) -> FakeEngine:
    """An engine with a container, a volume and the system image left in it."""
    fake, _ = fake_engine
    fake.answers |= {
        "GET /containers/json": [{"Id": "container-1"}],
        f"DELETE {CONTAINER}": b"",
        "GET /volumes": {"Volumes": [{"Name": "volume-1"}]},
        "DELETE /volumes/volume-1": b"",
        "DELETE /images/localhost/slipstage/my-os": [],
    }
    return fake


@pytest.mark.parametrize("image", [[], 404], ids=["image", "no image"])
async def test_clean_removes_what_is_labelled(
    leftovers: FakeEngine, connection: Connection, make_manifest: MakeManifest, image: object
) -> None:
    leftovers.answers["DELETE /images/localhost/slipstage/my-os"] = image
    await clean.run(connection, make_manifest())
    assert [call for call in leftovers.requests if call.startswith("DELETE")] == [
        f"DELETE {CONTAINER}",
        "DELETE /volumes/volume-1",
        "DELETE /images/localhost/slipstage/my-os",
    ]
    for listing in ("GET /containers/json", "GET /volumes"):
        assert json.loads(leftovers.queries[listing]["filters"]) == {"label": ["slipstage=my-os"]}


async def test_clean_reports_engine_errors(
    leftovers: FakeEngine, connection: Connection, make_manifest: MakeManifest
) -> None:
    leftovers.answers["DELETE /images/localhost/slipstage/my-os"] = 500
    with pytest.raises(EngineError, match="failed with 500"):
        await clean.run(connection, make_manifest())
