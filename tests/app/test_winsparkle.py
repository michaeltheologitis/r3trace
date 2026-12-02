"""The Windows app's updates (r3trace.app.winsparkle), with Toga and WinSparkle's DLL
faked."""

import asyncio
import logging
import os
import sys
import threading
from collections.abc import Callable, Iterator
from types import SimpleNamespace
from typing import Any

import pytest
import toga

from r3trace import __version__
from r3trace.app import updates, winsparkle
from r3trace.app.server import QUIT_SECONDS
from tests.fakes import FakeCommand, FakeCommands, FakeWinSparkle

AUTHOR = "Michael Theologitis"
STARTED = "WinSparkle's updater started: Check for Updates… is in the Help menu."
TIMEOUT_SECONDS = 10
# How long after its start an update's .msi reached the app's files, in a trial.
INSTALLER_AT_FILES_SECONDS = 12


@pytest.fixture(autouse=True)
def commands(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(toga, "Command", FakeCommand)


class FakeTimer:
    """threading's Timer, which never runs out: it keeps what it is made with, and
    whether it was started, and as a daemon. Each one made is in ``made``."""

    made: list["FakeTimer"]

    def __init__(
        self, interval: float, function: Callable[..., object], args: list[Any]
    ) -> None:
        self.interval, self.function, self.args = interval, function, args
        self.daemon = self.started = False
        self.made.append(self)

    def start(self) -> None:
        self.started = True


@pytest.fixture(autouse=True)
def timers(monkeypatch: pytest.MonkeyPatch) -> list[FakeTimer]:
    """The timers made, none of which runs out: the app's would end pytest's process."""
    made: list[FakeTimer] = []
    monkeypatch.setattr(FakeTimer, "made", made, raising=False)
    monkeypatch.setattr(threading, "Timer", FakeTimer)
    return made


@pytest.fixture
def app() -> Iterator[SimpleNamespace]:
    """Toga's app on Windows, where Toga 0.5.7 puts About in the Help menu's last
    section. Its loop runs on a thread of its own, as Toga's runs WinForms', and it
    keeps the thread of each request to exit, in ``exits``."""
    loop = asyncio.new_event_loop()
    running = threading.Thread(target=loop.run_forever, daemon=True)
    running.start()
    commands = FakeCommands()
    about = commands[FakeCommand.ABOUT]
    about.group, about.section = toga.Group.HELP, sys.maxsize
    exits: list[threading.Thread] = []
    asked = threading.Event()

    def request_exit() -> None:
        exits.append(threading.current_thread())
        asked.set()

    yield SimpleNamespace(
        author=AUTHOR,
        formal_name="R3Trace",
        commands=commands,
        loop=loop,
        loop_thread=running,
        request_exit=request_exit,
        exits=exits,
        asked=asked,
    )
    loop.call_soon_threadsafe(loop.stop)
    running.join(TIMEOUT_SECONDS)
    loop.close()


def test_winsparkle_is_given_the_apps_details_its_feed_and_its_key_then_started(
    winsparkle_dll: FakeWinSparkle, app: SimpleNamespace
):
    winsparkle.start(app)  # pyright: ignore[reportArgumentType]
    # str reaches C as a wide string and bytes as a char one, as each function reads.
    assert winsparkle_dll.calls[:3] == [
        ("win_sparkle_set_app_details", (AUTHOR, "R3Trace", __version__)),
        ("win_sparkle_set_appcast_url", (winsparkle.FEED.encode(),)),
        (FakeWinSparkle.SET_KEY, (winsparkle.PUBLIC_KEY.encode(),)),
    ]
    then = [name for name, _ in winsparkle_dll.calls[3:]]
    assert then == [FakeWinSparkle.SET_QUIT, "win_sparkle_init"]


def test_with_winsparkle_the_help_menu_checks_for_updates_right_after_about(
    winsparkle_dll: FakeWinSparkle, app: SimpleNamespace
):
    winsparkle.start(app)  # pyright: ignore[reportArgumentType]
    about, command = app.commands.values()
    assert command.text == "Check for Updates…"
    placement = (command.group, command.section, command.order)
    assert placement == (toga.Group.HELP, about.section, about.order + 1)
    command.action(command)
    assert winsparkle_dll.calls[-1] == ("win_sparkle_check_update_with_ui", ())


def test_asked_to_quit_for_an_update_on_winsparkles_thread_the_app_quits_on_its_loops(
    winsparkle_dll: FakeWinSparkle, app: SimpleNamespace
):
    winsparkle.start(app)  # pyright: ignore[reportArgumentType]
    threading.Thread(target=winsparkle_dll.ask_to_quit).start()
    assert app.asked.wait(TIMEOUT_SECONDS)
    assert app.exits == [app.loop_thread]


def test_asked_to_quit_for_an_update_the_app_sets_a_timer_that_ends_a_stuck_process(
    winsparkle_dll: FakeWinSparkle,
    app: SimpleNamespace,
    timers: list[FakeTimer],
    monkeypatch: pytest.MonkeyPatch,
):
    exits: list[int] = []
    monkeypatch.setattr(os, "_exit", exits.append)
    winsparkle.start(app)  # pyright: ignore[reportArgumentType]
    assert timers == []
    winsparkle_dll.ask_to_quit()
    (timer,) = timers
    assert (timer.started, timer.daemon) == (True, True)
    assert QUIT_SECONDS < timer.interval < INSTALLER_AT_FILES_SECONDS
    assert exits == []
    timer.function(*timer.args)
    assert exits == [0]


def test_once_winsparkle_has_started_the_app_logs_that_its_updater_started(
    winsparkle_dll: FakeWinSparkle,
    app: SimpleNamespace,
    caplog: pytest.LogCaptureFixture,
):
    with caplog.at_level(logging.INFO, logger="r3trace"):
        winsparkle.start(app)  # pyright: ignore[reportArgumentType]
    records = [(r.levelname, r.getMessage()) for r in caplog.records]
    assert records == [("INFO", STARTED)]


def warned(caplog: pytest.LogCaptureFixture) -> str:
    """The one line the app logged, a warning: so not that its updater started."""
    ((level, message),) = [(r.levelname, r.getMessage()) for r in caplog.records]
    assert level == "WARNING"
    return message


def test_an_app_with_no_winsparkle_dll_runs_without_updates_and_logs_why(
    app: SimpleNamespace, caplog: pytest.LogCaptureFixture
):
    # No fake DLL beside the app: ctypes looks for a real one, which no system has.
    with caplog.at_level(logging.INFO, logger="r3trace"):
        winsparkle.start(app)  # pyright: ignore[reportArgumentType]
    assert list(app.commands) == [FakeCommand.ABOUT]
    message = warned(caplog)
    assert message.startswith("WinSparkle.dll didn't load (")
    assert message.endswith(f"): {updates.NO_UPDATES}.")


def test_an_app_whose_winsparkle_refuses_its_key_runs_without_updates_and_logs_why(
    winsparkle_dll: FakeWinSparkle,
    app: SimpleNamespace,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
):
    monkeypatch.setattr(FakeWinSparkle, "refuses_key", True)
    with caplog.at_level(logging.INFO, logger="r3trace"):
        winsparkle.start(app)  # pyright: ignore[reportArgumentType]
    assert list(app.commands) == [FakeCommand.ABOUT]
    assert ("win_sparkle_init", ()) not in winsparkle_dll.calls
    refused = f"WinSparkle.dll takes no key {winsparkle.PUBLIC_KEY}"
    assert warned(caplog) == f"{refused}: {updates.NO_UPDATES}."


def test_the_windows_app_trusts_the_key_the_mac_apps_updates_are_signed_with(
    mac_info: dict[str, Any],
):
    assert winsparkle.PUBLIC_KEY == mac_info["SUPublicEDKey"]


def test_the_windows_apps_feed_is_beside_the_mac_apps_on_the_latest_release(
    mac_info: dict[str, Any],
):
    mac_feed = "/appcast.xml"
    assert mac_info["SUFeedURL"].startswith("https://")
    assert mac_info["SUFeedURL"].endswith(mac_feed)
    beside = mac_info["SUFeedURL"].removesuffix(mac_feed)
    assert winsparkle.FEED == f"{beside}/appcast-windows.xml"
