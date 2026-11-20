//! Raw Ethernet frames through libpcap (Npcap on Windows), as dante_mapper/avb.py's
//! PcapTransport: Milan / AVB (AVTP, EtherType 0x22F0) and switches' LLDP / CDP announcements.
//!
//! libpcap is loaded when a capture is opened (macOS has it built in; Windows needs Npcap),
//! so building the native core needs no libpcap files. The handle never blocks: recv() polls
//! with the Python lock released, so other threads and the window keep running.

use libloading::{Library, Symbol};
use pyo3::exceptions::{PyOSError, PyValueError};
use pyo3::prelude::*;
use pyo3::types::PyBytes;
use std::ffi::{c_char, c_int, c_long, c_uint, c_void, CStr, CString};
use std::sync::Mutex;
use std::time::{Duration, Instant};

#[repr(C)]
struct PktHdr {
    tv_sec: c_long,
    tv_usec: c_long,
    caplen: u32,
    len: u32,
}

#[repr(C)]
struct BpfProgram {
    bf_len: c_uint,
    bf_insns: *mut c_void,
}

type Handle = *mut c_void;

/// Where libpcap is, by system (the first that loads is used).
fn candidates() -> Vec<String> {
    if cfg!(windows) {
        let root = std::env::var("SystemRoot").unwrap_or_else(|_| r"C:\Windows".into());
        vec![
            format!(r"{}\System32\Npcap\wpcap.dll", root),
            "wpcap.dll".into(),
        ]
    } else if cfg!(target_os = "macos") {
        vec!["/usr/lib/libpcap.A.dylib".into(), "libpcap.dylib".into()]
    } else {
        vec![
            "libpcap.so.1".into(),
            "libpcap.so".into(),
            "libpcap.so.0.8".into(),
        ]
    }
}

/// Load one candidate. On Windows, Npcap's wpcap.dll needs Packet.dll from its own folder:
/// the folder of a full path is searched for it.
fn open_library(path: &str) -> Result<Library, libloading::Error> {
    #[cfg(windows)]
    {
        use libloading::os::windows::{Library as WinLibrary, LOAD_WITH_ALTERED_SEARCH_PATH};
        if path.contains('\\') {
            // SAFETY: as Library::new.
            return unsafe { WinLibrary::load_with_flags(path, LOAD_WITH_ALTERED_SEARCH_PATH) }
                .map(Library::from);
        }
    }
    // SAFETY: libpcap's initialisers have no requirements on the caller.
    unsafe { Library::new(path) }
}

fn load() -> Result<Library, String> {
    let mut last = String::new();
    for path in candidates() {
        match open_library(&path) {
            Ok(lib) => return Ok(lib),
            Err(err) => last = err.to_string(),
        }
    }
    Err(if cfg!(windows) {
        "libpcap not found (Windows: install Npcap)".into()
    } else {
        format!("libpcap not found ({})", last)
    })
}

pub struct Capture {
    lib: Library,
    handle: Handle,
}

// (The handle is used by one thread at a time: Pcap below keeps it behind a Mutex.)
unsafe impl Send for Capture {}

macro_rules! sym {
    ($lib:expr, $name:expr, $ty:ty) => {{
        // SAFETY: the type matches libpcap's declaration of this function.
        let s: Result<Symbol<$ty>, _> = unsafe { $lib.get($name) };
        s
    }};
}

impl Capture {
    fn error(&self) -> String {
        match sym!(
            self.lib,
            b"pcap_geterr\0",
            unsafe extern "C" fn(Handle) -> *const c_char
        ) {
            Ok(geterr) => {
                // SAFETY: an open handle; libpcap returns a NUL-terminated string it owns.
                let text = unsafe { geterr(self.handle) };
                if text.is_null() {
                    String::new()
                } else {
                    unsafe { CStr::from_ptr(text) }
                        .to_string_lossy()
                        .into_owned()
                }
            }
            Err(_) => String::new(),
        }
    }

