from __future__ import annotations

from contextlib import contextmanager
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable, Iterator

import pytest

import maxminddb_rust as maxminddb

DATA_DIR = Path(__file__).parent / "data"
TEST_DATA_DIR = DATA_DIR / "test-data"
EMPTY_METADATA_PATHS = [
    DATA_DIR
    / "bad-data"
    / "libmaxminddb"
    / f"libmaxminddb-empty-{kind}-last-in-metadata.mmdb"
    for kind in ("array", "map")
]
# This fixture has corrupt, unreachable search-tree nodes. Detecting them needs
# the Rust crate's verify() API, which this Python binding does not expose.
UNREACHABLE_CORRUPTION = (
    DATA_DIR / "bad-data" / "libmaxminddb" / "libmaxminddb-corrupt-search-tree.mmdb"
)
# These databases test where the data section ends and are valid. The
# bad-data README gives the record a lookup of 1.2.3.4 should return.
VALID_DATA_SECTION_RECORDS: dict[str, object] = {
    "libmaxminddb-data-section-empty.mmdb": None,
    "libmaxminddb-data-section-1-byte.mmdb": {},
    "libmaxminddb-data-section-2-bytes.mmdb": "a",
    "libmaxminddb-data-ends-at-metadata-marker.mmdb": b"ab",
    "libmaxminddb-data-contains-metadata-marker.mmdb": b"\xab\xcd\xefMaxMind.com",
}
VALID_DATA_SECTION_PATHS = [
    DATA_DIR / "bad-data" / "libmaxminddb" / name for name in VALID_DATA_SECTION_RECORDS
]
BAD_DATA_PATHS = sorted(
    set((DATA_DIR / "bad-data").rglob("*.mmdb"))
    - {*EMPTY_METADATA_PATHS, *VALID_DATA_SECTION_PATHS, UNREACHABLE_CORRUPTION}
)
# The metadata must not repeat a key. The Rust crate rejects a repeated
# top-level key, but it keeps one value of a repeated language key in the
# description map. Strict, so the test fails once the crate rejects it.
REPEATED_DESCRIPTION_KEY = (
    DATA_DIR
    / "bad-data"
    / "libmaxminddb"
    / "libmaxminddb-repeated-description-key.mmdb"
)
# The bad-data README says these databases open but a lookup of the address
# fails. The last one's record points at the metadata marker. The README asks
# for a corrupt search tree error there, but this reader raises every lookup
# error with the official reader's bad-data message, as libmaxminddb before
# 1.14 does for a record that points outside the data section.
LOOKUP_FAILURES = {
    "libmaxminddb-data-section-truncated-size.mmdb": "1.2.3.4",
    "libmaxminddb-data-extends-into-metadata-marker.mmdb": "1.2.3.4",
    "libmaxminddb-pointer-into-metadata.mmdb": "1.2.3.4",
    "libmaxminddb-boolean-size-2.mmdb": "1.2.3.4",
    "libmaxminddb-record-points-at-metadata-marker.mmdb": "128.0.0.1",
}
# The bad-data README says readers should not open these databases.
OPEN_FAILURES = [
    "libmaxminddb-no-data-separator.mmdb",
    "libmaxminddb-short-data-separator.mmdb",
    "libmaxminddb-no-search-tree.mmdb",
    "libmaxminddb-metadata-truncated-size.mmdb",
]
# Every lookup in this IPv4 database uses all 32 bits and still ends on a
# search node, so it should fail. Iteration already fails, but the Rust crate's
# lookup reports the address as not found. Strict, so the test fails once the
# crate returns an error.
SEARCH_TREE_DEEPER_THAN_ADDRESS = (
    DATA_DIR
    / "bad-data"
    / "libmaxminddb"
    / "libmaxminddb-search-tree-deeper-than-address.mmdb"
)
IP = "1.2.3.4"


