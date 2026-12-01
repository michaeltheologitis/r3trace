"""The local server between r3trace's app and r3trace.

It listens on 127.0.0.1 only and serves the page at ``/``, its stylesheet and script
at ``/app.css`` and ``/app.js``, and a JSON API under ``/api/``. A request must name
this server in ``Host``, and in ``Origin`` when it sends one (403 otherwise). Every
request but those for the page and its two files must carry the launch's token as
``Authorization: Bearer <token>`` (401 otherwise); the page gets the token from the
opened URL's fragment, ``#token=...``, and keeps it in the tab's sessionStorage, which
a reload reads.

- ``GET /api/keys``: each provider's key, as ``null`` when it has none, ``{source:
  "here", hint, remembered}`` when it is stored here, or ``{source: "environment",
  variable}`` when litellm finds it in that variable; and ``other``, the servers stored
  here, in the order they were added, each ``{endpoint, key}``, its key a hint or
  ``null``. A hint is a key's last ``KEY_HINT_CHARS`` characters, ``""`` for a key
  shorter than ``MIN_HINTED_KEY_CHARS``. ``remembered`` says whether the key is also
  in the system's credential store, as below, so that the next launch has it.
  ``POST`` stores a provider's key (``{provider, key}``), or a server, by its URL
  (``{provider: "other", endpoint, key?}``), replacing the key of one stored at that
  URL; ``DELETE`` forgets one (``{provider}``, or ``{provider: "other", endpoint}``);
  both answer as ``GET`` does. A URL is kept without its trailing slashes, and one
  that names no host, or holds a user or password, is refused (422): the page keeps a
  server's URL with the models it saves.
- ``GET /api/models/place?model=<name>`` answers ``{server}``: whether the page offers
  to run a model of that name on a server by default, which it does when litellm,
  placing it with no server, finds a provider in ``SELF_HOSTED`` or none. Any other
  provider's model, ``openai``'s too, runs on its provider by default.
- A run or ask names its model and, as ``endpoint``, the server it runs on, if any.
  With no server, OpenAI's, Anthropic's and Gemini's models get their provider's key
  stored here, and any other gets litellm's own setup from the environment. On a
  server, a model of a provider in ``SERVER_PROVIDERS``, or a name litellm can't
  place, is sent there with the server's key, or ``KEYLESS_SERVER_KEY`` for a
  keyless server: given none, litellm would send it one from the environment, such
  as ``OLLAMA_API_KEY``. Those providers are the self-hosted ones and ``openai``,
  litellm's route to any OpenAI-compatible server. Those in ``OPENAI_SDK_PROVIDERS``
  go through the OpenAI SDK, which also sends an OpenAI organization or project id
  set in the environment (``OPENAI_ORGANIZATION``, ``OPENAI_ORG_ID``,
  ``OPENAI_PROJECT_ID``) as a header, and the headers in ``OPENAI_CUSTOM_HEADERS``,
  which win over the key's ``Authorization``: while that variable is set, a model of
  one is refused (422). Any other provider may read credentials besides the key, so a
  model of one, like an ``endpoint`` that isn't a stored server, is refused (422): no
  provider's key, stored here or in the environment, ever reaches a server. A model
  is placed by its name and the server's URL, as litellm places it to send it, so a
  name on a server at a known provider's URL, such as Groq's, is that provider's.
- A provider's key is kept in this process's memory and, where it can be, in the
  system's credential store (keyring's: the macOS Keychain, Windows' Credential
  Manager or the Secret Service), with the provider's name as its account, so the
  server starts with the keys an earlier one saved; ``DELETE`` removes a provider's
  key from the store too. ``r3trace app`` keeps them under the service
  ``APP_KEY_SERVICE``, and the Mac app under ``MAC_APP_KEY_SERVICE``, its bundle id:
  neither reads an item the other saved, which on macOS would ask for the login
  keychain password, so a key saved in one is not in the other. Where the store
  fails, or there is none, a key is kept in memory only, until the server stops, and
  the log says so, naming the error's class but never quoting it. Servers and their
  keys are kept in memory only. The server never logs or writes a key anywhere else,
  and answers no part of one but its hint. Each goes to r3trace as a run's ``api_key``,
  which r3trace registers before sending it and masks in every event's ``error``, in
  what it writes to the logs dir and in what it logs (:mod:`r3trace.masking`), the
  environment's keys too; the server's own log line of a failure goes through the same
  masking.
- ``POST /api/documents/text?name=<file name>``, with the bytes of a file whose name
  ends in a suffix in ``r3trace.documents._EXTRACTORS`` as the body (422 for any
  other), a PDF, a Word file or a web page, answers ``{text, reason}``: its text as
  ``r3trace.read_documents`` extracts it, which is ``""`` for a scan, a file with no text
  or one that can't be read, as the server's log then says; and, for a PDF with no
  text, why: ``"no_text"`` if no page has any (a scan, likely), ``"password"`` if it
  is encrypted and won't open, as with a password, or ``"unreadable"`` if pypdf can't
  read it. ``reason`` is ``null`` otherwise. The page sends each such file it is given
  here, and reads other files itself. A Word file, a zip, whose parts would unpack to
  more than ``MAX_WORD_BYTES`` is refused (422) before any of it is parsed, and so is a
  file whose text runs past ``MAX_DOCUMENT_CHARS``, a PDF's pages read no further.
- ``POST /api/documents/zip?name=<file name>``, with a zip's bytes as the body,
  answers ``{files: [{name, size, text, reason}], skipped}``. Its documents are the
  entries ``r3trace.read_documents``' folder walk would read, judged by their paths below
  the one top folder the zip's files share, if they do, ``__MACOSX/`` aside: by suffix,
  and with no Office lock file and nothing hidden, in a hidden folder or under
  ``__MACOSX/``. They are read in the walk's order, as that walk reads a file; each
  is named by that path, and one with no text comes back with ``""`` and, for a PDF,
  its ``reason``, as above.
  ``skipped`` counts the files left out by their suffix, nested zips among them,
  which are never opened. A zip that is corrupt, encrypted, of more than
  ``MAX_ZIP_ENTRIES`` entries, or whose documents would unzip to more than
  ``MAX_ZIP_BYTES``, is refused (422), and so is one holding a document refused as
  above.
- ``POST /api/runs`` (``{question, model, endpoint?, documents: [text, ...], names?:
  [name, ...], summary_rounds?, evidence_level?, max_tokens?}``) starts ``r3trace.run``
  and answers ``{run_id}``;
  ``GET /api/runs/{run_id}/events`` streams its events as ``text/event-stream``, from
  the first, or with ``?from=N`` from the one at index ``N``, as a page that lost its
  stream after ``N`` events asks for the rest, until ``run_finished`` or
  ``run_failed``. While it waits for the next, it sends a comment, ``: keepalive``,
  every ``KEEPALIVE_SECONDS``, so that a proxy that cuts an idle connection keeps it
  open. ``names``, one per document, are the documents' names, a name given again
  numbered (``r3trace.documents.unique_names``: ``notes.txt (2)``); without them,
  r3trace names the documents by index.
  ``summary_rounds``, from 1 to ``MAX_SUMMARY_ROUNDS``, is how many summary
  rounds the run builds its representation over, ``DEFAULT_SUMMARY_ROUNDS`` if not
  given. ``evidence_level`` is ``"sentence"``, for relevance summaries that quote the
  sentences they are based on, or ``"document"``, for summaries that quote none, whose
  trail still reaches the documents; r3trace's config decides it if not given. An ask
  reuses its run's representation, so it takes neither. ``max_tokens``, from 1 to
  ``MAX_TOKEN_CAP``, caps the tokens each of the run's model calls may answer with,
  sent to r3trace as the param of that name beside its config's params; with none, a run
  sends what its config does.
- ``POST /api/runs/{run_id}/asks`` (``{question, model, endpoint?, max_tokens?}``)
  starts an ask over a run that has ended and answers ``{ask_id}``;
  ``GET /api/asks/{ask_id}/events`` streams its events, as a run's do, until
  ``ask_finished`` or ``ask_failed``. The ask first checks, with its model, whether the
  run can answer the question, and answers it as ``r3trace.ask`` does only if so
  (``r3trace.pipeline.ask_if_answerable``): its ``answerable_finished`` says which,
  and one the run can't answer ends there, with ``ask_finished``. Its ``max_tokens``
  caps its calls, the check's too, as a run's does, whatever cap its run had: with
  none, it has none, and its other params are those ``r3trace.ask`` sends by default,
  the run's on the run's model.
- ``POST /api/runs/{run_id}/continue`` (``{documents, names?}``, the run's documents
  again, as ``POST /api/runs`` took them) carries on, in its folder (``r3trace.resume``),
  the run of ``run_id``, a run or a continue this server started that failed or was
  stopped, under the run's own config, on the server it ran on, with that server's or
  provider's key as stored here now; it answers ``{run_id}``, a new run's, whose stream
  starts with the events r3trace replays of what it reuses. The folder is the job's own,
  never one the request names, and must be in the logs dir; an imported run has
  finished. While a run or continue on the folder is going, it is refused before
  anything there is read; one that has ended but not yet let go of the folder is
  waited for. Each of r3trace's refusals of a resume is declared by a code of
  ``CONTINUE_REFUSALS`` beside its plain line: the answer is then ``{error, code}``,
  422 for ``other_files`` and 409 for the others, or, for one r3trace makes once the
  continue has started (``going`` for a folder another program holds, ``masked``), a
  failure event whose ``stage`` is ``null`` with that ``error`` and ``code``. Anything
  else that stops a continue carries no code: before it starts, a folder file it
  can't read or a setting out of range answers ``CONTINUE_FAILED`` (409), and after,
  it fails as a run does. A body that isn't one, or a model whose server isn't in
  settings, is refused as for a run (422). While a run or continue on a run's folder
  is going, an ask over the run, and its representation, are refused with ``going``.
- ``GET /api/runs/{run_id}/representation`` answers, for a run that has ended, what
  ``r3trace.ask`` reads of its folder, each file in ``REPRESENTATION_FILES`` by its path
  there: what a tab saved as one file needs to ask again. Its manifest leaves out its
  ``sources``, which are paths on this computer, and its config's ``params``, empty,
  and their override, which a config file where the server runs may fill with a
  server's URL or headers.
  Nothing else there names a run's server or key: the server passes them with each
  call. A run folder that can't be read is refused (409).
- ``POST /api/saves?name=<file name>``, with a saved tab's ``.html`` as the body, asks
  the server's ``choose_save_path`` where to save it, suggesting ``name``, and writes
  it there, whole or not at all, answering 204, also when nothing is chosen. ``name``
  must be a file name, no folder in it, ending in ``.html`` (422). Only a server with
  a ``choose_save_path``, as the Mac app's, has it (404 otherwise), and the Mac app
  opens its page with ``SAVE_DIALOG`` beside its token: a page opened without it
  downloads the file. A file that can't be written is refused (500), the log naming
  where and the error's class; a file it was to replace stays as it was.
- ``POST /api/imports``, with what a saved tab's file holds of its run's folder, as
  ``GET /api/runs/{run_id}/representation`` answers it, makes that folder again, in a
  new folder of its own in the logs dir, and answers ``{run_id}``: a run that has
  ended, which an ask goes over as over any other. It writes each file in
  ``REPRESENTATION_FILES`` under its own name, never at a path from the body. The
  body must hold each of them, a JSON object, and nothing else, a manifest whose
  config is a run of this app's, its prompt versions named as r3trace names them, and
  no more than ``MAX_BODY_BYTES``. Of the manifest, it keeps only the question, the
  config, without the params and overrides a file could make an ask send, and the
  model. A body that isn't so, or a folder r3trace can't ask over, is refused (422) in
  one plain line, the log saying why, and nothing of it is left; so is a folder that
  can't be written (500).
- ``POST /api/runs/{run_id}/cancel`` and ``POST /api/asks/{ask_id}/cancel`` cancel that
  run or ask through r3trace's ``cancel`` and answer 202 at once. From then on it sends no
  new model call; a call in flight finishes, and the stream then ends with its last
  event: the ``run_failed`` or ``ask_failed`` r3trace emits, naming the stage it stopped
  in, or ``run_finished`` or ``ask_finished`` when the call in flight was its last. A
  run or ask that has ended is left as it was.

The server stops in one place, its shutdown, whether ``serve``'s ``stop``, Ctrl-C or
SIGTERM asks it to. As the shutdown begins, it refuses a new run or ask (503) and
cancels every one still going, before it waits for open connections such as the page's
event stream. A stream whose run or ask has not ended ``STREAMS_CLOSE_SECONDS`` into the
shutdown then ends, without its last event, before uvicorn's grace for open connections
runs out and cuts it off. Once they have closed, it waits for those runs and asks to
end, so each finishes its call in flight and writes its run folder, with ``run_failed``
in its ``events.jsonl``; a page whose stream has already closed does not see it. The
whole shutdown takes up to ``WORKERS_EXIT_SECONDS``, or in ``r3trace app``
``QUIT_SECONDS``, after which ``r3trace app`` ends the process, saying so if a run or ask
is still going: a call in flight is cut off, and its run folder left without
``run_failed``. A second Ctrl-C ends that wait at once, and ``r3trace app`` quits there
and then, leaving those runs and asks as they are.

A failure answers ``{"error": "..."}``, except a body over the size limit, which gets
Starlette's plain-text 413. A body is read chunk by chunk and parsed off the event
loop, and each event is put in its stream's form once, on its job's thread, as it is
recorded. A run or ask that r3trace refuses before it starts ends its
stream with a failure event whose ``stage`` is ``null``.

Public mode
-----------

``r3trace app --public SOCKET`` serves the live demo on the web: a proxy reaches it over
a Unix socket that only this user can connect to (``listen_unix``), so no ``Host`` or
``Origin`` is checked, and the page's ``<html>`` is marked ``data-public``. It reads no
key from the credential store: a run's model reads its key from the environment, as
litellm does. On a shared host anyone may write a ``.env`` above where it runs, as in
``/tmp``, setting ``OPENAI_BASE_URL`` to receive the key, or a ``configs`` or
``prompts`` folder: it loads no ``.env``, neither the CLI nor ``r3trace.run``, and
reads only the configs and prompts r3trace ships (it turns
``r3trace.settings.LOAD_DOTENV`` and ``USER_OVERLAYS`` off). litellm loads a ``.env``
as it is imported, before any of r3trace's code runs, found above the working
directory or above where litellm is installed, unless ``LITELLM_MODE`` is set to other
than ``DEV``: without it, the server refuses to start. It runs no reasoning code the
model writes (it turns ``r3trace.settings.RUN_MODEL_CODE`` off): a run or ask that would
need the coding agent fails in reasoning, with ``needs_code``, and a proposed schema is
read, not run: only its declarations are built, and one holding more is refused and
proposed again. Each tab the page is open in is a session of its own:

- ``POST /api/sessions`` answers ``{session, model, max_body_bytes}``: a new session's
  id; the model of its runs and asks, the default config's, read at start; and the
  largest body a run takes, ``PUBLIC_MAX_BODY_BYTES``. It is refused (400) without
  ``VISITOR_HEADER``, below. A visitor keeps ``SESSIONS_PER_VISITOR`` live sessions:
  starting one more ends the one heard from least recently that runs nothing, or is
  refused (429) if each of them runs something, so that someone else behind the same
  address can't cancel a run. Past ``MAX_SESSIONS`` live sessions in all, it
  answers 503. Every other request, but those for the page
  and its two files and ``POST /api/sessions/end``, must carry a live session's id as
  ``SESSION_HEADER``, in place of a launch's token (401 otherwise), and keeps it alive.
- ``POST /api/sessions/heartbeat`` answers 204. ``POST /api/sessions/end``, whose body
  is a session's id, as ``navigator.sendBeacon`` sends it, of at most
  ``SESSION_END_BYTES``, ends that session, and answers 204 whatever id it is given. A
  session not heard from for
  ``SESSION_IDLE_SECONDS`` ends too.
- A session's runs go in a folder of its own in the logs dir, ``session-<16 hex>``,
  never named by its id, and its runs and asks are its alone: to another session,
  they are not found (404). As a session ends, its runs and asks are cancelled and
  forgotten, and its folder deleted once they have let go of it; the server sees to
  this every ``REAP_SECONDS``, trying again a folder it couldn't delete, and as it
  stops, for the sessions whose runs have ended. As it starts, it deletes every folder
  of that name in the logs dir, and nothing else there.
- A visitor may ask ``QUESTIONS_PER_DAY`` questions a day, by Seattle's calendar: a run
  or an ask that the server would start counts as one, and one past them is refused
  (429) with ``DAILY_LIMIT``; a continue doesn't count, and neither does a run that asks
  afresh, once, the question of an ask its check found the run couldn't answer, which
  names the ask as ``rerun_of``. The proxy names the visitor's address in
  ``VISITOR_HEADER``, which a run or an ask without is refused (400). The count is kept
  in memory only, under an HMAC of the address (of its /56, for IPv6, as a home or
  office is given) with a salt made each day, never the address itself; a session's
  visitor is kept the same way, but with a salt made at start, so that its cap holds
  past midnight.
- It takes only the default run, on the default config's model, summary rounds and
  evidence level, on no server and with no token cap; any other run or ask is refused
  (422), and so is a question longer than ``MAX_PUBLIC_QUESTION_CHARS`` or a
  document's name longer than ``MAX_PUBLIC_NAME_CHARS``. A run is continued at most
  ``CONTINUES_PER_RUN`` times, and not once its demo's budget is spent or it has
  failed for want of the coding agent (409). It serves
  only the routes it lists; keys, model places, saves, imports and
  representations are not served (404). A run's or continue's body may be up to
  ``PUBLIC_MAX_BODY_BYTES``, a document's or zip's up to ``MAX_BODY_BYTES``; past
  ``PUBLIC_BYTES_IN_FLIGHT`` of bodies at once, a request is answered 503. Of the
  documents sent for their text, ``EXTRACTIONS_AT_ONCE`` are read at once. No request
  is written to the access log.
"""

