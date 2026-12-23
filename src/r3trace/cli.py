"""The ``r3trace`` command line: run the pipeline over a folder of documents.

    r3trace run "Which supplier missed the most delivery windows?" ./reports
    r3trace resume ./logs/<run> ./reports
    r3trace ask ./logs/<run> "Which supplier delivered on time most often?"
    r3trace app

Everything the pipeline did is left in a run folder under ``./logs`` — the relevance
summaries, the proposed schema, the parse, and the reasoning transcript — because the
answer alone rarely tells you whether to trust it.

``r3trace resume`` carries on a run that failed or was stopped, in its folder, over the
same sources (:func:`r3trace.resume`); a run that fails or is interrupted says so, with
the command to paste. A run or resume that skipped a relevance note or a parse, its
reply unusable, says so in one line on stderr after the answer, naming the folder's
``skipped.json``. ``r3trace ask`` reruns only reasoning over a finished run's folder
(:func:`r3trace.ask`).
``r3trace app`` serves the app's page on 127.0.0.1 (:mod:`r3trace.app`), when the ``app``
extra is installed.
"""

from __future__ import annotations

import argparse
import io
import os
import re
import shlex
import subprocess
import sys
from collections.abc import Callable, Sequence
from functools import wraps
from pathlib import Path

from dotenv import find_dotenv, load_dotenv

from r3trace.config import (
    EVIDENCE_LEVELS,
    REASONING_PATHS,
    available_configs,
    load_config,
)
from r3trace.documents import read_documents
from r3trace.logging_setup import configure_logging
from r3trace.masking import masked, masked_values
from r3trace.pipeline import (
    ASKS_FOLDER,
    PARSING_STAGE,
    Answer,
    Skip,
    ask_config,
    ask_pipeline,
    first_few,
    read_representation,
    read_resume,
    refuse_masked,
    resumable_folder,
    resume_pipeline,
    run_pipeline,
)
from r3trace.runs import SKIPPED, RunFolderBusy, TaskLogger, new_run_folder
from r3trace.runtime.llm import register_credentials
from r3trace.settings import active_logs_dir, check_cap, settings_snapshot

