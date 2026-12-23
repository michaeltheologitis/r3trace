"""The app's page in a window of its own: the Mac app and the Windows app, which
Briefcase starts as ``python -m r3trace``.

It serves the app as ``r3trace app`` does, with a new token, but on ``PORT`` at every
launch, so that the page keeps its settings, which it stores by its origin, port and
all; when ``PORT`` can't be had, as when another program has it, on a free port, which
the log then names. The window opens on the port its server holds, so such a program
can't pose as R3Trace's server: it costs that launch the settings stored on ``PORT``.
Its keys are under its own service in the Keychain, or Windows' Credential Manager,
``MAC_APP_KEY_SERVICE``, and it shows the page in a Toga window of ``WINDOW_SIZE``.
Closing the window, Quit in the app's menu or in the Dock, or logging out hides it,
unless it is minimized or in full screen, which Toga won't hide, then stops the
server as ``serve``'s stop does, for up to ``QUIT_SECONDS``, and ends the process: a
model call still in flight is cut off, and its run folder left without
``run_failed``. If Toga can't start the app, the server stops before the error goes
on. A tab is saved through a Save dialog on the window: the Mac's web view has no
downloads, and the Windows app saves as the Mac app does. Toga is the apps' own:
neither r3trace nor its ``app`` extra installs it.

On the Mac the window's title bar is hidden, all but its traffic lights, which sit in
the page's top row (``hide_title_bar``), and the app updates itself through Sparkle
(:mod:`r3trace.app.updates`), opening without updates whatever stops them.

On Windows (``WINDOWS``) the window keeps its title bar. On a screen too small for
it, it opens maximized (``fit_screen``), and once it is shown the app starts its
updates, through WinSparkle (:mod:`r3trace.app.winsparkle`), running without them
whatever stops them (``once_shown``). A second launch, which Windows makes where
macOS shows the first, ends at once (``open_already``), having restored the first's
window, if minimized, and brought it to the front (``bring_to_front``); while a first
is quitting, its window hidden, such a launch shows nothing. Toga's web view,
WebView2, has DevTools, the status bar and a browser's own keys turned off, and keeps
its right-click menu, as the Mac's does (``without_browser_controls``). Closing the
window, logging off, or WinSparkle's request to quit for an update ends the app as
quitting does on the Mac, without WinForms' own teardown.
"""

# No `from __future__ import annotations`: rubicon needs hitTest_'s real annotations.
import asyncio
import json
import ntpath
import os
import sys
import threading
from concurrent.futures import CancelledError, Future
from contextlib import suppress
from functools import cache, partial
from pathlib import Path
from typing import Any, NoReturn, cast

import toga
from toga.constants import WindowState

from r3trace.app import updates, winsparkle
from r3trace.app.server import MAC_APP_KEY_SERVICE, QUIT_SECONDS, SAVE_DIALOG, serve
from r3trace.logging_setup import configure_logging, get_logger

