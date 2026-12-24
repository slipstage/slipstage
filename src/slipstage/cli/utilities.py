# SPDX-License-Identifier: AGPL-3.0-or-later
"""
What the commands share.
"""

from importlib.metadata import version
from pathlib import Path
from typing import Any, Final

import typer

from slipstage.enums import Arch
from slipstage.manifest import Manifest
from slipstage.settings import Settings
from slipstage.stages import check


def setting(field: str, *names: str) -> Any:
    """
    An option for a setting, with the default, description and environment variable `Settings` gives it.
    """
    info = Settings.model_fields[field]
    about = info.description or ""
    envvar = f"{Settings.model_config['env_prefix']}{field.upper()}"
    return typer.Option(info.default, *names, envvar=envvar, help=f"{about[:1].upper()}{about[1:]}.")


ENGINE: Final = setting("engine", "--engine")
ARCH: Final = setting("arch", "--arch")


def print_version(show: bool) -> None:
    """
    Print the version and exit.
    """
    if show:
        typer.echo(version("slipstage"))
        raise typer.Exit


def settings_of(context: typer.Context, **options: object) -> Settings:
    """
    The root command's settings, with the command's own options.
    """
    settings: Settings = context.obj
    return settings.model_copy(update=options)


def project(arch: Arch | None = None) -> Manifest:
    """
    The checked manifest in the current folder, for `arch` instead of its own if given.
    """
    _, manifest = check.run(Path(), arch)
    return manifest


__all__ = ["ARCH", "ENGINE", "print_version", "project", "setting", "settings_of"]
