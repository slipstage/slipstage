# SPDX-License-Identifier: AGPL-3.0-or-later
"""
`slipstage auth logout`: removes the login push would use.
"""

import typer

from slipstage.errors import RegistryError
from slipstage.registry.login import store
from slipstage.settings import Paths


def logout_command(registry: str = typer.Argument(help="The registry, such as ghcr.io.")) -> None:
    """
    Log out of a registry.
    """
    if not store.logout(Paths().login_file, registry):
        msg = f"not logged in to {registry}"
        raise RegistryError(msg)
    typer.echo(f"logged out of {registry}")


__all__ = ["logout_command"]
