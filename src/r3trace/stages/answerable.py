"""Before an ask over a finished run: whether the run's information can answer it.

One call, to the model the ask would use, with its params, is shown what the answer
would be: the question, the run's relevance summaries in its context round, as
reasoning shows them, and its parse. The parse is the whole parse when it fits, each
record stamped with its document's id, as reasoning shows it; else the check's own
sample view (:func:`sample_view`): when the parse is over
``settings.REASONING_PARSE_MAX_TOKS`` or the request would be over the model's line
(:func:`~r3trace.stages.reasoning.first_parse_block`), or when the provider refuses the
request as too long, which sends it once more with the sample view
(:func:`~r3trace.stages.reasoning.samples_after_refusal`), as reasoning switches.
``(none)`` stands for no summaries, or for no parse when nothing was structured. It is
not shown the run's own question. Its reply says whether the question is answerable from that information
alone. A reply that stays unusable once its resends and re-rolls are spent
(:class:`~r3trace.runtime.llm.UnusableReply`) counts as not answerable, with a warning
and why, so that the question gets a run of its own.
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from typing import Any, NamedTuple, cast

import jinja2
from litellm.exceptions import ContextWindowExceededError
from pydantic import BaseModel

from r3trace.config import ANSWERABLE
from r3trace.logging_setup import get_logger
from r3trace.prompts import load_prompt
from r3trace.runs import StageRun
from r3trace.runtime.llm import (
    UnusableReply,
    error_line,
    schema_as_sent,
    send_until_valid,
)
from r3trace.splitting import Splits
from r3trace.stages.reasoning import (
    first_parse_block,
    samples_after_refusal,
    shown_parse,
)
from r3trace.stages.relevance import Snippet, render_relevance
from r3trace.stages.structuring.parsing import DOCUMENT_KEY

_log = get_logger("answerable")

_REWRITE = "Judge the same question again"
_NONE = "(none)"
# The check, as its log lines name it.
_CHECK = "the answerable check"
_USER_MESSAGE = jinja2.Template(
    "Input:\n<question>\n{{ question }}\n</question>\n\n"
    "## Document summaries\n{{ summaries or nothing }}\n\n"
    "`parse`:\n{{ parse_block or nothing }}"
)
_SAMPLE_VIEW = jinja2.Template(
    "Only a sample of the parse's {{ count }} records is shown. Judge from the fields "
    "and the sample whether the full records would hold what the question needs."
    "{% for name, fields, sample in record_types %}\n\n"
    "{{ name }}: {{ fields | join(', ') or nothing }}"
    "{% if sample %}\n{{ sample }}{% endif %}"
    "{% endfor %}"
)


class Answerable(BaseModel):
    answerable: bool


class Judgement(NamedTuple):
    """Whether the run can answer, and, when its reply stayed unusable, why
    (:class:`~r3trace.runtime.llm.UnusableReply`'s reason), which counts as no."""

    answerable: bool
    unusable: str | None = None


def sample_view(parse_dict: dict[str, Any]) -> str:
    """The check's view of a parse too large to show whole: how many records it holds,
    then each record type, with its fields, those its records hold but the document
    stamp, and its first record, under a note that says it is a sample."""
    record_types = []
    for name, records in parse_dict.items():
        rows = (
            [row for row in records if isinstance(row, dict)]
            if isinstance(records, list)
            else []
        )
        fields = dict.fromkeys(
            key for row in rows for key in row if key != DOCUMENT_KEY
        )
        sample = json.dumps(rows[0], ensure_ascii=False, default=repr) if rows else ""
        record_types.append((name, list(fields), sample))
    count = sum(
        len(records) for records in parse_dict.values() if isinstance(records, list)
    )
    return _SAMPLE_VIEW.render(
        count=f"{count:,}", record_types=record_types, nothing=_NONE
    )


def is_answerable(
    question: str,
    *,
    relevance_snippets: Sequence[Snippet],
    document_ids: Sequence[str],
    parsed: BaseModel | dict[str, Any],
    source_docs: dict[str, list[int]] | None,
    model: str,
    version: str,
    max_attempts: int,
    splits: Splits | None = None,
    run: StageRun | None = None,
    **llm_kwargs: Any,
) -> Judgement:
    """Whether ``question`` is answerable from ``relevance_snippets``, each headed by
    its id in ``document_ids``, and ``parsed``, whose records ``source_docs`` traces
    to their documents, as the ``answerable`` prompt at ``version`` judges it, in at
    most ``max_attempts`` sends, each re-rolled while empty; not, with why, when the
    reply stays unusable. It is shown the whole parse when it fits, else the check's
    own sample view (:func:`sample_view`). ``splits`` (``None`` builds one for
    ``model``) says whether a request fits the model's window."""
    system_prompt = load_prompt(ANSWERABLE, version=version)
    schema_json = json.dumps(schema_as_sent(Answerable))
    summaries = render_relevance(relevance_snippets, document_ids)
    parse_dict, parse_json = shown_parse(parsed, source_docs, document_ids)

    def user_message(parse_block: str) -> str:
        return _USER_MESSAGE.render(
            question=question,
            summaries=summaries,
            parse_block=parse_block,
            nothing=_NONE,
        )

    def judged(parse_block: str) -> Judgement:
        try:
            reply = send_until_valid(
                system_prompt,
                user_message(parse_block),
                schema=Answerable,
                rewrite=_REWRITE,
                kind=ANSWERABLE,
                max_attempts=max_attempts,
                model=model,
                run=run,
                **llm_kwargs,
            )
        except UnusableReply as unusable:
            _log.warning(
                "answerable: taken as not answerable, as its reply stayed unusable: "
                "%s: %s",
                unusable.reason,
                error_line(unusable),
            )
            return Judgement(answerable=False, unusable=unusable.reason)
        return Judgement(answerable=cast(Answerable, reply).answerable)

    splits = splits if splits is not None else Splits([], model=model)
    samples = sample_view(parse_dict) if parse_dict else ""
    block = ""
    if parse_dict:
        block = first_parse_block(
            parse_json,
            samples,
            lambda block: (system_prompt, user_message(block), schema_json),
            splits,
            _CHECK,
            _log,
        )
    try:
        return judged(block)
    except ContextWindowExceededError as refusal:
        return judged(
            samples_after_refusal(block, parse_json, samples, refusal, _CHECK, _log)
        )