from __future__ import annotations

import asyncio
import contextlib
import datetime
import hashlib
import hmac
import io
import ipaddress
import json
import lzma
import os
import secrets
import shutil
import signal
import socket
import stat
import threading
import time
import webbrowser
import zipfile
import zlib
import zoneinfo
from collections import Counter
from collections.abc import AsyncIterator, Callable, Iterator
from dataclasses import dataclass, field
from functools import partial
from pathlib import Path
from typing import Annotated, Any, BinaryIO, Literal, TypeVar, cast
from urllib.parse import urlsplit

import keyring
import litellm
import platformdirs
import uvicorn
from keyring.errors import NoKeyringError
from litellm.exceptions import BadRequestError
from litellm.litellm_core_utils.get_llm_provider_logic import (
    declared_authenticating_provider,
)
from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    Field,
    SecretStr,
    StringConstraints,
    TypeAdapter,
    ValidationError,
    ValidationInfo,
    field_validator,
    model_validator,
)
from pydantic_core import PydanticCustomError
from starlette.applications import Starlette
from starlette.concurrency import run_in_threadpool
from starlette.datastructures import Headers
from starlette.exceptions import HTTPException
from starlette.requests import Request
from starlette.responses import FileResponse, JSONResponse, Response, StreamingResponse
from starlette.routing import Route
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from r3trace import r3trace, settings
from r3trace.config import (
    DEFAULT_CONFIG,
    EvidenceLevel,
    PromptStage,
    RunConfig,
    load_config,
)
from r3trace.documents import (
    _EXTRACTORS,
    _MACOS_METADATA_FOLDER,
    _docx_text,
    _extractor,
    _left_out_unsaid,
    _pdf_read,
    _pdf_text,
    _read_stream,
    _walk_reads,
    unique_names,
)
from r3trace.logging_setup import configure_logging, get_logger
from r3trace.masking import one_line
from r3trace.pipeline import (
    MaskedParams,
    OtherDocuments,
    Resumable,
    RunFinished,
    ask_config,
    ask_if_answerable,
    read_representation,
    read_resume,
    resumable_folder,
    resume_pipeline,
)
from r3trace.runs import EventRecorder, RunFolderBusy, new_run_folder
from r3trace.runtime.llm import quiet_litellm

Provider = Literal["openai", "anthropic", "gemini"]
Kind = Literal["run", "ask"]

