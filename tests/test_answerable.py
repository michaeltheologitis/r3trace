import copy
import logging

import litellm
import pytest
import yaml

from r3trace import settings
from r3trace.config import load_config
from r3trace.prompts import load_prompt
from r3trace.stages.answerable import Judgement, is_answerable, sample_view
from r3trace.stages.reasoning import reason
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
        {"recipient": "arts initiative", "amount": None},
    ]
}
SOURCES = {"grants": [0, 1]}
# What the check is shown: the question, the summaries headed as reasoning heads them,
# and the parse as reasoning's direct path shows it, each record with its document.
SHOWN = """Input:
<question>
How much went to the literacy program?
</question>

## Document summaries
### Document ID: c41a7e
Foundation annual report: a grant of $1.25 million to the community literacy program.

### Document ID: 58f0b2
A brochure for an arts initiative; no grant figures.

`parse`:
{
  "grants": [
    {
      "document": "c41a7e",
      "recipient": "community literacy program",
      "amount": 1.25
    },
    {
      "document": "58f0b2",
      "recipient": "arts initiative",
      "amount": null
    }
  ]
}"""
# 100 records from the first document, about 2,700 tokens as JSON, each stamped with it.
ROWS = {"rows": [{"who": f"Site {i:03d} logged nothing unusual"} for i in range(100)]}
ROWS_SOURCES = {"rows": [0] * 100}
LAST_ROW = '"who": "Site 099 logged nothing unusual"'
# The check's own sample view of ROWS, and the note of reasoning's coding path's.
ROWS_SAMPLED = (
    "Only a sample of the parse's 100 records is shown. Judge from the fields and the "
    "sample whether the full records would hold what the question needs.\n\n"
    "rows: who\n"
    '{"document": "c41a7e", "who": "Site 000 logged nothing unusual"}'
)
CODING_NOTE = "only a SAMPLE"
# A window whose line the check with ROWS whole is over, and with their samples within.
SMALL_WINDOW = 2_500
ANSWERABLE = {"answerable": True}
OFF_SCHEMA = {"answerable": "maybe"}
ATTEMPTS = 2


def check(llm: FakeLLM, *replies, **kwargs) -> Judgement:
    """Whether ``llm``, answering with ``replies``, finds QUESTION answerable from
    SUMMARIES and GRANTS, but for what ``kwargs`` changes."""
    kwargs.setdefault("relevance_snippets", SUMMARIES)
    kwargs.setdefault("document_ids", IDS)
    kwargs.setdefault("parsed", GRANTS)
    kwargs.setdefault("source_docs", SOURCES)
    kwargs.setdefault("model", MODEL)
    return is_answerable(
        QUESTION,
        version="v1",
        max_attempts=ATTEMPTS,
        completion=llm.replies(*replies),
        **kwargs,
    )


def shown(request) -> str:
    """The user message of ``request``."""
    return request["messages"][1]["content"]


def parse_block(request) -> str:
    """The parse a check ``request`` shows."""
    return shown(request).split("`parse`:\n", 1)[1]


def test_the_check_is_shown_the_question_the_summaries_and_the_parse(llm):
    check(llm, ANSWERABLE)
    [request] = llm.requests
    assert request["messages"][0]["content"] == load_prompt("answerable", version="v1")
    assert shown(request) == SHOWN


def test_the_check_is_shown_the_parse_as_reasoning_s_direct_path_shows_it(llm):
    check(llm, ANSWERABLE)
    reason(
        task=QUESTION,
        schema_code="",
        parsed=GRANTS,
        source_docs=SOURCES,
        relevance_snippets=SUMMARIES,
        document_ids=IDS,
        model=MODEL,
        prompts=load_config("default").prompts,
        path="direct",
        completion=llm.replies({"answer": "ok", "provenance_ids": {}}),
    )
    checked, reasoned = llm.requests
    assert parse_block(checked) in reasoned["messages"][0]["content"]


def test_the_check_leaves_the_parse_it_is_given_as_it_was(llm):
    given = copy.deepcopy(GRANTS)
    check(llm, ANSWERABLE, parsed=given)
    assert given == GRANTS