_DOC_WORKERS = "R3TRACE_DOC_WORKERS"
# The packages of the app extra, and what to install when one is missing.
APP_PACKAGES = frozenset({"keyring", "platformdirs", "starlette", "uvicorn"})
APP_EXTRA_HINT = (
    'the app needs its extra: uv tool install "r3trace[app]" '
    '(or pip install "r3trace[app]")'
)
# How an ask refused for a masked param gets past it here, where it takes no params.
MASKED_PARAM_ADVICE = (
    "pass --api-key or --base-url in place of a masked `api_key` or `api_base`, or ask "
    "with another --model, which sends none of the run's params"
)
# How a resume refused for a masked param gets past it here, where it takes no params.
RESUME_MASKED_ADVICE = (
    "pass --api-key or --base-url in place of a masked `api_key` or `api_base`; any "
    "other masked param can be passed again only through r3trace.resume's `params`"
)
EXIT_REFUSED = 2
EXIT_FAILED = 1
# 128 + SIGINT, as shells report Ctrl-C.
EXIT_INTERRUPTED = 130
# A name of its own, which a test can switch without changing how paths behave.
_WINDOWS = os.name == "nt"
# A word of these alone is plain to cmd.exe, PowerShell and the C runtime's split.
_WINDOWS_SAFE_WORD = re.compile(r"[A-Za-z0-9_./\\:-]+")


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="r3trace",
        description="Just-in-time reasoning over a collection of documents.",
    )
    sub = p.add_subparsers(dest="command", required=True)
    common = argparse.ArgumentParser(add_help=False)
    # --- transport (not part of the run identity) ---
    common.add_argument(
        "--api-key",
        default=None,
        help="Provider API key. Usually unnecessary — litellm reads the provider's own "
        "variable (OPENAI_API_KEY, ANTHROPIC_API_KEY, …), and a .env here is loaded.",
    )
    common.add_argument(
        "--base-url",
        default=None,
        help="Provider base URL, e.g. a self-hosted endpoint.",
    )
    # --- runtime ---
    common.add_argument(
        "-v",
        "--verbose",
        action="store_true",
        help="Stream per-stage progress to stderr.",
    )
    workers = argparse.ArgumentParser(add_help=False)
    workers.add_argument(
        "--doc-workers",
        type=int,
        default=None,
        metavar="N",
        help="Max documents processed concurrently within the run, and max claims "
        "linked at once (default: 16, or R3TRACE_DOC_WORKERS). Each document is at "
        "most one LLM call per relevance round and one for parsing, and each claim "
        "one linking call, so this is your main lever on endpoint load.",
    )

    run_cmd = sub.add_parser(
        "run",
        parents=[common, workers],
        help="Answer a question over a collection of documents.",
        description=(
            "Answer a question over a collection of documents. Sources may be "
            "directories, globs, or individual files; a document too long for the "
            "model's context is read in parts."
        ),
    )
    run_cmd.add_argument("question", help="The question to answer.")
    run_cmd.add_argument(
        "documents",
        nargs="+",
        metavar="SOURCE",
        help="Directories, globs, or files to read as documents (one document per file).",
    )
    # --- run identity (these shape the answer, and appear in the run label) ---
    run_cmd.add_argument(
        "--config",
        choices=available_configs() or None,
        default="default",
        help="Run config: model, summary rounds, reasoning path, evidence level, "
        "claims, prompt versions, generation params.",
    )
    run_cmd.add_argument(
        "--model",
        default=None,
        help="Override the config's model, e.g. openai/gpt-6-luna.",
    )
    run_cmd.add_argument(
        "--summary-rounds",
        type=int,
        default=None,
        metavar="N",
        help="Override how many summary rounds to run "
        "(0 = skip relevance; 1 = each document read alone; 2+ = re-read in light of "
        "the others).",
    )
    run_cmd.add_argument(
        "--reasoning",
        choices=REASONING_PATHS,
        default=None,
        help="Override how reasoning answers (direct = one call over the relevance "
        "summaries and the whole parse; coding = an agent that reads the parse with "
        "code, which a direct run also uses when its prompt does not fit the model's "
        "window).",
    )
    run_cmd.add_argument(
        "--evidence-level",
        choices=EVIDENCE_LEVELS,
        default=None,
        help="Override what relevance records as evidence (sentence = each summary "
        "with the sentences it is based on, quoted; document = no quotes, so the "
        "answer's provenance lists only its documents).",
    )
    # --- runtime ---
    run_cmd.add_argument(
        "--logs-dir",
        default=None,
        metavar="DIR",
        help="Where to write the run folder (default: ./logs, or R3TRACE_LOGS_DIR).",
    )
    run_cmd.add_argument(
        "--no-artifacts",
        action="store_true",
        help="Don't write a run folder. You lose the record of what the run did.",
    )

    resume_cmd = sub.add_parser(
        "resume",
        parents=[common, workers],
        help="Carry on a run that failed or was stopped.",
        description=(
            "Carry on a run that failed or was stopped, in its own folder and under its "
            "own settings: what it finished is reused, and only the rest is computed. "
            "It needs the run's documents, the same sources in the same order."
        ),
    )
    resume_cmd.add_argument("run_dir", metavar="RUN_DIR", help="The run's folder.")
    resume_cmd.add_argument(
        "documents",
        nargs="+",
        metavar="SOURCE",
        help="The sources the run was given: directories, globs, or files.",
    )

    ask_cmd = sub.add_parser(
        "ask",
        parents=[common],
        help="Answer a new question over a finished run.",
        description=(
            "Answer a new question over what a finished run built, running only "
            "reasoning. Each ask is written to the run folder's asks/."
        ),
    )
    ask_cmd.add_argument("run_dir", metavar="RUN_DIR", help="The run's folder.")
    ask_cmd.add_argument("question", help="The question to answer.")
    ask_cmd.add_argument(
        "--model",
        default=None,
        help="The model to reason with (default: the run's), e.g. openai/gpt-6-luna.",
    )
    ask_cmd.add_argument(
        "--reasoning",
        choices=REASONING_PATHS,
        default=None,
        help="How reasoning answers (default: the run's).",
    )

    app_cmd = sub.add_parser(
        "app",
        help="Serve the app's page on 127.0.0.1.",
        description=(
            "Serve the app's page on 127.0.0.1 and open it, with this launch's token "
            f"in its URL; {APP_EXTRA_HINT}."
        ),
    )
    app_cmd.add_argument(
        "--port",
        type=int,
        default=0,
        help="The port to listen on (default: a free one).",
    )
    app_cmd.add_argument(
        "--logs-dir",
        type=Path,
        default=None,
        metavar="DIR",
        help="Where run folders go (default: R3TRACE_LOGS_DIR, else runs/ in r3trace's "
        "user data directory).",
    )
    app_cmd.add_argument(
        "--no-browser", action="store_true", help="Print the URL, but don't open it."
    )
    return p


