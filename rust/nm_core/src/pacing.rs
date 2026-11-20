//! Scan pacing, as dante_mapper/pacing.py: at most `rate` packets a second, in bursts of at
//! most `burst`, for any number of threads. Each packet is due one interval after the one
//! before, with up to `burst` packets early. The wait sleeps until about a millisecond before
//! the packet is due and then yields until it is (an operating system's sleep can overshoot by
//! several milliseconds, notably on Windows).

use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use std::sync::Mutex;
use std::time::{Duration, Instant};

pub struct Limit {
    interval: Duration,
    tolerance: Duration,
    due: Mutex<Option<Instant>>,
}

impl Limit {
    pub fn new(rate: f64, burst: u32) -> Option<Limit> {
        if !(rate.is_finite() && rate > 0.0) {
            return None;
        }
        let interval = Duration::from_secs_f64(1.0 / rate);
        Some(Limit {
            interval,
            tolerance: interval * burst.saturating_sub(1),
            due: Mutex::new(None),
        })
    }

    /// When this call's packet may go (and the next one's due time moved on).
    pub fn take(&self, now: Instant) -> Instant {
        let mut due = self.due.lock().unwrap_or_else(|e| e.into_inner());
        let mine = match *due {
            Some(d) if d > now => d,
            _ => now,
        };
        *due = Some(mine + self.interval);
        mine.checked_sub(self.tolerance)
            .map_or(now, |at| at.max(now))
    }

    pub fn interval(&self) -> f64 {
        self.interval.as_secs_f64()
    }
}

/// Sleep until `at`: most of the time asleep, the last millisecond yielding.
pub fn sleep_until(at: Instant) {
    const SPIN: Duration = Duration::from_millis(1);
    loop {
        let now = Instant::now();
        if now >= at {
            return;
        }
        let left = at - now;
        if left > SPIN {
            std::thread::sleep(left - SPIN);
        } else {
            std::thread::yield_now();
        }
    }
}

/// Python: nm_core.Pacer(rate=100.0, burst=10); .wait() blocks (other Python threads run).
#[pyclass(module = "nm_core", frozen)]
pub struct Pacer {
    limit: Limit,
}

#[pymethods]
impl Pacer {
    #[new]
    #[pyo3(signature = (rate = 100.0, burst = 10))]
    fn new(rate: f64, burst: u32) -> PyResult<Pacer> {
        Limit::new(rate, burst)
            .map(|limit| Pacer { limit })
            .ok_or_else(|| PyValueError::new_err("The rate must be above 0"))
    }

    /// Wait until the next packet may go.
    fn wait(&self, py: Python<'_>) {
        let at = self.limit.take(Instant::now());
        if at > Instant::now() {
            py.allow_threads(|| sleep_until(at));
        }
    }

    /// Seconds between packets.
    #[getter]
    fn interval(&self) -> f64 {
        self.limit.interval()
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn burst_then_steady() {
        let limit = Limit::new(100.0, 3).unwrap();
        let t0 = Instant::now();
        let waits: Vec<u128> = (0..6)
            .map(|_| (limit.take(t0).saturating_duration_since(t0)).as_millis())
            .collect();
        assert_eq!(waits, vec![0, 0, 0, 10, 20, 30]);
    }

    #[test]
    fn pause_refills() {
        let limit = Limit::new(100.0, 2).unwrap();
        let t0 = Instant::now();
        for _ in 0..3 {
            limit.take(t0);
        }
        let later = t0 + Duration::from_secs(1);
        assert_eq!(limit.take(later), later);
        assert_eq!(limit.take(later), later);
    }

    #[test]
    fn refuses_no_rate() {
        assert!(Limit::new(0.0, 1).is_none());
        assert!(Limit::new(f64::NAN, 1).is_none());
    }

    #[test]
    fn sleeps_on_time() {
        let at = Instant::now() + Duration::from_millis(15);
        sleep_until(at);
        let late = Instant::now() - at;
        assert!(late < Duration::from_millis(2), "late by {:?}", late);
    }
}
