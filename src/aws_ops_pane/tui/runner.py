"""Run the app and leave promptly, even in the middle of a load (RES-06)."""

import asyncio
import logging
import os
import sys
import threading
import warnings
from typing import Any

from aws_ops_pane.tui.app import OpsPaneApp

_GRACE_SECONDS = 0.3
"""How long threads get to finish by themselves after the screen has closed."""


async def _run(app: OpsPaneApp, options: dict[str, Any]) -> int:
    await app.run_async(**options)
    code = app.return_code or 0
    loop = asyncio.get_running_loop()
    assert isinstance(loop, asyncio.BaseEventLoop)  # the timeout is not in the abstract class
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", RuntimeWarning)  # "did not finish joining its threads"
        await loop.shutdown_default_executor(timeout=_GRACE_SECONDS)
    main = threading.main_thread()
    if any(thread is not main and not thread.daemon for thread in threading.enumerate()):
        # A thread blocked in an API call cannot be interrupted, and the interpreter would
        # wait for it. The terminal is restored and these threads only read, so just leave.
        logging.shutdown()
        sys.stdout.flush()
        sys.stderr.flush()
        os._exit(code)
    return code


def run(app: OpsPaneApp, **options: Any) -> int:
    """Run ``app`` until it exits. ``options`` go to ``App.run_async``."""
    return asyncio.run(_run(app, options))
