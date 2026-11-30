import subprocess
import sys
import threading
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from litellm.exceptions import AuthenticationError, BadRequestError, RateLimitError

from r3trace import r3trace, read_documents
from r3trace.pipeline import Answer
from r3trace.runtime.llm import is_temporary, litellm_chat_completion
from tests.app.fake_openai import HOST, OUT_OF_BUDGET, Server, base_url
from tests.app.fake_server import ANSWER, PART_CHARS

pytestmark = pytest.mark.allow_hosts(["127.0.0.1"])

ROOT = Path(__file__).resolve().parents[2]
MEMOS = ROOT / "examples" / "memos"
KEY = "sk-fake-demo-key"
MODEL = "openai/gpt-6-luna"
QUESTION = "Who logged which sites?"
LONG_MEMO = "Long memo\n" + "".join(f"Line {n} of a routine log.\n" for n in range(150))
START_SECONDS = 30


@pytest.fixture
def fake_openai() -> Iterator[str]:
    """The fake's base URL, served from this process until the test ends."""
    server = Server(0, KEY)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield base_url(server)
    server.shutdown()
    server.server_close()


def run_over(
    url: str, documents: dict[str, str], question: str = QUESTION, **options: Any
) -> Answer:
    """A run of ``question`` over ``documents`` on the fake at ``url``, with its key."""
    return r3trace.run(
        question,
        documents,
        model=MODEL,
        api_base=url,
        api_key=KEY,
        save_artifacts=False,
        **options,
    )


def test_python_m_serves_a_run_over_the_memos_through_to_the_scripted_answer():
    with subprocess.Popen(
        [sys.executable, "-m", "tests.app.fake_openai", "0", KEY],
        cwd=ROOT,
        stdout=subprocess.PIPE,
        text=True,
    ) as fake:
        # A line it never prints then reads as the end of its output, not as a hang.
        watchdog = threading.Timer(START_SECONDS, fake.kill)
        watchdog.start()
        assert fake.stdout is not None
        try:
            url = fake.stdout.readline().strip()
            watchdog.cancel()
            # Without it, an empty api_base would send the run to OpenAI itself.
            assert url.startswith(f"http://{HOST}:")
            assert run_over(url, read_documents(MEMOS)).answer == ANSWER
        finally:
            watchdog.cancel()
            fake.kill()


def test_a_request_without_its_key_is_refused(fake_openai):
    with pytest.raises(AuthenticationError):
        litellm_chat_completion(
            system_prompt="s",
            user_prompt="u",
            model=MODEL,
            api_base=fake_openai,
            api_key="sk-another-key",
        )


def test_a_request_it_has_no_reply_for_is_refused_not_resent(fake_openai):
    with pytest.raises(BadRequestError, match="no reply scripted") as refused:
        litellm_chat_completion(
            system_prompt="s",
            user_prompt="u",
            model=MODEL,
            api_base=fake_openai,
            api_key=KEY,
        )
    assert not is_temporary(refused.value)


def test_a_question_holding_the_marker_fails_on_a_spent_quota(fake_openai):
    with pytest.raises(RateLimitError) as refused:
        run_over(
            fake_openai, read_documents(MEMOS), question=f"{QUESTION} {OUT_OF_BUDGET}"
        )
    assert "insufficient_quota" in str(refused.value.body)
    assert not is_temporary(refused.value)


def test_a_part_over_the_limit_is_refused_as_too_long_so_it_is_read_in_parts(
    fake_openai,
):
    assert len(LONG_MEMO) > PART_CHARS
    events = []
    documents = {**read_documents(MEMOS), "long.txt": LONG_MEMO}
    answer = run_over(fake_openai, documents, on_event=events.append)
    assert answer.answer == ANSWER
    read = [e for e in events if e["type"] == "relevance_finished"]
    assert any(event["part"] is not None for event in read)
