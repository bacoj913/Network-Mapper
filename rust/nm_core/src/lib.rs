//! Network Mapper's native core: parts of the app that run as compiled code, imported from
//! Python as `nm_core`. Each part keeps a Python version as a fallback, and both read and
//! write the same data.
//!
//!     profile   locked company profiles (.nmprofile): see dante_mapper/profilelock.py
//!     pacing    the scan's packet rate limit (#34): see dante_mapper/pacing.py

use pyo3::prelude::*;

pub mod pacing;
pub mod profile;

#[pymodule]
fn nm_core(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("__version__", env!("CARGO_PKG_VERSION"))?;
    m.add_function(wrap_pyfunction!(profile::profile_lock, m)?)?;
    m.add_function(wrap_pyfunction!(profile::profile_unlock, m)?)?;
    m.add_class::<pacing::Pacer>()?;
    Ok(())
}
