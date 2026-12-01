import json
import re
from pathlib import Path

import pytest
import yaml

from r3trace import settings
from r3trace.stages.structuring.declared import CONSTANT
from r3trace.stages.structuring.parsing import DECLARATIONS_ONLY, SchemaError
from r3trace.stages.structuring.schema import NO_FIELDS, propose_schema
from tests.fakes import ANSWERING_SCHEMA, SCHEMA_REPLY

MODEL = "openai/gpt-6-luna"
SCHEMA = """from pydantic import BaseModel, Field

class Move(BaseModel):
    time: int = Field(description="t")
    new_location: str = Field(description="loc")

class Parse(BaseModel):
    moves: list[Move]"""
OTHER_SCHEMA = """from pydantic import BaseModel

class Other(BaseModel):
    x: int

class Parse(BaseModel):
    others: list[Other]"""
NO_PARSE = "from pydantic import BaseModel\n\nclass Foo(BaseModel):\n    x: int"
THOUGHT = "One row per occurrence; inference counts the list."
BEYOND_DECLARATIONS = "class Parse(BaseModel):\n    moves: list[int] = 10**10**7"
SCHEMA_PROMPTS = settings.PROMPTS_DIR / "structuring" / "schema"
SAMPLES = Path(__file__).parent / "app" / "sample"


def example_replies() -> dict[str, str]:
    """Each reply the schema prompts show the model, the sample run's schema, and each
    schema the fakes give, by name."""
    examples = {
        f"{version}-{example['name']}": example["text"]
        for version in ("v1", "v2")
        for example in yaml.safe_load((SCHEMA_PROMPTS / f"{version}.yaml").read_text())[
            "examples"
        ]
    }
    samples = {
        f"sample-{path.parts[-4]}": json.loads(path.read_text())["schema_code"]
        for path in SAMPLES.glob("*/structuring/schema/result.json")
    }
    fakes = {"fakes-memos": SCHEMA_REPLY, "fakes-rows": ANSWERING_SCHEMA}
    return {**examples, **samples, **fakes, "no-fields": NO_FIELDS, "moves": SCHEMA}


EXAMPLE_REPLIES = example_replies()


def propose(llm, **kwargs):
    return propose_schema(
        task="Where is the cake?",
        model=MODEL,
        prompt_version="v2",
        completion=llm,
        **kwargs,
    )


def user_prompts(llm) -> list[str]:
    return [request["messages"][1]["content"] for request in llm.requests]


def test_a_valid_first_schema_is_accepted_after_one_request(llm):
    result = propose(llm.replies(SCHEMA))
    assert result.schema_code == SCHEMA
    assert result.parse_cls.__name__ == "Parse"
    assert [attempt.error for attempt in result.attempts] == [None]
    assert user_prompts(llm) == ["Input:\n<task>\nWhere is the cake?\n</task>\nOutput:"]


@pytest.mark.parametrize(
    ("bad", "error"),
    [
        (NO_PARSE, "did not define a class named `Parse`"),
        ("class Parse(:", "SyntaxError"),
    ],
)
def test_a_rejected_schema_is_sent_back_with_the_validators_error(llm, bad, error):
    result = propose(llm.replies(bad, SCHEMA), max_attempts=3)
    assert result.schema_code == SCHEMA
    assert error in result.attempts[0].error
    assert result.attempts[1].error is None
    retry = user_prompts(llm)[1]
    assert f"# Previous attempt (rejected by validator)\n{bad}" in retry
    assert error in retry


def test_proposing_stops_with_the_last_error_once_attempts_run_out(llm):
    llm.replies(NO_PARSE, NO_PARSE, NO_PARSE)
    with pytest.raises(SchemaError, match="exhausted 3 attempts.*did not define"):
        propose(llm, max_attempts=3)
    assert len(llm.requests) == 3


