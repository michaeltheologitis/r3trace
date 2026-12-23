import base64
import contextlib
import ctypes
import io
import json
import os
import re
import shlex
import shutil
import signal
import socket
import subprocess
import sys
import threading
import time
from collections.abc import Iterator
from pathlib import Path

import httpx2
import litellm
import pytest

from r3trace import settings
from r3trace.app.server import (
    APP_KEY_SERVICE,
    FORCED_EXIT_CODE,
    LOGS_DIR,
    MAC_APP_KEY_SERVICE,
    QUIT_SECONDS,
)
from r3trace.cli import _windows_quoted, build_parser, main
from r3trace.config import PROMPT_STAGES, load_config
from r3trace.documents import read_documents
from r3trace.runs import run_lock
from tests.fakes import (
    ANSWERING,
    CAFETERIA,
    EASTFIELD,
    KEYRING_FILE,
    NORTHGATE,
    RIVERSIDE,
    a_parse_citation_short,
    bad_key,
    failing_once,
    in_json,
    predating_resume,
    reading,
    reading_moved_prompts,
    skipping,
)

REPO = Path(__file__).resolve().parents[1]
MEMOS = REPO / "examples" / "memos"
ANSWER = "; ".join(memo.splitlines()[0] for memo in read_documents(MEMOS).values())
QWEN = "hosted_vllm/Qwen/Qwen3.5-35B-A3B"
KEY = "not-a-real-key-q7RkT2mXv9LpA4sW"
GATEWAY = "https://gateway.example"
MASKED_HEADER = {"extra_headers": {"Authorization": "REDACTED"}}
APP_MODULES = ("starlette", "uvicorn", "platformdirs", "keyring")
# Far longer than the app takes to print its two lines, which it does before serving.
LAUNCH_SECONDS = 30
# r3trace app whose model calls say so on stdout, in one write, then never return.
NEVER_ANSWERING_APP = """
import sys, threading
import litellm
from r3trace.cli import main

def never_answers(**request):
    sys.stdout.write("a model call\\n")
    sys.stdout.flush()
    threading.Event().wait()

litellm.completion = never_answers
sys.exit(main(sys.argv[1:]))
"""
MODEL_CALLED = "a model call\n"
# Two documents, so their calls run on the document threads Python's exit joins.
NEVER_ANSWERED_RUN = {
    "question": "Which memo?",
    "model": "openai/never-answers",
    "documents": ["A memo.", "Another memo."],
}
CUT_OFF = "r3trace app: quitting, cutting off 1 run(s) or ask(s) still going"
# What uvicorn prints as its grace runs out on an open stream, which reads as a crash.
CRASH_SIGNS = ("Traceback", "CancelledError", "timeout graceful shutdown exceeded")
# Room past QUIT_SECONDS for a slow runner, and far short of the old 60 s wait.
QUIT_BOUND_SECONDS = QUIT_SECONDS + 3
NO_APP_EXTRA = (
    'r3trace: the app needs its extra: uv tool install "r3trace[app]" '
    '(or pip install "r3trace[app]")\n'
)
# By these the shell that started the tests would change what the command line writes.
SHELL_VARIABLES = ("MSYSTEM", "PYTHONIOENCODING")
# What Python before 3.15 writes a pipe or a file in on a Western European Windows.
WINDOWS_CODE_PAGE = "cp1252"
# What a Western European console is written in under PYTHONLEGACYWINDOWSSTDIO.
LEGACY_CONSOLE_CODE_PAGE = "cp850"
# Words a command to carry on may hold, each with how it pastes into a Windows shell.
WINDOWS_WORDS = [
    (r"C:\logs\run", r"C:\logs\run"),
    (r"C:\run logs\today", r'"C:\run logs\today"'),
    ("C:\\run logs\\", '"C:\\run logs\\\\"'),
    (r"C:\R&D", r'"C:\R&D"'),
    ("C:\\a&b\\", '"C:\\a&b\\\\"'),
    ("https://gw.example/v1?a=1&b=2", '"https://gw.example/v1?a=1&b=2"'),
    ("a^b", '"a^b"'),
    ("(old)|new", '"(old)|new"'),
]
# A program that prints the arguments it was started with.
PRINTS_ITS_ARGUMENTS = "import json, sys; print(json.dumps(sys.argv[1:]))"


def r3trace(*argv: str) -> int:
    """The exit code ``r3trace <argv>`` would leave, argparse's included."""
    try:
        return main(list(argv))
    except SystemExit as exit:
        return exit.code


def path_after(prefix: str, stderr: str) -> Path:
    """The path on the stderr line that starts with ``prefix``."""
    line = re.search(rf"^{re.escape(prefix)}(.+)$", stderr, re.MULTILINE)
    return Path(line.group(1))


@pytest.fixture(autouse=True)
def no_shell_variables(monkeypatch):
    for variable in SHELL_VARIABLES:
        monkeypatch.delenv(variable, raising=False)


@pytest.fixture
def windows(monkeypatch):
    """The command line as it behaves on Windows, on any system."""
    monkeypatch.setattr("r3trace.cli._WINDOWS", True)


def piped(encoding: str, errors: str = "strict") -> io.TextIOWrapper:
    """A stream as Python opens one on a pipe or a file, writing ``encoding``."""
    return io.TextIOWrapper(io.BytesIO(), encoding=encoding, errors=errors)


def written(stream: io.TextIOWrapper) -> bytes:
    stream.flush()
    return stream.buffer.getvalue()


@pytest.fixture
def answering(answering_llm, monkeypatch):
    monkeypatch.setattr(litellm, "completion", answering_llm)
    return answering_llm


@pytest.fixture
def scripted(llm, monkeypatch):
    monkeypatch.setattr(litellm, "completion", llm)
    return llm


def test_a_run_prints_the_answer_alone_on_stdout(answering, capsys):
    assert r3trace("run", "Who?", str(MEMOS), "--summary-rounds", "1") == 0
    out, err = capsys.readouterr()
    assert out == f"{ANSWER}\n"
    assert "5 document(s) · default[model=gpt-6-luna,rounds=1," in err
    assert (path_after("artifacts: ", err) / "manifest.json").is_file()


