# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Writing registry logins: a containers auth.json or a Docker config.json, edited in place.

Only the entries slipstage owns are touched, so anything else the file holds, such as tokens or
credential helpers, survives unchanged.
"""

import base64
import json
from pathlib import Path
from typing import Any, cast

from slipstage.errors import RegistryError
from slipstage.registry.constants import DOCKER_HUB, DOCKER_HUB_LOGIN
from slipstage.registry.login.credential import Credential


def login(path: Path, registry: str, credential: Credential) -> None:
    """
    Store `credential` for `registry` in `path`. Raises RegistryError if the file can't be read or written.
    """
    data = _read(path)
    auths = data.setdefault("auths", {})
    if not isinstance(auths, dict):
        msg = f"can't read the logins in {path}: auths isn't an object"
        raise RegistryError(msg)
    username = credential.username or ""
    secret = credential.password.get_secret_value() if credential.password else ""
    auths[_key(registry)] = {"auth": base64.b64encode(f"{username}:{secret}".encode()).decode()}
    # A helper for the same registry is asked before the file, which would hide this login
    if isinstance(helpers := data.get("credHelpers"), dict):
        helpers.pop(registry, None)
    _write(path, data)


def logout(path: Path, registry: str) -> bool:
    """
    Remove the login for `registry` from `path`. Returns whether there was one to remove.
    """
    data = _read(path)
    removed = False
    if isinstance(auths := data.get("auths"), dict):
        removed = auths.pop(_key(registry), None) is not None
    if isinstance(helpers := data.get("credHelpers"), dict):
        removed = helpers.pop(registry, None) is not None or removed
    if removed:
        _write(path, data)
    return removed


def _key(registry: str) -> str:
    """
    The name a login is stored under: Docker Hub keeps its legacy key.
    """
    return DOCKER_HUB_LOGIN if registry == DOCKER_HUB else registry


def _read(path: Path) -> dict[str, Any]:
    """
    The file's JSON object, or an empty one if there's no file yet.
    """
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return {}
    except OSError as exc:
        msg = f"can't read {path}: {exc}"
        raise RegistryError(msg) from exc
    try:
        data = json.loads(text)
    except ValueError as exc:
        msg = f"can't read the logins in {path}: {exc}"
        raise RegistryError(msg) from exc
    if not isinstance(data, dict):
        msg = f"can't read the logins in {path}: it isn't a JSON object"
        raise RegistryError(msg)
    return cast("dict[str, Any]", data)


def _write(path: Path, data: dict[str, Any]) -> None:
    """
    Write `data` to `path`, readable by its owner only, and replace the file in one step.

    The file is created empty and owner-only before its content goes in, so a login is never briefly
    readable by anyone else. The content is moved into place with `replace`, so a failed write can't
    leave a half-written file behind.
    """
    partial = path.with_name(f".{path.name}.partial")
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        partial.touch(mode=0o600, exist_ok=True)
        partial.chmod(0o600)  # a partial left by an earlier failure may have another mode
        partial.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
        partial.replace(path)
    except OSError as exc:
        msg = f"can't write {path}: {exc}"
        raise RegistryError(msg) from exc
    finally:
        partial.unlink(missing_ok=True)


__all__ = ["login", "logout"]
