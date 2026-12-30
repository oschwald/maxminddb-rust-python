use crate::{
    decode::{take_decode_failure, PyDecodedValue},
    maxminddb_crate::{self, MaxMindDbError, Within, WithinOptions, WithinStep},
    InvalidDatabaseError, ReaderSource,
};
use memmap2::Mmap;
use pyo3::{
    exceptions::{PyAttributeError, PyRuntimeError, PyTypeError, PyValueError},
    ffi,
    prelude::*,
    sync::{MutexExt, PyOnceLock},
    types::{PyDict, PyList, PyTuple, PyType},
};
use self_cell::self_cell;
use std::{
    cell::Cell,
    str::FromStr,
    sync::{
        atomic::{AtomicBool, Ordering},
        Arc, Mutex, TryLockError,
    },
    time::{Duration, Instant},
};

/// How long a thread iterates before it lets other Python code run.
const YIELD_INTERVAL: Duration = Duration::from_millis(8);

/// How many switch intervals a thread iterates before it releases the GIL. A
/// waiting thread wakes once per switch interval. With a whole number, the
/// thread that released the GIL last would wake at each release and take the
/// GIL again before other threads. With more than 2, a thread that waits for
/// `list(reader)` on Python 3.12 can spend its whole turn on the garbage
/// collection of the new records.
const SWITCH_INTERVALS_PER_RELEASE: f64 = 1.7;

/// How long a thread stays outside `__next__`, in switch intervals, before it
/// starts a new release interval. It then waited for the GIL, was idle, or ran
/// code of its own.
const SWITCH_INTERVALS_PER_GIL_WAIT: f64 = 0.8;

/// The most time outside `__next__` that does not start a new release interval.
const MAX_GIL_WAIT_GAP: Duration = Duration::from_millis(4);

/// How long a thread stays detached so a waiting thread can take the GIL,
/// even if its switch-interval timer has not expired yet.
const GIL_RELEASE_TIME: Duration = Duration::from_micros(100);

/// How many networks a thread returns before it reads the clock, unless it
/// times each one. In a crafted database, the search for each one can use
/// almost all of `VISIT_BUDGET`.
const NETWORKS_PER_CLOCK_READ: usize = 16;

/// A network that takes longer than this makes the thread time each one.
/// `NETWORKS_PER_CLOCK_READ` faster ones take less than `MAX_GIL_WAIT_GAP`.
const SLOW_NETWORK: Duration = Duration::from_micros(250);

/// How many long gaps a thread accepts as time outside `__next__` after it
/// measured such a gap. The caller then runs Python code between networks, so
/// Python itself lets other threads run.
const ACCEPTED_GAPS: u8 = 8;

/// How many search tree nodes one step can visit before it pauses. A normal
/// database needs far fewer to find the next network.
const VISIT_BUDGET: u64 = 10_000;

/// Iterator for Reader that yields `(network, record)` tuples.
///
/// Threads can share one iterator. They take turns advancing it, and each
/// network is returned to one thread only.
#[pyclass(module = "maxminddb_rust", frozen)]
pub(crate) struct ReaderIterator {
    iter: Mutex<ReaderWithin>,
    cache: IpaddressCache,
    /// Set after a database error, so that the iterator stops, as a generator
    /// does and as the official package's iterators do. It is read and set
    /// only while `iter` is locked.
    failed: AtomicBool,
    /// `sys.getswitchinterval`, or `None` if the GIL is disabled.
    get_switch_interval: Option<Py<PyAny>>,
}

impl ReaderIterator {
    #[inline]
    fn root_network_for_ip_version(
        ip_version: u16,
    ) -> PyResult<(ipnetwork::IpNetwork, &'static str)> {
        let (network_str, network_type) = if ip_version == 4 {
            ("0.0.0.0/0", "IPv4")
        } else {
            ("::/0", "IPv6")
        };

        let network = ipnetwork::IpNetwork::from_str(network_str).map_err(|err| {
            InvalidDatabaseError::new_err(format!(
                "Failed to create {} network: {}",
                network_type, err
            ))
        })?;
        Ok((network, network_type))
    }

