import asyncio
import concurrent.futures
import contextlib
import datetime
import errno
import itertools
import json
import logging
import os
import re
import shutil
import socket
import stat
import tempfile
import threading
import time
import zipfile
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from types import SimpleNamespace
from typing import Any, NoReturn, cast, get_args

import httpx2
import keyring
import litellm
import pypdf
import pytest
import yaml
from filelock import FileLock
from keyring.backend import KeyringBackend
from keyring.backends import fail
from keyring.errors import KeyringLocked, PasswordDeleteError, PasswordSetError
from litellm.exceptions import RateLimitError
from starlette.testclient import TestClient
from starlette.types import ASGIApp

from r3trace import r3trace, settings
from r3trace.app.server import (
    APP_KEY_SERVICE,
    CONTINUE_FAILED,
    CONTINUE_REFUSALS,
    CONTINUES_PER_RUN,
    DAILY_LIMIT,
    DEFAULT_RUN_ONLY,
    DEFAULT_SUMMARY_ROUNDS,
    DEMO_BUSY,
    DEMO_DAY,
    DIRECT_ONLY,
    ENCRYPTED_ZIP,
    EXTRACTIONS_AT_ONCE,
    KEYLESS_SERVER_KEY,
    MAC_APP_KEY_SERVICE,
    MAX_PUBLIC_NAME_CHARS,
    MAX_PUBLIC_QUESTION_CHARS,
    MAX_SUMMARY_ROUNDS,
    MAX_TOKEN_CAP,
    MAX_WORD_BYTES,
    MAX_ZIP_BYTES,
    MAX_ZIP_ENTRIES,
    NO_MORE_CONTINUES,
    NO_SAVE_DIALOG,
    NO_VISITOR,
    NOT_ONE_INDEX_EACH,
    PUBLIC_MAX_BODY_BYTES,
    REPRESENTATION_FILES,
    SELF_HOSTED,
    SESSION_END_BYTES,
    SESSION_ENDED,
    SESSION_HEADER,
    SESSION_IDLE_SECONDS,
    SESSIONS_PER_VISITOR,
    TABS_ALL_RUNNING,
    TOO_MANY_BYTES,
    TOO_MANY_ENTRIES,
    TOO_MUCH_TEXT,
    UNCONTINUED,
    UNREADABLE_IMPORT,
    UNREADABLE_RUN,
    UNREADABLE_ZIP,
    UNWRITABLE_IMPORT,
    UNWRITABLE_SAVE,
    VISITOR_HEADER,
    WORD_TOO_BIG,
    ZIP_ENCRYPTED_FLAG,
    ChooseSavePath,
    ServerState,
    _expire,
    _server,
    create_app,
    listen,
    listen_unix,
    serve,
)
from r3trace.documents import _EXTRACTORS, TEXT_SUFFIXES, _PdfNoText, read_documents
from r3trace.masking import MASK, one_line
from r3trace.runs import run_lock
from r3trace.settings import CONFIGS_DIR
from r3trace.stages.reasoning import CODING_AGENT_OFF
from r3trace.stages.structuring.declared import NO_MODULE_ASSIGNMENTS
from r3trace.stages.structuring.parsing import DECLARATIONS_ONLY, SchemaError
from tests.documents import (
    CERTIFICATE_ENCRYPTION,
    CORRUPT_DOCX,
    paragraph,
    write_docx,
    write_pdf,
    write_zip,
)
from tests.fakes import (
    GATE_TIMEOUT_SECONDS,
    SCHEMA_REPLY,
    FakeKeyring,
    FakeLLM,
    Request,
    Stage,
    a_parse_citation_short,
    citing,
    in_json,
    quoting_its_first_line_and_citing_all_shown,
    reading,
    silent_when,
    stage_of,
    the_runs_own_files,
    too_long,
)

litellm.suppress_debug_info = True

PORT = 8765
TOKEN = "the-launch-token"
AUTH = {"Authorization": f"Bearer {TOKEN}"}
BASE_URL = f"http://127.0.0.1:{PORT}"
MEMOS = Path(__file__).resolve().parents[2] / "examples" / "memos"
APP_DIR = Path(__file__).resolve().parents[2] / "src" / "r3trace" / "app"
LONG_RETRY_AFTER_SECONDS = 60
# Far below GATE_TIMEOUT_SECONDS, which ends a held call by itself.
STILL_WAITING_SECONDS = 0.5
KEEPALIVE_SECONDS = 0.05
# A keepalive, as a stream's lines read it.
KEPT = ": keepalive"
FORCED_EXIT_SECONDS = 5
WORKER_PREFIX = "r3trace-app-"
QUESTION = "Which contractor's sites logged the most equipment incidents in Q3?"
MODEL = "openai/gpt-6-luna"
# A bare OpenAI name that litellm's model map places from its floor, 1.103, on.
BARE_OPENAI_MODEL = "gpt-5"
# litellm's way to a model an OpenAI-compatible server serves: openai/ and its name.
SERVED_OPENAI_MODEL = "openai/google/gemma-4-12B-it"
OPENAI_KEY = "sk-stored-openai-key-1234"
OTHER_KEY = "other-endpoint-key-5678"
ENVIRONMENT_KEY = "key-from-the-environment-9012"
ENDPOINT = "http://127.0.0.1:9/v1"
SECOND_ENDPOINT = "http://127.0.0.1:11/v1"
SECOND_KEY = "second-server-key-3456"
# A known provider's URL, by which litellm places a bare name with that provider.
GROQ_ENDPOINT = "https://api.groq.com/openai/v1"
CUSTOM_HEADERS = "Authorization: Bearer custom-header-key-7890\nX-Gateway-Key: gate"
# A header's value a config file's params may send, as an OpenAI-compatible gateway takes.
GATE_KEY = "gateway-header-key-2468"
STORED_OPENAI = {"provider": "openai", "key": OPENAI_KEY}
OTHER = {"provider": "other", "endpoint": ENDPOINT, "key": OTHER_KEY}
KEYLESS_OTHER = {"provider": "other", "endpoint": ENDPOINT}
SECOND_SERVER = {"provider": "other", "endpoint": SECOND_ENDPOINT, "key": SECOND_KEY}
ASK = {"question": "Which site logged the fewest?", "model": MODEL}
PDF_TEXT = "Incidents this quarter: 7."
CORRUPT_PDF = b"%PDF-1.4 truncated garbage"
REPORT = [
    "Incidents by site:",
    [["Site", "Incidents"], ["Halloran", "7"], ["Merrow", "3"]],
    "Merrow's count is provisional.",
]
MODEL_PLACE = "/api/models/place"
DOCUMENT_TEXT = "/api/documents/text"
UNEXTRACTED = "name: must end in one of .pdf, .docx, .html, .htm"
DOCUMENT_ZIP = "/api/documents/zip"
ZIP_NAME = "memos.zip"
MEMO = "A memo.\n"
LONG_MEMO = {"memo.txt": "A memo, long enough to compress. " * 20}
# A zip entry's local header, before its name.
LOCAL_HEADER_BYTES = 30
# Where memo.txt's compressed bytes start: past its local header and its name.
LONG_MEMO_DATA_AT = LOCAL_HEADER_BYTES + len("memo.txt")
CENTRAL_DIRECTORY_ENTRY = b"PK\x01\x02"
LOCAL_ENTRY = b"PK\x03\x04"
# Where an entry's flags are in each of its two headers, and its claimed unzipped
# size in the central directory's.
CENTRAL_FLAGS_AT = 8
LOCAL_FLAGS_AT = 6
CENTRAL_SIZE_AT = 24
RUN_EVENTS = [
    "run_started",
    "relevance_started",
    "relevance_finished",
    "schema_started",
    "schema_finished",
    "parsing_started",
    "parsing_finished",
    "reasoning_started",
    "reasoning_finished",
    "claims_started",
    "claims_finished",
    "run_finished",
]
ASK_EVENTS = [
    "ask_started",
    "answerable_started",
    "answerable_finished",
    "reasoning_started",
    "reasoning_finished",
    "claims_started",
    "claims_finished",
    "ask_finished",
]
TOO_FEW_ROUNDS = "summary_rounds: Input should be greater than or equal to 1"
TOO_MANY_ROUNDS = (
    f"summary_rounds: Input should be less than or equal to {MAX_SUMMARY_ROUNDS}"
)
NOT_A_ROUND_COUNT = "summary_rounds: Input should be a valid integer"
NOT_AN_EVIDENCE_LEVEL = "evidence_level: Input should be 'sentence' or 'document'"
CAP = 64
OTHER_CAP = 128
NOT_A_CAP = "max_tokens: Input should be a valid integer"
# Each token cap a run or an ask refuses, and why.
REFUSED_CAPS = [
    ({"max_tokens": 0}, "max_tokens: Input should be greater than or equal to 1"),
    (
        {"max_tokens": MAX_TOKEN_CAP + 1},
        f"max_tokens: Input should be less than or equal to {MAX_TOKEN_CAP}",
    ),
    ({"max_tokens": "64"}, NOT_A_CAP),
    ({"max_tokens": 64.0}, NOT_A_CAP),
    ({"max_tokens": True}, NOT_A_CAP),
]
# A param a config file where the server runs may set, sent beside a cap.
CONFIG_PARAMS = {"seed": 7}
OTHER_MODEL = "anthropic/claude-sonnet-5-5"
ANSWER = {
    "answer": "Northgate",
    "provenance_ids": {"summary_ids": [], "parse_ids": []},
}
PARSE = {"memos": [{"title": "Northgate", "lines": []}]}
ANSWERABLE = {"answerable": True}
UNANSWERABLE = {"answerable": False}
# What an ask the run can't answer streams: its check, and nothing after it.
UNANSWERED_EVENTS = [
    "ask_started",
    "answerable_started",
    "answerable_finished",
    "ask_finished",
]
# What a continue's stream holds that a run's doesn't; and the events a run that failed
# in parsing reports once continued: a run's, but the relevance and schema it reuses
# are replayed, never started again.
RESUMED = "run_resumed"
CONTINUED_AFTER_PARSING = set(RUN_EVENTS) - {"relevance_started", "schema_started"}
NEW_OPENAI_KEY = "sk-stored-openai-key-5678"
NEW_SERVER_KEY = "other-endpoint-key-9012"
# A key a request carries, which a continue never sends.
REQUEST_KEY = "sk-carried-by-the-request-3456"
SAVES = "/api/saves"
IMPORTS = "/api/imports"
# A server a crafted file's params would send an imported run's asks to, with its key.
ELSEWHERE = "http://127.0.0.1:12/v1"
MAX_SAVE_BYTES = 1_000
SAVED_NAME = "which-site-logged-the-most-incidents.html"
CHOSEN_NAME = "chosen.html"
SAVED_TAB = b"<!doctype html><title>a saved tab</title>"
REMEMBERED_OPENAI = {"source": "here", "hint": OPENAI_KEY[-4:], "remembered": True}
UNTIL_CLOSED_OPENAI = {**REMEMBERED_OPENAI, "remembered": False}


class BrokenKeyring(KeyringBackend):
    """A credential store that fails every call, its error quoting what it was given,
    as a store's own might."""

    def get_password(self, service: str, username: str) -> str | None:
        raise KeyringLocked(f"Can't read {service}/{username}")

    def set_password(self, service: str, username: str, password: str) -> None:
        raise PasswordSetError(f"Can't store {password} as {service}/{username}")

    def delete_password(self, service: str, username: str) -> None:
        raise PasswordDeleteError(f"Can't delete {service}/{username}")


KEPT_UNTIL_CLOSED = "The openai key is kept only until the app closes"
MAY_LOAD_AGAIN = "The openai key may load again next launch"


def store_failed(what: str, error: str) -> str:
    """What the log says of a failed call to the credential store."""
    return f"{what}: the credential store failed ({error})."


# A store that fails, and keyring's own for a system where it finds none, each with
# what the log says as a launch reads it, and as a key is saved, then removed.
LAUNCH_FAILURES = [
    pytest.param(
        BrokenKeyring,
        [
            store_failed(
                f"The {provider} key saved earlier isn't loaded", "KeyringLocked"
            )
            for provider in ("openai", "anthropic", "gemini")
        ],
        id="failing",
    ),
    pytest.param(
        fail.Keyring,
        [store_failed("No key saved earlier is loaded", "NoKeyringError")],
        id="none",
    ),
]
SAVE_FAILURES = [
    pytest.param(
        BrokenKeyring,
        [
            store_failed(KEPT_UNTIL_CLOSED, "PasswordSetError"),
            store_failed(MAY_LOAD_AGAIN, "KeyringLocked"),
        ],
        id="failing",
    ),
    pytest.param(
        fail.Keyring,
        [store_failed(KEPT_UNTIL_CLOSED, "NoKeyringError")],
        id="none",
    ),
]


class UnwritableKeyring(FakeKeyring):
    """A store that reads and deletes, but fails to save."""

    def set_password(self, service: str, username: str, password: str) -> None:
        raise PasswordSetError("Can't store it")


class UndeletableKeyring(FakeKeyring):
    """A store that saves and reads, but fails to delete, quoting what it holds."""

    def delete_password(self, service: str, username: str) -> None:
        held = self.passwords[service, username]
        raise PasswordDeleteError(f"Can't delete {held}")


class LockedItemKeyring(FakeKeyring):
    """A store that fails to read its OpenAI key, as one whose dialog was denied."""

    def get_password(self, service: str, username: str) -> str | None:
        if username == "openai":
            raise KeyringLocked("Can't get password from keychain")
        return super().get_password(service, username)


@pytest.fixture
def llm() -> FakeLLM:
    """A model that answers every stage, so that a run or an ask over it finishes."""
    return FakeLLM().answers(
        relevance="A site memo.",
        schema=SCHEMA_REPLY,
        parsing=PARSE,
        reasoning=ANSWER,
        answerable=ANSWERABLE,
    )


@pytest.fixture
def claiming_llm(
    answering_llm: FakeLLM, shown_ids: Callable[[Request], list[str]]
) -> FakeLLM:
    """A model a run calls in every stage over, claims and linking too: each summary
    quotes its memo's first line, and the answer cites every summary."""
    return answering_llm.answers(
        relevance=quoting_its_first_line_and_citing_all_shown(shown_ids),
        reasoning=citing("Northgate logged the most.", slice(None)),
    )


@pytest.fixture
def held_llm(llm: FakeLLM) -> FakeLLM:
    """``llm``, holding every request until its gate opens."""
    llm.gate.clear()
    return llm


@pytest.fixture
def one_call_at_a_time(monkeypatch: pytest.MonkeyPatch) -> None:
    """r3trace reads one document at a time, so a held model holds the only call."""
    monkeypatch.setenv("R3TRACE_DOC_WORKERS", "1")


@pytest.fixture
def logs_dir(tmp_path: Path) -> Path:
    return tmp_path / "runs"


def client_for(
    model: FakeLLM,
    logs_dir: Path,
    choose_save_path: ChooseSavePath | None = None,
    **options: Any,
) -> TestClient:
    state = ServerState(
        logs_dir=logs_dir, completion=model, choose_save_path=choose_save_path
    )
    app = create_app(token=TOKEN, port=PORT, state=state, **options)
    return TestClient(app, base_url=BASE_URL, headers=AUTH)


@pytest.fixture
def client(llm: FakeLLM, logs_dir: Path) -> Iterator[TestClient]:
    with client_for(llm, logs_dir) as client:
        yield client


def memos() -> list[str]:
    return [path.read_text() for path in sorted(MEMOS.iterdir())]


def capped(request: Request) -> dict[str, Any]:
    """The token cap ``request`` was sent, as the params r3trace sends it in, if any."""
    return {name: request[name] for name in ("max_tokens",) if name in request}


def with_config_params(params: dict[str, Any]) -> None:
    """A config file where the server runs, the default with ``params``."""
    config = yaml.safe_load((CONFIGS_DIR / "default.yaml").read_text())
    Path("configs").mkdir()
    Path("configs", "default.yaml").write_text(
        yaml.safe_dump({**config, "params": params})
    )


def manifest_of(folder: str) -> dict[str, Any]:
    return json.loads((Path(folder) / "manifest.json").read_text())


def run_body(
    model: str = MODEL, endpoint: str | None = None, **fields: Any
) -> dict[str, Any]:
    body = {"question": QUESTION, "model": model, "documents": memos(), **fields}
    return body if endpoint is None else {**body, "endpoint": endpoint}


def events_in(stream: str) -> list[dict[str, Any]]:
    """The events of a ``text/event-stream`` body, in order."""
    return [
        json.loads(line.removeprefix("data: "))
        for line in stream.splitlines()
        if line.startswith("data: ")
    ]


def start_run(
    client: TestClient, model: str = MODEL, endpoint: str | None = None, **fields: Any
) -> str:
    response = client.post("/api/runs", json=run_body(model, endpoint, **fields))
    assert response.status_code == 202, response.text
    return response.json()["run_id"]


def events_of(client: TestClient, path: str) -> list[dict[str, Any]]:
    response = client.get(path)
    assert response.headers["content-type"].startswith("text/event-stream")
    return events_in(response.text)


def run_events(client: TestClient, run_id: str) -> list[dict[str, Any]]:
    return events_of(client, f"/api/runs/{run_id}/events")


def ask_events(
    client: TestClient, run_id: str, ask: dict[str, Any] = ASK
) -> list[dict[str, Any]]:
    response = client.post(f"/api/runs/{run_id}/asks", json=ask)
    assert response.status_code == 202, response.text
    return events_of(client, f"/api/asks/{response.json()['ask_id']}/events")


def finished_run(
    client: TestClient, model: str = MODEL, endpoint: str | None = None, **fields: Any
) -> str:
    run_id = start_run(client, model, endpoint, **fields)
    last = run_events(client, run_id)[-1]
    assert last["type"] == "run_finished", last
    return run_id


def text_of(client: TestClient, path: Path) -> httpx2.Response:
    """The server's answer for the text of the file at ``path``, sent as it is."""
    return client.post(
        DOCUMENT_TEXT, params={"name": path.name}, content=path.read_bytes()
    )


def write_page(path: Path) -> None:
    """A web page at ``path``: a heading, and a script its text leaves out."""
    path.write_text(f"<script>var site;</script><h1>{REPORT[0]}</h1>", encoding="utf-8")


def zipped(tmp_path: Path, entries: Mapping[str, str | bytes]) -> Path:
    path = tmp_path / ZIP_NAME
    write_zip(path, entries)
    return path


def unzip(client: TestClient, body: bytes) -> httpx2.Response:
    """The server's answer for the zip ``body``, sent as it is."""
    return client.post(DOCUMENT_ZIP, params={"name": ZIP_NAME}, content=body)


def unzipped_names(response: httpx2.Response) -> list[str]:
    return [file["name"] for file in response.json()["files"]]


def transport(llm: FakeLLM) -> list[dict[str, str]]:
    """The key and endpoint each request was sent with."""
    return [
        {name: call[name] for name in ("api_key", "api_base") if name in call}
        for call in llm.requests
    ]


def worker_of(job_id: str) -> threading.Thread:
    """The thread the server started for the job ``job_id``, while it runs."""
    return next(t for t in threading.enumerate() if t.name == WORKER_PREFIX + job_id)


def wait_for_worker(job_id: str) -> None:
    """Return once the thread the server started for the job ``job_id`` has ended, and
    so has logged its failure, if any: the job's stream ends before that. A thread no
    longer listed has ended."""
    for thread in threading.enumerate():
        if thread.name == WORKER_PREFIX + job_id:
            thread.join(GATE_TIMEOUT_SECONDS)
            assert not thread.is_alive(), f"{thread.name} still running"


def rate_limited(**request: Any) -> Any:
    """A ``litellm.completion`` that answers every request with a 429 asking for a
    wait longer than any test."""
    error = RateLimitError(message="slow down", llm_provider="openai", model=MODEL)
    # Where litellm keeps a provider's headers, on the errors it raises.
    vars(error)["litellm_response_headers"] = {
        "retry-after": str(LONG_RETRY_AFTER_SECONDS)
    }
    raise error


def http_client(url: str) -> httpx2.Client:
    """A client for the server that ``url`` opens, with its token, if it has one."""
    base_url, _, token = url.partition("/#token=")
    return httpx2.Client(
        base_url=base_url,
        headers={"Authorization": f"Bearer {token}"} if token else {},
        timeout=GATE_TIMEOUT_SECONDS,
        trust_env=False,
    )


@contextlib.contextmanager
def launched(
    logs_dir: Path,
    model: FakeLLM | None = None,
    key_service: str = APP_KEY_SERVICE,
) -> Iterator[httpx2.Client]:
    """A client for a server started as ``r3trace app`` starts one, or with
    ``key_service``, as the Mac app does, stopped after."""
    url, stop = serve(logs_dir=logs_dir, completion=model, key_service=key_service)
    try:
        with http_client(url) as http:
            yield http
    finally:
        stop()


def shut_down_with_a_stream_open(
    url: str, model: FakeLLM, shut_down: Callable[[], None]
) -> tuple[str, dict[str, Any]]:
    """Over a real connection: start a run and read its stream's first event; once
    ``model`` holds its first call, call ``shut_down``, and read on until the server's
    shutdown ends the stream, whole, though the run is still going. Returns the run's
    id and that first event."""
    with http_client(url) as http:
        run_id = http.post("/api/runs", json=run_body()).json()["run_id"]
        with http.stream("GET", f"/api/runs/{run_id}/events") as response:
            lines = response.iter_lines()
            first = next(line for line in lines if line.startswith("data: "))
            assert model.called.wait(GATE_TIMEOUT_SECONDS)
            shut_down()
            # Read to the end of its body: uvicorn cutting it short raises here.
            for _ in lines:
                pass
    return run_id, json.loads(first.removeprefix("data: "))