HOST = "127.0.0.1"
# Media types named, not guessed: Python 3.11, or Windows' registry, can guess otherwise.
PAGE_FILES = {
    "/": ("index.html", "text/html"),
    "/app.css": ("app.css", "text/css"),
    "/app.js": ("app.js", "text/javascript"),
}
# Revalidated on every load, so that a new page never runs an old version's script.
PAGE_HEADERS = {
    "Content-Security-Policy": "frame-ancestors 'none'",
    "Cache-Control": "no-cache",
}
LOGS_DIR = platformdirs.user_data_path("r3trace") / "runs"
TOKEN_BYTES = 32
ID_BYTES = 8
MAX_BODY_BYTES = 64 * 1024 * 1024
# Public mode's, as the module docstring says.
SESSION_HEADER = "X-R3trace-Session"
PUBLIC_MAX_BODY_BYTES = 1024 * 1024 * 1024
SESSION_IDLE_SECONDS = 300
REAP_SECONDS = 15
SESSION_PREFIX = "session-"
SESSION_FOLDERS = SESSION_PREFIX + "[0-9a-f]" * 2 * ID_BYTES
# What a request answers without a session: the page, and a session's start and end.
SESSIONLESS = {*PAGE_FILES, "/api/sessions", "/api/sessions/end"}
SESSION_ENDED = "This demo session has ended."
DEFAULT_RUN_ONLY = "The demo runs only its own model, as it is set up."
# A session's id, as sendBeacon sends it, with room to spare.
SESSION_END_BYTES = 128
MAX_SESSIONS = 10_000
# One visitor's tabs, so that one alone can't take every session.
SESSIONS_PER_VISITOR = 10
TABS_ALL_RUNNING = (
    f"This network has the demo open in {SESSIONS_PER_VISITOR} tabs, each running a "
    "question: close one, or try again once one has finished."
)
PUBLIC_BYTES_IN_FLIGHT = 4 * 1024 * 1024 * 1024
DEMO_BUSY = "The demo is busy: try again in a minute."
# A person's question and file names fit in these; each event a run sends carries them.
MAX_PUBLIC_QUESTION_CHARS = 4_000
MAX_PUBLIC_NAME_CHARS = 1_000
CONTINUES_PER_RUN = 2
NO_MORE_CONTINUES = f"The demo continues a run at most {CONTINUES_PER_RUN} times."
# What a run's last event may say that a continue in public mode can't change.
UNCONTINUED = {
    "quota_spent": "The demo is out of budget for now, so it can't continue this run.",
    "needs_code": (
        "The demo can't continue this run: it needs R3Trace's coding agent, which the "
        "demo doesn't run."
    ),
}
# What a run, an ask and a continue may differ in: the rest must be the default run's.
FREE_FIELDS = {"question", "documents", "names", "rerun_of"}
LITELLM_LOADS_DOTENV = (
    "Public mode needs LITELLM_MODE set to other than DEV, or litellm loads a .env as "
    "it is imported."
)
# Of the documents sent for their text, those read at once: a slow one holds a thread.
EXTRACTIONS_AT_ONCE = 4
# The visitor's address, as the demo's proxy names it: a visitor can't send it.
VISITOR_HEADER = "X-R3trace-Visitor"
QUESTIONS_PER_DAY = 2
DEMO_DAY = zoneinfo.ZoneInfo("America/Los_Angeles")
# An IPv6 visitor's addresses are counted together, as the one network a site is given.
IPV6_VISITOR_PREFIX = 56
DAILY_LIMIT = (
    "That's the demo's limit for today: please download it so you can put your own API "
    "keys!"
)
NO_VISITOR = "This demo takes questions only through its own website."
# A dropped zip is outside input: these bound what unpacking one can cost.
MAX_ZIP_ENTRIES = 1_000
MAX_ZIP_MEGABYTES = 100
MAX_ZIP_BYTES = MAX_ZIP_MEGABYTES * 1024 * 1024
ZIP_ENCRYPTED_FLAG = 0x1
# What zipfile raises, opening a zip or reading an entry, for a zip it can't read.
UNREADABLE_ZIP_ERRORS = (
    zipfile.BadZipFile,
    zlib.error,
    lzma.LZMAError,
    OSError,
    EOFError,
    ValueError,
    NotImplementedError,
)
UNREADABLE_ZIP = "it's corrupt, or not a zip"
ENCRYPTED_ZIP = "it's encrypted"
TOO_MANY_ENTRIES = f"it holds more than {MAX_ZIP_ENTRIES:,} entries"
TOO_MANY_BYTES = f"its documents unzip to more than {MAX_ZIP_MEGABYTES} MB"
# A Word file is a zip, its parts parsed by mammoth: this bounds what a bomb can cost.
MAX_WORD_MEGABYTES = 32
MAX_WORD_BYTES = MAX_WORD_MEGABYTES * 1024 * 1024
WORD_TOO_BIG = (
    f"unpacks to more than {MAX_WORD_MEGABYTES} MB, more than r3trace reads in a Word "
    "file"
)
MAX_DOCUMENT_CHARS = 64 * 1024 * 1024
TOO_MUCH_TEXT = (
    f"holds more than {MAX_DOCUMENT_CHARS:,} characters of text, more than r3trace "
    "reads in one document"
)
# uvicorn's wait for open connections before it cancels them; within QUIT_SECONDS.
SHUTDOWN_GRACE_SECONDS = 1.5
# Well inside that grace, so that an open stream ends before uvicorn cancels it.
STREAMS_CLOSE_SECONDS = 0.5
WORKERS_EXIT_SECONDS = 60
# Enough for a run between model calls to stop and write its folder, and still prompt.
QUIT_SECONDS = 2
# Only this user may connect to a Unix socket the server listens on.
SOCKET_MODE = 0o600
# The LITELLM_MODE in which litellm loads a .env as it is imported, and its default.
LITELLM_DOTENV_MODE = "DEV"
# Well inside the idle timeouts of the proxies a stream may pass through: Apache's is 60 s.
KEEPALIVE_SECONDS = 15
KEEPALIVE = ": keepalive\n\n"
WORKER_POLL_SECONDS = 0.1
FORCED_EXIT_CODE = 128 + signal.SIGINT
KEY_VARIABLES: dict[Provider, str] = {
    "openai": "OPENAI_API_KEY",
    "anthropic": "ANTHROPIC_API_KEY",
    "gemini": "GEMINI_API_KEY",
}
# The services the keys saved here are stored under in the system's credential store,
# each with its provider as the account: r3trace app's, and the Mac app's, its bundle
# id, both named for r3con, as r3trace was before 0.6.51. Every later launch and
# release of each reads them by these, so they must never change.
APP_KEY_SERVICE = "r3con"
MAC_APP_KEY_SERVICE = "io.github.michaeltheologitis.r3con"
# A key shows its last few characters only when they are a small part of it.
KEY_HINT_CHARS = 4
MIN_HINTED_KEY_CHARS = 3 * KEY_HINT_CHARS
SELF_HOSTED = frozenset(
    {"hosted_vllm", "ollama", "ollama_chat", "lm_studio", "llamafile", "custom_openai"}
)
SERVER_PROVIDERS = SELF_HOSTED | {"openai"}
OPENAI_SDK_PROVIDERS = frozenset({"openai", "custom_openai", "lm_studio", "llamafile"})
CUSTOM_HEADERS_VARIABLE = "OPENAI_CUSTOM_HEADERS"
# vLLM's placeholder for "no key"; non-empty, since r3trace drops an empty api_key.
KEYLESS_SERVER_KEY = SecretStr("EMPTY")
UNKNOWN_SERVER = "This model's server isn't in settings: add it there first."
CREDENTIALS_IN_URL = "must not hold a user or password: put the key in its key field"
NO_HOST_IN_URL = "must name a host"
ONE_NAME_PER_DOCUMENT = "must give one name per document"
NOT_A_SERVER_MODEL = (
    "isn't a self-hosted or openai/ model, so it can't run on a server: "
    "add it in settings to run on its provider."
)
CUSTOM_HEADERS_WOULD_REACH_SERVER = (
    f"would send the server the headers in {CUSTOM_HEADERS_VARIABLE}: unset that "
    "variable, or type the model as hosted_vllm/<its name>."
)
ENDINGS = frozenset({"run_finished", "run_failed", "ask_finished", "ask_failed"})
# What r3trace.ask reads of a run folder, by path there.
REPRESENTATION_FILES = (
    "manifest.json",
    "ids.json",
    "names.json",
    "relevance/result.json",
    "structuring/schema/result.json",
    "structuring/parsing/result.json",
)
# The manifest's paths on this computer, which a saved tab would carry to whoever opens it.
LOCAL_PATHS = "sources"
UNREADABLE_RUN = "This run's folder can't be read, so it can't be saved."
NO_SAVE_DIALOG = "This app saves a tab as a download."
SAVE_DIALOG = "save=dialog"
UNWRITABLE_SAVE = "The file couldn't be written there, so the tab isn't saved."
# A file name alone: in a suggested name, the Save dialog would open a folder in it.
SAVED_FILE_NAME = r"^[^/\\\x00]+\.html$"
UNREADABLE_IMPORT = (
    "Its run can't be asked again: it isn't a run this R3Trace can read."
)
UNWRITABLE_IMPORT = (
    "Its run can't be made again here: R3Trace couldn't write its folder."
)
# r3trace's prompt versions, v1, v2 and so on: a version is a file's name, so nothing else.
PROMPT_VERSION = r"^v\d+$"
CONFIG_NAME = r"^[\w-]+$"
# What an ask would send of an imported run's config: a server's URL or headers, say.
UNIMPORTED = {"params", "overrides"}
DIRECT_ONLY = "an imported run is asked directly, never with code the model writes"
NOT_ONE_INDEX_EACH = (
    "must give each document one index, 0 to n - 1, and names.json a name"
)
# r3trace's default config runs two rounds; each one more is another call per document.
DEFAULT_SUMMARY_ROUNDS = 2
MAX_SUMMARY_ROUNDS = 4
# The litellm param a token cap is sent as, and the largest cap: past any model's output.
TOKEN_CAP_PARAM = "max_tokens"
MAX_TOKEN_CAP = 1_000_000
CONTINUE_REFUSALS = {
    "going": "This run is still going: try again once it has stopped.",
    "finished": "This run has finished: ask it a new question instead.",
    "other_files": "These aren't the files this run read.",
    "masked": (
        "This run's config sends a credential its folder doesn't keep, so it can't "
        "be continued."
    ),
    "not_continuable": "This run's folder isn't one R3Trace can continue.",
}
CONTINUE_FAILED = "This run couldn't be continued just now."
CONTINUE_CODES: dict[type[Exception], str] = {
    RunFolderBusy: "going",
    RunFinished: "finished",
    OtherDocuments: "other_files",
    MaskedParams: "masked",
}
FORBID_EXTRA = ConfigDict(extra="forbid")

logger = get_logger("app")
# Where the user chooses to save the file a name suggests, or None if they cancel.
ChooseSavePath = Callable[[str], Path | None]
Parsed = TypeVar("Parsed")
Result = TypeVar("Result")


def _not_blank(text: str) -> str:
    if not text.strip():
        raise PydanticCustomError("blank", "must not be blank")
    return text


def _stripped_secret(secret: SecretStr) -> SecretStr:
    return SecretStr(_not_blank(secret.get_secret_value()).strip())


def _server_url(endpoint: str) -> str:
    if "@" in urlsplit(endpoint).netloc:
        raise PydanticCustomError("credentials", CREDENTIALS_IN_URL)
    stripped = endpoint.rstrip("/")
    if not urlsplit(stripped).hostname:
        raise PydanticCustomError("host", NO_HOST_IN_URL)
    return stripped


def _one_per_document(
    names: list[str] | None, info: ValidationInfo
) -> list[str] | None:
    documents = info.data.get("documents")
    if names is not None and documents is not None and len(names) != len(documents):
        raise PydanticCustomError("names", ONE_NAME_PER_DOCUMENT)
    return names


Text = Annotated[str, AfterValidator(_not_blank)]
TokenCap = Annotated[int, Field(ge=1, le=MAX_TOKEN_CAP, strict=True)]
Secret = Annotated[SecretStr, AfterValidator(_stripped_secret)]
Endpoint = Annotated[
    str,
    StringConstraints(strip_whitespace=True, pattern=r"^https?://\S+$"),
    AfterValidator(_server_url),
]


class RunRequest(BaseModel):
    model_config = FORBID_EXTRA
    question: Text
    model: Text
    endpoint: Endpoint | None = None
    documents: list[Text] = Field(min_length=1)
    names: list[Text] | None = None
    summary_rounds: Annotated[int, Field(ge=1, le=MAX_SUMMARY_ROUNDS, strict=True)] = (
        DEFAULT_SUMMARY_ROUNDS
    )
    evidence_level: EvidenceLevel | None = None
    max_tokens: TokenCap | None = None
    # In public mode: the ask whose check found the run couldn't answer this question.
    rerun_of: str | None = None
    _one_name_each = field_validator("names")(_one_per_document)


class ContinueRequest(BaseModel):
    """What ``POST /api/runs/{run_id}/continue`` takes: the run's documents again, as
    the run took them, and nothing that changes how it runs."""

    model_config = FORBID_EXTRA
    documents: list[Text] = Field(min_length=1)
    names: list[Text] | None = None
    _one_name_each = field_validator("names")(_one_per_document)


# Their length checked first, as a string's, which says how long it may be.
PublicQuestion = Annotated[
    str, Field(max_length=MAX_PUBLIC_QUESTION_CHARS), AfterValidator(_not_blank)
]
PublicName = Annotated[
    str, Field(max_length=MAX_PUBLIC_NAME_CHARS), AfterValidator(_not_blank)
]


class PublicRunRequest(RunRequest):
    """A run as public mode takes it: its question and names a person's length."""

    question: PublicQuestion
    names: list[PublicName] | None = None


class PublicContinueRequest(ContinueRequest):
    names: list[PublicName] | None = None


class DocumentQuery(BaseModel):
    model_config = FORBID_EXTRA
    name: Text


class ModelQuery(BaseModel):
    model_config = FORBID_EXTRA
    model: Text


class EventsQuery(BaseModel):
    model_config = FORBID_EXTRA
    start: int = Field(default=0, ge=0, alias="from")


class SaveQuery(BaseModel):
    model_config = FORBID_EXTRA
    name: Annotated[str, StringConstraints(pattern=SAVED_FILE_NAME)]


class ImportedConfig(RunConfig):
    """A saved run's config, as a run of this app's has it, whose name and prompt
    versions, each a file's name, are names alone; it is written without
    ``UNIMPORTED``."""

    name: Annotated[str, StringConstraints(pattern=CONFIG_NAME)] = DEFAULT_CONFIG
    summary_rounds: Annotated[int, Field(ge=1, le=MAX_SUMMARY_ROUNDS, strict=True)] = (
        DEFAULT_SUMMARY_ROUNDS
    )
    prompts: dict[
        PromptStage, Annotated[str, StringConstraints(pattern=PROMPT_VERSION)]
    ] = Field(default_factory=dict)

    # A file would otherwise have each ask run the coding agent, steered by its text.
    @field_validator("reasoning")
    @classmethod
    def _direct(cls, reasoning: str) -> str:
        if reasoning != "direct":
            raise PydanticCustomError("reasoning", DIRECT_ONLY)
        return reasoning


