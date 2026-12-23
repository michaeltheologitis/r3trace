"""The desktop apps' window (r3trace.app.window), with Toga faked at the screen: the
Mac app's, and with ``opened_on_windows`` the Windows app's, WinSparkle's DLL faked
beside it, whose second launch meets a Windows faked at ctypes (``on_win32``)."""

import asyncio
import ctypes
import json
import os
import runpy
import secrets
import sys
import threading
import time
import tomllib
from collections.abc import Callable, Iterator
from concurrent.futures import Future, ThreadPoolExecutor
from ctypes import wintypes
from dataclasses import dataclass
from functools import partial
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from urllib.parse import parse_qs, urlsplit

import httpx2
import pytest
import toga
from toga.constants import WindowState
from toga.types import Size

from r3trace.app import updates, window
from r3trace.app.server import APP_KEY_SERVICE, MAC_APP_KEY_SERVICE, listen, serve
from tests.fakes import (
    GATE_TIMEOUT_SECONDS,
    FakeCommand,
    FakeCommands,
    FakeKeyring,
    FakeLLM,
    FakeNSPoint,
    FakeObjC,
    FakeWinSparkle,
    fake_ns_make_rect,
)

pytestmark = pytest.mark.allow_hosts(["127.0.0.1"])
PYPROJECT = Path(__file__).parents[2] / "pyproject.toml"
TIMEOUT_SECONDS = 10
TOGA_WINDOW_SIZE = (640, 480)
MAC_APP_KEY = "sk-saved-by-the-mac-app-1234"
R3TRACE_APP_KEY = "sk-saved-by-r3trace-app-5678"
SAVED_NAME = "which-site-logged-the-most-incidents.html"
CHOSEN_NAME = "chosen.html"
SAVED_TAB = b"<!doctype html><title>a saved tab</title>"
# AppKit's NSTerminateNow: what Toga answers a Dock Quit or a logout with.
NS_TERMINATE_NOW = 1
# AppKit's values, and the style mask of the window Toga makes.
TOGA_STYLE_MASK = 0b1111
NS_FULL_SIZE_CONTENT_VIEW = 1 << 15
NS_WINDOW_TITLE_VISIBLE = 0
NS_WINDOW_TITLE_HIDDEN = 1
NS_VIEW_WIDTH_SIZABLE = 1 << 1
NS_VIEW_MAX_Y_MARGIN = 1 << 5
TOGGLE_FULL_SCREEN = "document.documentElement.classList.toggle"
# The default title bar's height.
TITLE_BAR_PX = 28
# AppKit's traffic lights, close to zoom: their x and size, centred in the title bar.
NS_WINDOW_BUTTONS = {0: 7, 1: 27, 2: 47}
NS_WINDOW_BUTTON_SIZE = (14, 16)
# Where the page says its top row's controls are: left, top, right and bottom.
SETTINGS = (1000.0, 3.5, 1065.0, 24.5)
THEME = (1081.0, 3.5, 1186.0, 24.5)
HELD_RUN = {
    "question": "Which memo?",
    "model": "openai/held-model",
    "documents": ["A memo."],
}
# Past the stop's bound, and well short of the held call's answer, at GATE_TIMEOUT_SECONDS.
QUIT_BOUND_SECONDS = window.QUIT_SECONDS + 1
WINDOW_THREAD = "window"
# The states Toga refuses to hide a window in.
TOGA_WONT_HIDE = {
    WindowState.MINIMIZED,
    WindowState.FULLSCREEN,
    WindowState.PRESENTATION,
}
# Screens, in CSS pixels: one with room for the window, a small laptop's, one the
# window's size fits but not its title bar and the taskbar too, and one on its side,
# tall enough but too narrow; then the width and height of the smallest that fits the
# window, its title bar and the taskbar.
ROOMY_SCREEN = (1920, 1080)
SMALL_SCREEN = (1366, 768)
TIGHT_SCREEN = (1536, 864)
NARROW_SCREEN = (1080, 1920)
SNUG_WIDTH = window.WINDOW_SIZE[0]
SNUG_HEIGHT = window.WINDOW_SIZE[1] + window.TITLE_BAR_AND_TASKBAR
# WebView2's settings that Toga 0.5.7 turns on, as a browser has them.
TOGA_TURNS_ON = (
    "AreDevToolsEnabled",
    "AreDefaultContextMenusEnabled",
    "AreBrowserAcceleratorKeysEnabled",
    "IsStatusBarEnabled",
)
# Windows' ERROR_ALREADY_EXISTS and SW_RESTORE.
ERROR_ALREADY_EXISTS = 183
SW_RESTORE = 9
# The functions the window calls in Windows' libraries, by library.
WIN32_FUNCTIONS = {
    "kernel32": (
        "CreateMutexW",
        "OpenProcess",
        "QueryFullProcessImageNameW",
        "CloseHandle",
    ),
    "user32": (
        "FindWindowExW",
        "GetWindowThreadProcessId",
        "IsWindowVisible",
        "IsIconic",
        "ShowWindow",
        "SetForegroundWindow",
    ),
}
APP_PROGRAM = "C:\\Users\\ada\\AppData\\Local\\Programs\\R3Trace\\R3Trace.exe"
FILE_EXPLORER = "C:\\Windows\\explorer.exe"
NOTHING_TO_SHOW = (
    f"{window.FORMAL_NAME} is open already: it has no window to bring to the front."
)


class FakeWebView2:
    """Toga 0.5.7's Windows web view, under Toga's. As Toga's, it has no WebView2
    until that is ``ready``, and keeps what waits for one, a page's load too: then
    WebView2 has its settings as Toga leaves them, a browser's, and what waited runs
    in the order it came, the rest never if one raises. ``loaded`` is each page it
    loads, with the settings it loads under."""

    def __init__(self) -> None:
        self.core: Any = None
        self.pending: list[Callable[[], None]] = []
        self.loaded: list[tuple[str | None, dict[str, bool]]] = []

    @property
    def native(self) -> SimpleNamespace:
        return SimpleNamespace(CoreWebView2=self.core)

    def run_after_initialization(self, task: Callable[[], None]) -> None:
        self.pending.append(task)

    def set_url(self, url: str | None) -> None:
        self.pending.append(partial(self.load, url))

    def load(self, url: str | None) -> None:
        self.loaded.append((url, {**vars(self.core.Settings)}))

    def ready(self) -> None:
        settings = SimpleNamespace(**dict.fromkeys(TOGA_TURNS_ON, True))
        self.core = SimpleNamespace(Settings=settings)
        for task in self.pending:
            task()


