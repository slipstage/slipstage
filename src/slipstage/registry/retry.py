# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Trying again when a registry or the connection to it fails for a moment.
"""

import asyncio
from collections.abc import Awaitable, Callable
from functools import wraps

from aiohttp import ClientError

from slipstage.errors import RegistryUnavailableError
from slipstage.logger import logger
from slipstage.registry.constants import RETRY_DELAYS


def retried[**P, T](call: Callable[P, Awaitable[T]]) -> Callable[P, Awaitable[T]]:
    """
    Run `call` again after each of `RETRY_DELAYS`, unless its error is permanent.
    """

    @wraps(call)
    async def wrapper(*args: P.args, **kwargs: P.kwargs) -> T:
        for delay in RETRY_DELAYS:
            try:
                return await call(*args, **kwargs)
            except (ClientError, RegistryUnavailableError) as error:
                logger.warning("{}; trying again in {}s", error, delay)
                await asyncio.sleep(delay)
        return await call(*args, **kwargs)

    return wrapper


__all__ = ["retried"]
