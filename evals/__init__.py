"""A small regression check of r3trace on Loong and CorpusQA: ``uv run python -m evals``.

See ``evals/README.md``. Lives outside ``src/`` so it never ships in the wheel.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import tempfile
import urllib.request
from collections.abc import Iterator
from contextlib import contextmanager
from io import BufferedRandom
from pathlib import Path
from typing import Any, TypeVar, cast

from pydantic import BaseModel

from r3trace.logging_setup import get_logger
from r3trace.runs import StageRun
from r3trace.runtime.llm import litellm_chat_completion

JUDGE_MODEL = "openai/gpt-6-luna"
CACHE_DIR = Path(__file__).resolve().parent / ".cache"
DOWNLOAD_TIMEOUT_SECONDS = 60

log = get_logger("evals")

Verdict = TypeVar("Verdict", bound=BaseModel)


@contextmanager
def atomic_write(path: Path) -> Iterator[BufferedRandom]:
    """Replace ``path`` only after its unique temporary sibling is complete and closed."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, partial = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.")
    try:
        with os.fdopen(fd, "w+b") as file:
            yield file
        os.replace(partial, path)
    except BaseException:
        Path(partial).unlink(missing_ok=True)
        raise


def download(url: str, path: Path, sha256: str) -> Path:
    """Use a cached or freshly downloaded file only if its SHA-256 matches the pin."""
    if path.exists():
        with path.open("rb") as cached:
            digest = hashlib.file_digest(cached, "sha256").hexdigest()
        if digest == sha256:
            return path
        log.warning(
            "cached %s has SHA-256 %s, expected %s. Downloading again.",
            path,
            digest,
            sha256,
        )
    log.info("downloading %s", url)
    with (
        atomic_write(path) as out,
        urllib.request.urlopen(url, timeout=DOWNLOAD_TIMEOUT_SECONDS) as response,
    ):
        shutil.copyfileobj(response, out)
        out.seek(0)
        digest = hashlib.file_digest(out, "sha256").hexdigest()
        if digest != sha256:
            raise ValueError(f"{url} has SHA-256 {digest}, expected {sha256}")
    return path


def rows_by_id(path: Path) -> dict[str, dict[str, Any]]:
    """Each JSON line of ``path`` by its ``id``, read a line at a time."""
    with path.open(encoding="utf-8") as file:
        return {row["id"]: row for row in map(json.loads, file)}


def ask_judge(
    system: str, user: str, schema: type[Verdict], run: StageRun | None
) -> Verdict:
    """The judge's verdict as ``schema``, its call recorded in ``run``."""
    verdict = litellm_chat_completion(
        system_prompt=system,
        user_prompt=user,
        model=JUDGE_MODEL,
        schema=schema,
        run=run,
        kind="judge",
    )
    return cast(Verdict, verdict)