def _with_doc_workers(
    command: Callable[[argparse.Namespace], int],
) -> Callable[[argparse.Namespace], int]:
    """Limit a worker override to one invocation, including its failure paths."""

    @wraps(command)
    def run(args: argparse.Namespace) -> int:
        if args.doc_workers is None:
            return command(args)
        try:
            check_cap("doc_workers", args.doc_workers, name="--doc-workers")
        except ValueError as error:
            _error(str(error))
            return EXIT_REFUSED
        previous = os.environ.get(_DOC_WORKERS)
        try:
            os.environ[_DOC_WORKERS] = str(args.doc_workers)
            return command(args)
        finally:
            if previous is None:
                os.environ.pop(_DOC_WORKERS, None)
            else:
                os.environ[_DOC_WORKERS] = previous

    return run


@_with_doc_workers
def _run(args: argparse.Namespace) -> int:
    try:
        configure_logging("INFO" if args.verbose else None)
        config = load_config(
            args.config,
            model=args.model,
            summary_rounds=args.summary_rounds,
            reasoning=args.reasoning,
            evidence_level=args.evidence_level,
        )
        settings_snapshot()
        documents = _read_sources(args.documents)
    except (FileNotFoundError, ValueError) as e:
        _error(str(e))
        return EXIT_REFUSED

    task_logger = None
    if not args.no_artifacts:
        root = Path(args.logs_dir) if args.logs_dir else active_logs_dir()
        task_logger = TaskLogger(new_run_folder(), root=root)

    # Progress and provenance go to stderr; only the answer goes to stdout, so the
    # command composes in a pipe. The label shows the params: their keys masked.
    register_credentials(config.params)
    shown = config.model_copy(update={"params": masked_values(config.params)})
    print(f"{len(documents)} document(s) · {shown.label()}", file=sys.stderr)
    if task_logger is not None:
        print(f"artifacts: {task_logger.dir}", file=sys.stderr)

    try:
        result = run_pipeline(
            task=args.question,
            documents=documents,
            config=config,
            task_logger=task_logger,
            api_base=args.base_url,
            api_key=args.api_key,
        )
    except KeyboardInterrupt:
        code = _interrupted()
    except Exception as e:  # noqa: BLE001 — a CLI reports, it doesn't traceback at the user
        code = _failed(e)
    else:
        print(result.answer)
        _report_skipped(result)
        return 0
    if task_logger is not None:
        _carry_on(task_logger.dir, args)
    return code


