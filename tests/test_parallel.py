import threading
import time

import pytest

from r3trace.parallel import parallel_map

CALL_SECONDS = 0.01


@pytest.mark.parametrize(
    ("items", "max_workers", "results"),
    [
        ([], 4, []),
        ([1, 2, 3], 1, [(0, 1), (1, 2), (2, 3)]),
        (["a", "b", "c"], 2, [(0, "a"), (1, "b"), (2, "c")]),
        ([5], 8, [(0, 5)]),
    ],
)
def test_each_item_is_mapped_with_its_index_in_input_order(items, max_workers, results):
    assert parallel_map(lambda i, x: (i, x), items, max_workers=max_workers) == results


def test_results_keep_input_order_when_later_items_finish_first():
    def slow_first(i: int, x: int) -> int:
        time.sleep(0.01 * (3 - i))
        return x

    assert parallel_map(slow_first, [0, 1, 2], max_workers=3) == [0, 1, 2]


def test_an_items_exception_is_raised_from_the_map():
    def boom(i: int, x: int) -> int:
        if x == 2:
            raise RuntimeError("kaboom")
        return x

    with pytest.raises(RuntimeError, match="kaboom"):
        parallel_map(boom, [1, 2, 3], max_workers=3)


def test_calls_not_yet_started_when_one_fails_never_run():
    started = []

    def first_fails(i: int, x: int) -> int:
        started.append(i)
        if i == 0:
            raise RuntimeError("first")
        time.sleep(0.2)
        return x

    with pytest.raises(RuntimeError, match="first"):
        parallel_map(first_fails, list(range(10)), max_workers=2)
    assert len(started) < 10


def test_the_lowest_indexed_failure_is_the_one_raised():
    def fails(i: int, x: int) -> int:
        if i == 1:
            time.sleep(0.1)
            raise RuntimeError("item 1")
        if i == 3:
            raise RuntimeError("item 3")
        return x

    with pytest.raises(RuntimeError, match="item 1"):
        parallel_map(fails, list(range(5)), max_workers=5)


def test_a_failure_stops_the_queue_while_an_earlier_result_is_pending():
    started = []
    both_running = threading.Barrier(2, timeout=5)
    unexpected_work = threading.Event()

    def work(i, x):
        started.append(i)
        if i < 2:
            both_running.wait()
        if i == 0:
            unexpected_work.wait(0.2)
        elif i == 1:
            raise RuntimeError("second")
        else:
            unexpected_work.set()

    with pytest.raises(RuntimeError, match="second"):
        parallel_map(work, range(10), max_workers=2)
    assert sorted(started) == [0, 1]