    pub(crate) fn new(py: Python, reader: Arc<ReaderSource>) -> PyResult<Self> {
        let ip_version = reader.metadata().ip_version;
        let (network, network_type) = Self::root_network_for_ip_version(ip_version)?;

        let iter = ReaderWithin::new(reader, network).map_err(|err| {
            InvalidDatabaseError::new_err(format!("Failed to iterate {}: {}", network_type, err))
        })?;

        let cache = IpaddressCache::new(py)?;
        let sys = SysFunctions::get(py)?;
        let gil_enabled = match &sys.is_gil_enabled {
            Some(is_gil_enabled) => is_gil_enabled.call0(py)?.extract(py)?,
            None => true,
        };
        let get_switch_interval = gil_enabled.then(|| sys.get_switch_interval.clone_ref(py));

        Ok(Self {
            iter: Mutex::new(iter),
            cache,
            failed: AtomicBool::new(false),
            get_switch_interval,
        })
    }

    /// Return the next network, and let other Python code run at intervals. A
    /// caller such as `list()` runs no Python code between networks, so Python
    /// would otherwise run signal handlers and other threads only after the
    /// last one.
    fn next_item(&self, py: Python<'_>) -> PyResult<Option<WithinResult>> {
        // The other code can raise or use this iterator, so yield only between
        // steps, when no lock is held and no network would be lost.
        match UNTIL_CLOCK_READ.get() {
            0 => {
                let now = Instant::now();
                self.note_time_outside(py, now)?;
                self.yield_if_due(py, now)?;
            }
            count => UNTIL_CLOCK_READ.set(count - 1),
        }
        loop {
            match self.step(py)? {
                Step::Item(item) => return Ok(Some(item)),
                Step::Paused => self.yield_if_due(py, Instant::now())?,
                Step::Done => return Ok(None),
            }
        }
    }

    /// Start a new release interval if the thread was outside `__next__` for so
    /// long that other threads could run.
    fn note_time_outside(&self, py: Python<'_>, now: Instant) -> PyResult<()> {
        let mut times = YIELD_TIMES.get().unwrap_or(YieldTimes::new(now));
        let gap = now.saturating_duration_since(times.clock_read);
        if gap >= SLOW_NETWORK && gap >= self.gil_wait_gap(py)? {
            times.run_start = now;
            if times.time_each_network {
                times.time_each_network = false;
                times.accepted_gaps = ACCEPTED_GAPS;
            } else if times.accepted_gaps > 0 {
                times.accepted_gaps -= 1;
            } else {
                // The gap can also be time spent on slow networks. Time each
                // one to find out.
                times.time_each_network = true;
            }
        }
        times.clock_read = now;
        YIELD_TIMES.set(Some(times));
        Ok(())
    }

    /// Run pending signal handlers and let other threads run, if it is time.
    fn yield_if_due(&self, py: Python<'_>, now: Instant) -> PyResult<()> {
        let mut times = YIELD_TIMES.get().unwrap_or(YieldTimes::new(now));
        let check_signals = now.saturating_duration_since(times.signal_check) >= YIELD_INTERVAL;
        if check_signals {
            times.signal_check = now;
            // Store the time first, because a signal handler can iterate too.
            YIELD_TIMES.set(Some(times));
            run_signal_handlers(py)?;
        }

        let run = now.saturating_duration_since(times.run_start);
        if run >= YIELD_INTERVAL && run >= self.release_interval(py)? {
            py.detach(wait_without_gil);
            // Do not count the time spent waiting for the GIL.
            YIELD_TIMES.set(Some(YieldTimes {
                signal_check: times.signal_check,
                ..YieldTimes::new(Instant::now())
            }));
        }
        Ok(())
    }

    /// How long the thread iterates before it releases the GIL. A longer
    /// switch interval makes it longer, because each release can cost the
    /// thread one switch interval for each waiting thread.
    fn release_interval(&self, py: Python<'_>) -> PyResult<Duration> {
        let interval = self.switch_intervals(py, SWITCH_INTERVALS_PER_RELEASE)?;
        Ok(interval.map_or(YIELD_INTERVAL, |interval| interval.max(YIELD_INTERVAL)))
    }

