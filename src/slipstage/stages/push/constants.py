# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Push stage constants: the artifact's type and its annotations.
"""

from typing import Final

ARTIFACT_TYPE: Final = "application/vnd.slipstage"

# The spec's annotations start with this. Slips only use its title, for oras, and its source, for GitHub
OCI: Final = "org.opencontainers.image"
# And ours with this, after slipstage.github.io
SLIPSTAGE: Final = "io.github.slipstage"