@_with_doc_workers
def _resume(args: argparse.Namespace) -> int:
    try:
        configure_logging("INFO" if args.verbose else None)
        settings_snapshot()
        # The folder first: a mistyped one is refused before any document is read.
        run_dir = resumable_folder(Path(args.run_dir))
        resumable = read_resume(run_dir, _read_sources(args.documents))
        refuse_masked(
            resumable.config.params,
            api_base=args.base_url,
            api_key=args.api_key,
            advice=RESUME_MASKED_ADVICE,
        )
    except (FileNotFoundError, ValueError) as e:
        _error(str(e))
        return EXIT_REFUSED

    print(f"{len(resumable.texts)} document(s) · resuming the run", file=sys.stderr)
    print(f"artifacts: {resumable.run_dir}", file=sys.stderr)
    try:
        result = resume_pipeline(
            resumable, api_base=args.base_url, api_key=args.api_key
        )
    except RunFolderBusy as e:
        _error(str(e))
        return EXIT_REFUSED
    except KeyboardInterrupt:
        code = _interrupted()
    except Exception as e:  # noqa: BLE001 — a CLI reports, it doesn't traceback at the user
        code = _failed(e)
    else:
        print(result.answer)
        _report_skipped(result)
        return 0
    _carry_on(resumable.run_dir, args)
    return code


def _report_skipped(result: Answer) -> None:
    """Say on stderr, in one line, what the run skipped, if anything, and where its
    folder lists it."""
    if not result.skipped:
        return
    listed = first_few([_describe(skip) for skip in result.skipped])
    folder = result.run_dir
    where = "" if folder is None else f". See {folder / f'{SKIPPED}.json'}"
    print(f"{len(result.skipped)} skipped: {listed}{where}", file=sys.stderr)


def _describe(skip: Skip) -> str:
    """``skip`` in a few words: which call it was, of which document, and why."""
    call = "parsing" if skip.stage == PARSING_STAGE else f"relevance round {skip.round}"
    part = "" if skip.part is None else f"part {skip.part} of "
    return f"{call} of {part}{skip.doc_name} ({skip.reason})"


def _read_sources(sources: Sequence[str]) -> dict[str, str]:
    """The documents ``sources`` name (:func:`r3trace.read_documents`).

    Raises:
        FileNotFoundError: if a source names nothing.
        ValueError: if every source is empty.
    """
    documents = read_documents(sources)
    if not documents:
        raise ValueError("no documents to read (every source was empty).")
    return documents


def _carry_on(run_dir: Path, args: argparse.Namespace) -> None:
    """Say how to carry on the run in ``run_dir`` once it stopped, if a resume can
    (:func:`r3trace.pipeline.resumable_folder`): ``r3trace resume`` over the same sources,
    ``--base-url`` and ``--doc-workers``, an ``--api-key`` named but never shown. The
    line is quoted so that it pastes: on Windows into cmd.exe or PowerShell
    (:func:`_windows_quoted`), unless ``MSYSTEM`` says the shell is Git Bash or MSYS2,
    which read it as the shells of other systems do."""
    try:
        resumable_folder(run_dir)
    except (FileNotFoundError, ValueError):
        return
    command = ["r3trace", "resume", str(run_dir), *args.documents]
    if args.base_url:
        command += ["--base-url", args.base_url]
    if args.doc_workers is not None:
        command += ["--doc-workers", str(args.doc_workers)]
    key = " (and your --api-key)" if args.api_key else ""
    # Quoting can split a credential containing a quote into unrecognizable pieces.
    command = [masked(word) for word in command]
    if _WINDOWS and not os.environ.get("MSYSTEM"):
        line = " ".join(map(_windows_quoted, command))
    else:
        line = shlex.join(command)
    _error(f"to carry on: {line}{key}")


def _windows_quoted(word: str) -> str:
    """``word`` for a line pasted into cmd.exe or PowerShell: bare when every character
    is plain to both, else in double quotes, where both take ``& | < > ^ ( )`` as they
    are, written so that the C runtime's split of the command line
    (CommandLineToArgvW) gives ``word`` back. Known limits: inside double quotes
    cmd.exe still expands ``%name%``, and PowerShell ``$name`` and backticks;
    PowerShell passes on doubled the backslashes that end a quoted word (Windows
    PowerShell 5.1 for a word with no space, PowerShell 7 for any), and the doubled
    ones name the same folder; and a double quote in ``word``, which no Windows file
    name holds, is escaped for the C runtime alone, so either shell may read the rest
    of the line wrongly."""
    if _WINDOWS_SAFE_WORD.fullmatch(word):
        return word
    quoted = subprocess.list2cmdline([word])
    if quoted.startswith('"'):
        return quoted
    # list2cmdline left it bare: before a closing quote, backslashes are doubled.
    doubled = "\\" * (len(quoted) - len(quoted.rstrip("\\")))
    return f'"{quoted}{doubled}"'


