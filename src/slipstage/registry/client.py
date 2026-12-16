# SPDX-License-Identifier: AGPL-3.0-or-later
"""
A distribution API client for pushing artifacts.
"""

from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from http import HTTPStatus
from pathlib import Path
from typing import Self

from aiohttp import ClientResponse
from pydantic import BaseModel, ValidationError
from yarl import URL

from slipstage.errors import RegistryError
from slipstage.logger import logger
from slipstage.registry.constants import MANIFEST_MEDIA_TYPE
from slipstage.registry.content import Descriptor, Index, Manifest
from slipstage.registry.reference import Repository
from slipstage.registry.retry import retried
from slipstage.registry.session import Session


class Client(BaseModel):
    """
    Pushes blobs and manifests to one repository.
    """

    repository: Repository
    session: Session

    @classmethod
    @asynccontextmanager
    async def open(cls, repository: Repository) -> AsyncGenerator[Self]:
        """
        Open a client for `repository`.
        """
        async with Session.open(repository) as session:
            yield cls(repository=repository, session=session)

    def url(self, path: str) -> URL:
        """
        `path` under the repository.
        """
        return self.session.origin.with_path(f"/v2/{self.repository.name}/{path}")

    async def has_blob(self, descriptor: Descriptor) -> bool:
        """
        Whether the repository has the blob.
        """
        ok = {HTTPStatus.OK, HTTPStatus.NOT_FOUND}
        async with self.session.request("HEAD", self.url(f"blobs/{descriptor.digest}"), ok=ok) as response:
            return response.status == HTTPStatus.OK

    @retried
    async def push_blob(self, descriptor: Descriptor, content: bytes | Path) -> None:
        """
        Upload a blob unless the repository has it.
        """
        if await self.has_blob(descriptor):
            logger.debug("{} already has {}", self.repository, descriptor.digest)
            return
        async with self.session.request("POST", self.url("blobs/uploads/"), ok={HTTPStatus.ACCEPTED}) as response:
            location = _location(response)
        logger.debug("uploading {} ({} bytes)", descriptor.digest, descriptor.size)
        async with self.session.request(
            "PUT",
            location.update_query(digest=descriptor.digest),
            ok={HTTPStatus.CREATED},
            headers={"Content-Type": "application/octet-stream"},
            content=content,
        ) as response:
            _check_digest(response, descriptor.digest)

    @retried
    async def fetch_blob(self, descriptor: Descriptor) -> bytes:
        """
        A small blob's content.
        """
        async with self.session.request("GET", self.url(f"blobs/{descriptor.digest}"), ok={HTTPStatus.OK}) as response:
            data = await response.read()
        if Descriptor.of(data, descriptor.media_type).digest != descriptor.digest:
            msg = f"the registry's {descriptor.digest} holds something else"
            raise RegistryError(msg)
        return data

    @retried
    async def fetch_manifest(self, reference: str) -> tuple[Manifest, Descriptor]:
        """
        The manifest under `reference` and its descriptor.
        """
        url = self.url(f"manifests/{reference}")
        async with self.session.request(
            "GET", url, ok={HTTPStatus.OK}, headers={"Accept": MANIFEST_MEDIA_TYPE}
        ) as response:
            data = await response.read()
        try:
            return Manifest.model_validate_json(data), Descriptor.of(data, MANIFEST_MEDIA_TYPE)
        except ValidationError as exc:
            msg = f"{self.repository}:{reference} isn't a single artifact"
            raise RegistryError(msg) from exc

    @retried
    async def push_manifest(self, manifest: Manifest | Index, reference: str) -> Descriptor:
        """
        Upload `manifest` under `reference` and return its descriptor.
        """
        data = manifest.body()
        descriptor = Descriptor.of(data, manifest.media_type)
        async with self.session.request(
            "PUT",
            self.url(f"manifests/{reference}"),
            ok={HTTPStatus.CREATED},
            headers={"Content-Type": manifest.media_type},
            content=data,
        ) as response:
            _check_digest(response, descriptor.digest)
        return descriptor


def _location(response: ClientResponse) -> URL:
    """
    The upload URL from a 202, which may be relative.
    """
    if not (location := response.headers.get("Location")):
        msg = f"{response.url.with_query(None)} started an upload without saying where to send it"
        raise RegistryError(msg)
    return response.url.join(URL(location))


def _check_digest(response: ClientResponse, expected: str) -> None:
    """
    Refuse a push stored under another digest.
    """
    received = response.headers.get("Docker-Content-Digest")
    if received and received != expected:
        msg = f"the registry stored {received}, not {expected}"
        raise RegistryError(msg)


__all__ = ["Client"]