def test_on_windows_a_run_prints_its_answer_in_utf8_where_the_code_page_would_not(
    answering, windows, tmp_path, monkeypatch
):
    memo = tmp_path / "tokyo.txt"
    memo.write_text("東京 ≈ two sites → one memo\n", encoding="utf-8")
    stdout = piped(WINDOWS_CODE_PAGE)
    monkeypatch.setattr(sys, "stdout", stdout)
    assert r3trace("run", "Who?", str(memo)) == 0
    answer = f"東京 ≈ two sites → one memo{os.linesep}"
    assert written(stdout).decode("utf-8") == answer


def test_on_windows_stderr_writes_utf8_what_the_code_page_would_escape(
    windows, monkeypatch
):
    stderr = piped(WINDOWS_CODE_PAGE, errors="backslashreplace")
    monkeypatch.setattr(sys, "stderr", stderr)
    assert r3trace("resume", "東京", str(MEMOS)) == 2
    refusal = f"東京 is not a run folder: it has no manifest.json.{os.linesep}"
    assert written(stderr).decode("utf-8").endswith(refusal)


def test_on_windows_stderr_still_escapes_a_name_that_no_encoding_writes(
    windows, monkeypatch
):
    stderr = piped(WINDOWS_CODE_PAGE, errors="backslashreplace")
    monkeypatch.setattr(sys, "stderr", stderr)
    # A file name's byte that is not UTF-8 reaches Python as half a surrogate pair.
    assert r3trace("resume", "caf\udce9", str(MEMOS)) == 2
    refusal = f"caf\\udce9 is not a run folder: it has no manifest.json.{os.linesep}"
    assert written(stderr).decode("utf-8").endswith(refusal)


@pytest.mark.parametrize(
    ("on_windows", "variables"),
    [(False, {}), (True, {"PYTHONIOENCODING": WINDOWS_CODE_PAGE})],
    ids=["off Windows", "PYTHONIOENCODING chose it"],
)
def test_a_stream_keeps_its_encoding(monkeypatch, on_windows, variables):
    monkeypatch.setattr("r3trace.cli._WINDOWS", on_windows)
    for name, value in variables.items():
        monkeypatch.setenv(name, value)
    stderr = piped(WINDOWS_CODE_PAGE)
    monkeypatch.setattr(sys, "stderr", stderr)
    assert r3trace("resume", "café", str(MEMOS)) == 2
    assert "café is not a run folder".encode(WINDOWS_CODE_PAGE) in written(stderr)


def test_on_windows_a_console_keeps_its_encoding(windows, monkeypatch):
    stderr = io.TextIOWrapper(io.BytesIO(), encoding=LEGACY_CONSOLE_CODE_PAGE)
    monkeypatch.setattr(stderr.buffer, "isatty", lambda: True)
    monkeypatch.setattr(sys, "stderr", stderr)
    assert r3trace("resume", "café", str(MEMOS)) == 2
    refusal = "café is not a run folder".encode(LEGACY_CONSOLE_CODE_PAGE)
    assert refusal in written(stderr)


def test_a_run_that_skipped_says_what_in_one_line_after_the_answer(answering, capsys):
    skipping(answering, EASTFIELD)
    assert r3trace("run", "Who?", str(MEMOS)) == 0
    out, err = capsys.readouterr()
    assert out == f"{ANSWER.replace(f'{EASTFIELD}; ', '')}\n"
    run_dir = path_after("artifacts: ", err)
    assert err.splitlines()[-1] == (
        "2 skipped: relevance round 2 of 03_riverside.txt (output context length), "
        f"parsing of 02_eastfield.txt (schema error). See {run_dir / 'skipped.json'}"
    )
    assert len(json.loads((run_dir / "skipped.json").read_text())) == 2


def test_the_skip_line_names_the_first_three_and_counts_the_rest(answering, capsys):
    skipping(answering, NORTHGATE, EASTFIELD, CAFETERIA)
    assert r3trace("run", "Who?", str(MEMOS)) == 0
    err = capsys.readouterr().err
    run_dir = path_after("artifacts: ", err)
    assert err.splitlines()[-1] == (
        "4 skipped: relevance round 2 of 03_riverside.txt (output context length), "
        "parsing of 01_northgate.txt (schema error), parsing of 02_eastfield.txt "
        f"(schema error) and 1 more. See {run_dir / 'skipped.json'}"
    )


def test_a_run_that_skipped_nothing_says_nothing_of_skips(answering, capsys):
    assert r3trace("run", "Who?", str(MEMOS)) == 0
    assert not re.search(r"^\d+ skipped: ", capsys.readouterr().err, re.MULTILINE)


def test_the_flags_override_the_config_and_show_in_the_label(answering, capsys):
    argv = ["--model", QWEN, "--summary-rounds", "1", "--reasoning", "coding"]
    assert r3trace("run", "Who?", str(MEMOS), *argv) == 0
    out, err = capsys.readouterr()
    assert out == f"{ANSWER}\n"
    assert "default[model=Qwen3.5-35B-A3B,rounds=1,reasoning=coding," in err
    assert {r["model"] for r in answering.requests} == {QWEN}
    [turn] = answering.requests_for("reasoning")
    assert "final_answer(" in turn["messages"][0]["content"]


def test_the_evidence_level_flag_reaches_the_config_and_the_label(answering, capsys):
    argv = ["--summary-rounds", "1", "--evidence-level", "document"]
    assert r3trace("run", "Who?", str(MEMOS), *argv) == 0
    out, err = capsys.readouterr()
    assert out == f"{ANSWER}\n"
    assert (
        "default[model=gpt-6-luna,rounds=1,reasoning=direct,evidence=document," in err
    )
    manifest = json.loads(
        (path_after("artifacts: ", err) / "manifest.json").read_text()
    )
    assert manifest["config"]["evidence_level"] == "document"


def finished_run(capsys) -> Path:
    """The folder of a finished ``r3trace run`` over the memos."""
    assert r3trace("run", "Who?", str(MEMOS), "--summary-rounds", "1") == 0
    return path_after("artifacts: ", capsys.readouterr().err)


def test_a_run_records_each_document_by_its_file_name(answering, capsys):
    run_dir = finished_run(capsys)
    names = json.loads((run_dir / "names.json").read_text())
    assert list(names.values()) == sorted(path.name for path in MEMOS.iterdir())


def as_written_before_ids(run_dir: Path) -> None:
    (run_dir / "ids.json").unlink()