def _ask(args: argparse.Namespace) -> int:
    try:
        configure_logging("INFO" if args.verbose else None)
        settings_snapshot()
        built = read_representation(Path(args.run_dir))
        config = ask_config(built, model=args.model, reasoning=args.reasoning)
        refuse_masked(
            config.params,
            api_base=args.base_url,
            api_key=args.api_key,
            advice=MASKED_PARAM_ADVICE,
        )
    except (FileNotFoundError, ValueError) as e:
        _error(str(e))
        return EXIT_REFUSED
    task_logger = TaskLogger(new_run_folder(), root=built.run_dir / ASKS_FOLDER)
    print(f"artifacts: {task_logger.dir}", file=sys.stderr)
    try:
        result = ask_pipeline(
            built,
            config,
            task=args.question,
            task_logger=task_logger,
            api_base=args.base_url,
            api_key=args.api_key,
        )
    except Exception as e:  # noqa: BLE001 — a CLI reports, it doesn't traceback at the user
        return _failed(e)
    print(result.answer)
    return 0


def _app(args: argparse.Namespace) -> int:
    # Imported here: its dependencies are the app extra, which run and ask don't need.
    try:
        from r3trace.app import server
    except ModuleNotFoundError as missing:
        if (missing.name or "").partition(".")[0] not in APP_PACKAGES:
            raise
        _error(APP_EXTRA_HINT)
        return EXIT_FAILED
    try:
        listener = server.listen(args.port)
    except (OSError, OverflowError) as error:
        _error(f"can't listen on port {args.port}: {error}")
        return EXIT_REFUSED
    logs_dir = args.logs_dir or os.environ.get("R3TRACE_LOGS_DIR") or server.LOGS_DIR
    server.launch(listener, logs_dir=Path(logs_dir), browser=not args.no_browser)
    return 0


def _interrupted() -> int:
    print("\nr3trace: interrupted.", file=sys.stderr)
    return EXIT_INTERRUPTED


def _failed(error: Exception) -> int:
    """Report ``error`` and its notes, such as where its artifacts are."""
    notes = getattr(error, "__notes__", ())
    _error("\n".join([f"{type(error).__name__}: {error}", *notes]))
    return EXIT_FAILED


def _error(text: str) -> None:
    """Print ``text`` on stderr after ``r3trace: ``, keys masked: an error may echo one."""
    print(masked(f"r3trace: {text}"), file=sys.stderr)


def _write_utf8_on_windows() -> None:
    """Make stdout and stderr write UTF-8 on Windows when they go to a pipe or a file,
    each keeping its error handler: there Python before 3.15 writes the system's code
    page, which cannot hold every answer. A console is left alone, as it is UTF-8
    already unless ``PYTHONLEGACYWINDOWSSTDIO`` keeps it in its own code page, and so
    is ``NUL``, which Windows reports as a terminal too and which stays in the code
    page. The streams stay as they are too when ``PYTHONIOENCODING`` chose how they
    write, and on every other system."""
    if not _WINDOWS or os.environ.get("PYTHONIOENCODING"):
        return
    for stream in (sys.stdout, sys.stderr):
        if isinstance(stream, io.TextIOWrapper) and not stream.isatty():
            stream.reconfigure(encoding="utf-8", errors=stream.errors)


def main(argv: list[str] | None = None) -> int:
    _write_utf8_on_windows()
    # An application may load the user's .env; a library may not (importing r3trace must
    # not mutate the environment). usecwd=True searches from the user's working
    # directory rather than from this file, which lives in site-packages.
    load_dotenv(find_dotenv(usecwd=True))
    args = build_parser().parse_args(argv)
    command = {"run": _run, "resume": _resume, "ask": _ask, "app": _app}[args.command]
    try:
        return command(args)
    except KeyboardInterrupt:
        return _interrupted()


if __name__ == "__main__":
    raise SystemExit(main())
