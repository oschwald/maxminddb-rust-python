from __future__ import annotations

import ctypes
import gc
import sys
from collections import Counter, deque
from concurrent.futures import ThreadPoolExecutor
from functools import partial
from itertools import chain, islice
from pathlib import Path
from threading import Barrier, Event, Thread
from time import perf_counter, sleep
from typing import TYPE_CHECKING

import pytest

import maxminddb_rust

from .decode_error_test import (
    TRUE,
    array,
    database,
    long_search_database,
    mixed_record_database,
    string,
)

if TYPE_CHECKING:
    import io
    from collections.abc import Callable, Iterator

GIL_ENABLED = getattr(sys, "_is_gil_enabled", lambda: True)()
# Without the GIL, only the operating system decides when another thread runs.
needs_gil = pytest.mark.skipif(not GIL_ENABLED, reason="needs the GIL")

DATA_DIR = Path(__file__).parent / "data" / "test-data"
CITY_DB = DATA_DIR / "GeoIP2-City-Test.mmdb"


def test_shared_reader_concurrent_lookup_paths_and_iteration() -> None:
    reader = maxminddb_rust.open_database(CITY_DB)
    start = Barrier(8)
    ips = ["81.2.69.142", "1.1.1.1", "2001:220::"]
    path = ("country", "iso_code")

    def worker(worker_id: int) -> int:
        start.wait(timeout=10)
        operations = 0
        for index in range(200):
            ip = ips[(worker_id + index) % len(ips)]
            reader.get(ip)
            reader.get_path(ip, path)
            reader.get_many(ips)
            reader.get_many_path(ips, path)
            operations += 4
            if index % 50 == 0:
                operations += sum(1 for _ in islice(reader, 3))
        return operations

    try:
        with ThreadPoolExecutor(max_workers=8) as executor:
            operations = list(executor.map(worker, range(8)))
    finally:
        reader.close()

    assert sum(operations) > 0


def test_close_during_concurrent_lookups_only_reports_closed_reader() -> None:
    reader = maxminddb_rust.open_database(CITY_DB)
    start = Barrier(5)
    stop = Event()
    path = ("country", "iso_code")
    expected_error = "Attempt to read from a closed MaxMind DB."

    def worker() -> int:
        start.wait(timeout=10)
        operations = 0
        while not stop.is_set():
            try:
                reader.get("81.2.69.142")
                reader.get_path("81.2.69.142", path)
                operations += 2
            except ValueError as exc:  # noqa: PERF203 - Closing races with each read.
                if str(exc) != expected_error:
                    raise
                stop.set()
        return operations

    with ThreadPoolExecutor(max_workers=4) as executor:
        futures = [executor.submit(worker) for _ in range(4)]
        start.wait(timeout=10)
        sleep(0.01)
        reader.close()
        stop.set()
        operations = [future.result() for future in futures]

    assert reader.closed
    assert sum(operations) > 0


def test_threads_can_share_one_iterator() -> None:
    reader = maxminddb_rust.open_database(CITY_DB)
    threads = 8

    def worker(start: Barrier, iterator: Iterator[tuple[object, object]]) -> list[str]:
        start.wait(timeout=10)
        return [str(network) for network, _ in iterator]

    try:
        expected = Counter(str(network) for network, _ in reader)
        # Several rounds, so the threads overlap on free-threaded builds.
        for _ in range(10):
            iterator = iter(reader)
            start = Barrier(threads)
            with ThreadPoolExecutor(max_workers=threads) as executor:
                futures = [
                    executor.submit(worker, start, iterator) for _ in range(threads)
                ]
                networks = [future.result() for future in futures]

            # Each network was returned to exactly one thread.
            assert Counter(chain.from_iterable(networks)) == expected
    finally:
        reader.close()


@needs_gil
@pytest.mark.parametrize(
    ("make_db", "consume"),
    [
        # The search visits 2**26 nodes, which takes a few hundred milliseconds.
        (partial(long_search_database, 0, 27), next),
        # C-level iteration over 2**20 networks runs no Python code between items.
        (partial(database, TRUE, node_count=20), list),
    ],
    ids=["long-search", "many-networks"],
)
def test_other_threads_run_during_iteration(
    make_db: Callable[[], io.BytesIO],
    consume: Callable[[Iterator[tuple[object, object]]], object],
) -> None:
    with maxminddb_rust.open_database(make_db()) as reader:
        iterator = iter(reader)
        ticks_during = _ticks_during(lambda: consume(iterator))

    minimum_ticks = 3
    assert ticks_during >= minimum_ticks