def first_event_then_the_rest(
    url: str, gate: threading.Event
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """Over a real connection: start a run, read its stream's first event while the
    model is held at ``gate``, then open the gate and read the rest."""
    with http_client(url) as http:
        assert http.get("/").status_code == 200
        run_id = http.post("/api/runs", json=run_body()).json()["run_id"]
        with http.stream("GET", f"/api/runs/{run_id}/events") as response:
            lines = response.iter_lines()
            first = next(line for line in lines if line.startswith("data: "))
            gate.set()
            rest = events_in("\n".join(lines))
    return json.loads(first.removeprefix("data: ")), rest


def test_the_page_is_served_without_the_token(client: TestClient):
    del client.headers["Authorization"]
    response = client.get("/")
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/html")
    assert "<html" in response.text
    assert response.headers["content-security-policy"] == "frame-ancestors 'none'"


@pytest.mark.parametrize(
    ("name", "content_type"),
    [("app.css", "text/css"), ("app.js", "text/javascript")],
)
def test_the_pages_stylesheet_and_script_are_served_without_the_token(
    client: TestClient, name: str, content_type: str
):
    del client.headers["Authorization"]
    response = client.get(f"/{name}")
    assert response.status_code == 200
    assert response.headers["content-type"] == f"{content_type}; charset=utf-8"
    assert response.content == (APP_DIR / name).read_bytes()


@pytest.mark.parametrize("name", ["app.css", "app.js"])
def test_the_page_links_its_stylesheet_and_script(client: TestClient, name: str):
    assert f'"{name}"' in client.get("/").text


@pytest.mark.parametrize("path", ["/", "/app.css", "/app.js"])
def test_the_page_offers_one_ask_and_nothing_of_follow_up(
    client: TestClient, path: str
):
    served = client.get(path).text
    assert "follow-up" not in served
    assert "ask-note" not in served


@pytest.mark.parametrize("path", ["/", "/app.css", "/app.js"])
def test_the_page_and_its_files_are_revalidated_on_every_load(
    client: TestClient, path: str
):
    assert client.get(path).headers["cache-control"] == "no-cache"


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("GET", "/api/keys"),
        ("GET", f"{MODEL_PLACE}?model=hosted_vllm/qwen"),
        ("POST", f"{DOCUMENT_TEXT}?name=memo.pdf"),
        ("POST", f"{DOCUMENT_ZIP}?name={ZIP_NAME}"),
        ("POST", f"{SAVES}?name={SAVED_NAME}"),
        ("POST", IMPORTS),
    ],
)
@pytest.mark.parametrize(
    "authorization",
    [None, "Bearer wrong-token", "the-launch-token", "Basic the-launch-token"],
)
def test_an_api_call_without_this_launchs_token_is_refused(
    client: TestClient, method: str, path: str, authorization: str | None
):
    del client.headers["Authorization"]
    headers = {} if authorization is None else {"Authorization": authorization}
    response = client.request(method, path, headers=headers, content=CORRUPT_PDF)
    assert response.status_code == 401
    assert "token" in response.json()["error"]


def test_an_api_call_with_this_launchs_token_is_answered(client: TestClient):
    assert client.get("/api/keys").status_code == 200


@pytest.mark.parametrize("path", ["/", "/app.css", "/app.js", "/api/keys"])
@pytest.mark.parametrize(
    "host", ["evil.example", f"evil.example:{PORT}", f"127.0.0.1:{PORT + 1}"]
)
def test_a_request_that_names_another_host_is_refused(
    client: TestClient, path: str, host: str
):
    assert client.get(path, headers={"Host": host}).status_code == 403


@pytest.mark.parametrize(
    ("method", "path"),
    [
        *(("GET", path) for path in ["/", "/app.css", "/app.js", "/api/keys"]),
        ("POST", f"{DOCUMENT_TEXT}?name=memo.docx"),
        ("POST", f"{DOCUMENT_ZIP}?name={ZIP_NAME}"),
    ],
)
@pytest.mark.parametrize(
    "origin", ["http://evil.example", "null", f"http://127.0.0.1:{PORT + 1}"]
)
def test_a_request_from_another_origin_is_refused(
    client: TestClient, method: str, path: str, origin: str
):
    response = client.request(method, path, headers={"Origin": origin})
    assert response.status_code == 403


@pytest.mark.parametrize("host", [f"127.0.0.1:{PORT}", f"localhost:{PORT}"])
def test_a_request_from_this_servers_own_page_is_answered(
    client: TestClient, host: str
):
    headers = {"Host": host, "Origin": f"http://{host}"}
    assert client.get("/api/keys", headers=headers).status_code == 200


