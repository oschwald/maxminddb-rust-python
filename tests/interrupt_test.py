from __future__ import annotations

import functools
import itertools
import signal
import sys
import threading
from ipaddress import ip_address
from pathlib import Path
from typing import TYPE_CHECKING

import pytest

import maxminddb_rust

from .decode_error_test import TRUE, database, long_search_database

if TYPE_CHECKING:
    import io
    from collections.abc import Callable, Iterable, Iterator
    from types import FrameType

DB_PATH = Path(__file__).parent / "data" / "test-data" / "GeoIP2-City-Test.mmdb"

# Enough addresses, each a database hit that decodes a record, that the batch
# runs for seconds without signal checks. A timer can fire tens of
# milliseconds late on a busy CI runner, so a fast batch could finish first.
BATCH_SIZE = 2_000_000
BATCH_IP = "81.2.69.142"

pytestmark = pytest.mark.skipif(
    not hasattr(signal, "setitimer"), reason="needs signal.setitimer"
)


class _AlarmError(Exception):
    pass


def _raise_alarm(_signum: int, _frame: FrameType | None) -> None:
    raise _AlarmError


def _get_many(reader: maxminddb_rust.Reader, ips: Iterable[object]) -> object:
    return reader.get_many(ips)  # type: ignore[arg-type]


def _get_many_path(reader: maxminddb_rust.Reader, ips: Iterable[object]) -> object:
    return reader.get_many_path(ips, ("subdivisions",))  # type: ignore[arg-type]


@pytest.mark.parametrize("method", [_get_many, _get_many_path])
@pytest.mark.parametrize("container", [list, tuple, iter])
def test_batch_lookup_handles_signal_before_it_finishes(
    method: Callable[[maxminddb_rust.Reader, Iterable[object]], object],
    container: Callable[[list[object]], Iterable[object]],
) -> None:
    started: list[bool] = []
    address = int(ip_address("1.1.1.1"))

    def start_timer(_self: object) -> int:
        # The first address starts the timer, so it fires during the batch.
        started.append(True)
        signal.setitimer(signal.ITIMER_REAL, 0.01)
        return address

    # The last address counts its lookups without running Python code, which
    # would handle the signal itself. `next(counter, self)` returns the next
    # count, an IPv4 address as an int.
    counter = itertools.count(address)
    first_type = type("IPv4Address", (), {"_ip": property(start_timer)})
    last_type = type(
        "IPv4Address", (), {"_ip": property(functools.partial(next, counter))}
    )
    ips: list[object] = [first_type()]
    ips.extend([BATCH_IP] * BATCH_SIZE)
    ips.append(last_type())
    batch = container(ips)

    previous = signal.signal(signal.SIGALRM, _raise_alarm)
    try:
        with (
            maxminddb_rust.open_database(DB_PATH) as reader,
            pytest.raises(_AlarmError),
        ):
            method(reader, batch)
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        signal.signal(signal.SIGALRM, previous)

    # The batch started and stopped before the last address.
    assert started == [True]
    assert next(counter) == address


@pytest.fixture
def set_alarm() -> Iterator[Callable[[Callable[..., None]], None]]:
    """Return a function that runs a signal handler 10 ms later."""
    previous = signal.getsignal(signal.SIGALRM)

    def start_timer(handler: Callable[..., None]) -> None:
        signal.signal(signal.SIGALRM, handler)
        signal.setitimer(signal.ITIMER_REAL, 0.01)

    yield start_timer
    signal.setitimer(signal.ITIMER_REAL, 0)
    signal.signal(signal.SIGALRM, previous)


def test_signal_interrupts_long_search(
    set_alarm: Callable[[Callable[..., None]], None],
) -> None:
    # The search visits 2**26 nodes, which takes a few hundred milliseconds.
    with maxminddb_rust.open_database(long_search_database(0, 27)) as reader:
        iterator = iter(reader)

        def search() -> None:
            set_alarm(_raise_alarm)
            next(iterator)

        with pytest.raises(_AlarmError):
            search()

        # The search stopped before it found the network, and it can continue.
        assert [str(network) for network, _ in iterator] == ["128.0.0.0/1"]


def test_signal_interrupts_shared_iterator_during_long_search(
    set_alarm: Callable[[Callable[..., None]], None],
) -> None:
    # Worker threads sharing the iterator must not consume the main thread's
    # signal-check window.
    worker_started = threading.Event()
    worker_done = threading.Event()
    worker_items: list[str] = []

    with maxminddb_rust.open_database(long_search_database(0, 27)) as reader:
        iterator = iter(reader)

        def worker() -> None:
            worker_started.set()
            worker_items.extend(str(network) for network, _ in iterator)
            worker_done.set()

        thread = threading.Thread(target=worker)
        thread.start()
        try:
            worker_started.wait()
            set_alarm(_raise_alarm)
            with pytest.raises(_AlarmError):
                next(iterator)
            assert not worker_done.is_set()
        finally:
            thread.join()

        assert worker_items == ["128.0.0.0/1"]


def test_signal_interrupts_long_search_with_large_switch_interval(
    set_alarm: Callable[[Callable[..., None]], None],
) -> None:
    # Signal checks stay at 8 ms even when the GIL switch interval is large.
    previous = sys.getswitchinterval()
    sys.setswitchinterval(10.0)
    try:
        with maxminddb_rust.open_database(long_search_database(0, 27)) as reader:
            iterator = iter(reader)
            set_alarm(_raise_alarm)
            with pytest.raises(_AlarmError):
                next(iterator)
            assert [str(network) for network, _ in iterator] == ["128.0.0.0/1"]
    finally:
        sys.setswitchinterval(previous)


@pytest.mark.parametrize(
    ("make_db", "count"),
    [
        (functools.partial(database, TRUE, node_count=20), 2**20),
        (functools.partial(long_search_database, 10, 17), 2**10),
    ],
    ids=["many-networks", "long-searches"],
)
@pytest.mark.parametrize("raises", [True, False], ids=["raises", "uses-iterator"])
def test_signal_handler_runs_during_iteration_from_c(
    make_db: Callable[[], io.BytesIO],
    count: int,
    raises: bool,  # noqa: FBT001 - A test parameter.
    set_alarm: Callable[[Callable[..., None]], None],
) -> None:
    with maxminddb_rust.open_database(make_db()) as reader:
        iterator = iter(reader)
        items: list[tuple[object, object]] = []
        count_at_signal: list[int] = []

        def handler(_signum: int, _frame: FrameType | None) -> None:
            count_at_signal.append(len(items))
            items.append(next(iterator))
            if raises:
                raise _AlarmError

        def consume() -> None:
            # Arm inside list(map(...)) so the C loop is already running. The
            # rest of the pass runs no Python code between networks.
            arm: Iterator[tuple[object, object]] = iter(
                functools.partial(set_alarm, handler), None
            )
            list(map(items.append, itertools.chain(arm, iterator)))

        if raises:
            with pytest.raises(_AlarmError):
                consume()
            assert len(items) < count
            items.extend(iterator)
        else:
            consume()

        assert count_at_signal[0] < count
        # No network was lost or returned twice.
        networks = {network for network, _ in items}
        assert len(networks) == len(items) == count
