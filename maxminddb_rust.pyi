"""Type stubs for maxminddb_rust.

This module provides a high-performance alternative to the maxminddb Python package,
implemented in Rust using PyO3. It follows the maxminddb package's Reader API;
see the "Known differences" section of MIGRATION.md for where it differs.
"""

from collections.abc import Iterable, Iterator, Sequence
from enum import IntEnum
from ipaddress import IPv4Address, IPv4Network, IPv6Address, IPv6Network
from os import PathLike
from types import TracebackType
from typing import Any, Literal, Protocol, TypeAlias, final

class _SupportsRead(Protocol):
    def read(self, /) -> bytes: ...

_Database: TypeAlias = str | bytes | PathLike[str] | PathLike[bytes] | _SupportsRead

__all__ = [  # noqa: RUF022 - Match the extension export order.
    "Reader",
    "Metadata",
    "InvalidDatabaseError",
    "open_database",
    "Mode",
    "MODE_AUTO",
    "MODE_MMAP_EXT",
    "MODE_MMAP",
    "MODE_FILE",
    "MODE_MEMORY",
    "MODE_FD",
    "__version__",
]

__version__: str
"""The version of the maxminddb_rust package."""

class Mode(IntEnum):
    """Database open modes.

    These modes control how the MaxMind DB file is opened and read.
    """

    AUTO = 0
    MMAP_EXT = 1
    MMAP = 2
    FILE = 4
    MEMORY = 8
    FD = 16

# Mode constants
MODE_AUTO: Literal[Mode.AUTO]
MODE_MMAP_EXT: Literal[Mode.MMAP_EXT]
MODE_MMAP: Literal[Mode.MMAP]
MODE_FILE: Literal[Mode.FILE]
MODE_MEMORY: Literal[Mode.MEMORY]
MODE_FD: Literal[Mode.FD]

class InvalidDatabaseError(RuntimeError):
    """Exception raised when the MaxMind DB file is invalid or corrupt."""

@final
class Metadata:
    """Metadata about a MaxMind DB database."""

    binary_format_major_version: int
    """The major version number of the binary format used when creating the database."""

    binary_format_minor_version: int
    """The minor version number of the binary format used when creating the database."""

    build_epoch: int
    """The Unix epoch timestamp for when the database was built."""

    database_type: str
    """A string identifying the database type (e.g., 'GeoIP2-City',
    'GeoLite2-Country')."""

    ip_version: int
    """The IP version of the data in a database. A value of 4 means IPv4 only; 6
    supports both IPv4 and IPv6."""

    node_count: int
    """The number of nodes in the search tree."""

    record_size: int
    """The record size in bits (24, 28, or 32)."""

    @property
    def description(self) -> dict[str, str]:
        """A dictionary from locale codes to the database description in that locale."""

    @property
    def languages(self) -> list[str]:
        """List the locale codes supported by the database."""

    @property
    def node_byte_size(self) -> int:
        """The size of a node in bytes."""

    @property
    def search_tree_size(self) -> int:
        """The size of the search tree in bytes."""