    /// The time outside `__next__` that starts a new release interval.
    fn gil_wait_gap(&self, py: Python<'_>) -> PyResult<Duration> {
        let gap = self.switch_intervals(py, SWITCH_INTERVALS_PER_GIL_WAIT)?;
        Ok(gap.map_or(MAX_GIL_WAIT_GAP, |gap| gap.min(MAX_GIL_WAIT_GAP)))
    }

    /// The length of `count` switch intervals, or `None` if the GIL is disabled.
    fn switch_intervals(&self, py: Python<'_>, count: f64) -> PyResult<Option<Duration>> {
        let Some(get_switch_interval) = &self.get_switch_interval else {
            return Ok(None);
        };
        let switch_interval: f64 = get_switch_interval.call0(py)?.extract(py)?;
        let interval =
            Duration::try_from_secs_f64(count * switch_interval).unwrap_or(Duration::MAX);
        Ok(Some(interval))
    }

    /// Advance the shared iterator by one step. Holds the lock only for the
    /// Rust iteration and decoding, not while the network objects are built.
    fn step(&self, py: Python<'_>) -> PyResult<Step> {
        let mut iter = match self.iter.try_lock() {
            Ok(guard) => guard,
            Err(TryLockError::Poisoned(_)) => return Err(poisoned_error()),
            Err(TryLockError::WouldBlock) => {
                // Decoding allocates Python objects, and before Python 3.12
                // that can run a GC finalizer. A finalizer that calls
                // `__next__` while this thread holds an iterator lock must not
                // wait: the lock may be its own, or held by a thread that
                // waits for this one.
                if HELD_LOCKS.get() > 0 {
                    return Err(PyRuntimeError::new_err(
                        "ReaderIterator.__next__ called from code that runs while this thread \
                         is advancing a ReaderIterator",
                    ));
                }
                // Detach while waiting, so the thread that holds the lock
                // can still run Python code and the garbage collector.
                self.iter
                    .lock_py_attached(py)
                    .map_err(|_| poisoned_error())?
            }
        };
        if self.failed.load(Ordering::Relaxed) {
            return Ok(Step::Done);
        }
        let step = {
            let _held = HeldLock::new();
            iter.step()
        };
        if step.is_err() {
            self.failed.store(true, Ordering::Relaxed);
        }
        drop(iter);
        step.map_err(|err| iteration_error(py, err))
    }
}

/// Wait briefly while detached so another thread can acquire the GIL.
fn wait_without_gil() {
    // Do not sleep. A sleep can take many milliseconds longer than requested.
    let start = Instant::now();
    while start.elapsed() < GIL_RELEASE_TIME {
        std::thread::yield_now();
    }
}

/// Record when a timed network was complete, and choose when to read the clock
/// next.
fn note_network_complete() {
    let Some(mut times) = YIELD_TIMES.get() else {
        return;
    };
    let now = Instant::now();
    if now.saturating_duration_since(times.clock_read) >= SLOW_NETWORK {
        times.time_each_network = true;
    }
    times.clock_read = now;
    YIELD_TIMES.set(Some(times));
    if !times.time_each_network {
        UNTIL_CLOCK_READ.set(NETWORKS_PER_CLOCK_READ - 1);
    }
}

fn run_signal_handlers(py: Python<'_>) -> PyResult<()> {
    // `Python::check_signals` would also run the garbage collector on Python
    // 3.12 and later. That made `list()` of a large database more than twice as
    // slow, because the collector checks all records in the list again.
    // SAFETY: `py` shows that this thread is attached.
    if unsafe { ffi::Py_MakePendingCalls() } != 0 {
        return Err(PyErr::fetch(py));
    }
    Ok(())
}

thread_local! {
    /// How many `ReaderIterator` locks this thread holds.
    static HELD_LOCKS: Cell<usize> = const { Cell::new(0) };
    /// How many networks this thread returns before it times one.
    static UNTIL_CLOCK_READ: Cell<usize> = const { Cell::new(0) };
    /// Set when this thread first reads the clock during iteration. All
    /// iterators that the thread advances share these times.
    static YIELD_TIMES: Cell<Option<YieldTimes>> = const { Cell::new(None) };
}