# Toga's names for the app, which it would otherwise read from whichever "r3trace"
# distribution comes first on the path, Briefcase's or pip's: the distribution, the
# name the app shows, and, as its id, its bundle id, MAC_APP_KEY_SERVICE.
APP_NAME = "r3trace"
FORMAL_NAME = "R3Trace"
WINDOWS = sys.platform == "win32"
# Where Windows keeps the app's files, WebView2's profile with the page's settings among
# them: %LOCALAPPDATA%\<AUTHOR>\R3Trace. Toga would read it from whichever "r3trace"
# distribution comes first, and pip's has none; a new one would lose the settings.
AUTHOR = "Michael Theologitis"
# A name the running app holds, in the user's session, so that a second launch finds it.
INSTANCE_MUTEX = "Local\\io.github.michaeltheologitis.r3trace"
# Windows' ERROR_ALREADY_EXISTS, SW_RESTORE and PROCESS_QUERY_LIMITED_INFORMATION.
ALREADY_EXISTS = 183
RESTORE = 9
QUERY_LIMITED_INFORMATION = 0x1000
# Windows' longest path with its closing NUL, in characters.
LONGEST_PATH = 32768
WINDOW_SIZE = (1280, 820)
# About what Windows takes of a screen's height besides a window's size, in CSS pixels:
# its title bar and frame, some 40, and the taskbar, 48.
TITLE_BAR_AND_TASKBAR = 90
# Below macOS's ephemeral ports, 49152 and up; a new one would lose the page's settings.
PORT = 47313
SAVE_DIALOG_TITLE = "Save this tab"
TITLE_BAR_HIDDEN = "titlebar=hidden"
# The default title bar's height on macOS 11 and later, until its buttons are read.
TITLE_BAR_HEIGHT = 28
# AppKit's NSWindowCloseButton, NSWindowMiniaturizeButton and NSWindowZoomButton.
CLOSE_BUTTON = 0
MINIATURIZE_BUTTON = 1
ZOOM_BUTTON = 2
# Between the zoom button and the page's brand.
TRAFFIC_LIGHTS_GAP = 12
# AppKit's NSWindowStyleMaskFullSizeContentView and NSWindowTitleHidden.
FULL_SIZE_CONTENT_VIEW = 1 << 15
TITLE_HIDDEN = 1
# AppKit's NSViewWidthSizable and NSViewMaxYMargin: in a flipped view, the top's width.
WIDTH_SIZABLE = 1 << 1
MAX_Y_MARGIN = 1 << 5
DOUBLE_CLICK = 2
# The user's choice of what double-clicking a title bar does, and two that don't zoom.
DOUBLE_CLICK_ACTION = "AppleActionOnDoubleClick"
MINIMIZE = "Minimize"
NO_ACTION = "None"
FULL_SCREEN = "full-screen"
# JSON either way: null from a page that isn't R3Trace's, as about:blank before it.
CONTROLS_QUERY = (
    "typeof r3traceTitleBarControls === 'function' ? r3traceTitleBarControls() : 'null'"
)
BROWSER_CONTROLS_STAY = (
    "The web view keeps its browser's controls: turning them off failed."
)

logger = get_logger("app")


class SaveDialogs:
    """The server's threads wait for dialogs on Toga's loop. Quitting must cancel
    every pending wait, including one just being scheduled."""

    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.closing = False
        self.open_dialogs: set[Future[Path | None]] = set()

    def choose_save_path(self, name: str) -> Path | None:
        with self.lock:
            if self.closing:
                return None
            # Toga types both as maybe missing: both are there once the page can save.
            app = cast("toga.App", toga.App.app)
            window = cast("toga.Window", app.main_window)
            dialog = asyncio.run_coroutine_threadsafe(
                _save_dialog(window, name), app.loop
            )
            self.open_dialogs.add(dialog)
        try:
            return dialog.result()
        except CancelledError:
            return None
        finally:
            with self.lock:
                self.open_dialogs.discard(dialog)

    def close(self) -> None:
        with self.lock:
            self.closing = True
            pending = list(self.open_dialogs)
        for dialog in pending:
            dialog.cancel()


async def _save_dialog(window: toga.Window, name: str) -> Path | None:
    # Made here, on the thread of the app's loop: the Mac's main thread, where AppKit
    # makes its panels, and on Windows the thread Toga starts for WinForms.
    return await window.dialog(toga.SaveFileDialog(SAVE_DIALOG_TITLE, name))


def hide_title_bar(window: toga.Window, webview: toga.WebView) -> None:
    """Hide ``window``'s title bar, the bar itself last, and let the page's top row drag
    the window but where the page says it has a control."""
    from rubicon.objc import NSMakeRect  # pyright: ignore[reportMissingImports]

    native = window._impl.native
    band = _drag_band().alloc().init()
    # Before AppKit can hit-test it: rubicon's getter raises on a property never set.
    band.controls = None
    band.autoresizingMask = WIDTH_SIZABLE | MAX_Y_MARGIN
    height = TITLE_BAR_HEIGHT

    async def refresh(widget: object, **kwargs: Any) -> None:
        nonlocal height
        full = window.state == WindowState.FULLSCREEN
        lights = None if full else _traffic_lights(native)
        if lights is not None:
            centre, inset = lights
            height = 2 * centre
            webview.evaluate_javascript(_root_properties(centre, inset))
        band.frame = NSMakeRect(0, 0, native.contentView.frame.size.width, height)
        # Once Toga has put the web view in the window: over it.
        if band.superview is None:
            native.contentView.addSubview(band)
        webview.evaluate_javascript(
            "document.documentElement.classList.toggle("
            f"{json.dumps(FULL_SCREEN)}, {json.dumps(full)})"
        )
        rects = json.loads(await webview.evaluate_javascript(CONTROLS_QUERY))
        band.controls = None if rects is None else [tuple(map(float, r)) for r in rects]

    window.on_resize = refresh
    # Toga runs a coroutine handler as a task, which its type leaves out.
    webview.on_webview_load = refresh  # pyright: ignore[reportAttributeAccessIssue]
    native.titlebarAppearsTransparent = True
    native.titleVisibility = TITLE_HIDDEN
    native.styleMask |= FULL_SIZE_CONTENT_VIEW


