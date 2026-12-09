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
# The bad-data README says this database is valid for lookups only and gives
# the result of a lookup of each address. Its data section has bytes that no
# record or pointer refers to, so it is not checked by iteration.
POINTERS_TO_SCALARS = (
    DATA_DIR / "bad-data" / "libmaxminddb" / "libmaxminddb-pointers-to-scalars.mmdb"
)
POINTERS_TO_SCALARS_RECORDS: dict[str, object] = {
    "0.0.0.0": {"boolean": False, "uint16": 0, "array": [0]},  # noqa: S104 - An address to look up, not a bind address.
    "128.0.0.0": False,
    "192.0.0.0": 0,
    "64.0.0.0": None,
}
BAD_DATA_PATHS = sorted(
    set((DATA_DIR / "bad-data").rglob("*.mmdb"))
    - {
        *EMPTY_METADATA_PATHS,
        *VALID_DATA_SECTION_PATHS,
        UNREACHABLE_CORRUPTION,
        POINTERS_TO_SCALARS,
    }
)
# The bad-data README says these databases open but a lookup of the address
# fails. Each entry gives the address and the error the Rust crate gives as the
# cause. The last one's record points at the metadata marker, and the README
# asks for a search tree error, not a decode error: the crate rejects the
# record before it decodes anything.
LOOKUP_FAILURES = {
    "libmaxminddb-data-section-truncated-size.mmdb": (
        "1.2.3.4",
        "unexpected end of buffer",
    ),
    "libmaxminddb-data-extends-into-metadata-marker.mmdb": (
        "1.2.3.4",
        "bytes of size 3",
    ),
    "libmaxminddb-pointer-into-metadata.mmdb": ("1.2.3.4", "unexpected end of buffer"),
    "libmaxminddb-boolean-size-2.mmdb": ("1.2.3.4", "bool of size 2"),
    "libmaxminddb-record-points-at-metadata-marker.mmdb": (
        "128.0.0.1",
        "data pointer resolves to an invalid location",
    ),
}
# The bad-data README says readers should not open these databases. The value
# is the error the Rust crate gives as the cause.
OPEN_FAILURES = {
    "libmaxminddb-no-data-separator.mmdb": "search tree extends beyond the metadata",
    "libmaxminddb-short-data-separator.mmdb": (
        "search tree extends beyond the metadata"
    ),
    "libmaxminddb-no-search-tree.mmdb": "search tree extends beyond the metadata",
    "libmaxminddb-metadata-truncated-size.mmdb": "unexpected end of buffer",
    "libmaxminddb-non-string-description-key.mmdb": "expected string map key",
}
# The bad-data README says these databases open and a lookup finds a record
# that has a bad value: a type the spec doesn't define or deprecates, or a map
# key that isn't a string. Decoding the record should fail, and so should a
# path lookup of "after" that reads the bad value. The value is the error the
# Rust crate gives as the cause.
BAD_VALUES = {
    "libmaxminddb-extended-type-0.mmdb": "invalid extended type byte 0",
    "libmaxminddb-extended-type-9.mmdb": "unknown data type: 16",
    "libmaxminddb-container-type.mmdb": "unknown data type: 12",
    "libmaxminddb-end-marker-type.mmdb": "unknown data type: 13",
    "libmaxminddb-non-string-map-key.mmdb": "expected string map key",
    "libmaxminddb-non-string-bytes-map-key.mmdb": "expected string map key",
    "libmaxminddb-non-string-nested-map-key.mmdb": "expected string map key",
    "libmaxminddb-non-string-pointer-map-key.mmdb": "expected string map key",
}
# A path lookup of "after" skips the nested map. The README lets a reader
# either skip it without reading its keys and return "test", or check its keys
# and fail. The Rust crate skips it.
SKIPS_BAD_MAP_KEY = "libmaxminddb-non-string-nested-map-key.mmdb"
# Every lookup in this IPv4 database uses all 32 bits and still ends on a
# search node, so it should fail rather than report the address as not found.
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


@pytest.mark.parametrize("path", BAD_DATA_PATHS, ids=lambda path: path.name)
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


@pytest.mark.parametrize(
    ("name", "ip", "cause"),
    [(name, ip, cause) for name, (ip, cause) in LOOKUP_FAILURES.items()],
)
def test_lookup_of_bad_record_fails(name: str, ip: str, cause: str, mode: int) -> None:
    path = DATA_DIR / "bad-data" / "libmaxminddb" / name
    with (
        open_reader(path, mode) as reader,
        pytest.raises(
            maxminddb.InvalidDatabaseError,
            match="contains bad data",
        ) as excinfo,
    ):
        reader.get(ip)
    # The message is the same for every lookup error, so check the cause.
    assert cause in str(excinfo.value.__cause__)