@needs_gil
def test_other_threads_run_with_larger_switch_interval() -> None:
    previous = sys.getswitchinterval()
    sys.setswitchinterval(0.02)
    try:
        with maxminddb_rust.open_database(long_search_database(0, 27)) as reader:
            iterator = iter(reader)
            ticks_during = _ticks_during(lambda: next(iterator))
    finally:
        sys.setswitchinterval(previous)

    minimum_ticks = 2
    assert ticks_during >= minimum_ticks


@needs_gil
def test_other_threads_run_during_for_loop_with_larger_switch_interval() -> None:
    previous = sys.getswitchinterval()
    sys.setswitchinterval(0.02)
    try:
        with maxminddb_rust.open_database(database(TRUE, node_count=20)) as reader:
            iterator = iter(reader)

            def drain() -> None:
                for _ in iterator:
                    pass

            ticks_during = _ticks_during(drain)
    finally:
        sys.setswitchinterval(previous)

    minimum_ticks = 2
    assert ticks_during >= minimum_ticks


@needs_gil
@pytest.mark.skipif(sys.platform != "linux", reason="uses Linux PR_SET_TIMERSLACK")
def test_other_threads_run_with_late_timers() -> None:
    started = Event()
    stop = Event()
    ticks = 0
    prctl_result = -1

    def tick() -> None:
        nonlocal ticks, prctl_result
        libc = ctypes.CDLL(None, use_errno=True)
        # PR_SET_TIMERSLACK (29): add 12 ms of timer slack to simulate late
        # wakeups such as timer coalescing on macOS runners.
        prctl_result = libc.prctl(29, ctypes.c_ulong(12_000_000), 0, 0, 0)
        started.set()
        while not stop.wait(0.001):
            ticks += 1

    with maxminddb_rust.open_database(long_search_database(0, 27)) as reader:
        iterator = iter(reader)
        thread = Thread(target=tick)
        thread.start()
        try:
            started.wait()
            ticks_before = ticks
            next(iterator)
            ticks_during = ticks - ticks_before
        finally:
            stop.set()
            thread.join()

    assert prctl_result == 0
    minimum_ticks = 5
    assert ticks_during >= minimum_ticks


@needs_gil
def test_other_threads_run_while_two_threads_iterate() -> None:
    # The iterating threads must not hand the GIL only to each other.
    with maxminddb_rust.open_database(long_search_database(4, 25)) as reader:
        iterator = iter(reader)

        def drain_in_two_threads() -> None:
            with ThreadPoolExecutor(max_workers=2) as executor:
                list(executor.map(list, [iterator, iterator]))

        ticks_during = _ticks_during(drain_in_two_threads)

    minimum_ticks = 15
    assert ticks_during >= minimum_ticks


@needs_gil
def test_other_threads_run_while_large_records_are_decoded() -> None:
    # Decoding a few of them takes as long as a wait for the GIL.
    # Three levels of arrays hold 54,000 values.
    record = array(*[array(*[array(*[TRUE] * 10)] * 27)] * 200)
    with maxminddb_rust.open_database(database(record, node_count=10)) as reader:
        iterator = iter(reader)
        ticks_during = _ticks_during(lambda: deque(iterator, maxlen=0))

    minimum_ticks = 6
    assert ticks_during >= minimum_ticks


@needs_gil
def test_other_threads_run_while_small_and_large_records_are_mixed() -> None:
    # A run of small records must not hide the time spent on the large ones.
    large = array(*[array(*[string("x")] * 250)] * 230)
    maximum_seconds_per_tick = 0.017

    def ticks_often(reader: maxminddb_rust.Reader) -> bool:
        start = perf_counter()
        ticks_during = _ticks_during(lambda: deque(reader, maxlen=0))
        duration = perf_counter() - start
        return duration < ticks_during * maximum_seconds_per_tick

    with maxminddb_rust.open_database(mixed_record_database(TRUE, large)) as reader:
        # Other processes can delay a round, so one good round is enough.
        assert any(ticks_often(reader) for _ in range(5))