/// When a thread last did each step of letting other Python code run.
#[derive(Clone, Copy)]
struct YieldTimes {
    /// When it last started or completed a timed network.
    clock_read: Instant,
    signal_check: Instant,
    /// When the current release interval started.
    run_start: Instant,
    time_each_network: bool,
    accepted_gaps: u8,
}

impl YieldTimes {
    fn new(now: Instant) -> Self {
        Self {
            clock_read: now,
            signal_check: now,
            run_start: now,
            time_each_network: false,
            accepted_gaps: 0,
        }
    }
}

/// Counts a lock in `HELD_LOCKS` until dropped.
struct HeldLock;

impl HeldLock {
    #[inline]
    fn new() -> Self {
        HELD_LOCKS.set(HELD_LOCKS.get() + 1);
        Self
    }
}

impl Drop for HeldLock {
    #[inline]
    fn drop(&mut self) {
        HELD_LOCKS.set(HELD_LOCKS.get() - 1);
    }
}

/// The error for an iterator whose lock was poisoned by a panic. The panic may
/// have left the iteration state half updated, so the iterator stops.
fn poisoned_error() -> PyErr {
    PyRuntimeError::new_err("ReaderIterator cannot continue after an earlier panic")
}

/// Convert a failed iteration step to a Python exception. Like
/// `Reader::lookup_error`, it keeps the Python error that stopped decoding,
/// if one did, and raises a `MemoryError` as it is.
#[cold]
fn iteration_error(py: Python, err: MaxMindDbError) -> PyErr {
    match take_decode_failure(py) {
        Ok(py_cause) => {
            let py_err = InvalidDatabaseError::new_err(format!("Iteration error: {err}"));
            py_err.set_cause(py, py_cause);
            py_err
        }
        Err(py_err) => py_err,
    }
}

