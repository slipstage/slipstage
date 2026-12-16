# SPDX-License-Identifier: AGPL-3.0-or-later
"""
The logo's media type, which stores need to show it.
"""

from typing import Final

import puremagic

# What stores can show
MEDIA_TYPES: Final = frozenset({"image/png", "image/jpeg", "image/webp", "image/svg+xml"})


def media_type(data: bytes) -> str:
    """
    A logo's media type, from its contents rather than its name. Raises ValueError if stores can't show it.
    """
    try:
        found = puremagic.from_string(data, mime=True)
    except (puremagic.PureError, ValueError):
        found = None
    if found not in MEDIA_TYPES:
        msg = f"it's {found or 'not a picture'}, and stores show {', '.join(sorted(MEDIA_TYPES))}"
        raise ValueError(msg)
    return found


__all__ = ["MEDIA_TYPES", "media_type"]
