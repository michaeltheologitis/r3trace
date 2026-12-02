"""The Windows app's updates, by WinSparkle (https://winsparkle.org), which
.github/workflows/windows-app.yml puts beside R3Trace.exe as ``DLL``.

``start`` gives it the app's name and version, the feed, ``FEED``, and the key that
signs updates, ``PUBLIC_KEY``, starts it, and adds ``CHECK_FOR_UPDATES`` to the Help
menu. On the app's second launch WinSparkle asks once whether to check for updates
automatically; if the user agrees, it checks once a day while the app runs. A newer
release shows its notes and an install button; WinSparkle then downloads the release's
.msi, checks its signature against the key, runs it with the arguments the feed gives
(.github/windows/appcast.py), and asks the app to quit, which it does as when its
window closes (:mod:`r3trace.app.window`), so that the .msi can replace it. The .msi
does not wait for the app, so one that has not quit ``STUCK_SECONDS`` after it was
asked ends its own process. WinSparkle keeps its settings in the registry, under
``HKCU\\Software\\<author>\\R3Trace\\WinSparkle``. The app ends its own process, so
WinSparkle's cleanup is never called: its threads end with the process. An app without
a WinSparkle that takes the key, as a local ``briefcase build`` is, runs without
updates, and its log says why.
"""

from __future__ import annotations

import ctypes
import os
import threading

import toga

from r3trace import __version__
from r3trace.app.server import QUIT_SECONDS
from r3trace.app.updates import (
    CHECK_FOR_UPDATES,
    NO_UPDATES,
    add_check_for_updates,
)
from r3trace.logging_setup import get_logger

# By its name alone: Windows then loads it from the folder of the app's .exe, or from
# System32, and never from the working directory.
DLL = "WinSparkle.dll"
# On the latest release, beside the Mac app's appcast.xml: .github/windows/appcast.py
# writes it.
FEED = (
    "https://github.com/michaeltheologitis/r3trace/releases/latest/download/"
    "appcast-windows.xml"
)
# The Mac app's SUPublicEDKey (pyproject.toml): one key signs both apps' updates.
PUBLIC_KEY = "Y0OgZCH+tOMwSpNxMk+mbWL9//i+DHpsvDREzuwaHUU="
# After WinSparkle's request, how long an app that can't quit is left before its
# process ends: longer than a quit takes, QUIT_SECONDS at most, and well under the
# 12 seconds an update's .msi took, in a trial, to reach the app's files.
STUCK_SECONDS = QUIT_SECONDS + 3

logger = get_logger("app")

# WinSparkle keeps only a pointer to each, and ctypes frees a callback nothing holds.
_callbacks: list[object] = []


def start(app: toga.App) -> None:
    """Start WinSparkle for ``app``, which must have an author, as the Windows app has
    (:mod:`r3trace.app.window`), and add ``CHECK_FOR_UPDATES`` to its Help menu, right
    after About. Call it on the thread of the app's loop, once the app's window is
    shown: WinSparkle centres its own windows on it."""
    try:
        sparkle = ctypes.CDLL(DLL)
    except OSError as error:
        logger.warning("%s didn't load (%s): %s.", DLL, error, NO_UPDATES)
        return
    # The app's details are C's wide strings, and the feed and the key its char ones.
    sparkle.win_sparkle_set_app_details(app.author, app.formal_name, __version__)
    sparkle.win_sparkle_set_appcast_url(FEED.encode())
    if not sparkle.win_sparkle_set_eddsa_public_key(PUBLIC_KEY.encode()):
        logger.warning("%s takes no key %s: %s.", DLL, PUBLIC_KEY, NO_UPDATES)
        return

    def quit_for_the_update() -> None:
        # In case the app's loop is stuck: in a trial the .msi, which does not wait,
        # couldn't replace a running app's python314.zip, and the app no longer started.
        ending = threading.Timer(STUCK_SECONDS, os._exit, [0])
        ending.daemon = True
        ending.start()
        # WinSparkle asks on a thread of its own, once it has started the update's
        # .msi: the app quits on its loop's thread, as when its window closes.
        app.loop.call_soon_threadsafe(app.request_exit)

    quit_callback = ctypes.CFUNCTYPE(None)(quit_for_the_update)
    _callbacks.append(quit_callback)
    sparkle.win_sparkle_set_shutdown_request_callback(quit_callback)
    add_check_for_updates(app, sparkle.win_sparkle_check_update_with_ui)
    sparkle.win_sparkle_init()
    logger.info(
        "WinSparkle's updater started: %s is in the Help menu.", CHECK_FOR_UPDATES
    )