class FakeWebView:
    """Toga's web view: it keeps the scripts it is asked to run, in ``scripts``, and
    answers the window's query of the page's controls with ``controls``, or, for a
    page that isn't R3Trace's, None. Its ``url`` is the page it loaded last, and a
    page set there loads as it does in Toga's Windows web view, which is under it,
    the Mac app's too: once WebView2 is ready. As Toga's, it is made loading none."""

    controls: tuple[tuple[float, ...], ...] | None = (SETTINGS, THEME)

    def __init__(self, *, url: str | None = None) -> None:
        self._impl = FakeWebView2()
        self.url = url
        self.on_webview_load: Callable[..., Any] | None = None
        self.scripts: list[str] = []

    @property
    def url(self) -> str | None:
        return self._impl.loaded[-1][0] if self._impl.loaded else None

    @url.setter
    def url(self, url: str | None) -> None:
        self._impl.set_url(url)

    def evaluate_javascript(self, javascript: str) -> asyncio.Future[str | None]:
        self.scripts.append(javascript)
        answer: asyncio.Future[str | None] = asyncio.get_running_loop().create_future()
        query = javascript == window.CONTROLS_QUERY
        answer.set_result(json.dumps(self.controls) if query else None)
        return answer


class FakeContentView:
    """Toga's view that fills the window, flipped: each view it adds is in
    ``subviews``, and a window button's rect in it is the button's ``in_content``."""

    def __init__(self, native: "FakeNSWindow") -> None:
        self.native = native
        self.frame = SimpleNamespace(size=SimpleNamespace(width=TOGA_WINDOW_SIZE[0]))
        self.subviews: list[Any] = []

    def addSubview(self, view: Any) -> None:
        view.superview, view.window = self, self.native
        self.subviews.append(view)

    def convertRect(self, rect: object, *, fromView: Any) -> Any:
        return fromView.in_content


class FakeNSWindow:
    """AppKit's window under Toga's, its title bar shown, with its traffic lights,
    ``buttons``: it keeps each drag, by its event, and each zoom and minimize it is
    asked for, in ``moves``."""

    def __init__(self) -> None:
        self.styleMask = TOGA_STYLE_MASK
        self.titlebarAppearsTransparent = False
        self.titleVisibility = NS_WINDOW_TITLE_VISIBLE
        self.contentView = FakeContentView(self)
        top = (TITLE_BAR_PX - NS_WINDOW_BUTTON_SIZE[1]) / 2
        self.buttons = {
            kind: SimpleNamespace(
                bounds=None,
                in_content=fake_ns_make_rect(x, top, *NS_WINDOW_BUTTON_SIZE),
            )
            for kind, x in NS_WINDOW_BUTTONS.items()
        }
        self.moves: list[tuple[str, object]] = []

    def standardWindowButton(self, kind: int) -> Any:
        return self.buttons.get(kind)

    def performWindowDragWithEvent(self, event: object) -> None:
        self.moves.append(("drag", event))

    def performZoom(self, sender: object) -> None:
        self.moves.append(("zoom", sender))

    def performMiniaturize(self, sender: object) -> None:
        self.moves.append(("minimize", sender))


def fake_save_file_dialog(
    title: str, suggested_filename: str
) -> tuple[str, str, threading.Thread]:
    return (title, suggested_filename, threading.current_thread())


class FakeWindow:
    """Toga's window, shown, or not yet with ``visible`` False, as an app's is until
    Toga shows it. As Toga's, it takes no state while hidden, and won't hide while
    minimized or in full screen. Its Save dialog answers with ``chooses``, as the
    user would, unless it never ``answers``."""

    chooses: Path | None = None
    answers = True

    def __init__(self, *, visible: bool = True) -> None:
        self.size = TOGA_WINDOW_SIZE
        self._impl = SimpleNamespace(native=FakeNSWindow())
        self.visible = visible
        self._state = WindowState.NORMAL
        self.on_resize: Callable[..., Any] | None = None
        self.dialogs: list[tuple[str, str, threading.Thread]] = []
        self.opened = threading.Event()

    @property
    def state(self) -> WindowState:
        return self._state

    @state.setter
    def state(self, state: WindowState) -> None:
        if not self.visible:
            raise RuntimeError("Window state of a hidden window cannot be changed.")
        self._state = state

    def show(self) -> None:
        self.visible = True

    def hide(self) -> None:
        if self.visible and self.state in TOGA_WONT_HIDE:
            raise ValueError(f"A window in {self.state} state cannot be hidden.")
        self.visible = False

    async def dialog(self, dialog: tuple[str, str, threading.Thread]) -> Path | None:
        self.dialogs.append(dialog)
        self.opened.set()
        if not self.answers:
            await asyncio.Event().wait()
        return self.chooses


@dataclass
class FakeTopWindow:
    """One of Windows' top-level windows: its title, the program of the process it
    belongs to, None for one Windows won't open, whether it is on screen, and
    whether it is minimized."""

    title: str
    program: str | None
    visible: bool = True
    minimized: bool = False


class FakeWin32:
    """Windows' kernel32 and user32, as ctypes calls them, and its last error: the
    names of the mutexes held, ``mutexes``; its top-level ``windows``, front to back,
    each of a process of its own; and the one brought to the ``front``, if any. A
    window's handle is its place in ``windows``, from 1; this process runs
    ``program``, None if Windows won't open it either. As Windows', a title is matched
    whatever its case, and a NULL handle comes back as ctypes gives one of a
    ``restype`` of its own, None."""

    def __init__(
        self, *windows: FakeTopWindow, program: str | None = APP_PROGRAM
    ) -> None:
        self.mutexes: set[str] = set()
        self.mutex_handle: int | None = 1
        self.windows = windows
        self.program = program
        self.front: FakeTopWindow | None = None
        self.last_error = 0

    def WinDLL(self, name: str, **options: object) -> SimpleNamespace:
        """The library ``name``, each function taking a ``restype``, as ctypes'."""
        functions = {f: partial(getattr(self, f)) for f in WIN32_FUNCTIONS[name]}
        library = SimpleNamespace(**functions)
        if name == "kernel32":
            self.kernel32 = library
        return library

    def get_last_error(self) -> int:
        assert self.mutex_handle, "a failed CreateMutexW can't report an existing mutex"
        return self.last_error

    def CreateMutexW(self, security: None, owned: bool, name: str) -> int | None:
        if not self.mutex_handle:
            return None
        self.last_error = ERROR_ALREADY_EXISTS if name in self.mutexes else 0
        self.mutexes.add(name)
        return self.mutex_handle

    def _programs(self) -> dict[int, str | None]:
        """Each process's program, by its id: this one's, then each window's."""
        own = os.getpid()
        of_windows = {own + at: w.program for at, w in enumerate(self.windows, 1)}
        return {own: self.program, **of_windows}

    def OpenProcess(self, access: int, inherits: bool, process_id: int) -> int | None:
        return process_id if self._programs().get(process_id) else None

    def QueryFullProcessImageNameW(
        self, process: Any, flags: int, path: Any, length: Any
    ) -> int:
        path.value = self._programs()[process.value]
        return 1

    def CloseHandle(self, handle: Any) -> int:
        return 1

    def FindWindowExW(
        self, parent: None, after: Any, kind: None, title: str
    ) -> int | None:
        for handle in range((after.value or 0) + 1, len(self.windows) + 1):
            if self.windows[handle - 1].title.lower() == title.lower():
                return handle
        return None

    def GetWindowThreadProcessId(self, handle: Any, process_id: Any) -> int:
        process_id._obj.value = os.getpid() + handle.value
        return 1

    def IsWindowVisible(self, handle: Any) -> int:
        return int(self.windows[handle.value - 1].visible)

    def IsIconic(self, handle: Any) -> int:
        return int(self.windows[handle.value - 1].minimized)

    def ShowWindow(self, handle: Any, show: int) -> int:
        if show == SW_RESTORE:
            self.windows[handle.value - 1].minimized = False
        return 1

    def SetForegroundWindow(self, handle: Any) -> int:
        self.front = self.windows[handle.value - 1]
        return 1