def pinning_a_missing_prompt(run_dir: Path) -> None:
    manifest = json.loads((run_dir / "manifest.json").read_text())
    manifest["config"]["prompts"]["reasoning/coding"] = "v9"
    (run_dir / "manifest.json").write_text(json.dumps(manifest))


def test_ask_prints_a_new_answer_and_where_its_artifacts_are(answering, capsys):
    run_dir = finished_run(capsys)
    assert r3trace("ask", str(run_dir), "Who else?", "--model", QWEN) == 0
    out, err = capsys.readouterr()
    assert out == f"{ANSWER}\n"
    folder = path_after("artifacts: ", err)
    assert folder.parent == run_dir / "asks"
    assert (folder / "manifest.json").is_file()
    asked = answering.requests[-1]
    assert asked["model"] == QWEN
    assert "Who else?" in asked["messages"][1]["content"]


@pytest.mark.parametrize(
    ("change", "message"),
    [
        (
            as_written_before_ids,
            "as a run folder: FileNotFoundError",
        ),
        (
            pinning_a_missing_prompt,
            "No prompt for stage 'reasoning/coding' version 'v9'",
        ),
        (
            in_json("structuring/parsing/result.json", a_parse_citation_short),
            "as a run folder: ValueError: zip() argument 2 is shorter than argument 1",
        ),
    ],
    ids=["older-r3trace", "missing-prompt", "a-parse-citation-short"],
)
def test_ask_over_a_run_folder_it_cannot_use_exits_2_in_one_line(
    answering, capsys, change, message
):
    run_dir = finished_run(capsys)
    change(run_dir)
    sent = len(answering.requests)
    assert r3trace("ask", str(run_dir), "Who else?") == 2
    err = capsys.readouterr().err
    assert err.startswith("r3trace: ")
    assert message in err
    assert err.count("\n") == 1
    assert len(answering.requests) == sent
    assert not (run_dir / "asks").exists()


def test_an_ask_with_a_refused_override_exits_2_in_one_line_and_makes_no_folder(
    answering, capsys
):
    run_dir = finished_run(capsys)
    sent = len(answering.requests)
    assert r3trace("ask", str(run_dir), "Who else?", "--model", "") == 2
    assert capsys.readouterr().err == (
        "r3trace: override: `model=''`: String should have at least 1 character.\n"
    )
    assert len(answering.requests) == sent
    assert not (run_dir / "asks").exists()


def saving_params(run_dir: Path, params: dict) -> None:
    """Rewrite ``run_dir``'s manifest as it would be with ``params`` saved."""
    manifest = json.loads((run_dir / "manifest.json").read_text())
    manifest["config"]["params"] = params
    (run_dir / "manifest.json").write_text(json.dumps(manifest))


def test_an_ask_that_would_send_a_masked_param_exits_2_in_one_line_and_makes_no_folder(
    answering, capsys
):
    run_dir = finished_run(capsys)
    saving_params(run_dir, MASKED_HEADER)
    sent = len(answering.requests)
    assert r3trace("ask", str(run_dir), "Who else?") == 2
    assert capsys.readouterr().err == (
        "r3trace: REDACTED, the mask a run's manifest saves in place of a credential, "
        "would be sent: pass --api-key or --base-url in place of a masked `api_key` or "
        "`api_base`, or ask with another --model, which sends none of the run's "
        "params. Masked params: `extra_headers.Authorization`.\n"
    )
    assert len(answering.requests) == sent
    assert not (run_dir / "asks").exists()


@pytest.mark.parametrize(
    ("saved", "option", "sent"),
    [
        ({"api_key": "REDACTED"}, ["--api-key", KEY], {"api_key": KEY}),
        (
            {"api_base": "https://REDACTED@gateway.example"},
            ["--base-url", GATEWAY],
            {"api_base": GATEWAY},
        ),
        (MASKED_HEADER, ["--model", QWEN], {"extra_headers": None}),
    ],
    ids=["api-key", "base-url", "another-model"],
)
def test_an_ask_over_a_masked_param_sends_what_the_option_its_refusal_names_gives(
    answering, capsys, saved, option, sent
):
    run_dir = finished_run(capsys)
    saving_params(run_dir, saved)
    assert r3trace("ask", str(run_dir), "Who else?", *option) == 0
    asked = answering.requests[-1]
    assert {name: asked.get(name) for name in sent} == sent


def test_a_failed_ask_exits_1_and_points_at_its_partial_artifacts(answering, capsys):
    run_dir = finished_run(capsys)
    down = litellm.APIConnectionError("provider down", llm_provider="openai", model="m")
    answering.answers(reasoning=down)
    assert r3trace("ask", str(run_dir), "Who else?") == 1
    err = capsys.readouterr().err
    folder = path_after("artifacts: ", err)
    assert path_after("r3trace: partial artifacts in ", err) == folder
    assert "provider down" in (folder / "reasoning" / "error.txt").read_text()


def test_ask_over_a_folder_that_is_not_a_run_exits_2_in_one_line(
    scripted, tmp_path, capsys
):
    assert r3trace("ask", str(tmp_path), "Who?") == 2
    assert capsys.readouterr().err == (
        f"r3trace: {tmp_path} is not a run folder: it has no manifest.json.\n"
    )
    assert scripted.requests == []


def test_seed_is_not_an_option(scripted, capsys):
    assert r3trace("run", "Who?", str(MEMOS), "--seed", "7") == 2
    assert "unrecognized arguments: --seed" in capsys.readouterr().err
    assert scripted.requests == []


def test_a_source_that_matches_nothing_exits_2_and_says_so(scripted, capsys):
    assert r3trace("run", "Who?", "./reports") == 2
    assert capsys.readouterr().err == "r3trace: No documents found at './reports'.\n"
    assert scripted.requests == []


def test_sources_that_are_all_empty_exit_2(scripted, tmp_path, capsys):
    (tmp_path / "empty.txt").write_text("  \n")
    assert r3trace("run", "Who?", str(tmp_path / "empty.txt")) == 2
    assert "r3trace: no documents to read" in capsys.readouterr().err
    assert scripted.requests == []