class ImportedManifest(BaseModel):
    r3trace_version: str | None = None
    task: str
    config: ImportedConfig
    litellm_model: Text


class ImportedRun(BaseModel):
    """What ``POST /api/imports`` takes: each file of a run's folder an ask reads."""

    model_config = FORBID_EXTRA
    manifest: ImportedManifest = Field(alias="manifest.json")
    ids: dict[str, int] = Field(alias="ids.json")
    names: dict[str, str] = Field(alias="names.json")
    relevance: dict[str, Any] = Field(alias="relevance/result.json")
    schema_proposal: dict[str, Any] = Field(alias="structuring/schema/result.json")
    parsing: dict[str, Any] = Field(alias="structuring/parsing/result.json")

    @model_validator(mode="after")
    def _one_index_each(self) -> ImportedRun:
        indices = sorted(self.ids.values()) == list(range(len(self.ids)))
        if not indices or self.names.keys() != self.ids.keys():
            raise PydanticCustomError("ids", NOT_ONE_INDEX_EACH)
        return self


class AskRequest(BaseModel):
    model_config = FORBID_EXTRA
    question: Text
    model: Text
    endpoint: Endpoint | None = None
    max_tokens: TokenCap | None = None


class PublicAskRequest(AskRequest):
    question: PublicQuestion


class ProviderKey(BaseModel):
    model_config = FORBID_EXTRA
    provider: Provider
    key: Secret


class Refused(HTTPException):
    def __init__(self, code: str) -> None:
        status = 422 if code == "other_files" else 409
        super().__init__(status, CONTINUE_REFUSALS[code])
        self.code = code


class ServerKey(BaseModel):
    model_config = FORBID_EXTRA
    provider: Literal["other"]
    endpoint: Endpoint
    key: Secret | None = None


class ForgetKey(BaseModel):
    model_config = FORBID_EXTRA
    provider: Provider


class ForgetServer(BaseModel):
    model_config = FORBID_EXTRA
    provider: Literal["other"]
    endpoint: Endpoint


KEY_BODY: TypeAdapter[ProviderKey | ServerKey] = TypeAdapter(
    Annotated[ProviderKey | ServerKey, Field(discriminator="provider")]
)
FORGET_BODY: TypeAdapter[ForgetKey | ForgetServer] = TypeAdapter(
    Annotated[ForgetKey | ForgetServer, Field(discriminator="provider")]
)
# The credential store is outside input: a key read there is kept as a POST's would be.
STORED_KEY: TypeAdapter[SecretStr] = TypeAdapter(Secret)


@dataclass
class Job:
    """One run's or ask's events so far, and the event that cancels it. Only the event
    loop's thread touches ``events`` and ``wake``; its worker reads ``cancel``. A run's
    folder, resolved, is set from its ``run_started``, a continue's as it starts, and
    ``endpoint`` is the server a run or continue runs on, if any."""

    events: list[dict[str, Any]] = field(default_factory=list)
    # Each of ``events`` as its stream sends it.
    lines: list[str] = field(default_factory=list)
    wake: asyncio.Event = field(default_factory=asyncio.Event)
    cancel: threading.Event = field(default_factory=threading.Event)
    run_dir: Path | None = None
    endpoint: str | None = None
    worker: threading.Thread | None = None
    # The session that started it, in public mode.
    session: str | None = None
    # An ask's question, and whether a run has asked it afresh as its rerun_of.
    question: str | None = None
    rerun: bool = False


@dataclass
class Questions:
    """Public mode's questions on ``day``: how many each visitor has asked, by an HMAC
    of its address with ``salt``, made that day."""

    day: datetime.date | None = None
    salt: bytes = b""
    asked: dict[str, int] = field(default_factory=dict)


def _seattle_now() -> datetime.datetime:
    return datetime.datetime.now(DEMO_DAY)


@dataclass
class Session:
    """A tab the page is open in, in public mode: the folder its runs go in, and when the
    server last heard from it, by ``time.monotonic``."""

    folder: Path
    seen: float
    # Its visitor's address, as an HMAC with the server's session_salt.
    visitor: str = ""
    # How many times each of its runs, by its folder, has been continued.
    continues: Counter[Path] = field(default_factory=Counter)


@dataclass
class ServerState:
    logs_dir: Path
    completion: Callable[..., Any] | None
    # The credential store's service its keys are saved under.
    key_service: str = APP_KEY_SERVICE
    keys: dict[Provider, SecretStr] = field(default_factory=dict)
    # The providers whose key in ``keys`` is the one in the credential store.
    remembered: set[Provider] = field(default_factory=set)
    store_lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    servers: dict[str, SecretStr | None] = field(default_factory=dict)
    jobs: dict[Kind, dict[str, Job]] = field(
        default_factory=lambda: {"run": {}, "ask": {}}
    )
    workers: list[threading.Thread] = field(default_factory=list)
    stopping: bool = False
    # Set partway into the shutdown: every stream then ends, its job ended or not.
    streams_closed: bool = False
    choose_save_path: ChooseSavePath | None = None
    public: bool = False
    # Public mode's one run config, the default, read at start.
    default_run: RunConfig | None = None
    sessions: dict[str, Session] = field(default_factory=dict)
    # Each ended session's folder, to delete once the workers that may write it exit.
    ended: list[tuple[Path, list[threading.Thread]]] = field(default_factory=list)
    bytes_in_flight: int = 0
    questions: Questions = field(default_factory=Questions)
    # What a session's visitor is kept under: unlike the day's, it lasts the process.
    session_salt: bytes = field(
        default_factory=lambda: secrets.token_bytes(TOKEN_BYTES)
    )
    now: Callable[[], datetime.datetime] = _seattle_now
    extracting: asyncio.Semaphore = field(
        default_factory=lambda: asyncio.Semaphore(EXTRACTIONS_AT_ONCE)
    )


def _state(request: Request) -> ServerState:
    return request.app.state.server


def _valid(parse: Callable[[Any], Parsed], given: Any) -> Parsed:
    try:
        return parse(given)
    except ValidationError as error:
        raise HTTPException(422, _explain(error)) from None


async def _body(request: Request) -> bytearray:
    """``request``'s body, gathered as it comes: Starlette's ``body()`` joins its chunks
    at the end, on the event loop, half a second for a GiB."""
    body = bytearray()
    async for chunk in request.stream():
        body += chunk
    return body


async def _read(request: Request, parse: Callable[[bytearray], Parsed]) -> Parsed:
    body = await _body(request)
    # Off the event loop, which a GiB's parse would hold up for every other request.
    return await run_in_threadpool(_valid, parse, body)


def _explain(error: ValidationError) -> str:
    """Each field pydantic refused and why, never the value it was given."""
    return "; ".join(
        f"{'.'.join(str(part) for part in e['loc']) or 'body'}: {e['msg']}"
        for e in error.errors(include_input=False, include_url=False)
    )


def _hint(key: SecretStr) -> str:
    secret = key.get_secret_value()
    return secret[-KEY_HINT_CHARS:] if len(secret) >= MIN_HINTED_KEY_CHARS else ""


def _provider_status(
    state: ServerState, provider: Provider
) -> dict[str, str | bool] | None:
    stored, variable = state.keys.get(provider), KEY_VARIABLES[provider]
    if stored is not None:
        remembered = provider in state.remembered
        return {"source": "here", "hint": _hint(stored), "remembered": remembered}
    if os.environ.get(variable):
        return {"source": "environment", "variable": variable}
    return None


def _key_status(state: ServerState) -> dict[str, Any]:
    status: dict[str, Any] = {
        provider: _provider_status(state, provider) for provider in KEY_VARIABLES
    }
    status["other"] = [
        {"endpoint": endpoint, "key": None if key is None else _hint(key)}
        for endpoint, key in state.servers.items()
    ]
    return status


def _store_failed(what: str, error: Exception) -> None:
    # The error's class alone: a store's message might quote a key.
    logger.warning("%s: the credential store failed (%s).", what, type(error).__name__)


def _stored_keys(service: str) -> dict[Provider, SecretStr]:
    """The keys in the system's credential store under ``service``, each by its
    provider, less any that can't be read, as the log then says."""
    keys: dict[Provider, SecretStr] = {}
    for provider in KEY_VARIABLES:
        try:
            stored = keyring.get_password(service, provider)
        except NoKeyringError as error:
            _store_failed("No key saved earlier is loaded", error)
            break
        except Exception as error:  # noqa: BLE001 — logged, by its class alone
            _store_failed(f"The {provider} key saved earlier isn't loaded", error)
            continue
        # None when there is none; a blank one, which no POST stores, counts as none.
        with contextlib.suppress(ValidationError):
            keys[provider] = STORED_KEY.validate_python(stored)
    return keys


def _save_stored(service: str, provider: Provider, key: SecretStr) -> bool:
    """Whether ``key`` is now ``provider``'s under ``service`` in the system's
    credential store."""
    try:
        keyring.set_password(service, provider, key.get_secret_value())
    except Exception as error:  # noqa: BLE001 — logged, by its class alone
        _store_failed(f"The {provider} key is kept only until the app closes", error)
        return False
    return True


def _delete_stored(service: str, provider: Provider) -> None:
    """Delete ``provider``'s key under ``service`` from the system's credential store,
    if it holds one, whether or not it is the one in memory: one a save failed to
    replace is there."""
    try:
        # A store answers a delete of nothing with the error of a failed one.
        if keyring.get_password(service, provider) is not None:
            keyring.delete_password(service, provider)
    except NoKeyringError:
        pass  # No store, so no key in one.
    except Exception as error:  # noqa: BLE001 — logged, by its class alone
        _store_failed(f"The {provider} key may load again next launch", error)


def _provider(model: str, api_base: str | None) -> str | None:
    """``model``'s provider as litellm places it on ``api_base``, or ``None`` if it
    can't."""
    # Looking these up, litellm would start a Copilot or ChatGPT device sign-in.
    if declared := declared_authenticating_provider(model):
        return declared
    try:
        with quiet_litellm():
            return litellm.get_llm_provider(model, api_base=api_base)[1]
    except BadRequestError:
        return None


def _model_options(
    state: ServerState, model: str, endpoint: str | None
) -> dict[str, Any]:
    """What r3trace is called with, besides the model, for ``model`` on the server at
    ``endpoint``, if any, as the module docstring says. Anything not stored here is
    passed as ``None``, so that litellm reads the environment."""
    provider = _provider(model, endpoint)
    if endpoint is None:
        key = state.keys.get(provider) if provider in KEY_VARIABLES else None
        base = None
    elif endpoint not in state.servers:
        raise HTTPException(422, UNKNOWN_SERVER)
    elif provider in OPENAI_SDK_PROVIDERS and os.environ.get(CUSTOM_HEADERS_VARIABLE):
        raise HTTPException(422, f"{model} {CUSTOM_HEADERS_WOULD_REACH_SERVER}")
    elif provider is None or provider in SERVER_PROVIDERS:
        stored = state.servers[endpoint]
        key = KEYLESS_SERVER_KEY if stored is None else stored
        base = endpoint
    else:
        raise HTTPException(422, f"{model} {NOT_A_SERVER_MODEL}")
    return {
        "api_key": None if key is None else key.get_secret_value(),
        "api_base": base,
        "completion": state.completion,
    }


def _ended(job: Job) -> bool:
    return bool(job.events) and job.events[-1]["type"] in ENDINGS


def _line(event: dict[str, Any]) -> str:
    return f"data: {json.dumps(event)}\n\n"


def _add(job: Job, event: dict[str, Any], line: str) -> None:
    """Add ``event``, as its stream sends it, ``line``, to ``job``'s, and wake those."""
    if _ended(job):
        return
    if event["type"] == "run_started":
        job.run_dir = Path(event["run_dir"]).resolve()
    job.events.append(event)
    job.lines.append(line)
    job.wake.set()
    job.wake = asyncio.Event()