@cache
def _drag_band() -> Any:
    """The class of the view over the top row, made once: Objective-C keeps classes
    by name."""
    from rubicon.objc import (  # pyright: ignore[reportMissingImports]
        NSPoint,
        ObjCClass,
        ObjCInstance,
        objc_method,
        objc_property,
    )

    class R3TraceDragBand(ObjCClass("NSView")):
        controls = objc_property(object)

        @objc_method
        def acceptsFirstMouse_(self, event) -> bool:
            return True

        @objc_method
        def hitTest_(self, point: NSPoint) -> ObjCInstance:
            return self if _drags(self, point) else None

        @objc_method
        def mouseDown_(self, event) -> None:
            _press(self.window, event)

    return R3TraceDragBand


def _traffic_lights(native: Any) -> tuple[float, float] | None:
    """The NSWindow ``native``'s traffic lights' centre line and the inset past them,
    in its content view's top-left points, or None where AppKit gives no buttons."""
    content = native.contentView
    kinds = (CLOSE_BUTTON, MINIATURIZE_BUTTON, ZOOM_BUTTON)
    buttons = [native.standardWindowButton(kind) for kind in kinds]
    if any(button is None for button in buttons):
        return None
    frames = [content.convertRect(button.bounds, fromView=button) for button in buttons]
    zoom = frames[-1]
    right = max(frame.origin.x + frame.size.width for frame in frames)
    return zoom.origin.y + zoom.size.height / 2, right + TRAFFIC_LIGHTS_GAP


def _root_properties(centre: float, inset: float) -> str:
    """The script that hands the page the traffic lights' ``centre`` and ``inset``."""
    values = {"--titlebar-center": centre, "--titlebar-inset": inset}
    return ";".join(
        "document.documentElement.style.setProperty("
        f"{json.dumps(name)}, {json.dumps(f'{px}px')})"
        for name, px in values.items()
    )


def _drags(band: Any, point: Any) -> bool:
    """Whether a press at ``point`` drags the window by the view ``band``; log, never
    raise into AppKit: for a hitTest: that raises, ctypes returns whatever its result
    slot held, and AppKit retains that as a view."""
    try:
        return _in_drag_area(band.controls, band.frame.size.height, point)
    except Exception:
        logger.exception("The window couldn't hit-test its top row.")
        return False


def _in_drag_area(
    controls: list[tuple[float, ...]] | None, height: float, point: Any
) -> bool:
    """Whether the page's ``point`` is on its top row, ``height`` tall, off its
    ``controls``' rects; with none known yet, nowhere is."""
    if controls is None or not 0 <= point.y < height:
        return False
    return not any(
        left <= point.x < right and top <= point.y < bottom
        for left, top, right, bottom in controls
    )


def _press(native: Any, event: Any) -> None:
    """Drag the NSWindow ``native`` from the press ``event``, or on a double click do
    what the user's title bar does; log, never raise into AppKit."""
    from rubicon.objc import ObjCClass  # pyright: ignore[reportMissingImports]

    try:
        if event.clickCount != DOUBLE_CLICK:
            native.performWindowDragWithEvent(event)
            return
        defaults = ObjCClass("NSUserDefaults").standardUserDefaults
        _double_click(native, defaults.stringForKey(DOUBLE_CLICK_ACTION))
    except Exception:
        logger.exception("The window couldn't take a press on its top row.")


def _double_click(native: Any, action: Any) -> None:
    chosen = "" if action is None else str(action)
    if chosen == MINIMIZE:
        native.performMiniaturize(None)
    elif chosen != NO_ACTION:
        native.performZoom(None)