@final
class Reader:
    """A MaxMind DB database reader.

    Provides methods to query IP address information from MaxMind DB files.
    Supports memory-mapped files (MODE_AUTO/MODE_MMAP/MODE_MMAP_EXT) and
    read-file modes (MODE_FILE/MODE_MEMORY/MODE_FD). MODE_AUTO memory-maps a
    path and reads a binary file object into memory, and MODE_MMAP_EXT uses
    the same Rust memory-mapped reader as MODE_MMAP.

    Iterating over a Reader raises InvalidDatabaseError if it finds corrupt
    data or visits too many search tree nodes. The iterator then stops.

    A crafted database of tens of megabytes can block one step for many
    seconds. Ctrl-C cannot interrupt that step, and other Python threads wait
    for it. On free-threaded Python, they can still wait, for example for a
    garbage collection. Iterate over an untrusted database in a separate
    process that you can stop.
    """

    def __new__(cls, database: _Database, mode: int = ...) -> Reader:
        """Open a Reader for a MaxMind DB file.

        Args:
            database: Path to the MaxMind DB file (str, bytes or os.PathLike),
                or a readable binary file object for MODE_AUTO or MODE_FD. Raw
                integer OS file descriptors are not accepted.
            mode: The mode to use when opening the database. Defaults to MODE_AUTO.

        Raises:
            FileNotFoundError: If the database file does not exist.
            OSError: If the database file cannot be opened, read or memory-mapped.
                OS errors set ``errno`` and ``filename``, so the subclass
                matches the cause, as with ``open()``.
            InvalidDatabaseError: If the file is not a valid MaxMind DB file.
            TypeError: If the database argument is not supported by the mode.
            ValueError: If an unsupported mode is specified.

        """

    @property
    def closed(self) -> bool:
        """True if the database has been closed, False otherwise."""

    def get(self, ip_address: str | IPv4Address | IPv6Address) -> Any | None:  # noqa: ANN401 - Records have database-defined shapes.
        """Query the database for information about an IP address.

        Args:
            ip_address: The IP address to look up. May be a string (e.g., '1.2.3.4')
                or an ipaddress.IPv4Address or ipaddress.IPv6Address object.

        Returns:
            The database record value for the IP address, or None if the address
            is not in the database.

        Raises:
            ValueError: If the database has been closed or the IP address is invalid.
            InvalidDatabaseError: If the database data is corrupt or invalid.

        """

    def get_with_prefix_len(
        self, ip_address: str | IPv4Address | IPv6Address
    ) -> tuple[Any | None, int]:
        """Look up an IP address and its network prefix length.

        Args:
            ip_address: The IP address to look up. May be a string (e.g., '1.2.3.4')
                or an ipaddress.IPv4Address or ipaddress.IPv6Address object.

        Returns:
            A tuple of (record, prefix_length) where record is the database
            record value (or None if not found), and prefix_length is an integer
            representing the network prefix length associated with the record.

        Raises:
            ValueError: If the database has been closed or the IP address is invalid.
            InvalidDatabaseError: If the database data is corrupt or invalid.

        """

    def get_path(
        self,
        ip_address: str | IPv4Address | IPv6Address,
        path: Sequence[str | int],
    ) -> Any | None:  # noqa: ANN401 - Records have database-defined shapes.
        """Query the database for a specific path within the record.

        This method is more efficient than get() when you only need a specific field
        (e.g., country code) from the record, as it avoids decoding the entire record.

        Args:
            ip_address: The IP address to look up.
            path: A sequence (tuple or list) of strings or integers
            representing the path to the data.

        Returns:
            The value at the specified path, or None if the IP address or
            path is not found.

        Example:
            >>> reader.get_path('8.8.8.8', ('country', 'iso_code'))
            'US'
            >>> reader.get_path('8.8.8.8', ('subdivisions', 0, 'iso_code'))
            'CA'

        """

    def get_many(
        self, ips: Iterable[str | IPv4Address | IPv6Address]
    ) -> list[Any | None]:
        """Query the database for multiple IP addresses in a single batch operation.

        This is an extension method not available in the original maxminddb module.
        It provides better performance than calling get() repeatedly by reducing
        call overhead. This method keeps the GIL for the duration of the batch.
        It runs signal handlers every few thousand addresses, so Ctrl-C can
        interrupt a large batch.

        Args:
            ips: An iterable of IP address strings or ipaddress objects to look up
                (e.g., ['1.2.3.4', '8.8.8.8']).

        Returns:
            A list of database record values for each IP address.
            Elements will be None for IP addresses not found in the database.
            The order of results matches the order of input IPs.

        Raises:
            ValueError: If the database has been closed or any IP address is invalid.
            InvalidDatabaseError: If the database data is corrupt or invalid.

        """

    def get_many_path(
        self,
        ips: Iterable[str | IPv4Address | IPv6Address],
        path: Sequence[str | int],
    ) -> list[Any | None]:
        """Query the database for a specific path for multiple IP addresses.

        This extension combines get_many() batching with get_path() selective
        decoding. It parses the path once and avoids decoding full records when
        only one field is needed. Like get_many(), it runs signal handlers every
        few thousand addresses.

        Args:
            ips: An iterable of IP address strings or ipaddress objects to look up
                (e.g., ['1.2.3.4', '8.8.8.8']).
            path: A sequence of strings or integers representing the path to the data.

        Returns:
            A list of values at the specified path. Elements will be None for IP
            addresses or paths not found in the database.

        Raises:
            ValueError: If the database has been closed or any IP address is invalid.
            InvalidDatabaseError: If the database data is corrupt or invalid.

        """

    def metadata(self) -> Metadata:
        """Get metadata about the MaxMind DB database.

        Returns:
            A Metadata object containing information about the database.

        Raises:
            OSError: If the database has been closed.

        """

    def close(self) -> None:
        """Close the database and release resources.

        Closes the MaxMind DB file handle and releases associated resources.
        After calling this method, attempting to call get() or other query
        methods will raise a ValueError.
        """

    def __enter__(self) -> Reader:
        """Enter the context manager (for use with 'with' statement).

        Returns:
            The Reader object itself.

        Raises:
            ValueError: If attempting to reopen a closed database.

        """

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc_val: BaseException | None,
        exc_tb: TracebackType | None,
    ) -> None:
        """Exit the context manager (for use with 'with' statement).

        Automatically closes the database when exiting the 'with' block.
        """

    def __iter__(
        self,
    ) -> Iterator[tuple[IPv4Network | IPv6Network, Any]]:
        """Iterate over all networks in the database.

        Returns an iterator that yields (network, data) tuples for all networks
        in the database. Networks are represented as ipaddress.IPv4Network or
        ipaddress.IPv6Network objects. Threads can share one iterator. Each
        network is then yielded to only one of them.

        A crafted database of tens of megabytes can block one step for many
        seconds. Ctrl-C cannot interrupt that step, and other Python threads wait
        for it. On free-threaded Python, they can still wait, for example for a
        garbage collection. Iterate over an untrusted database in a separate
        process that you can stop.

        Yields:
            Tuples of (network, record) for each entry in the database.

        Raises:
            ValueError: If the database has been closed.
            InvalidDatabaseError: If iteration finds corrupt data or visits too
                many search tree nodes. The iterator then stops.

        """

