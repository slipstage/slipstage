# SPDX-License-Identifier: AGPL-3.0-or-later
"""
The push stage: uploads the exported disk as an OCI artifact, or merges several architectures'. Needs no engine.
"""

import asyncio
from collections.abc import Sequence
from pathlib import Path
from typing import Self

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from slipstage.enums import Arch
from slipstage.errors import PushError
from slipstage.logger import logger
from slipstage.manifest import Manifest
from slipstage.manifest.logo import media_type
from slipstage.registry import (
    CONFIG_MEDIA_TYPE,
    Client,
    Descriptor,
    Digest,
    Index,
    Platform,
    Reference,
    Repository,
    Tag,
)
from slipstage.registry import Manifest as ArtifactManifest
from slipstage.stages.export import Slip
from slipstage.stages.export.constants import MEDIA_TYPE
from slipstage.stages.push.constants import ARTIFACT_TYPE, OCI, SLIPSTAGE


class Target(BaseModel):
    """
    Where to push, and the tags to push under.
    """

    model_config = ConfigDict(frozen=True)

    repository: Repository
    tags: list[Tag] = Field(default=[], description="a merge adds the version its slips share")
    sources: list[Reference] = Field(default=[], description="pushed slips to merge, instead of pushing one")

    @model_validator(mode="after")
    def _tagged(self) -> Self:
        """
        Reject a push without tags. A merge may still find the version.
        """
        if not self.tags and not self.sources:
            msg = "needs a tag"
            raise ValueError(msg)
        return self


class Pushed(BaseModel):
    """
    The pushed artifact or index.
    """

    model_config = ConfigDict(frozen=True)

    repository: Repository
    tags: list[Tag]
    digest: Digest = Field(description="of the manifest or index, to pull exactly this")


def target(repository: str, tags: Sequence[str], sources: Sequence[str] = ()) -> Target:
    """
    Check where to push, before anything slow. Raises PushError if the repository, a tag or a source is invalid.
    """
    try:
        return Target.model_validate({"repository": repository, "tags": tags, "sources": sources})
    except ValidationError as exc:
        msg = "; ".join(f"{error['input']!r}: {error['msg'].removeprefix('Value error, ')}" for error in exc.errors())
        raise PushError(msg) from exc


def with_version(version: str | None, tags: Sequence[str], arch: Arch | None = None) -> list[str]:
    """
    The version as a tag, ending in `arch` if that's set, and then `tags`.
    """
    if not version:
        return list(tags)
    # A tag can't have these
    tag = version.replace("~", "-").replace("^", "-")
    return list(dict.fromkeys([f"{tag}-{arch}" if arch else tag, *tags]))


async def run(manifest: Manifest, slip: Slip, target: Target) -> Pushed:
    """
    Push `slip` to `target`. Raises RegistryError if the registry refuses, or PushError if the file can't be read.
    """
    platform = Platform(architecture=manifest.arch).body()
    config = Descriptor.of(platform, CONFIG_MEDIA_TYPE)
    layer = Descriptor(
        media_type=MEDIA_TYPE,
        digest=slip.digest,
        size=slip.size,
        # oras names the file it pulls after OCI's title
        annotations={
            f"{OCI}.title": slip.path.name,
            f"{SLIPSTAGE}.title": slip.path.name,
            f"{SLIPSTAGE}.role": "disk",
            f"{SLIPSTAGE}.disk.size": str(slip.disk_size),
        },
    )
    logger.info("pushing {} ({}) to {}", slip.path, slip.size.human_readable(), target.repository)
    try:
        logo = await asyncio.to_thread(_logo, manifest)
        artifact = ArtifactManifest(
            artifact_type=ARTIFACT_TYPE,
            config=config,
            layers=[layer, *(descriptor for descriptor, _ in logo)],
            annotations=_annotations(manifest),
        )
        async with Client.open(target.repository) as client:
            await client.push_blob(config, platform)
            await client.push_blob(layer, slip.path)
            for descriptor, data in logo:
                await client.push_blob(descriptor, data)
            return await _tag(client, artifact, target.tags)
    except OSError as exc:
        raise PushError(str(exc)) from exc