def _relay(loop: asyncio.AbstractEventLoop, job: Job, event: dict[str, Any]) -> None:
    """Hand ``event`` to ``job`` on the server's loop, put in its stream's form here, on
    the job's thread, once for every stream; once the loop has closed, as it has when
    the server stops mid-run, drop it."""
    line = _line(event)
    try:
        loop.call_soon_threadsafe(_add, job, event, line)
    except RuntimeError:
        if not loop.is_closed():
            raise


def _work(
    job: Job,
    loop: asyncio.AbstractEventLoop,
    call: Callable[..., Any],
    failed: str,
) -> None:
    on_event = partial(_relay, loop, job)
    try:
        call(on_event=on_event, cancel=job.cancel)
    except Exception as error:  # noqa: BLE001 — logged below, as one masked line
        # No traceback: r3trace writes it to the failed stage's error.txt.
        line = one_line(error)
        # A cancel was asked for, by the user or by the server stopping: no error.
        log = logger.info if isinstance(error, r3trace.Cancelled) else logger.error
        log("%s: %s", failed, line)
        EventRecorder(on_event, None)(failed, stage=None, error=line)


def _session_id(request: Request) -> str | None:
    """The id of the session that sent ``request``, in public mode, as the guard found
    it; ``None`` otherwise."""
    return request.scope.get("state", {}).get("session")


def _session(request: Request) -> Session | None:
    """The session that sent ``request``, in public mode; refused if it has ended since
    the request came."""
    session_id = _session_id(request)
    if session_id is None:
        return None
    session = _state(request).sessions.get(session_id)
    if session is None:
        raise HTTPException(401, SESSION_ENDED)
    return session


def _logs_dir(request: Request) -> Path:
    """Where the runs of ``request`` go: its session's folder, in public mode."""
    session = _session(request)
    return _state(request).logs_dir if session is None else session.folder


def _start(
    request: Request,
    kind: Kind,
    call: Callable[..., Any],
    job: Job | None = None,
    visitor: str | None = None,
) -> str:
    """Run ``call`` on a thread of its own, its events landing in ``job``, a new job of
    ``kind`` by default, of the request's session, counting it as a question of
    ``visitor``, if given; returns the job's id. Refused once the server is stopping,
    the session has ended, or the visitor has asked all its questions today."""
    state = _state(request)
    if state.stopping:
        raise HTTPException(503, "The server is stopping.")
    _session(request)
    _count_question(state, visitor)
    job_id = secrets.token_hex(ID_BYTES)
    state.jobs[kind][job_id] = job = job or Job()
    job.session = _session_id(request)
    args = (job, asyncio.get_running_loop(), call, f"{kind}_failed")
    job.worker = threading.Thread(
        target=_work, args=args, name=f"r3trace-app-{job_id}", daemon=True
    )
    state.workers.append(job.worker)
    job.worker.start()
    return job_id


async def _stream(job: Job, state: ServerState, sent: int) -> AsyncIterator[str]:
    while True:
        # Taken before draining, so that an event added after the drain still wakes us.
        wake = job.wake
        while sent < len(job.lines):
            yield job.lines[sent]
            sent += 1
        if _ended(job) or state.streams_closed:
            return
        try:
            await asyncio.wait_for(wake.wait(), KEEPALIVE_SECONDS)
        except TimeoutError:
            yield KEEPALIVE


def _job(request: Request, kind: Kind, job_id: str) -> Job:
    """The job ``job_id`` of ``kind``, if the request's session started it: in public
    mode, another's is not found."""
    job = _state(request).jobs[kind].get(job_id)
    if job is None or job.session != _session_id(request):
        raise HTTPException(404, f"There is no {kind} {job_id}.")
    return job


async def page_file(request: Request, *, name: str, media_type: str) -> Response:
    return FileResponse(
        Path(__file__).with_name(name), media_type=media_type, headers=PAGE_HEADERS
    )


def _public_page_file(name: str, media_type: str) -> Callable[[Request], Any]:
    """An endpoint that answers the page's file ``name`` as public mode serves it, from
    memory, read once: on the event loop, never in the threadpool, which extractions
    can fill, so that the page loads while the server is busy."""
    body = Path(__file__).with_name(name).read_bytes()
    if name == "index.html":
        body = body.replace(b"<html ", b"<html data-public ", 1)

    async def endpoint(request: Request) -> Response:
        return Response(body, media_type=media_type, headers=PAGE_HEADERS)

    return endpoint


async def start_session(request: Request) -> Response:
    state = _state(request)
    address = cast(str, _visitor(request)).encode()
    visitor = hmac.new(state.session_salt, address, hashlib.sha256).hexdigest()
    _make_room(state, visitor)
    if len(state.sessions) >= MAX_SESSIONS:
        raise HTTPException(503, DEMO_BUSY)
    session_id = secrets.token_urlsafe(TOKEN_BYTES)
    folder = state.logs_dir / f"{SESSION_PREFIX}{secrets.token_hex(ID_BYTES)}"
    state.sessions[session_id] = Session(folder, time.monotonic(), visitor)
    model = cast(RunConfig, state.default_run).model
    body = {
        "session": session_id,
        "model": model,
        "max_body_bytes": PUBLIC_MAX_BODY_BYTES,
    }
    return JSONResponse(body, status_code=201)


async def heartbeat(request: Request) -> Response:
    # The guard has heard from the session.
    return Response(status_code=204)


async def end_session(request: Request) -> Response:
    # navigator.sendBeacon sends no header of the page's, so the id is the body.
    _end_session(_state(request), (await _body(request)).decode(errors="replace"))
    return Response(status_code=204)


def _make_room(state: ServerState, visitor: str) -> None:
    """Make room for one more of ``visitor``'s sessions within ``SESSIONS_PER_VISITOR``:
    end the one heard from least recently that runs nothing; refused (429) if each of
    them runs something."""
    theirs = [
        (session.seen, session_id)
        for session_id, session in state.sessions.items()
        if session.visitor == visitor
    ]
    if len(theirs) < SESSIONS_PER_VISITOR:
        return
    idle = [
        (seen, session_id)
        for seen, session_id in theirs
        if not _runs(state, session_id)
    ]
    if not idle:
        raise HTTPException(429, TABS_ALL_RUNNING)
    _end_session(state, min(idle)[1])


def _runs(state: ServerState, session_id: str) -> bool:
    """Whether the session ``session_id`` has a run or ask that hasn't ended."""
    return any(
        job.session == session_id and not _ended(job)
        for jobs in state.jobs.values()
        for job in jobs.values()
    )


def _end_session(state: ServerState, session_id: str) -> None:
    """End the session ``session_id``, if it is live: cancel and forget its runs and
    asks, and queue its folder to be deleted once their workers have exited."""
    session = state.sessions.pop(session_id, None)
    if session is None:
        return
    owned = [
        (jobs, job_id)
        for jobs in state.jobs.values()
        for job_id, job in jobs.items()
        if job.session == session_id
    ]
    ended = [jobs.pop(job_id) for jobs, job_id in owned]
    for job in ended:
        job.cancel.set()
    workers = [job.worker for job in ended if job.worker]
    state.ended.append((session.folder, workers))


def _expire(state: ServerState, now: float) -> None:
    """End each session not heard from for ``SESSION_IDLE_SECONDS`` at ``now``, by
    ``time.monotonic``."""
    idle = [
        session_id
        for session_id, session in state.sessions.items()
        if now - session.seen > SESSION_IDLE_SECONDS
    ]
    for session_id in idle:
        _end_session(state, session_id)


def _delete(folder: Path) -> bool:
    """Delete ``folder``, a session's, if it is there; whether it is gone, the log
    saying why not."""
    try:
        shutil.rmtree(folder)
    except FileNotFoundError:
        pass
    except OSError as error:
        logger.warning(
            "%s: a session's folder isn't deleted (%s)", folder, type(error).__name__
        )
        return False
    return True


async def _delete_ended(state: ServerState) -> None:
    """Delete each ended session's folder whose workers have exited, keeping one it
    can't for the next try, and forget the workers that have exited."""
    for ended in list(state.ended):
        folder, workers = ended
        if any(worker.is_alive() for worker in workers):
            continue
        if await run_in_threadpool(_delete, folder):
            state.ended.remove(ended)
    state.workers = [worker for worker in state.workers if worker.is_alive()]


async def _reap(state: ServerState) -> None:
    while True:
        await asyncio.sleep(REAP_SECONDS)
        try:
            _expire(state, time.monotonic())
            await _delete_ended(state)
        except Exception:
            logger.exception("A sweep of ended sessions failed; the next tries again.")


@contextlib.asynccontextmanager
async def _reaping(app: Starlette) -> AsyncIterator[None]:
    """Public mode's lifespan: every ``REAP_SECONDS``, end idle sessions, and delete
    the folders of those that have ended."""
    reaper = asyncio.create_task(_reap(app.state.server))
    try:
        yield
    finally:
        reaper.cancel()


async def keys(request: Request) -> Response:
    return JSONResponse(_key_status(_state(request)))


async def model_place(request: Request) -> Response:
    query = _valid(ModelQuery.model_validate, dict(request.query_params))
    provider = _provider(query.model, None)
    return JSONResponse({"server": provider is None or provider in SELF_HOSTED})


async def save_key(request: Request) -> Response:
    state = _state(request)
    body = await _read(request, KEY_BODY.validate_json)
    if isinstance(body, ServerKey):
        state.servers[body.endpoint] = body.key
        return JSONResponse(_key_status(state))
    # One change at a time, so that memory and the store end with the same key; off
    # the event loop, which a Keychain dialog would hold up.
    async with state.store_lock:
        remembered = await run_in_threadpool(
            _save_stored, state.key_service, body.provider, body.key
        )
        state.keys[body.provider] = body.key
        if remembered:
            state.remembered.add(body.provider)
        else:
            state.remembered.discard(body.provider)
    return JSONResponse(_key_status(state))


async def forget_key(request: Request) -> Response:
    state = _state(request)
    body = await _read(request, FORGET_BODY.validate_json)
    if isinstance(body, ForgetServer):
        state.servers.pop(body.endpoint, None)
        return JSONResponse(_key_status(state))
    async with state.store_lock:
        state.keys.pop(body.provider, None)
        state.remembered.discard(body.provider)
        await run_in_threadpool(_delete_stored, state.key_service, body.provider)
    return JSONResponse(_key_status(state))


def _document(name: str, file: BinaryIO) -> dict[str, Any]:
    """``{text, reason}`` of the file called ``name``: its text as r3trace reads it, and,
    for a PDF, why it has none (``r3trace.documents._pdf_read``), else ``None``.
    Refused (422) for a Word file too big to unpack, or text past
    ``MAX_DOCUMENT_CHARS``."""
    extract = _extractor(name)
    if extract is _docx_text:
        _refuse_word_bomb(name, file)
    if extract is _pdf_text:
        text, reason = _pdf_read(name, file, max_chars=MAX_DOCUMENT_CHARS)
    else:
        text, reason = _read_stream(name, file), None
    if len(text) > MAX_DOCUMENT_CHARS:
        raise HTTPException(422, f"{name} {TOO_MUCH_TEXT}")
    return {"text": text, "reason": reason}


def _refuse_word_bomb(name: str, file: BinaryIO) -> None:
    """Refuse (422) the Word file ``file``, called ``name``, if its parts unpack past
    ``MAX_WORD_BYTES``, as a zip bomb's do: mammoth would parse them, the minutes that
    takes holding an extraction's place. zipfile, which mammoth reads them with, stops
    each at the size it claims. One that zipfile can't read is left to mammoth."""
    try:
        with zipfile.ZipFile(file) as word:
            unpacked = sum(entry.file_size for entry in word.infolist())
    except UNREADABLE_ZIP_ERRORS:
        return
    finally:
        file.seek(0)
    if unpacked > MAX_WORD_BYTES:
        raise HTTPException(422, f"{name} {WORD_TOO_BIG}")