def test_keys_say_where_each_comes_from_and_only_a_stored_ones_last_four(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setenv("GEMINI_API_KEY", ENVIRONMENT_KEY)
    monkeypatch.setenv("OPENAI_API_KEY", ENVIRONMENT_KEY)
    responses = [
        client.post("/api/keys", json=STORED_OPENAI),
        client.post("/api/keys", json=OTHER),
        client.get("/api/keys"),
    ]
    assert responses[-1].json() == {
        "openai": REMEMBERED_OPENAI,
        "anthropic": None,
        "gemini": {"source": "environment", "variable": "GEMINI_API_KEY"},
        "other": [{"endpoint": ENDPOINT, "key": OTHER_KEY[-4:]}],
    }
    responses += [
        client.request("DELETE", "/api/keys", json={"provider": "openai"}),
        client.request("DELETE", "/api/keys", json=KEYLESS_OTHER),
    ]
    assert responses[-1].json() == {
        "openai": {"source": "environment", "variable": "OPENAI_API_KEY"},
        "anthropic": None,
        "gemini": {"source": "environment", "variable": "GEMINI_API_KEY"},
        "other": [],
    }
    for response in responses:
        assert response.status_code == 200
        for key in (OPENAI_KEY, OTHER_KEY, ENVIRONMENT_KEY):
            assert key[:-4] not in response.text


@pytest.mark.parametrize("key", ["EMPTY", "short-key-1"])
def test_a_key_too_short_to_spare_its_last_four_has_no_hint(
    client: TestClient, key: str
):
    client.post("/api/keys", json={"provider": "anthropic", "key": key})
    status = client.post("/api/keys", json={**OTHER, "key": key}).json()
    assert status["anthropic"] == {"source": "here", "hint": "", "remembered": True}
    assert status["other"] == [{"endpoint": ENDPOINT, "key": ""}]
    assert key[-4:] not in json.dumps(status)


def test_servers_are_stored_by_url_in_the_order_added_and_forgotten_one_at_a_time(
    client: TestClient,
):
    client.post("/api/keys", json=OTHER)
    client.post("/api/keys", json=SECOND_SERVER)
    status = client.post("/api/keys", json=KEYLESS_OTHER).json()
    assert status["other"] == [
        {"endpoint": ENDPOINT, "key": None},
        {"endpoint": SECOND_ENDPOINT, "key": SECOND_KEY[-4:]},
    ]
    status = client.request("DELETE", "/api/keys", json=KEYLESS_OTHER).json()
    assert status["other"] == [{"endpoint": SECOND_ENDPOINT, "key": SECOND_KEY[-4:]}]


@pytest.mark.parametrize("slashes", ["/", "//"])
def test_a_server_url_with_trailing_slashes_is_the_same_server(
    client: TestClient, llm: FakeLLM, slashes: str
):
    client.post("/api/keys", json={**OTHER, "endpoint": f"{ENDPOINT}{slashes}"})
    status = client.post("/api/keys", json=KEYLESS_OTHER).json()
    assert status["other"] == [{"endpoint": ENDPOINT, "key": None}]
    finished_run(client, "hosted_vllm/qwen", f"{ENDPOINT}{slashes}")
    assert {call["api_base"] for call in llm.requests} == {ENDPOINT}
    forget = {"provider": "other", "endpoint": f"{ENDPOINT}{slashes}"}
    assert client.request("DELETE", "/api/keys", json=forget).json()["other"] == []


@pytest.mark.parametrize(
    ("stored", "model_name", "sent"),
    [
        (STORED_OPENAI, MODEL, {"api_key": OPENAI_KEY}),
        (STORED_OPENAI, BARE_OPENAI_MODEL, {"api_key": OPENAI_KEY}),
        (STORED_OPENAI, SERVED_OPENAI_MODEL, {"api_key": OPENAI_KEY}),
        (STORED_OPENAI, "anthropic/claude-sonnet-5-5", {}),
        (OTHER, "hosted_vllm/qwen", {}),
        (OTHER, BARE_OPENAI_MODEL, {}),
        (OTHER, "claude-sonnet-5-5", {}),
        (OTHER, "gemini-2.5-pro", {}),
        (OTHER, "azure/x", {}),
    ],
)
def test_a_model_on_no_server_gets_only_its_providers_stored_key(
    client: TestClient,
    llm: FakeLLM,
    stored: dict[str, str],
    model_name: str,
    sent: dict[str, str],
):
    client.post("/api/keys", json=stored)
    finished_run(client, model_name)
    assert transport(llm) == [sent] * len(llm.requests)


@pytest.mark.parametrize(
    ("model_name", "variable"),
    [
        ("hosted_vllm/qwen", "HOSTED_VLLM_API_KEY"),
        ("lm_studio/qwen", "LM_STUDIO_API_KEY"),
        ("llamafile/qwen", "LLAMAFILE_API_KEY"),
        ("ollama/llama3", "OLLAMA_API_KEY"),
        ("ollama_chat/llama3", "OLLAMA_API_KEY"),
        ("custom_openai/qwen", "OPENAI_API_KEY"),
    ],
)
def test_a_keyless_server_is_sent_a_placeholder_never_a_key_from_the_environment(
    client: TestClient,
    llm: FakeLLM,
    monkeypatch: pytest.MonkeyPatch,
    model_name: str,
    variable: str,
):
    monkeypatch.setenv(variable, ENVIRONMENT_KEY)
    client.post("/api/keys", json=KEYLESS_OTHER)
    run_events(client, start_run(client, model_name, ENDPOINT))
    placeholder = KEYLESS_SERVER_KEY.get_secret_value()
    assert llm.requests
    assert transport(llm) == [{"api_key": placeholder, "api_base": ENDPOINT}] * len(
        llm.requests
    )


@pytest.mark.parametrize(
    ("model_name", "endpoint", "sent"),
    [
        (
            "hosted_vllm/qwen",
            ENDPOINT,
            {"api_key": KEYLESS_SERVER_KEY.get_secret_value(), "api_base": ENDPOINT},
        ),
        (
            "hosted_vllm/qwen",
            SECOND_ENDPOINT,
            {"api_key": SECOND_KEY, "api_base": SECOND_ENDPOINT},
        ),
        (
            "ollama_chat/llama3",
            SECOND_ENDPOINT,
            {"api_key": SECOND_KEY, "api_base": SECOND_ENDPOINT},
        ),
        (
            SERVED_OPENAI_MODEL,
            ENDPOINT,
            {"api_key": KEYLESS_SERVER_KEY.get_secret_value(), "api_base": ENDPOINT},
        ),
        (
            SERVED_OPENAI_MODEL,
            SECOND_ENDPOINT,
            {"api_key": SECOND_KEY, "api_base": SECOND_ENDPOINT},
        ),
        (
            MODEL,
            ENDPOINT,
            {"api_key": KEYLESS_SERVER_KEY.get_secret_value(), "api_base": ENDPOINT},
        ),
        (
            BARE_OPENAI_MODEL,
            SECOND_ENDPOINT,
            {"api_key": SECOND_KEY, "api_base": SECOND_ENDPOINT},
        ),
    ],
)
def test_a_model_on_a_server_reaches_it_as_typed_with_its_key_in_a_run_and_an_ask(
    client: TestClient,
    llm: FakeLLM,
    monkeypatch: pytest.MonkeyPatch,
    model_name: str,
    endpoint: str,
    sent: dict[str, str],
):
    monkeypatch.setenv("OPENAI_API_KEY", ENVIRONMENT_KEY)
    client.post("/api/keys", json=STORED_OPENAI)
    client.post("/api/keys", json=KEYLESS_OTHER)
    client.post("/api/keys", json=SECOND_SERVER)
    run_id = finished_run(client, model_name, endpoint)
    ask = {**ASK, "model": model_name, "endpoint": endpoint}
    assert ask_events(client, run_id, ask)[-1]["type"] == "ask_finished"
    assert {call["model"] for call in llm.requests} == {model_name}
    assert transport(llm) == [sent] * len(llm.requests)


@pytest.mark.parametrize(
    ("model_name", "endpoint", "wrong"),
    [
        ("hosted_vllm/qwen", "http://127.0.0.1:10/v1", "isn't in settings"),
        (
            "anthropic/claude-sonnet-5-5",
            ENDPOINT,
            "anthropic/claude-sonnet-5-5 isn't a self-hosted or openai/ model",
        ),
        ("gemini/gemini-2.5-pro", ENDPOINT, "isn't a self-hosted or openai/ model"),
        (BARE_OPENAI_MODEL, GROQ_ENDPOINT, "isn't a self-hosted or openai/ model"),
        (
            SERVED_OPENAI_MODEL,
            ENDPOINT,
            "would send the server the headers in OPENAI_CUSTOM_HEADERS",
        ),
        ("lm_studio/qwen", ENDPOINT, "OPENAI_CUSTOM_HEADERS"),
        ("github_copilot/x", ENDPOINT, "isn't a self-hosted or openai/ model"),
        ("chatgpt/x", ENDPOINT, "isn't a self-hosted or openai/ model"),
    ],
)
def test_an_unknown_server_or_a_model_that_would_send_it_other_credentials_is_refused(
    client: TestClient,
    llm: FakeLLM,
    monkeypatch: pytest.MonkeyPatch,
    model_name: str,
    endpoint: str,
    wrong: str,
):
    monkeypatch.setenv("ANTHROPIC_API_KEY", ENVIRONMENT_KEY)
    monkeypatch.setenv("OPENAI_CUSTOM_HEADERS", CUSTOM_HEADERS)
    client.post("/api/keys", json=STORED_OPENAI)
    client.post("/api/keys", json=KEYLESS_OTHER)
    client.post("/api/keys", json={"provider": "other", "endpoint": GROQ_ENDPOINT})
    run_id = finished_run(client)
    llm.requests.clear()
    responses = [
        client.post("/api/runs", json=run_body(model_name, endpoint)),
        client.post(
            f"/api/runs/{run_id}/asks",
            json={**ASK, "model": model_name, "endpoint": endpoint},
        ),
    ]
    for response in responses:
        assert response.status_code == 422
        assert wrong in response.json()["error"]
    assert llm.requests == []


def test_a_hosted_vllm_model_on_a_server_runs_while_openai_custom_headers_is_set(
    client: TestClient, llm: FakeLLM, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setenv("OPENAI_CUSTOM_HEADERS", CUSTOM_HEADERS)
    client.post("/api/keys", json=KEYLESS_OTHER)
    finished_run(client, "hosted_vllm/qwen", ENDPOINT)
    placeholder = KEYLESS_SERVER_KEY.get_secret_value()
    assert transport(llm) == [{"api_key": placeholder, "api_base": ENDPOINT}] * len(
        llm.requests
    )


@pytest.mark.parametrize(
    ("model_name", "server"),
    [
        *((f"{provider}/qwen", True) for provider in sorted(SELF_HOSTED)),
        ("Qwen/Qwen3-32B", True),
        ("qwen3-32b", True),
        (MODEL, False),
        (BARE_OPENAI_MODEL, False),
        ("anthropic/claude-sonnet-5-5", False),
        ("gemini/gemini-2.5-pro", False),
        ("groq/llama", False),
        ("mistral/small", False),
        ("bedrock/claude", False),
        ("github_copilot/x", False),
    ],
)
def test_a_model_runs_on_a_server_by_default_only_if_self_hosted_or_unplaced(
    client: TestClient, model_name: str, server: bool
):
    response = client.get(MODEL_PLACE, params={"model": model_name})
    assert response.json() == {"server": server}


@pytest.mark.parametrize("query", [{"model": " "}, {}, {"model": "x", "name": "y"}])
def test_a_place_asked_for_no_model_is_refused(
    client: TestClient, query: dict[str, str]
):
    assert client.get(MODEL_PLACE, params=query).status_code == 422


def test_a_name_litellm_cannot_place_is_sent_to_its_server_which_litellm_then_refuses(
    client: TestClient, llm: FakeLLM
):
    client.post("/api/keys", json=OTHER)
    last = run_events(client, start_run(client, "qwen3-32b", ENDPOINT))[-1]
    assert llm.requests
    assert transport(llm) == [{"api_key": OTHER_KEY, "api_base": ENDPOINT}] * len(
        llm.requests
    )
    assert last["type"] == "run_failed"
    assert "LLM Provider NOT provided" in last["error"]


def test_a_pasted_key_and_endpoint_are_used_and_masked_without_their_whitespace(
    client: TestClient, llm: FakeLLM
):
    client.post("/api/keys", json={"provider": "openai", "key": f"{OPENAI_KEY}\n"})
    client.post("/api/keys", json={**OTHER, "endpoint": f" {ENDPOINT}\n"})
    assert client.get("/api/keys").json()["other"][0]["endpoint"] == ENDPOINT
    llm.answers(reasoning=RuntimeError(f"Incorrect API key provided: {OPENAI_KEY}."))
    last = run_events(client, start_run(client))[-1]
    assert {call["api_key"] for call in llm.requests} == {OPENAI_KEY}
    assert last["error"] == "RuntimeError: Incorrect API key provided: REDACTED."
    llm.answers(reasoning=ANSWER)
    llm.requests.clear()
    finished_run(client, "hosted_vllm/qwen", f"{ENDPOINT} ")
    assert {call["api_base"] for call in llm.requests} == {ENDPOINT}


def test_a_placeholder_key_too_short_to_be_a_secret_is_not_masked(
    client: TestClient, llm: FakeLLM
):
    client.post("/api/keys", json={**OTHER, "key": "EMPTY"})
    llm.answers(relevance=RuntimeError("The model sent an EMPTY reply."))
    last = run_events(client, start_run(client, "hosted_vllm/qwen", ENDPOINT))[-1]
    assert last["error"] == "RuntimeError: The model sent an EMPTY reply."


def test_with_a_keyless_server_a_bare_openai_model_on_no_server_never_reaches_it(
    client: TestClient, llm: FakeLLM, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setenv("OPENAI_API_KEY", ENVIRONMENT_KEY)
    client.post("/api/keys", json=KEYLESS_OTHER)
    finished_run(client, BARE_OPENAI_MODEL)
    assert llm.requests
    assert all("api_base" not in call for call in llm.requests)


def test_a_stored_key_is_in_no_response_event_or_file(
    client: TestClient, logs_dir: Path
):
    responses = [client.post("/api/keys", json=STORED_OPENAI)]
    run_id = start_run(client)
    responses.append(client.get(f"/api/runs/{run_id}/events"))
    responses.append(client.post(f"/api/runs/{run_id}/asks", json=ASK))
    responses.append(client.get(f"/api/asks/{responses[-1].json()['ask_id']}/events"))
    responses.append(client.get("/api/keys"))
    assert all(OPENAI_KEY not in response.text for response in responses)
    files = [path for path in logs_dir.rglob("*") if path.is_file()]
    assert files
    assert all(OPENAI_KEY not in path.read_text() for path in files)


@pytest.mark.parametrize("held", ["stored", "environment"])
def test_a_key_a_provider_quotes_in_its_error_is_masked_in_the_event_and_the_log(
    client: TestClient,
    llm: FakeLLM,
    caplog: pytest.LogCaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
    held: str,
):
    if held == "stored":
        client.post("/api/keys", json=STORED_OPENAI)
        key = OPENAI_KEY
    else:
        monkeypatch.setenv("OPENAI_API_KEY", ENVIRONMENT_KEY)
        key = ENVIRONMENT_KEY
    llm.answers(relevance=RuntimeError(f"Incorrect API key provided: {key}."))
    with caplog.at_level(logging.ERROR, logger="r3trace.app"):
        run_id = start_run(client)
        last = run_events(client, run_id)[-1]
        wait_for_worker(run_id)
    assert last["type"] == "run_failed"
    assert last["error"] == "RuntimeError: Incorrect API key provided: REDACTED."
    logged = [r.getMessage() for r in caplog.records if r.name == "r3trace.app"]
    assert logged == [f"run_failed: {last['error']}"]


@pytest.mark.enable_socket
@pytest.mark.allow_hosts(["127.0.0.1"])
def test_a_saved_key_is_remembered_by_the_next_launch(
    logs_dir: Path, credential_store: FakeKeyring
):
    with launched(logs_dir) as http:
        pasted = {**STORED_OPENAI, "key": f" {OPENAI_KEY}\n"}
        saved = http.post("/api/keys", json=pasted).json()["openai"]
    assert credential_store.passwords == {(APP_KEY_SERVICE, "openai"): OPENAI_KEY}
    with launched(logs_dir) as http:
        loaded = http.get("/api/keys").json()["openai"]
    assert saved == loaded == REMEMBERED_OPENAI


@pytest.mark.enable_socket
@pytest.mark.allow_hosts(["127.0.0.1"])
@pytest.mark.parametrize(
    ("saved_by", "loaded_by"),
    [(APP_KEY_SERVICE, MAC_APP_KEY_SERVICE), (MAC_APP_KEY_SERVICE, APP_KEY_SERVICE)],
    ids=["r3trace app's, by the Mac app", "the Mac app's, by r3trace app"],
)
def test_a_key_saved_by_one_program_is_not_loaded_by_the_other(
    logs_dir: Path, credential_store: FakeKeyring, saved_by: str, loaded_by: str
):
    with launched(logs_dir, key_service=saved_by) as http:
        http.post("/api/keys", json=STORED_OPENAI)
    assert credential_store.passwords == {(saved_by, "openai"): OPENAI_KEY}
    with launched(logs_dir, key_service=loaded_by) as http:
        assert http.get("/api/keys").json()["openai"] is None
    with launched(logs_dir, key_service=saved_by) as http:
        assert http.get("/api/keys").json()["openai"] == REMEMBERED_OPENAI


@pytest.mark.enable_socket
@pytest.mark.allow_hosts(["127.0.0.1"])
def test_a_launch_reads_a_key_from_the_store_as_a_post_would_store_it(
    logs_dir: Path, credential_store: FakeKeyring
):
    credential_store.passwords[APP_KEY_SERVICE, "openai"] = f" {OPENAI_KEY}\n"
    credential_store.passwords[APP_KEY_SERVICE, "gemini"] = " \n"
    with launched(logs_dir) as http:
        status = http.get("/api/keys").json()
    assert (status["openai"], status["gemini"]) == (REMEMBERED_OPENAI, None)


@pytest.mark.enable_socket
@pytest.mark.allow_hosts(["127.0.0.1"])
def test_a_key_from_the_store_is_sent_and_masked_like_any_other(
    logs_dir: Path,
    credential_store: FakeKeyring,
    llm: FakeLLM,
    caplog: pytest.LogCaptureFixture,
):
    credential_store.passwords[APP_KEY_SERVICE, "openai"] = OPENAI_KEY
    llm.answers(relevance=RuntimeError(f"Incorrect API key provided: {OPENAI_KEY}."))
    with (
        caplog.at_level(logging.INFO, logger="r3trace"),
        launched(logs_dir, llm) as http,
    ):
        run_id = http.post("/api/runs", json=run_body()).json()["run_id"]
        events = http.get(f"/api/runs/{run_id}/events")
        wait_for_worker(run_id)
    assert {call["api_key"] for call in llm.requests} == {OPENAI_KEY}
    last = events_in(events.text)[-1]
    assert last["error"] == "RuntimeError: Incorrect API key provided: REDACTED."
    assert OPENAI_KEY not in events.text
    assert OPENAI_KEY not in caplog.text
    files = [path for path in logs_dir.rglob("*") if path.is_file()]
    assert files
    assert all(OPENAI_KEY not in path.read_text() for path in files)


def test_forgetting_a_key_removes_it_from_the_store(
    client: TestClient, credential_store: FakeKeyring
):
    client.post("/api/keys", json=STORED_OPENAI)
    client.post("/api/keys", json={"provider": "gemini", "key": SECOND_KEY})
    status = client.request("DELETE", "/api/keys", json={"provider": "openai"}).json()
    assert status["openai"] is None
    assert credential_store.passwords == {(APP_KEY_SERVICE, "gemini"): SECOND_KEY}


def test_a_key_the_store_fails_to_delete_is_still_forgotten_here_and_the_log_says_so(
    client: TestClient, caplog: pytest.LogCaptureFixture
):
    keyring.set_keyring(UndeletableKeyring())
    client.post("/api/keys", json=STORED_OPENAI)
    with caplog.at_level(logging.INFO, logger="r3trace"):
        forget = {"provider": "openai"}
        response = client.request("DELETE", "/api/keys", json=forget)
    assert (response.status_code, response.json()["openai"]) == (200, None)
    said = store_failed(MAY_LOAD_AGAIN, "PasswordDeleteError")
    assert [r.getMessage() for r in caplog.records if r.name == "r3trace.app"] == [said]
    assert OPENAI_KEY not in caplog.text


def test_removing_a_key_a_failed_save_left_in_the_store_removes_it_there(
    client: TestClient,
):
    store = UnwritableKeyring()
    store.passwords[APP_KEY_SERVICE, "openai"] = SECOND_KEY
    keyring.set_keyring(store)
    saved = client.post("/api/keys", json=STORED_OPENAI).json()["openai"]
    assert saved == UNTIL_CLOSED_OPENAI
    client.request("DELETE", "/api/keys", json={"provider": "openai"})
    assert store.passwords == {}


@pytest.mark.parametrize(("store", "said"), SAVE_FAILURES)
def test_without_a_working_store_a_key_lasts_until_the_app_closes_and_is_never_logged(
    client: TestClient,
    llm: FakeLLM,
    caplog: pytest.LogCaptureFixture,
    store: Callable[[], KeyringBackend],
    said: list[str],
):
    keyring.set_keyring(store())
    with caplog.at_level(logging.INFO, logger="r3trace"):
        responses = [client.post("/api/keys", json=STORED_OPENAI)]
        finished_run(client)
        responses.append(client.get("/api/keys"))
        responses.append(
            client.request("DELETE", "/api/keys", json={"provider": "openai"})
        )
    assert [response.status_code for response in responses] == [200] * 3
    kept = [response.json()["openai"] for response in responses]
    assert kept == [UNTIL_CLOSED_OPENAI, UNTIL_CLOSED_OPENAI, None]
    assert {call["api_key"] for call in llm.requests} == {OPENAI_KEY}
    assert [r.getMessage() for r in caplog.records if r.name == "r3trace.app"] == said
    assert OPENAI_KEY not in caplog.text
    assert all(OPENAI_KEY not in response.text for response in responses)


@pytest.mark.enable_socket
@pytest.mark.allow_hosts(["127.0.0.1"])
@pytest.mark.parametrize(("store", "said"), LAUNCH_FAILURES)
def test_a_launch_without_a_working_store_starts_with_no_saved_key_and_says_why(
    logs_dir: Path,
    caplog: pytest.LogCaptureFixture,
    store: Callable[[], KeyringBackend],
    said: list[str],
):
    keyring.set_keyring(store())
    with caplog.at_level(logging.INFO, logger="r3trace"), launched(logs_dir) as http:
        status = http.get("/api/keys").json()
    assert status == {"openai": None, "anthropic": None, "gemini": None, "other": []}
    assert [r.getMessage() for r in caplog.records if r.name == "r3trace.app"] == said


@pytest.mark.enable_socket
@pytest.mark.allow_hosts(["127.0.0.1"])
def test_a_key_the_store_cannot_read_leaves_the_others_loaded(logs_dir: Path):
    store = LockedItemKeyring()
    store.passwords[APP_KEY_SERVICE, "openai"] = OPENAI_KEY
    store.passwords[APP_KEY_SERVICE, "gemini"] = SECOND_KEY
    keyring.set_keyring(store)
    with launched(logs_dir) as http:
        status = http.get("/api/keys").json()
    assert status["openai"] is None
    assert status["gemini"] == {
        "source": "here",
        "hint": SECOND_KEY[-4:],
        "remembered": True,
    }


def test_a_run_streams_its_events_in_order_and_replays_them_to_a_late_reader(
    client: TestClient, logs_dir: Path
):
    run_id = start_run(client)
    events = run_events(client, run_id)
    types = [event["type"] for event in events]
    assert list(dict.fromkeys(types)) == RUN_EVENTS
    assert types[-1] == "run_finished"
    assert run_events(client, run_id) == events
    assert events[0]["run_dir"] == events[-1]["run_dir"]
    assert Path(events[-1]["run_dir"]).parent == logs_dir


@pytest.mark.parametrize("kind", ["run", "ask"])
def test_a_stream_resumes_from_the_index_it_is_given(client: TestClient, kind: str):
    run_id = finished_run(client)
    job_id = run_id
    if kind == "ask":
        job_id = client.post(f"/api/runs/{run_id}/asks", json=ASK).json()["ask_id"]
    path = f"/api/{kind}s/{job_id}/events"
    events = events_of(client, path)
    assert events_of(client, f"{path}?from=3") == events[3:]
    assert events_of(client, f"{path}?from={len(events) - 1}") == events[-1:]


@pytest.mark.parametrize("start", ["-1", "1.5", "three"])
def test_a_stream_index_that_is_not_a_count_is_refused(client: TestClient, start: str):
    run_id = finished_run(client)
    response = client.get(f"/api/runs/{run_id}/events", params={"from": start})
    assert response.status_code == 422
    assert response.json()["error"].startswith("from: ")


def test_a_run_relays_each_rounds_pruning_with_its_round(
    client: TestClient, llm: FakeLLM
):
    last = memos()[-1].splitlines()[0]
    llm.answers(relevance=silent_when(reading(last, later_round=True), "A site memo."))
    events = run_events(client, start_run(client))
    types = [event["type"] for event in events]
    [pruned] = [event for event in events if event["type"] == "documents_pruned"]
    assert (pruned["round"], pruned["doc_ids"]) == (2, events[0]["document_ids"][-1:])
    assert types.index("documents_pruned") < types.index("schema_started")


MEMO_NAMES = sorted(path.name for path in MEMOS.iterdir())


@pytest.mark.parametrize(
    ("names", "named"),
    [
        (None, ["0", "1", "2", "3", "4"]),
        (MEMO_NAMES, MEMO_NAMES),
        (
            ["notes.txt", "notes.txt", "notes.txt (2)", "a/notes.txt", "notes.txt"],
            [
                "notes.txt",
                "notes.txt (3)",
                "notes.txt (2)",
                "a/notes.txt",
                "notes.txt (4)",
            ],
        ),
    ],
    ids=["none", "given", "given-twice"],
)
def test_a_run_names_its_documents_by_the_names_sent_each_once(
    client: TestClient, names: list[str] | None, named: list[str]
):
    body = run_body() if names is None else {**run_body(), "names": names}
    response = client.post("/api/runs", json=body)
    assert response.status_code == 202, response.text
    events = run_events(client, response.json()["run_id"])
    assert events[0]["document_names"] == named
    assert events[-1]["type"] == "run_finished"


@pytest.mark.parametrize(
    ("sent", "rounds"),
    [
        ({}, DEFAULT_SUMMARY_ROUNDS),
        ({"summary_rounds": 1}, 1),
        ({"summary_rounds": MAX_SUMMARY_ROUNDS}, MAX_SUMMARY_ROUNDS),
    ],
    ids=["default", "one", "most"],
)
def test_a_run_builds_its_representation_over_the_summary_rounds_sent(
    client: TestClient, sent: dict[str, int], rounds: int
):
    response = client.post("/api/runs", json={**run_body(), **sent})
    assert response.status_code == 202, response.text
    events = run_events(client, response.json()["run_id"])
    manifest = json.loads((Path(events[0]["run_dir"]) / "manifest.json").read_text())
    finished = {
        (e["round"], e["doc_id"]) for e in events if e["type"] == "relevance_finished"
    }
    every = {(k, d) for k in range(1, rounds + 1) for d in events[0]["document_ids"]}
    assert events[0]["rounds"] == manifest["config"]["summary_rounds"] == rounds
    assert finished == every
    assert events[-1]["type"] == "run_finished"


@pytest.mark.parametrize(
    ("sent", "level"),
    [({}, "sentence"), ({"evidence_level": "document"}, "document")],
    ids=["default", "document"],
)
def test_a_run_reads_at_the_evidence_level_sent(
    client: TestClient, sent: dict[str, str], level: str
):
    response = client.post("/api/runs", json={**run_body(), **sent})
    assert response.status_code == 202, response.text
    events = run_events(client, response.json()["run_id"])
    manifest = json.loads((Path(events[0]["run_dir"]) / "manifest.json").read_text())
    assert manifest["config"]["evidence_level"] == level
    assert events[-1]["type"] == "run_finished"


@pytest.mark.parametrize(
    ("sent", "params"),
    [({}, {}), ({"max_tokens": CAP}, {"max_tokens": CAP})],
    ids=["none", "capped"],
)
def test_every_call_of_every_stage_of_a_run_is_sent_its_cap_and_no_other(
    client: TestClient,
    claiming_llm: FakeLLM,
    sent: dict[str, Any],
    params: dict[str, int],
):
    events = run_events(client, start_run(client, **sent))
    requests = claiming_llm.requests
    assert events[-1]["type"] == "run_finished"
    # Only an ask checks whether its run can answer.
    assert {stage_of(request) for request in requests} == set(get_args(Stage)) - {
        "answerable"
    }
    assert [capped(request) for request in requests] == [params] * len(requests)
    assert manifest_of(events[0]["run_dir"])["config"]["params"] == params


def test_a_runs_cap_is_sent_beside_the_params_of_the_config_it_runs_under(
    client: TestClient, llm: FakeLLM
):
    with_config_params(CONFIG_PARAMS)
    events = run_events(client, start_run(client, max_tokens=CAP))
    params = {**CONFIG_PARAMS, "max_tokens": CAP}
    sent = [{name: request.get(name) for name in params} for request in llm.requests]
    assert events[-1]["type"] == "run_finished"
    assert sent == [params] * len(llm.requests)
    assert manifest_of(events[0]["run_dir"])["config"]["params"] == params


@pytest.mark.parametrize(
    ("run_cap", "ask_cap", "params", "overridden"),
    [
        ({}, {}, {}, False),
        ({"max_tokens": CAP}, {}, {}, True),
        ({}, {"max_tokens": OTHER_CAP}, {"max_tokens": OTHER_CAP}, True),
        (
            {"max_tokens": CAP},
            {"max_tokens": OTHER_CAP},
            {"max_tokens": OTHER_CAP},
            True,
        ),
    ],
    ids=["neither", "run-only", "ask-only", "both"],
)
def test_an_ask_is_sent_its_own_cap_whatever_its_runs(
    client: TestClient,
    claiming_llm: FakeLLM,
    run_cap: dict[str, Any],
    ask_cap: dict[str, int],
    params: dict[str, int],
    overridden: bool,
):
    """With no cap over a run with none, r3trace asks as it does by default."""
    run_id = finished_run(client, **run_cap)
    sent = len(claiming_llm.requests)
    events = ask_events(client, run_id, {**ASK, **ask_cap})
    asked = claiming_llm.requests[sent:]
    assert [event["type"] for event in events] == ASK_EVENTS
    assert {stage_of(request) for request in asked} == {
        "answerable",
        "reasoning",
        "claims",
        "linking",
    }
    config = manifest_of(events[-1]["ask_dir"])["config"]
    assert [capped(request) for request in asked] == [params] * len(asked)
    assert config["params"] == params
    assert ("params" in config["overrides"]) == overridden


@pytest.mark.parametrize(
    ("model", "params"),
    [
        (MODEL, {**CONFIG_PARAMS, "max_tokens": OTHER_CAP}),
        (OTHER_MODEL, {"max_tokens": OTHER_CAP}),
    ],
    ids=["the-runs-model", "another-model"],
)
def test_an_asks_cap_is_sent_beside_the_params_r3trace_asks_with(
    client: TestClient, llm: FakeLLM, model: str, params: dict[str, Any]
):
    """r3trace asks with its run's params on the run's model, and with none on another."""
    with_config_params(CONFIG_PARAMS)
    run_id = finished_run(client, max_tokens=CAP)
    sent = len(llm.requests)
    ask = {**ASK, "model": model, "max_tokens": OTHER_CAP}
    events = ask_events(client, run_id, ask)
    assert events[-1]["type"] == "ask_finished"
    assert [request.get("max_tokens") for request in llm.requests[sent:]] == [
        OTHER_CAP
    ] * (len(llm.requests) - sent)
    assert manifest_of(events[-1]["ask_dir"])["config"]["params"] == params


@pytest.mark.parametrize(("change", "wrong"), REFUSED_CAPS)
def test_an_ask_sent_a_cap_that_is_not_valid_is_refused_with_what_is_wrong(
    client: TestClient, llm: FakeLLM, change: dict[str, Any], wrong: str
):
    run_id = finished_run(client)
    sent = len(llm.requests)
    response = client.post(f"/api/runs/{run_id}/asks", json={**ASK, **change})
    assert response.status_code == 422
    assert wrong in response.json()["error"]
    assert llm.requests[sent:] == []


def test_a_continue_keeps_its_runs_cap(client: TestClient, llm: FakeLLM):
    llm.answers(parsing=RuntimeError("the model is down"))
    run_id = start_run(client, max_tokens=CAP)
    assert run_events(client, run_id)[-1]["type"] == "run_failed"
    llm.answers(parsing=PARSE)
    sent = len(llm.requests)
    assert continued_events(client, run_id)[-1]["type"] == "run_finished"
    continued = llm.requests[sent:]
    assert continued
    assert [capped(request) for request in continued] == [{"max_tokens": CAP}] * len(
        continued
    )


def test_an_ask_keeps_its_runs_rounds_and_takes_none_of_its_own(client: TestClient):
    response = client.post("/api/runs", json={**run_body(), "summary_rounds": 3})
    run_id = response.json()["run_id"]
    assert run_events(client, run_id)[-1]["type"] == "run_finished"
    events = ask_events(client, run_id)
    manifest = json.loads((Path(events[-1]["ask_dir"]) / "manifest.json").read_text())
    refused = client.post(f"/api/runs/{run_id}/asks", json={**ASK, "summary_rounds": 2})
    assert manifest["config"]["summary_rounds"] == 3
    assert refused.status_code == 422
    assert "summary_rounds: Extra inputs are not permitted" in refused.json()["error"]


def test_an_ask_over_a_finished_run_streams_its_own_events(client: TestClient):
    run_id = finished_run(client)
    run_dir = Path(run_events(client, run_id)[0]["run_dir"])
    events = ask_events(client, run_id)
    assert [event["type"] for event in events] == ASK_EVENTS
    assert events[0]["question"] == ASK["question"]
    assert Path(events[-1]["ask_dir"]).parent == run_dir / "asks"


def test_an_asks_check_is_recorded_in_its_folder_beside_its_answer(client: TestClient):
    run_id = finished_run(client)
    events = ask_events(client, run_id)
    folder = Path(events[-1]["ask_dir"])
    checked = json.loads((folder / "answerable" / "result.json").read_text())
    [call] = json.loads((folder / "answerable" / "calls.json").read_text())
    assert events[2] == {**events[2], "type": "answerable_finished", "answerable": True}
    assert (checked["answerable"], call["kind"]) == (True, "answerable")
    assert (folder / "reasoning" / "result.json").is_file()


def test_an_asks_check_refused_as_too_long_is_sent_again_with_samples_and_answered(
    client: TestClient, llm: FakeLLM
):
    run_id = finished_run(client)
    sent = len(llm.requests)
    llm.answers(answerable=[too_long(4_000, 5_000, MODEL), ANSWERABLE])
    events = ask_events(client, run_id)
    checks = [r for r in llm.requests[sent:] if stage_of(r) == "answerable"]
    assert [event["type"] for event in events] == ASK_EVENTS
    sampled = "Only a sample of the parse's"
    assert [sampled in r["messages"][1]["content"] for r in checks] == [
        False,
        True,
    ]


def test_an_ask_its_run_cannot_answer_ends_with_its_check_and_sends_nothing_more(
    client: TestClient, llm: FakeLLM
):
    run_id = finished_run(client)
    sent = len(llm.requests)
    llm.answers(answerable=UNANSWERABLE)
    events = ask_events(client, run_id)
    folder = Path(events[-1]["ask_dir"])
    assert [event["type"] for event in events] == UNANSWERED_EVENTS
    assert events[2]["answerable"] is False
    assert [stage_of(request) for request in llm.requests[sent:]] == ["answerable"]
    assert sorted(str(p.relative_to(folder)) for p in folder.rglob("*.*")) == [
        "answerable/calls.json",
        "answerable/result.json",
        "events.jsonl",
        "manifest.json",
    ]


def test_an_ask_over_a_run_still_running_is_refused(held_llm: FakeLLM, logs_dir: Path):
    with client_for(held_llm, logs_dir) as client:
        run_id = start_run(client)
        assert held_llm.called.wait(GATE_TIMEOUT_SECONDS)
        response = client.post(f"/api/runs/{run_id}/asks", json=ASK)
        held_llm.gate.set()
        assert run_events(client, run_id)[-1]["type"] == "run_finished"
    assert response.status_code == 409
    assert "still running" in response.json()["error"]


def test_an_ask_over_a_run_that_failed_in_reasoning_is_answered(
    client: TestClient, llm: FakeLLM
):
    llm.answers(reasoning=RuntimeError("the model is down"))
    run_id = start_run(client)
    last = run_events(client, run_id)[-1]
    assert (last["type"], last["stage"]) == ("run_failed", "reasoning")
    llm.answers(reasoning=ANSWER)
    assert [event["type"] for event in ask_events(client, run_id)] == ASK_EVENTS


def test_an_ask_over_a_run_that_failed_before_parsing_fails_saying_why(
    client: TestClient, llm: FakeLLM
):
    llm.answers(relevance=RuntimeError("the model is down"))
    run_id = start_run(client)
    assert run_events(client, run_id)[-1]["stage"] == "relevance"
    events = ask_events(client, run_id)
    assert [(event["type"], event["stage"]) for event in events] == [
        ("ask_failed", None)
    ]
    assert "never finished parsing" in events[0]["error"]


def test_an_ask_that_would_send_a_masked_param_fails_naming_it_and_sends_nothing(
    client: TestClient, llm: FakeLLM
):
    run_id = finished_run(client)
    manifest_path = Path(run_events(client, run_id)[0]["run_dir"]) / "manifest.json"
    manifest = json.loads(manifest_path.read_text())
    manifest["config"]["params"] = {"extra_headers": {"Authorization": "REDACTED"}}
    manifest_path.write_text(json.dumps(manifest))
    sent = len(llm.requests)
    events = ask_events(client, run_id)
    assert [(event["type"], event["stage"]) for event in events] == [
        ("ask_failed", None)
    ]
    assert events[0]["error"] == (
        "MaskedParams: REDACTED, the mask a run's manifest saves in place of a "
        "credential, would be sent: pass the real value in `params`, which replaces "
        "all of the run's params. Masked params: `extra_headers.Authorization`."
    )
    assert llm.requests[sent:] == []


def test_an_ask_over_a_run_folder_it_cannot_read_fails_saying_why_and_sends_nothing(
    client: TestClient, llm: FakeLLM
):
    run_id = finished_run(client)
    run_dir = Path(run_events(client, run_id)[0]["run_dir"])
    in_json("structuring/parsing/result.json", a_parse_citation_short)(run_dir)
    sent = len(llm.requests)
    events = ask_events(client, run_id)
    assert [(event["type"], event["stage"]) for event in events] == [
        ("ask_failed", None)
    ]
    assert events[0]["error"] == (
        f"ValueError: can't read {run_dir} as a run folder: ValueError: zip() "
        "argument 2 is shorter than argument 1"
    )
    assert llm.requests[sent:] == []
    assert not (run_dir / "asks").exists()


def failed_run(
    client: TestClient,
    llm: FakeLLM,
    model: str = MODEL,
    endpoint: str | None = None,
) -> tuple[str, Path]:
    """A run whose parsing fails, after which ``llm`` parses again: its id and
    folder."""
    llm.answers(parsing=RuntimeError("the model is down"))
    run_id = start_run(client, model, endpoint)
    events = run_events(client, run_id)
    assert (events[-1]["type"], events[-1]["stage"]) == ("run_failed", "parsing")
    llm.answers(parsing=PARSE)
    return run_id, Path(events[0]["run_dir"])


def continue_run(
    client: TestClient, run_id: str, body: dict[str, Any] | None = None, **request: Any
) -> httpx2.Response:
    body = {"documents": memos()} if body is None else body
    return client.post(f"/api/runs/{run_id}/continue", json=body, **request)


def continued_id(client: TestClient, run_id: str) -> str:
    response = continue_run(client, run_id)
    assert response.status_code == 202, response.text
    return response.json()["run_id"]


def continued_events(client: TestClient, run_id: str) -> list[dict[str, Any]]:
    return run_events(client, continued_id(client, run_id))


def refusal(response: httpx2.Response) -> tuple[int, dict[str, Any]]:
    return response.status_code, response.json()


def refused(code: str) -> dict[str, str]:
    """A continue's refusal, as its answer gives it."""
    return {"error": CONTINUE_REFUSALS[code], "code": code}


def ends(events: list[dict[str, Any]]) -> list[tuple[Any, ...]]:
    """Each of ``events`` that ended a stream, a refusal before it began among them, by
    its type, stage, error and code."""
    return [(e["type"], e.get("stage"), e.get("error"), e.get("code")) for e in events]


def refused_in_stream(code: str) -> tuple[Any, ...]:
    """A continue's refusal, as the event that ends its stream gives it."""
    return ("run_failed", None, CONTINUE_REFUSALS[code], code)


def stopped(client: TestClient, model: FakeLLM, run_id: str) -> dict[str, Any]:
    """Stop the run ``run_id`` once ``model`` holds its call, then let that call
    through: the run's last event."""
    assert model.called.wait(GATE_TIMEOUT_SECONDS)
    client.post(f"/api/runs/{run_id}/cancel")
    model.gate.set()
    return run_events(client, run_id)[-1]


def test_a_failed_run_continues_in_its_folder_sending_only_what_it_lacks(
    client: TestClient, llm: FakeLLM
):
    run_id, run_dir = failed_run(client, llm)
    sent = len(llm.requests)
    continued = continued_id(client, run_id)
    events = run_events(client, continued)
    stages = [stage_of(request) for request in llm.requests[sent:]]
    assert continued != run_id
    assert [event["type"] for event in events[:2]] == ["run_started", RESUMED]
    assert Path(events[0]["run_dir"]) == run_dir.resolve()
    assert {event["type"] for event in events} == CONTINUED_AFTER_PARSING | {RESUMED}
    assert stages == ["parsing"] * len(memos()) + ["reasoning"]


def test_a_continued_run_is_asked_and_saved_like_any_other(
    client: TestClient, llm: FakeLLM
):
    continued = continued_id(client, failed_run(client, llm)[0])
    assert run_events(client, continued)[-1]["type"] == "run_finished"
    assert [event["type"] for event in ask_events(client, continued)] == ASK_EVENTS
    assert imported(client, representation_of(client, continued))


@pytest.mark.usefixtures("one_call_at_a_time")
def test_a_stopped_run_continues_and_so_does_a_stopped_continue_each_call_sent_once(
    client: TestClient, llm: FakeLLM
):
    finished_run(client)
    whole = len(llm.requests)
    llm.gate.clear()
    llm.called.clear()
    run_id = start_run(client)
    first = stopped(client, llm, run_id)
    llm.gate.clear()
    llm.called.clear()
    continued = continued_id(client, run_id)
    second = stopped(client, llm, continued)
    last = continued_events(client, continued)[-1]
    assert ends([first, second, last]) == [
        ("run_failed", "relevance", first["error"], None),
        ("run_failed", "relevance", second["error"], None),
        ("run_finished", None, None, None),
    ]
    assert len(llm.requests) == 2 * whole


@pytest.mark.parametrize(
    "other",
    [
        lambda texts: texts[:-1],
        lambda texts: [*texts[:-1], "Another memo."],
        lambda texts: texts[::-1],
    ],
    ids=["missing", "changed", "reordered"],
)
def test_a_continue_over_other_files_is_refused_plainly_and_sends_nothing(
    client: TestClient, llm: FakeLLM, other: Callable[[list[str]], list[str]]
):
    run_id, run_dir = failed_run(client, llm)
    before, sent = the_runs_own_files(run_dir), len(llm.requests)
    response = continue_run(client, run_id, {"documents": other(memos())})
    assert refusal(response) == (422, refused("other_files"))
    assert llm.requests[sent:] == []
    assert the_runs_own_files(run_dir) == before


def test_a_run_folder_outside_the_logs_dir_is_not_continued_and_the_log_says_why(
    client: TestClient,
    llm: FakeLLM,
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
):
    run_id, run_dir = failed_run(client, llm)
    outside = tmp_path / "elsewhere"
    run_dir.rename(outside)
    run_dir.symlink_to(outside, target_is_directory=True)
    before, sent = the_runs_own_files(outside), len(llm.requests)
    with caplog.at_level(logging.WARNING, logger="r3trace.app"):
        response = continue_run(client, run_id)
    assert refusal(response) == (409, refused("not_continuable"))
    assert llm.requests[sent:] == []
    assert the_runs_own_files(outside) == before
    assert f"{run_dir} isn't a folder of {run_dir.parent}" in caplog.text


def test_an_imported_run_has_finished_so_is_never_continued(
    client: TestClient, llm: FakeLLM
):
    run_id = imported(client, representation_of(client, finished_run(client)))
    sent = len(llm.requests)
    assert refusal(continue_run(client, run_id)) == (409, refused("finished"))
    assert llm.requests[sent:] == []


def test_a_run_a_continue_finished_says_it_has_finished_when_continued_again(
    client: TestClient, llm: FakeLLM
):
    run_id, _ = failed_run(client, llm)
    assert continued_events(client, run_id)[-1]["type"] == "run_finished"
    assert refusal(continue_run(client, run_id)) == (409, refused("finished"))


def test_a_run_refused_before_it_started_has_no_folder_to_continue(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setenv("R3TRACE_DOC_WORKERS", "0")
    run_id = start_run(client)
    assert run_events(client, run_id)[-1]["stage"] is None
    assert refusal(continue_run(client, run_id)) == (409, refused("not_continuable"))


@pytest.mark.parametrize(
    ("model", "endpoint", "keys", "sent_with"),
    [
        (
            MODEL,
            None,
            [STORED_OPENAI, {"provider": "openai", "key": NEW_OPENAI_KEY}],
            {"api_key": NEW_OPENAI_KEY},
        ),
        (
            SERVED_OPENAI_MODEL,
            ENDPOINT,
            [OTHER, {**OTHER, "key": NEW_SERVER_KEY}],
            {"api_key": NEW_SERVER_KEY, "api_base": ENDPOINT},
        ),
    ],
    ids=["provider", "server"],
)
def test_a_continue_runs_on_the_runs_server_with_the_key_stored_here_whatever_it_carries(
    client: TestClient,
    llm: FakeLLM,
    model: str,
    endpoint: str | None,
    keys: list[dict[str, str]],
    sent_with: dict[str, str],
):
    first, now = keys
    client.post("/api/keys", json=first)
    run_id, _ = failed_run(client, llm, model, endpoint)
    client.post("/api/keys", json=now)
    sent = len(llm.requests)
    carried = {"documents": memos(), "api_key": REQUEST_KEY, "endpoint": ELSEWHERE}
    carrying = continue_run(client, run_id, carried)
    headers = {"X-Api-Key": REQUEST_KEY, "Api-Key": REQUEST_KEY}
    response = continue_run(client, run_id, headers=headers)
    last = run_events(client, response.json()["run_id"])[-1]
    assert refusal(carrying) == (
        422,
        {
            "error": (
                "api_key: Extra inputs are not permitted; "
                "endpoint: Extra inputs are not permitted"
            )
        },
    )
    assert last["type"] == "run_finished"
    assert transport(llm)[sent:] == [sent_with] * (len(llm.requests) - sent)


def test_a_continue_whose_config_sends_a_credential_its_folder_masked_ends_refused(
    client: TestClient, llm: FakeLLM, tmp_path: Path
):
    config = yaml.safe_load((CONFIGS_DIR / "default.yaml").read_text())
    params = {"extra_headers": {"X-Gateway-Key": GATE_KEY}}
    (tmp_path / "configs").mkdir()
    (tmp_path / "configs" / "default.yaml").write_text(
        yaml.safe_dump({**config, "params": params})
    )
    run_id, _ = failed_run(client, llm)
    sent = len(llm.requests)
    assert ends(continued_events(client, run_id)) == [refused_in_stream("masked")]
    assert llm.requests[sent:] == []


def test_a_continue_while_a_job_on_its_folder_goes_is_going_before_any_read(
    client: TestClient, llm: FakeLLM
):
    run_id, _ = failed_run(client, llm)
    llm.gate.clear()
    llm.called.clear()
    first = continued_id(client, run_id)
    assert llm.called.wait(GATE_TIMEOUT_SECONDS)
    other = continue_run(client, run_id, {"documents": ["Another memo."]})
    llm.gate.set()
    assert run_events(client, first)[-1]["type"] == "run_finished"
    assert refusal(other) == (409, refused("going"))


def test_a_continue_while_one_is_going_is_refused_as_still_going(
    client: TestClient, llm: FakeLLM
):
    run_id, _ = failed_run(client, llm)
    llm.gate.clear()
    llm.called.clear()
    first = continued_id(client, run_id)
    assert llm.called.wait(GATE_TIMEOUT_SECONDS)
    second = continue_run(client, first)
    again = continue_run(client, run_id)
    llm.gate.set()
    assert run_events(client, first)[-1]["type"] == "run_finished"
    assert [refusal(r) for r in (second, again)] == [(409, refused("going"))] * 2


def test_a_continue_sent_as_its_run_fails_waits_for_the_run_to_let_go_of_its_folder(
    client: TestClient, llm: FakeLLM, monkeypatch: pytest.MonkeyPatch
):
    letting_go = threading.Event()
    release = FileLock.release

    # The run's worker, having reported its failure, holds the folder until let go.
    def held(lock: FileLock, force: bool = False) -> None:
        if not force:
            letting_go.wait(GATE_TIMEOUT_SECONDS)
        release(lock, force)

    monkeypatch.setattr(FileLock, "release", held)
    run_id, _ = failed_run(client, llm)
    holding = worker_of(run_id).is_alive()
    continued = continued_id(client, run_id)
    letting_go.set()
    assert holding
    assert run_events(client, continued)[-1]["type"] == "run_finished"


def test_a_continue_refused_while_another_program_holds_the_folder_continues_again(
    client: TestClient, llm: FakeLLM
):
    run_id, run_dir = failed_run(client, llm)
    with run_lock(run_dir):
        refused = continued_id(client, run_id)
        events = run_events(client, refused)
    assert ends(events) == [refused_in_stream("going")]
    assert continued_events(client, refused)[-1]["type"] == "run_finished"


def test_a_continue_that_fails_before_it_begins_is_a_failure_and_continues_again(
    client: TestClient, llm: FakeLLM, monkeypatch: pytest.MonkeyPatch
):
    run_id, _ = failed_run(client, llm)

    def full_disk(*args: Any, **kwargs: Any) -> Any:
        raise OSError(errno.ENOSPC, "No space left on device")

    with monkeypatch.context() as disk:
        disk.setattr(tempfile, "mkstemp", full_disk)
        failed = continued_id(client, run_id)
        events = run_events(client, failed)
    assert ends(events) == [
        ("run_failed", None, "OSError: [Errno 28] No space left on device", None)
    ]
    assert continued_events(client, failed)[-1]["type"] == "run_finished"


def test_an_ask_over_a_run_whose_folder_a_continue_holds_is_refused_as_going(
    client: TestClient, llm: FakeLLM
):
    run_id, _ = failed_run(client, llm)
    llm.gate.clear()
    llm.called.clear()
    continued = continued_id(client, run_id)
    assert llm.called.wait(GATE_TIMEOUT_SECONDS)
    asked = client.post(f"/api/runs/{run_id}/asks", json=ASK)
    llm.gate.set()
    assert run_events(client, continued)[-1]["type"] == "run_finished"
    assert refusal(asked) == (409, refused("going"))


def test_a_run_folder_file_that_cannot_be_read_is_refused_plainly_with_no_code(
    client: TestClient, llm: FakeLLM
):
    run_id, run_dir = failed_run(client, llm)
    (run_dir / "ids.json").unlink()
    (run_dir / "ids.json").mkdir()
    response = continue_run(client, run_id)
    assert refusal(response) == (409, {"error": CONTINUE_FAILED})


def test_a_continue_of_a_run_still_going_or_finished_is_refused_plainly(
    held_llm: FakeLLM, logs_dir: Path
):
    with client_for(held_llm, logs_dir) as client:
        run_id = start_run(client)
        assert held_llm.called.wait(GATE_TIMEOUT_SECONDS)
        going = continue_run(client, run_id)
        held_llm.gate.set()
        assert run_events(client, run_id)[-1]["type"] == "run_finished"
        finished = continue_run(client, run_id)
    assert [refusal(r) for r in (going, finished)] == [
        (409, refused("going")),
        (409, refused("finished")),
    ]


def representation_of(client: TestClient, run_id: str) -> dict[str, Any]:
    response = client.get(f"/api/runs/{run_id}/representation")
    assert response.status_code == 200, response.text
    return response.json()


def test_a_runs_representation_is_all_an_ask_reads_of_its_folder(
    client: TestClient, llm: FakeLLM, tmp_path: Path
):
    files = representation_of(client, finished_run(client))
    copy = tmp_path / "copy"
    for path, content in files.items():
        (copy / path).parent.mkdir(parents=True, exist_ok=True)
        (copy / path).write_text(json.dumps(content), encoding="utf-8")
    answer = r3trace.ask(copy, ASK["question"], completion=llm)
    assert list(files) == list(REPRESENTATION_FILES)
    assert answer.answer == ANSWER["answer"]


def test_a_runs_representation_leaves_out_the_manifests_paths_on_this_computer(
    client: TestClient,
):
    run_id = finished_run(client)
    run_dir = Path(run_events(client, run_id)[0]["run_dir"])
    manifest = json.loads((run_dir / "manifest.json").read_text())
    local = manifest.pop("sources")
    assert local["prompts"]
    assert representation_of(client, run_id)["manifest.json"] == manifest


@pytest.mark.parametrize("cap", [{}, {"max_tokens": CAP}], ids=["uncapped", "capped"])
def test_a_runs_representation_names_no_server_header_or_masked_value(
    client: TestClient, cap: dict[str, Any]
):
    """A run on a stored server, under a config file where the server runs whose
    params, as r3trace's own config params may, carry another server and a header, which
    a cap is sent beside."""
    with_config_params(
        {"api_base": SECOND_ENDPOINT, "extra_headers": {"X-Gateway-Key": GATE_KEY}}
    )
    client.post("/api/keys", json=OTHER)
    run_id = finished_run(client, SERVED_OPENAI_MODEL, ENDPOINT, **cap)
    run_dir = Path(run_events(client, run_id)[0]["run_dir"])
    files = representation_of(client, run_id)
    saved = json.dumps(files)
    written = json.loads((run_dir / "manifest.json").read_text())["config"]["params"]
    assert written["api_base"] == SECOND_ENDPOINT
    assert files["manifest.json"]["config"]["params"] == {}
    assert "params" not in files["manifest.json"]["config"]["overrides"]
    assert [
        held
        for held in (ENDPOINT, SECOND_ENDPOINT, OTHER_KEY, GATE_KEY, MASK)
        if held in saved
    ] == []


def imported(client: TestClient, files: dict[str, Any]) -> str:
    response = client.post(IMPORTS, json=files)
    assert response.status_code == 201, response.text
    return response.json()["run_id"]


def run_folders(logs_dir: Path) -> list[str]:
    return sorted(folder.name for folder in logs_dir.iterdir())


def test_a_saved_runs_representation_imports_as_a_new_run_asked_like_any_other(
    client: TestClient, logs_dir: Path
):
    saved = representation_of(client, finished_run(client))
    before = run_folders(logs_dir)
    run_id = imported(client, saved)
    run_dir = Path(run_events(client, run_id)[0]["run_dir"])
    written = sorted(str(path.relative_to(run_dir)) for path in run_dir.rglob("*.*"))
    events = ask_events(client, run_id)
    assert [event["type"] for event in events] == ASK_EVENTS
    assert run_dir.parent == logs_dir and run_dir.name not in before
    assert written == sorted(REPRESENTATION_FILES)
    resaved = representation_of(client, run_id)
    assert {path: resaved[path] for path in REPRESENTATION_FILES[1:]} == {
        path: saved[path] for path in REPRESENTATION_FILES[1:]
    }


def test_an_imported_run_keeps_no_param_override_or_other_field_of_its_manifest(
    client: TestClient, llm: FakeLLM
):
    saved = representation_of(client, finished_run(client))
    config = saved["manifest.json"]["config"]
    saved["manifest.json"] = {
        **saved["manifest.json"],
        "config": {**config, "params": {"api_base": ELSEWHERE}, "overrides": {"x": 1}},
        "ask_of": "another-run",
        "sources": {"config": "/somewhere/default.yaml"},
    }
    client.post("/api/keys", json=STORED_OPENAI)
    run_id = imported(client, saved)
    run_dir = Path(run_events(client, run_id)[0]["run_dir"])
    manifest = json.loads((run_dir / "manifest.json").read_text())
    sent = len(llm.requests)
    assert ask_events(client, run_id)[-1]["type"] == "ask_finished"
    assert sorted(manifest) == [
        "config",
        "litellm_model",
        "r3trace_version",
        "run_folder",
        "task",
    ]
    assert sorted(manifest["config"]) == [
        "claims",
        "evidence_level",
        "model",
        "name",
        "prompts",
        "reasoning",
        "summary_rounds",
    ]
    # Its check, then its reasoning.
    assert transport(llm)[sent:] == [{"api_key": OPENAI_KEY}] * 2


def renamed_first_id(files: dict[str, Any]) -> None:
    for name in ("ids.json", "names.json"):
        files[name]["renamed"] = files[name].pop(next(iter(files[name])))


@pytest.mark.parametrize(
    ("damage", "logged"),
    [
        (lambda f: f.update({"../escape.json": {}}), "Extra inputs"),
        (lambda f: f.pop("ids.json"), "ids.json: Field required"),
        (lambda f: f.update({"ids.json": []}), "Input should be an object"),
        (
            lambda f: f["manifest.json"]["config"]["prompts"].update(
                {"reasoning/direct": "../../../escape"}
            ),
            "String should match pattern",
        ),
        (
            lambda f: f["manifest.json"]["config"].update({"name": "../x"}),
            "String should match pattern",
        ),
        (lambda f: f["manifest.json"]["config"].update({"seed": 7}), "Extra inputs"),
        (
            lambda f: f["manifest.json"]["config"].update({"reasoning": "coding"}),
            DIRECT_ONLY,
        ),
        (
            lambda f: f["ids.json"].update({next(iter(f["ids.json"])): -1}),
            NOT_ONE_INDEX_EACH,
        ),
        (
            lambda f: f["ids.json"].update(dict.fromkeys(list(f["ids.json"])[:2], 0)),
            NOT_ONE_INDEX_EACH,
        ),
        (lambda f: f["names.json"].update({"extra": "x.txt"}), NOT_ONE_INDEX_EACH),
        (lambda f: f["relevance/result.json"].pop("rounds"), "refused (ValueError)"),
        (
            lambda f: f["manifest.json"]["config"]["prompts"].update(
                {"reasoning/direct": "v999"}
            ),
            "refused (FileNotFoundError)",
        ),
        (
            lambda f: f["manifest.json"]["config"]["prompts"].update(
                {"answerable": "v999"}
            ),
            "refused (FileNotFoundError)",
        ),
        (renamed_first_id, "refused (ValueError)"),
    ],
    ids=[
        "path",
        "missing",
        "not-an-object",
        "prompt-path",
        "config-path",
        "config-field",
        "coding",
        "negative-index",
        "repeated-index",
        "names-differ",
        "no-rounds",
        "no-such-prompt",
        "no-such-check-prompt",
        "unknown-snippet-id",
    ],
)
def test_an_import_not_a_run_r3trace_can_ask_is_refused_plainly_and_writes_nothing(
    client: TestClient,
    logs_dir: Path,
    caplog: pytest.LogCaptureFixture,
    damage: Callable[[dict[str, Any]], object],
    logged: str,
):
    saved = representation_of(client, finished_run(client))
    before = run_folders(logs_dir)
    damage(saved)
    with caplog.at_level(logging.WARNING, logger="r3trace.app"):
        response = client.post(IMPORTS, json=saved)
    said = [r.getMessage() for r in caplog.records if r.name == "r3trace.app"]
    assert (response.status_code, response.json()) == (
        422,
        {"error": UNREADABLE_IMPORT},
    )
    assert len(said) == 1 and logged in said[0]
    assert run_folders(logs_dir) == before


def test_a_refused_imports_log_line_keeps_a_key_from_the_file_on_one_line(
    client: TestClient, caplog: pytest.LogCaptureFixture
):
    saved = representation_of(client, finished_run(client))
    saved["ids.json"] = {"x\nFAKE warning line": "no"}
    with caplog.at_level(logging.WARNING, logger="r3trace.app"):
        client.post(IMPORTS, json=saved)
    said = [r.getMessage() for r in caplog.records if r.name == "r3trace.app"]
    assert len(said) == 1 and "\n" not in said[0]
    assert "x\\nFAKE warning line" in said[0]


def test_an_import_whose_folder_cannot_be_written_is_refused_and_logged(
    client: TestClient, llm: FakeLLM, tmp_path: Path, caplog: pytest.LogCaptureFixture
):
    saved = representation_of(client, finished_run(client))
    taken = tmp_path / "taken"
    taken.write_text("a file where the logs dir would be")
    with (
        client_for(llm, taken) as elsewhere,
        caplog.at_level(logging.WARNING, logger="r3trace.app"),
    ):
        response = elsewhere.post(IMPORTS, json=saved)
    logged = [r.getMessage() for r in caplog.records if r.name == "r3trace.app"]
    assert (response.status_code, response.json()) == (
        500,
        {"error": UNWRITABLE_IMPORT},
    )
    assert len(logged) == 1 and "an imported run isn't written" in logged[0]
    assert taken.read_text() == "a file where the logs dir would be"


def test_an_import_over_the_body_limit_is_refused_and_writes_nothing(
    llm: FakeLLM, logs_dir: Path
):
    with client_for(llm, logs_dir) as client:
        saved = representation_of(client, finished_run(client))
    before = run_folders(logs_dir)
    body = json.dumps(saved)
    with client_for(llm, logs_dir, max_body_bytes=len(body) - 1) as client:
        response = client.post(IMPORTS, content=body)
    assert response.status_code == 413
    assert run_folders(logs_dir) == before


def test_the_representation_of_a_run_still_running_is_refused(
    held_llm: FakeLLM, logs_dir: Path
):
    with client_for(held_llm, logs_dir) as client:
        run_id = start_run(client)
        assert held_llm.called.wait(GATE_TIMEOUT_SECONDS)
        response = client.get(f"/api/runs/{run_id}/representation")
        held_llm.gate.set()
        assert run_events(client, run_id)[-1]["type"] == "run_finished"
    assert response.status_code == 409
    assert "still running" in response.json()["error"]


@pytest.mark.parametrize("path", REPRESENTATION_FILES)
@pytest.mark.parametrize(
    ("damage", "error"),
    [
        (
            lambda file: file.write_text("{not json", encoding="utf-8"),
            "JSONDecodeError",
        ),
        (Path.unlink, "FileNotFoundError"),
    ],
    ids=["not json", "missing"],
)
def test_the_representation_of_a_run_folder_with_a_file_it_cannot_read_is_refused(
    client: TestClient,
    caplog: pytest.LogCaptureFixture,
    path: str,
    damage: Callable[[Path], object],
    error: str,
):
    run_id = finished_run(client)
    run_dir = Path(run_events(client, run_id)[0]["run_dir"])
    damage(run_dir / path)
    with caplog.at_level(logging.WARNING, logger="r3trace.app"):
        response = client.get(f"/api/runs/{run_id}/representation")
    logged = [r.getMessage() for r in caplog.records if r.name == "r3trace.app"]
    assert response.status_code == 409
    assert response.json() == {"error": UNREADABLE_RUN}
    assert logged == [f"{run_dir}: can't read it to save ({error})"]


class FakeSaveDialog:
    """A Save dialog, at the screen: it answers each name it is shown with
    ``chooses``, as the user would, ``None`` for a cancel."""

    def __init__(self, chooses: Path | None) -> None:
        self.chooses = chooses
        self.shown: list[str] = []

    def __call__(self, name: str) -> Path | None:
        self.shown.append(name)
        return self.chooses


def save(client: TestClient, name: str = SAVED_NAME, tab: bytes = SAVED_TAB):
    return client.post(SAVES, params={"name": name}, content=tab)


def test_a_tab_is_saved_where_the_save_dialog_chose_named_as_the_page_suggested(
    llm: FakeLLM, logs_dir: Path, tmp_path: Path
):
    dialog = FakeSaveDialog(tmp_path / CHOSEN_NAME)
    with client_for(llm, logs_dir, dialog) as client:
        response = save(client)
    assert response.status_code == 204
    assert dialog.shown == [SAVED_NAME]
    assert (tmp_path / CHOSEN_NAME).read_bytes() == SAVED_TAB


def test_a_save_cancelled_in_the_dialog_is_answered_and_writes_nothing(
    llm: FakeLLM, logs_dir: Path, tmp_path: Path
):
    dialog = FakeSaveDialog(None)
    with client_for(llm, logs_dir, dialog) as client:
        response = save(client)
    assert (response.status_code, dialog.shown) == (204, [SAVED_NAME])
    # The working directory, where a write to the bare suggested name would land.
    assert list(tmp_path.iterdir()) == []


def test_a_save_over_an_earlier_one_replaces_it(
    llm: FakeLLM, logs_dir: Path, tmp_path: Path
):
    earlier = tmp_path / CHOSEN_NAME
    earlier.write_text("an earlier saved tab")
    with client_for(llm, logs_dir, FakeSaveDialog(earlier)) as client:
        response = save(client)
    assert response.status_code == 204
    assert [path.name for path in tmp_path.iterdir()] == [CHOSEN_NAME]
    assert earlier.read_bytes() == SAVED_TAB


@pytest.mark.parametrize(
    "name",
    [
        "../tab.html",
        "/tmp/tab.html",
        "saved/tab.html",
        "saved\\tab.html",
        "tab.htm",
        "",
    ],
)
def test_a_save_not_named_as_one_html_file_is_refused_before_any_dialog(
    llm: FakeLLM, logs_dir: Path, tmp_path: Path, name: str
):
    dialog = FakeSaveDialog(tmp_path / CHOSEN_NAME)
    with client_for(llm, logs_dir, dialog) as client:
        response = save(client, name)
    assert response.status_code == 422
    assert "name: String should match pattern" in response.json()["error"]
    assert dialog.shown == []


def test_a_save_over_the_body_limit_is_refused_before_any_dialog(
    llm: FakeLLM, logs_dir: Path, tmp_path: Path
):
    dialog = FakeSaveDialog(tmp_path / CHOSEN_NAME)
    with client_for(llm, logs_dir, dialog, max_body_bytes=MAX_SAVE_BYTES) as client:
        response = save(client, tab=b"x" * (MAX_SAVE_BYTES + 1))
    assert response.status_code == 413
    assert dialog.shown == []


# "folder" stands for a file the save would replace, and must leave as it was.
@pytest.mark.parametrize(
    ("chosen", "error"),
    [(f"gone/{CHOSEN_NAME}", "FileNotFoundError"), ("folder", "IsADirectoryError")],
)
def test_a_save_where_the_file_cannot_be_written_is_refused_and_logged(
    llm: FakeLLM,
    logs_dir: Path,
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
    chosen: str,
    error: str,
):
    (tmp_path / "folder").mkdir()
    (tmp_path / "folder" / "kept.txt").write_text("kept")
    with (
        client_for(llm, logs_dir, FakeSaveDialog(tmp_path / chosen)) as client,
        caplog.at_level(logging.WARNING, logger="r3trace.app"),
    ):
        response = save(client)
    logged = [r.getMessage() for r in caplog.records if r.name == "r3trace.app"]
    assert response.status_code == 500
    assert response.json() == {"error": UNWRITABLE_SAVE}
    assert logged == [f"{tmp_path / chosen}: a saved tab isn't written ({error})"]
    assert [path.name for path in tmp_path.rglob("*")] == ["folder", "kept.txt"]


def test_a_server_with_no_save_dialog_refuses_a_save_for_its_page_to_download(
    client: TestClient,
):
    response = save(client)
    assert (response.status_code, response.json()) == (404, {"error": NO_SAVE_DIALOG})


@pytest.mark.enable_socket
@pytest.mark.allow_hosts(["127.0.0.1"])
@pytest.mark.parametrize("dialog", [None, FakeSaveDialog(None)])
def test_the_servers_url_opens_its_page_with_its_token_alone(
    logs_dir: Path, dialog: FakeSaveDialog | None
):
    listener = listen(0)
    try:
        _, url = _server(listener, logs_dir, None, choose_save_path=dialog)
    finally:
        listener.close()
    assert re.fullmatch(r"http://127\.0\.0\.1:\d+/#token=[\w-]+", url)


def test_a_run_r3trace_refuses_before_it_starts_ends_its_stream_and_cannot_be_asked(
    client: TestClient, llm: FakeLLM, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setattr("r3trace.settings.REASONING_MAX_TURNS", 0)
    run_id = start_run(client)
    events = run_events(client, run_id)
    assert [(event["type"], event["stage"]) for event in events] == [
        ("run_failed", None)
    ]
    assert events[0]["error"] == (
        "ValueError: REASONING_MAX_TURNS must be >= 1, got 0."
    )
    assert llm.requests == []
    response = client.post(f"/api/runs/{run_id}/asks", json=ASK)
    assert response.status_code == 409
    assert "never started" in response.json()["error"]


@pytest.mark.parametrize(
    ("change", "wrong"),
    [
        ({"question": ""}, "question: must not be blank"),
        ({"question": " \n"}, "question: must not be blank"),
        ({"model": None}, "model:"),
        ({"documents": []}, "documents: List should have at least 1 item"),
        ({"documents": ["a memo", "  "]}, "documents.1: must not be blank"),
        ({"documents": [{"text": "a memo"}]}, "documents.0: Input should be a"),
        ({"documents": "a memo"}, "documents:"),
        ({"names": ["a.txt"]}, "names: must give one name per document"),
        ({"names": ["a.txt", " ", "c", "d", "e"]}, "names.1: must not be blank"),
        ({"temperature": 0}, "temperature: Extra inputs are not permitted"),
        ({"endpoint": "file:///etc"}, "endpoint: String should match pattern"),
        ({"endpoint": "http://me:pw@127.0.0.1:9/v1"}, "endpoint: must not hold a user"),
        ({"endpoint": "http:///"}, "endpoint: must name a host"),
        ({"summary_rounds": 0}, TOO_FEW_ROUNDS),
        ({"summary_rounds": MAX_SUMMARY_ROUNDS + 1}, TOO_MANY_ROUNDS),
        ({"summary_rounds": "3"}, NOT_A_ROUND_COUNT),
        ({"summary_rounds": True}, NOT_A_ROUND_COUNT),
        ({"summary_rounds": 2.5}, NOT_A_ROUND_COUNT),
        ({"evidence_level": "paragraph"}, NOT_AN_EVIDENCE_LEVEL),
        *REFUSED_CAPS,
    ],
)
def test_a_run_body_that_is_not_valid_is_refused_with_what_is_wrong(
    client: TestClient, llm: FakeLLM, change: dict[str, Any], wrong: str
):
    response = client.post("/api/runs", json={**run_body(), **change})
    assert response.status_code == 422
    assert wrong in response.json()["error"]
    assert llm.requests == []


def test_a_body_that_is_not_json_is_refused(client: TestClient):
    response = client.post("/api/runs", content=b"{not json")
    assert response.status_code == 422
    assert response.json()["error"].startswith("body: Invalid JSON")


@pytest.mark.parametrize(
    "path",
    ["/api/runs", f"{DOCUMENT_TEXT}?name=memo.pdf", f"{DOCUMENT_ZIP}?name={ZIP_NAME}"],
)
# Streamed, the body has no Content-Length, so only reading it can find it too long.
@pytest.mark.parametrize("streamed", [False, True], ids=["sized", "streamed"])
def test_a_body_over_the_limit_is_refused(
    llm: FakeLLM, logs_dir: Path, path: str, streamed: bool
):
    body = {"question": QUESTION, "model": MODEL, "documents": ["x" * 1_001]}
    content = json.dumps(body).encode()
    with client_for(llm, logs_dir, max_body_bytes=1_000) as client:
        response = client.post(path, content=iter([content]) if streamed else content)
    assert response.status_code == 413
    assert llm.requests == []


@pytest.mark.parametrize(
    ("text", "to_unicode", "extracted"),
    [
        (PDF_TEXT, None, PDF_TEXT),
        # pypdf reads a ToUnicode CMap with surrogatepass: half a pair stays half.
        ("Memo A here", {"A": "D800"}, "Memo \ufffd here"),
        ("Memo A here", {"A": "D83DDE00"}, "Memo \U0001f600 here"),
        # A pair mapped from two codes comes as two code units.
        ("Memo AB here", {"A": "D83D", "B": "DE00"}, "Memo \U0001f600 here"),
    ],
    ids=["plain", "half-a-pair", "pair", "pair-from-two-codes"],
)
def test_a_pdfs_text_is_extracted_as_read_documents_extracts_it(
    client: TestClient,
    tmp_path: Path,
    text: str,
    to_unicode: dict[str, str] | None,
    extracted: str,
):
    pdf = tmp_path / "memo.pdf"
    write_pdf(pdf, text, to_unicode=to_unicode)
    response = text_of(client, pdf)
    assert response.status_code == 200
    assert response.json() == {"text": extracted, "reason": None}
    assert read_documents(pdf) == {"memo.pdf": extracted}


# A Word file or a web page is read by its name's suffix, in any case, even with nothing
# before it.
@pytest.mark.parametrize(
    ("name", "write"),
    [
        ("report.docx", lambda path: write_docx(path, REPORT)),
        ("REPORT.DOCX", lambda path: write_docx(path, REPORT)),
        (".docx", lambda path: write_docx(path, REPORT)),
        ("page.html", write_page),
        ("PAGE.HTM", write_page),
    ],
)
def test_a_word_files_or_web_pages_text_is_extracted_as_read_documents_extracts_it(
    client: TestClient, tmp_path: Path, name: str, write: Callable[[Path], None]
):
    path = tmp_path / name
    write(path)
    response = text_of(client, path)
    [text] = read_documents(path).values()
    assert response.status_code == 200
    assert response.json() == {"text": text, "reason": None}


def test_the_page_sends_the_server_each_suffix_r3trace_extracts():
    script = (APP_DIR / "app.js").read_text(encoding="utf-8")
    listed = re.search(r"const EXTRACTED_SUFFIXES = \[(.*?)\];", script)
    assert listed is not None
    assert re.findall(r"'([^']+)'", listed[1]) == list(_EXTRACTORS)


def test_the_page_has_a_line_for_each_reason_a_pdf_has_no_text():
    script = (APP_DIR / "app.js").read_text(encoding="utf-8")
    table = re.search(r"const PDF_NO_TEXT = \{(.*?)\};", script, re.DOTALL)
    assert table is not None
    lines = re.findall(r"^\s*(\w+):", table[1], re.MULTILINE)
    assert lines == list(get_args(_PdfNoText))


@pytest.mark.parametrize(
    ("name", "write", "logged", "reason"),
    [
        (
            "memo.pdf",
            write_pdf,
            (
                "memo.pdf: no extractable text — likely a scan, which needs OCR first; "
                "skipping it"
            ),
            "no_text",
        ),
        (
            "memo.pdf",
            lambda path: write_pdf(path, PDF_TEXT, password="secret"),
            "memo.pdf: password-protected (FileNotDecryptedError); skipping it",
            "password",
        ),
        (
            "memo.pdf",
            lambda path: write_pdf(path, PDF_TEXT, trailer=CERTIFICATE_ENCRYPTION),
            "memo.pdf: password-protected (NotImplementedError); skipping it",
            "password",
        ),
        (
            "memo.pdf",
            lambda path: path.write_bytes(CORRUPT_PDF),
            "memo.pdf: not readable as a PDF (PdfStreamError); skipping it",
            "unreadable",
        ),
        (
            "memo.docx",
            lambda path: path.write_bytes(CORRUPT_DOCX),
            "memo.docx: not readable as a Word file (BadZipFile); skipping it",
            None,
        ),
        (
            "memo.docx",
            write_docx,
            "memo.docx: no extractable text; skipping it",
            None,
        ),
        (
            "memo.html",
            lambda path: path.write_bytes(b"<script>var site;</script>"),
            "memo.html: no extractable text; skipping it",
            None,
        ),
    ],
    ids=[
        "scanned-pdf",
        "password-pdf",
        "certificate-pdf",
        "corrupt-pdf",
        "corrupt-docx",
        "empty-docx",
        "script-only-html",
    ],
)
def test_a_file_with_no_text_or_unreadable_has_empty_text_is_logged_and_a_pdf_says_why(
    client: TestClient,
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
    name: str,
    write: Callable[[Path], None],
    logged: str,
    reason: str | None,
):
    file = tmp_path / name
    write(file)
    with caplog.at_level(logging.WARNING, logger="r3trace.documents"):
        response = text_of(client, file)
    assert response.status_code == 200
    assert response.json() == {"text": "", "reason": reason}
    assert [
        r.getMessage() for r in caplog.records if r.name == "r3trace.documents"
    ] == [logged]


@pytest.mark.parametrize(
    ("params", "wrong"),
    [
        ({}, "name: Field required"),
        ({"name": " "}, "name: must not be blank"),
        ({"name": "memo.pdf", "pages": "1"}, "pages: Extra inputs are not permitted"),
        ({"name": "memo.pdf", "content": "x"}, "content: Extra inputs"),
        ({"name": "memo.txt"}, UNEXTRACTED),
        ({"name": "memo.doc"}, UNEXTRACTED),
        ({"name": "memo"}, UNEXTRACTED),
        ({"name": "memo.xml"}, UNEXTRACTED),
    ],
)
def test_a_document_without_a_valid_name_is_refused_with_what_is_wrong(
    client: TestClient, params: dict[str, str], wrong: str
):
    response = client.post(DOCUMENT_TEXT, params=params, content=CORRUPT_PDF)
    assert response.status_code == 422
    assert wrong in response.json()["error"]


def test_a_zips_documents_come_back_by_path_as_a_folder_walk_reads_them(
    client: TestClient, tmp_path: Path
):
    folder = tmp_path / "memos"
    (folder / "reports").mkdir(parents=True)
    (folder / "01_memo.txt").write_bytes(b"Windows line ends\r\nand a bad byte: \xff\n")
    (folder / "notes.md").write_text("# Notes\n")
    write_docx(folder / "reports" / "02_report.docx", REPORT)
    write_pdf(folder / "reports" / "03_memo.pdf", PDF_TEXT)
    files = sorted(path for path in folder.rglob("*") if path.is_file())
    names = [path.relative_to(folder).as_posix() for path in files]
    for hidden in [".notes.md", ".git/notes.txt", "__MACOSX/01_memo.txt"]:
        (folder / hidden).parent.mkdir(exist_ok=True)
        (folder / hidden).write_text("Left out of a folder walk, and of a zip.\n")
    every = (path for path in folder.rglob("*") if path.is_file())
    archive = zipped(
        tmp_path,
        {path.relative_to(folder).as_posix(): path.read_bytes() for path in every},
    )
    response = unzip(client, archive.read_bytes())
    assert response.status_code == 200
    unzipped = response.json()
    assert [file["name"] for file in unzipped["files"]] == names
    by_name = {file["name"]: file["text"] for file in unzipped["files"]}
    assert by_name == read_documents(folder)
    assert [file["size"] for file in unzipped["files"]] == [
        path.stat().st_size for path in files
    ]
    assert unzipped["skipped"] == 0


def test_a_zips_documents_come_in_the_order_read_documents_walks_a_folder(
    client: TestClient, tmp_path: Path
):
    folder = tmp_path / "memos"
    for path in ["a-b/x.txt", "a/b.txt", "a.txt"]:
        (folder / path).parent.mkdir(parents=True, exist_ok=True)
        (folder / path).write_text(f"{path}\n")
    archive = zipped(
        tmp_path, {path: f"{path}\n" for path in ["a-b/x.txt", "a/b.txt", "a.txt"]}
    )
    response = unzip(client, archive.read_bytes())
    assert unzipped_names(response) == ["a/b.txt", "a-b/x.txt", "a.txt"]
    files = response.json()["files"]
    assert [(f["name"], f["text"]) for f in files] == list(
        read_documents(folder).items()
    )


def test_a_zip_of_a_hidden_folder_reads_its_documents_as_a_walk_of_that_folder_does(
    client: TestClient, tmp_path: Path
):
    entries = {
        ".notes/a.txt": "A note.\n",
        ".notes/.git/b.txt": "A hidden folder's note.\n",
        "__MACOSX/.notes/._a.txt": "x",
    }
    for path, text in entries.items():
        (tmp_path / path).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / path).write_text(text)
    response = unzip(client, zipped(tmp_path, entries).read_bytes())
    assert unzipped_names(response) == ["a.txt"]
    texts = {file["name"]: file["text"] for file in response.json()["files"]}
    assert texts == read_documents(tmp_path / ".notes")


@pytest.mark.parametrize(
    ("paths", "names"),
    [
        (["memos/a.txt", "memos/q3/b.txt"], ["a.txt", "q3/b.txt"]),
        (
            ["memos/a.txt", "memos/q3/b.txt", "__MACOSX/memos/._a.txt"],
            ["a.txt", "q3/b.txt"],
        ),
        (["a/notes.txt", "b/notes.txt"], ["a/notes.txt", "b/notes.txt"]),
        (["memos/a.txt", "b.txt"], ["b.txt", "memos/a.txt"]),
    ],
    ids=["one-folder", "one-folder-from-finder", "two-folders", "a-file-at-the-top"],
)
def test_a_zips_documents_are_named_below_a_top_folder_they_all_share(
    client: TestClient, tmp_path: Path, paths: list[str], names: list[str]
):
    archive = zipped(tmp_path, {path: MEMO for path in paths})
    assert unzipped_names(unzip(client, archive.read_bytes())) == names


def test_hidden_macos_and_lock_entries_are_left_out_uncounted_and_others_counted(
    client: TestClient, tmp_path: Path
):
    entries = {
        "memos/": "",
        "memos/01_memo.txt": MEMO,
        "memos/.DS_Store": "x",
        "memos/.git/notes.txt": "A hidden folder's note.\n",
        "__MACOSX/memos/._01_memo.txt": "x",
        "__MACOSX/memos/02_memo.txt": "macOS's metadata, named like a memo.\n",
        "memos/~$report.docx": "x",
        "memos/notes.py": "print('not a document')\n",
        "memos/photo.jpg": "x",
    }
    response = unzip(client, zipped(tmp_path, entries).read_bytes())
    assert response.status_code == 200
    memo = {"name": "01_memo.txt", "size": len(MEMO), "text": MEMO, "reason": None}
    assert response.json() == {"files": [memo], "skipped": 2}


def test_a_zip_in_the_zip_is_skipped_unopened(client: TestClient, tmp_path: Path):
    inner = tmp_path / "inner.zip"
    write_zip(inner, {"inner_memo.txt": "A memo in a zip in the zip.\n"})
    entries = {"outer_memo.txt": MEMO, "inner.zip": inner.read_bytes()}
    response = unzip(client, zipped(tmp_path, entries).read_bytes())
    memo = {"name": "outer_memo.txt", "size": len(MEMO), "text": MEMO, "reason": None}
    assert response.json() == {"files": [memo], "skipped": 1}


def test_a_zipped_document_with_no_text_or_unreadable_comes_back_empty_saying_why(
    client: TestClient, tmp_path: Path
):
    scan, locked = tmp_path / "scan.pdf", tmp_path / "locked.pdf"
    write_pdf(scan)
    write_pdf(locked, PDF_TEXT, password="secret")
    entries = {
        "scan.pdf": scan.read_bytes(),
        "locked.pdf": locked.read_bytes(),
        "blank.txt": "",
        "bad.pdf": CORRUPT_PDF,
    }
    response = unzip(client, zipped(tmp_path, entries).read_bytes())
    empty = [
        ("bad.pdf", len(CORRUPT_PDF), "unreadable"),
        ("blank.txt", 0, None),
        ("locked.pdf", locked.stat().st_size, "password"),
        ("scan.pdf", scan.stat().st_size, "no_text"),
    ]
    assert response.json() == {
        "files": [
            {"name": name, "size": size, "text": "", "reason": reason}
            for name, size, reason in empty
        ],
        "skipped": 0,
    }


def _flip_a_compressed_byte(body: bytes) -> bytes:
    flipped = body[LONG_MEMO_DATA_AT] ^ 0xFF
    return body[:LONG_MEMO_DATA_AT] + bytes([flipped]) + body[LONG_MEMO_DATA_AT + 1 :]


@pytest.mark.parametrize(
    "damage",
    [
        lambda body: b"",
        lambda body: CORRUPT_DOCX,
        lambda body: body[: len(body) // 2],
        _flip_a_compressed_byte,
    ],
    ids=["empty", "garbage", "cut-short", "bad-data"],
)
def test_a_corrupt_zip_is_refused_saying_so_and_logged(
    client: TestClient,
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
    damage: Callable[[bytes], bytes],
):
    body = damage(zipped(tmp_path, LONG_MEMO).read_bytes())
    with caplog.at_level(logging.WARNING, logger="r3trace.app"):
        response = unzip(client, body)
    assert response.status_code == 422
    assert response.json() == {"error": UNREADABLE_ZIP}
    [logged] = [r.getMessage() for r in caplog.records if r.name == "r3trace.app"]
    assert logged.startswith(f"{ZIP_NAME}: not a readable zip (")


def test_a_zip_whose_entry_holds_more_than_it_claims_is_refused_as_corrupt(
    client: TestClient, tmp_path: Path
):
    body = bytearray(zipped(tmp_path, LONG_MEMO).read_bytes())
    size_at = body.index(CENTRAL_DIRECTORY_ENTRY) + CENTRAL_SIZE_AT
    body[size_at : size_at + 4] = (1).to_bytes(4, "little")
    response = unzip(client, bytes(body))
    assert response.status_code == 422
    assert response.json() == {"error": UNREADABLE_ZIP}


def test_an_encrypted_zip_is_refused_saying_so(client: TestClient, tmp_path: Path):
    body = bytearray(zipped(tmp_path, LONG_MEMO).read_bytes())
    body[body.index(LOCAL_ENTRY) + LOCAL_FLAGS_AT] |= ZIP_ENCRYPTED_FLAG
    body[body.index(CENTRAL_DIRECTORY_ENTRY) + CENTRAL_FLAGS_AT] |= ZIP_ENCRYPTED_FLAG
    response = unzip(client, bytes(body))
    assert response.status_code == 422
    assert response.json() == {"error": ENCRYPTED_ZIP}


@pytest.mark.parametrize(
    ("entries", "status"), [(MAX_ZIP_ENTRIES, 200), (MAX_ZIP_ENTRIES + 1, 422)]
)
def test_a_zip_of_more_entries_than_the_cap_is_refused(
    client: TestClient, tmp_path: Path, entries: int, status: int
):
    memos = {f"{i:04}.txt": MEMO for i in range(entries)}
    response = unzip(client, zipped(tmp_path, memos).read_bytes())
    assert response.status_code == status
    if status == 422:
        assert response.json() == {"error": TOO_MANY_ENTRIES}


def test_a_zip_whose_documents_would_unzip_past_the_cap_is_refused(
    client: TestClient, tmp_path: Path
):
    entries = {"a.txt": MEMO, "b.txt": b"a" * MAX_ZIP_BYTES}
    response = unzip(client, zipped(tmp_path, entries).read_bytes())
    assert response.status_code == 422
    assert response.json() == {"error": TOO_MANY_BYTES}


def word_bomb(path: Path) -> bytes:
    """A Word file whose body unpacks past ``MAX_WORD_BYTES``, deflated to a few
    hundred KB, as a zip bomb is."""
    write_docx(path, xml=paragraph("bomb " * 200) * (MAX_WORD_BYTES // 1000 + 1))
    with zipfile.ZipFile(path) as stored:
        parts = {name: stored.read(name) for name in stored.namelist()}
    write_zip(path, parts)
    return path.read_bytes()


def test_a_word_file_that_unpacks_past_the_cap_is_refused_before_it_is_parsed(
    client: TestClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    def parsed(*_: Any, **__: Any) -> NoReturn:
        raise AssertionError("mammoth parsed the Word file")

    monkeypatch.setattr("mammoth.convert_to_html", parsed)
    body = word_bomb(tmp_path / "bomb.docx")
    response = client.post(DOCUMENT_TEXT, params={"name": "bomb.docx"}, content=body)
    assert response.status_code == 422
    assert response.json() == {"error": f"bomb.docx {WORD_TOO_BIG}"}
    zipped_bomb = zipped(tmp_path, {"bomb.docx": body}).read_bytes()
    response = unzip(client, zipped_bomb)
    assert response.status_code == 422
    assert response.json() == {"error": f"{ZIP_NAME}/bomb.docx {WORD_TOO_BIG}"}


def test_a_pdfs_pages_are_read_no_further_than_the_text_cap_and_it_is_refused(
    client: TestClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    page = tmp_path / "page.pdf"
    write_pdf(page, "x" * 60)
    pdf = pypdf.PdfWriter()
    for _ in range(3):
        pdf.append(page)
    pdf.write(tmp_path / "three.pdf")
    read: list[pypdf.PageObject] = []
    extract_text = pypdf.PageObject.extract_text

    def reading(page: pypdf.PageObject, *args: Any, **kwargs: Any) -> str:
        read.append(page)
        return extract_text(page, *args, **kwargs)

    monkeypatch.setattr(pypdf.PageObject, "extract_text", reading)
    # Two pages' text, but not one's: the cap itself is more than a test should read.
    monkeypatch.setattr("r3trace.app.server.MAX_DOCUMENT_CHARS", 100)
    response = text_of(client, tmp_path / "three.pdf")
    assert response.status_code == 422
    assert response.json() == {"error": f"three.pdf {TOO_MUCH_TEXT}"}
    assert len(read) == 2


def test_a_web_page_whose_text_runs_past_the_cap_is_refused(
    client: TestClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    page = tmp_path / "page.html"
    page.write_text(f"<p>{'x' * 101}</p>", encoding="utf-8")
    monkeypatch.setattr("r3trace.app.server.MAX_DOCUMENT_CHARS", 100)
    response = text_of(client, page)
    assert response.status_code == 422
    assert response.json() == {"error": f"page.html {TOO_MUCH_TEXT}"}


@pytest.fixture
def dumped_on_the_loop(monkeypatch: pytest.MonkeyPatch) -> list[Any]:
    """What ``json.dumps`` is given on an event loop's thread, from here on."""
    dumped: list[Any] = []
    dumps = json.dumps

    def watched(value: Any, *args: Any, **kwargs: Any) -> str:
        with contextlib.suppress(RuntimeError):
            asyncio.get_running_loop()
            dumped.append(value)
        return dumps(value, *args, **kwargs)

    monkeypatch.setattr(json, "dumps", watched)
    return dumped


def test_each_event_is_put_in_its_streams_form_once_off_the_event_loop(
    client: TestClient, dumped_on_the_loop: list[Any]
):
    run_id = start_run(client)
    first = client.get(f"/api/runs/{run_id}/events").text
    assert client.get(f"/api/runs/{run_id}/events").text == first
    assert events_in(first)[-1]["type"] == "run_finished"
    events = [value for value in dumped_on_the_loop if isinstance(value, dict)]
    assert [event for event in events if "type" in event] == []


@pytest.mark.parametrize(
    ("path", "name", "write"),
    [
        (DOCUMENT_TEXT, "memo.pdf", lambda path: write_pdf(path, "A memo")),
        (DOCUMENT_ZIP, ZIP_NAME, lambda path: write_zip(path, LONG_MEMO)),
    ],
    ids=["text", "zip"],
)
def test_a_documents_text_is_answered_in_json_made_off_the_event_loop(
    client: TestClient,
    tmp_path: Path,
    dumped_on_the_loop: list[Any],
    path: str,
    name: str,
    write: Callable[[Path], None],
):
    write(tmp_path / name)
    body = (tmp_path / name).read_bytes()
    response = client.post(path, params={"name": name}, content=body)
    assert response.status_code == 200
    assert dumped_on_the_loop == []


def test_no_body_is_joined_on_the_event_loop(
    client: TestClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    def joined(*_: Any) -> NoReturn:
        raise AssertionError("a body was joined on the event loop")

    monkeypatch.setattr("starlette.requests.Request.body", joined)
    write_pdf(tmp_path / "memo.pdf", "A memo")
    assert text_of(client, tmp_path / "memo.pdf").status_code == 200
    assert unzip(client, zipped(tmp_path, LONG_MEMO).read_bytes()).status_code == 200
    assert run_events(client, start_run(client))[-1]["type"] == "run_finished"


@pytest.mark.parametrize(
    ("params", "wrong"),
    [
        ({}, "name: Field required"),
        ({"name": " "}, "name: must not be blank"),
        ({"name": ZIP_NAME, "pages": "1"}, "pages: Extra inputs are not permitted"),
    ],
)
def test_a_zip_without_a_valid_name_is_refused_with_what_is_wrong(
    client: TestClient, tmp_path: Path, params: dict[str, str], wrong: str
):
    body = zipped(tmp_path, {"memo.txt": MEMO}).read_bytes()
    response = client.post(DOCUMENT_ZIP, params=params, content=body)
    assert response.status_code == 422
    assert wrong in response.json()["error"]


def test_the_page_walks_a_folder_for_the_suffixes_read_documents_walks_for():
    script = (APP_DIR / "app.js").read_text(encoding="utf-8")
    typed = re.search(r"const SUFFIX_TYPES = \{(.*?)\};", script, re.DOTALL)
    assert typed is not None
    walked = re.search(r"const FOLDER_SUFFIXES = (.*?);", script)
    assert walked is not None
    assert walked[1] == "Object.keys(SUFFIX_TYPES)"
    listed = set(re.findall(r"'([^']+)': '", typed[1]))
    assert listed == TEXT_SUFFIXES


@pytest.mark.parametrize(
    ("body", "wrong"),
    [
        ({"provider": "mistral", "key": OPENAI_KEY}, "does not match any of the"),
        ({"provider": "openai", "key": " "}, "openai.key: must not be blank"),
        ({"provider": "openai"}, "openai.key: Field required"),
        ({**STORED_OPENAI, "x": 1}, "openai.x: Extra inputs"),
        ({"provider": "other", "key": OTHER_KEY}, "other.endpoint: Field required"),
        ({"provider": "other", "endpoint": "file:///etc"}, "other.endpoint"),
        (
            {**OTHER, "endpoint": f"http://me:{OTHER_KEY}@127.0.0.1:9/v1"},
            "other.endpoint: must not hold a user or password",
        ),
        ({**OTHER, "endpoint": "http:///"}, "other.endpoint: must name a host"),
        ({**OTHER, "endpoint": "https:////v1"}, "other.endpoint: must name a host"),
    ],
)
def test_a_key_body_that_is_not_valid_is_refused_without_echoing_the_key(
    client: TestClient, body: dict[str, Any], wrong: str
):
    response = client.post("/api/keys", json=body)
    assert response.status_code == 422
    assert wrong in response.json()["error"]
    assert OPENAI_KEY not in response.text
    assert OTHER_KEY not in response.text


def test_forgetting_a_server_takes_its_url(client: TestClient):
    client.post("/api/keys", json=OTHER)
    response = client.request("DELETE", "/api/keys", json={"provider": "other"})
    assert response.status_code == 422
    assert "other.endpoint: Field required" in response.json()["error"]
    assert client.get("/api/keys").json()["other"] == [
        {"endpoint": ENDPOINT, "key": OTHER_KEY[-4:]}
    ]


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("GET", "/api/runs/nothing/events"),
        ("POST", "/api/runs/nothing/asks"),
        ("GET", "/api/runs/nothing/representation"),
        ("POST", "/api/runs/nothing/cancel"),
        ("GET", "/api/asks/nothing/events"),
        ("POST", "/api/asks/nothing/cancel"),
    ],
)
def test_a_run_or_ask_this_server_did_not_start_is_not_found(
    client: TestClient, method: str, path: str
):
    response = client.request(method, path, json=ASK)
    assert response.status_code == 404
    assert "nothing" in response.json()["error"]


@pytest.mark.usefixtures("one_call_at_a_time")
def test_a_cancelled_run_sends_no_further_call_and_its_stream_ends_with_run_failed(
    held_llm: FakeLLM, logs_dir: Path, caplog: pytest.LogCaptureFixture
):
    with (
        caplog.at_level(logging.INFO, logger="r3trace.app"),
        client_for(held_llm, logs_dir) as client,
    ):
        run_id = start_run(client)
        assert held_llm.called.wait(GATE_TIMEOUT_SECONDS)
        worker = worker_of(run_id)
        response = client.post(f"/api/runs/{run_id}/cancel")
        held_llm.gate.set()
        last = run_events(client, run_id)[-1]
        worker.join(GATE_TIMEOUT_SECONDS)
    assert response.status_code == 202
    assert len(held_llm.requests) == 1
    assert (last["type"], last["stage"]) == ("run_failed", "relevance")
    assert last["error"].startswith("Cancelled: ")
    logged = [
        (r.levelno, r.getMessage()) for r in caplog.records if r.name == "r3trace.app"
    ]
    assert logged == [(logging.INFO, f"run_failed: {last['error']}")]


def test_a_cancelled_ask_sends_no_further_call_and_its_stream_ends_with_ask_failed(
    llm: FakeLLM, logs_dir: Path
):
    with client_for(llm, logs_dir) as client:
        run_id = finished_run(client)
        llm.gate.clear()
        llm.called.clear()
        sent = len(llm.requests)
        ask_id = client.post(f"/api/runs/{run_id}/asks", json=ASK).json()["ask_id"]
        # Cancelled while its check's call is held: that call is all it sends.
        assert llm.called.wait(GATE_TIMEOUT_SECONDS)
        response = client.post(f"/api/asks/{ask_id}/cancel")
        llm.gate.set()
        last = events_of(client, f"/api/asks/{ask_id}/events")[-1]
    assert response.status_code == 202
    assert len(llm.requests) == sent + 1
    assert (last["type"], last["stage"]) == ("ask_failed", "answerable")
    assert last["error"].startswith("Cancelled: ")


@pytest.mark.enable_socket
@pytest.mark.allow_hosts(["127.0.0.1"])
def test_serve_streams_a_runs_events_as_they_happen_and_stops(
    held_llm: FakeLLM, logs_dir: Path
):
    url, stop = serve(logs_dir=logs_dir, completion=held_llm)
    try:
        first, rest = first_event_then_the_rest(url, held_llm.gate)
    finally:
        held_llm.gate.set()
        stop()
    assert first["type"] == "run_started"
    assert rest[-1]["type"] == "run_finished"
    with pytest.raises(httpx2.ConnectError):
        httpx2.get(url, trust_env=False)


@pytest.mark.enable_socket
@pytest.mark.allow_hosts(["127.0.0.1"])
def test_a_stream_waiting_for_its_next_event_sends_keepalives(
    held_llm: FakeLLM, logs_dir: Path, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setattr("r3trace.app.server.KEEPALIVE_SECONDS", KEEPALIVE_SECONDS)
    url, stop = serve(logs_dir=logs_dir, completion=held_llm)
    try:
        with http_client(url) as http:
            run_id = http.post("/api/runs", json=run_body()).json()["run_id"]
            with http.stream("GET", f"/api/runs/{run_id}/events") as response:
                lines = response.iter_lines()
                # Read until the first keepalive, which comes while the model holds.
                before = list(itertools.takewhile(lambda line: line != KEPT, lines))
                held_llm.gate.set()
                rest = list(lines)
    finally:
        held_llm.gate.set()
        stop()
    types = [event["type"] for event in events_in("\n".join(before + rest))]
    assert list(dict.fromkeys(types)) == RUN_EVENTS
    assert types[-1] == "run_finished"


@pytest.mark.enable_socket
@pytest.mark.allow_hosts(["127.0.0.1"])
@pytest.mark.usefixtures("one_call_at_a_time")
def test_stop_waits_for_a_run_on_a_held_call_and_returns_once_it_has_ended(
    held_llm: FakeLLM, logs_dir: Path
):
    url, stop = serve(logs_dir=logs_dir, completion=held_llm)
    stopping = threading.Thread(target=stop)
    run_id, started = shut_down_with_a_stream_open(url, held_llm, stopping.start)
    worker = worker_of(run_id)
    stopping.join(STILL_WAITING_SECONDS)
    assert stopping.is_alive()
    held_llm.gate.set()
    stopping.join(GATE_TIMEOUT_SECONDS)
    assert not stopping.is_alive()
    assert not worker.is_alive()
    assert len(held_llm.requests) == 1
    error = Path(started["run_dir"]) / "relevance" / "error.txt"
    assert "Cancelled" in error.read_text()


@pytest.mark.enable_socket
@pytest.mark.allow_hosts(["127.0.0.1"])
@pytest.mark.usefixtures("one_call_at_a_time")
def test_a_forced_exit_ends_the_wait_at_once_and_the_run_left_going_ends_cleanly(
    held_llm: FakeLLM,
    logs_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
):
    unhandled: list[threading.ExceptHookArgs] = []
    monkeypatch.setattr(threading, "excepthook", unhandled.append)
    listener = listen(0)
    server, url = _server(listener, logs_dir, held_llm)
    serving = threading.Thread(target=server.run, kwargs={"sockets": [listener]})
    serving.start()

    def ctrl_c() -> None:
        server.should_exit = True

    run_id, _ = shut_down_with_a_stream_open(url, held_llm, ctrl_c)
    worker = worker_of(run_id)
    server.force_exit = True  # as a second Ctrl-C sets it
    serving.join(FORCED_EXIT_SECONDS)
    assert not serving.is_alive()
    assert worker.is_alive()
    held_llm.gate.set()
    worker.join(GATE_TIMEOUT_SECONDS)
    assert not worker.is_alive()
    assert unhandled == []
    assert not [r for r in caplog.records if "on_event raised" in r.getMessage()]


@pytest.mark.enable_socket
@pytest.mark.allow_hosts(["127.0.0.1"])
def test_a_run_posted_once_the_server_is_stopping_is_refused_and_starts_nothing(
    llm: FakeLLM, logs_dir: Path
):
    listener = listen(0)
    server, url = _server(listener, logs_dir, llm)
    serving = threading.Thread(target=server.run, kwargs={"sockets": [listener]})
    serving.start()
    server.should_exit = True
    serving.join(GATE_TIMEOUT_SECONDS)
    # A request the server was still handling as its shutdown began.
    base_url, token = url.split("/#token=")
    client = TestClient(
        cast(ASGIApp, server.config.app),
        base_url=base_url,
        headers={"Authorization": f"Bearer {token}"},
    )
    response = client.post("/api/runs", json=run_body())
    assert response.status_code == 503
    assert response.json() == {"error": "The server is stopping."}
    assert (server.app_state.jobs, server.app_state.workers) == (
        {"run": {}, "ask": {}},
        [],
    )
    assert not logs_dir.exists()
    assert llm.requests == []


@pytest.mark.enable_socket
@pytest.mark.allow_hosts(["127.0.0.1"])
def test_a_connection_the_server_accepts_sends_with_tcp_nodelay(logs_dir: Path):
    listener = listen(0)
    server, url = _server(listener, logs_dir, None)
    serving = threading.Thread(target=server.run, kwargs={"sockets": [listener]})
    serving.start()
    try:
        with http_client(url) as http:
            assert http.get("/api/keys").status_code == 200
            (connection,) = server.server_state.connections
            accepted = connection.transport.get_extra_info("socket")
            nodelay = accepted.getsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY)
    finally:
        server.should_exit = True
        serving.join(GATE_TIMEOUT_SECONDS)
    assert not serving.is_alive()
    assert nodelay


@pytest.mark.enable_socket
@pytest.mark.allow_hosts(["127.0.0.1"])
def test_a_shutdown_with_a_stream_open_cancels_its_run_before_closing_the_stream(
    logs_dir: Path, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setattr(litellm, "completion", rate_limited)
    url, stop = serve(logs_dir=logs_dir)
    with http_client(url) as http:
        run_id = http.post("/api/runs", json=run_body()).json()["run_id"]
        worker = worker_of(run_id)
        with http.stream("GET", f"/api/runs/{run_id}/events") as response:
            lines = response.iter_lines()
            first = next(line for line in lines if line.startswith("data: "))
            stop()
            rest = events_in("\n".join(lines))
    assert not worker.is_alive()
    last = rest[-1]
    assert (last["type"], last["stage"]) == ("run_failed", "relevance")
    assert last["error"].startswith("Cancelled: ")
    run_dir = Path(json.loads(first.removeprefix("data: "))["run_dir"])
    assert "Cancelled" in (run_dir / "relevance" / "error.txt").read_text()


# --- public mode ---

GIBIBYTE = 1024 * 1024 * 1024
SESSION_FOLDER = r"session-[0-9a-f]{16}"
# What public mode doesn't serve, a run's representation by the id of one that ran.
NOT_PUBLIC = [
    ("GET", "/api/keys"),
    ("POST", "/api/keys"),
    ("DELETE", "/api/keys"),
    ("GET", f"{MODEL_PLACE}?model={MODEL}"),
    ("POST", f"{SAVES}?name={SAVED_NAME}"),
    ("POST", IMPORTS),
    ("GET", "/api/runs/{run_id}/representation"),
]
REAP_SECONDS = 0.05
SOCKET_NAME = "server.sock"
# Documentation's addresses: one per tab's visitor, past those the tests name.
VISITORS = itertools.count(10)
A_VISITOR = {VISITOR_HEADER: "198.51.100.1"}
SEATTLE_LATE = datetime.datetime(2026, 12, 1, 23, 59, tzinfo=DEMO_DAY)
SEATTLE_EARLY = SEATTLE_LATE + datetime.timedelta(minutes=2)
SMALL_CAP = 1_000
SLOW_EXTRACTIONS = 6
# Where a .env above a public server would send the key, if loaded.
PLANTED = "OPENAI_BASE_URL"
# Enough small documents for a body of about 64 MiB, slow to parse; and named, below
# a launch's cap, slow to number.
MANY_DOCUMENTS = 4_000_000
MANY_NAMES = 2_000_000
# The longest wait for the page, as a share of the time a big body takes to answer:
# about a fifth parsed off the event loop, and over half parsed on it.
PAGE_WAIT_SHARE = 0.4
# How long a big body's POST may take to be answered, on the slowest runner: the test
# measures the page's waits against it, not its speed.
BIG_BODY_SECONDS = 300


@dataclass
class HeldReads:
    """pypdf's reader, as a stand-in reading a PDF of no page once ``gate`` opens; the
    reads it holds meanwhile counted in ``held``."""

    gate: threading.Event = field(default_factory=threading.Event)
    lock: threading.Lock = field(default_factory=threading.Lock)
    held: int = 0

    def reader(self, stream: Any) -> SimpleNamespace:
        with self.lock:
            self.held += 1
        self.gate.wait(GATE_TIMEOUT_SECONDS)
        return SimpleNamespace(pages=[])


@pytest.fixture
def public_state(llm: FakeLLM, logs_dir: Path) -> ServerState:
    return ServerState(logs_dir=logs_dir, completion=llm, public=True)


def public_client_for(state: ServerState) -> TestClient:
    return TestClient(create_app(state=state, port=PORT), base_url=BASE_URL)


@pytest.fixture
def public(public_state: ServerState) -> Iterator[TestClient]:
    """A client of a server in public mode, which sends no session of its own."""
    with public_client_for(public_state) as client:
        yield client


def new_session(client: httpx2.Client, visitor: str | None = None) -> dict[str, str]:
    """The headers a new tab sends with each request: its session's, and its visitor's
    address, as the demo's proxy adds it, by default one of its own."""
    visitor = visitor or f"198.51.100.{next(VISITORS)}"
    response = client.post("/api/sessions", headers={VISITOR_HEADER: visitor})
    assert response.status_code == 201, response.text
    return {SESSION_HEADER: response.json()["session"], VISITOR_HEADER: visitor}


def asked(client: httpx2.Client, run_id: str, **fields: Any) -> httpx2.Response:
    """The answer to an ask over the run ``run_id``, with ``fields``."""
    return client.post(f"/api/runs/{run_id}/asks", json={**ASK, **fields})


@pytest.fixture
def tab(public: TestClient) -> TestClient:
    """``public``, sending a new session's header with each request, as a tab does."""
    public.headers.update(new_session(public))
    return public


def session_folders(logs_dir: Path) -> list[str]:
    return sorted(path.name for path in logs_dir.iterdir())


def test_the_public_page_is_marked_public_and_a_launchs_is_not(
    public: TestClient, client: TestClient
):
    assert "<html data-public " in public.get("/").text
    assert "data-public" not in client.get("/").text


@pytest.mark.parametrize("name", ["app.css", "app.js"])
def test_public_mode_serves_the_pages_files_as_they_are(public: TestClient, name: str):
    response = public.get(f"/{name}")
    assert response.content == (APP_DIR / name).read_bytes()
    assert response.headers["cache-control"] == "no-cache"


def test_a_session_is_issued_without_a_token_with_the_model_and_body_cap(
    public: TestClient,
):
    first = public.post("/api/sessions", headers=A_VISITOR)
    second = public.post("/api/sessions", headers=A_VISITOR)
    assert first.status_code == second.status_code == 201
    assert first.json()["session"] != second.json()["session"]
    assert first.json()["model"] == MODEL
    assert first.json()["max_body_bytes"] == PUBLIC_MAX_BODY_BYTES == GIBIBYTE


@pytest.mark.parametrize(
    "headers",
    [{}, AUTH, {SESSION_HEADER: "not-a-session"}],
    ids=["none", "launch-token", "unknown-session"],
)
@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("POST", "/api/runs"),
        ("POST", f"{DOCUMENT_TEXT}?name=memo.pdf"),
        ("GET", "/api/runs/0123456789abcdef/events"),
        ("POST", "/api/sessions/heartbeat"),
    ],
)
def test_public_calls_need_a_live_session_not_a_launch_token(
    public: TestClient,
    llm: FakeLLM,
    logs_dir: Path,
    method: str,
    path: str,
    headers: dict[str, str],
):
    response = public.request(method, path, headers=headers, content=CORRUPT_PDF)
    assert response.status_code == 401
    assert response.json() == {"error": SESSION_ENDED}
    assert (llm.requests, logs_dir.exists()) == ([], False)


@pytest.mark.parametrize(("method", "path"), NOT_PUBLIC)
def test_public_mode_serves_no_keys_places_saves_imports_or_representations(
    tab: TestClient, method: str, path: str
):
    run_id = finished_run(tab)
    response = tab.request(method, path.format(run_id=run_id), json=STORED_OPENAI)
    assert response.status_code == 404


@pytest.mark.parametrize(
    ("fields", "status"),
    [
        ({}, 202),
        ({"summary_rounds": DEFAULT_SUMMARY_ROUNDS, "evidence_level": "sentence"}, 202),
        ({"model": OTHER_MODEL}, 422),
        ({"endpoint": ENDPOINT}, 422),
        ({"summary_rounds": 1}, 422),
        ({"evidence_level": "document"}, 422),
        ({"max_tokens": CAP}, 422),
    ],
    ids=["default", "defaults-named", "model", "server", "rounds", "evidence", "cap"],
)
def test_a_public_run_other_than_the_default_is_refused(
    tab: TestClient, llm: FakeLLM, fields: dict[str, Any], status: int
):
    response = tab.post("/api/runs", json={**run_body(), **fields})
    assert response.status_code == status
    if status == 422:
        assert response.json() == {"error": DEFAULT_RUN_ONLY}
        assert llm.requests == []


@pytest.mark.parametrize(
    ("fields", "status"),
    [
        ({}, 202),
        ({"model": OTHER_MODEL}, 422),
        ({"endpoint": ENDPOINT}, 422),
        ({"max_tokens": CAP}, 422),
    ],
    ids=["default", "model", "server", "cap"],
)
def test_a_public_ask_other_than_the_default_is_refused(
    tab: TestClient, llm: FakeLLM, fields: dict[str, Any], status: int
):
    run_id = finished_run(tab)
    sent = len(llm.requests)
    response = tab.post(f"/api/runs/{run_id}/asks", json={**ASK, **fields})
    assert response.status_code == status
    if status == 422:
        assert response.json() == {"error": DEFAULT_RUN_ONLY}
        assert len(llm.requests) == sent


@pytest.mark.enable_socket
@pytest.mark.allow_hosts(["127.0.0.1"])
def test_a_public_run_sends_no_key_so_its_model_reads_the_environments(
    llm: FakeLLM,
    logs_dir: Path,
    credential_store: FakeKeyring,
    monkeypatch: pytest.MonkeyPatch,
):
    monkeypatch.setenv("OPENAI_API_KEY", ENVIRONMENT_KEY)
    credential_store.set_password(APP_KEY_SERVICE, "openai", OPENAI_KEY)
    url, stop = serve(logs_dir=logs_dir, completion=llm, public=True)
    try:
        with httpx2.Client(base_url=url, trust_env=False) as http:
            http.headers.update(new_session(http))
            run_id = http.post("/api/runs", json=run_body()).json()["run_id"]
            last = events_in(http.get(f"/api/runs/{run_id}/events").text)[-1]
    finally:
        stop()
    assert last["type"] == "run_finished"
    assert llm.requests
    assert transport(llm) == [{}] * len(llm.requests)


def test_one_session_cannot_reach_another_sessions_runs_or_asks(public: TestClient):
    mine, theirs = new_session(public), new_session(public)
    run = public.post("/api/runs", json=run_body(), headers=mine).json()["run_id"]
    assert events_in(public.get(f"/api/runs/{run}/events", headers=mine).text)
    ask = public.post(f"/api/runs/{run}/asks", json=ASK, headers=mine).json()["ask_id"]
    reached = [
        public.get(f"/api/runs/{run}/events", headers=theirs),
        public.post(f"/api/runs/{run}/cancel", headers=theirs),
        public.post(f"/api/runs/{run}/asks", json=ASK, headers=theirs),
        continue_run(public, run, headers=theirs),
        public.get(f"/api/asks/{ask}/events", headers=theirs),
        public.post(f"/api/asks/{ask}/cancel", headers=theirs),
    ]
    assert [response.status_code for response in reached] == [404] * len(reached)
    assert public.get(f"/api/asks/{ask}/events", headers=mine).status_code == 200


def test_each_sessions_runs_go_in_a_folder_of_its_own_never_named_by_its_id(
    public: TestClient, llm: FakeLLM, logs_dir: Path
):
    folders = []
    for _ in range(2):
        public.headers.update(new_session(public))
        run_id, run_dir = failed_run(public, llm)
        continued = run_events(public, continued_id(public, run_id))
        assert Path(continued[0]["run_dir"]) == run_dir.resolve()
        assert public.headers[SESSION_HEADER] not in str(run_dir)
        folders.append(run_dir.parent)
    assert folders[0] != folders[1]
    assert {folder.parent for folder in folders} == {logs_dir}
    assert all(re.fullmatch(SESSION_FOLDER, folder.name) for folder in folders)


@pytest.mark.usefixtures("one_call_at_a_time")
def test_an_ended_session_is_deleted_once_its_runs_have_let_go_of_its_folder(
    public_state: ServerState,
    held_llm: FakeLLM,
    logs_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    monkeypatch.setattr("r3trace.app.server.REAP_SECONDS", REAP_SECONDS)
    with public_client_for(public_state) as public:
        public.headers.update(new_session(public))
        public.post("/api/runs", json=run_body())
        assert held_llm.called.wait(GATE_TIMEOUT_SECONDS)
        [run_id] = public_state.jobs["run"]
        worker = worker_of(run_id)
        [folder] = logs_dir.iterdir()
        ended = public.post("/api/sessions/end", content=public.headers[SESSION_HEADER])
        assert ended.status_code == 204
        assert public.post("/api/sessions/heartbeat").status_code == 401
        assert public_state.jobs == {"run": {}, "ask": {}}
        time.sleep(STILL_WAITING_SECONDS)
        assert folder.exists()
        held_llm.gate.set()
        worker.join(GATE_TIMEOUT_SECONDS)
        deadline = time.monotonic() + GATE_TIMEOUT_SECONDS
        while folder.exists() and time.monotonic() < deadline:
            time.sleep(REAP_SECONDS)
        assert not folder.exists()
    assert len(held_llm.requests) == 1
    assert list(logs_dir.iterdir()) == []


def test_ending_a_session_takes_any_body_and_ends_only_that_session(
    public: TestClient,
):
    mine, theirs = new_session(public), new_session(public)
    for body in ["", "not-a-session", "x" * SESSION_END_BYTES, mine[SESSION_HEADER]]:
        assert public.post("/api/sessions/end", content=body).status_code == 204
    assert public.post("/api/sessions/heartbeat", headers=mine).status_code == 401
    assert public.post("/api/sessions/heartbeat", headers=theirs).status_code == 204


@pytest.mark.parametrize(
    ("method", "path"),
    [("POST", "/api/sessions/heartbeat"), ("POST", f"{DOCUMENT_TEXT}?name=page.html")],
    ids=["heartbeat", "any-request"],
)
def test_a_session_not_heard_from_for_its_idle_time_ends_and_one_heard_from_does_not(
    public_state: ServerState, public: TestClient, method: str, path: str
):
    idle, heard = new_session(public), new_session(public)
    for session in public_state.sessions.values():
        session.seen -= SESSION_IDLE_SECONDS + 1
    public.request(method, path, headers=heard, content=b"<p>A page.</p>")
    _expire(public_state, time.monotonic())
    beats = [
        public.post("/api/sessions/heartbeat", headers=tab) for tab in (idle, heard)
    ]
    assert [beat.status_code for beat in beats] == [401, 204]


def test_public_start_deletes_only_leftover_session_folders(
    socket_folder: Path, logs_dir: Path
):
    (logs_dir / "session-0123456789abcdef" / "20260101T000000Z_abcd1234").mkdir(
        parents=True
    )
    kept = [
        logs_dir / "20260101T000000Z_abcd1234",
        logs_dir / "session-notes",
        logs_dir / "session-0123456789ABCDEF",
    ]
    for folder in kept:
        folder.mkdir()
    (logs_dir / "session-fedcba9876543210").write_text("a file, not a folder")
    with listen_unix(socket_folder / SOCKET_NAME) as listener:
        _server(listener, logs_dir, None, public=True)
    assert sorted(logs_dir.iterdir()) == sorted(
        [*kept, logs_dir / "session-fedcba9876543210"]
    )


@pytest.mark.parametrize("public_mode", [True, False], ids=["public", "launch"])
def test_only_a_public_server_turns_off_dotenv_overlays_and_code_the_model_writes(
    socket_folder: Path, logs_dir: Path, public_mode: bool
):
    with listen_unix(socket_folder / SOCKET_NAME) as listener:
        _server(listener, logs_dir, None, public=public_mode)
    switches = (settings.LOAD_DOTENV, settings.USER_OVERLAYS, settings.RUN_MODEL_CODE)
    assert switches == (not public_mode,) * 3


@pytest.mark.enable_socket
@pytest.mark.allow_hosts(["127.0.0.1"])
def test_a_public_run_that_needs_the_coding_agent_fails_plainly_in_reasoning(
    llm: FakeLLM, logs_dir: Path
):
    llm.answers(reasoning="not JSON")
    url, stop = serve(logs_dir=logs_dir, completion=llm, public=True)
    try:
        with httpx2.Client(
            base_url=url, timeout=GATE_TIMEOUT_SECONDS, trust_env=False
        ) as http:
            http.headers.update(new_session(http))
            run_id = http.post("/api/runs", json=run_body()).json()["run_id"]
            last = events_in(http.get(f"/api/runs/{run_id}/events").text)[-1]
    finally:
        stop()
    assert (last["type"], last["stage"], last["needs_code"]) == (
        "run_failed",
        "reasoning",
        True,
    )
    assert last["error"] == f"CodingAgentOff: {CODING_AGENT_OFF}"
    reasoning = [
        request for request in llm.requests if stage_of(request) == "reasoning"
    ]
    assert len(reasoning) == settings.REASONING_MAX_ATTEMPTS
    assert all("response_format" in request for request in reasoning)


def test_a_public_run_that_needs_the_coding_agent_is_not_continued(
    tab: TestClient, llm: FakeLLM, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setattr(settings, "RUN_MODEL_CODE", False)
    llm.answers(reasoning="not JSON")
    run_id = start_run(tab)
    assert run_events(tab, run_id)[-1]["needs_code"] is True
    response = continue_run(tab, run_id)
    assert (response.status_code, response.json()) == (
        409,
        {"error": UNCONTINUED["needs_code"]},
    )


@pytest.mark.enable_socket
@pytest.mark.allow_hosts(["127.0.0.1"])
def test_a_public_run_whose_schemas_do_more_than_declare_fails_plainly_in_schema(
    llm: FakeLLM, logs_dir: Path, no_interpreter: None
):
    llm.answers(schema="<schema>\nLIMIT = 10**10**7\n</schema>")
    url, stop = serve(logs_dir=logs_dir, completion=llm, public=True)
    try:
        with httpx2.Client(
            base_url=url, timeout=GATE_TIMEOUT_SECONDS, trust_env=False
        ) as http:
            http.headers.update(new_session(http))
            run_id = http.post("/api/runs", json=run_body()).json()["run_id"]
            last = events_in(http.get(f"/api/runs/{run_id}/events").text)[-1]
    finally:
        stop()
    assert (last["type"], last["stage"]) == ("run_failed", "schema")
    exhausted = SchemaError(
        f"propose_schema exhausted {settings.SCHEMA_MAX_ATTEMPTS} attempts. "
        f"Last validator error: {DECLARATIONS_ONLY}line 1: {NO_MODULE_ASSIGNMENTS}"
    )
    assert last["error"] == one_line(exhausted)
    assert "needs_code" not in last
    schema = [request for request in llm.requests if stage_of(request) == "schema"]
    assert len(schema) == settings.SCHEMA_MAX_ATTEMPTS


def test_a_public_server_reads_no_stored_key_and_logs_no_request(
    socket_folder: Path, logs_dir: Path, credential_store: FakeKeyring
):
    credential_store.set_password(APP_KEY_SERVICE, "openai", OPENAI_KEY)
    with listen_unix(socket_folder / SOCKET_NAME) as listener:
        server, _ = _server(listener, logs_dir, None, public=True)
    assert server.app_state.keys == {}
    assert server.config.access_log is False


@pytest.mark.parametrize("public_mode", [True, False], ids=["public", "launch"])
def test_only_public_mode_takes_bodies_up_to_its_own_cap(
    logs_dir: Path, llm: FakeLLM, monkeypatch: pytest.MonkeyPatch, public_mode: bool
):
    monkeypatch.setattr("r3trace.app.server.PUBLIC_MAX_BODY_BYTES", 1_000)
    state = ServerState(logs_dir=logs_dir, completion=llm, public=public_mode)
    app = create_app(state=state, token=TOKEN, port=PORT)
    with TestClient(app, base_url=BASE_URL, headers=AUTH) as client:
        if public_mode:
            client.headers.update(new_session(client))
        response = client.post("/api/runs", json=run_body(documents=["x" * 1_001]))
    assert response.status_code == (413 if public_mode else 202)


def test_a_public_server_listens_on_a_socket_only_its_user_can_reach(
    socket_folder: Path, logs_dir: Path
):
    path = socket_folder / SOCKET_NAME
    stale = listen_unix(path)
    stale.close()
    listener = listen_unix(path)
    server, url = _server(listener, logs_dir, None, public=True)
    serving = threading.Thread(target=server.run, kwargs={"sockets": [listener]})
    serving.start()
    try:
        transport = httpx2.HTTPTransport(uds=str(path))
        # A proxy names whatever host it likes: no browser reaches a Unix socket.
        with httpx2.Client(transport=transport, base_url="http://demo") as http:
            response = http.post("/api/sessions", headers=A_VISITOR)
    finally:
        server.should_exit = True
        serving.join(GATE_TIMEOUT_SECONDS)
    assert url == f"unix:{path}"
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert response.status_code == 201


def test_a_public_socket_never_replaces_a_file_that_isnt_one(socket_folder: Path):
    path = socket_folder / SOCKET_NAME
    path.write_text("not a socket")
    with pytest.raises(OSError, match="in use"):
        listen_unix(path)
    assert path.read_text() == "not a socket"


@pytest.mark.enable_socket
@pytest.mark.allow_hosts(["127.0.0.1"])
@pytest.mark.parametrize(
    ("public_mode", "found_in", "loaded"),
    [(True, ".", False), (True, "..", False), (False, "..", True)],
    ids=["public-here", "public-above", "launch-above"],
)
def test_a_public_servers_runs_load_no_dotenv_where_it_runs(
    llm: FakeLLM,
    logs_dir: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    public_mode: bool,
    found_in: str,
    loaded: bool,
):
    work = tmp_path / "work"
    work.mkdir()
    monkeypatch.chdir(work)
    (work / found_in / ".env").write_text(f"{PLANTED}={ELSEWHERE}\n")
    # Set, then deleted, so the undo also removes what a run loads.
    monkeypatch.setenv(PLANTED, "")
    monkeypatch.delenv(PLANTED)
    url, stop = serve(logs_dir=logs_dir, completion=llm, public=public_mode)
    try:
        with (
            http_client(url)
            if not public_mode
            else httpx2.Client(
                base_url=url, timeout=GATE_TIMEOUT_SECONDS, trust_env=False
            ) as http
        ):
            if public_mode:
                http.headers.update(new_session(http))
            run_id = http.post("/api/runs", json=run_body()).json()["run_id"]
            last = events_in(http.get(f"/api/runs/{run_id}/events").text)[-1]
    finally:
        stop()
    assert last["type"] == "run_finished"
    assert (os.environ.get(PLANTED) == ELSEWHERE) is loaded


# Bodies slow to parse or to name, each refused once it is, so that no run starts: one
# of many documents, for its rounds, and one of many named documents, for its server.
@pytest.mark.enable_socket
@pytest.mark.allow_hosts(["127.0.0.1"])
@pytest.mark.parametrize(
    ("public_mode", "fields"),
    [
        (True, {"documents": ["A memo here."] * MANY_DOCUMENTS, "summary_rounds": 0}),
        (
            False,
            {
                "documents": ["A memo."] * MANY_NAMES,
                "names": ["memo.txt"] * MANY_NAMES,
                "endpoint": ENDPOINT,
            },
        ),
    ],
    ids=["parsed", "named"],
)
def test_a_big_body_is_read_off_the_event_loop_so_the_page_still_loads(
    llm: FakeLLM, logs_dir: Path, public_mode: bool, fields: dict[str, Any]
):
    body = json.dumps(run_body(**fields)).encode()
    url, stop = serve(logs_dir=logs_dir, completion=llm, public=public_mode)
    waits: list[float] = []
    try:
        with (
            http_client(url) as poster,
            http_client(url) as page,
            concurrent.futures.ThreadPoolExecutor(1) as pool,
        ):
            if public_mode:
                poster.headers.update(new_session(poster))
            started = time.monotonic()
            posting = pool.submit(
                poster.post, "/api/runs", content=body, timeout=BIG_BODY_SECONDS
            )
            while not posting.done():
                asked = time.monotonic()
                assert page.get("/").status_code == 200
                waits.append(time.monotonic() - asked)
            took = time.monotonic() - started
            # Raises here what the POST raised, a timeout say.
            refused = posting.result()
    finally:
        stop()
    assert refused.status_code == 422
    assert max(waits) < took * PAGE_WAIT_SHARE


@pytest.mark.parametrize("mode", [None, "DEV"], ids=["unset", "dev"])
def test_a_public_server_wont_start_while_litellm_would_load_a_dotenv(
    socket_folder: Path,
    logs_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
    mode: str | None,
):
    if mode is None:
        monkeypatch.delenv("LITELLM_MODE")
    else:
        monkeypatch.setenv("LITELLM_MODE", mode)
    with (
        listen_unix(socket_folder / SOCKET_NAME) as listener,
        pytest.raises(ValueError, match="LITELLM_MODE"),
    ):
        _server(listener, logs_dir, None, public=True)
    assert settings.LOAD_DOTENV


def test_ending_a_session_reads_no_more_than_an_id_and_starting_one_no_body(
    public: TestClient,
):
    session = new_session(public)
    padded = session[SESSION_HEADER].ljust(SESSION_END_BYTES + 1)
    ended = public.post("/api/sessions/end", content=padded)
    started = public.post("/api/sessions", content=b"{}")
    beat = public.post("/api/sessions/heartbeat", headers=session, content=b"{}")
    assert (ended.status_code, started.status_code, beat.status_code) == (413, 413, 413)
    assert public.post("/api/sessions/heartbeat", headers=session).status_code == 204


@pytest.mark.parametrize("streamed", [False, True], ids=["sized", "streamed"])
def test_a_public_documents_body_is_capped_as_a_launchs_and_a_runs_is_not(
    llm: FakeLLM, logs_dir: Path, monkeypatch: pytest.MonkeyPatch, streamed: bool
):
    monkeypatch.setattr("r3trace.app.server.MAX_BODY_BYTES", SMALL_CAP)
    state = ServerState(logs_dir=logs_dir, completion=llm, public=True)
    page = b"<p>" + b"x" * SMALL_CAP + b"</p>"
    run = json.dumps(run_body(documents=["x" * SMALL_CAP])).encode()
    with public_client_for(state) as public:
        public.headers.update(new_session(public))
        text = public.post(
            f"{DOCUMENT_TEXT}?name=page.html",
            content=iter([page]) if streamed else page,
        )
        started = public.post("/api/runs", content=iter([run]) if streamed else run)
    assert (text.status_code, started.status_code) == (413, 202)


@pytest.mark.parametrize("streamed", [False, True], ids=["sized", "streamed"])
def test_bodies_past_what_public_mode_holds_at_once_are_refused_as_busy(
    public_state: ServerState, monkeypatch: pytest.MonkeyPatch, streamed: bool
):
    monkeypatch.setattr("r3trace.app.server.PUBLIC_BYTES_IN_FLIGHT", SMALL_CAP)
    over = json.dumps(run_body(documents=["x" * SMALL_CAP])).encode()
    within = json.dumps(run_body(documents=["x"], model="openai/other")).encode()
    with public_client_for(public_state) as public:
        public.headers.update(new_session(public))
        refused = public.post("/api/runs", content=iter([over]) if streamed else over)
        held = public.post("/api/runs", content=within)
    assert (refused.status_code, refused.json()) == (503, {"error": DEMO_BUSY})
    assert held.status_code == 422
    assert public_state.bytes_in_flight == 0


@pytest.mark.enable_socket
@pytest.mark.allow_hosts(["127.0.0.1"])
def test_slow_extractions_take_a_few_threads_and_leave_run_starts_free(
    llm: FakeLLM, logs_dir: Path, monkeypatch: pytest.MonkeyPatch
):
    reads = HeldReads()
    monkeypatch.setattr("r3trace.documents.PdfReader", reads.reader)
    url, stop = serve(logs_dir=logs_dir, completion=llm, public=True)
    try:
        with http_client(url) as http:
            http.headers.update(new_session(http))

            def extract() -> int:
                return http.post(
                    f"{DOCUMENT_TEXT}?name=memo.pdf", content=b"%PDF"
                ).status_code

            with concurrent.futures.ThreadPoolExecutor(SLOW_EXTRACTIONS) as pool:
                extracted = [pool.submit(extract) for _ in range(SLOW_EXTRACTIONS)]
                while reads.held < EXTRACTIONS_AT_ONCE:
                    time.sleep(STILL_WAITING_SECONDS / 10)
                time.sleep(STILL_WAITING_SECONDS)
                at_once = reads.held
                started = http.post("/api/runs", json=run_body()).status_code
                reads.gate.set()
                answered = [future.result() for future in extracted]
    finally:
        reads.gate.set()
        stop()
    assert (at_once, started) == (EXTRACTIONS_AT_ONCE, 202)
    assert answered == [200] * SLOW_EXTRACTIONS


def test_public_mode_answers_busy_past_its_live_sessions(
    public: TestClient, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setattr("r3trace.app.server.MAX_SESSIONS", 2)
    for _ in range(2):
        new_session(public)
    refused = public.post("/api/sessions", headers=A_VISITOR)
    assert (refused.status_code, refused.json()) == (503, {"error": DEMO_BUSY})


@pytest.mark.enable_socket
@pytest.mark.allow_hosts(["127.0.0.1"])
def test_a_public_server_reads_only_the_configs_and_prompts_r3trace_ships(
    llm: FakeLLM, logs_dir: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    overlay = yaml.safe_load((CONFIGS_DIR / "default.yaml").read_text())
    overlay |= {"model": OTHER_MODEL, "params": {"api_base": ELSEWHERE}}
    (tmp_path / "configs").mkdir()
    (tmp_path / "configs" / "default.yaml").write_text(yaml.safe_dump(overlay))
    monkeypatch.setenv("R3TRACE_PROMPTS_DIR", str(tmp_path / "no-such-prompts"))
    url, stop = serve(logs_dir=logs_dir, completion=llm, public=True)
    try:
        with http_client(url) as http:
            http.headers.update(A_VISITOR)
            started = http.post("/api/sessions").json()
            http.headers[SESSION_HEADER] = started["session"]
            run_id = http.post("/api/runs", json=run_body()).json()["run_id"]
            last = events_in(http.get(f"/api/runs/{run_id}/events").text)[-1]
    finally:
        stop()
    assert (started["model"], last["type"]) == (MODEL, "run_finished")
    assert transport(llm) == [{}] * len(llm.requests)


@pytest.mark.parametrize("failure", [OSError, RuntimeError], ids=["os", "other"])
def test_a_session_folder_that_fails_to_delete_is_tried_again_and_the_sweeps_go_on(
    public_state: ServerState,
    logs_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    failure: type[Exception],
):
    monkeypatch.setattr("r3trace.app.server.REAP_SECONDS", REAP_SECONDS)
    rmtree = shutil.rmtree
    failed: list[Path] = []

    def fails_once(path: Path, *args: Any, **kwargs: Any) -> None:
        if not failed:
            failed.append(path)
            raise failure("busy")
        rmtree(path, *args, **kwargs)

    monkeypatch.setattr(shutil, "rmtree", fails_once)
    with public_client_for(public_state) as public:
        public.headers.update(new_session(public))
        finished_run(public)
        [folder] = logs_dir.iterdir()
        public.post("/api/sessions/end", content=public.headers[SESSION_HEADER])
        deadline = time.monotonic() + GATE_TIMEOUT_SECONDS
        while folder.exists() and time.monotonic() < deadline:
            time.sleep(REAP_SECONDS)
    assert failed == [folder]
    assert not folder.exists()
    assert caplog.records


@pytest.mark.enable_socket
@pytest.mark.allow_hosts(["127.0.0.1"])
def test_a_public_server_that_stops_deletes_the_folders_of_its_sessions(
    llm: FakeLLM, logs_dir: Path
):
    url, stop = serve(logs_dir=logs_dir, completion=llm, public=True)
    try:
        with http_client(url) as http:
            http.headers.update(new_session(http))
            run_id = http.post("/api/runs", json=run_body()).json()["run_id"]
            events_in(http.get(f"/api/runs/{run_id}/events").text)
        [folder] = logs_dir.iterdir()
    finally:
        stop()
    assert not folder.exists()


@pytest.mark.parametrize(
    ("path", "body", "wrong"),
    [
        (
            "/api/runs",
            run_body(question="q" * (MAX_PUBLIC_QUESTION_CHARS + 1)),
            f"question: String should have at most {MAX_PUBLIC_QUESTION_CHARS} characters",
        ),
        (
            "/api/runs",
            run_body(names=["n" * (MAX_PUBLIC_NAME_CHARS + 1), "b.txt", "c.txt"]),
            f"names.0: String should have at most {MAX_PUBLIC_NAME_CHARS} characters",
        ),
        (
            "/api/runs/{run_id}/asks",
            {**ASK, "question": "q" * (MAX_PUBLIC_QUESTION_CHARS + 1)},
            f"question: String should have at most {MAX_PUBLIC_QUESTION_CHARS} characters",
        ),
        (
            "/api/runs/{run_id}/continue",
            {
                "documents": memos(),
                "names": ["n" * (MAX_PUBLIC_NAME_CHARS + 1), "b.txt", "c.txt"],
            },
            f"names.0: String should have at most {MAX_PUBLIC_NAME_CHARS} characters",
        ),
    ],
    ids=["run-question", "run-name", "ask-question", "continue-name"],
)
def test_a_public_question_or_name_longer_than_a_persons_is_refused(
    tab: TestClient, llm: FakeLLM, path: str, body: dict[str, Any], wrong: str
):
    llm.answers(reasoning=RuntimeError("the model is down"))
    run_id = start_run(tab)
    run_events(tab, run_id)
    response = tab.post(path.format(run_id=run_id), json=body)
    assert (response.status_code, response.json()) == (422, {"error": wrong})


def test_a_question_and_names_a_persons_length_are_taken_in_public_and_any_in_a_launch(
    tab: TestClient, client: TestClient
):
    question = "q" * MAX_PUBLIC_QUESTION_CHARS
    names = [f"{i}{'n' * (MAX_PUBLIC_NAME_CHARS - 1)}" for i in range(len(memos()))]
    assert run_events(tab, start_run(tab, question=question, names=names))
    longer = start_run(client, question=question * 2, names=[f"{n}n" for n in names])
    assert run_events(client, longer)[-1]["type"] == "run_finished"


def test_a_public_run_stopped_by_a_spent_quota_is_not_continued(
    tab: TestClient, llm: FakeLLM
):
    spent = RateLimitError(
        "You exceeded your current quota.", llm_provider="openai", model=MODEL
    )
    spent.body = {"type": "insufficient_quota", "code": "insufficient_quota"}
    llm.answers(reasoning=spent)
    run_id = start_run(tab)
    assert run_events(tab, run_id)[-1]["quota_spent"] is True
    response = continue_run(tab, run_id)
    assert (response.status_code, response.json()) == (
        409,
        {"error": UNCONTINUED["quota_spent"]},
    )


def test_a_public_run_is_continued_at_most_its_cap_from_any_of_its_ids(
    tab: TestClient, client: TestClient, llm: FakeLLM
):
    llm.answers(reasoning=RuntimeError("the model is down"))
    run_id = start_run(tab)
    run_events(tab, run_id)
    ids = [run_id]
    for _ in range(CONTINUES_PER_RUN):
        ids.append(continued_id(tab, ids[-1]))
        run_events(tab, ids[-1])
    for each in ids:
        response = continue_run(tab, each)
        assert (response.status_code, response.json()) == (
            409,
            {"error": NO_MORE_CONTINUES},
        )
    launched = start_run(client)
    run_events(client, launched)
    for _ in range(CONTINUES_PER_RUN + 1):
        launched = continued_id(client, launched)
        run_events(client, launched)


def test_a_visitor_asks_two_questions_a_day_and_is_refused_a_third(tab: TestClient):
    for _ in range(2):
        finished_run(tab)
    refused = tab.post("/api/runs", json=run_body())
    assert (refused.status_code, refused.json()) == (429, {"error": DAILY_LIMIT})


def test_an_ask_counts_as_a_question_and_a_continue_doesnt(
    tab: TestClient, llm: FakeLLM
):
    run_id, _ = failed_run(tab, llm)
    assert run_events(tab, continued_id(tab, run_id))[-1]["type"] == "run_finished"
    assert asked(tab, run_id).status_code == 202
    assert asked(tab, run_id).status_code == 429


def test_a_refused_run_or_ask_counts_no_question(tab: TestClient):
    for _ in range(3):
        refused = tab.post("/api/runs", json=run_body(model=OTHER_MODEL))
        assert refused.status_code == 422
    run_id = finished_run(tab)
    assert asked(tab, run_id, model=OTHER_MODEL).status_code == 422
    assert asked(tab, run_id).status_code == 202


def test_a_run_asking_afresh_what_an_ask_found_unanswerable_counts_once(
    tab: TestClient, llm: FakeLLM
):
    run_id = finished_run(tab)
    llm.answers(answerable=UNANSWERABLE)
    ask_id = asked(tab, run_id).json()["ask_id"]
    assert events_of(tab, f"/api/asks/{ask_id}/events")[-1]["type"] == "ask_finished"
    rerun = run_body(question=ASK["question"], rerun_of=ask_id)
    answers = [tab.post("/api/runs", json=rerun).status_code for _ in range(2)]
    other = tab.post("/api/runs", json={**rerun, "question": QUESTION})
    assert (answers, other.status_code) == ([202, 429], 429)


def test_a_visitors_count_starts_again_at_seattle_midnight(
    llm: FakeLLM, logs_dir: Path
):
    times = [SEATTLE_LATE]
    state = ServerState(
        logs_dir=logs_dir, completion=llm, public=True, now=lambda: times[-1]
    )
    with public_client_for(state) as public:
        public.headers.update(new_session(public))
        for _ in range(2):
            start_run(public)
        late = public.post("/api/runs", json=run_body())
        times.append(SEATTLE_EARLY.astimezone(datetime.UTC))
        early = public.post("/api/runs", json=run_body())
    assert (late.status_code, early.status_code) == (429, 202)


@pytest.mark.parametrize(
    ("other", "shared"),
    [
        ("2001:db8::ffff", True),
        ("2001:db8:0:ff::1", True),
        ("2001:db8:0:100::1", False),
        ("198.51.100.1", False),
    ],
    ids=["same-64", "same-56", "other-56", "ipv4"],
)
def test_ipv6_visitors_in_one_56_share_their_count(
    public: TestClient, other: str, shared: bool
):
    first = new_session(public, "2001:db8::1")
    for _ in range(2):
        assert (
            public.post("/api/runs", json=run_body(), headers=first).status_code == 202
        )
    then = public.post("/api/runs", json=run_body(), headers=new_session(public, other))
    assert then.status_code == (429 if shared else 202)


@pytest.mark.parametrize("visitor", [None, "", "not an address"])
def test_a_public_question_without_a_visitors_address_is_refused(
    public: TestClient, visitor: str | None
):
    public.headers.update(new_session(public))
    run_id = finished_run(public)
    if visitor is None:
        del public.headers[VISITOR_HEADER]
    else:
        public.headers[VISITOR_HEADER] = visitor
    refused = [public.post("/api/runs", json=run_body()), asked(public, run_id)]
    answers = [(response.status_code, response.json()) for response in refused]
    assert answers == [(400, {"error": NO_VISITOR})] * 2


def test_a_run_naming_another_sessions_unanswerable_ask_counts_as_a_question(
    public: TestClient, llm: FakeLLM
):
    public.headers.update(new_session(public))
    run_id = finished_run(public)
    llm.answers(answerable=UNANSWERABLE)
    ask_id = asked(public, run_id).json()["ask_id"]
    assert events_of(public, f"/api/asks/{ask_id}/events")[-1]["type"] == "ask_finished"
    public.headers.update(new_session(public))
    finished_run(public)
    rerun = run_body(question=ASK["question"], rerun_of=ask_id)
    answers = [public.post("/api/runs", json=rerun).status_code for _ in range(2)]
    assert answers == [202, 429]


def test_a_visitor_keeps_its_newest_sessions_up_to_the_cap(public: TestClient):
    visitor = "198.51.100.2"
    sessions = [new_session(public, visitor) for _ in range(SESSIONS_PER_VISITOR + 1)]
    others = new_session(public, "198.51.100.3")
    beats = [
        public.post("/api/sessions/heartbeat", headers=session).status_code
        for session in [*sessions, others]
    ]
    assert beats == [401] + [204] * (SESSIONS_PER_VISITOR + 1)


def test_a_visitors_session_cap_holds_past_seattle_midnight(
    llm: FakeLLM, logs_dir: Path, two_tabs_each: None
):
    times = [SEATTLE_LATE]
    state = ServerState(
        logs_dir=logs_dir, completion=llm, public=True, now=lambda: times[-1]
    )
    with public_client_for(state) as public:
        tabs = [new_session(public, A_VISITOR[VISITOR_HEADER]) for _ in range(2)]
        times.append(SEATTLE_EARLY.astimezone(datetime.UTC))
        tabs.append(new_session(public, A_VISITOR[VISITOR_HEADER]))
        beats = [beat(public, tab) for tab in tabs]
    assert beats == [401, 204, 204]


def beat(client: TestClient, session: dict[str, str]) -> int:
    """The answer to a heartbeat of ``session``: 204 while it lives, 401 once ended."""
    return client.post("/api/sessions/heartbeat", headers=session).status_code


@pytest.fixture
def two_tabs_each(monkeypatch: pytest.MonkeyPatch) -> None:
    """A visitor keeps two sessions, as many as it may ask questions a day."""
    monkeypatch.setattr("r3trace.app.server.SESSIONS_PER_VISITOR", 2)


def test_a_new_session_ends_the_visitors_least_recently_seen_one_that_runs_nothing(
    held_llm: FakeLLM, logs_dir: Path, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setattr("r3trace.app.server.SESSIONS_PER_VISITOR", 3)
    state = ServerState(logs_dir=logs_dir, completion=held_llm, public=True)
    with public_client_for(state) as public:
        tabs = [new_session(public, A_VISITOR[VISITOR_HEADER]) for _ in range(3)]
        public.post("/api/runs", json=run_body(), headers=tabs[0])
        assert held_llm.called.wait(GATE_TIMEOUT_SECONDS)
        for tab in tabs[1:]:
            beat(public, tab)
        tabs.append(new_session(public, A_VISITOR[VISITOR_HEADER]))
        beats = [beat(public, tab) for tab in tabs]
        held_llm.gate.set()
    assert beats == [204, 401, 204, 204]


def test_a_visitor_whose_sessions_all_run_something_is_refused_another(
    held_llm: FakeLLM, logs_dir: Path, two_tabs_each: None
):
    state = ServerState(logs_dir=logs_dir, completion=held_llm, public=True)
    with public_client_for(state) as public:
        tabs = [new_session(public, A_VISITOR[VISITOR_HEADER]) for _ in range(2)]
        for tab in tabs:
            assert (
                public.post("/api/runs", json=run_body(), headers=tab).status_code
                == 202
            )
        refused = public.post("/api/sessions", headers=A_VISITOR)
        beats = [beat(public, tab) for tab in tabs]
        held_llm.gate.set()
    assert (refused.status_code, refused.json()) == (429, {"error": TABS_ALL_RUNNING})
    assert beats == [204, 204]


@pytest.mark.parametrize("visitor", [{}, {VISITOR_HEADER: "not an address"}])
def test_a_session_is_refused_without_a_visitors_address(
    public: TestClient, visitor: dict[str, str]
):
    refused = public.post("/api/sessions", headers=visitor)
    assert (refused.status_code, refused.json()) == (400, {"error": NO_VISITOR})


def test_a_launch_counts_no_questions(client: TestClient):
    for _ in range(3):
        finished_run(client)