def open_database(database: _Database, mode: int = ...) -> Reader:
    """Open a MaxMind DB database file.

    Args:
        database: Path to the MaxMind DB file (str, bytes or os.PathLike), or a
            readable binary file object for MODE_AUTO or MODE_FD. Raw integer
            OS file descriptors are not accepted.
        mode: The mode to use when opening the database. Defaults to MODE_AUTO.
            Available modes:
            - MODE_AUTO (0): Memory-map a path, or read a file object into memory
            - MODE_MMAP (2): Use memory-mapped file I/O (default, best performance)
            - MODE_MMAP_EXT (1): Compatibility alias for the same Rust mmap
              reader as MODE_MMAP
            - MODE_FILE (4): Read the database file into memory
            - MODE_MEMORY (8): Load entire database into memory
            - MODE_FD (16): Read bytes from a file-like object into memory

    Returns:
        A Reader object that can be used to query the database.

    Raises:
        FileNotFoundError: If the database file does not exist.
        OSError: If the database file cannot be opened, read or memory-mapped.
            OS errors set ``errno`` and ``filename``, so the subclass
            matches the cause, as with ``open()``.
        InvalidDatabaseError: If the file is not a valid MaxMind DB file.
        TypeError: If the database argument is not supported by the mode.
        ValueError: If an unsupported mode is specified.

    Example:
        >>> import maxminddb_rust
        >>> reader = maxminddb_rust.open_database('/path/to/GeoIP2-City.mmdb')
        >>> reader.get('8.8.8.8')
        {'city': {'names': {'en': 'Mountain View'}}, ...}
        >>> reader.close()

        >>> # Using context manager
        >>> with maxminddb_rust.open_database('/path/to/GeoIP2-City.mmdb') as reader:
        ...     result = reader.get('8.8.8.8')

        >>> # Specify mode explicitly
        >>> reader = maxminddb_rust.open_database('/path/to/GeoIP2-City.mmdb',
        ...                                       mode=maxminddb_rust.MODE_MEMORY)

    """