#[pymethods]
impl ReaderIterator {
    fn __iter__(slf: PyRef<'_, Self>) -> PyRef<'_, Self> {
        slf
    }

    fn __next__(&self, py: Python) -> PyResult<Option<(Py<PyAny>, Py<PyAny>)>> {
        let timed = UNTIL_CLOCK_READ.get() == 0;
        let Some(next_item) = self.next_item(py)? else {
            return Ok(None);
        };
        let network_obj = self.cache.new_network(py, next_item.ip_net)?.unbind();
        let data_obj = next_item.data.into_py();
        if timed {
            note_network_complete();
        }

        Ok(Some((network_obj, data_obj)))
    }
}

static SYS_FUNCTIONS: PyOnceLock<SysFunctions> = PyOnceLock::new();

/// Functions of the `sys` module. The extension looks them up when it loads,
/// because code that iterates while Python shuts down cannot import `sys`.
pub(crate) struct SysFunctions {
    get_switch_interval: Py<PyAny>,
    /// `None` before Python 3.13.
    is_gil_enabled: Option<Py<PyAny>>,
}

impl SysFunctions {
    pub(crate) fn get(py: Python<'_>) -> PyResult<&Self> {
        SYS_FUNCTIONS.get_or_try_init(py, || {
            let sys = py.import("sys")?;
            Ok(Self {
                get_switch_interval: sys.getattr("getswitchinterval")?.unbind(),
                is_gil_enabled: sys.getattr_opt("_is_gil_enabled")?.map(Bound::unbind),
            })
        })
    }
}

/// The `ipaddress` classes and netmasks used to build networks. Each iterator
/// builds its own copy, so a class patched after an earlier iteration (for
/// example by `unittest.mock`) is used and checked again.
struct IpaddressCache {
    ipv4_network_cls: Py<PyAny>,
    ipv6_network_cls: Py<PyAny>,
    ipv4_address_cls: Py<PyAny>,
    ipv6_address_cls: Py<PyAny>,
    /// The netmask address for each IPv4 prefix length, 0 to 32.
    ipv4_netmasks: Box<[Py<PyAny>]>,
    /// The netmask address for each IPv6 prefix length, 0 to 128.
    ipv6_netmasks: Box<[Py<PyAny>]>,
    single_host_returns_iter: bool,
    /// True if a class is not a type, a class has a patched constructor, or
    /// direct construction did not match the `ipaddress` constructors.
    /// Networks are then built by the constructors.
    use_constructors: bool,
}

/// Python checks for direct construction. `uses_stdlib_constructors` reports
/// whether the classes still have the stdlib constructors. `matches` reports
/// whether a directly built network matches one built by the `ipaddress`
/// constructor: the same instance state, string, hash, and hosts.
const NETWORK_CHECK_SOURCE: &std::ffi::CStr = c"
import ipaddress

_MISSING = object()
_METHOD = object()


def uses_stdlib_constructors(*classes):
    # A patched __init__ or __new__ can act on some prefix lengths only, which
    # the samples would miss, and must not run for a sample. functools.wraps
    # does not copy __code__, so compare the file that defines __init__.
    origin = ipaddress.__spec__.origin
    return all(
        cls.__new__ is object.__new__
        and getattr(getattr(cls.__init__, '__code__', None), 'co_filename', None)
        == origin
        for cls in classes
    )


def _state(obj):
    # Methods set by __init__, such as hosts, differ by identity. Compare only
    # that both objects have them.
    state = {
        name: _METHOD if callable(value) else value
        for name, value in getattr(obj, '__dict__', {}).items()
    }
    # Slots hold state that __dict__ does not show.
    for cls in type(obj).__mro__:
        slots = vars(cls).get('__slots__', ())
        for name in (slots,) if isinstance(slots, str) else slots:
            if name not in ('__dict__', '__weakref__'):
                name = _mangle(cls, name)
                state[name] = getattr(obj, name, _MISSING)
    return state


def _mangle(cls, name):
    # Python stores a private slot, such as __tag, under its mangled name.
    owner = cls.__name__.lstrip('_')
    if owner and name.startswith('__') and not name.endswith('__'):
        return f'_{owner}{name}'
    return name


def matches(direct, constructed):
    # Compare instance state first. Some methods cache values in __dict__.
    return (
        _state(direct) == _state(constructed)
        and _state(direct.network_address) == _state(constructed.network_address)
        and direct == constructed
        and str(direct) == str(constructed)
        and hash(direct) == hash(constructed)
        and type(direct.hosts()) is type(constructed.hosts())
        and list(direct.hosts()) == list(constructed.hosts())
    )
";

/// Networks for the network check: a regular network, plus the two prefix
/// lengths where `ipaddress` overrides `hosts`.
const NETWORK_CHECK_SAMPLES: [&str; 6] = [
    "192.0.2.0/29",
    "192.0.2.0/31",
    "192.0.2.1/32",
    "2001:db8::/125",
    "2001:db8::/127",
    "2001:db8::1/128",
];

impl IpaddressCache {
    fn new(py: Python<'_>) -> PyResult<Self> {
        let mut cache = Self::load(py)?;
        if !cache.use_constructors {
            cache.use_constructors = !cache.direct_construction_matches(py)?;
        }
        Ok(cache)
    }

    fn load(py: Python<'_>) -> PyResult<Self> {
        let ipaddress = py.import("ipaddress")?;
        let ipv4_network_cls = ipaddress.getattr("IPv4Network")?;
        let ipv6_network_cls = ipaddress.getattr("IPv6Network")?;
        let ipv4_address_cls = ipaddress.getattr("IPv4Address")?;
        let ipv6_address_cls = ipaddress.getattr("IPv6Address")?;

        let mut cache = Self {
            ipv4_network_cls: ipv4_network_cls.clone().unbind(),
            ipv6_network_cls: ipv6_network_cls.clone().unbind(),
            ipv4_address_cls: ipv4_address_cls.clone().unbind(),
            ipv6_address_cls: ipv6_address_cls.clone().unbind(),
            ipv4_netmasks: Box::default(),
            ipv6_netmasks: Box::default(),
            single_host_returns_iter: false,
            use_constructors: true,
        };

        // Direct construction needs the real classes. A class replaced by
        // another callable, such as a `unittest.mock.MagicMock`, is only
        // called, as the constructors would be.
        let classes = [
            &ipv4_network_cls,
            &ipv6_network_cls,
            &ipv4_address_cls,
            &ipv6_address_cls,
        ];
        if !classes.iter().all(|class| class.is_instance_of::<PyType>()) {
            return Ok(cache);
        }

        let netmasks = netmasks(&ipv4_network_cls, 32)
            .and_then(|ipv4| Ok((ipv4, netmasks(&ipv6_network_cls, 128)?)));
        match netmasks {
            Ok((ipv4_netmasks, ipv6_netmasks)) => {
                cache.ipv4_netmasks = ipv4_netmasks;
                cache.ipv6_netmasks = ipv6_netmasks;
                cache.use_constructors = false;
            }
            Err(err) if is_mismatch_error(py, &err) => {}
            Err(err) => return Err(err),
        }
        Ok(cache)
    }