def open_already() -> bool:
    """Whether another copy of the app is open, on Windows, which starts a second copy
    of an app where macOS shows the first: the first to ask takes ``INSTANCE_MUTEX``,
    and holds it until it ends. Raises OSError if the mutex can't be created."""
    if sys.platform != "win32":
        return False
    import ctypes
    from ctypes import wintypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateMutexW.restype = wintypes.HANDLE
    # Held until the process ends, never closed.
    if not kernel32.CreateMutexW(None, False, INSTANCE_MUTEX):
        raise OSError("Windows couldn't create the instance mutex")
    return ctypes.get_last_error() == ALREADY_EXISTS


def bring_to_front() -> bool:
    """Bring the window of the copy of the app that is open already to the front, on
    Windows, restoring it if it is minimized; whether it has one. Its window is titled
    with the app's name, is this program's, and is not hidden, minimized or not:
    another program's of that title, as File Explorer's on a folder named so, is left
    alone, and so is one the app has hidden to quit."""
    if sys.platform != "win32":
        return False
    import ctypes
    from ctypes import wintypes

    user32 = ctypes.WinDLL("user32")
    user32.FindWindowExW.restype = wintypes.HWND
    own = _program(os.getpid())
    shown = wintypes.HWND()
    while True:
        # The next top-level window of that title, front to back.
        shown = wintypes.HWND(user32.FindWindowExW(None, shown, None, FORMAL_NAME))
        if not shown:
            return False
        owner = wintypes.DWORD()
        user32.GetWindowThreadProcessId(shown, ctypes.byref(owner))
        if user32.IsWindowVisible(shown) and own and _program(owner.value) == own:
            break
    if user32.IsIconic(shown):
        user32.ShowWindow(shown, RESTORE)
    user32.SetForegroundWindow(shown)
    return True


def _program(process_id: int) -> str | None:
    """The path of the program the Windows process ``process_id`` runs, its case
    folded, since Windows reads a path the same in any case, or None for a process
    Windows won't open to ask, as one that has ended."""
    if sys.platform != "win32":
        return None
    import ctypes
    from ctypes import wintypes

    kernel32 = ctypes.WinDLL("kernel32")
    kernel32.OpenProcess.restype = wintypes.HANDLE
    process = wintypes.HANDLE(
        kernel32.OpenProcess(QUERY_LIMITED_INFORMATION, False, process_id)
    )
    if not process:
        return None
    path = ctypes.create_unicode_buffer(LONGEST_PATH)
    length = wintypes.DWORD(LONGEST_PATH)
    named = kernel32.QueryFullProcessImageNameW(process, 0, path, ctypes.byref(length))
    kernel32.CloseHandle(process)
    # ntpath by name, which os.path is on Windows: its rule where Windows is faked too.
    return ntpath.normcase(path.value) if named else None


def fit_screen(app: toga.App, **kwargs: Any) -> None:
    """Maximize ``app``'s windows where the main screen is too small for one of
    ``WINDOW_SIZE`` under its title bar and over the taskbar, as a laptop's of 1366 by
    768 is: there the window's bottom, where the question box is, would be under the
    taskbar. The Windows app runs this once its window is shown: Toga sets no state on
    a hidden one."""
    screen = app.screens[0].size
    width, height = WINDOW_SIZE
    if screen.width >= width and screen.height >= height + TITLE_BAR_AND_TASKBAR:
        return
    for window in app.windows:
        window.state = WindowState.MAXIMIZED


def once_shown(app: toga.App, **kwargs: Any) -> None:
    """Fit ``app``'s window to its screen (``fit_screen``), then start the app's
    updates, on Windows, where Toga runs this once the window is shown: WinSparkle
    centres its own windows on it. The app runs on whatever stops the updates."""
    fit_screen(app)
    try:
        winsparkle.start(app)
    except Exception:
        logger.exception("WinSparkle's updater failed: %s.", updates.NO_UPDATES)


def hide_windows(app: toga.App) -> None:
    """Hide ``app``'s windows, but one that is minimized or in full screen, which Toga
    refuses to hide and which stays as it is."""
    for window in app.windows:
        with suppress(ValueError):
            window.hide()