def test_a_schema_that_never_validates_is_requested_five_times(llm):
    llm.answers(schema=NO_PARSE)
    with pytest.raises(SchemaError, match="exhausted 5 attempts"):
        propose(llm)
    assert len(llm.requests) == 5


@pytest.mark.parametrize("reply", EXAMPLE_REPLIES.values(), ids=list(EXAMPLE_REPLIES))
def test_with_model_code_off_each_schema_the_prompts_and_fakes_show_reads_as_it_runs(
    llm, monkeypatch, reply
):
    executed = propose(llm.replies(reply)).parse_cls.model_json_schema()
    monkeypatch.setattr(settings, "RUN_MODEL_CODE", False)
    result = propose(llm.replies(reply))
    assert [attempt.error for attempt in result.attempts] == [None]
    assert result.parse_cls.model_json_schema() == executed


def test_with_model_code_off_a_schema_beyond_declarations_is_sent_back(
    llm, monkeypatch
):
    monkeypatch.setattr(settings, "RUN_MODEL_CODE", False)
    result = propose(llm.replies(BEYOND_DECLARATIONS, SCHEMA), max_attempts=3)
    assert result.schema_code == SCHEMA
    refused = f"{DECLARATIONS_ONLY}line 2: {CONSTANT}"
    assert [attempt.error for attempt in result.attempts] == [refused, None]
    assert refused in user_prompts(llm)[1]


def test_with_model_code_off_schemas_beyond_declarations_fail_once_attempts_run_out(
    llm, monkeypatch, no_interpreter
):
    monkeypatch.setattr(settings, "RUN_MODEL_CODE", False)
    llm.answers(schema=BEYOND_DECLARATIONS)
    last = re.escape(DECLARATIONS_ONLY)
    with pytest.raises(SchemaError, match=f"exhausted 5 attempts.*{last}"):
        propose(llm)
    assert len(llm.requests) == 5


def test_max_attempts_below_one_is_refused_before_any_request(llm):
    with pytest.raises(ValueError, match="max_attempts must be >= 1"):
        propose(llm, max_attempts=0)
    assert llm.requests == []


@pytest.mark.parametrize(
    ("reply", "thought"),
    [
        (f"<schema>\n{SCHEMA}\n</schema>", None),
        (f"Thought: {THOUGHT}\n\n<schema>\n{SCHEMA}\n</schema>", THOUGHT),
        (f"Thought: {THOUGHT}\n\n```python\n{SCHEMA}\n```\n", THOUGHT),
        (f"```python\n{OTHER_SCHEMA}\n```\n\n<schema>\n{SCHEMA}\n</schema>", None),
        (f"```python\n{SCHEMA}\n```", None),
        (f"```\n{SCHEMA}\n```", None),
        (SCHEMA, None),
    ],
)
def test_the_schema_is_read_from_its_tag_then_a_fence_then_the_whole_reply(
    llm, reply, thought
):
    result = propose(llm.replies(reply))
    assert result.schema_code == SCHEMA
    assert result.attempts[-1].thought == thought


@pytest.mark.parametrize(
    ("snippets", "shown"),
    [(["Doc A is about whales.", "Doc B is about ships."], True), (None, False)],
)
def test_the_relevance_notes_are_in_the_system_prompt_only_when_given(
    llm, snippets, shown
):
    propose(llm.replies(SCHEMA), relevance_snippets=snippets)
    system = llm.requests[0]["messages"][0]["content"]
    # The prompt's examples carry a similar label, so look for the block's own text.
    assert ("In order to know what the documents contain" in system) is shown
    assert ("Doc A is about whales." in system) is shown
    assert ("Doc B is about ships." in system) is shown


def test_the_callers_request_options_reach_the_request(llm):
    propose(llm.replies(SCHEMA), seed=42, api_base="http://x")
    request = llm.requests[0]
    assert request["model"] == MODEL
    assert request["seed"] == 42
    assert request["api_base"] == "http://x"