class FakeBackend:
    """Toga 0.5.7's Mac backend for the app, as AppKit asks it on a Dock Quit or a
    logout: it lets the app end at once."""

    def cocoa_applicationShouldTerminate(self, sender: object) -> int:
        return NS_TERMINATE_NOW


class FakeApp:
    """Toga's app, the running one as ``app``, on a main screen of ``screen``. Its
    main loop makes ``startup``'s web view, shows its window, calls ``on_running``, if
    any, and only then has the web view's backend ready, which loads its page, all as
    Toga does. It reads the page there as a user would, saves the key in ``saving``,
    if any, as its settings would, and with ``saving_tab``, saves a tab as its page
    would, and with ``running``, starts a run on that model and waits for its call.
    Then, its window first put in ``quits_in``, if any, as the user would, it quits
    as the app menu's Quit does, which ``on_exit`` allows or not, or with
    ``quits_mid_save``, once the tab's Save dialog is open; or with
    ``quits_from_dock``, as the Dock's Quit or a logout does, noting what that left
    done, ``ended``, by the time it returns, if it does. Its event loop runs while the
    page is read, as Toga's does. Once ``on_exit`` has answered, it notes what that
    left done, ``quit_left``."""

    app: "FakeApp"
    screen = ROOMY_SCREEN
    saving: dict[str, str] | None = None
    saving_tab = False
    running: FakeLLM | None = None
    quits_in: WindowState | None = None
    quits_mid_save = False
    quits_from_dock = False
    exits: list[int]

    def __init__(
        self,
        *,
        formal_name: str,
        app_id: str,
        app_name: str,
        author: str | None,
        startup: Callable[..., FakeWebView],
        on_running: Callable[..., None] | None,
        on_exit: Callable[..., bool],
    ) -> None:
        self.formal_name = formal_name
        self.named = (formal_name, app_id, app_name)
        self.author = author
        self.startup = startup
        self.on_running = on_running
        self.on_exit = on_exit
        self.main_window = FakeWindow(visible=False)
        self.windows = [self.main_window]
        self.screens = [SimpleNamespace(size=Size(*self.screen))]
        self.commands = FakeCommands()
        self._impl = FakeBackend()
        type(self).app = self

    def main_loop(self) -> None:
        asyncio.run(self.run())

    async def run(self) -> None:
        self.loop = asyncio.get_running_loop()
        self.main_thread = threading.current_thread()
        self.webview = self.startup(self)
        self.main_window.show()
        if self.on_running is not None:
            self.on_running(self)
        self.webview._impl.ready()
        assert self.webview.url is not None, "the window loaded no page"
        self.url = self.webview.url
        reading = asyncio.create_task(asyncio.to_thread(self.read_page))
        if self.quits_mid_save:
            await asyncio.to_thread(self.main_window.opened.wait, TIMEOUT_SECONDS)
        else:
            await reading
        if self.quits_in is not None:
            self.main_window.state = self.quits_in
        self.quit_at = time.monotonic()
        if self.quits_from_dock:
            self._impl.cocoa_applicationShouldTerminate(self)
            hidden = not any(shown.visible for shown in self.windows)
            self.ended = (hidden, refuses(self.url), [*self.exits])
        else:
            self.quits = self.on_exit(self)
            hidden = not any(shown.visible for shown in self.windows)
            self.quit_left = (hidden, refuses(self.url), [*self.exits])
        await reading

    def read_page(self) -> None:
        base_url, fragment = self.url.split("/#")
        token = parse_qs(fragment)["token"][0]
        auth = {"Authorization": f"Bearer {token}"}
        with httpx2.Client(
            base_url=base_url, timeout=TIMEOUT_SECONDS, trust_env=False
        ) as http:
            self.page = http.get("/")
            self.keys = http.get("/api/keys", headers=auth)
            if self.saving is not None:
                http.post("/api/keys", json=self.saving, headers=auth)
            if self.saving_tab:
                self.saved = http.post(
                    "/api/saves",
                    params={"name": SAVED_NAME},
                    headers=auth,
                    content=SAVED_TAB,
                )
            if self.running is not None:
                self.started = http.post("/api/runs", json=HELD_RUN, headers=auth)
                self.running.called.wait(TIMEOUT_SECONDS)


@pytest.fixture
def opened(
    monkeypatch: pytest.MonkeyPatch, objc: FakeObjC, own_port: int
) -> list[FakeApp]:
    """The apps the window opens, in a Mac app without Sparkle."""
    monkeypatch.setattr(window, "WINDOWS", False)
    return opening(monkeypatch)


@pytest.fixture
def windows_apps(
    monkeypatch: pytest.MonkeyPatch, winsparkle_dll: FakeWinSparkle
) -> list[FakeApp]:
    """The apps the window opens, in the Windows app, WinSparkle.dll beside it."""
    monkeypatch.setattr(window, "WINDOWS", True)
    return opening(monkeypatch)


@pytest.fixture
def opened_on_windows(windows_apps: list[FakeApp], own_port: int) -> list[FakeApp]:
    """A first launch, which serves the page. A second launch needs no port."""
    return windows_apps


def opening(monkeypatch: pytest.MonkeyPatch) -> list[FakeApp]:
    """Has the window open fake Toga apps, each kept, as it opens, in the list."""
    apps: list[FakeApp] = []

    class OpenedApp(FakeApp):
        def __init__(self, **handlers: Any) -> None:
            super().__init__(**handlers)
            apps.append(self)

    monkeypatch.setattr(toga, "App", OpenedApp)
    monkeypatch.setattr(toga, "WebView", FakeWebView)
    monkeypatch.setattr(toga, "SaveFileDialog", fake_save_file_dialog)
    monkeypatch.setattr(toga, "Command", FakeCommand)
    return apps


