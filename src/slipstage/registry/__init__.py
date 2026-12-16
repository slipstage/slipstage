# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Pushing the disk to an OCI registry.
"""

from slipstage.registry.client import Client
from slipstage.registry.constants import CONFIG_MEDIA_TYPE
from slipstage.registry.content import Descriptor, Digest, Index, Manifest, Platform
from slipstage.registry.reference import Reference, Repository, Tag

__all__ = [
    "CONFIG_MEDIA_TYPE",
    "Client",
    "Descriptor",
    "Digest",
    "Index",
    "Manifest",
    "Platform",
    "Reference",
    "Repository",
    "Tag",
]
