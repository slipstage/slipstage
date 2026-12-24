# SPDX-License-Identifier: AGPL-3.0-or-later

import base64
import json
from pathlib import Path
from typing import Any

import pytest
from pydantic import SecretStr, ValidationError
from pytest_subprocess import FakeProcess

from slipstage.errors import RegistryError
from slipstage.registry.login import AuthFile, Credential, find_login, registries, store

HELPER = ["docker-credential-secretservice", "get"]


def login(username: str, password: str = "secret") -> dict[str, str]:
    return {"auth": base64.b64encode(f"{username}:{password}".encode()).decode()}


@pytest.fixture
def podman_logins(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    """The first file slipstage looks in."""
    path = tmp_path / "auth.json"
    monkeypatch.setenv("REGISTRY_AUTH_FILE", str(path))
    return path


def write(path: Path, **content: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(content))


def test_a_stored_login_is_written_for_its_owner(podman_logins: Path) -> None:
    store.login(podman_logins, "ghcr.io", Credential(username="muqtadir", password=SecretStr("secret")))
    assert json.loads(podman_logins.read_text()) == {"auths": {"ghcr.io": login("muqtadir")}}
    assert podman_logins.stat().st_mode & 0o777 == 0o600


async def test_a_stored_login_is_found(podman_logins: Path) -> None:
    store.login(podman_logins, "ghcr.io", Credential(username="muqtadir", password=SecretStr("secret")))
    assert (await find_login("ghcr.io")).username == "muqtadir"


def test_docker_hub_keeps_its_legacy_key(podman_logins: Path) -> None:
    store.login(podman_logins, "docker.io", Credential(username="muqtadir", password=SecretStr("secret")))
    assert list(json.loads(podman_logins.read_text())["auths"]) == ["https://index.docker.io/v1/"]


def test_logout_removes_the_login_and_its_helper(podman_logins: Path) -> None:
    write(podman_logins, auths={"ghcr.io": login("muqtadir")}, credHelpers={"ghcr.io": "keyring"})
    assert store.logout(podman_logins, "ghcr.io")
    assert json.loads(podman_logins.read_text()) == {"auths": {}, "credHelpers": {}}
    assert not store.logout(podman_logins, "ghcr.io")


async def test_the_first_file_with_a_login_wins(podman_logins: Path) -> None:
    write(podman_logins, auths={"ghcr.io": login("podman")})
    write(Path.home() / ".docker/config.json", auths={"ghcr.io": login("docker"), "quay.io": login("docker")})
    assert (await find_login("ghcr.io")).username == "podman"
    assert (await find_login("quay.io")).username == "docker"
    assert registries() == ["ghcr.io", "quay.io"]


async def test_goes_anonymously_without_a_login() -> None:
    assert (await find_login("ghcr.io")).empty
    assert registries() == []


@pytest.mark.parametrize("content", ["{", '{"auths": {"ghcr.io": {"auth": "bad!"}}}'])
def test_reports_a_file_it_cannot_read_without_its_content(podman_logins: Path, content: str) -> None:
    podman_logins.write_text(content)
    with pytest.raises(RegistryError, match="can't read the logins") as caught:
        registries()
    assert "bad!" not in str(caught.value)


@pytest.mark.parametrize(
    ("server", "registry"),
    [("https://GHCR.IO/v2/", "ghcr.io"), ("https://index.docker.io/v1/", "docker.io"), ("quay.io", "quay.io")],
)
def test_server_names_become_registries(server: str, registry: str) -> None:
    assert AuthFile.model_validate({"auths": {server: login("muqtadir")}}).registries == [registry]


def test_a_password_may_contain_colons() -> None:
    stored = AuthFile.model_validate({"auths": {"ghcr.io": login("muqtadir", "a:b")}}).auths["ghcr.io"]
    assert stored.password is not None
    assert stored.password.get_secret_value() == "a:b"
    assert "a:b" not in repr(stored)


def test_a_login_needs_both_parts() -> None:
    assert Credential(username="muqtadir").basic() is None
    with pytest.raises(ValidationError, match="auth isn't base64"):
        AuthFile.model_validate({"auths": {"ghcr.io": {"auth": "not-base64"}}})


@pytest.mark.parametrize("key", [{"credHelpers": {"ghcr.io": "secretservice"}}, {"credsStore": "secretservice"}])
async def test_asks_the_helper(podman_logins: Path, fp: FakeProcess, key: dict[str, Any]) -> None:
    write(podman_logins, **key)
    asked = fp.register(HELPER, stdout='{"Username": "muqtadir", "Secret": "secret"}', stdin_callable=lambda _: None)
    found = await find_login("ghcr.io")
    assert found.username == "muqtadir"
    assert asked.call_count() == 1


async def test_a_registry_helper_beats_a_stored_login(podman_logins: Path, fp: FakeProcess) -> None:
    write(podman_logins, auths={"ghcr.io": login("stored")}, credHelpers={"ghcr.io": "secretservice"})
    fp.register(HELPER, stdout='{"Username": "helper", "Secret": "secret"}')
    assert (await find_login("ghcr.io")).username == "helper"


async def test_a_helper_without_the_login_is_anonymous(podman_logins: Path, fp: FakeProcess) -> None:
    write(podman_logins, credsStore="secretservice")
    fp.register(HELPER, stdout="credentials not found in native keychain", returncode=1)
    assert (await find_login("ghcr.io")).empty


@pytest.mark.parametrize(
    ("answer", "message"),
    [
        ({"returncode": 1, "stderr": "locked"}, "failed: locked"),
        ({"stdout": "not json"}, "something other than a login"),
    ],
)
async def test_reports_a_failing_helper(
    podman_logins: Path, fp: FakeProcess, answer: dict[str, Any], message: str
) -> None:
    write(podman_logins, credsStore="secretservice")
    fp.register(HELPER, **answer)
    with pytest.raises(RegistryError, match=message):
        await find_login("ghcr.io")


async def test_reports_a_missing_helper(podman_logins: Path) -> None:
    write(podman_logins, credsStore="slipstage-test-missing")
    with pytest.raises(RegistryError, match="isn't on PATH"):
        await find_login("ghcr.io")
