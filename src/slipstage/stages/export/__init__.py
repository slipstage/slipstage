# SPDX-License-Identifier: AGPL-3.0-or-later
"""
The export stage: streams the disk from its volume into `<slug>_<version>_<arch>.slip`, compressing as it goes.
"""

import asyncio
import hashlib
import io
import tarfile
from collections.abc import Buffer
from pathlib import Path
from typing import override

from aiodocker import DockerError
from aiodocker.types import JSONObject
from aiohttp import StreamReader
from pydantic import BaseModel, ByteSize, ConfigDict, Field
from pyzstd import CParameter, SeekableZstdFile

from slipstage.engine.cleanup import remove
from slipstage.engine.client import Connection
from slipstage.errors import ExportError
from slipstage.logger import logger
from slipstage.manifest import Manifest
from slipstage.stages.disk import Disk
from slipstage.stages.disk.constants import LABEL
from slipstage.stages.export.constants import CHUNK_SIZE, FRAME_SIZE, JOB_SIZE, SUFFIX, WORKERS


class Slip(BaseModel):
    """
    The compressed disk on the host.
    """

    model_config = ConfigDict(frozen=True)

    path: Path
    digest: str = Field(description="sha256 of the compressed file, used as the artifact layer's digest")
    size: ByteSize
    disk_size: ByteSize = Field(description="of the raw disk, which is what it takes on a drive")


class Exported(Slip):
    """
    A disk that was just exported, with what it holds.
    """

    disk_digest: str = Field(description="sha256 of the raw disk, the same however it is compressed")


async def run(connection: Connection, manifest: Manifest, disk: Disk, directory: Path) -> Exported:
    """
    Export `disk` to `directory`. Raises ExportError on failure.
    """
    path = _path(manifest, directory)
    # The archive API needs a container, so create one with the volume and never start it
    config: JSONObject = {"Image": disk.tools, "Labels": {LABEL: manifest.slug}, "HostConfig": {"Mounts": [disk.mount]}}
    logger.info("exporting the disk to {}", path)
    try:
        container = await connection.docker.containers.create(config)
        try:
            async with connection.docker.archive(container.id, disk.path) as content:
                body = _Body(content, asyncio.get_running_loop())
                exported = await asyncio.to_thread(_write, body, path)
        finally:
            await remove(f"container {container.id}", container.delete(force=True))
    except DockerError as exc:
        raise ExportError(exc.message) from exc
    except OSError as exc:
        msg = f"can't write {path}: {exc}"
        raise ExportError(msg) from exc
    logger.info("exported {}: {} to {}", path, exported.disk_size.human_readable(), exported.size.human_readable())
    logger.debug("digests: {} (file), {} (disk)", exported.digest, exported.disk_digest)
    return exported


async def find(manifest: Manifest, directory: Path) -> Slip:
    """
    Return the disk an earlier run exported to `directory`. Raises ExportError if there is none.
    """
    path = _path(manifest, directory)
    try:
        digest, disk_size = await asyncio.gather(asyncio.to_thread(_digest, path), asyncio.to_thread(_disk_size, path))
    except FileNotFoundError as exc:
        msg = f"no {path}: build it first"
        raise ExportError(msg) from exc
    except OSError as exc:
        msg = f"can't read {path}: {exc}"
        raise ExportError(msg) from exc
    return Slip(path=path, size=ByteSize(path.stat().st_size), digest=digest, disk_size=disk_size)


def _path(manifest: Manifest, directory: Path) -> Path:
    """
    Where `manifest`'s disk goes in `directory`.
    """
    name = "_".join(filter(None, [manifest.slug, manifest.version, manifest.arch]))
    return directory / f"{name}{SUFFIX}"


class _Body(io.RawIOBase):
    """
    Exposes the response body as a file to a worker thread. Each read waits on the event loop for more bytes.
    """

    def __init__(self, content: StreamReader, loop: asyncio.AbstractEventLoop) -> None:
        self.content = content
        self.loop = loop

    @override
    def readable(self) -> bool:
        return True

    @override
    def readinto(self, buffer: Buffer) -> int:
        view = memoryview(buffer).cast("B")
        data = asyncio.run_coroutine_threadsafe(self.content.read(len(view)), self.loop).result()
        view[: len(data)] = data
        return len(data)


def _write(body: _Body, path: Path) -> Exported:
    """
    Compress the disk to `path`. Runs in a worker thread because every file operation blocks.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    # Write to a temporary name and rename, so a failed export never leaves a partial file
    partial = path.with_name(f".{path.name}.partial")
    try:
        disk_digest, disk_size = _compress(body, partial)
        partial.replace(path)
    finally:
        partial.unlink(missing_ok=True)
    return Exported(
        path=path,
        digest=_digest(path),
        size=ByteSize(path.stat().st_size),
        disk_digest=disk_digest,
        disk_size=ByteSize(disk_size),
    )


def _compress(body: _Body, partial: Path) -> tuple[str, int]:
    """
    Compress the disk from the archive's tar into seekable zstd at the default level. Returns its sha256 and size.

    The output is the same however many cores compress it.
    """
    options: dict[int, int] = {CParameter.nbWorkers: WORKERS, CParameter.jobSize: JOB_SIZE}
    disk = hashlib.sha256()
    # tarfile reads 10 KiB at a time by default, and each read waits on the event loop
    with tarfile.open(fileobj=body, mode="r|", bufsize=CHUNK_SIZE) as tar:
        member = tar.next()
        source = tar.extractfile(member) if member else None
        if member is None or source is None:
            msg = "the disk's archive holds no file"
            raise ExportError(msg)
        with SeekableZstdFile(partial, "w", level_or_option=options, max_frame_content_size=FRAME_SIZE) as out:
            while chunk := source.read(CHUNK_SIZE):
                disk.update(chunk)
                out.write(chunk)
    return f"sha256:{disk.hexdigest()}", member.size


def _disk_size(path: Path) -> ByteSize:
    """
    The raw disk's size, from the seek table at the end of the file. Raises ExportError if it has none.
    """
    if not SeekableZstdFile.is_seekable_format_file(path):
        msg = f"{path} isn't a slip: export it again"
        raise ExportError(msg)
    with SeekableZstdFile(path) as file:
        info = file.seek_table_info
    # Only None once the file is closed
    assert info is not None
    return ByteSize(info[2])


def _digest(path: Path) -> str:
    """
    Return a file's sha256 in OCI digest form.
    """
    with path.open("rb") as file:
        return f"sha256:{hashlib.file_digest(file, 'sha256').hexdigest()}"


__all__ = ["Exported", "Slip", "find", "run"]