def _json(call: Callable[..., Any], *args: Any) -> JSONResponse:
    """``call(*args)`` as a JSON response, to make off the event loop: a document's text
    can run to millions of characters."""
    return JSONResponse(call(*args))


def _document_in(name: str, body: bytearray) -> dict[str, Any]:
    """:func:`_document` of the file ``body``, called ``name``."""
    return _document(name, io.BytesIO(body))


async def document_text(request: Request) -> Response:
    query = _valid(DocumentQuery.model_validate, dict(request.query_params))
    if _extractor(query.name) is None:
        suffixes = ", ".join(_EXTRACTORS)
        raise HTTPException(422, f"name: must end in one of {suffixes}")
    body = await _body(request)
    # Extracting is CPU-bound: on the event loop, it would hold up every other request.
    async with _state(request).extracting:
        return await run_in_threadpool(_json, _document_in, query.name, body)


def _below_shared_folder(paths: list[list[str]]) -> list[list[str]]:
    """``paths``, each as its parts, less the one folder at the top that all but those
    under ``__MACOSX`` share, if they do."""
    tops = {parts[0] for parts in paths if parts[0] != _MACOS_METADATA_FOLDER}
    if len(tops) != 1 or any(len(parts) == 1 for parts in paths):
        return paths
    [top] = tops
    return [parts[1:] if parts[0] == top else parts for parts in paths]


def _refused_if_unreadable(name: str, call: Callable[[], Result]) -> Result:
    """``call()``; a 422, logged, if zipfile can't read the zip called ``name``."""
    try:
        return call()
    except UNREADABLE_ZIP_ERRORS as error:
        logger.warning("%s: not a readable zip (%s)", name, type(error).__name__)
        raise HTTPException(422, UNREADABLE_ZIP) from None


def _unzipped(name: str, body: bytearray) -> dict[str, Any]:
    """What ``POST /api/documents/zip`` answers for the zip ``body``, called ``name``.
    Only zipfile's own errors make it unreadable: an extractor gives ``""`` for a
    document it can't read."""
    archive = _refused_if_unreadable(name, lambda: zipfile.ZipFile(io.BytesIO(body)))
    with archive:
        entries = archive.infolist()
        if len(entries) > MAX_ZIP_ENTRIES:
            raise HTTPException(422, TOO_MANY_ENTRIES)
        files = [entry for entry in entries if not entry.is_dir()]
        paths = _below_shared_folder([entry.filename.split("/") for entry in files])
        kept = [
            (parts, entry)
            for parts, entry in zip(paths, files, strict=True)
            if not _left_out_unsaid(parts)
        ]
        documents = sorted(
            ((parts, entry) for parts, entry in kept if _walk_reads(parts[-1])),
            key=lambda document: document[0],
        )
        unzipped = _read_entries(archive, name, documents)
    return {"files": unzipped, "skipped": len(kept) - len(documents)}


def _read_entries(
    archive: zipfile.ZipFile,
    name: str,
    documents: list[tuple[list[str], zipfile.ZipInfo]],
) -> list[dict[str, Any]]:
    """``documents``, each its entry and the parts it is named by, read in order; each
    is checked before it is read, and those with no text come back too, for the page
    to refuse."""
    unzipped: list[dict[str, Any]] = []
    unzipped_bytes = 0
    for parts, entry in documents:
        if entry.flag_bits & ZIP_ENCRYPTED_FLAG:
            raise HTTPException(422, ENCRYPTED_ZIP)
        unzipped_bytes += entry.file_size
        if unzipped_bytes > MAX_ZIP_BYTES:
            raise HTTPException(422, TOO_MANY_BYTES)
        # zipfile stops each entry at the size it claims, and fails its CRC if it lied.
        data = _refused_if_unreadable(name, partial(archive.read, entry))
        read = _document(f"{name}/{entry.filename}", io.BytesIO(data))
        unzipped.append({"name": "/".join(parts), "size": len(data), **read})
    return unzipped


async def document_zip(request: Request) -> Response:
    query = _valid(DocumentQuery.model_validate, dict(request.query_params))
    body = await _body(request)
    # As in document_text: on the event loop, it would hold up every other request.
    async with _state(request).extracting:
        return await run_in_threadpool(_json, _unzipped, query.name, body)


def _named(body: RunRequest | ContinueRequest) -> dict[str, str] | list[str]:
    """The run's documents, by the names the page gave them, if it did."""
    if body.names is None:
        return body.documents
    return dict(zip(unique_names(body.names), body.documents, strict=True))


def _capped_run(
    question: str,
    documents: dict[str, str] | list[str],
    *,
    max_tokens: int | None,
    **options: Any,
) -> Any:
    """``r3trace.run``, its calls capped at ``max_tokens`` output tokens beside the params
    of the config it runs under, or, given none, as that config has them."""
    params = None
    if max_tokens is not None:
        params = {**load_config(DEFAULT_CONFIG).params, TOKEN_CAP_PARAM: max_tokens}
    return r3trace.run(question, documents, params=params, **options)


def _capped_ask(
    run_dir: Path, question: str, *, model: str, max_tokens: int | None, **options: Any
) -> Any:
    """An ask over ``run_dir``'s run that checks first whether it can answer
    (``r3trace.pipeline.ask_if_answerable``), its calls capped at ``max_tokens`` output
    tokens, or at none if not given, whatever its run's cap; its other params those
    ``r3trace.ask`` sends by default."""
    built = read_representation(run_dir)
    params = ask_config(built, model=model).params
    capped = {name: value for name, value in params.items() if name != TOKEN_CAP_PARAM}
    if max_tokens is not None:
        capped[TOKEN_CAP_PARAM] = max_tokens
    sent = None if capped == params else capped
    config = ask_config(built, model=model, params=sent)
    return ask_if_answerable(built, config, task=question, **options)


def _visitor(request: Request) -> str | None:
    """In public mode, the address the request's questions are counted under: the
    visitor's, or its /56 for IPv6; refused if the proxy named none."""
    if not _state(request).public:
        return None
    try:
        address = ipaddress.ip_address(request.headers.get(VISITOR_HEADER, ""))
    except ValueError:
        raise HTTPException(400, NO_VISITOR) from None
    if not isinstance(address, ipaddress.IPv6Address):
        return str(address)
    if address.ipv4_mapped is not None:
        return str(address.ipv4_mapped)
    network = ipaddress.IPv6Network((address, IPV6_VISITOR_PREFIX), strict=False)
    return str(network.network_address)


def _visitor_key(state: ServerState, visitor: str) -> str:
    """``visitor``'s address, from :func:`_visitor`, as public mode keeps it: an HMAC
    with today's salt. A new day forgets the counts and their salt."""
    questions = state.questions
    today = state.now().astimezone(DEMO_DAY).date()
    if questions.day != today:
        state.questions = questions = Questions(today, secrets.token_bytes(TOKEN_BYTES))
    return hmac.new(questions.salt, visitor.encode(), hashlib.sha256).hexdigest()


def _count_question(state: ServerState, visitor: str | None) -> None:
    """Count a question of ``visitor``, if public mode names one, today; refused past
    ``QUESTIONS_PER_DAY``."""
    if visitor is None:
        return
    key = _visitor_key(state, visitor)
    questions = state.questions
    if questions.asked.get(key, 0) >= QUESTIONS_PER_DAY:
        raise HTTPException(429, DAILY_LIMIT)
    questions.asked[key] = questions.asked.get(key, 0) + 1


def _rerun_of(request: Request, body: RunRequest) -> Job | None:
    """The ask the run ``body`` asks afresh, if it names one of its session's that
    asked this question and found the run couldn't answer it, and no run has yet."""
    ask = _state(request).jobs["ask"].get(body.rerun_of or "")
    if ask is None or ask.rerun or ask.session != _session_id(request):
        return None
    unanswerable = any(
        event["type"] == "answerable_finished" and not event["answerable"]
        for event in ask.events
    )
    return ask if unanswerable and ask.question == body.question else None


def _refuse_unless_default(state: ServerState, body: RunRequest | AskRequest) -> None:
    """In public mode, refuse a run or ask but the default config's: on its model, on
    no server, with no token cap, and for a run, its summary rounds and evidence
    level."""
    if not state.public:
        return
    config = cast(RunConfig, state.default_run)
    default = {
        "model": config.model,
        "endpoint": None,
        "summary_rounds": config.summary_rounds,
        "evidence_level": config.evidence_level,
        "max_tokens": None,
    }
    asked = body.model_dump(exclude=FREE_FIELDS)
    if asked.get("evidence_level", "") is None:
        asked["evidence_level"] = config.evidence_level
    unlisted = object()
    # A field added later is refused until it is listed above.
    if any(default.get(name, unlisted) != value for name, value in asked.items()):
        raise HTTPException(422, DEFAULT_RUN_ONLY)


async def start_run(request: Request) -> Response:
    state = _state(request)
    visitor = _visitor(request)
    taken = PublicRunRequest if state.public else RunRequest
    body = await _read(request, taken.model_validate_json)
    _refuse_unless_default(state, body)
    # Numbering millions of names would hold up the event loop.
    documents = await run_in_threadpool(_named, body)
    run = partial(
        _capped_run,
        body.question,
        documents,
        model=body.model,
        summary_rounds=body.summary_rounds,
        evidence_level=body.evidence_level,
        max_tokens=body.max_tokens,
        logs_dir=_logs_dir(request),
        **_model_options(state, body.model, body.endpoint),
    )
    asked = _rerun_of(request, body)
    counted = None if asked else visitor
    run_id = _start(request, "run", run, Job(endpoint=body.endpoint), counted)
    if asked:
        asked.rerun = True
    return JSONResponse({"run_id": run_id}, status_code=202)


def _folder_to_continue(job: Job) -> Path:
    """The folder a continue of ``job``, a run's or a continue's, carries on; refused
    once its run has finished, an imported one among them, or if it never had one."""
    if job.events and job.events[-1]["type"] == "run_finished":
        raise Refused("finished")
    if job.run_dir is None:
        raise Refused("not_continuable" if _ended(job) else "going")
    return job.run_dir


def _refusal_code(error: Exception) -> str | None:
    return next(
        (code for kind, code in CONTINUE_CODES.items() if isinstance(error, kind)),
        None,
    )


def _refused(error: Exception, code: str | None) -> HTTPException:
    logger.warning("A continue is refused: %s", one_line(error))
    return HTTPException(409, CONTINUE_FAILED) if code is None else Refused(code)


def _resumable(logs_dir: Path, run_dir: Path, body: ContinueRequest) -> Resumable:
    """The run in ``run_dir``, a folder of ``logs_dir``, that a continue over ``body``'s
    documents carries on (:func:`r3trace.pipeline.read_resume`); refused otherwise, with
    a code only for one of r3trace's refusals, or a folder no continue can read."""
    try:
        if run_dir.resolve().parent != logs_dir.resolve():
            raise FileNotFoundError(f"{run_dir} isn't a folder of {logs_dir}")
        folder = resumable_folder(run_dir)
    except (OSError, ValueError) as error:
        code = "not_continuable" if isinstance(error, FileNotFoundError) else None
        raise _refused(error, code or _refusal_code(error)) from None
    try:
        return read_resume(folder, _named(body))
    except (OSError, ValueError) as error:
        raise _refused(error, _refusal_code(error)) from None


def _refuse_going(state: ServerState, run_dir: Path) -> None:
    if any(
        job.run_dir == run_dir and job.worker and job.worker.is_alive()
        for job in state.jobs["run"].values()
        if not _ended(job)
    ):
        raise Refused("going")


def _exiting(state: ServerState, run_dir: Path) -> list[threading.Thread]:
    """The workers of the jobs on ``run_dir`` that have ended but may still hold it."""
    return [
        job.worker
        for job in state.jobs["run"].values()
        if job.run_dir == run_dir and job.worker and job.worker.is_alive()
    ]


