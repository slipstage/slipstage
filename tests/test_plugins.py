# SPDX-License-Identifier: AGPL-3.0-or-later

import pytest

from slipstage.distros.base import BaseDistro
from slipstage.enums import Distro, PackageManager, PluginName, Release
from slipstage.errors import Problem
from slipstage.manifest import Manifest
from slipstage.manifest.source import Source
from slipstage.plugins import PLUGINS, in_use
from slipstage.plugins.apt import AptPlugin
from slipstage.plugins.base import Copy, Run, Stage, step_loc
from slipstage.plugins.base.packages import PackagePlugin
from slipstage.plugins.base.system import install
from slipstage.plugins.dnf import DnfPlugin
from slipstage.plugins.flatpak import FlatpakPlugin
from slipstage.plugins.pacman import PacmanPlugin
from slipstage.plugins.snap import SnapPlugin


def manifest(distro: str, build: dict[str, object]) -> Manifest:
    return Manifest.model_validate(
        {
            "name": "Test",
            "description": "test",
            "from": {"distro": distro, "release": "latest" if distro == "fedora" else "lts"},
            "build": build,
        }
    )


def test_package_plugins_emit_manager_specific_commands_and_cache_ids() -> None:
    cases = [
        (AptPlugin(), "debian", "apt-get", ["apt-get", "install", "--update", "-y", "git"], "DEBIAN_FRONTEND"),
        (DnfPlugin(), "fedora", "dnf", ["dnf", "-y", "--setopt=keepcache=True", "install", "git"], "INITRD"),
        (PacmanPlugin(), "archlinux", "pacman", ["pacman", "-Syu", "--noconfirm", "--needed", "git"], None),
    ]
    for plugin, distro, executable, argv, environment_key in cases:
        target = manifest(distro, {"tools": {"plugin": str(plugin.name), "packages": ["git"]}})
        [instruction] = plugin.init(target, target.build)
        assert isinstance(instruction, Run)
        assert instruction.argv == argv
        if environment_key:
            assert environment_key in instruction.env
        assert all(mount.cache is None or distro in mount.cache for mount in instruction.mounts)
        assert plugin.key(target) == f"{distro}-{Release.LATEST if distro == 'fedora' else Release.LTS}-amd64"
        assert executable in instruction.argv[0]


def test_package_manager_environment_can_override_plugin_defaults() -> None:
    target = manifest("debian", {"tools": {"plugin": "apt", "environment": {"INITRD": "yes"}, "packages": ["git"]}})
    [instruction] = AptPlugin().init(target, target.build)
    assert isinstance(instruction, Run)
    assert instruction.env["INITRD"] == "yes"


def test_package_plugin_reports_wrong_manager_and_duplicate_packages() -> None:
    target = manifest(
        "debian",
        {
            "one": {"plugin": "dnf", "packages": ["git", "firefox"]},
            "two": {"plugin": "dnf", "packages": ["git"]},
        },
    )
    problems = DnfPlugin().check(target, target.build)
    assert problems == [
        Problem(loc=("build", "two"), message="git is in build.one too"),
        Problem(loc=("build", "one"), message="debian installs packages with apt, not dnf"),
        Problem(loc=("build", "two"), message="debian installs packages with apt, not dnf"),
    ]


def test_snap_stage_seeds_channels_and_adds_classic_link() -> None:
    target = manifest("fedora", {"apps": {"plugin": "snap", "packages": ["firefox//edge", "code"]}})
    plugin = SnapPlugin()
    stage = plugin.new(target, target.build)
    assert isinstance(stage, Stage)
    assert stage.from_ is not None
    snapd, apps, *_ = stage.instructions
    assert isinstance(snapd, Run)
    assert "--snap=snapd" in snapd.argv
    assert isinstance(apps, Run)
    assert "--snap=firefox=edge" in apps.argv
    end = plugin.end(target, target.build)
    assert any(isinstance(item, Copy) and item.target == "/var/lib/snapd/seed" for item in end)
    assert any(isinstance(item, Run) and item.what.startswith("snapd on fedora") for item in end)
    assert not list(plugin.rules(target, target.build))


def test_snap_plugin_rejects_distros_without_snapd() -> None:
    target = manifest("archlinux", {"apps": {"plugin": "snap", "packages": ["firefox"]}})
    [problem] = list(SnapPlugin().rules(target, target.build))
    assert problem.loc == step_loc("apps")
    assert "doesn't package itself" in problem.message


def test_flatpak_stage_and_end_copy_installation() -> None:
    target = manifest("debian", {"desktop": {"plugin": "flatpak", "packages": ["org.example.App"]}})
    plugin = FlatpakPlugin()
    stage = plugin.new(target, target.build)
    assert isinstance(stage, Stage)
    assert any(isinstance(item, Run) and item.what == "flathub" for item in stage.instructions)
    assert any(isinstance(item, Run) and "org.example.App" in item.argv for item in stage.instructions)
    assert any(isinstance(item, Copy) for item in plugin.end(target, target.build))


def test_in_use_uses_registered_order_and_manager_install_dispatch() -> None:
    target = manifest("debian", {"tools": {"plugin": "apt", "packages": ["git"]}})
    assert [plugin.name for plugin, _ in in_use(target)] == [PluginName.APT]
    assert [plugin.name for plugin in PLUGINS] == [
        PluginName.SNAP,
        PluginName.FLATPAK,
        PluginName.APT,
        PluginName.DNF,
        PluginName.PACMAN,
    ]
    assert install(target, ["curl"], "curl", "system").argv == ["apt-get", "install", "--update", "-y", "curl"]
    fedora = manifest("fedora", {"tools": {"plugin": "dnf", "packages": ["curl"]}})
    arch = manifest("archlinux", {"tools": {"plugin": "pacman", "packages": ["curl"]}})
    assert install(fedora, ["curl"], "curl", "system").argv[0] == "dnf"
    assert install(arch, ["curl"], "curl", "system").argv[0] == "pacman"
    assert PackagePlugin.key(target).startswith("debian-")


def test_flatpak_rules_reject_bases_without_the_flatpak_package(monkeypatch: pytest.MonkeyPatch) -> None:
    target = manifest("debian", {"desktop": {"plugin": "flatpak", "packages": ["org.example.App"]}})
    base = BaseDistro(name=Distro.DEBIAN, package_manager=PackageManager.APT, flatpak=False)
    monkeypatch.setattr(Source, "base", property(lambda _source: base))
    [problem] = list(FlatpakPlugin().rules(target, target.build))
    assert problem.loc == step_loc("desktop")
    assert "doesn't package itself" in problem.message