@pytest.mark.parametrize(("name", "cause"), OPEN_FAILURES.items())
def test_open_of_bad_database_fails(name: str, cause: str, mode: int) -> None:
    path = DATA_DIR / "bad-data" / "libmaxminddb" / name
    with (
        pytest.raises(
            maxminddb.InvalidDatabaseError, match="valid MaxMind DB file"
        ) as excinfo,
        open_reader(path, mode),
    ):
        pass
    assert cause in str(excinfo.value.__cause__)


@pytest.mark.parametrize("ip", POINTERS_TO_SCALARS_RECORDS)
def test_pointers_to_scalars_lookups(ip: str, mode: int) -> None:
    expected = POINTERS_TO_SCALARS_RECORDS[ip]
    with open_reader(POINTERS_TO_SCALARS, mode) as reader:
        result = reader.get(ip)
    assert result == expected
    # False == 0, so compare the reprs too: a boolean must not read as a uint16.
    assert repr(result) == repr(expected)


@pytest.mark.parametrize(("name", "cause"), BAD_VALUES.items())
def test_decode_of_bad_value_fails(name: str, cause: str, mode: int) -> None:
    path = DATA_DIR / "bad-data" / "libmaxminddb" / name
    with (
        open_reader(path, mode) as reader,
        pytest.raises(maxminddb.InvalidDatabaseError) as excinfo,
    ):
        reader.get("1.1.1.1")
    assert cause in str(excinfo.value.__cause__)


@pytest.mark.parametrize(
    ("name", "cause"),
    [(name, cause) for name, cause in BAD_VALUES.items() if name != SKIPS_BAD_MAP_KEY],
)
def test_path_lookup_past_bad_value_fails(name: str, cause: str, mode: int) -> None:
    path = DATA_DIR / "bad-data" / "libmaxminddb" / name
    with (
        open_reader(path, mode) as reader,
        pytest.raises(maxminddb.InvalidDatabaseError) as excinfo,
    ):
        reader.get_path("1.1.1.1", ("after",))
    assert cause in str(excinfo.value.__cause__)


def test_path_lookup_past_skipped_bad_map_key(mode: int) -> None:
    path = DATA_DIR / "bad-data" / "libmaxminddb" / SKIPS_BAD_MAP_KEY
    error: maxminddb.InvalidDatabaseError | None = None
    with open_reader(path, mode) as reader:
        try:
            result = reader.get_path("1.1.1.1", ("after",))
        except maxminddb.InvalidDatabaseError as e:
            error = e
    if error is None:
        assert result == "test"
    else:
        assert BAD_VALUES[SKIPS_BAD_MAP_KEY] in str(error.__cause__)


@pytest.mark.parametrize("lookup_path", [("map",), ("map", "1")])
def test_path_lookup_of_bad_map_fails(lookup_path: tuple[str, ...], mode: int) -> None:
    # Returning the nested map decodes it, and matching a key in it reads the
    # keys, so either way the bad key must be caught.
    path = DATA_DIR / "bad-data" / "libmaxminddb" / SKIPS_BAD_MAP_KEY
    with (
        open_reader(path, mode) as reader,
        pytest.raises(maxminddb.InvalidDatabaseError) as excinfo,
    ):
        reader.get_path("1.1.1.1", lookup_path)
    assert BAD_VALUES[SKIPS_BAD_MAP_KEY] in str(excinfo.value.__cause__)


def test_open_of_major_version_3_reports_the_version(mode: int) -> None:
    # The README asks for an unsupported version error, not invalid data, so
    # the version check has to come before the bad value in the metadata.
    path = DATA_DIR / "bad-data" / "libmaxminddb" / "libmaxminddb-major-version-3.mmdb"
    with (
        pytest.raises(maxminddb.InvalidDatabaseError) as excinfo,
        open_reader(path, mode),
    ):
        pass
    assert "binary_format_major_version" in str(excinfo.value.__cause__)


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
        pytest.raises(maxminddb.InvalidDatabaseError) as excinfo,
    ):
        getattr(reader, method)(*args)
    # The message is the same for every lookup error, so check the cause to
    # tell a search tree error from a decode error.
    assert "search tree" in str(excinfo.value.__cause__)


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
