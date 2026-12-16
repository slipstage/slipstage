# SPDX-License-Identifier: AGPL-3.0-or-later

import asyncio
from pathlib import Path

import pytest
from conftest import SVG

from slipstage.errors import ExportError, InvalidManifestError, ManifestError, PushError
from slipstage.manifest import Manifest
from slipstage.registry.reference import Repository
from slipstage.stages.check import check, find_manifest, load, run
from slipstage.stages.export import _path, find
from slipstage.stages.export.constants import SUFFIX
from slipstage.stages.push import _annotations, target


def test_check_stage_finds_and_loads_one_supported_manifest(tmp_path: Path) -> None:
    source = tmp_path / "slipstage.yaml"
    source.write_text("name: Demo\ndescription: test\nfrom:\n  distro: debian\n  release: lts\n", encoding="utf-8")
    assert find_manifest(tmp_path) == source
    assert load(source).name == "Demo"
    checked_path, manifest = run(tmp_path)
    assert checked_path == source
    assert isinstance(manifest, Manifest)
    check(manifest, source)


def test_check_stage_reports_missing_duplicate_and_unreadable_manifests(tmp_path: Path) -> None:
    with pytest.raises(ManifestError, match=r"no slipstage.yaml"):
        find_manifest(tmp_path)
    (tmp_path / "slipstage.yaml").write_text("name: demo", encoding="utf-8")
    (tmp_path / "slipstage.yml").write_text("name: demo", encoding="utf-8")
    with pytest.raises(ManifestError, match=r"both slipstage.yaml and slipstage.yml"):
        find_manifest(tmp_path)
    with pytest.raises(InvalidManifestError) as error:
        load(tmp_path / "slipstage.yaml")
    assert error.value.source == tmp_path / "slipstage.yaml"


def test_check_stage_applies_plugin_rules(tmp_path: Path) -> None:
    manifest = Manifest.model_validate(
        {
            "name": "Demo",
            "description": "test",
            "from": {"distro": "debian", "release": "lts"},
            "build": {"apps": {"plugin": "dnf", "packages": ["git"]}},
        }
    )
    with pytest.raises(InvalidManifestError, match="installs packages with apt"):
        check(manifest, tmp_path / "slipstage.yaml")


def test_target_validates_repository_and_tag_inputs() -> None:
    result = target("ghcr.io/example/demo", ["latest", "v1.2"])
    assert str(result.repository) == "ghcr.io/example/demo"
    assert result.tags == ["latest", "v1.2"]
    with pytest.raises(PushError, match="has no registry"):
        target("example/demo", ["latest"])
    with pytest.raises(PushError, match="String should match pattern"):
        target("ghcr.io/example/demo", ["bad tag"])
    with pytest.raises(PushError, match="needs a tag"):
        target("ghcr.io/example/demo", [])


def test_export_paths_and_metadata_use_manifest_fields(tmp_path: Path) -> None:
    manifest = Manifest.model_validate(
        {
            "name": "Demo OS",
            "version": "2.0",
            "description": "demo",
            "license": "MIT",
            "links": {
                "website": ["https://example.com", "https://example.org"],
                "source-code": "https://github.com/example/demo",
                "contact": "me@example.com",
            },
            "from": {"distro": "debian", "release": "lts"},
        }
    )
    expected = tmp_path / f"demo-os_2.0_amd64{SUFFIX}"
    assert _path(manifest, tmp_path) == expected
    assert _annotations(manifest) == {
        "io.github.slipstage.name": "Demo OS",
        "io.github.slipstage.description": "demo",
        "io.github.slipstage.version": "2.0",
        "io.github.slipstage.license": "MIT",
        "io.github.slipstage.links.website": "https://example.com/ https://example.org/",
        "io.github.slipstage.links.source-code": "https://github.com/example/demo",
        "io.github.slipstage.links.contact": "me@example.com",
        "io.github.slipstage.requirements.memory": str(4 * 10**9),
        "io.github.slipstage.requirements.storage": str(25 * 10**9),
        "org.opencontainers.image.source": "https://github.com/example/demo",
    }
    assert Repository.model_validate("ghcr.io/example/demo").name == "example/demo"


def test_export_find_reports_missing_disk(tmp_path: Path) -> None:
    manifest = Manifest.model_validate(
        {"name": "Demo", "description": "test", "from": {"distro": "debian", "release": "lts"}}
    )
    with pytest.raises(ExportError, match="build it first"):
        asyncio.run(find(manifest, tmp_path))


def test_check_stage_wants_the_logo(tmp_path: Path) -> None:
    source = tmp_path / "slipstage.yaml"
    source.write_text(
        "name: Demo\ndescription: test\nfrom:\n  distro: debian\n  release: lts\nlogo: logo.png\n",
        encoding="utf-8",
    )
    logo = tmp_path / "logo.png"
    for data, message in [
        (None, "can't read logo.png next to slipstage.yaml"),
        (b"GIF89a\x01\x00\x01\x00", "it's image/gif, and stores show image/jpeg, image/png"),
        (b"", "it's not a picture"),
    ]:
        if data is not None:
            logo.write_bytes(data)
        with pytest.raises(InvalidManifestError) as error:
            run(tmp_path)
        [problem] = error.value.problems
        assert problem.loc == ("logo",)
        assert problem.message.startswith(message)
    # The contents decide, not the name
    logo.write_bytes(SVG)
    assert run(tmp_path)[1].logo