@pytest.fixture(autouse=True)
def exits(monkeypatch: pytest.MonkeyPatch) -> Iterator[list[int]]:
    """The codes the window ends the process with, which here it never does: a window
    left running on a thread is waited for, so that it never ends pytest's."""
    codes: list[int] = []
    monkeypatch.setattr(os, "_exit", codes.append)
    monkeypatch.setattr(FakeApp, "exits", codes, raising=False)
    yield codes
    for running in threading.enumerate():
        if running.name == WINDOW_THREAD:
            running.join()


@pytest.fixture(autouse=True)
def own_instance(monkeypatch: pytest.MonkeyPatch) -> None:
    """A name of the test's own for the mutex a launch on Windows holds, never the
    Windows app's: this process holds each it takes until it ends."""
    mutex = f"Local\\r3trace-test-{secrets.token_hex(8)}"
    monkeypatch.setattr(window, "INSTANCE_MUTEX", mutex)


@pytest.fixture
def own_port(monkeypatch: pytest.MonkeyPatch) -> int:
    """The window's port, one free when the test starts, never the Mac app's own."""
    with listen(0) as probe:
        port = probe.getsockname()[1]
    monkeypatch.setattr(window, "PORT", port)
    return port


def refuses(url: str) -> bool:
    try:
        httpx2.get(url, timeout=TIMEOUT_SECONDS, trust_env=False)
    except httpx2.ConnectError:
        return True
    return False


def launch_of(app: FakeApp) -> dict[str, list[str]]:
    """What the window opens its page with, in its URL's fragment."""
    return parse_qs(urlsplit(app.url).fragment)


def on_win32(
    system: FakeWin32, monkeypatch: pytest.MonkeyPatch, call: Callable[[], Any]
) -> Any:
    """What ``call`` answers on a Windows whose libraries are ``system``'s, the
    platform Windows' only for the call."""
    with monkeypatch.context() as patched:
        patched.setattr(sys, "platform", "win32")
        patched.setattr(ctypes, "WinDLL", system.WinDLL, raising=False)
        patched.setattr(ctypes, "get_last_error", system.get_last_error, raising=False)
        return call()


def test_the_window_opens_the_page_this_launch_serves_with_its_token(
    opened: list[FakeApp],
):
    window.main()
    (app,) = opened
    assert app.page.status_code == 200
    assert "<title>" in app.page.text
    assert app.keys.status_code == 200


def test_every_launch_serves_on_the_windows_port_so_the_page_keeps_its_settings(
    opened: list[FakeApp], own_port: int
):
    window.main()
    window.main()
    assert [urlsplit(app.url).port for app in opened] == [own_port, own_port]
    assert [app.keys.status_code for app in opened] == [200, 200]


def test_a_launch_whose_port_another_program_has_serves_on_a_free_one(
    opened: list[FakeApp], own_port: int
):
    with listen(own_port):
        window.main()
    (app,) = opened
    assert urlsplit(app.url).port != own_port
    assert (app.page.status_code, app.keys.status_code) == (200, 200)


def test_the_mac_app_keeps_its_keys_under_its_bundle_id_never_r3trace_apps(
    opened: list[FakeApp],
    credential_store: FakeKeyring,
    monkeypatch: pytest.MonkeyPatch,
):
    assert MAC_APP_KEY_SERVICE == "io.github.michaeltheologitis.r3con"
    credential_store.passwords[MAC_APP_KEY_SERVICE, "openai"] = MAC_APP_KEY
    credential_store.passwords[APP_KEY_SERVICE, "gemini"] = R3TRACE_APP_KEY
    saving = {"provider": "anthropic", "key": MAC_APP_KEY}
    monkeypatch.setattr(FakeApp, "saving", saving)
    window.main()
    (app,) = opened
    loaded = app.keys.json()
    assert (loaded["openai"]["hint"], loaded["gemini"]) == (MAC_APP_KEY[-4:], None)
    assert credential_store.passwords == {
        (MAC_APP_KEY_SERVICE, "openai"): MAC_APP_KEY,
        (MAC_APP_KEY_SERVICE, "anthropic"): MAC_APP_KEY,
        (APP_KEY_SERVICE, "gemini"): R3TRACE_APP_KEY,
    }


def test_toga_names_the_app_as_briefcase_does_with_its_bundle_id_as_its_id(
    opened: list[FakeApp],
):
    config = tomllib.loads(PYPROJECT.read_text(encoding="utf-8"))
    ((name, app),) = config["tool"]["briefcase"]["app"].items()
    window.main()
    (opened_app,) = opened
    assert opened_app.named == (app["formal_name"], MAC_APP_KEY_SERVICE, name)


def test_a_mac_app_with_sparkle_checks_for_updates_from_its_app_menu(
    opened: list[FakeApp], objc: FakeObjC
):
    (objc.frameworks / updates.SPARKLE).mkdir(parents=True)
    window.main()
    (app,) = opened
    assert updates.CHECK_FOR_UPDATES in app.commands


def test_the_window_opens_whatever_stops_the_apps_updates(
    opened: list[FakeApp], objc: FakeObjC, capsys: pytest.CaptureFixture[str]
):
    # A runtime without NSBundle, which updates.start does not expect.
    del objc.classes["NSBundle"]
    window.main()
    (app,) = opened
    assert app.page.status_code == 200
    # The window's log, on stderr, with the traceback.
    logged = capsys.readouterr().err
    assert f"Sparkle's updater failed: {updates.NO_UPDATES}." in logged
    assert "NameError: ObjC Class 'NSBundle' couldn't be found." in logged


def test_the_mac_app_starts_its_updates_before_it_makes_its_web_view(
    opened: list[FakeApp], objc: FakeObjC, monkeypatch: pytest.MonkeyPatch
):
    (objc.frameworks / updates.SPARKLE).mkdir(parents=True)
    updating_by_then: list[bool] = []

    class WebViewMade(FakeWebView):
        def __init__(self) -> None:
            super().__init__()
            (app,) = opened
            updating_by_then.append(updates.CHECK_FOR_UPDATES in app.commands)

    monkeypatch.setattr(toga, "WebView", WebViewMade)
    window.main()
    assert updating_by_then == [True]


def test_the_mac_app_leaves_toga_its_author_and_nothing_to_run_once_shown(
    opened: list[FakeApp],
):
    window.main()
    (app,) = opened
    assert (app.author, app.on_running) == (None, None)


