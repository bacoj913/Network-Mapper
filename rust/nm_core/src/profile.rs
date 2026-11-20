//! Locked company profiles, as dante_mapper/profilelock.py writes them: JSON
//! {"network_mapper_profile": 2, "kdf": "pbkdf2-sha256", "iterations", "salt", "nonce",
//! "data"} (binary fields in base64). The vendor key is stretched with PBKDF2-HMAC-SHA256
//! into a 256-bit key; the profile is encrypted with AES-256-GCM, with CONTEXT bound in.

use aes_gcm::aead::{Aead, KeyInit, Payload};
use aes_gcm::{Aes256Gcm, Nonce};
use base64::engine::general_purpose::STANDARD as B64;
use base64::Engine;
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use sha2::Sha256;

pub const FORMAT: i64 = 2;
pub const ITERATIONS: u32 = 600_000;
pub const CONTEXT: &[u8] = b"network-mapper naming profile 2";
const MAX_ITERATIONS: u32 = 50_000_000; // (a file asking for more is not one of ours)

#[derive(Debug, PartialEq)]
pub enum Error {
    NoKey,
    NotLocked,
    WrongKey,
}

impl Error {
    fn text(&self) -> &'static str {
        match self {
            Error::NoKey => "A vendor key is needed",
            Error::NotLocked => "Not a locked profile",
            Error::WrongKey => "Wrong vendor key, or the file has been changed",
        }
    }
}

fn cipher(key: &str, salt: &[u8], iterations: u32) -> Aes256Gcm {
    let mut derived = [0u8; 32];
    pbkdf2::pbkdf2_hmac::<Sha256>(key.as_bytes(), salt, iterations, &mut derived);
    Aes256Gcm::new_from_slice(&derived).expect("a 32-byte key")
}

/// The locked file's contents for a profile's JSON text.
pub fn lock(text: &str, key: &str, iterations: u32) -> Result<String, Error> {
    if key.is_empty() {
        return Err(Error::NoKey);
    }
    if iterations == 0 || iterations > MAX_ITERATIONS {
        return Err(Error::NotLocked);
    }
    let mut salt = [0u8; 16];
    let mut nonce = [0u8; 12];
    getrandom::getrandom(&mut salt).expect("random bytes");
    getrandom::getrandom(&mut nonce).expect("random bytes");
    let data = cipher(key, &salt, iterations)
        .encrypt(
            Nonce::from_slice(&nonce),
            Payload {
                msg: text.as_bytes(),
                aad: CONTEXT,
            },
        )
        .map_err(|_| Error::NotLocked)?;
    // (The same layout as the Python version writes: json.dumps(..., indent=1).)
    Ok(format!(
        "{{\n \"network_mapper_profile\": {},\n \"kdf\": \"pbkdf2-sha256\",\n \
         \"iterations\": {},\n \"salt\": \"{}\",\n \"nonce\": \"{}\",\n \"data\": \"{}\"\n}}",
        FORMAT,
        iterations,
        B64.encode(salt),
        B64.encode(nonce),
        B64.encode(data)
    ))
}

/// A locked profile's JSON text, opened with `key`.
pub fn unlock(text: &str, key: &str) -> Result<String, Error> {
    let bx: serde_json::Value = serde_json::from_str(text).map_err(|_| Error::NotLocked)?;
    if bx.get("network_mapper_profile").and_then(|v| v.as_i64()) != Some(FORMAT) {
        return Err(Error::NotLocked);
    }
    let field = |name: &str| -> Result<Vec<u8>, Error> {
        let s = bx
            .get(name)
            .and_then(|v| v.as_str())
            .ok_or(Error::NotLocked)?;
        B64.decode(s).map_err(|_| Error::NotLocked)
    };
    let (salt, nonce, data) = (field("salt")?, field("nonce")?, field("data")?);
    let iterations = bx
        .get("iterations")
        .and_then(|v| {
            v.as_u64()
                .or_else(|| v.as_str().and_then(|s| s.trim().parse().ok()))
        })
        .ok_or(Error::NotLocked)?;
    if iterations == 0 || iterations > MAX_ITERATIONS as u64 || nonce.len() != 12 {
        return Err(Error::NotLocked);
    }
    let plain = cipher(key, &salt, iterations as u32)
        .decrypt(
            Nonce::from_slice(&nonce),
            Payload {
                msg: &data,
                aad: CONTEXT,
            },
        )
        .map_err(|_| Error::WrongKey)?;
    String::from_utf8(plain).map_err(|_| Error::WrongKey)
}

/// Python: nm_core.profile_lock(text, key, iterations=600000) -> str. Raises ValueError.
#[pyfunction]
#[pyo3(signature = (text, key, iterations = ITERATIONS))]
pub fn profile_lock(py: Python<'_>, text: &str, key: &str, iterations: u32) -> PyResult<String> {
    let (text, key) = (text.to_owned(), key.to_owned());
    py.allow_threads(move || lock(&text, &key, iterations))
        .map_err(|e| PyValueError::new_err(e.text()))
}

/// Python: nm_core.profile_unlock(text, key) -> str. Raises ValueError for a wrong key or a
/// damaged, changed or foreign file.
#[pyfunction]
pub fn profile_unlock(py: Python<'_>, text: &str, key: &str) -> PyResult<String> {
    let (text, key) = (text.to_owned(), key.to_owned());
    py.allow_threads(move || unlock(&text, &key))
        .map_err(|e| PyValueError::new_err(e.text()))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn round_trip() {
        let locked = lock("{\"naming\": {}}", "made-up key", 1000).unwrap();
        assert_eq!(unlock(&locked, "made-up key").unwrap(), "{\"naming\": {}}");
        assert_eq!(unlock(&locked, "other key"), Err(Error::WrongKey));
    }

    #[test]
    fn refused() {
        assert_eq!(lock("{}", "", 1000), Err(Error::NoKey));
        assert_eq!(unlock("{}", "k"), Err(Error::NotLocked));
        assert_eq!(unlock("not json", "k"), Err(Error::NotLocked));
        let locked = lock("{}", "k", 1000).unwrap();
        let changed = locked.replace("\"iterations\": 1000", "\"iterations\": 0");
        assert_eq!(unlock(&changed, "k"), Err(Error::NotLocked));
    }
}
