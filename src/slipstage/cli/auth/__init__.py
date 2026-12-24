# SPDX-License-Identifier: AGPL-3.0-or-later
"""
`slipstage auth`: registry logins, kept in an auth file that push reads.
"""

import typer

from slipstage.cli.auth.login import login_command
from slipstage.cli.auth.logout import logout_command
from slipstage.cli.auth.status import status_command

app = typer.Typer(no_args_is_help=True, help="Log in and out of registries.")
app.command(name="login")(login_command)
app.command(name="logout")(logout_command)
app.command(name="status")(status_command)

__all__ = ["app"]
