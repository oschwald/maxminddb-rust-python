# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.0.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Changed

- Updated the Rust `maxminddb` crate from 0.34.1 to 0.35.0.
- `list(reader)` can take longer on Python 3.12 and later if the program has
  other Python threads. They now run during the iteration, and Python can then
  run its garbage collector over the unfinished list. Without other threads, the
  speed is unchanged.

### Fixed

- Iterating over a `Reader` from C code, as `list(reader)` does, now lets signal
  handlers and other threads run, so Ctrl-C interrupts it. They previously
  waited until the iteration ended. They also no longer wait for a long search
  for the next network, which a crafted database can cause.

## [0.10.0] - 2026-12-23

### Added

- Releases now include musllinux wheels for x86_64 and aarch64, so pip no
  longer needs a Rust toolchain to install the package on Alpine and other
  musl-based Linux distributions.
- `maxminddb_rust.Mode`, an `IntEnum` of the open modes, as in `maxminddb`
  3.3.0. The `MODE_*` constants are now its members and still compare equal to
  the same integers.
- `maxminddb_rust.__version__`.
- `open_database()` and `Reader()` now accept `bytes` paths and `os.PathLike`
  objects that return `bytes`.
- In `MODE_AUTO`, `open_database()` and `Reader()` now accept a binary file
  object and read it into memory, as `MODE_FD` does.

### Changed

- A database argument that the mode does not support now raises `TypeError`,
  as in `maxminddb` 3.3.0. It previously raised `ValueError`, or
  `AttributeError` in `MODE_FD`. Reading a text file object also raises
  `TypeError`.
- A mode that is not an integer now works as in `maxminddb` 3.3.0: a value
  equal to a mode, such as `2.0`, is accepted, and any other value, such as
  `None`, raises `ValueError` rather than `TypeError`.
- An iterator over a reader now stops after it raises `InvalidDatabaseError`,
  as in `maxminddb` 3.3.0.
- The package now uses version 0.34.1 of the Rust `maxminddb` crate. Opening a
  database whose metadata `description` map repeats a language key now raises
  `InvalidDatabaseError`. It previously kept the last description. Lookups and
  iteration now raise `InvalidDatabaseError` for a map key stored as bytes,
  which was decoded as a string, and for a value with extended type byte 0,
  which was decoded as an empty map. A database without the optional
  `languages` metadata key now opens, and `Metadata.languages` is an empty
  list. It previously raised `InvalidDatabaseError`. A lookup that uses every
  address bit without reaching a record, as in a corrupt search tree, now
  raises `InvalidDatabaseError`, as in `maxminddb` 3.3.0. It previously
  returned `None`.
- The documentation no longer claims 100% API compatibility with `maxminddb`.
  `MIGRATION.md` now lists the known differences, and its sed recipe imports
  `maxminddb_rust as maxminddb` so that later `maxminddb.` uses keep working.
- The type stub now marks `Reader` and `Metadata` as `@final`, since neither
  can be subclassed at runtime, and declares the `Reader` constructor as
  `__new__`. Type checkers now reject subclasses of these classes. CI checks
  the stub against the extension with `mypy.stubtest`.

### Fixed

- Records with four-byte data pointers that use the control bytes 0x3D to 0x3F
  are now read correctly. Lookups and iteration could previously return a wrong
  value without an error, or raise `InvalidDatabaseError`.
- Iteration no longer leaves out IPv6 networks when one data record covers all
  IPv4 addresses and those networks share it. They were previously missing
  without an error. Lookups were not affected.
- Wheels no longer install `py.typed` and `maxminddb_rust.pyi` directly into
  `site-packages`. The type stub and `py.typed` marker are still installed in
  the `maxminddb_rust` package. A top-level `py.typed` could be removed when
  another package that installs the same file was uninstalled.
