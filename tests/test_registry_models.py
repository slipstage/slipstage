# SPDX-License-Identifier: AGPL-3.0-or-later

import hashlib
from http import HTTPStatus

import pytest
from aiohttp import ClientSession, web
from pydantic import SecretStr, ValidationError
from pytest_aiohttp import AiohttpServer
from yarl import URL

from slipstage.errors import RegistryError
from slipstage.errors.registry import RegistryUnavailableError
from slipstage.registry import auth
from slipstage.registry.auth import authorize, check_realm, fetch_token, parse_challenge
from slipstage.registry.content import Descriptor, Manifest
from slipstage.registry.login import Credential
from slipstage.registry.reference import Repository


def test_repository_parsing_normalizes_registry_and_docker_hub() -> None:
    repository = Repository.model_validate("GHCR.IO/example/images")
    assert str(repository) == "ghcr.io/example/images"
    assert str(repository.origin()) == "https://ghcr.io"
    hub = Repository.model_validate("docker.io/library/alpine")
    assert str(hub.origin()) == "https://registry-1.docker.io"
    with pytest.raises(ValidationError, match="has no registry"):
        Repository.model_validate("owner/images")


def test_descriptor_hashes_bytes_and_manifest_uses_oci_aliases() -> None:
    data = b"layer"
    descriptor = Descriptor.of(data, "application/octet-stream")
    assert descriptor.digest == f"sha256:{hashlib.sha256(data).hexdigest()}"
    assert descriptor.size == len(data)
    artifact = Manifest(artifact_type="application/vnd.slipstage", config=descriptor, layers=[descriptor])
    body = artifact.body()
    assert b'"mediaType"' in body and b'"artifactType"' in body
    assert b'"digest"' in body
    assert b"annotations" not in body


def test_challenge_parser_and_realm_validation() -> None:
    assert parse_challenge('BEARER realm="https://auth.example/token",service="registry",scope="repo:read"') == (
        "bearer",
        {"realm": "https://auth.example/token", "service": "registry", "scope": "repo:read"},
    )
    check_realm(URL("https://auth.example/token"))
    with pytest.raises(RegistryError, match="isn't https"):
        check_realm(URL("http://auth.example/token"))
    with pytest.raises(RegistryError, match="isn't a URL"):
        check_realm(URL("file:///token"))


CREDENTIAL = Credential(username="alice", password=SecretStr("secret"))
ORIGIN = URL("https://registry.example")


async def test_authorize_answers_a_basic_challenge() -> None:
    async with ClientSession() as http:
        assert await authorize(http, CREDENTIAL, ORIGIN, "Basic realm", "repo:push") == "Basic YWxpY2U6c2VjcmV0"


@pytest.mark.parametrize(
    ("credential", "header", "message"),
    [
        (Credential(), "Basic", "no login was found"),
        (CREDENTIAL, "Digest realm=x", "isn't Basic or a Bearer"),
        (CREDENTIAL, 'Bearer realm="http://auth.example/token"', "isn't https"),
    ],
)
async def test_authorize_refuses(credential: Credential, header: str, message: str) -> None:
    async with ClientSession() as http:
        with pytest.raises(RegistryError, match=message):
            await authorize(http, credential, ORIGIN, header, "repo:push")


async def test_authorize_fetches_a_bearer_token(aiohttp_server: AiohttpServer, monkeypatch: pytest.MonkeyPatch) -> None:
    async def token(request: web.Request) -> web.Response:
        assert request.headers["Authorization"] == "Basic YWxpY2U6c2VjcmV0"
        assert request.query.getall("scope") == ["repo:pull", "repo:push"]
        assert request.query["service"] == "registry"
        return web.json_response({"token": "granted"})

    app = web.Application()
    app.router.add_get("/token", token)
    realm = (await aiohttp_server(app)).make_url("/token")
    # The fake token service has no certificate
    monkeypatch.setattr(auth, "check_realm", lambda _: None)
    header = f'Bearer realm="{realm}",service="registry",scope="repo:pull"'
    async with ClientSession() as http:
        assert await authorize(http, CREDENTIAL, ORIGIN, header, "repo:push") == "Bearer granted"


@pytest.mark.parametrize(
    ("status", "body", "message"),
    [
        (200, "{}", "without a token"),
        (200, "not json", "something other than a token"),
        (401, "denied", "401 denied"),
        (302, "", "302"),
    ],
)
async def test_fetch_token_reports_bad_answers(
    aiohttp_server: AiohttpServer, status: int, body: str, message: str
) -> None:
    async def answer(_: web.Request) -> web.Response:
        return web.Response(status=status, text=body, headers={"Location": "/elsewhere"})

    app = web.Application()
    app.router.add_get("/token", answer)
    realm = (await aiohttp_server(app)).make_url("/token")
    async with ClientSession() as http:
        with pytest.raises(RegistryError, match=message):
            await fetch_token(http, realm, None, [], Credential())


async def test_fetch_token_accepts_an_access_token(aiohttp_server: AiohttpServer) -> None:
    async def answer(_: web.Request) -> web.Response:
        return web.json_response({"access_token": "granted"})

    app = web.Application()
    app.router.add_get("/token", answer)
    realm = (await aiohttp_server(app)).make_url("/token")
    async with ClientSession() as http:
        assert (await fetch_token(http, realm, None, [], Credential())).get_secret_value() == "granted"


def test_registry_errors_classify_temporary_responses_and_decode_spec_errors() -> None:
    rejected = RegistryError.refused("GET https://registry.example/v2", HTTPStatus.NOT_FOUND, b"")
    assert type(rejected) is RegistryError
    assert "404 Not Found" in str(rejected)
    unavailable = RegistryError.refused(
        "PUT https://registry.example/v2",
        HTTPStatus.TOO_MANY_REQUESTS,
        b'{"errors":[{"code":"TOOMANY","message":"slow"}]}',
    )
    assert isinstance(unavailable, RegistryUnavailableError)
    assert "TOOMANY: slow" in str(unavailable)
    fallback = RegistryError.refused("GET /", HTTPStatus.BAD_REQUEST, b"x" * 400)
    assert len(str(fallback)) < 350