@pytest.mark.parametrize("option", ["--config", "--reasoning", "--evidence-level"])
def test_a_usage_error_exits_2(scripted, capsys, option):
    assert r3trace("run", "Who?", str(MEMOS), option, "nope") == 2
    assert "invalid choice: 'nope'" in capsys.readouterr().err
    assert scripted.requests == []


def test_a_provider_failure_exits_1_and_points_at_the_partial_artifacts(
    scripted, capsys
):
    down = litellm.APIConnectionError("provider down", llm_provider="openai", model="m")
    scripted.answers(relevance=down)
    assert r3trace("run", "Who?", str(MEMOS)) == 1
    err = capsys.readouterr().err
    assert (
        "r3trace: APIConnectionError: litellm.APIConnectionError: provider down" in err
    )
    partial = path_after("r3trace: partial artifacts in ", err)
    assert partial == path_after("artifacts: ", err)
    assert err.count("partial artifacts") == 1
    assert (partial / "manifest.json").is_file()
    assert "provider down" in (partial / "relevance" / "error.txt").read_text()


def test_a_config_pinning_a_missing_prompt_exits_2_before_any_request(
    scripted, configs, tmp_path, capsys
):
    prompts = {**dict.fromkeys(PROMPT_STAGES, "v1"), "reasoning/coding": "v9"}
    configs(exp={"model": "openai/m", "prompts": prompts})
    assert r3trace("run", "Who?", str(MEMOS), "--config", "exp") == 2
    err = capsys.readouterr().err
    assert err.startswith(
        "r3trace: No prompt for stage 'reasoning/coding' version 'v9'"
    )
    assert err.count("\n") == 1
    assert scripted.requests == []
    assert not (tmp_path / "logs").exists()


def test_a_config_pinning_a_stage_r3trace_does_not_have_exits_2_in_one_line(
    scripted, configs, capsys
):
    prompts = {**dict.fromkeys(PROMPT_STAGES, "v1"), "relevance": "v1"}
    configs(old={"model": "openai/m", "prompts": prompts})
    assert r3trace("run", "Who?", str(MEMOS), "--config", "old") == 2
    assert capsys.readouterr().err == (
        "r3trace: config 'old': `prompts.relevance`: Input should be "
        "'relevance/first-round', 'relevance/later-rounds', 'structuring/schema', "
        "'structuring/parsing', 'reasoning/direct', 'reasoning/coding', 'claims', "
        "'linking' or 'answerable'.\n"
    )
    assert scripted.requests == []


def test_a_config_naming_a_reasoning_path_r3trace_does_not_have_exits_2_in_one_line(
    scripted, configs, capsys
):
    prompts = dict.fromkeys(PROMPT_STAGES, "v1")
    configs(bad={"model": "openai/m", "reasoning": "agent", "prompts": prompts})
    assert r3trace("run", "Who?", str(MEMOS), "--config", "bad") == 2
    assert capsys.readouterr().err == (
        "r3trace: config 'bad': `reasoning='agent'`: Input should be 'direct' or "
        "'coding'.\n"
    )
    assert scripted.requests == []


@pytest.mark.parametrize("yaml", [f"params: {{api_key: {KEY}", f"- api_key: {KEY}"])
def test_an_unreadable_config_exits_2_without_echoing_its_contents(
    scripted, tmp_path, capsys, yaml
):
    folder = tmp_path / "configs"
    folder.mkdir()
    (folder / "bad.yaml").write_text(yaml)
    assert r3trace("run", "Who?", str(MEMOS), "--config", "bad") == 2
    out, err = capsys.readouterr()
    assert out == ""
    assert err.startswith("r3trace: config 'bad'") and err.count("\n") == 1
    assert "Traceback" not in err and KEY not in err
    assert scripted.requests == []


def test_an_interrupt_exits_130_and_says_how_to_carry_on(scripted, capsys):
    scripted.replies(KeyboardInterrupt())
    source = str(MEMOS / "01_northgate.txt")
    assert r3trace("run", "Who?", source) == 130
    err = capsys.readouterr().err
    run_dir = path_after("artifacts: ", err)
    assert err.endswith(f"r3trace: interrupted.\n{carrying_on(run_dir, source)}\n")


def test_no_artifacts_writes_no_run_folder(answering, tmp_path, capsys):
    argv = ["--summary-rounds", "1", "--no-artifacts"]
    assert r3trace("run", "Who?", str(MEMOS), *argv) == 0
    assert "artifacts:" not in capsys.readouterr().err
    assert list(tmp_path.iterdir()) == []


def test_logs_dir_chooses_where_the_run_folder_goes(answering, tmp_path, capsys):
    out = tmp_path / "out"
    argv = ["--summary-rounds", "1", "--logs-dir", str(out)]
    assert r3trace("run", "Who?", str(MEMOS), *argv) == 0
    run_dir = path_after("artifacts: ", capsys.readouterr().err)
    assert run_dir.parent == out
    assert (run_dir / "manifest.json").is_file()


@pytest.mark.parametrize("workers", [1, 2])
def test_doc_workers_bounds_how_many_documents_are_read_at_once(answering, workers):
    def slow_note(request) -> str:
        time.sleep(0.2)
        return "a note"

    answering.answers(relevance=slow_note)
    argv = ["--summary-rounds", "1", "--doc-workers", str(workers)]
    assert r3trace("run", "Who?", str(MEMOS), *argv) == 0
    assert answering.peak_in_flight == workers


@pytest.mark.parametrize(
    ("argv", "env", "stderr"),
    [
        (
            ["--doc-workers", "0"],
            {},
            "r3trace: --doc-workers must be >= 1, got 0.\n",
        ),
        (
            [],
            {"R3TRACE_DOC_WORKERS": "0"},
            "r3trace: R3TRACE_DOC_WORKERS must be >= 1, got 0.\n",
        ),
        (
            [],
            {"R3TRACE_DOC_WORKERS": "abc"},
            "r3trace: R3TRACE_DOC_WORKERS must be an integer >= 1, got 'abc'.\n",
        ),
        (
            [],
            {"R3TRACE_LOG_LEVEL": "loud"},
            "r3trace: R3TRACE_LOG_LEVEL must be a level name such as INFO, got 'loud'.\n",
        ),
    ],
    ids=["flag-below-one", "variable-below-one", "variable-not-int", "bad-level"],
)
@pytest.mark.parametrize(
    "command", [["run", "Who?"], ["resume", "./no-run"]], ids=["run", "resume"]
)
def test_a_bad_setting_exits_2_naming_it_before_any_document_is_read(
    scripted, tmp_path, capsys, monkeypatch, command, argv, env, stderr
):
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    assert r3trace(*command, "./missing", *argv) == 2
    assert capsys.readouterr().err == stderr
    assert scripted.requests == []
    assert list(tmp_path.iterdir()) == []


