import logging

import pytest

from r3trace import settings
from r3trace.prompts import load_prompt
from r3trace.stages.answerable import is_answerable
from tests.fakes import FakeLLM, Raw

MODEL = "openai/gpt-6-luna"
QWEN = "hosted_vllm/Qwen/Qwen3.5-35B-A3B"
QUESTION = "How much went to the literacy program?"
IDS = ["c41a7e", "58f0b2"]
SUMMARIES = [
    (
        "Foundation annual report: a grant of $1.25 million to the community literacy "
        "program."
    ),
    "A brochure for an arts initiative; no grant figures.",
]
GRANTS = {
    "grants": [
        {"recipient": "community literacy program", "amount": 1.25},
        {"recipient": "arts initiative", "amount": None, "unit": None},
    ]
}
# The prompt's first example's input, its summaries headed as reasoning heads them.
SHOWN = """Input:
<question>
How much went to the literacy program?
</question>

## Document summaries
### Document ID: c41a7e
Foundation annual report: a grant of $1.25 million to the community literacy program.

### Document ID: 58f0b2
A brochure for an arts initiative; no grant figures.

## Extracted fields
grants: recipient, amount, unit"""
ANSWERABLE = {"answerable": True}
OFF_SCHEMA = {"answerable": "maybe"}
ATTEMPTS = 2


def check(llm: FakeLLM, *replies, **kwargs) -> bool:
    """Whether ``llm``, answering with ``replies``, finds QUESTION answerable from
    SUMMARIES and GRANTS, but for what ``kwargs`` changes."""
    kwargs.setdefault("relevance_snippets", SUMMARIES)
    kwargs.setdefault("document_ids", IDS)
    kwargs.setdefault("parsed", GRANTS)
    kwargs.setdefault("model", MODEL)
    return is_answerable(
        QUESTION,
        version="v1",
        max_attempts=ATTEMPTS,
        completion=llm.replies(*replies),
        **kwargs,
    )


def sent(llm: FakeLLM) -> tuple[str, str]:
    """The system prompt and the user message of ``llm``'s last request."""
    system, user = (message["content"] for message in llm.requests[-1]["messages"])
    return system, user


def test_the_check_is_shown_the_question_the_summaries_and_the_fields_not_records(
    llm,
):
    check(llm, ANSWERABLE)
    assert sent(llm) == (load_prompt("answerable", version="v1"), SHOWN)


@pytest.mark.parametrize(
    ("shown", "section"),
    [
        (
            {"parsed": {"grants": [], "people": [{"name": "Ada", "role": "chair"}]}},
            "## Extracted fields\ngrants: (none)\npeople: name, role",
        ),
        ({"parsed": {}}, "## Extracted fields\n(none)"),
        (
            {"relevance_snippets": [], "document_ids": []},
            "## Document summaries\n(none)\n\n",
        ),
        (
            {"relevance_snippets": [SUMMARIES[0], ["Part one.", ""]]},
            (
                "### Document ID: 58f0b2.1\nPart one.\n\n"
                "### Document ID: 58f0b2.2\n(no relevant summary for this task)\n\n"
            ),
        ),
    ],
    ids=["a-type-with-no-records", "no-fields", "no-summaries", "a-document-in-parts"],
)
def test_what_the_check_is_shown_says_none_where_there_is_nothing(llm, shown, section):
    check(llm, ANSWERABLE, **shown)
    assert section in sent(llm)[1]


@pytest.mark.parametrize("answerable", [True, False])
def test_the_checks_reply_says_whether_the_question_is_answerable(llm, answerable):
    assert check(llm, {"answerable": answerable}) is answerable


@pytest.mark.parametrize(
    ("replies", "why"),
    [
        ([OFF_SCHEMA] * ATTEMPTS, "schema error"),
        ([Raw("")] * (settings.LLM_EMPTY_CONTENT_RETRIES + 1), "empty reply"),
        ([Raw('{"answerable": tr', "length")] * ATTEMPTS, "output context length"),
    ],
    ids=["off-schema", "empty", "cut-off"],
)
def test_a_reply_that_stays_unusable_is_taken_as_not_answerable_with_a_warning(
    llm, caplog, replies, why
):
    with caplog.at_level(logging.WARNING, logger="r3trace.answerable"):
        assert check(llm, *replies) is False
    [warning] = [
        r.getMessage() for r in caplog.records if r.name == "r3trace.answerable"
    ]
    assert warning.startswith(
        f"answerable: taken as not answerable, as its reply stayed unusable: {why}: "
    )


def test_a_reply_off_schema_once_is_sent_again_and_its_second_counts(llm):
    assert check(llm, OFF_SCHEMA, ANSWERABLE) is True
    assert len(llm.requests) == ATTEMPTS


def test_the_check_goes_to_the_model_it_is_given_with_the_params_given(llm):
    check(llm, ANSWERABLE, model=QWEN, temperature=0.2, max_tokens=64)
    [request] = llm.requests
    assert (request["model"], request["temperature"], request["max_tokens"]) == (
        QWEN,
        0.2,
        64,
    )