    #[inline]
    fn new_network<'py>(
        &self,
        py: Python<'py>,
        ip_net: ipnetwork::IpNetwork,
    ) -> PyResult<Bound<'py, PyAny>> {
        if self.use_constructors {
            return self.construct_network(py, ip_net);
        }

        let (net_cls, addr_cls, addr_obj, prefix_len, max_prefix, netmask, is_v6) = match ip_net {
            ipnetwork::IpNetwork::V4(v4) => {
                let prefix = v4.prefix() as usize;
                (
                    self.ipv4_network_cls.bind(py),
                    self.ipv4_address_cls.bind(py),
                    u32::from(v4.ip()).into_pyobject(py)?.into_any().unbind(),
                    prefix,
                    32,
                    self.ipv4_netmasks[prefix].bind(py),
                    false,
                )
            }
            ipnetwork::IpNetwork::V6(v6) => {
                let prefix = v6.prefix() as usize;
                (
                    self.ipv6_network_cls.bind(py),
                    self.ipv6_address_cls.bind(py),
                    u128::from(v6.ip()).into_pyobject(py)?.into_any().unbind(),
                    prefix,
                    128,
                    self.ipv6_netmasks[prefix].bind(py),
                    true,
                )
            }
        };

        let object_new = pyo3::intern!(py, "__new__");
        let addr_inst = addr_cls.call_method1(object_new, (addr_cls,))?;
        addr_inst.setattr(pyo3::intern!(py, "_ip"), addr_obj)?;
        if is_v6 {
            // Python 3.9 added the `_scope_id` slot. If a later version drops
            // it, the network check fails, and the iterator uses the
            // constructors.
            addr_inst.setattr(pyo3::intern!(py, "_scope_id"), py.None())?;
        }

