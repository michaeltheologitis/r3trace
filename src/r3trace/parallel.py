"""Bounded, order-preserving parallel map for per-document fan-out.

The concurrency *budget* (``R3TRACE_DOC_WORKERS``) lives in
:func:`r3trace.settings.active_doc_workers`; callers pass the resolved number in as
``max_workers``, so a caller running several tasks concurrently keeps tasks × doc
fan-out under the served endpoint's concurrency cap.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from concurrent.futures import ThreadPoolExecutor
from threading import Event, Lock
from typing import TypeVar, cast

T = TypeVar("T")
R = TypeVar("R")


def parallel_map(
    func: Callable[[int, T], R],
    items: Sequence[T],
    *,
    max_workers: int,
) -> list[R]:
    """Apply ``func(index, item)`` across ``items`` concurrently; return results in
    **input order**.

    - With ``max_workers <= 1`` or a single item, the calls run one after another in
      the calling thread, so an interrupt reaches the call directly.
    - Otherwise up to ``min(max_workers, len(items))`` calls run at once.
    - If calls raise, the lowest-indexed failure propagates once every call already
      started has finished, and calls not yet started are cancelled.

    ``func`` receives the item's index so a caller can tag its work (e.g. the
    log ``kind`` per document) without threading position through the result.
    """
    if max_workers <= 1 or len(items) <= 1:
        return [func(i, item) for i, item in enumerate(items)]
    failed = Event()
    failure_lock = Lock()
    first_failure = len(items)

    def call(i: int, item: T) -> R | None:
        nonlocal first_failure
        # Earlier indices are already off the FIFO queue, but their threads may
        # have been descheduled. Let them finish so map can raise in input order.
        if failed.is_set() and i > first_failure:
            return None
        try:
            return func(i, item)
        except BaseException:
            with failure_lock:
                first_failure = min(first_failure, i)
                failed.set()
            raise

    with ThreadPoolExecutor(max_workers=min(max_workers, len(items))) as ex:
        # A skipped call implies map raises, so no placeholder can reach the caller.
        return cast(list[R], list(ex.map(call, range(len(items)), items)))
