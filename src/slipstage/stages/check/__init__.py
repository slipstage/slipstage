# SPDX-License-Identifier: AGPL-3.0-or-later
"""
The check stage. Finds and validates the manifest, then applies every plugin's rules. Needs no engine.
"""

from pathlib import Path

from slipstage.enums import Arch
from slipstage.errors import InvalidManifestError, ManifestError, Problem
from slipstage.logger import logger
from slipstage.manifest import Manifest
from slipstage.manifest.logo import media_type
from slipstage.plugins import in_use
from slipstage.stages.check.constants import MANIFEST_NAMES


def find_manifest(directory: Path) -> Path:
    """
    Return the slipstage.yaml or slipstage.yml in `directory`. Raises ManifestError if there is neither or both.
    """
    found = [path for name in MANIFEST_NAMES if (path := directory / name).is_file()]
    if not found:
        msg = f"no {' or '.join(MANIFEST_NAMES)} in {directory.resolve()}"
        raise ManifestError(msg)
    if len(found) > 1:
        msg = f"both {' and '.join(MANIFEST_NAMES)} in {directory.resolve()}: keep one"
        raise ManifestError(msg)
    return found[0]


def load(path: Path, arch: Arch | None = None) -> Manifest:
    """
    Read and validate a manifest file, for `arch` instead of its own if given.
    """
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        msg = f"can't read {path}: {exc}"
        raise ManifestError(msg) from exc
    try:
        return Manifest.from_yaml(text, arch)
    except InvalidManifestError as exc:
        raise InvalidManifestError(exc.problems, source=path) from exc


def check(manifest: Manifest, source: Path) -> None:
    """
    Apply every plugin's rules to a manifest.
    """
    problems = [problem for plugin, steps in in_use(manifest) for problem in plugin.check(manifest, steps)]
    problems += _logo(manifest, source)
    if problems:
        raise InvalidManifestError(problems, source=source)


def _logo(manifest: Manifest, source: Path) -> list[Problem]:
    """
    The logo's problems, if there's one: it's missing, or it isn't a picture stores show.
    """
    if not manifest.logo:
        return []
    try:
        media_type((source.parent / manifest.logo).read_bytes())
    except OSError:
        return [Problem(loc=("logo",), message=f"can't read {manifest.logo} next to {source.name}")]
    except ValueError as exc:
        return [Problem(loc=("logo",), message=str(exc))]
    return []


def run(directory: Path, arch: Arch | None = None) -> tuple[Path, Manifest]:
    """
    Run the check stage on a project directory. Returns the manifest's path and the checked manifest.
    """
    path = find_manifest(directory)
    logger.debug("reading {}", path)
    manifest = load(path, arch)
    check(manifest, source=path)
    logger.info("{} is valid", path.name)
    return path, manifest
