import ctypes
import sys
import tomllib
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

from r3trace.app import winsparkle
from r3trace.app.server import KEY_VARIABLES
from tests.fakes import (
    FakeNSPoint,
    FakeObjC,
    FakeObjCProperty,
    FakeWinSparkle,
    fake_ns_make_rect,
)

PYPROJECT = Path(__file__).parents[2] / "pyproject.toml"


# In place of the root's: no fake model or recorded resend waits, as the server's
# tests need the real ones.
@pytest.fixture(autouse=True)
def _isolated(monkeypatch: pytest.MonkeyPatch, isolated_r3trace: None) -> None:
    for variable in KEY_VARIABLES.values():
        monkeypatch.delenv(variable, raising=False)


@pytest.fixture
def objc(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> FakeObjC:
    """The Mac app's Objective-C runtime, through rubicon.objc, Toga's bridge to it,
    which only the Mac app has: its bundle's Frameworks folder has no Sparkle."""
    runtime = FakeObjC(tmp_path / "Frameworks")
    bridge = ModuleType("rubicon.objc")
    vars(bridge).update(
        ObjCClass=runtime.ObjCClass,
        ObjCInstance=object,
        NSPoint=FakeNSPoint,
        NSMakeRect=fake_ns_make_rect,
        objc_method=lambda method: method,
        objc_property=lambda *types, **options: FakeObjCProperty(),
    )
    monkeypatch.setitem(sys.modules, "rubicon", ModuleType("rubicon"))
    monkeypatch.setitem(sys.modules, "rubicon.objc", bridge)
    return runtime


@pytest.fixture
def mac_info() -> dict[str, Any]:
    """What pyproject.toml adds to the Mac app's Info.plist: Sparkle's feed and the
    key that signs both apps' updates among it."""
    config = tomllib.loads(PYPROJECT.read_text(encoding="utf-8"))
    return config["tool"]["briefcase"]["app"]["r3trace"]["macOS"]["info"]


@pytest.fixture
def winsparkle_dll(monkeypatch: pytest.MonkeyPatch) -> FakeWinSparkle:
    """The WinSparkle.dll beside the Windows app, which ctypes loads by its name; any
    other library loads as it does."""
    beside_the_app = FakeWinSparkle()
    load = ctypes.CDLL

    def load_library(name: str, *args: Any, **options: Any) -> Any:
        if name == winsparkle.DLL:
            return beside_the_app
        return load(name, *args, **options)

    monkeypatch.setattr(ctypes, "CDLL", load_library)
    return beside_the_app