@pytest.mark.parametrize("screen", [ROOMY_SCREEN, SMALL_SCREEN], ids=["roomy", "small"])
def test_the_window_opens_at_its_size_on_any_screen(
    opened: list[FakeApp], monkeypatch: pytest.MonkeyPatch, screen: tuple[int, int]
):
    monkeypatch.setattr(FakeApp, "screen", screen)
    window.main()
    (app,) = opened
    assert [shown.size for shown in app.windows] == [window.WINDOW_SIZE]
    assert [shown.state for shown in app.windows] == [WindowState.NORMAL]


def test_the_window_hides_its_title_bar_and_opens_its_page_saying_so(
    opened: list[FakeApp],
):
    window.main()
    (app,) = opened
    native = app.main_window._impl.native
    assert native.titlebarAppearsTransparent
    assert native.titleVisibility == NS_WINDOW_TITLE_HIDDEN
    assert native.styleMask == TOGA_STYLE_MASK | NS_FULL_SIZE_CONTENT_VIEW
    assert app.main_window.on_resize is app.webview.on_webview_load is not None
    assert launch_of(app)["titlebar"] == ["hidden"]


def test_a_window_that_cant_hide_its_title_bar_keeps_it_and_the_page_its_top_row(
    opened: list[FakeApp],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
):
    # A rubicon without it, as if it had moved.
    monkeypatch.delattr(sys.modules["rubicon.objc"], "NSMakeRect")
    window.main()
    (app,) = opened
    native = app.main_window._impl.native
    assert (native.titlebarAppearsTransparent, native.styleMask) == (
        False,
        TOGA_STYLE_MASK,
    )
    assert app.main_window.on_resize is None
    assert launch_of(app).keys() == {"token", "save"}
    assert app.page.status_code == 200
    assert (
        "The window keeps its title bar: hiding it failed." in capsys.readouterr().err
    )


def hide_title_bar_and_load(shown: FakeWindow) -> FakeWebView:
    """Hide ``shown``'s title bar, then load its page in the web view it returns."""
    webview = FakeWebView()
    window.hide_title_bar(shown, webview)  # pyright: ignore[reportArgumentType]
    assert webview.on_webview_load is not None
    asyncio.run(webview.on_webview_load(webview))
    return webview


@pytest.fixture
def titled(objc: FakeObjC) -> tuple[FakeWindow, FakeWebView]:
    """A window whose title bar is hidden, its page loaded."""
    shown = FakeWindow()
    return shown, hide_title_bar_and_load(shown)


def band_of(shown: FakeWindow) -> Any:
    (band,) = shown._impl.native.contentView.subviews
    return band


def test_once_its_page_loads_the_window_lays_one_band_over_its_top_row(
    titled: tuple[FakeWindow, FakeWebView],
):
    shown, webview = titled
    assert webview.on_webview_load is not None
    asyncio.run(webview.on_webview_load(webview))
    band = band_of(shown)
    assert band.frame == fake_ns_make_rect(0, 0, TOGA_WINDOW_SIZE[0], TITLE_BAR_PX)
    assert band.autoresizingMask == NS_VIEW_WIDTH_SIZABLE | NS_VIEW_MAX_Y_MARGIN
    assert band.acceptsFirstMouse_(None)


def page_properties(webview: FakeWebView) -> list[str]:
    return [script for script in webview.scripts if "setProperty" in script]


def test_the_page_learns_where_the_traffic_lights_are_and_the_band_their_height(
    objc: FakeObjC,
):
    shown = FakeWindow()
    # Larger and lower than in a title bar of TITLE_BAR_PX, as some macOS draws them.
    for kind, x in {0: 10, 1: 34, 2: 58}.items():
        shown._impl.native.buttons[kind].in_content = fake_ns_make_rect(x, 9, 16, 16)
    webview = hide_title_bar_and_load(shown)
    set_property = "document.documentElement.style.setProperty"
    centre = f'{set_property}("--titlebar-center", "17.0px")'
    inset = f'{set_property}("--titlebar-inset", "86px")'
    assert page_properties(webview) == [f"{centre};{inset}"]
    assert band_of(shown).frame == fake_ns_make_rect(0, 0, TOGA_WINDOW_SIZE[0], 34)


@pytest.mark.parametrize(
    "full_screen", [False, True], ids=["no buttons", "full screen"]
)
def test_without_the_traffic_lights_to_read_the_page_and_band_keep_their_defaults(
    objc: FakeObjC, full_screen: bool
):
    shown = FakeWindow()
    if full_screen:
        shown.state = WindowState.FULLSCREEN
    else:
        shown._impl.native.buttons.clear()
    webview = hide_title_bar_and_load(shown)
    assert page_properties(webview) == []
    assert band_of(shown).frame.size.height == TITLE_BAR_PX


@pytest.mark.parametrize(
    ("point", "drags"),
    [
        ((200, 14), True),
        ((10, 1), True),
        ((1066, 14), True),
        ((1000, 14), False),
        ((1185, 24), False),
        ((200, TITLE_BAR_PX), False),
        ((200, 300), False),
    ],
    ids=["status", "corner", "between", "settings", "theme", "below", "page"],
)
def test_the_band_takes_presses_on_the_top_row_off_its_controls_and_no_other(
    titled: tuple[FakeWindow, FakeWebView], point: tuple[float, float], drags: bool
):
    band = band_of(titled[0])
    assert (band.hitTest_(FakeNSPoint(*point)) is band) == drags


def test_until_the_page_says_where_its_controls_are_every_press_goes_to_it(
    objc: FakeObjC, monkeypatch: pytest.MonkeyPatch
):
    shown = FakeWindow()
    answers: list[object] = []
    add = FakeContentView.addSubview

    def add_and_hit_test(content: FakeContentView, view: Any) -> None:
        add(content, view)
        # As AppKit's cursor update does once a view joins the window, the pointer on it.
        answers.append(view.hitTest_(FakeNSPoint(200, 14)))

    monkeypatch.setattr(FakeContentView, "addSubview", add_and_hit_test)
    hide_title_bar_and_load(shown)
    assert answers == [None]


def test_a_hit_test_the_band_cant_answer_is_logged_never_raised_into_appkit(
    titled: tuple[FakeWindow, FakeWebView],
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
):
    shown, webview = titled
    monkeypatch.setattr(FakeWebView, "controls", ((1000.0, 3.5, 1065.0),))
    assert webview.on_webview_load is not None
    asyncio.run(webview.on_webview_load(webview))
    assert band_of(shown).hitTest_(FakeNSPoint(200, 14)) is None
    assert [record.getMessage() for record in caplog.records] == [
        "The window couldn't hit-test its top row."
    ]