def test_a_cap_that_is_not_an_integer_exits_2_without_a_traceback(
    scripted, tmp_path, capsys, monkeypatch
):
    monkeypatch.setattr(settings, "SCHEMA_MAX_ATTEMPTS", "3")
    assert r3trace("run", "Who?", str(MEMOS)) == 2
    err = capsys.readouterr().err
    assert err == "r3trace: SCHEMA_MAX_ATTEMPTS must be an integer >= 1, got '3'.\n"
    assert scripted.requests == []
    assert list(tmp_path.iterdir()) == []


def test_verbose_streams_stage_progress_to_stderr(answering, capsys):
    assert r3trace("run", "Who?", str(MEMOS), "--summary-rounds", "1", "-v") == 0
    out, err = capsys.readouterr()
    assert out == f"{ANSWER}\n"
    assert "stage 1/3" in err
    assert "stage 3/3" in err


def test_a_failed_run_shows_no_key_on_stderr(answering, capsys):
    bad_key = litellm.AuthenticationError(
        f"Incorrect API key provided: {KEY}", llm_provider="openai", model="m"
    )
    answering.answers(relevance=bad_key)
    assert r3trace("run", "Who?", str(MEMOS), "--api-key", KEY, "-v") == 1
    err = capsys.readouterr().err
    assert "r3trace: AuthenticationError: " in err
    assert "Incorrect API key provided: REDACTED" in err
    assert KEY not in err


@pytest.mark.parametrize(
    ("params", "shown"),
    [
        (
            {"extra_headers": {"Authorization": f"Bearer {KEY}"}},
            "params={extra_headers={'Authorization': 'REDACTED'}}",
        ),
        (
            {"vertex_credentials": {"private_key": f"-----BEGIN KEY-----\n{KEY}\n"}},
            "params={vertex_credentials={'private_key': 'REDACTED'}}",
        ),
        (
            {"metadata": {"langfuse_secret_key": KEY}},
            "params={metadata={'langfuse_secret_key': 'REDACTED'}}",
        ),
    ],
    ids=["header", "escaped-in-the-label", "callback-key-in-metadata"],
)
def test_a_run_shows_its_label_with_the_credentials_in_its_params_masked(
    answering, configs, capsys, params, shown
):
    default = load_config().model_dump(exclude={"name", "overrides"})
    configs(keyed={**default, "params": params})
    assert r3trace("run", "Who?", str(MEMOS), "--config", "keyed") == 0
    err = capsys.readouterr().err
    assert shown in err
    assert KEY not in err


@pytest.mark.parametrize(
    "argv",
    [["run", "Who?", "./missing"], ["ask", "./missing", "Who?"]],
    ids=["run", "ask"],
)
def test_a_refused_setting_that_quotes_a_key_shows_it_masked(
    scripted, capsys, monkeypatch, argv
):
    monkeypatch.setenv("OPENAI_API_KEY", KEY)
    monkeypatch.setenv("R3TRACE_DOC_WORKERS", KEY)
    assert r3trace(*argv) == 2
    assert capsys.readouterr().err == (
        "r3trace: R3TRACE_DOC_WORKERS must be an integer >= 1, got 'REDACTED'.\n"
    )


def test_r3trace_and_its_cli_import_none_of_the_apps_dependencies():
    imports = (
        "import sys, r3trace, r3trace.cli; r3trace.cli.build_parser(); "
        f"print(sorted(set({APP_MODULES!r}) & set(sys.modules)))"
    )
    loaded = subprocess.run(
        [sys.executable, "-c", imports], capture_output=True, text=True, check=True
    )
    assert loaded.stdout == "[]\n"


def unimportable(monkeypatch: pytest.MonkeyPatch, *packages: str) -> None:
    """As if ``packages`` were not installed and ``r3trace.app`` not yet imported: no
    module of theirs imports, cached or not."""
    for name in [*packages, *sys.modules]:
        if any(name == p or name.startswith(f"{p}.") for p in packages):
            monkeypatch.setitem(sys.modules, name, None)
    for name in ("r3trace.app", "r3trace.app.server"):
        monkeypatch.delitem(sys.modules, name, raising=False)


def test_the_app_without_its_extra_says_how_to_get_it_and_exits_1(monkeypatch, capsys):
    unimportable(monkeypatch, *APP_MODULES)
    assert r3trace("app", "--no-browser") == 1
    assert capsys.readouterr().err == NO_APP_EXTRA


def test_a_missing_module_of_r3traces_own_is_raised_not_blamed_on_the_extra(
    monkeypatch, capsys
):
    unimportable(monkeypatch, "r3trace.runs")
    with pytest.raises(ModuleNotFoundError, match="r3trace.runs"):
        r3trace("app", "--no-browser")
    assert capsys.readouterr().err == ""


@pytest.mark.allow_hosts(["127.0.0.1"])
def test_the_app_on_a_busy_port_says_so_in_one_line_and_exits_2(capsys):
    with socket.create_server(("127.0.0.1", 0)) as taken:
        port = taken.getsockname()[1]
        # The system's own words for a port that is taken.
        with pytest.raises(OSError) as busy:
            socket.create_server(("127.0.0.1", port))
        assert r3trace("app", "--no-browser", "--port", str(port)) == 2
    err = capsys.readouterr().err
    assert err.startswith(f"r3trace: can't listen on port {port}: ")
    assert busy.value.strerror in err
    assert err.count("\n") == 1


def test_python_m_r3trace_is_the_command_line(monkeypatch):
    # The same width for both, which argparse wraps the help to.
    monkeypatch.setenv("COLUMNS", "100")
    shown = subprocess.run(
        [sys.executable, "-m", "r3trace", "--help"],
        capture_output=True,
        text=True,
        check=True,
    )
    assert shown.stdout == build_parser().format_help()