async def merge(target: Target) -> Pushed:
    """
    Push an index of the target's sources, one per platform, under the version they share and the target's tags.

    Raises PushError if they can't go together, or there's no tag.
    """
    async with Client.open(target.repository) as client:
        slips = await asyncio.gather(*(_source(client, source) for source in target.sources))
        platforms = [descriptor.platform for descriptor, _ in slips]
        if len(set(platforms)) < len(platforms):
            msg = f"{', '.join(target.sources)}: more than one is for the same architecture"
            raise PushError(msg)
        first, *others = [annotations for _, annotations in slips]
        shared = {name: value for name, value in first.items() if all(each.get(name) == value for each in others)}
        index = Index(artifact_type=ARTIFACT_TYPE, manifests=[each for each, _ in slips], annotations=shared)
        tags = with_version(shared.get(f"{SLIPSTAGE}.version"), target.tags)
        if not tags:
            msg = f"{', '.join(target.sources)}: they share no version to use as the tag, so give one"
            raise PushError(msg)
        return await _tag(client, index, tags)


async def _source(client: Client, reference: Reference) -> tuple[Descriptor, dict[str, str]]:
    """
    A pushed slip's entry in an index, with the platform from its config, and its annotations.
    """
    artifact, descriptor = await client.fetch_manifest(reference)
    if (artifact.artifact_type, artifact.config.media_type) != (ARTIFACT_TYPE, CONFIG_MEDIA_TYPE):
        msg = f"{client.repository} has no slip with an architecture at {reference}: push it again"
        raise PushError(msg)
    platform = Platform.model_validate_json(await client.fetch_blob(artifact.config))
    logger.debug("{} is for {}", reference, platform.architecture)
    entry = descriptor.model_copy(update={"platform": platform, "artifact_type": artifact.artifact_type})
    return entry, artifact.annotations or {}


async def _tag(client: Client, content: ArtifactManifest | Index, tags: list[Tag]) -> Pushed:
    """
    Push `content` under each tag. This comes last, so no tag ever names something that isn't there.
    """
    for tag in tags:
        pushed = await client.push_manifest(content, tag)
        logger.info("pushed {}:{}", client.repository, tag)
    logger.debug("digest: {}", pushed.digest)
    return Pushed(repository=client.repository, tags=tags, digest=pushed.digest)


def _logo(manifest: Manifest) -> list[tuple[Descriptor, bytes]]:
    """
    The logo as a layer, from the current folder, or none. Untitled, so `oras pull` skips it.

    Raises PushError if it changed since the check into something stores can't show.
    """
    if not manifest.logo:
        return []
    data = Path(manifest.logo).read_bytes()
    try:
        descriptor = Descriptor.of(data, media_type(data))
    except ValueError as exc:
        msg = f"logo {manifest.logo}: {exc}"
        raise PushError(msg) from exc
    return [(descriptor.model_copy(update={"annotations": {f"{SLIPSTAGE}.role": "logo"}}), data)]


def _annotations(manifest: Manifest) -> dict[str, str]:
    """
    The system's description, named as in slipstage.yaml. A link's URLs are separated by spaces, keywords by commas.

    Has no time of push, so the same disk always has the same digest.
    """
    links = manifest.links.model_dump(by_alias=True)
    ours = {
        "name": manifest.name,
        "summary": manifest.summary,
        "description": manifest.description,
        "version": manifest.version,
        "license": manifest.license,
        "keywords": ", ".join(manifest.keywords),
        **{f"links.{name}": " ".join(map(str, urls)) for name, urls in links.items()},
        **{f"requirements.{name}": size for name, size in manifest.requirements.model_dump().items()},
    }
    annotations = {f"{SLIPSTAGE}.{name}": str(value) for name, value in ours.items() if value}
    # GitHub links a package to the repository named here
    if manifest.links.source_code:
        annotations[f"{OCI}.source"] = str(manifest.links.source_code[0])
    return annotations


__all__ = ["Pushed", "Target", "merge", "run", "target", "with_version"]