    /// Open `device` (macOS: en0; Windows: \Device\NPF_{GUID}) for the frames `filter` admits.
    pub fn open(device: &str, filter: &str) -> Result<Capture, String> {
        let lib = load()?;
        let dev = CString::new(device).map_err(|_| "a device name with a NUL".to_string())?;
        let mut errbuf = [0 as c_char; 512];
        let create = sym!(
            lib,
            b"pcap_create\0",
            unsafe extern "C" fn(*const c_char, *mut c_char) -> Handle
        )
        .map_err(|e| e.to_string())?;
        // SAFETY: a NUL-terminated name and an error buffer of at least PCAP_ERRBUF_SIZE (256).
        let handle = unsafe { create(dev.as_ptr(), errbuf.as_mut_ptr()) };
        if handle.is_null() {
            let text = unsafe { CStr::from_ptr(errbuf.as_ptr()) }
                .to_string_lossy()
                .into_owned();
            return Err(format!("pcap: {}", text));
        }
        let cap = Capture { lib, handle };
        let set = |name: &[u8], value: c_int| {
            if let Ok(f) = sym!(cap.lib, name, unsafe extern "C" fn(Handle, c_int) -> c_int) {
                unsafe { f(cap.handle, value) };
            }
        };
        set(b"pcap_set_snaplen\0", 2048);
        set(b"pcap_set_promisc\0", 1);
        set(b"pcap_set_timeout\0", 10);
        // Each frame as it arrives (macOS's BPF otherwise holds them in its buffer).
        set(b"pcap_set_immediate_mode\0", 1);
        let activate = sym!(
            cap.lib,
            b"pcap_activate\0",
            unsafe extern "C" fn(Handle) -> c_int
        )
        .map_err(|e| e.to_string())?;
        if unsafe { activate(cap.handle) } < 0 {
            let why = cap.error();
            return Err(format!(
                "pcap: {} (run with sudo / as administrator)",
                if why.is_empty() {
                    format!("cannot open {}", device)
                } else {
                    why
                }
            ));
        }
        // Never block in pcap_next_ex (on some systems its timeout starts only when a frame
        // arrives, so a quiet network would stall): recv() polls instead.
        if let Ok(f) = sym!(
            cap.lib,
            b"pcap_setnonblock\0",
            unsafe extern "C" fn(Handle, c_int, *mut c_char) -> c_int
        ) {
            unsafe { f(cap.handle, 1, errbuf.as_mut_ptr()) };
        }
        let text = CString::new(filter).map_err(|_| "a filter with a NUL".to_string())?;
        let mut program = BpfProgram {
            bf_len: 0,
            bf_insns: std::ptr::null_mut(),
        };
        let compile = sym!(
            cap.lib,
            b"pcap_compile\0",
            unsafe extern "C" fn(Handle, *mut BpfProgram, *const c_char, c_int, u32) -> c_int
        );
        if let Ok(compile) = compile {
            if unsafe { compile(cap.handle, &mut program, text.as_ptr(), 1, 0) } == 0 {
                if let Ok(f) = sym!(
                    cap.lib,
                    b"pcap_setfilter\0",
                    unsafe extern "C" fn(Handle, *mut BpfProgram) -> c_int
                ) {
                    unsafe { f(cap.handle, &mut program) };
                }
                if let Ok(f) = sym!(
                    cap.lib,
                    b"pcap_freecode\0",
                    unsafe extern "C" fn(*mut BpfProgram)
                ) {
                    unsafe { f(&mut program) };
                }
            }
        }
        Ok(cap)
    }

    pub fn send(&self, frame: &[u8]) -> Result<(), String> {
        let f = sym!(
            self.lib,
            b"pcap_sendpacket\0",
            unsafe extern "C" fn(Handle, *const u8, c_int) -> c_int
        )
        .map_err(|e| e.to_string())?;
        if unsafe { f(self.handle, frame.as_ptr(), frame.len() as c_int) } != 0 {
            return Err(format!("pcap: send failed: {}", self.error()));
        }
        Ok(())
    }

    /// The next frame, or None if none came within `timeout`.
    pub fn recv(&self, timeout: Duration) -> Result<Option<Vec<u8>>, String> {
        let next = sym!(
            self.lib,
            b"pcap_next_ex\0",
            unsafe extern "C" fn(Handle, *mut *mut PktHdr, *mut *const u8) -> c_int
        )
        .map_err(|e| e.to_string())?;
        let deadline = Instant::now() + timeout;
        loop {
            let mut header: *mut PktHdr = std::ptr::null_mut();
            let mut data: *const u8 = std::ptr::null();
            // SAFETY: an open handle; on 1 libpcap fills both pointers, valid until the next call.
            let result = unsafe { next(self.handle, &mut header, &mut data) };
            if result == 1 && !header.is_null() && !data.is_null() {
                let len = unsafe { (*header).caplen } as usize;
                return Ok(Some(
                    unsafe { std::slice::from_raw_parts(data, len) }.to_vec(),
                ));
            }
            if result < 0 {
                return Err(format!("pcap: {}", self.error()));
            }
            if Instant::now() >= deadline {
                return Ok(None);
            }
            std::thread::sleep(Duration::from_millis(1));
        }
    }
}

impl Drop for Capture {
    fn drop(&mut self) {
        if let Ok(close) = sym!(self.lib, b"pcap_close\0", unsafe extern "C" fn(Handle)) {
            unsafe { close(self.handle) };
        }
    }
}

/// Python: nm_core.Pcap(device, filter) with send(frame), recv(timeout) -> bytes or None, and
/// close(). Raises OSError when libpcap is missing or the device cannot be opened.
#[pyclass(module = "nm_core")]
pub struct Pcap {
    capture: Mutex<Option<Capture>>,
}

#[pymethods]
impl Pcap {
    #[new]
    fn new(py: Python<'_>, device: &str, filter: &str) -> PyResult<Pcap> {
        let (device, filter) = (device.to_owned(), filter.to_owned());
        let capture = py
            .allow_threads(move || Capture::open(&device, &filter))
            .map_err(PyOSError::new_err)?;
        Ok(Pcap {
            capture: Mutex::new(Some(capture)),
        })
    }

    fn send(&self, py: Python<'_>, frame: Vec<u8>) -> PyResult<()> {
        py.allow_threads(
            || match &*self.capture.lock().unwrap_or_else(|e| e.into_inner()) {
                Some(c) => c.send(&frame),
                None => Err("pcap: closed".into()),
            },
        )
        .map_err(PyOSError::new_err)
    }

    fn recv(&self, py: Python<'_>, timeout: f64) -> PyResult<Option<Py<PyBytes>>> {
        if !timeout.is_finite() || timeout < 0.0 {
            return Err(PyValueError::new_err("a timeout of 0 seconds or more"));
        }
        let got = py
            .allow_threads(
                || match &*self.capture.lock().unwrap_or_else(|e| e.into_inner()) {
                    Some(c) => c.recv(Duration::from_secs_f64(timeout)),
                    None => Ok(None),
                },
            )
            .map_err(PyOSError::new_err)?;
        Ok(got.map(|frame| PyBytes::new(py, &frame).unbind()))
    }

    fn close(&self) {
        self.capture
            .lock()
            .unwrap_or_else(|e| e.into_inner())
            .take();
    }
}