        let net_inst = net_cls.call_method1(object_new, (net_cls,))?;
        net_inst.setattr(pyo3::intern!(py, "network_address"), &addr_inst)?;
        net_inst.setattr(pyo3::intern!(py, "netmask"), netmask)?;
        net_inst.setattr(pyo3::intern!(py, "_prefixlen"), prefix_len)?;
        if prefix_len == max_prefix - 1 {
            net_inst.setattr(
                pyo3::intern!(py, "hosts"),
                net_inst.getattr(pyo3::intern!(py, "__iter__"))?,
            )?;
        } else if prefix_len == max_prefix {
            if self.single_host_returns_iter {
                let tuple = PyTuple::new(py, [addr_inst])?;
                net_inst.setattr(
                    pyo3::intern!(py, "hosts"),
                    tuple.getattr(pyo3::intern!(py, "__iter__"))?,
                )?;
            } else {
                let list = PyList::new(py, [addr_inst])?;
                net_inst.setattr(
                    pyo3::intern!(py, "hosts"),
                    list.getattr(pyo3::intern!(py, "copy"))?,
                )?;
            }
        }
        Ok(net_inst)
    }

    fn direct_construction_matches(&mut self, py: Python<'_>) -> PyResult<bool> {
        let check = network_check(py)?;
        match self.check_direct_construction(py, check) {
            Ok(matches) => Ok(matches),
            Err(err) if is_mismatch_error(py, &err) => Ok(false),
            Err(err) => Err(err),
        }
    }

    /// Report whether the classes have the stdlib constructors and each sample
    /// network built directly matches the constructed one. Errors go to the
    /// caller, which decides whether they mean a mismatch.
    fn check_direct_construction(
        &mut self,
        py: Python<'_>,
        check: &NetworkCheck,
    ) -> PyResult<bool> {
        let classes = (
            &self.ipv4_network_cls,
            &self.ipv6_network_cls,
            &self.ipv4_address_cls,
            &self.ipv6_address_cls,
        );
        if !check
            .uses_stdlib_constructors
            .bind(py)
            .call1(classes)?
            .is_truthy()?
        {
            return Ok(false);
        }
        let matches = check.matches.bind(py);
        for sample in NETWORK_CHECK_SAMPLES {
            let ip_net = ipnetwork::IpNetwork::from_str(sample)
                .expect("network check samples are valid networks");
            if !self.sample_matches(py, matches, ip_net)? {
                return Ok(false);
            }
        }
        Ok(true)
    }

    /// Report whether the direct network for `ip_net` matches the constructed
    /// one.
    fn sample_matches(
        &mut self,
        py: Python<'_>,
        check: &Bound<'_, PyAny>,
        ip_net: ipnetwork::IpNetwork,
    ) -> PyResult<bool> {
        let constructed = self.construct_network(py, ip_net)?;
        if matches!(ip_net, ipnetwork::IpNetwork::V4(v4) if v4.prefix() == 32) {
            // `hosts` of a single-host network returns a list on some Python
            // versions and an iterator on others. Copy what the constructor
            // returns. This sample comes before the IPv6 /128 sample, which
            // uses the same setting.
            self.single_host_returns_iter = !constructed
                .call_method0("hosts")?
                .is_instance_of::<PyList>();
        }
        let direct = self.new_network(py, ip_net)?;
        check.call1((direct, constructed))?.is_truthy()
    }

    fn construct_network<'py>(
        &self,
        py: Python<'py>,
        ip_net: ipnetwork::IpNetwork,
    ) -> PyResult<Bound<'py, PyAny>> {
        let (class, addr_int, prefix_len) = match ip_net {
            ipnetwork::IpNetwork::V4(v4) => (
                self.ipv4_network_cls.bind(py),
                u32::from(v4.ip()) as u128,
                v4.prefix(),
            ),
            ipnetwork::IpNetwork::V6(v6) => (
                self.ipv6_network_cls.bind(py),
                u128::from(v6.ip()),
                v6.prefix(),
            ),
        };
        class.call1(((addr_int, prefix_len),))
    }
}

type MmapWithin<'a> = Within<'a, Mmap>;
type MemoryWithin<'a> = Within<'a, Vec<u8>>;

self_cell!(
    struct MmapWithinCell {
        owner: Arc<ReaderSource>,

        #[covariant]
        dependent: MmapWithin,
    }
);

self_cell!(
    struct MemoryWithinCell {
        owner: Arc<ReaderSource>,

        #[covariant]
        dependent: MemoryWithin,
    }
);

enum ReaderWithin {
    Mmap(MmapWithinCell),
    Memory(MemoryWithinCell),
}

/// Result from the within iterator, containing network and decoded data.
struct WithinResult {
    ip_net: ipnetwork::IpNetwork,
    data: PyDecodedValue,
}

/// The outcome of one iteration step.
enum Step {
    Item(WithinResult),
    /// The step used `VISIT_BUDGET` before it found a network.
    Paused,
    Done,
}

#[inline]
fn process_within_lookup<S: AsRef<[u8]>>(
    lookup_result: maxminddb_crate::LookupResult<'_, S>,
) -> Result<WithinResult, MaxMindDbError> {
    let network = lookup_result.network()?;
    let ip_net = ipnetwork::IpNetwork::new(network.network(), network.prefix()).map_err(|err| {
        MaxMindDbError::InvalidDatabase {
            message: format!("Invalid network from database: {err}"),
            offset: None,
        }
    })?;
    let data: Option<PyDecodedValue> = lookup_result.decode()?;
    let data = data.ok_or_else(|| MaxMindDbError::InvalidDatabase {
        message: "No data in database record".to_string(),
        offset: None,
    })?;
    Ok(WithinResult { ip_net, data })
}