@pytest.mark.parametrize(
    ("clicks", "setting", "moves"),
    [
        (1, "Minimize", ["drag"]),
        (2, None, ["zoom"]),
        (2, "Maximize", ["zoom"]),
        (2, "Minimize", ["minimize"]),
        (2, "None", []),
    ],
    ids=["press", "unset", "zoom", "minimize", "do nothing"],
)
def test_a_press_on_the_band_drags_the_window_and_a_double_click_does_as_set(
    titled: tuple[FakeWindow, FakeWebView],
    objc: FakeObjC,
    clicks: int,
    setting: str | None,
    moves: list[str],
):
    if setting is not None:
        objc.defaults[window.DOUBLE_CLICK_ACTION] = setting
    shown, _ = titled
    event = SimpleNamespace(clickCount=clicks)
    band_of(shown).mouseDown_(event)
    senders = {"drag": event, "zoom": None, "minimize": None}
    assert shown._impl.native.moves == [(move, senders[move]) for move in moves]


def test_a_press_the_window_cant_take_is_logged_never_raised_into_appkit(
    titled: tuple[FakeWindow, FakeWebView],
    objc: FakeObjC,
    caplog: pytest.LogCaptureFixture,
):
    del objc.classes["NSUserDefaults"]
    band_of(titled[0]).mouseDown_(SimpleNamespace(clickCount=2))
    assert [record.getMessage() for record in caplog.records] == [
        "The window couldn't take a press on its top row."
    ]


def test_the_band_learns_the_controls_again_on_each_load_and_resize(
    titled: tuple[FakeWindow, FakeWebView], monkeypatch: pytest.MonkeyPatch
):
    shown, _ = titled
    band = band_of(shown)
    assert band.controls == [SETTINGS, THEME]
    moved = ((1300.0, 3.5, 1365.0, 24.5),)
    monkeypatch.setattr(FakeWebView, "controls", moved)
    assert shown.on_resize is not None
    asyncio.run(shown.on_resize(shown))
    assert band.controls == list(moved)


def test_a_page_that_isnt_r3traces_has_no_controls_so_the_band_takes_no_press(
    titled: tuple[FakeWindow, FakeWebView],
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
):
    shown, webview = titled
    monkeypatch.setattr(FakeWebView, "controls", None)
    assert webview.on_webview_load is not None
    asyncio.run(webview.on_webview_load(webview))
    band = band_of(shown)
    assert band.controls is None
    assert band.hitTest_(FakeNSPoint(200, 14)) is None
    assert caplog.records == []


def test_the_page_knows_while_the_window_is_in_full_screen_and_after_a_reload(
    titled: tuple[FakeWindow, FakeWebView],
):
    shown, webview = titled
    assert shown.on_resize is not None and webview.on_webview_load is not None
    for state in (WindowState.FULLSCREEN, WindowState.NORMAL):
        shown.state = state
        asyncio.run(shown.on_resize(shown))
    shown.state = WindowState.FULLSCREEN
    asyncio.run(webview.on_webview_load(webview))
    toggles = [script for script in webview.scripts if TOGGLE_FULL_SCREEN in script]
    assert toggles == [
        f'{TOGGLE_FULL_SCREEN}("full-screen", false)',
        f'{TOGGLE_FULL_SCREEN}("full-screen", true)',
        f'{TOGGLE_FULL_SCREEN}("full-screen", false)',
        f'{TOGGLE_FULL_SCREEN}("full-screen", true)',
    ]


def test_hiding_two_title_bars_defines_the_bands_objective_c_class_once(
    titled: tuple[FakeWindow, FakeWebView],
):
    other = FakeWindow()
    hide_title_bar_and_load(other)
    assert type(band_of(other)) is type(band_of(titled[0]))


def test_a_tab_saved_in_the_window_is_written_where_its_save_dialog_chose(
    opened: list[FakeApp], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
):
    chosen = tmp_path / CHOSEN_NAME
    monkeypatch.setattr(FakeApp, "saving_tab", True)
    monkeypatch.setattr(FakeWindow, "chooses", chosen)
    window.main()
    (app,) = opened
    assert launch_of(app)["save"] == ["dialog"]
    assert app.saved.status_code == 204
    shown = [(window.SAVE_DIALOG_TITLE, SAVED_NAME, app.main_thread)]
    assert app.main_window.dialogs == shown
    assert chosen.read_bytes() == SAVED_TAB