@pytest.fixture(
    params=[
        maxminddb.MODE_MMAP,
        maxminddb.MODE_MEMORY,
        maxminddb.MODE_FILE,
        maxminddb.MODE_FD,
    ],
    ids=["mmap", "memory", "file", "fd"],
)
def mode(request: pytest.FixtureRequest) -> int:
    return request.param


@contextmanager
def open_reader(path: Path, mode: int) -> Iterator[maxminddb.Reader]:
    if mode == maxminddb.MODE_FD:
        with path.open("rb") as database:
            reader = maxminddb.open_database(database, mode)
    else:
        reader = maxminddb.open_database(path, mode)
    with reader:
        yield reader


def bad_data_param(path: Path) -> object:
    if path == REPEATED_DESCRIPTION_KEY:
        xfail = pytest.mark.xfail(
            strict=True,
            raises=pytest.fail.Exception,
            reason="The Rust crate accepts a repeated description key.",
        )
        return pytest.param(path, id=path.name, marks=xfail)
    return pytest.param(path, id=path.name)


@pytest.mark.parametrize("path", [bad_data_param(path) for path in BAD_DATA_PATHS])
def test_bad_data_corpus_raises_invalid_database_error(path: Path, mode: int) -> None:
    with pytest.raises(maxminddb.InvalidDatabaseError):
        read_bad_database(path, mode)


def read_bad_database(path: Path, mode: int) -> None:
    with open_reader(path, mode) as reader:
        for ip in ("1.1.1.1", "128.0.0.1", "163.254.149.39"):
            reader.get(ip)
        # Also exercise corruption outside the individual lookup paths.
        for _network, _record in reader:
            pass


@pytest.mark.parametrize("path", VALID_DATA_SECTION_PATHS, ids=lambda path: path.name)
def test_data_section_boundaries_are_valid(path: Path, mode: int) -> None:
    expected = VALID_DATA_SECTION_RECORDS[path.name]
    with open_reader(path, mode) as reader:
        assert reader.get(IP) == expected
        records = [record for _network, record in reader]
        if expected is None:
            assert records == []
        else:
            assert records
            assert all(record == expected for record in records)


@pytest.mark.parametrize(("name", "ip"), LOOKUP_FAILURES.items())
def test_lookup_of_bad_record_fails(name: str, ip: str, mode: int) -> None:
    path = DATA_DIR / "bad-data" / "libmaxminddb" / name
    with (
        open_reader(path, mode) as reader,
        pytest.raises(
            maxminddb.InvalidDatabaseError,
            match="contains bad data",
        ),
    ):
        reader.get(ip)


@pytest.mark.parametrize("name", OPEN_FAILURES)
def test_open_of_bad_database_fails(name: str, mode: int) -> None:
    path = DATA_DIR / "bad-data" / "libmaxminddb" / name
    with (
        pytest.raises(maxminddb.InvalidDatabaseError, match="valid MaxMind DB file"),
        open_reader(path, mode),
    ):
        pass


@pytest.mark.xfail(
    strict=True,
    raises=pytest.fail.Exception,
    reason="The Rust crate reports a lookup that ends on a search node as not found.",
)
@pytest.mark.parametrize(
    "method", ["get", "get_with_prefix_len", "get_path", "get_many", "get_many_path"]
)
@pytest.mark.parametrize("ip", ["1.2.3.4", "128.0.0.1"])
def test_search_tree_deeper_than_address_fails_lookup(
    method: str, ip: str, mode: int
) -> None:
    if method == "get_path":
        args: tuple[object, ...] = (ip, ())
    elif method == "get_many":
        args = ([ip],)
    elif method == "get_many_path":
        args = ([ip], ())
    else:
        args = (ip,)
    with (
        open_reader(SEARCH_TREE_DEEPER_THAN_ADDRESS, mode) as reader,
        pytest.raises(maxminddb.InvalidDatabaseError),
    ):
        getattr(reader, method)(*args)