def test_many_iterators_in_one_thread_share_gil_releases() -> None:
    iterator_count = 100
    with maxminddb_rust.open_database(database(TRUE, node_count=14)) as reader:

        def drain_all(*, together: bool) -> float:
            iterators = [iter(reader) for _ in range(iterator_count)]
            start = perf_counter()
            deque(
                zip(*iterators, strict=True) if together else chain(*iterators),
                maxlen=0,
            )
            return perf_counter() - start

        one_by_one = drain_all(together=False)
        maximum_ratio = 5
        assert drain_all(together=True) < one_by_one * maximum_ratio


@pytest.mark.skipif(sys.platform != "linux", reason="uses Linux PR_SET_TIMERSLACK")
def test_late_timers_do_not_slow_iteration() -> None:
    def drain(timer_slack_ms: int) -> float:
        libc = ctypes.CDLL(None, use_errno=True)
        # PR_SET_TIMERSLACK (29) applies to this worker thread only.
        assert libc.prctl(29, ctypes.c_ulong(timer_slack_ms * 1_000_000), 0, 0, 0) == 0
        start = perf_counter()
        deque(reader, maxlen=0)
        return perf_counter() - start

    with (
        maxminddb_rust.open_database(database(TRUE, node_count=20)) as reader,
        ThreadPoolExecutor(max_workers=1) as executor,
    ):
        normal = executor.submit(drain, 1).result()
        maximum_ratio = 4
        assert executor.submit(drain, 100).result() < normal * maximum_ratio


@pytest.mark.skipif(GIL_ENABLED, reason="needs a disabled GIL")
def test_garbage_collection_runs_with_large_switch_interval() -> None:
    previous = sys.getswitchinterval()
    sys.setswitchinterval(10.0)
    try:
        with maxminddb_rust.open_database(long_search_database(0, 27)) as reader:
            assert any(_collects_during_search(reader) for _ in range(5))
    finally:
        sys.setswitchinterval(previous)


def _collects_during_search(reader: maxminddb_rust.Reader) -> bool:
    thread = Thread(target=next, args=(iter(reader),))
    start = perf_counter()
    thread.start()
    sleep(0.02)
    collection_start = perf_counter()
    gc.collect()
    collection_time = perf_counter() - collection_start
    thread.join()
    # A collection that waits for the search takes almost as long as the search.
    return collection_time < (perf_counter() - start) / 2


@needs_gil
def test_idle_thread_keeps_gil_for_next_network() -> None:
    # Idle time must not count toward the next GIL release.
    stop = Event()

    def spin() -> None:
        while not stop.is_set():
            pass

    # A release makes the thread wait for a switch interval of 5 ms.
    maximum_seconds = 0.002

    def next_is_fast(iterator: Iterator[tuple[object, object]]) -> bool:
        sleep(0.02)
        start = perf_counter()
        next(iterator)
        return perf_counter() - start < maximum_seconds

    with maxminddb_rust.open_database(database(TRUE, node_count=10)) as reader:
        iterator = iter(reader)
        thread = Thread(target=spin)
        thread.start()
        try:
            # Other processes can delay a call, so one good round is enough.
            assert any(
                all(next_is_fast(iterator) for _ in range(20)) for _ in range(10)
            )
        finally:
            stop.set()
            thread.join()


def test_threads_can_share_one_iterator_during_long_searches() -> None:
    threads = 4

    def worker(start: Barrier, iterator: Iterator[tuple[object, object]]) -> list[str]:
        start.wait(timeout=10)
        return [str(network) for network, _ in iterator]

    with maxminddb_rust.open_database(long_search_database(8, 17)) as reader:
        expected = Counter(str(network) for network, _ in reader)
        iterator = iter(reader)
        start = Barrier(threads)
        with ThreadPoolExecutor(max_workers=threads) as executor:
            futures = [executor.submit(worker, start, iterator) for _ in range(threads)]
            networks = [future.result() for future in futures]

    assert Counter(chain.from_iterable(networks)) == expected


def _ticks_during(action: Callable[[], object]) -> int:
    started = Event()
    stop = Event()
    ticks = 0

    def tick() -> None:
        nonlocal ticks
        while not stop.wait(0.001):
            ticks += 1
            started.set()

    thread = Thread(target=tick)
    thread.start()
    try:
        started.wait()
        ticks_before = ticks
        action()
        return ticks - ticks_before
    finally:
        stop.set()
        thread.join()
