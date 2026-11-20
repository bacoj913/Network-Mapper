# Native core (nm_core)

Parts of Network Mapper that run as compiled Rust code, imported from Python as `nm_core`.
Each part keeps its Python version as a fallback: the app runs the same without the native
core, and both versions read and write the same data.

| Part | Python module | Rust |
|---|---|---|
| Locked company profiles (.nmprofile) | `dante_mapper/profilelock.py` | `nm_core/src/profile.rs` |
| Raw Ethernet capture on macOS / Windows (Milan / AVB, LLDP) | `dante_mapper/avb.py` (`PcapTransport`) | `nm_core/src/capture.rs` |

## Build

Needs Rust (https://rustup.rs) and Python 3.9 or newer. No libpcap files are needed to build:
the capture loads libpcap (Npcap on Windows) when it is opened.

```
python -m pip install "maturin>=1.5,<2"
python -m pip install --no-deps ./rust/nm_core
```

`packaging/build.py` and the GitHub build do this when Rust is installed.

## Checks

```
cd rust/nm_core && cargo test --lib && cargo clippy -- -D warnings
python -m unittest tests.test_profilelock tests.test_discovery   (capture: Linux, root, libpcap)
```
