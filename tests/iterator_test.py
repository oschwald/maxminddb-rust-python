from __future__ import annotations

import functools
import ipaddress
import subprocess
import sys
from pathlib import Path
from typing import TYPE_CHECKING
from unittest import mock

import pytest

import maxminddb_rust

from .decode_error_test import TRUE, database

if TYPE_CHECKING:
    from collections.abc import Callable


def test_iterator_networks_preserve_hosts_behavior() -> None:
    db_path = (
        Path(__file__).parent / "data" / "test-data" / "MaxMind-DB-test-mixed-24.mmdb"
    )
    with maxminddb_rust.open_database(db_path) as reader:
        for net, _ in reader:
            expected = ipaddress.ip_network((int(net.network_address), net.prefixlen))
            assert net == expected
            assert net.netmask is expected.netmask
            assert str(net) == str(expected)
            assert type(net.hosts()) is type(expected.hosts())
            assert list(net.hosts()) == list(expected.hosts())
    # The network check must not leave a module behind.
    assert not [name for name in sys.modules if "network_check" in name]


def test_iterator_uses_constructors_when_ipaddress_internals_differ(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    db_path = (
        Path(__file__).parent / "data" / "test-data" / "MaxMind-DB-test-mixed-24.mmdb"
    )
    with maxminddb_rust.open_database(db_path) as reader:
        # Iterate once first. A later patch must still apply to new iterators.
        assert not any(hasattr(net, "extra") for net, _ in reader)

        for cls in (ipaddress.IPv4Network, ipaddress.IPv6Network):

            def patched(
                self: object,
                *args: object,
                _orig: Callable[..., None] = cls.__init__,
                **kwargs: object,
            ) -> None:
                _orig(self, *args, **kwargs)
                self.extra = "set by __init__"  # type: ignore[attr-defined]

            monkeypatch.setattr(cls, "__init__", patched)

        nets = [net for net, _ in reader]
        assert nets
        assert all(net.extra == "set by __init__" for net in nets)

        monkeypatch.undo()
        assert not any(hasattr(net, "extra") for net, _ in reader)


def test_iterator_keeps_address_state_set_by_init(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class TaggedAddress(ipaddress.IPv4Address):
        def __init__(self, address: object) -> None:
            super().__init__(address)  # type: ignore[arg-type]
            self.tag = "set by __init__"

    monkeypatch.setattr(ipaddress, "IPv4Address", TaggedAddress)
    db_path = (
        Path(__file__).parent / "data" / "test-data" / "MaxMind-DB-test-ipv4-24.mmdb"
    )
    with maxminddb_rust.open_database(db_path) as reader:
        nets = [net for net, _ in reader]
    assert nets
    assert all(net.network_address.tag == "set by __init__" for net in nets)


def test_iterator_keeps_slot_state_set_by_init(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # vars() does not show slots, so the network check must read them. Python
    # stores a private slot under its mangled name.
    class PublicSlotNetwork(ipaddress.IPv4Network):
        __slots__ = ("tag",)

        def __init__(self, address: object, strict: bool = True) -> None:  # noqa: FBT001, FBT002 - Matches the stdlib signature.
            super().__init__(address, strict)  # type: ignore[arg-type]
            self.tag = "set by __init__"

        def get_tag(self) -> str:
            return self.tag

    class PrivateSlotNetwork(ipaddress.IPv4Network):
        __slots__ = ("__tag",)

        def __init__(self, address: object, strict: bool = True) -> None:  # noqa: FBT001, FBT002 - Matches the stdlib signature.
            super().__init__(address, strict)  # type: ignore[arg-type]
            self.__tag = "set by __init__"

        def get_tag(self) -> str:
            return self.__tag

    db_path = (
        Path(__file__).parent / "data" / "test-data" / "MaxMind-DB-test-ipv4-24.mmdb"
    )
    for cls in (PublicSlotNetwork, PrivateSlotNetwork):
        monkeypatch.setattr(ipaddress, "IPv4Network", cls)
        with maxminddb_rust.open_database(db_path) as reader:
            nets = [net for net, _ in reader]
        assert nets
        assert all(net.get_tag() == "set by __init__" for net in nets)


def test_iterator_uses_constructors_when_a_sample_fails(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # The constructor rejects a /32, which the network check builds. Iterating
    # a database with no /32 networks must still work.
    class NoHostNetwork(ipaddress.IPv4Network):
        def __init__(self, address: object, strict: bool = True) -> None:  # noqa: FBT001, FBT002 - Matches the stdlib signature.
            if isinstance(address, tuple) and address[1] == ipaddress.IPV4LENGTH:
                msg = "no /32 networks"
                raise ValueError(msg)
            super().__init__(address, strict)  # type: ignore[arg-type]

    monkeypatch.setattr(ipaddress, "IPv4Network", NoHostNetwork)
    db_path = (
        Path(__file__).parent / "data" / "test-data" / "MaxMind-DB-test-ipv6-24.mmdb"
    )
    with maxminddb_rust.open_database(db_path) as reader:
        nets = [net for net, _ in reader]
    assert nets


def test_iterator_keeps_state_set_for_one_prefix_length(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # The samples have no /28 network, so only the constructor check sees this
    # patch. functools.wraps must not hide it.
    original = ipaddress.IPv4Network.__init__

    @functools.wraps(original)
    def patched(self: ipaddress.IPv4Network, *args: object, **kwargs: object) -> None:
        original(self, *args, **kwargs)  # type: ignore[arg-type]
        if self.prefixlen == 28:  # noqa: PLR2004 - The /28 in the database.
            self.tag = "set by __init__"  # type: ignore[attr-defined]

    monkeypatch.setattr(ipaddress.IPv4Network, "__init__", patched)
    db_path = (
        Path(__file__).parent / "data" / "test-data" / "MaxMind-DB-test-ipv4-24.mmdb"
    )
    with maxminddb_rust.open_database(db_path) as reader:
        tagged = [net for net, _ in reader if net.prefixlen == 28]  # noqa: PLR2004
    assert tagged
    assert all(net.tag == "set by __init__" for net in tagged)


def test_iterator_does_not_call_replacement_constructor_for_samples(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[object] = []

    class CountingNetwork(ipaddress.IPv4Network):
        def __init__(self, address: object, strict: bool = True) -> None:  # noqa: FBT001, FBT002 - Matches the stdlib signature.
            calls.append(address)
            super().__init__(address, strict)  # type: ignore[arg-type]

    monkeypatch.setattr(ipaddress, "IPv4Network", CountingNetwork)
    db_path = (
        Path(__file__).parent / "data" / "test-data" / "MaxMind-DB-test-ipv4-24.mmdb"
    )
    with maxminddb_rust.open_database(db_path) as reader:
        nets = [net for net, _ in reader]
    assert nets
    assert len(calls) == len(nets)


def test_iterator_calls_non_type_replacement(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # A test may replace a class with a callable that is not a type.
    replacement = mock.MagicMock()
    monkeypatch.setattr(ipaddress, "IPv4Network", replacement)
    db_path = (
        Path(__file__).parent / "data" / "test-data" / "MaxMind-DB-test-ipv4-24.mmdb"
    )
    with maxminddb_rust.open_database(db_path) as reader:
        nets = [net for net, _ in reader]
    assert nets
    assert all(net is replacement.return_value for net in nets)
    assert replacement.call_count == len(nets)


def test_iterator_uses_constructors_when_direct_construction_fails() -> None:
    # The constructors pass an address to __new__. Direct construction does not,
    # so it raises TypeError, and iteration must fall back to the constructors.
    code = """
import ipaddress
import sys

import maxminddb_rust

for cls in (ipaddress.IPv4Address, ipaddress.IPv6Address):
    cls.__new__ = staticmethod(lambda cls, address: object.__new__(cls))

with maxminddb_rust.open_database(sys.argv[1]) as reader:
    for net, _ in reader:
        expected = ipaddress.ip_network((int(net.network_address), net.prefixlen))
        assert net == expected
        assert str(net) == str(expected)
"""
    db_path = (
        Path(__file__).parent / "data" / "test-data" / "MaxMind-DB-test-mixed-24.mmdb"
    )
    subprocess.run(  # noqa: S603 - Fixed argument vector; no shell.
        [sys.executable, "-c", code, str(db_path)], check=True
    )


@pytest.mark.parametrize("error", [AttributeError, TypeError, ValueError])
def test_iterator_uses_constructors_when_network_check_raises(
    monkeypatch: pytest.MonkeyPatch, error: type[Exception]
) -> None:
    # These errors mean direct construction does not fit this Python, for
    # example if a later version drops the IPv6Address _scope_id slot. The
    # classes keep the stdlib constructors, so the error comes from a sample.
    def failing_hash(_self: object) -> int:
        msg = "mismatch"
        raise error(msg)

    monkeypatch.setattr(ipaddress.IPv6Network, "__hash__", failing_hash)
    db_path = (
        Path(__file__).parent / "data" / "test-data" / "MaxMind-DB-test-ipv6-24.mmdb"
    )
    with maxminddb_rust.open_database(db_path) as reader:
        nets = [net for net, _ in reader if net.prefixlen == net.max_prefixlen]
    assert nets
    # The constructors set hosts to a lambda. The direct path does not.
    assert all(net.hosts.__name__ == "<lambda>" for net in nets)


def test_iterator_propagates_unexpected_network_check_errors() -> None:
    # A RuntimeError is not a sign that the ipaddress internals differ. It must
    # propagate, and a later iterator must still use direct construction.
    code = """
import ipaddress
import sys

import maxminddb_rust

classes = (ipaddress.IPv4Network, ipaddress.IPv6Network)

def failing_hash(self):
    raise RuntimeError("unexpected failure")

for cls in classes:
    cls.__hash__ = failing_hash

with maxminddb_rust.open_database(sys.argv[1]) as reader:
    try:
        next(iter(reader))
    except RuntimeError as err:
        assert str(err) == "unexpected failure", err
    else:
        raise AssertionError("RuntimeError was not raised")

    for cls in classes:
        del cls.__hash__

    for net, _ in reader:
        if net.prefixlen == net.max_prefixlen:
            # The constructors set hosts to a lambda; the direct path does not.
            assert net.hosts.__name__ != "<lambda>", net.hosts
            break
    else:
        raise AssertionError("no single-host network found")
"""
    db_path = (
        Path(__file__).parent / "data" / "test-data" / "MaxMind-DB-test-ipv4-32.mmdb"
    )
    subprocess.run(  # noqa: S603 - Fixed argument vector; no shell.
        [sys.executable, "-c", code, str(db_path)], check=True
    )


def test_iterator_reentered_by_finalizer_raises_instead_of_hanging() -> None:
    # Before Python 3.12, decoding a record can run the garbage collector, and
    # a finalizer can call next() on the iterator that is decoding. That call
    # must raise RuntimeError rather than wait for its own thread. Later
    # versions run the collector between bytecodes, so the finalizer runs
    # outside the decode. A subprocess with a timeout reports a hang.
    code = """
import gc
import sys

import maxminddb_rust

with maxminddb_rust.open_database(sys.argv[1]) as reader:
    expected = [str(net) for net, _ in reader]
    iterator = iter(reader)
    networks = []
    errors = []

    class Cycle:
        def __init__(self):
            self.cycle = self

        def __del__(self):
            try:
                networks.append(str(next(iterator)[0]))
            except StopIteration:
                pass
            except RuntimeError as err:
                errors.append(str(err))
            if len(networks) + len(errors) < 50:
                Cycle()

    threshold = gc.get_threshold()
    gc.set_threshold(1)
    try:
        Cycle()
        for net, _ in iterator:
            networks.append(str(net))
    finally:
        gc.set_threshold(*threshold)

    assert sorted(networks) == sorted(expected)
    assert set(errors) <= {
        "ReaderIterator.__next__ called from code that runs while this thread "
        "is advancing a ReaderIterator"
    }
"""
    db_path = Path(__file__).parent / "data" / "test-data" / "GeoIP2-City-Test.mmdb"
    subprocess.run(  # noqa: S603 - Fixed argument vector; no shell.
        [sys.executable, "-c", code, str(db_path)], check=True, timeout=60
    )


def test_iterator_works_in_finalizer_during_shutdown() -> None:
    # Python clears the sys module before it runs this finalizer.
    code = """
import os
import sys
import time

import maxminddb_rust


class Drain:
    def __init__(self, iterator):
        self.iterator = iterator
        self.write = os.write

    def __del__(self):
        count = 0
        for _ in self.iterator:
            count += 1
        self.write(1, str(count).encode())


reader = maxminddb_rust.open_database(sys.argv[1])
print(len(list(reader)), flush=True)
sys.drain = Drain(iter(reader))
# Let the iterator become old enough to run signal handlers and other threads.
time.sleep(0.05)
"""
    db_path = Path(__file__).parent / "data" / "test-data" / "GeoIP2-City-Test.mmdb"
    result = subprocess.run(  # noqa: S603 - Fixed argument vector; no shell.
        [sys.executable, "-c", code, str(db_path)],
        capture_output=True,
        check=True,
        text=True,
        timeout=60,
    )
    assert not result.stderr
    expected, drained = result.stdout.splitlines()
    assert drained == expected


@pytest.mark.skipif(
    not getattr(sys, "_is_gil_enabled", lambda: True)(),
    reason="free-threaded Python blocks all imports before it runs the finalizer",
)
def test_iteration_can_start_in_finalizer_during_shutdown(tmp_path: Path) -> None:
    # Python blocks the import of sys before it clears the globals of __main__.
    # The finalizer is in another module, so its own globals still exist.
    (tmp_path / "drain.py").write_text("""
import os


class Drain:
    def __init__(self, reader):
        self.reader = reader
        self.write = os.write

    def __del__(self):
        count = 0
        for _ in self.reader:
            count += 1
        self.write(1, str(count).encode())
""")
    script = tmp_path / "main.py"
    script.write_text("""
import sys

import drain
import maxminddb_rust

reader = maxminddb_rust.open_database(sys.argv[1])
print(len(list(reader)), flush=True)
late = drain.Drain(reader)
""")
    db_path = Path(__file__).parent / "data" / "test-data" / "GeoIP2-City-Test.mmdb"
    result = subprocess.run(  # noqa: S603 - Fixed argument vector; no shell.
        [sys.executable, str(script), str(db_path)],
        capture_output=True,
        check=True,
        text=True,
        timeout=60,
    )
    assert not result.stderr
    expected, drained = result.stdout.splitlines()
    assert drained == expected


@pytest.mark.parametrize(
    "mode",
    [maxminddb_rust.MODE_MMAP, maxminddb_rust.MODE_MEMORY],
    ids=["mmap", "memory"],
)
@pytest.mark.parametrize(
    ("record", "statement"),
    [
        (None, "next(iterator)"),
        (None, "list(iterator)"),
        (None, "for _ in iterator: pass"),
        (TRUE, "for _ in iterator: pass"),
    ],
    ids=["next", "list", "for", "for-with-data"],
)
def test_iteration_of_shared_subtrees_is_limited(
    record: bytes | None, statement: str, mode: int, tmp_path: Path
) -> None:
    # The tree has 128 nodes and 2**128 networks. A call into the extension
    # that never returns also blocks Python signal handlers, so only a
    # subprocess with a timeout can report a hang.
    code = f"""
import sys

import maxminddb_rust

with maxminddb_rust.open_database(sys.argv[1], int(sys.argv[2])) as reader:
    iterator = iter(reader)
    try:
        {statement}
    except maxminddb_rust.InvalidDatabaseError as err:
        assert "visited too many search tree nodes" in str(err), err
    else:
        raise AssertionError("iteration ended without an error")
    assert next(iterator, None) is None
"""
    db_path = tmp_path / "shared-subtrees.mmdb"
    db_path.write_bytes(database(record, node_count=128, ip_version=6).getvalue())
    subprocess.run(  # noqa: S603 - Fixed argument vector; no shell.
        [sys.executable, "-c", code, str(db_path), str(int(mode))],
        check=True,
        timeout=60,
    )
