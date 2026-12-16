# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Registry constants.
"""

import re
from typing import Final

# Docker Hub's API host, and the key its logins are stored under
DOCKER_HUB: Final = "docker.io"
DOCKER_HUB_API: Final = "registry-1.docker.io"
DOCKER_HUB_LOGIN: Final = "https://index.docker.io/v1/"

# A registry's host, with a port if it needs one
REGISTRY_PATTERN: Final = r"^[a-z0-9]+([.-][a-z0-9]+)*(:[0-9]{1,5})?$"

# The distribution spec's grammar for repository names, tags and digests
NAME_PATTERN: Final = r"^[a-z0-9]+(?:(?:\.|_|__|-+)[a-z0-9]+)*(?:/[a-z0-9]+(?:(?:\.|_|__|-+)[a-z0-9]+)*)*$"
TAG_PATTERN: Final = r"^[A-Za-z0-9_][A-Za-z0-9._-]{0,127}$"
DIGEST_PATTERN: Final = r"^sha256:[a-f0-9]{64}$"
REFERENCE_PATTERN: Final = f"{TAG_PATTERN}|{DIGEST_PATTERN}"

MANIFEST_MEDIA_TYPE: Final = "application/vnd.oci.image.manifest.v1+json"
INDEX_MEDIA_TYPE: Final = "application/vnd.oci.image.index.v1+json"
CONFIG_MEDIA_TYPE: Final = "application/vnd.oci.image.config.v1+json"

# Seconds to wait before each retry
RETRY_DELAYS: Final = (1, 5, 15)

# A challenge's key="value" parameter
CHALLENGE_PARAM: Final = re.compile(r'(\w+)="([^"]*)"')
