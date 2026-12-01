"""OpenAI's chat completions, scripted, for checks that run r3trace in a process of its
own: from the repo root, ``python -m tests.app.fake_openai PORT KEY`` serves on
127.0.0.1 at ``PORT`` (``0`` for a free one), prints its base URL, for
``OPENAI_BASE_URL``, then serves until killed.

It answers every POST as a chat completion (``<base URL>/chat/completions``), each
reply :func:`tests.app.fake_server.content`'s for the stage that sent it, so a
run over the memos ends with ``fake_server.ANSWER``. It refuses as OpenAI does: a
request without ``Authorization: Bearer KEY`` with a 401 ``invalid_api_key``, one of a
question holding ``OUT_OF_BUDGET`` with a 429 ``insufficient_quota``, and a document's
part over ``fake_server.PART_CHARS`` with a 400 ``context_length_exceeded``, so that
r3trace reads it in parts. Any other request it can't answer, one it has no reply for
included, gets a 400 with the error, its traceback on stderr: a 400, because r3trace
resends neither it nor the error a dropped connection would be.
"""

import contextlib
import json
import sys
import traceback
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

from tests.app.fake_server import (
    PART_CHARS,
    content,
    everything_sent,
    over_the_limit,
    part_sent,
)
from tests.fakes import SPENT_QUOTA, completion_body, stage_of

HOST = "127.0.0.1"
API = "/v1"
OUT_OF_BUDGET = "(the demo is out of budget)"
INVALID = "invalid_request_error"
# Above the r3trace calls that come at once, which the default of 5 would stall.
LISTEN_BACKLOG = 128


def refusal(message: str, code: str | None = None) -> dict[str, Any]:
    return {"error": {"message": message, "type": INVALID, "param": None, "code": code}}


WRONG_KEY = refusal("Incorrect API key provided.", "invalid_api_key")


def reply(
    request: dict[str, Any], authorization: str | None, key: str
) -> tuple[HTTPStatus, dict[str, Any]]:
    """OpenAI's answer to ``request``, the body of a chat completion, sent with the
    ``authorization`` header, to a server that takes only ``key``."""
    if authorization != f"Bearer {key}":
        return HTTPStatus.UNAUTHORIZED, WRONG_KEY
    if OUT_OF_BUDGET in everything_sent(request):
        return HTTPStatus.TOO_MANY_REQUESTS, SPENT_QUOTA
    stage = stage_of(request)
    part = part_sent(request)
    if over_the_limit(part, stage):
        too_long = (
            f"This model's maximum context length is {PART_CHARS} characters. However, "
            f"your messages resulted in {len(part)} characters."
        )
        return HTTPStatus.BAD_REQUEST, refusal(too_long, "context_length_exceeded")
    return HTTPStatus.OK, completion_body(request["model"], content(request, stage))


class Server(ThreadingHTTPServer):
    """The fake on ``port``, not yet serving, which takes only ``key``."""

    request_queue_size = LISTEN_BACKLOG

    def __init__(self, port: int, key: str) -> None:
        self.key = key
        super().__init__((HOST, port), Handler)


class Handler(BaseHTTPRequestHandler):
    def do_POST(self) -> None:
        assert isinstance(self.server, Server)
        try:
            sent = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            authorization = self.headers.get("Authorization")
            status, body = reply(sent, authorization, self.server.key)
        except Exception as error:  # noqa: BLE001 — logged, and answered as a 400
            self.log_error("%s", traceback.format_exc())
            status, body = HTTPStatus.BAD_REQUEST, refusal(f"{error!r}")
        answer = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(answer)))
        self.end_headers()
        self.wfile.write(answer)


def base_url(server: Server) -> str:
    return f"http://{HOST}:{server.server_port}{API}"


def main() -> None:
    port, key = sys.argv[1:3]
    server = Server(int(port), key)
    print(base_url(server), flush=True)
    with contextlib.suppress(KeyboardInterrupt):
        server.serve_forever()


if __name__ == "__main__":
    main()