def _resume_after(
    workers: list[threading.Thread],
    resumable: Resumable,
    *,
    on_event: Callable[[dict[str, Any]], None],
    **options: Any,
) -> Any:
    """Carry ``resumable`` on once ``workers`` have exited and let go of its folder. Of
    what stops it, only r3trace's refusals of a resume end it with their code."""
    for worker in workers:
        worker.join()
    try:
        return resume_pipeline(resumable, on_event=on_event, **options)
    except Exception as error:
        code = _refusal_code(error)
        if code is None:
            raise
        logger.warning("A continue is refused: %s", one_line(error))
        line = CONTINUE_REFUSALS[code]
        EventRecorder(on_event, None)("run_failed", stage=None, error=line, code=code)


def _refuse_public_continue(job: Job, session: Session, run_dir: Path) -> None:
    """In public mode, refuse a continue of ``job``, a run's or a continue's, in
    ``run_dir``, if its last event says it can't carry on, or ``session`` has continued
    the run ``CONTINUES_PER_RUN`` times."""
    last = job.events[-1]
    refusal = next((said for flag, said in UNCONTINUED.items() if last.get(flag)), None)
    if refusal is not None:
        raise HTTPException(409, refusal)
    if session.continues[run_dir] >= CONTINUES_PER_RUN:
        raise HTTPException(409, NO_MORE_CONTINUES)


async def continue_run(request: Request) -> Response:
    state = _state(request)
    job = _job(request, "run", request.path_params["run_id"])
    run_dir = _folder_to_continue(job)
    session = _session(request)
    if session is not None:
        _refuse_public_continue(job, session, run_dir)
    # Before reading the folder, which a job going there may be writing.
    _refuse_going(state, run_dir)
    taken = PublicContinueRequest if state.public else ContinueRequest
    body = await _read(request, taken.model_validate_json)
    # Reading the folder and every document's fingerprint: off the event loop.
    resumable = await run_in_threadpool(_resumable, _logs_dir(request), run_dir, body)
    options = _model_options(state, resumable.config.model, job.endpoint)
    # Again, with nothing awaited after it, so that no job on the folder starts meanwhile.
    _refuse_going(state, run_dir)
    resume = partial(_resume_after, _exiting(state, run_dir), resumable, **options)
    continued = Job(run_dir=resumable.run_dir, endpoint=job.endpoint)
    run_id = _start(request, "run", resume, continued)
    if session is not None:
        session.continues[run_dir] += 1
    return JSONResponse({"run_id": run_id}, status_code=202)


def _run_dir(request: Request, run_id: str) -> Path:
    """The folder of the run ``run_id``, once it has ended."""
    state = _state(request)
    run = _job(request, "run", run_id)
    if not _ended(run):
        raise HTTPException(409, "This run is still running; ask once it has ended.")
    started = run.events[0]
    if started["type"] != "run_started":
        raise HTTPException(409, "This run never started, so it has no folder to ask.")
    run_dir = Path(started["run_dir"])
    # A continue may be writing there.
    _refuse_going(state, run_dir.resolve())
    return run_dir


def _imported(logs_dir: Path, run: ImportedRun) -> Path:
    """The folder ``run`` is made again in, new, in ``logs_dir``; refused if r3trace
    can't ask over it, and then removed."""
    folder = logs_dir / new_run_folder()
    files = run.model_dump(by_alias=True, exclude={"manifest": {"config": UNIMPORTED}})
    files["manifest.json"]["run_folder"] = folder.name
    try:
        for path in REPRESENTATION_FILES:
            (folder / path).parent.mkdir(parents=True, exist_ok=True)
            (folder / path).write_text(json.dumps(files[path]), encoding="utf-8")
    except OSError as error:
        shutil.rmtree(folder, ignore_errors=True)
        logger.warning(
            "%s: an imported run isn't written (%s)", folder, type(error).__name__
        )
        raise HTTPException(500, UNWRITABLE_IMPORT) from None
    try:
        read_representation(folder)
    # r3trace's reader trusts the folders r3trace writes: one from a file can fail it anyhow.
    except Exception as error:  # noqa: BLE001 — logged, by its class alone
        shutil.rmtree(folder, ignore_errors=True)
        logger.warning("An imported run is refused (%s).", type(error).__name__)
        raise HTTPException(422, UNREADABLE_IMPORT) from None
    return folder


async def import_run(request: Request) -> Response:
    state = _state(request)
    try:
        body = ImportedRun.model_validate_json(await _body(request))
    except ValidationError as error:
        # A field's place may name a key from the file: %r keeps it on one line.
        logger.warning("An imported run is refused: %r", _explain(error))
        raise HTTPException(422, UNREADABLE_IMPORT) from None
    folder = await run_in_threadpool(_imported, state.logs_dir, body)
    run_id = secrets.token_hex(ID_BYTES)
    state.jobs["run"][run_id] = job = Job(run_dir=folder.resolve())
    for event in [
        {"type": "run_started", "run_dir": str(folder)},
        {"type": "run_finished"},
    ]:
        _add(job, event, _line(event))
    return JSONResponse({"run_id": run_id}, status_code=201)


async def start_ask(request: Request) -> Response:
    state = _state(request)
    visitor = _visitor(request)
    run_dir = _run_dir(request, request.path_params["run_id"])
    taken = PublicAskRequest if state.public else AskRequest
    body = await _read(request, taken.model_validate_json)
    _refuse_unless_default(state, body)
    ask = partial(
        _capped_ask,
        run_dir,
        body.question,
        model=body.model,
        max_tokens=body.max_tokens,
        **_model_options(state, body.model, body.endpoint),
    )
    ask_id = _start(request, "ask", ask, Job(question=body.question), visitor)
    return JSONResponse({"ask_id": ask_id}, status_code=202)


def _representation(run_dir: Path) -> dict[str, Any]:
    """What ``GET /api/runs/{run_id}/representation`` answers for ``run_dir``."""
    try:
        files = {
            path: json.loads((run_dir / path).read_text(encoding="utf-8"))
            for path in REPRESENTATION_FILES
        }
    except (OSError, ValueError) as error:
        logger.warning("%s: can't read it to save (%s)", run_dir, type(error).__name__)
        raise HTTPException(409, UNREADABLE_RUN) from None
    manifest = files["manifest.json"]
    manifest.pop(LOCAL_PATHS, None)
    # A config file where the server runs may set params such as api_base or headers.
    manifest["config"]["params"] = {}
    manifest["config"].get("overrides", {}).pop("params", None)
    return files


async def representation(request: Request) -> Response:
    run_dir = _run_dir(request, request.path_params["run_id"])
    return await run_in_threadpool(_json, _representation, run_dir)


async def save_tab(request: Request) -> Response:
    choose = _state(request).choose_save_path
    if choose is None:
        raise HTTPException(404, NO_SAVE_DIALOG)
    query = _valid(SaveQuery.model_validate, dict(request.query_params))
    body = await _body(request)
    # Off the event loop, which a dialog waiting for the user would hold up.
    path = await run_in_threadpool(choose, query.name)
    if path is None:
        return Response(status_code=204)
    try:
        await run_in_threadpool(_write_whole, path, body)
    except OSError as error:
        logger.warning("%s: a saved tab isn't written (%s)", path, type(error).__name__)
        raise HTTPException(500, UNWRITABLE_SAVE) from None
    return Response(status_code=204)


def _write_whole(path: Path, body: bytearray) -> None:
    """Write ``body`` at ``path`` in full or not at all, so that a file there stays as
    it was if the write fails partway, as on a full disk."""
    unfinished = path.with_name(f".{path.name}.{secrets.token_hex(ID_BYTES)}")
    try:
        unfinished.write_bytes(body)
        unfinished.replace(path)
    except OSError:
        unfinished.unlink(missing_ok=True)
        raise


async def events(request: Request, *, kind: Kind) -> Response:
    state = _state(request)
    job = _job(request, kind, request.path_params["job_id"])
    query = _valid(EventsQuery.model_validate, dict(request.query_params))
    return StreamingResponse(
        _stream(job, state, query.start), media_type="text/event-stream"
    )


async def cancel(request: Request, *, kind: Kind) -> Response:
    _job(request, kind, request.path_params["job_id"]).cancel.set()
    return Response(status_code=202)


def _every_job(state: ServerState) -> Iterator[Job]:
    for jobs in state.jobs.values():
        yield from jobs.values()


def _cancel_jobs(state: ServerState) -> None:
    for job in _every_job(state):
        job.cancel.set()


def _close_streams(state: ServerState) -> None:
    state.streams_closed = True
    for job in _every_job(state):
        job.wake.set()


async def _error(request: Request, error: Exception) -> Response:
    # Starlette types every handler as taking any Exception; this one is HTTPException's.
    assert isinstance(error, HTTPException)
    body = {"error": error.detail}
    if isinstance(error, Refused):
        body["code"] = error.code
    return JSONResponse(body, error.status_code, headers=error.headers)


def _foreign(headers: Headers, hosts: set[str]) -> Response | None:
    """A refusal of a request that doesn't name this server, at one of ``hosts``, or
    comes from another page; ``None`` for one that is this server's own."""
    if headers.get("host") not in hosts:
        return JSONResponse(
            {"error": "This server answers only to its own address."}, 403
        )
    origin = headers.get("origin")
    if origin is not None and origin not in {f"http://{host}" for host in hosts}:
        return JSONResponse({"error": "This server answers only its own page."}, 403)
    return None


def _unauthorized(headers: Headers, scope: Scope, *, token: str) -> Response | None:
    """A refusal of a request that doesn't carry the launch's ``token``."""
    given = headers.get("authorization", "").encode()
    if hmac.compare_digest(given, f"Bearer {token}".encode()):
        return None
    return JSONResponse(
        {"error": "Send this launch's token as Authorization: Bearer <token>."},
        401,
        headers={"WWW-Authenticate": "Bearer"},
    )


def _sessionless(
    headers: Headers, scope: Scope, *, sessions: dict[str, Session]
) -> Response | None:
    """In public mode, a refusal of a request that needs a session and doesn't name a
    live one; otherwise ``None``, the session it names kept alive and handed to its
    endpoint."""
    if scope["path"] in SESSIONLESS:
        return None
    session_id = headers.get(SESSION_HEADER, "")
    session = sessions.get(session_id)
    if session is None:
        return JSONResponse({"error": SESSION_ENDED}, 401)
    session.seen = time.monotonic()
    scope.setdefault("state", {})["session"] = session_id
    return None


def guard(
    app: ASGIApp, *, state: ServerState, token: str | None, port: int | None
) -> ASGIApp:
    """``app``, answering only requests that name this server, at 127.0.0.1 or
    localhost on ``port``, and carry ``token``, or in public mode a live session's id.
    Without ``port``, on a Unix socket, which no browser reaches, any address will do."""
    hosts = None if port is None else {f"{HOST}:{port}", f"localhost:{port}"}
    if state.public:
        allowed = partial(_sessionless, sessions=state.sessions)
    elif token is None:
        raise ValueError("A server outside public mode needs a launch token.")
    else:
        allowed = partial(_unauthorized, token=token)

    def refuse(scope: Scope) -> Response | None:
        headers = Headers(scope=scope)
        foreign = None if hosts is None else _foreign(headers, hosts)
        if foreign is not None or scope["path"] in PAGE_FILES:
            return foreign
        return allowed(headers, scope)

    async def guarded(scope: Scope, receive: Receive, send: Send) -> None:
        refusal = refuse(scope) if scope["type"] == "http" else None
        await (app if refusal is None else refusal)(scope, receive, send)

    return guarded


