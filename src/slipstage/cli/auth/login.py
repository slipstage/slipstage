# SPDX-License-Identifier: AGPL-3.0-or-later
"""
`slipstage auth login`: stores a registry login for push to use.
"""

import sys

import typer
from pydantic import SecretStr

from slipstage.errors import RegistryError
from slipstage.registry.login import Credential, store
from slipstage.settings import Paths


def login_command(
    registry: str = typer.Argument(help="The registry, such as ghcr.io."),
    *,
    username: str | None = typer.Option(None, "--username", "-u", help="Asked for if not given."),
    password_stdin: bool = typer.Option(False, "--password-stdin", help="Read the password from stdin, as in CI."),
) -> None:
    """
    Log in to a registry, which push then uses.
    """
    credential = Credential(
        username=username or typer.prompt("Username"), password=SecretStr(_password(password_stdin))
    )
    store.login(Paths().login_file, registry, credential)
    typer.echo(f"logged in to {registry}")


def _password(stdin: bool) -> str:
    """
    The password, from stdin or asked for without echo. Raises RegistryError if stdin is empty.
    """
    if not stdin:
        return typer.prompt("Password", hide_input=True)
    password = sys.stdin.readline().rstrip("\n")
    if not password:
        msg = "--password-stdin wants the password on stdin"
        raise RegistryError(msg)
    return password


__all__ = ["login_command"]
