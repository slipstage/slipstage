# SPDX-License-Identifier: AGPL-3.0-or-later
"""The slipstage command, run as a user would."""

import base64
import io
import json
import sys
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from conftest import write_slip
from rich.console import Console
from rich.text import Text
from typer.testing import CliRunner

from slipstage.__main__ import run
from slipstage.cli import build as build_cli
from slipstage.cli import clean as clean_cli
from slipstage.cli import follow as follow_cli
from slipstage.cli.main import app, main
from slipstage.enums import Arch, Engine, Registry
from slipstage.errors import BuildError, ExportError, ManifestError, RegistryError
from slipstage.manifest import Manifest
from slipstage.stages import push as push_stage

runner = CliRunner()


@pytest.fixture
def project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A folder with the manifest `slipstage init` writes, as the current one."""
    folder = tmp_path / "My Cool OS"
    folder.mkdir()
    monkeypatch.chdir(folder)
    assert runner.invoke(app, ["init"]).exit_code == 0
    return folder


async def lines(*output: str) -> AsyncGenerator[str]:
    for line in output:
        yield line


def test_init_writes_a_manifest_that_passes_check(project: Path) -> None:
    manifest = Manifest.from_yaml((project / "slipstage.yaml").read_text())
    assert manifest.name == "my-cool-os"
    assert runner.invoke(app, ["check"]).exit_code == 0


def test_init_keeps_a_manifest_that_is_there(project: Path) -> None:
    (project / "slipstage.yaml").rename(project / "slipstage.yml")
    assert isinstance(runner.invoke(app, ["init"]).exception, ManifestError)
    assert not (project / "slipstage.yaml").exists()


class Pipeline:
    """Stand-ins for the stages of `slipstage build`, recording what reaches them."""

    def __init__(self) -> None:
        self.calls: list[str] = []
        self.engine: Engine | None = None
        self.registry: Registry | None = None
        self.no_cache: bool | None = None
        self.arch: Arch | None = None

    @asynccontextmanager
    async def connect(self, engine: Engine, _url: str | None) -> AsyncGenerator[str]:
        self.engine = engine
        yield "connection"

    def build(self, _connection: str, manifest: Manifest, registry: Registry, *, no_cache: bool) -> Any:
        self.calls.append("build")
        self.registry, self.no_cache, self.arch = registry, no_cache, manifest.arch
        return lines("built")

    @asynccontextmanager
    async def new(self, *_: object) -> AsyncGenerator[str]:
        yield "volume"

    def disk(self, *_: object) -> Any:
        self.calls.append("disk")
        return lines("written")

    async def export(self, _connection: str, _manifest: Manifest, volume: str, directory: Path) -> SimpleNamespace:
        self.calls.append(f"export {volume}")
        return SimpleNamespace(path=directory / "my-cool-os_0.1_amd64.slip")


@pytest.fixture
def pipeline(monkeypatch: pytest.MonkeyPatch) -> Pipeline:
    fake = Pipeline()
    monkeypatch.setattr(build_cli, "connect", fake.connect)
    monkeypatch.setattr(build_cli, "build", SimpleNamespace(run=fake.build))
    monkeypatch.setattr(build_cli, "disk", SimpleNamespace(new=fake.new, run=fake.disk))
    monkeypatch.setattr(build_cli, "export", SimpleNamespace(run=fake.export))
    return fake


@pytest.mark.usefixtures("project")
def test_build_runs_the_stages_and_prints_the_file(pipeline: Pipeline) -> None:
    result = runner.invoke(app, ["build"])
    assert result.exit_code == 0, result.output
    assert result.stdout == "my-cool-os_0.1_amd64.slip\n"
    assert pipeline.calls == ["build", "disk", "export volume"]
    assert (pipeline.engine, pipeline.registry, pipeline.no_cache) == (Engine.PODMAN, Registry.GHCR, False)


@pytest.mark.usefixtures("project")
def test_build_takes_options_over_the_environment(pipeline: Pipeline, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SLIPSTAGE_ENGINE", "podman")
    monkeypatch.setenv("SLIPSTAGE_REGISTRY", "quay.io")
    result = runner.invoke(app, ["--debug", "build", "--engine", "docker", "--no-cache"])
    assert result.exit_code == 0, result.output
    assert (pipeline.engine, pipeline.registry, pipeline.no_cache) == (Engine.DOCKER, Registry.QUAY, True)


@pytest.mark.usefixtures("project")
@pytest.mark.parametrize(
    ("options", "variable", "arch"),
    [([], "", Arch.AMD64), (["--arch", "arm64"], "amd64", Arch.ARM64), ([], "arm64", Arch.ARM64)],
    ids=["manifest", "option", "environment"],
)
def test_build_takes_an_architecture(
    pipeline: Pipeline, monkeypatch: pytest.MonkeyPatch, options: list[str], variable: str, arch: Arch
) -> None:
    if variable:
        monkeypatch.setenv("SLIPSTAGE_ARCH", variable)
    result = runner.invoke(app, ["build", *options])
    assert result.exit_code == 0, result.output
    assert pipeline.arch is arch


@pytest.mark.usefixtures("project")
def test_clean_uses_the_engine_asked_for(monkeypatch: pytest.MonkeyPatch) -> None:
    cleaned: list[str] = []
    fake = Pipeline()

    async def clean(_connection: str, manifest: Manifest) -> None:
        cleaned.append(manifest.slug)

    monkeypatch.setattr(clean_cli, "connect", fake.connect)
    monkeypatch.setattr(clean_cli, "clean", SimpleNamespace(run=clean))
    assert runner.invoke(app, ["clean", "--engine", "docker"]).exit_code == 0
    assert (cleaned, fake.engine) == (["my-cool-os"], Engine.DOCKER)


@pytest.mark.parametrize(
    ("options", "tags"),
    [
        ([], ["0.1"]),
        (["--tag", "latest", "-t", "0.1"], ["0.1", "latest"]),
        (["--arch", "amd64", "-t", "lts-amd64"], ["0.1-amd64", "lts-amd64"]),
    ],
    ids=["version", "tags", "architecture"],
)
def test_push_tags_the_disk(
    project: Path, monkeypatch: pytest.MonkeyPatch, options: list[str], tags: list[str]
) -> None:
    write_slip(project / "my-cool-os_0.1_amd64.slip", b"disk")
    pushed: list[str] = []

    async def push(_manifest: Manifest, _slip: object, target: Any) -> SimpleNamespace:
        pushed.extend(target.tags)
        return SimpleNamespace(repository=target.repository, digest="sha256:abc")

    monkeypatch.setattr(push_stage, "run", push)
    result = runner.invoke(app, ["push", "ghcr.io/owner/os", *options])
    assert result.exit_code == 0, result.output
    assert result.stdout == "ghcr.io/owner/os@sha256:abc\n"
    assert pushed == tags


def test_push_pushes_the_architecture_asked_for(project: Path) -> None:
    write_slip(project / "my-cool-os_0.1_amd64.slip", b"disk")
    result = runner.invoke(app, ["push", "ghcr.io/owner/os", "--arch", "arm64"])
    assert isinstance(result.exception, ExportError)
    assert "my-cool-os_0.1_arm64.slip" in str(result.exception)


def test_push_merges_pushed_disks(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    async def merge(target: Any) -> SimpleNamespace:
        assert (target.tags, target.sources) == (["lts"], ["lts-amd64", "lts-arm64"])
        return SimpleNamespace(repository=target.repository, digest="sha256:abc")

    # No slipstage.yaml here
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(push_stage, "merge", merge)
    merging = ["push", "ghcr.io/owner/os", "--merge", "lts-amd64", "--merge", "lts-arm64"]
    result = runner.invoke(app, [*merging, "--tag", "lts"])
    assert result.exit_code == 0, result.output
    assert result.stdout == "ghcr.io/owner/os@sha256:abc\n"


def test_push_wants_a_tag_without_a_version(project: Path) -> None:
    manifest = project / "slipstage.yaml"
    manifest.write_text(manifest.read_text().replace("version: 0.1\n", ""))
    result = runner.invoke(app, ["push", "ghcr.io/owner/os"])
    assert result.exit_code == 2
    # typer colours its errors on GitHub Actions
    assert "--tag" in Text.from_ansi(result.stderr).plain


@pytest.fixture
def logins(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    """The auth file `auth login` writes, as the snap names one with REGISTRY_AUTH_FILE."""
    path = tmp_path / "auth.json"
    monkeypatch.setenv("REGISTRY_AUTH_FILE", str(path))
    return path


def stored(path: Path) -> dict[str, Any]:
    return json.loads(path.read_text())


def test_auth_login_stores_the_password(logins: Path) -> None:
    result = runner.invoke(app, ["auth", "login", "ghcr.io", "-u", "muqtadir", "--password-stdin"], input="secret\n")
    assert result.exit_code == 0, result.output
    assert result.stdout == "logged in to ghcr.io\n"
    assert stored(logins) == {"auths": {"ghcr.io": {"auth": base64.b64encode(b"muqtadir:secret").decode()}}}
    # A login is only for its owner
    assert logins.stat().st_mode & 0o777 == 0o600


def test_auth_login_asks_for_username_and_password(logins: Path) -> None:
    result = runner.invoke(app, ["auth", "login", "ghcr.io"], input="muqtadir\nsecret\n")
    assert result.exit_code == 0, result.output
    assert stored(logins)["auths"]["ghcr.io"] == {"auth": base64.b64encode(b"muqtadir:secret").decode()}


def test_auth_login_keeps_every_other_entry(logins: Path) -> None:
    other = base64.b64encode(b"bob:other").decode()
    logins.write_text(json.dumps({"auths": {"quay.io": {"auth": other}}, "credHelpers": {"ghcr.io": "keyring"}}))
    result = runner.invoke(app, ["auth", "login", "ghcr.io", "-u", "muqtadir", "--password-stdin"], input="secret\n")
    assert result.exit_code == 0, result.output
    assert stored(logins)["auths"]["quay.io"] == {"auth": other}
    # A helper for the registry is asked before the file, hiding the login just stored
    assert stored(logins)["credHelpers"] == {}


def test_auth_login_is_found_by_status_and_removed_by_logout(logins: Path) -> None:
    runner.invoke(app, ["auth", "login", "ghcr.io", "-u", "muqtadir", "--password-stdin"], input="secret\n")
    status = runner.invoke(app, ["auth", "status"])
    assert status.exit_code == 0, status.output
    assert status.stdout == "ghcr.io: logged in as muqtadir\n"
    result = runner.invoke(app, ["auth", "logout", "ghcr.io"])
    assert result.exit_code == 0, result.output
    assert result.stdout == "logged out of ghcr.io\n"
    assert stored(logins) == {"auths": {}}


def test_auth_logout_without_a_login(logins: Path) -> None:
    assert isinstance(runner.invoke(app, ["auth", "logout", "ghcr.io"]).exception, RegistryError)


def test_auth_login_wants_the_password_on_stdin(logins: Path) -> None:
    result = runner.invoke(app, ["auth", "login", "ghcr.io", "-u", "muqtadir", "--password-stdin"], input="")
    assert isinstance(result.exception, RegistryError)


def test_auth_login_never_shows_the_password(logins: Path) -> None:
    result = runner.invoke(
        app, ["auth", "login", "ghcr.io", "-u", "muqtadir", "--password-stdin"], input="s3cret-value\n"
    )
    assert result.exit_code == 0, result.output
    assert "s3cret-value" not in result.output
    # Only its owner can read the file, and the login in it is the standard base64 form
    assert logins.stat().st_mode & 0o077 == 0
    assert stored(logins)["auths"]["ghcr.io"] == {"auth": base64.b64encode(b"muqtadir:s3cret-value").decode()}


def test_auth_status_lists_logins_past_a_broken_one(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    auth = base64.b64encode(b"muqtadir:secret").decode()
    path = tmp_path / "auth.json"
    path.write_text(json.dumps({"auths": {"quay.io": {"auth": auth}}, "credHelpers": {"ghcr.io": "slipstage-missing"}}))
    monkeypatch.setenv("REGISTRY_AUTH_FILE", str(path))
    result = runner.invoke(app, ["auth", "status"])
    assert result.exit_code == 0
    assert result.stdout == "quay.io: logged in as muqtadir\n"


def test_auth_status_fails_without_logins() -> None:
    assert isinstance(runner.invoke(app, ["auth", "status"]).exception, RegistryError)


def test_a_bad_environment_variable_is_named(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SLIPSTAGE_ENGINE", "nope")
    result = runner.invoke(app, ["check"])
    assert result.exit_code == 2
    assert "SLIPSTAGE_ENGINE" in result.stderr


def test_an_error_is_one_line(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(sys, "argv", ["slipstage", "check"])
    with pytest.raises(SystemExit) as caught:
        main()
    assert caught.value.code == 1
    error = Text.from_ansi(capsys.readouterr().err).plain
    assert error.startswith("ERROR")
    assert "Traceback" not in error


def test_the_module_runs_the_command(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    monkeypatch.setattr(sys, "argv", ["slipstage", "--version"])
    with pytest.raises(SystemExit) as caught:
        run()
    assert caught.value.code == 0
    assert capsys.readouterr().out.strip()


@pytest.fixture
def unimported(monkeypatch: pytest.MonkeyPatch) -> None:
    """The CLI as if it was never imported."""
    for name in [name for name in sys.modules if name.startswith("slipstage.cli")]:
        monkeypatch.delitem(sys.modules, name)


@pytest.mark.usefixtures("unimported")
def test_says_how_to_install_the_cli_extra(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("importlib.util.find_spec", lambda _: None)
    with pytest.raises(SystemExit, match=r"pip install 'slipstage\[cli\]'"):
        run()


@pytest.mark.usefixtures("unimported")
def test_other_import_errors_are_not_hidden(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(sys.modules, "rich.console", None)
    with pytest.raises(ModuleNotFoundError, match=r"rich\.console"):
        run()


@pytest.fixture
def terminal(monkeypatch: pytest.MonkeyPatch) -> io.StringIO:
    """What an interactive terminal shows."""
    shown = io.StringIO()
    monkeypatch.setattr(follow_cli, "console", Console(file=shown, force_terminal=True, width=80, highlight=False))
    return shown


async def test_a_failed_stage_shows_its_last_lines(terminal: io.StringIO) -> None:
    async def output() -> AsyncGenerator[str]:
        for number in range(30):
            yield f"line {number}."
        message = "failed"
        raise BuildError(message)

    with pytest.raises(BuildError):
        await follow_cli.follow("build", output())
    shown = terminal.getvalue()
    assert "line 10.\n" in shown
    assert "line 9.\n" not in shown


async def test_a_logged_stage_shows_nothing(terminal: io.StringIO) -> None:
    await follow_cli.follow("build", lines("already logged"), logged=True)
    with follow_cli.spinner("export", logged=True):
        pass
    assert terminal.getvalue() == ""