def test_a_save_cancelled_in_the_windows_dialog_is_answered_quietly(
    opened: list[FakeApp], monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setattr(FakeApp, "saving_tab", True)
    window.main()
    (app,) = opened
    assert (app.saved.status_code, len(app.main_window.dialogs)) == (204, 1)


def test_quitting_while_a_save_is_scheduled_cancels_it_and_prevents_later_dialogs(
    monkeypatch: pytest.MonkeyPatch,
):
    dialogs = window.SaveDialogs()
    scheduled, quitting = threading.Event(), threading.Event()
    pending: Future[Path | None] = Future()
    app = SimpleNamespace(main_window=FakeWindow(), loop=object())
    monkeypatch.setattr(toga, "App", SimpleNamespace(app=app))

    def schedule(coroutine: Any, loop: object) -> Future[Path | None]:
        coroutine.close()
        assert loop is app.loop
        assert not scheduled.is_set(), "a save after quit must never reach the loop"
        scheduled.set()
        assert quitting.wait(TIMEOUT_SECONDS)
        return pending

    monkeypatch.setattr(asyncio, "run_coroutine_threadsafe", schedule)
    with ThreadPoolExecutor(max_workers=1) as server:
        saving = server.submit(dialogs.choose_save_path, SAVED_NAME)
        try:
            assert scheduled.wait(TIMEOUT_SECONDS)
            quitting.set()
            dialogs.close()
            assert pending.cancelled()
            assert saving.result(TIMEOUT_SECONDS) is None
        finally:
            pending.cancel()
    assert not dialogs.open_dialogs
    assert dialogs.choose_save_path(SAVED_NAME) is None


def test_quitting_with_a_save_dialog_open_cancels_its_save_and_stops_the_server(
    opened: list[FakeApp], monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setattr(FakeApp, "saving_tab", True)
    monkeypatch.setattr(FakeApp, "quits_mid_save", True)
    monkeypatch.setattr(FakeWindow, "answers", False)
    running = threading.Thread(target=window.main, name=WINDOW_THREAD, daemon=True)
    running.start()
    running.join(TIMEOUT_SECONDS)
    (app,) = opened
    assert not running.is_alive()
    assert (app.quits, app.saved.status_code) == (True, 204)
    assert refuses(app.url)


def test_quitting_hides_the_window_then_stops_the_server_and_ends_the_process(
    opened: list[FakeApp], exits: list[int]
):
    window.main()
    (app,) = opened
    assert app.quits
    assert not any(shown.visible for shown in app.windows)
    assert refuses(app.url)
    assert exits == [0]


def test_a_dock_quit_or_a_logout_hides_the_window_and_stops_the_server_before_it_ends(
    opened: list[FakeApp], monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setattr(FakeApp, "quits_from_dock", True)
    window.main()
    (app,) = opened
    hidden, stopped, exited = app.ended
    assert (hidden, stopped, exited) == (True, True, [0])


UNHIDEABLE = pytest.mark.parametrize(
    "state",
    [WindowState.MINIMIZED, WindowState.FULLSCREEN],
    ids=["minimized", "full screen"],
)


@UNHIDEABLE
def test_quitting_with_a_window_toga_wont_hide_leaves_it_and_still_stops_and_ends(
    opened: list[FakeApp],
    exits: list[int],
    monkeypatch: pytest.MonkeyPatch,
    state: WindowState,
):
    monkeypatch.setattr(FakeApp, "quits_in", state)
    window.main()
    (app,) = opened
    assert (app.quits, app.main_window.visible) == (True, True)
    assert refuses(app.url)
    assert exits == [0]


@UNHIDEABLE
@pytest.mark.parametrize(
    ("system", "from_dock"),
    [("opened", True), ("opened_on_windows", False)],
    ids=["a Dock Quit", "a close on Windows"],
)
def test_a_window_toga_wont_hide_is_left_and_the_server_still_stops_before_the_end(
    request: pytest.FixtureRequest,
    monkeypatch: pytest.MonkeyPatch,
    system: str,
    from_dock: bool,
    state: WindowState,
):
    apps: list[FakeApp] = request.getfixturevalue(system)
    monkeypatch.setattr(FakeApp, "quits_in", state)
    monkeypatch.setattr(FakeApp, "quits_from_dock", from_dock)
    window.main()
    (app,) = apps
    hidden, stopped, exited = app.ended if from_dock else app.quit_left
    assert (hidden, stopped, exited) == (False, True, [0])


def test_what_else_stops_a_window_hiding_is_raised_and_the_server_still_stops(
    opened: list[FakeApp], monkeypatch: pytest.MonkeyPatch
):
    def fail(shown: FakeWindow) -> None:
        raise RuntimeError("the window's backend couldn't hide it")

    monkeypatch.setattr(FakeWindow, "hide", fail)
    with pytest.raises(RuntimeError, match="couldn't hide it"):
        window.main()
    (app,) = opened
    assert refuses(app.url)


def test_quitting_with_a_model_call_in_flight_ends_the_process_without_waiting_for_it(
    opened: list[FakeApp],
    exits: list[int],
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
):
    held = FakeLLM().answers(relevance="A memo.")
    held.gate.clear()
    monkeypatch.setattr(
        window, "serve", partial(serve, logs_dir=tmp_path, completion=held)
    )
    monkeypatch.setattr(FakeApp, "running", held)
    try:
        window.main()
        ended = time.monotonic()
    finally:
        held.gate.set()
    (app,) = opened
    assert (app.started.status_code, held.called.is_set()) == (202, True)
    assert ended - app.quit_at < QUIT_BOUND_SECONDS < GATE_TIMEOUT_SECONDS
    assert exits == [0]
    for worker in threading.enumerate():
        if worker.name.startswith("r3trace-app-"):
            worker.join(TIMEOUT_SECONDS)


def test_python_m_r3trace_opens_the_window_in_the_mac_app(
    opened: list[FakeApp], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    # The distribution Briefcase writes into the Mac app, beside r3trace's code.
    dist_info = tmp_path / "app" / "r3trace-0.6.10.dist-info"
    dist_info.mkdir(parents=True)
    (dist_info / "METADATA").write_text(
        "Metadata-Version: 2.1\nName: r3trace\nVersion: 0.6.10\n"
    )
    (dist_info / "INSTALLER").write_text("briefcase\n")
    monkeypatch.syspath_prepend(tmp_path / "app")
    runpy.run_module("r3trace", run_name="__main__")
    (app,) = opened
    assert app.page.status_code == 200


def test_the_server_stops_when_toga_cannot_start(
    monkeypatch: pytest.MonkeyPatch, own_port: int
):
    def no_app(**handlers: Any) -> FakeApp:
        raise RuntimeError("Toga has no backend for this platform")

    monkeypatch.setattr(toga, "App", no_app)
    before = set(threading.enumerate())
    with pytest.raises(RuntimeError):
        window.main()
    assert [thread for thread in threading.enumerate() if thread not in before] == []


def test_on_windows_the_window_opens_its_page_with_its_title_bar_and_save_dialog(
    opened_on_windows: list[FakeApp], capsys: pytest.CaptureFixture[str]
):
    window.main()
    (app,) = opened_on_windows
    assert (app.page.status_code, app.keys.status_code) == (200, 200)
    assert launch_of(app).keys() == {"token", "save"}
    assert launch_of(app)["save"] == ["dialog"]
    # The Mac's steps would fail here, and the window's log say so.
    logged = capsys.readouterr().err
    assert updates.NO_UPDATES not in logged
    assert "title bar" not in logged


@pytest.mark.parametrize(
    ("screen", "state"),
    [
        (ROOMY_SCREEN, WindowState.NORMAL),
        (SMALL_SCREEN, WindowState.MAXIMIZED),
        (TIGHT_SCREEN, WindowState.MAXIMIZED),
        (NARROW_SCREEN, WindowState.MAXIMIZED),
        ((SNUG_WIDTH, SNUG_HEIGHT), WindowState.NORMAL),
        ((SNUG_WIDTH - 1, SNUG_HEIGHT), WindowState.MAXIMIZED),
        ((SNUG_WIDTH, SNUG_HEIGHT - 1), WindowState.MAXIMIZED),
    ],
    ids=[
        "roomy",
        "small",
        "tight",
        "narrow",
        "snug",
        "a pixel narrow",
        "a pixel short",
    ],
)
def test_on_windows_the_window_opens_maximized_on_a_screen_too_small_for_its_size(
    opened_on_windows: list[FakeApp],
    monkeypatch: pytest.MonkeyPatch,
    screen: tuple[int, int],
    state: WindowState,
):
    monkeypatch.setattr(FakeApp, "screen", screen)
    window.main()
    (app,) = opened_on_windows
    assert [shown.size for shown in app.windows] == [window.WINDOW_SIZE]
    assert [shown.state for shown in app.windows] == [state]


def test_on_windows_the_page_loads_in_a_web_view_with_its_menu_and_no_browser_controls(
    opened_on_windows: list[FakeApp],
):
    window.main()
    (app,) = opened_on_windows
    page, settings = app.webview._impl.loaded[-1]
    assert page == app.url
    assert settings == {
        "AreDevToolsEnabled": False,
        "AreDefaultContextMenusEnabled": True,
        "AreBrowserAcceleratorKeysEnabled": False,
        "IsStatusBarEnabled": False,
    }


@pytest.mark.parametrize("moved", ["run_after_initialization", "native"])
def test_on_windows_the_page_loads_whatever_stops_the_browser_controls_turning_off(
    opened_on_windows: list[FakeApp],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    moved: str,
):
    # A Toga whose Windows web view is without it, as if it had moved.
    monkeypatch.delattr(FakeWebView2, moved)
    window.main()
    (app,) = opened_on_windows
    assert (app.page.status_code, app.keys.status_code) == (200, 200)
    logged = capsys.readouterr().err
    assert window.BROWSER_CONTROLS_STAY in logged
    assert f"AttributeError: 'FakeWebView2' object has no attribute '{moved}'" in logged


def test_on_windows_the_app_starts_its_updates_only_once_its_window_is_shown(
    opened_on_windows: list[FakeApp],
    winsparkle_dll: FakeWinSparkle,
    monkeypatch: pytest.MonkeyPatch,
):
    started = ("win_sparkle_init", ())
    started_by_then: list[bool] = []
    show = FakeWindow.show

    def show_and_note(shown: FakeWindow) -> None:
        show(shown)
        started_by_then.append(started in winsparkle_dll.calls)

    monkeypatch.setattr(FakeWindow, "show", show_and_note)
    window.main()
    (app,) = opened_on_windows
    assert started_by_then == [False]
    assert started in winsparkle_dll.calls
    assert updates.CHECK_FOR_UPDATES in app.commands


def test_on_windows_the_app_runs_on_whatever_stops_its_updates(
    opened_on_windows: list[FakeApp],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
):
    # A WinSparkle.dll older than 0.9, which takes no EdDSA key.
    older = [f for f in FakeWinSparkle.FUNCTIONS if f != FakeWinSparkle.SET_KEY]
    monkeypatch.setattr(FakeWinSparkle, "FUNCTIONS", older)
    window.main()
    (app,) = opened_on_windows
    assert (app.page.status_code, app.keys.status_code) == (200, 200)
    assert updates.CHECK_FOR_UPDATES not in app.commands
    # The window's log, on stderr, with the traceback.
    logged = capsys.readouterr().err
    assert f"WinSparkle's updater failed: {updates.NO_UPDATES}." in logged
    assert f"AttributeError: function '{FakeWinSparkle.SET_KEY}' not found" in logged


def test_on_windows_toga_keeps_the_pages_settings_under_the_projects_author(
    opened_on_windows: list[FakeApp],
):
    config = tomllib.loads(PYPROJECT.read_text(encoding="utf-8"))
    [author] = config["project"]["authors"]
    window.main()
    (app,) = opened_on_windows
    assert app.author == window.AUTHOR == author["name"]


def test_on_windows_closing_the_window_hides_it_and_stops_the_server_as_it_ends(
    opened_on_windows: list[FakeApp],
):
    window.main()
    (app,) = opened_on_windows
    hidden, stopped, exited = app.quit_left
    assert (hidden, stopped, exited) == (True, True, [0])


def test_on_windows_the_macs_quit_hook_is_never_set_on_togas_backend(
    opened_on_windows: list[FakeApp],
):
    window.main()
    (app,) = opened_on_windows
    assert vars(app._impl) == {}


def test_on_windows_the_first_launch_takes_the_apps_name_and_a_later_one_finds_it_taken(
    monkeypatch: pytest.MonkeyPatch,
):
    system = FakeWin32()
    launches = [on_win32(system, monkeypatch, window.open_already) for _ in range(2)]
    assert launches == [False, True]
    assert system.mutexes == {window.INSTANCE_MUTEX}
    assert system.kernel32.CreateMutexW.restype is wintypes.HANDLE


def test_a_null_mutex_handle_stops_the_launch_and_logs_why(
    windows_apps: list[FakeApp],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
):
    system = FakeWin32()
    system.mutex_handle = None
    on_win32(system, monkeypatch, window.main)
    assert not windows_apps
    assert "Windows couldn't create the instance mutex" in capsys.readouterr().err


@pytest.mark.parametrize(
    "spelled", [APP_PROGRAM, APP_PROGRAM.upper()], ids=["alike", "in another case"]
)
def test_on_windows_a_second_launch_restores_the_apps_window_and_no_other_of_its_title(
    windows_apps: list[FakeApp],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    spelled: str,
):
    # In front, File Explorer on the folder the app is installed in.
    folder = FakeTopWindow(window.FORMAL_NAME, FILE_EXPLORER, minimized=True)
    first = FakeTopWindow(window.FORMAL_NAME, spelled, minimized=True)
    system = FakeWin32(folder, first)
    system.mutexes.add(window.INSTANCE_MUTEX)
    monkeypatch.setenv("R3TRACE_LOG_LEVEL", "INFO")
    on_win32(system, monkeypatch, window.main)
    assert windows_apps == []
    assert (first.minimized, folder.minimized, system.front) == (False, True, first)
    brought = (
        f"{window.FORMAL_NAME} is open already: its window is brought to the front."
    )
    assert brought in capsys.readouterr().err


@pytest.mark.parametrize(
    "other",
    [
        FakeTopWindow(window.FORMAL_NAME, FILE_EXPLORER, minimized=True),
        FakeTopWindow(window.FORMAL_NAME, APP_PROGRAM, visible=False, minimized=True),
        FakeTopWindow(window.FORMAL_NAME, None, minimized=True),
        FakeTopWindow(window.SAVE_DIALOG_TITLE, APP_PROGRAM, minimized=True),
    ],
    ids=["another program's", "hidden to quit", "an ended program's", "its dialog"],
)
def test_on_windows_a_second_launch_that_finds_no_window_of_the_apps_ends_and_says_so(
    windows_apps: list[FakeApp],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    other: FakeTopWindow,
):
    system = FakeWin32(other)
    system.mutexes.add(window.INSTANCE_MUTEX)
    monkeypatch.setenv("R3TRACE_LOG_LEVEL", "INFO")
    on_win32(system, monkeypatch, window.main)
    assert windows_apps == []
    assert (other.minimized, system.front) == (True, None)
    assert NOTHING_TO_SHOW in capsys.readouterr().err


def test_on_windows_a_launch_that_cant_name_its_own_program_takes_no_window_for_the_apps(
    monkeypatch: pytest.MonkeyPatch,
):
    unnamed = FakeTopWindow(window.FORMAL_NAME, None, minimized=True)
    system = FakeWin32(unnamed, program=None)
    assert not on_win32(system, monkeypatch, window.bring_to_front)
    assert (unnamed.minimized, system.front) == (True, None)


@pytest.mark.skipif(
    sys.platform != "win32", reason="the mutex a launch holds is Windows'"
)
def test_on_windows_a_second_launch_finds_the_first_and_opens_nothing(
    opened_on_windows: list[FakeApp],
):
    window.main()
    window.main()
    assert len(opened_on_windows) == 1