def without_browser_controls(webview: toga.WebView) -> None:
    """Turn off what Toga leaves on in ``webview``'s WebView2, on Windows: DevTools,
    the status bar, and the keys of a browser's own, such as F5 and Ctrl+R to reload,
    F12, Ctrl+P and Ctrl+F; those that edit text, such as Ctrl+C, stay, and so does the
    right-click menu, as in the Mac's web view. Toga runs this for ``windows_window``
    once it has made WebView2, before it loads the page: what stops it is logged,
    never raised into Toga, which would then load no page."""
    try:
        settings = webview._impl.native.CoreWebView2.Settings
        settings.AreDevToolsEnabled = False
        settings.AreBrowserAcceleratorKeysEnabled = False
        settings.IsStatusBarEnabled = False
    except Exception:
        logger.exception(BROWSER_CONTROLS_STAY)


def mac_window(app: toga.App) -> tuple[toga.WebView, list[str]]:
    """Start ``app``'s updates, then make its page's web view and hide its window's
    title bar over it: the web view, and the flags that tell the page so. The window
    opens whatever stops the updates or the hiding."""
    try:
        updates.start(app)
    except Exception:
        logger.exception("Sparkle's updater failed: %s.", updates.NO_UPDATES)
    webview = toga.WebView()
    try:
        hide_title_bar(cast("toga.Window", app.main_window), webview)
    except Exception:
        logger.exception("The window keeps its title bar: hiding it failed.")
        return webview, []
    return webview, [TITLE_BAR_HIDDEN]


def windows_window() -> tuple[toga.WebView, list[str]]:
    """Make the Windows app's page's web view, its browser's controls to go once Toga
    has made WebView2 (``without_browser_controls``): the web view, and the flags that
    tell the page so, none. The window opens whatever stops that."""
    webview = toga.WebView()
    settle = partial(without_browser_controls, webview)
    try:
        # Toga 0.5.7's, which uv.lock pins: a newer Toga may move it.
        webview._impl.run_after_initialization(settle)
    except Exception:
        logger.exception(BROWSER_CONTROLS_STAY)
    return webview, []


def main() -> None:
    """Serve the app and show its page in a window until the app quits, then end the
    process. On Windows, a launch that finds the app open already only shows that
    one's window, and returns."""
    configure_logging()
    try:
        already_open = WINDOWS and open_already()
    except OSError as error:
        logger.error("%s can't start: %s.", FORMAL_NAME, error)
        return
    if already_open:
        outcome = "its window is brought to the front"
        if not bring_to_front():
            outcome = "it has no window to bring to the front"
        logger.info("%s is open already: %s.", FORMAL_NAME, outcome)
        return
    dialogs = SaveDialogs()
    serving = partial(
        serve,
        key_service=MAC_APP_KEY_SERVICE,
        choose_save_path=dialogs.choose_save_path,
        stop_within=QUIT_SECONDS,
    )
    try:
        url, stop = serving(port=PORT)
    except OSError as error:
        logger.warning("Port %d can't be had (%s): serving on a free one.", PORT, error)
        url, stop = serving()

    def page(app: toga.App, **kwargs: Any) -> toga.Widget:
        for window in app.windows:
            window.size = WINDOW_SIZE
        webview, flags = windows_window() if WINDOWS else mac_window(app)
        webview.url = "&".join([url, SAVE_DIALOG, *flags])
        return webview

    def hide(app: toga.App, **kwargs: Any) -> bool:
        # At once: the stop takes up to QUIT_SECONDS.
        hide_windows(app)
        dialogs.close()
        return True

    def end(app: toga.App, *args: Any, **kwargs: Any) -> NoReturn:
        # AppKit asks on a Dock Quit or a logout; Toga lets it end the app unstopped.
        # On Windows, closing the window asks, or WinSparkle for an update: WinForms'
        # teardown once hung past 20 s.
        hide(app)
        stop()
        os._exit(0)

    try:
        app = toga.App(
            formal_name=FORMAL_NAME,
            app_id=MAC_APP_KEY_SERVICE,
            app_name=APP_NAME,
            author=AUTHOR if WINDOWS else None,
            startup=page,
            on_running=once_shown if WINDOWS else None,
            on_exit=end if WINDOWS else hide,
        )
        if not WINDOWS:
            # Toga 0.5.7's private hook, which uv.lock pins: a newer Toga may move it.
            app._impl.cocoa_applicationShouldTerminate = partial(end, app)
        app.main_loop()
    finally:
        dialogs.close()
        stop()
    # Python's exit would join r3trace's document threads, so wait for their calls.
    os._exit(0)