#[inline]
fn step_within<S: AsRef<[u8]>>(iter: &mut Within<'_, S>) -> Result<Step, MaxMindDbError> {
    Ok(match iter.next_with_budget(VISIT_BUDGET)? {
        WithinStep::Item(lookup) => Step::Item(process_within_lookup(lookup)?),
        WithinStep::Paused => Step::Paused,
        WithinStep::Done => Step::Done,
    })
}

impl ReaderWithin {
    fn new(
        reader: Arc<ReaderSource>,
        network: ipnetwork::IpNetwork,
    ) -> Result<Self, maxminddb_crate::MaxMindDbError> {
        let options = WithinOptions::default();
        match reader.as_ref() {
            ReaderSource::Mmap(_) => Ok(Self::Mmap(MmapWithinCell::try_new(
                reader,
                move |reader| match reader.as_ref() {
                    ReaderSource::Mmap(inner) => inner.within(network, options),
                    ReaderSource::Memory(_) => {
                        unreachable!("reader source changed while building iterator")
                    }
                },
            )?)),
            ReaderSource::Memory(_) => Ok(Self::Memory(MemoryWithinCell::try_new(
                reader,
                move |reader| match reader.as_ref() {
                    ReaderSource::Mmap(_) => {
                        unreachable!("reader source changed while building iterator")
                    }
                    ReaderSource::Memory(inner) => inner.within(network, options),
                },
            )?)),
        }
    }

    fn step(&mut self) -> Result<Step, MaxMindDbError> {
        match self {
            ReaderWithin::Mmap(cell) => cell.with_dependent_mut(|_, iter| step_within(iter)),
            ReaderWithin::Memory(cell) => cell.with_dependent_mut(|_, iter| step_within(iter)),
        }
    }
}

/// Return the netmask address for each prefix length from 0 to `bits`. These
/// are the objects that `_make_netmask` caches, which the `ipaddress`
/// constructors also use.
fn netmasks(network_cls: &Bound<'_, PyAny>, bits: u32) -> PyResult<Box<[Py<PyAny>]>> {
    let make_netmask = network_cls.getattr(pyo3::intern!(network_cls.py(), "_make_netmask"))?;
    (0..=bits)
        .map(|prefix| Ok(make_netmask.call1((prefix,))?.get_item(0)?.unbind()))
        .collect()
}

/// Report whether an error from the netmask lookup, direct construction, or
/// the network check means the direct path does not fit this Python's
/// `ipaddress`, for example a missing attribute or a changed `__new__`
/// signature. Other errors, such as `KeyboardInterrupt` or `MemoryError`, must
/// propagate instead of switching the iterator to the constructors.
fn is_mismatch_error(py: Python<'_>, err: &PyErr) -> bool {
    err.is_instance_of::<PyTypeError>(py)
        || err.is_instance_of::<PyAttributeError>(py)
        || err.is_instance_of::<PyValueError>(py)
}

/// The compiled functions from `NETWORK_CHECK_SOURCE`.
struct NetworkCheck {
    uses_stdlib_constructors: Py<PyAny>,
    matches: Py<PyAny>,
}

static NETWORK_CHECK: PyOnceLock<NetworkCheck> = PyOnceLock::new();

/// Return the compiled functions from `NETWORK_CHECK_SOURCE`.
fn network_check(py: Python<'_>) -> PyResult<&'static NetworkCheck> {
    if let Some(check) = NETWORK_CHECK.get(py) {
        return Ok(check);
    }
    // Compile outside the lock. Compiling can run a GC finalizer, and a
    // finalizer that starts an iteration would re-enter the lock. Run the
    // source in a plain namespace so it leaves nothing in sys.modules.
    let namespace = PyDict::new(py);
    py.run(NETWORK_CHECK_SOURCE, Some(&namespace), None)?;
    let function = |name: &str| -> PyResult<Py<PyAny>> {
        Ok(namespace
            .get_item(name)?
            .ok_or_else(|| PyRuntimeError::new_err(format!("network check defines no `{name}`")))?
            .unbind())
    };
    let check = NetworkCheck {
        uses_stdlib_constructors: function("uses_stdlib_constructors")?,
        matches: function("matches")?,
    };
    Ok(NETWORK_CHECK.get_or_init(py, || check))
}
