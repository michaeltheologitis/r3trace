"""Before an ask over a finished run: whether the run's information can answer it.

One call, to the model the ask would use, with its params, is shown the question, the
run's relevance summaries in its context round, as reasoning shows them, and the fields
its parse extracted: each record type's name and its fields, ``(none)`` for a type
with no records. It is not shown the records themselves, nor the run's own question.
Its reply says whether the question is answerable from that information alone. A reply
that stays unusable once its resends are spent
(:class:`~r3trace.runtime.llm.UnusableReply`) counts as not answerable, with a warning,
so that the question gets a run of its own.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any, cast

import jinja2
from pydantic import BaseModel

from r3trace.config import ANSWERABLE
from r3trace.logging_setup import get_logger
from r3trace.prompts import load_prompt
from r3trace.runs import StageRun
from r3trace.runtime.llm import UnusableReply, error_line, send_until_valid
from r3trace.stages.relevance import Snippet, render_relevance

_log = get_logger("answerable")

_REWRITE = "Judge the same question again"
_NONE = "(none)"
_USER_MESSAGE = jinja2.Template(
    "Input:\n<question>\n{{ question }}\n</question>\n\n"
    "## Document summaries\n{{ summaries or nothing }}\n\n"
    "## Extracted fields\n"
    "{% for name, fields in record_types.items() %}"
    "{% if not loop.first %}\n{% endif %}"
    "{{ name }}: {{ fields | join(', ') or nothing }}"
    "{% else %}{{ nothing }}{% endfor %}"
)


class Answerable(BaseModel):
    answerable: bool


def extracted_fields(parsed: Mapping[str, Any]) -> dict[str, list[str]]:
    """Each record type of ``parsed``, by its name, with the fields its records hold,
    in the order they first appear: none for a type with no records."""
    return {
        name: list(
            dict.fromkeys(
                key for record in records if isinstance(record, dict) for key in record
            )
        )
        for name, records in parsed.items()
    }


def is_answerable(
    question: str,
    *,
    relevance_snippets: Sequence[Snippet],
    document_ids: Sequence[str],
    parsed: Mapping[str, Any],
    model: str,
    version: str,
    max_attempts: int,
    run: StageRun | None = None,
    **llm_kwargs: Any,
) -> bool:
    """Whether ``question`` is answerable from ``relevance_snippets``, each headed by
    its id in ``document_ids``, and the fields ``parsed`` extracted, as the
    ``answerable`` prompt at ``version`` judges it, in at most ``max_attempts`` sends;
    ``False`` when the reply stays unusable."""
    user_message = _USER_MESSAGE.render(
        question=question,
        summaries=render_relevance(relevance_snippets, document_ids),
        record_types=extracted_fields(parsed),
        nothing=_NONE,
    )
    try:
        reply = send_until_valid(
            load_prompt(ANSWERABLE, version=version),
            user_message,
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
            "answerable: taken as not answerable, as its reply stayed unusable: %s: %s",
            unusable.reason,
            error_line(unusable),
        )
        return False
    return cast(Answerable, reply).answerable