@pytest.mark.parametrize("path", EMPTY_METADATA_PATHS, ids=lambda path: path.name)
def test_empty_containers_at_end_of_metadata_are_valid(path: Path, mode: int) -> None:
    with open_reader(path, mode) as reader:
        assert reader.metadata().description == {}
        assert reader.metadata().languages == []
        assert reader.get("1.1.1.1") == {"ip": "test"}


@pytest.mark.parametrize("limit", ["value", "payload"])
@pytest.mark.parametrize("method", ["get", "get_with_prefix_len", "get_path"])
def test_lookup_resource_limits(limit: str, method: str, mode: int) -> None:
    path = TEST_DATA_DIR / f"MaxMind-DB-test-decoder-{limit}-limit-over.mmdb"
    args = (IP, ()) if method == "get_path" else (IP,)
    with (
        open_reader(path, mode) as reader,
        pytest.raises(maxminddb.InvalidDatabaseError, match="bad data"),
    ):
        getattr(reader, method)(*args)


@pytest.mark.parametrize("limit", ["value", "payload"])
@pytest.mark.parametrize("method", ["get_many", "get_many_path"])
@pytest.mark.parametrize(
    "container", [list, tuple, iter], ids=["list", "tuple", "iterator"]
)
def test_batch_resource_limits(
    limit: str, method: str, container: Callable[[list[str]], Iterable[str]], mode: int
) -> None:
    path = TEST_DATA_DIR / f"MaxMind-DB-test-decoder-{limit}-limit-over.mmdb"
    ips = container([IP])
    args = (ips, ()) if method == "get_many_path" else (ips,)
    with (
        open_reader(path, mode) as reader,
        pytest.raises(maxminddb.InvalidDatabaseError, match="bad data"),
    ):
        getattr(reader, method)(*args)


@pytest.mark.parametrize("limit", ["value", "payload"])
def test_iteration_resource_limits(limit: str, mode: int) -> None:
    path = TEST_DATA_DIR / f"MaxMind-DB-test-decoder-{limit}-limit-over.mmdb"
    with (
        open_reader(path, mode) as reader,
        pytest.raises(maxminddb.InvalidDatabaseError, match="resource limit exceeded"),
    ):
        next(iter(reader))


@pytest.mark.parametrize(
    "limit", ["value-limit", "payload-limit", "value-limit-pointer-heavy"]
)
def test_records_at_resource_limits_remain_readable(limit: str, mode: int) -> None:
    path = TEST_DATA_DIR / f"MaxMind-DB-test-decoder-{limit}.mmdb"
    with open_reader(path, mode) as reader:
        expected = reader.get(IP)
        assert expected is not None
        if limit == "value-limit":
            assert expected == [0] * 65535
        elif limit == "payload-limit":
            assert len(expected) == len([65535] * 32 + [32])
            assert sum(map(len, expected)) == 2 << 20
        # Each call and each record in a batch gets its own decoding budget.
        assert reader.get_path(IP, ()) == expected
        assert reader.get_many([IP, IP]) == [expected, expected]
        assert reader.get_many_path([IP, IP], ()) == [expected, expected]
        assert next(iter(reader))[1] == expected


@pytest.mark.parametrize("method", ["get_path", "get_many_path"])
def test_path_navigation_shares_payload_budget(method: str, mode: int) -> None:
    path = TEST_DATA_DIR / "MaxMind-DB-test-decode-path-shared-budget.mmdb"
    ip_arg = [IP] if method == "get_many_path" else IP
    with (
        open_reader(path, mode) as reader,
        pytest.raises(maxminddb.InvalidDatabaseError, match="bad data"),
    ):
        getattr(reader, method)(ip_arg, ("target",))


def test_metadata_resource_limit(mode: int) -> None:
    path = TEST_DATA_DIR / "MaxMind-DB-test-metadata-payload-limit.mmdb"
    with (
        pytest.raises(maxminddb.InvalidDatabaseError, match="valid MaxMind DB file"),
        open_reader(path, mode),
    ):
        pass