- Lookup methods now accept subclasses of `ipaddress.IPv4Address` and
  `ipaddress.IPv6Address`, including `ipaddress.IPv4Interface` and
  `ipaddress.IPv6Interface`. They previously raised `TypeError`. This matches
  the `maxminddb` module, which accepts them.
- `open_database` now raises `OSError` with `errno` and `filename` set when it
  cannot open, read or map the database file, as `open()` and the `maxminddb`
  package do. The message names the file, and Python picks the subclass, so
  callers can catch `PermissionError` or `IsADirectoryError` or check
  `err.errno`. Opening a directory now raises the same error as `open()` in
  every mode (`IsADirectoryError` on Linux and macOS).
- `get_many` and `get_many_path` now run signal handlers every few thousand
  addresses, so Ctrl-C interrupts a large batch instead of waiting for it to
  finish.
- Threads can now share one iterator over a `Reader`. Sharing one raised
  `RuntimeError: Already borrowed`, mostly on free-threaded Python. Threads
  that share an iterator take turns, and each network goes to only one of
  them.
- A `MemoryError` raised while decoding a record now propagates as
  `MemoryError`. Before, it was reported as an `InvalidDatabaseError`, as if
  the database were corrupt, or as a `PanicException` when Python could not
  allocate a value. Other unexpected Python errors from decoding also
  propagate as they are.
- `InvalidDatabaseError` from a lookup or from opening a database now has
  `__cause__` set to an `InvalidDatabaseError` with the decoder's message,
  such as the offset of the bad data. When a string is not valid UTF-8, that
  error's `__cause__` is the `UnicodeDecodeError`. Iteration errors set the
  `UnicodeDecodeError` as their own `__cause__`. The exception messages are
  unchanged.
- Iterating over a `Reader` now raises `InvalidDatabaseError` after it visits
  more than 128 times as many search tree nodes as the database has, or
  1,048,576 nodes if that is larger. A small corrupt database whose branches
  share nodes could previously keep `next()` running without end. That call
  held the GIL and ignored Ctrl-C. A valid database in which very many
  branches share nodes can also reach the limit. A crafted database of tens of
  megabytes can still block one `next()` call for many seconds.

### Removed

- Dropped support for Python 3.9, which reached end of life in October 2025.
  GitHub's Ubuntu 26.04 runners no longer provide it. Python 3.10 or later is
  now required, and releases no longer include 3.9 wheels.

## [0.9.1] - 2026-11-10

### Changed

- The package metadata now declares the license as the PEP 639 expression
  `ISC`. Building from the source distribution now needs maturin 1.9.2 or
  later.
- The package metadata now has the `Typing :: Typed` and
  `Programming Language :: Python :: Free Threading :: 3 - Stable`
  classifiers.