@pytest.mark.parametrize(
    ("variable", "flag", "runs"),
    [
        (None, None, LOGS_DIR),
        ("from-variable", None, "from-variable"),
        ("from-variable", "from-flag", "from-flag"),
    ],
    ids=["user-data", "r3trace-logs-dir", "logs-dir-flag"],
)
def test_the_app_says_where_its_runs_go(monkeypatch, variable, flag, runs):
    if variable is not None:
        monkeypatch.setenv("R3TRACE_LOGS_DIR", variable)
    flags = [] if flag is None else ["--logs-dir", flag]
    app = subprocess.Popen(
        [sys.executable, "-m", "r3trace.cli", "app", "--no-browser", *flags],
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        text=True,
    )
    # A line it never prints then reads as the end of its output, not as a hang.
    watchdog = threading.Timer(LAUNCH_SECONDS, app.kill)
    watchdog.start()
    try:
        url, where = app.stdout.readline(), app.stdout.readline()
    finally:
        watchdog.cancel()
        app.kill()
        app.wait()
    assert url.startswith("r3trace app: http://127.0.0.1:")
    assert where == f"r3trace app: runs go to {runs}\n"


@contextlib.contextmanager
def started_app(*program: str, logs_dir: Path) -> Iterator[subprocess.Popen[str]]:
    """``r3trace app``, as ``program`` runs it, serving without a browser: killed on
    leaving, or after ``LAUNCH_SECONDS``, so that a hang fails the test."""
    with subprocess.Popen(
        [*program, "app", "--no-browser", "--logs-dir", str(logs_dir)],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    ) as app:
        watchdog = threading.Timer(LAUNCH_SECONDS, app.kill)
        watchdog.start()
        try:
            yield app
        finally:
            watchdog.cancel()
            app.kill()


def client_of(app: subprocess.Popen[str]) -> httpx2.Client:
    """A client of the server ``app`` runs, with its token, from the URL it prints."""
    base_url, token = app.stdout.readline().split(": ", 1)[1].split("/#token=")
    headers = {"Authorization": f"Bearer {token.strip()}"}
    return httpx2.Client(
        base_url=base_url, headers=headers, timeout=LAUNCH_SECONDS, trust_env=False
    )


POSIX_CTRL_C = pytest.mark.skipif(
    os.name == "nt",
    reason="Windows sends Ctrl-C only to a whole console, not to one child process",
)


def ctrl_c(app: subprocess.Popen[str]) -> int:
    """Press Ctrl-C in ``app``'s terminal; returns its exit code once it has ended,
    which must be within ``QUIT_BOUND_SECONDS`` (``subprocess.TimeoutExpired``)."""
    app.send_signal(signal.SIGINT)
    return app.wait(QUIT_BOUND_SECONDS)


@pytest.mark.allow_hosts(["127.0.0.1"])
def test_r3trace_app_keeps_its_keys_under_r3con_never_the_mac_apps(
    tmp_path, monkeypatch
):
    assert APP_KEY_SERVICE == "r3con"
    store = tmp_path / "keyring.json"
    stored = {APP_KEY_SERVICE: {"openai": KEY}, MAC_APP_KEY_SERVICE: {"gemini": KEY}}
    store.write_text(json.dumps(stored))
    monkeypatch.setenv("PYTHON_KEYRING_BACKEND", "tests.fakes.FileKeyring")
    monkeypatch.setenv(KEYRING_FILE, str(store))
    monkeypatch.setenv("PYTHONPATH", str(REPO))
    with (
        started_app(sys.executable, "-m", "r3trace.cli", logs_dir=tmp_path) as app,
        client_of(app) as http,
    ):
        loaded = http.get("/api/keys").json()
        http.post("/api/keys", json={"provider": "anthropic", "key": KEY})
    assert (loaded["openai"]["hint"], loaded["gemini"]) == (KEY[-4:], None)
    saved = json.loads(store.read_text())
    assert saved == {**stored, APP_KEY_SERVICE: {"openai": KEY, "anthropic": KEY}}


@POSIX_CTRL_C
@pytest.mark.allow_hosts(["127.0.0.1"])
def test_ctrl_c_with_nothing_in_flight_quits_the_app_cleanly_within_its_bound(
    tmp_path,
):
    with started_app(sys.executable, "-m", "r3trace.cli", logs_dir=tmp_path) as app:
        with client_of(app) as http:
            assert http.get("/api/keys").status_code == 200
        exit_code = ctrl_c(app)
        out, err = app.communicate()
    assert exit_code == 0
    assert "r3trace app: quitting" not in out
    assert "Traceback" not in err


@POSIX_CTRL_C
@pytest.mark.allow_hosts(["127.0.0.1"])
def test_ctrl_c_quits_the_app_within_its_bound_though_a_model_call_never_returns(
    tmp_path,
):
    with (
        started_app(
            sys.executable, "-c", NEVER_ANSWERING_APP, logs_dir=tmp_path
        ) as app,
        client_of(app) as http,
    ):
        run_id = http.post("/api/runs", json=NEVER_ANSWERED_RUN).json()["run_id"]
        # Held open, as the page holds it: dropping its lines would close it.
        with http.stream("GET", f"/api/runs/{run_id}/events") as events:
            lines = events.iter_lines()
            assert next(lines).startswith("data: ")
            assert MODEL_CALLED in iter(app.stdout.readline, "")
            exit_code = ctrl_c(app)
        out, err = app.communicate()
    assert exit_code == FORCED_EXIT_CODE
    assert out.endswith(f"{CUT_OFF}\n")
    assert [shown for shown in CRASH_SIGNS if shown in err] == []


# --- resume ---


def stopped_run(llm, capsys, *argv: str) -> tuple[Path, str]:
    """The folder of an ``r3trace run`` over the memos, with ``argv``, that ``llm``
    fails in Riverside's parse, and what it said on stderr."""
    llm.answers(parsing=failing_once(reading(RIVERSIDE), ANSWERING["parsing"]))
    assert r3trace("run", "Who?", str(MEMOS), *argv) == 1
    err = capsys.readouterr().err
    return path_after("artifacts: ", err), err


def carrying_on(run_dir: Path, *sources: str, options: tuple = ()) -> str:
    """The line that says how to carry on the run in ``run_dir``, quoted for this
    system's shell: on Windows, cmd.exe or PowerShell."""
    command = ["r3trace", "resume", str(run_dir), *sources, *options]
    if os.name == "nt":
        line = " ".join(map(_windows_quoted, command))
    else:
        line = shlex.join(command)
    return f"r3trace: to carry on: {line}"


