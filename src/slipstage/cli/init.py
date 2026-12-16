# SPDX-License-Identifier: AGPL-3.0-or-later
"""
`slipstage init`: writes a slipstage.yaml to start from, with comments on what to change.
"""

from pathlib import Path
from typing import Final

from slugify import slugify

from slipstage.errors import ManifestError
from slipstage.logger import logger
from slipstage.stages.check.constants import MANIFEST_NAMES

TEMPLATE: Final = """\
name: {name}
version: 0.1
description: A bootable system built with slipstage
# logo: logo.svg  # what stores show: svg, png, jpg or webp
# license: GPL-3.0-or-later  # any SPDX expression

# keywords:  # more words for a store's search to find it by
#   - wayland

# requirements:
#   memory: 4GiB
#   storage: 25GiB

# links:
#   website: https://example.com
#   source-code: https://github.com/example/os
#   issues: https://github.com/example/os/issues
#   contact: me@example.com

from:
  distro: debian  # debian, ubuntu, fedora or archlinux
  release: lts    # lts, latest or devel; fedora has no lts
arch: amd64       # amd64 or arm64; archlinux is only amd64

# Steps run in order, and each is cached. Their names are up to you
build:
  tools:
    plugin: apt  # apt on debian and ubuntu, dnf on fedora, pacman on archlinux
    packages:
      - git

  # apps:
  #   plugin: snap  # not on archlinux
  #   packages:
  #     - firefox
  #     - hello//edge  # from another channel

  # desktop:
  #   plugin: flatpak  # from Flathub
  #   packages:
  #     - org.gtk.Gtk3theme.Adwaita-dark
"""


def init_command() -> None:
    """
    Write a commented slipstage.yaml to the current folder, named after it.
    """
    for existing in MANIFEST_NAMES:
        if Path(existing).exists():
            msg = f"there's already a {existing} here"
            raise ManifestError(msg)
    path = Path(MANIFEST_NAMES[0])
    # A slug needs no quotes in YAML
    name = slugify(Path.cwd().name, max_length=100) or "my-system"
    try:
        path.write_text(TEMPLATE.format(name=name), encoding="utf-8")
    except OSError as exc:
        msg = f"can't write {path}: {exc}"
        raise ManifestError(msg) from exc
    logger.info("wrote {}: edit it, then run `slipstage build`", path)


__all__ = ["init_command"]