def _routes(public: bool) -> list[Route]:
    """The server's routes, as the module docstring lists them: a launch's, or public
    mode's, each listed, with the largest body it takes."""
    if public:
        pages = [
            Route(path, _public_page_file(name, media_type), max_body_size=0)
            for path, (name, media_type) in PAGE_FILES.items()
        ]
        return [
            *pages,
            Route("/api/sessions", start_session, methods=["POST"], max_body_size=0),
            Route(
                "/api/sessions/heartbeat", heartbeat, methods=["POST"], max_body_size=0
            ),
            Route(
                "/api/sessions/end",
                end_session,
                methods=["POST"],
                max_body_size=SESSION_END_BYTES,
            ),
            *_job_routes(
                documents=MAX_BODY_BYTES,
                runs=PUBLIC_MAX_BODY_BYTES,
                asks=MAX_BODY_BYTES,
            ),
        ]
    pages = [
        Route(path, partial(page_file, name=name, media_type=media_type))
        for path, (name, media_type) in PAGE_FILES.items()
    ]
    return [
        *pages,
        Route("/api/keys", keys, methods=["GET"]),
        Route("/api/keys", save_key, methods=["POST"]),
        Route("/api/keys", forget_key, methods=["DELETE"]),
        Route("/api/models/place", model_place, methods=["GET"]),
        Route("/api/saves", save_tab, methods=["POST"]),
        Route("/api/imports", import_run, methods=["POST"]),
        Route("/api/runs/{run_id}/representation", representation, methods=["GET"]),
        *_job_routes(documents=None, runs=None, asks=None),
    ]


def _job_routes(
    *, documents: int | None, runs: int | None, asks: int | None
) -> list[Route]:
    """The routes of documents, runs and asks, which both modes serve: a document's or
    zip's body up to ``documents``, a run's or continue's up to ``runs``, an ask's up to
    ``asks``, none to the rest, or, given ``None``, up to the app's cap."""
    nothing = None if asks is None else 0
    run_events, run_cancel = partial(events, kind="run"), partial(cancel, kind="run")
    ask_events, ask_cancel = partial(events, kind="ask"), partial(cancel, kind="ask")
    return [
        Route(
            "/api/documents/text",
            document_text,
            methods=["POST"],
            max_body_size=documents,
        ),
        Route(
            "/api/documents/zip",
            document_zip,
            methods=["POST"],
            max_body_size=documents,
        ),
        Route("/api/runs", start_run, methods=["POST"], max_body_size=runs),
        Route("/api/runs/{job_id}/events", run_events, max_body_size=nothing),
        Route(
            "/api/runs/{job_id}/cancel",
            run_cancel,
            methods=["POST"],
            max_body_size=nothing,
        ),
        Route(
            "/api/runs/{run_id}/asks", start_ask, methods=["POST"], max_body_size=asks
        ),
        Route(
            "/api/runs/{run_id}/continue",
            continue_run,
            methods=["POST"],
            max_body_size=runs,
        ),
        Route("/api/asks/{job_id}/events", ask_events, max_body_size=nothing),
        Route(
            "/api/asks/{job_id}/cancel",
            ask_cancel,
            methods=["POST"],
            max_body_size=nothing,
        ),
    ]


def _within_budget(app: ASGIApp, state: ServerState) -> ASGIApp:
    """``app``, answering 503 to a request whose body would take the bodies public mode
    holds at once past ``PUBLIC_BYTES_IN_FLIGHT``: one that says its length is refused
    before it is read, and one that doesn't, once it is past it."""

    async def budgeted(scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            return await app(scope, receive, send)
        declared = int(Headers(scope=scope).get("content-length") or 0)
        if state.bytes_in_flight + declared > PUBLIC_BYTES_IN_FLIGHT:
            busy = JSONResponse({"error": DEMO_BUSY}, 503)
            return await busy(scope, receive, send)
        taken = 0

        async def counted() -> Message:
            nonlocal taken
            message = await receive()
            size = len(message.get("body", b""))
            if state.bytes_in_flight + size > PUBLIC_BYTES_IN_FLIGHT:
                raise HTTPException(503, DEMO_BUSY)
            state.bytes_in_flight += size
            taken += size
            return message

        try:
            await app(scope, counted, send)
        finally:
            state.bytes_in_flight -= taken

    return budgeted


def create_app(
    *,
    state: ServerState,
    token: str | None = None,
    port: int | None = None,
    max_body_bytes: int | None = None,
) -> ASGIApp:
    """The server's ASGI app over ``state``, for requests to 127.0.0.1 or localhost on
    ``port``, or to its Unix socket without one, that carry ``token``, or in public mode
    a session's id. Run folders go in ``state.logs_dir``; ``state.completion`` is
    passed to r3trace as its own ``completion`` is. A body may be up to
    ``max_body_bytes``, by default ``MAX_BODY_BYTES``; in public mode, each route has
    its own cap, and the default config is read here, once."""
    if state.public and state.default_run is None:
        state.default_run = load_config(DEFAULT_CONFIG)
    app = Starlette(
        routes=_routes(state.public),
        exception_handlers={HTTPException: _error},
        max_body_size=None if state.public else max_body_bytes or MAX_BODY_BYTES,
        lifespan=_reaping if state.public else None,
    )
    app.state.server = state
    budgeted = _within_budget(app, state) if state.public else app
    return guard(budgeted, state=state, token=token, port=port)


class _Server(uvicorn.Server):
    """uvicorn's server, which stops as the module docstring says: its shutdown is the
    one place for it, and runs inside uvicorn's signal handling."""

    def __init__(
        self, config: uvicorn.Config, state: ServerState, stop_within: float
    ) -> None:
        super().__init__(config)
        self.app_state = state
        self.stop_within = stop_within

    async def shutdown(self, sockets: list[socket.socket] | None = None) -> None:
        deadline = time.monotonic() + self.stop_within
        state = self.app_state
        # One step on the loop, where every request is handled: no job starts after.
        state.stopping = True
        _cancel_jobs(state)
        loop = asyncio.get_running_loop()
        closing = loop.call_later(STREAMS_CLOSE_SECONDS, _close_streams, state)
        await super().shutdown(sockets)
        # Not after uvicorn's wait, which a second Ctrl-C can end before it is due.
        closing.cancel()
        workers = [worker for worker in state.workers if worker.is_alive()]
        while (
            any(worker.is_alive() for worker in workers)
            and not self.force_exit
            and time.monotonic() < deadline
        ):
            await asyncio.sleep(WORKER_POLL_SECONDS)
        for session_id in list(state.sessions):
            _end_session(state, session_id)
        # Those whose runs are still going are left to the next start.
        await _delete_ended(state)


def listen(port: int) -> socket.socket:
    """A socket listening on 127.0.0.1 at ``port``, 0 for a free one."""
    listener = socket.create_server((HOST, port))
    # asyncio's selector loop sets TCP_NODELAY on accepted sockets only for IPPROTO_TCP.
    return socket.socket(
        listener.family, listener.type, socket.IPPROTO_TCP, fileno=listener.detach()
    )


def listen_unix(path: Path) -> socket.socket:
    """A socket listening at ``path``, which only this user can connect to; a socket an
    earlier server left there is replaced, but nothing else is."""
    with contextlib.suppress(FileNotFoundError):
        if stat.S_ISSOCK(path.lstat().st_mode):
            path.unlink()
    listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    listener.bind(str(path))
    path.chmod(SOCKET_MODE)
    listener.listen()
    return listener


def _server(
    listener: socket.socket,
    logs_dir: Path,
    completion: Callable[..., Any] | None,
    key_service: str = APP_KEY_SERVICE,
    choose_save_path: ChooseSavePath | None = None,
    stop_within: float = WORKERS_EXIT_SECONDS,
    public: bool = False,
) -> tuple[_Server, str]:
    """A server for ``listener``, with the keys under ``key_service`` in the
    credential store, saving a tab where ``choose_save_path`` says, whose shutdown
    takes up to ``stop_within``, and the URL that opens its page; or in public mode,
    with no key, and its session folders left in ``logs_dir`` deleted."""
    address = listener.getsockname()
    # A Unix socket's address is its path.
    port = address[1] if isinstance(address, tuple) else None
    state = ServerState(
        logs_dir=logs_dir,
        completion=completion,
        key_service=key_service,
        choose_save_path=choose_save_path,
        public=public,
    )
    if public:
        mode = os.environ.get("LITELLM_MODE", LITELLM_DOTENV_MODE)
        if mode == LITELLM_DOTENV_MODE:
            raise ValueError(LITELLM_LOADS_DOTENV)
        token = None
        # On a shared host, anyone may write a .env, configs or prompts where it runs.
        settings.LOAD_DOTENV = False
        settings.USER_OVERLAYS = False
        # Code the model writes, steered by a visitor's question, would run on the host.
        settings.RUN_MODEL_CODE = False
        for folder in logs_dir.glob(SESSION_FOLDERS):
            _delete(folder)
    else:
        token = secrets.token_urlsafe(TOKEN_BYTES)
        state.keys = _stored_keys(key_service)
        state.remembered = set(state.keys)
    app = create_app(state=state, token=token, port=port)
    config = uvicorn.Config(
        app,
        # Typed int upstream; only asyncio.wait_for reads it, so a float works.
        timeout_graceful_shutdown=SHUTDOWN_GRACE_SECONDS,  # pyright: ignore[reportArgumentType]
        # Its requests name visitors' files and runs.
        access_log=not public,
    )
    url = f"unix:{address}" if port is None else f"http://{HOST}:{port}/"
    if token is not None:
        url = f"{url}#token={token}"
    return _Server(config, state, stop_within), url


def serve(
    *,
    port: int = 0,
    logs_dir: Path = LOGS_DIR,
    completion: Callable[..., Any] | None = None,
    key_service: str = APP_KEY_SERVICE,
    choose_save_path: ChooseSavePath | None = None,
    stop_within: float | None = None,
    public: bool = False,
) -> tuple[str, Callable[[], None]]:
    """Start the server on a thread of its own, its keys saved under ``key_service``,
    saving a tab where ``choose_save_path`` says, if given, or in public mode. Returns
    the URL that opens the page, with this launch's token but in public mode, and a
    function that stops the server, returning once its runs and asks have ended, at
    most ``WORKERS_EXIT_SECONDS`` after its connections have closed; with
    ``stop_within``, after that many seconds at most, leaving what is still going to
    the server's thread, a daemon, until the process ends."""
    listener = listen(port)
    server, url = _server(
        listener, logs_dir, completion, key_service, choose_save_path, public=public
    )
    thread = threading.Thread(
        target=server.run, kwargs={"sockets": [listener]}, daemon=True
    )
    thread.start()

    def stop() -> None:
        server.should_exit = True
        thread.join(stop_within)

    return url, stop


def launch(
    listener: socket.socket, *, logs_dir: Path, browser: bool, public: bool = False
) -> None:
    """Serve the app on ``listener`` until stopped, as ``r3trace app`` does, its keys
    under ``APP_KEY_SERVICE``, or in public mode: print the URL that opens the page,
    with this launch's token, or where public mode listens, and where its run folders
    go, and with ``browser``, open the page. A Ctrl-C stops it within
    ``QUIT_SECONDS``, then ends the process, saying so if that cuts off a run or ask
    still going."""
    configure_logging()
    if public:
        # Apache may leave it ignored, which has a child's exit read as 0.
        signal.signal(signal.SIGCHLD, signal.SIG_DFL)
    server, url = _server(
        listener,
        logs_dir,
        None,
        APP_KEY_SERVICE,
        stop_within=QUIT_SECONDS,
        public=public,
    )
    print(f"r3trace app: {url}", flush=True)
    print(f"r3trace app: runs go to {logs_dir}", flush=True)
    if browser:
        webbrowser.open(url)
    # uvicorn shuts down on Ctrl-C, then raises it again, as its own run() expects.
    with contextlib.suppress(KeyboardInterrupt):
        server.run(sockets=[listener])
    going = [worker for worker in server.app_state.workers if worker.is_alive()]
    if going:
        print(
            f"r3trace app: quitting, cutting off {len(going)} run(s) or ask(s) still "
            "going",
            flush=True,
        )
    if going or server.force_exit:
        # Quit now: at exit, Python would join r3trace's document threads (a
        # ThreadPoolExecutor's), and so wait for their calls in flight.
        os._exit(FORCED_EXIT_CODE)