def shell_words(line: str) -> list[str]:
    """The arguments a program gets from this system's shell for the pasted ``line``:
    on Windows, by the C runtime's split of the command line cmd.exe hands it."""
    if os.name != "nt":
        return shlex.split(line)
    count = ctypes.c_int()
    split = ctypes.windll.shell32.CommandLineToArgvW
    split.restype = ctypes.POINTER(ctypes.c_wchar_p)
    words = split(line, ctypes.byref(count))
    try:
        return words[: count.value]
    finally:
        ctypes.windll.kernel32.LocalFree(words)


def test_a_stopped_run_says_how_to_carry_on_and_the_command_pasted_finishes_it(
    answering, one_worker, tmp_path, capsys
):
    sources = tmp_path / "q3 memos"
    shutil.copytree(MEMOS, sources)
    logs = tmp_path / "run logs"
    answering.answers(parsing=failing_once(reading(RIVERSIDE), ANSWERING["parsing"]))
    assert r3trace("run", "Who?", str(sources), "--logs-dir", str(logs)) == 1
    err = capsys.readouterr().err
    run_dir = path_after("artifacts: ", err)
    assert err.splitlines()[-1] == carrying_on(run_dir, str(sources))
    pasted = shell_words(err.splitlines()[-1].removeprefix("r3trace: to carry on: "))
    sent = len(answering.requests)
    assert r3trace(*pasted[1:]) == 0
    out, err = capsys.readouterr()
    assert out == f"{ANSWER}\n"
    assert path_after("artifacts: ", err) == run_dir.resolve()
    # Riverside's parse, the two after it, which were never sent, and reasoning.
    assert len(answering.requests) - sent == 4


@pytest.mark.parametrize(("word", "quoted"), WINDOWS_WORDS)
def test_a_word_for_a_windows_shell_is_bare_if_plain_and_else_in_double_quotes(
    word, quoted
):
    assert _windows_quoted(word) == quoted


@pytest.mark.skipif(os.name != "nt", reason="pastes into cmd.exe")
def test_words_quoted_for_windows_reach_a_program_from_cmd_as_they_were():
    program = map(_windows_quoted, [sys.executable, "-c", PRINTS_ITS_ARGUMENTS])
    line = " ".join([*program, *(quoted for _, quoted in WINDOWS_WORDS)])
    # With /s, cmd.exe drops the two quotes around the line and reads it as typed.
    typed = f'cmd.exe /d /s /c "{line}"'
    printed = subprocess.run(typed, capture_output=True, text=True, check=True)
    assert json.loads(printed.stdout) == [word for word, _ in WINDOWS_WORDS]


def closing_backslashes_doubled(word: str) -> str:
    """``word`` with the backslashes that end it doubled, as PowerShell passes on a
    quoted one: the same folder to Windows."""
    closing = word[len(word.rstrip("\\")) :]
    return f"{word}{closing}"


@pytest.mark.skipif(os.name != "nt", reason="pastes into PowerShell")
@pytest.mark.parametrize("shell", ["powershell", "pwsh"])
def test_powershell_passes_on_quoted_words_doubling_at_most_closing_backslashes(shell):
    found = shutil.which(shell)
    if found is None:
        pytest.skip(f"no {shell} here")
    line = " ".join(quoted for _, quoted in WINDOWS_WORDS)
    python = sys.executable.replace("'", "''")
    script = f"& '{python}' -c '{PRINTS_ITS_ARGUMENTS}' {line}"
    # Encoded, the script reaches PowerShell as typed, with no quoting around it.
    encoded = base64.b64encode(script.encode("utf-16-le")).decode("ascii")
    typed = [found, "-NoProfile", "-NonInteractive", "-EncodedCommand", encoded]
    printed = subprocess.run(typed, capture_output=True, text=True, check=False)
    run = f"{shell} given: {line}\nprinted: {printed.stdout}\nsaid: {printed.stderr}"
    try:
        arrived = json.loads(printed.stdout)
    except json.JSONDecodeError:
        pytest.fail(run)
    words = [word for word, _ in WINDOWS_WORDS]
    assert len(arrived) == len(words), run
    # Which words arrive doubled differs between PowerShell's versions.
    for word, got in zip(words, arrived):
        assert got in (word, closing_backslashes_doubled(word)), run


def test_on_windows_the_command_to_carry_on_is_quoted_for_cmd_and_powershell(
    answering, windows, tmp_path, capsys
):
    logs = tmp_path / "run logs"
    run_dir, err = stopped_run(answering, capsys, "--logs-dir", str(logs))
    assert f' resume "{run_dir}" ' in err.splitlines()[-1]


def test_in_git_bash_on_windows_the_command_to_carry_on_is_quoted_as_off_windows(
    answering, windows, tmp_path, monkeypatch, capsys
):
    monkeypatch.setenv("MSYSTEM", "MINGW64")
    logs = tmp_path / "run logs"
    run_dir, err = stopped_run(answering, capsys, "--logs-dir", str(logs))
    assert f" resume '{run_dir}' " in err.splitlines()[-1]


def test_the_command_to_carry_on_keeps_its_options_and_names_but_hides_the_key(
    answering, capsys
):
    options = ("--base-url", GATEWAY, "--doc-workers", "2")
    run_dir, err = stopped_run(answering, capsys, *options, "--api-key", KEY)
    assert err.splitlines()[-1] == (
        f"{carrying_on(run_dir, str(MEMOS), options=options)} (and your --api-key)"
    )
    assert KEY not in err


@pytest.mark.parametrize("windows", [False, True], ids=["posix", "windows"])
def test_the_resume_command_masks_url_credentials_before_quoting_them(
    answering, monkeypatch, capsys, windows
):
    monkeypatch.setattr("r3trace.cli._WINDOWS", windows)
    secret = "tenant'keyfragment2874\"value"
    _, err = stopped_run(answering, capsys, "--base-url", f"{GATEWAY}?token={secret}")
    assert f"{GATEWAY}?token=REDACTED" in err.splitlines()[-1]
    assert "keyfragment2874" not in err


