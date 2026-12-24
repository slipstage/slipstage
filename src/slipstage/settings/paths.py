# SPDX-License-Identifier: AGPL-3.0-or-later
"""
The files slipstage reads and writes outside the project, found the way podman and docker find theirs.
"""

from pathlib import Path

from platformdirs import user_log_path
from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Paths(BaseSettings):
    """
    Where logins and logs are kept. The fields are podman's and docker's own environment variables.
    """

    model_config = SettingsConfigDict(frozen=True)

    registry_auth_file: Path | None = None
    xdg_runtime_dir: Path | None = None
    docker_config: Path = Field(default_factory=lambda: Path.home() / ".docker")

    @property
    def login_file(self) -> Path:
        """
        Where `slipstage auth login` writes: the file `REGISTRY_AUTH_FILE` names, or Docker's config.
        """
        return self.registry_auth_file or self.docker_config / "config.json"

    @property
    def auth_files(self) -> list[Path]:
        """
        The files with registry logins, in podman's order, then Docker's.
        """
        files = [self.registry_auth_file] if self.registry_auth_file else []
        if self.xdg_runtime_dir:
            files.append(self.xdg_runtime_dir / "containers" / "auth.json")
        return [*files, Path.home() / ".config" / "containers" / "auth.json", self.docker_config / "config.json"]

    @property
    def log_dir(self) -> Path:
        """
        Where each run's log file goes, in a directory per manifest.
        """
        return user_log_path("slipstage", appauthor=False)


__all__ = ["Paths"]