@pytest.mark.parametrize(
    ("given", "section"),
    [
        ({"parsed": {}, "source_docs": {}}, "`parse`:\n(none)"),
        (
            {"parsed": {"grants": []}, "source_docs": {"grants": []}},
            '`parse`:\n{\n  "grants": []\n}',
        ),
        (
            {"relevance_snippets": [], "document_ids": [], "source_docs": None},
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
    ids=["nothing-structured", "a-type-with-no-records", "no-summaries", "in-parts"],
)
def test_what_the_check_is_shown_says_none_where_there_is_nothing(llm, given, section):
    check(llm, ANSWERABLE, **given)
    assert section in shown(llm.requests[-1])


def test_a_parse_over_the_line_is_shown_as_the_checks_own_sample(llm, window, caplog):
    caplog.set_level(logging.INFO, logger="r3trace.answerable")
    check(
        llm,
        ANSWERABLE,
        parsed=ROWS,
        source_docs=ROWS_SOURCES,
        model=window(SMALL_WINDOW),
    )
    [request] = llm.requests
    assert parse_block(request) == ROWS_SAMPLED
    assert CODING_NOTE not in shown(request)
    assert "print(" not in shown(request)
    assert caplog.messages == [
        (
            "the whole parse (about 2,709 tokens) would put the answerable check at "
            "about 4,063 tokens, over the 2,125-token line; showing one sample record "
            "per field"
        )
    ]


def test_a_parse_within_the_line_is_shown_whole(llm, window):
    check(llm, ANSWERABLE, parsed=ROWS, source_docs=ROWS_SOURCES, model=window(10**6))
    assert LAST_ROW in parse_block(llm.requests[-1])


def test_a_parse_over_reasonings_token_cap_is_shown_as_the_checks_sample(
    llm, monkeypatch
):
    monkeypatch.setattr(settings, "REASONING_PARSE_MAX_TOKS", 1_000)
    check(llm, ANSWERABLE, parsed=ROWS, source_docs=ROWS_SOURCES)
    assert parse_block(llm.requests[-1]) == ROWS_SAMPLED


def test_the_checks_sample_counts_the_records_and_shows_each_types_fields_and_first():
    parse = {
        "grants": [
            {"document": "c41a7e", "recipient": "literacy program", "amount": 1.25},
            {"document": "58f0b2", "recipient": "arts", "unit": "millions"},
        ],
        "people": [],
    }
    assert sample_view(parse) == (
        "Only a sample of the parse's 2 records is shown. Judge from the fields and the "
        "sample whether the full records would hold what the question needs.\n\n"
        "grants: recipient, amount, unit\n"
        '{"document": "c41a7e", "recipient": "literacy program", "amount": 1.25}\n\n'
        "people: (none)"
    )


def test_the_prompts_sample_example_shows_what_the_checks_sample_view_gives():
    first = {"document": "e80c42", "region": "North", "quarter": "Q2", "amount": 131}
    rest = {"document": "3be1a9", "region": "South", "quarter": "Q1", "amount": 95}
    view = sample_view({"sales": [first, *[rest] * 2_999]})
    path = settings.PROMPTS_DIR / "answerable" / "v1.yaml"
    [example] = [
        e["text"]
        for e in yaml.safe_load(path.read_text())["examples"]
        if "3,000 records" in e["text"]
    ]
    assert f"`parse`:\n{view}\n\nThought:" in example


def test_a_check_refused_as_too_long_is_sent_once_more_with_samples(
    llm, refusal, caplog
):
    caplog.set_level(logging.WARNING, logger="r3trace.answerable")
    given = {"parsed": ROWS, "source_docs": ROWS_SOURCES}
    assert check(llm, refusal(), ANSWERABLE, **given) == Judgement(answerable=True)
    whole, samples = (parse_block(request) for request in llm.requests)
    assert LAST_ROW in whole
    assert samples == ROWS_SAMPLED
    assert caplog.messages == [
        (
            "the answerable check was refused as too long with the whole parse (about "
            "2,709 tokens); sending it again with one sample record per field"
        )
    ]


def test_a_check_refused_with_samples_too_is_raised(llm, refusal):
    whole, samples = refusal(), refusal()
    with pytest.raises(litellm.ContextWindowExceededError) as failure:
        check(llm, whole, samples, parsed=ROWS, source_docs=ROWS_SOURCES)
    assert failure.value is samples


@pytest.mark.parametrize("answerable", [True, False])
def test_the_checks_reply_says_whether_the_question_is_answerable(llm, answerable):
    assert check(llm, {"answerable": answerable}) == Judgement(answerable, None)


@pytest.mark.parametrize(
    ("replies", "why"),
    [
        ([OFF_SCHEMA] * ATTEMPTS, "schema error"),
        ([Raw("")] * (settings.LLM_EMPTY_CONTENT_RETRIES + 1), "empty reply"),
        ([Raw('{"answerable": tr', "length")] * ATTEMPTS, "output context length"),
    ],
    ids=["off-schema", "empty", "cut-off"],
)
def test_a_reply_that_stays_unusable_is_taken_as_not_answerable_saying_why(
    llm, caplog, replies, why
):
    with caplog.at_level(logging.WARNING, logger="r3trace.answerable"):
        assert check(llm, *replies) == Judgement(answerable=False, unusable=why)
    [warning] = [
        r.getMessage() for r in caplog.records if r.name == "r3trace.answerable"
    ]
    assert warning.startswith(
        f"answerable: taken as not answerable, as its reply stayed unusable: {why}: "
    )


def test_a_reply_off_schema_once_is_sent_again_and_its_second_counts(llm):
    assert check(llm, OFF_SCHEMA, ANSWERABLE) == Judgement(answerable=True)
    assert len(llm.requests) == ATTEMPTS


def test_the_check_goes_to_the_model_it_is_given_with_the_params_given(llm):
    check(llm, ANSWERABLE, model=QWEN, temperature=0.2, max_tokens=64)
    [request] = llm.requests
    assert (request["model"], request["temperature"], request["max_tokens"]) == (
        QWEN,
        0.2,
        64,
    )