- The PyPI page now shows performance results and links to
  [BENCHMARKS.md](https://github.com/oschwald/maxminddb-rust-python/blob/main/BENCHMARKS.md),
  which compares maxminddb-rust with other Python readers.

## [0.9.0] - 2026-11-08

### Added

- Added Python 3.15 support, with wheels for the standard and free-threaded
  builds. CI now tests 3.15 and free-threaded 3.15.
- Releases now include free-threaded wheels for Windows ARM64.

### Changed

- Updated PyO3 from 0.29 to 0.30. Calls to `open_database` are faster on
  CPython 3.11 and later. The garbage collector now traverses the extension's
  class objects, which fixes a possible memory leak of those classes.
- Updated Rust and Python dependencies, GitHub Actions, the Pyodide build, and
  the MaxMind-DB test submodule. The CodeQL action is now pinned to a commit
  SHA like the other actions.
- `get_path()` and `get_many_path()` now cache up to 32 parsed tuple paths per
  thread instead of per `Reader`, so cache hits take no lock.
- Each thread that decodes records keeps caches of up to 2,560 short Python
  strings and map keys, using about 120 KB of tables, until the thread exits.

### Performance

- `get()`, `get_many()`, and lookups with `ipaddress` objects are about 20%
  faster, and iteration is about 40% faster, measured against 0.8.0 with a
  GeoIP2 City database on Python 3.14.
- Repeated strings and map keys in records reuse cached Python strings.
- Iteration builds `ipaddress` network objects without calling their
  constructors. Each iterator first checks that the classes are the unpatched
  standard library classes and that sample networks match. Otherwise it calls
  the constructors, so patched or mocked classes behave as before.

### Removed

- Dropped support for Python 3.8, which reached end of life in October 2024.
  PyO3 0.30 no longer supports it. Python 3.9 or later is now required.

### Fixed

- `get_many()` and `get_many_path()` no longer size the result from the
  `__len__` of a generic iterable. A length such as `sys.maxsize` made them
  panic with "capacity overflow" before reading any item.
- An error raised by the `__iter__` of the `ips` argument now propagates.
  Before, every error became a `TypeError`. A `TypeError`, such as "object is
  not iterable", still gets the "ips must be an iterable" message and keeps
  the original error as its cause.
- `get_many()` and `get_many_path()` now iterate a list or tuple subclass that
  overrides `__iter__`, instead of reading its contents directly.
- An error raised while reading `_ip` from an IP address object, such as a
  `RuntimeError` from a property, now propagates. The lookup falls back to the
  object's `packed` value only when `_ip` is missing or is not a usable int.

## [0.8.0] - 2026-09-12

### Changed

- Updated the `maxminddb` crate from 0.30.0 to 0.32.0, adding decoding resource
  limits, fixing overflowing extended data types, and improving record decoding,
  search-tree lookups, and selective path lookups.
- Databases that exceed the new decoding limits now raise `InvalidDatabaseError`,
  including databases that previously decoded successfully.
- Updated Rust and Python dependencies and the MaxMind-DB test submodule.
- Dependabot now covers all Cargo and Python dependency types and test-submodule
  updates, with seven-day cooldowns across all ecosystems.
- Synced applicable reader tests from the official Python reader's 3.2.0 release,
  including bounded payload-amplification and pointer fan-out tests.

## [0.7.0] - 2026-07-19

### Changed

- Updated the `maxminddb` crate to 0.30.0.
- Benchmarks now default to commonly installed databases under
  `/var/lib/GeoIP`, while retaining `--file` overrides for custom paths.
- CI now tests every declared CPython version from 3.8 through 3.14, plus the
  free-threaded 3.14 build, and releases include a free-threaded 3.14 wheel.
- The threaded benchmark now gives each worker a private input chunk, avoiding
  shared-list contention on free-threaded Python.

### Performance

- Record strings are validated while constructing Python strings, avoiding a
  duplicate UTF-8 validation pass through an intermediate Rust string.
- Ref-comparison benchmarks can now generate successful lookups from database
  contents, and CI uses this workload to exercise record decoding.
- Lookups of `ipaddress.IPv4Address` and `ipaddress.IPv6Address` objects avoid
  allocating temporary packed byte strings.
- Equivalent immutable tuple paths now reuse parsed path-cache entries even
  when callers construct a new tuple for each lookup.
- Memory-mode database opening uses the standard preallocated whole-file read
  path.

### Fixed

- Database paths preserve platform filesystem encoding, including
  surrogate-escaped Unix filenames, and exceptions from `__fspath__` are no
  longer replaced with a generic argument error.

## [0.6.0] - 2026-06-14

### Added

- Added `MODE_FILE` and `MODE_FD` support. `MODE_FD` accepts readable binary
  file-like objects and reads from their current position.
- Added `Reader.get_many_path()` for batched lookups of a specific record path.
- Added a `benchmarks/compare_refs.py` helper and manual GitHub Actions
  workflow for comparing benchmark results between git refs.
- Added reader concurrency stress tests.
- Added release workflow support for CPython 3.14 Pyodide/WebAssembly wheels
  using the `pyemscripten_2026_0_wasm32` platform tag.

### Changed

- Updated dependencies, including PyO3 0.29.0 and maxminddb 0.28.1.
- Removed the now-unnecessary PyO3 `generate-import-lib` feature; PyO3 0.29
  uses raw-dylib linking on Windows.
- `Reader.get_many()` now accepts any iterable of IP addresses instead of
  requiring a pre-built sequence, while preserving output order.
- Expanded type hints for decoded record values and IP address inputs.
- Runtime classes and exceptions now report the public `maxminddb_rust` module.
- Refreshed migration and benchmark guidance to avoid relying on stale
  throughput claims.

### Fixed

- Reworked reader iteration internals to avoid an unsafe lifetime transmute.
- Tightened path parsing so invalid path element types, including `bool`, are
  rejected consistently.
- Report unsupported open modes before validating the database argument.

### Performance

- Added path-cache and iterator cases to the ref-comparison benchmarks, with
  configurable regression thresholds and JSON output.
- Pre-generated benchmark input IP addresses to reduce benchmark harness
  overhead.
- Reduced `get_many_path()` overhead by converting parsed lookup paths to
  borrowed `PathElement` slices once per call instead of once per IP lookup.
- Added a strict fast path for IPv4 string parsing to reduce per-lookup input
  parsing overhead.
- Reduced batch lookup iteration overhead by fast-pathing list and tuple inputs
  for `get_many()` and `get_many_path()`.
- Reduced lookup synchronization overhead by replacing the hot-path
  `RwLock<Option<Arc<_>>>` reader access with `ArcSwapOption` and borrowing the
  loaded reader for single-lookups instead of cloning an `Arc` every time.

## [0.5.0] - 2026-04-25

### Performance

- Upgraded `maxminddb` crate to 0.28.0, which includes several performance
  improvements.

## [0.4.0] - 2026-02-21

### Breaking

- `Reader.__iter__` now yields `(ipaddress.IPv4Network | ipaddress.IPv6Network, dict)`
  tuples instead of `(str, dict)`. Update callers that expect string networks
  to handle network objects directly, or convert with `str(network)`.

### Changed

- Consolidated benchmark scripts under `benchmarks/` and removed
  `examples/benchmark.py`.
- Updated benchmark documentation in `README.md` to match the consolidated
  benchmark layout.
- Simplified internal IP parsing and iterator code paths to reduce duplication
  and improve maintainability.
- Refactored database opening and reader initialization flow:
  - centralized open-mode parsing/validation
  - unified mmap vs memory reader loading
  - centralized metadata conversion
- Dependency updates:
  - upgraded `PyO3` from 0.27 to 0.28
  - upgraded `maxminddb` from 0.27.1 to 0.27.3
  - added `rustc-hash`

### Performance

- Improved `get()` and `get_with_prefix_len()` throughput by optimizing decode
  map-key caching:
  - switched to a faster key cache strategy for Python map keys
  - reduced key insertion overhead in the hot decode path
- Simplified lookup-path internals in performance-neutral ways to reduce
  complexity without regressions.

## [0.3.0] - 2025-12-18

### Added

- Added `get_path()` method to `Reader` class. This allows high-performance
  retrieval of specific fields (e.g.,
  `reader.get_path(ip, ('country', 'iso_code'))`) without decoding the entire
  record. This can be over 6x faster than `get()` when only partial data is
  needed.

### Changed

- Upgraded maxminddb crate from 0.27.0 to 0.27.1.
- Enabled `simdutf8` feature in `maxminddb` crate. This improves lookup
  performance by using SIMD instructions for faster UTF-8 validation.

## [0.2.0] - 2025-11-28

### Changed

- Upgraded maxminddb crate from 0.26.0 to 0.27.0. This brings internal
  improvements from the upstream Rust library with no breaking changes
  to the Python API.

## [0.1.1] - 2025-11-08

- Attempt at republishing with tweaked workflow.
- Minor doc updates.

## [0.1.0] - 2025-11-08

### Added

- High-performance Rust-based Python module for MaxMind DB files
- 100% API compatibility with the official `maxminddb` Python package
  - `Reader` class with `get()`, `get_with_prefix_len()`, `metadata()`, and `close()` methods
  - `open_database()` function
  - Context manager support (`with` statement)
  - MODE\_\* constants (MODE_AUTO, MODE_MMAP, MODE_MMAP_EXT, MODE_MEMORY)
  - `InvalidDatabaseError` exception
  - `Metadata` class with all attributes and computed properties
  - Support for string IP addresses and `ipaddress.IPv4Address`/`IPv6Address` objects
  - `closed` attribute
  - Iterator support for iterating over all database records
- Extension method `get_many()` for efficient batch IP lookups (not in official package)
- Comprehensive Python API docstrings for all public methods and classes
- Type stub file (`maxminddb_rust.pyi`) for IDE autocomplete and type checking support
- `py.typed` marker file for PEP 561 compliance
- Example scripts demonstrating common usage patterns:
  - basic_usage.py: Simple lookups and database lifecycle
  - context_manager.py: Using 'with' statement patterns
  - iterator_demo.py: Iterating over all database networks
  - batch_processing.py: High-performance batch lookups with get_many()
- Migration guide (MIGRATION.md) for users switching from the official maxminddb package
- Comprehensive test suite with upstream compatibility tests from MaxMind
- This CHANGELOG file

### Performance

- 45% faster average performance: 373K lookups/second vs official package
  - GeoLite2-Country: 493K lookups/sec
  - GeoLite2-City: 319K lookups/sec
  - GeoIP2-City: 308K lookups/sec
- Memory-mapped file I/O for optimal performance
- GIL release during lookups for better concurrency
- Thin LTO and aggressive compiler optimizations
- Zero-copy operations where possible
- Optimized Python object deserialization with reduced allocations
- Reduced reader lock contention with RwLock
- Batch processing support with `get_many()`

### Supported Modes

- MODE_AUTO: Automatically choose the best mode (uses MODE_MMAP)
- MODE_MMAP: Memory-mapped file I/O (default, best performance)
- MODE_MMAP_EXT: Same as MODE_MMAP
- MODE_MEMORY: Load entire database into memory

### Not Yet Implemented

- MODE_FILE: Read database as standard file
- MODE_FD: Load from file descriptor

### Dependencies

- PyO3 0.27.1: Python bindings for Rust
- maxminddb 0.26.0: MaxMind DB file format reader
- memmap2 0.9: Memory mapping
- ipnetwork 0.21: IP network types
- serde 1.0: Serialization framework

### Python Support

- Python 3.8+
- CPython implementation

[0.10.0]: https://github.com/oschwald/maxminddb-rust-python/compare/v0.9.1...v0.10.0
[0.9.1]: https://github.com/oschwald/maxminddb-rust-python/compare/v0.9.0...v0.9.1
[0.9.0]: https://github.com/oschwald/maxminddb-rust-python/compare/v0.8.0...v0.9.0
[0.8.0]: https://github.com/oschwald/maxminddb-rust-python/compare/v0.7.0...v0.8.0
[0.7.0]: https://github.com/oschwald/maxminddb-rust-python/compare/v0.6.0...v0.7.0
[0.6.0]: https://github.com/oschwald/maxminddb-rust-python/compare/v0.5.0...v0.6.0
[0.5.0]: https://github.com/oschwald/maxminddb-rust-python/compare/v0.4.0...v0.5.0
[0.4.0]: https://github.com/oschwald/maxminddb-rust-python/compare/v0.3.0...v0.4.0
[0.3.0]: https://github.com/oschwald/maxminddb-rust-python/compare/v0.2.0...v0.3.0
[0.2.0]: https://github.com/oschwald/maxminddb-rust-python/compare/v0.1.0...v0.2.0
[0.1.0]: https://github.com/oschwald/maxminddb-rust-python/releases/tag/v0.1.0
