# SPDX-License-Identifier: AGPL-3.0-or-later

import pytest

from slipstage.enums import Arch, PluginName
from slipstage.errors import InvalidManifestError
from slipstage.manifest import Manifest

YAML = """\
name: My Desktop
description: A test system
license: gpl-3.0-or-later
from:
  distro: debian
  release: lts
build:
  tools:
    plugin: apt
    environment:
      LANG: C.UTF-8
    packages:
      - git
  apps:
    plugin: snap
    packages:
      - firefox//edge
"""


def test_manifest_normalizes_fields_and_selects_steps() -> None:
    manifest = Manifest.from_yaml(YAML)
    assert manifest.slug == "my-desktop"
    assert manifest.license == "GPL-3.0-or-later"
    assert manifest.arch is Arch.AMD64
    assert list(manifest.steps_of(PluginName.APT)) == ["tools"]
    assert list(manifest.steps_of(PluginName.SNAP)) == ["apps"]
    assert manifest.steps_of(PluginName.FLATPAK) == {}
    assert manifest.build["tools"].environment == {"LANG": "C.UTF-8"}


@pytest.mark.parametrize(
    ("text", "message"),
    [
        ("name: [", "line 1, column"),
        ("[]", "Input should be a valid dictionary"),
        (YAML.replace("license: gpl-3.0-or-later", "license: not-a-license"), "not an SPDX license expression"),
        (YAML.replace("plugin: apt", "plugin: invalid"), "plugin 'invalid' is not one of"),
    ],
)
def test_from_yaml_reports_parse_and_validation_problems(text: str, message: str) -> None:
    with pytest.raises(InvalidManifestError, match=message):
        Manifest.from_yaml(text)


def test_from_yaml_accumulates_field_errors() -> None:
    with pytest.raises(InvalidManifestError) as error:
        Manifest.from_yaml("name: !!str\nfrom:\n  distro: fedora\n  release: lts\n")
    assert len(error.value.problems) > 1
    assert "slipstage.yaml" in str(error.value)


def test_from_yaml_takes_another_architecture() -> None:
    assert Manifest.from_yaml(f"{YAML}arch: amd64\n", Arch.ARM64).arch is Arch.ARM64
    with pytest.raises(InvalidManifestError, match="archlinux for arm64 not found"):
        Manifest.from_yaml(YAML.replace("distro: debian", "distro: archlinux"), Arch.ARM64)


def test_manifest_rejects_an_unsupported_architecture() -> None:
    with pytest.raises(InvalidManifestError, match="not found"):
        text = YAML.replace("from:", "arch: arm64\nfrom:", 1).replace("distro: debian", "distro: archlinux")
        Manifest.from_yaml(text)


def test_manifest_takes_keywords() -> None:
    assert Manifest.from_yaml(YAML).keywords == []
    assert Manifest.from_yaml(YAML + "keywords:\n  - GNOME\n  - Tiling WM\n").keywords == ["gnome", "tiling wm"]


def test_manifest_takes_a_logo_and_requirements() -> None:
    assert (Manifest.from_yaml(YAML).requirements.memory, Manifest.from_yaml(YAML).requirements.storage) == (
        4 * 10**9,
        25 * 10**9,
    )
    text = YAML + "logo: store/logo\nrequirements:\n  memory: 8GiB\n  storage: 40 GB\n"
    manifest = Manifest.from_yaml(text)
    assert str(manifest.logo) == "store/logo"
    assert (manifest.requirements.memory, manifest.requirements.storage) == (8 << 30, 40 * 10**9)


@pytest.mark.parametrize(
    ("field", "message"),
    [
        ("logo: ../logo.png", "inside the manifest's folder"),
        ("logo: /logo.png", "inside the manifest's folder"),
        ("requirements:\n  memory: 2GiB", "at least 4 GB"),
        ("requirements:\n  storage: 24GB", "at least 25 GB"),
        ("requirements:\n  memory: lots", "could not parse"),
        ("requirements:\n  cpu: 4", "Extra inputs"),
        ("keywords:\n  - gnome, kde", "without commas"),
        ("keywords:\n  - ' '", "without commas"),
        ("keywords: gnome", "valid list"),
    ],
)
def test_manifest_rejects_bad_store_fields(field: str, message: str) -> None:
    with pytest.raises(InvalidManifestError, match=message):
        Manifest.from_yaml(YAML + field + "\n")