@pytest.mark.parametrize("previous", [None, "7", ""])
def test_worker_overrides_end_with_the_run_or_resume_even_on_failure(
    answering, monkeypatch, capsys, previous
):
    variable = "R3TRACE_DOC_WORKERS"
    if previous is not None:
        monkeypatch.setenv(variable, previous)
    run_dir, _ = stopped_run(answering, capsys, "--doc-workers", "1")
    assert os.environ.get(variable) == previous
    assert r3trace("resume", str(run_dir), str(MEMOS), "--doc-workers", "2") == 0
    assert os.environ.get(variable) == previous
    manifest = json.loads((run_dir / "manifest.json").read_text())
    assert manifest["settings"]["doc_workers"] == 1
    assert manifest["resumes"][0]["settings"]["doc_workers"] == 2


def test_no_artifacts_has_no_run_to_carry_on(answering, capsys):
    answering.answers(parsing=failing_once(reading(RIVERSIDE), ANSWERING["parsing"]))
    assert r3trace("run", "Who?", str(MEMOS), "--no-artifacts") == 1
    assert "to carry on" not in capsys.readouterr().err


@pytest.mark.parametrize(
    ("stopping", "code", "said"),
    [
        (bad_key(), 1, "r3trace: AuthenticationError: "),
        (KeyboardInterrupt(), 130, "r3trace: interrupted.\n"),
    ],
    ids=["failed", "interrupted"],
)
def test_a_stopped_resume_says_how_to_carry_on_again(
    answering, capsys, stopping, code, said
):
    run_dir, _ = stopped_run(answering, capsys)
    answering.answers(reasoning=stopping)
    assert r3trace("resume", str(run_dir), str(MEMOS)) == code
    err = capsys.readouterr().err
    assert said in err
    assert err.endswith(f"{carrying_on(run_dir.resolve(), str(MEMOS))}\n")


def test_a_value_error_on_the_way_is_a_failure_not_a_refusal(answering, capsys):
    answering.answers(
        relevance=failing_once(reading(RIVERSIDE), ANSWERING["relevance"])
    )
    assert r3trace("run", "Who?", str(MEMOS)) == 1
    run_dir = path_after("artifacts: ", capsys.readouterr().err)
    answering.answers(schema="Thought: none.\n<schema>\nnot a schema\n</schema>")
    assert r3trace("resume", str(run_dir), str(MEMOS)) == 1
    err = capsys.readouterr().err
    assert "r3trace: SchemaError: propose_schema exhausted" in err
    assert err.endswith(f"{carrying_on(run_dir.resolve(), str(MEMOS))}\n")


def resumed_to_the_end(run_dir: Path) -> None:
    assert r3trace("resume", str(run_dir), str(MEMOS)) == 0


@pytest.mark.parametrize(
    ("change", "sources", "said"),
    [
        (
            resumed_to_the_end,
            [str(MEMOS)],
            "this run finished; ask it a new question instead (r3trace ask, or r3trace.ask).",
        ),
        (predating_resume, [str(MEMOS)], "this run predates resume"),
        (
            lambda run_dir: None,
            [str(MEMOS / "01_northgate.txt")],
            "these are not the run's documents: missing 02_eastfield.txt, ",
        ),
        (
            lambda run_dir: saving_params(run_dir, MASKED_HEADER),
            [str(MEMOS)],
            (
                "pass --api-key or --base-url in place of a masked `api_key` or "
                "`api_base`; any other masked param can be passed again only through "
                "r3trace.resume's `params`. Masked params: `extra_headers.Authorization`."
            ),
        ),
        (
            reading_moved_prompts,
            [str(MEMOS)],
            "the run's prompts resolve to other files than it read",
        ),
    ],
    ids=["finished", "predates-resume", "other-documents", "masked", "prompts-moved"],
)
def test_a_resume_it_cannot_carry_on_exits_2_in_one_line(
    answering, capsys, change, sources, said
):
    run_dir, _ = stopped_run(answering, capsys)
    change(run_dir)
    capsys.readouterr()
    sent = len(answering.requests)
    assert r3trace("resume", str(run_dir), *sources) == 2
    out, err = capsys.readouterr()
    assert (out, err.count("\n")) == ("", 1)
    assert err.startswith("r3trace: ")
    assert said in err
    assert len(answering.requests) == sent


def test_a_resume_of_a_run_still_going_exits_2_in_one_line(answering, capsys):
    run_dir, _ = stopped_run(answering, capsys)
    with run_lock(run_dir):
        assert r3trace("resume", str(run_dir), str(MEMOS)) == 2
    err = capsys.readouterr().err
    assert err.endswith(
        f"r3trace: {run_dir.resolve()}: a run or resume is going in it; carry it on "
        "once that one has stopped.\n"
    )


def test_a_mistyped_run_folder_is_refused_before_any_document_is_read(
    scripted, tmp_path, capsys
):
    typo = tmp_path / "logs" / "2026111"
    assert r3trace("resume", str(typo), str(tmp_path / "no documents here")) == 2
    assert capsys.readouterr().err == (
        f"r3trace: {typo} is not a run folder: it has no manifest.json.\n"
    )
    assert scripted.requests == []


def test_a_resume_given_an_asks_folder_carries_on_the_run_it_asked_over(
    answering, capsys
):
    answering.answers(
        reasoning=failing_once(lambda request: True, ANSWERING["reasoning"])
    )
    assert r3trace("run", "Who?", str(MEMOS)) == 1
    run_dir = path_after("artifacts: ", capsys.readouterr().err).resolve()
    assert r3trace("ask", str(run_dir), "Who else?") == 0
    asked = path_after("artifacts: ", capsys.readouterr().err)
    answering.answers(reasoning=bad_key())
    assert r3trace("resume", str(asked), str(MEMOS)) == 1
    err = capsys.readouterr().err
    assert path_after("artifacts: ", err) == run_dir
    assert err.endswith(f"{carrying_on(run_dir, str(MEMOS))}\n")


def test_a_resume_over_a_masked_api_key_sends_the_one_given(answering, capsys):
    run_dir, _ = stopped_run(answering, capsys)
    saving_params(run_dir, {"api_key": "REDACTED"})
    assert r3trace("resume", str(run_dir), str(MEMOS), "--api-key", KEY) == 0
    assert answering.requests[-1]["api_key"] == KEY
