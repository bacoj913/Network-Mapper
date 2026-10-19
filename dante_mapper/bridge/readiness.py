"""What the bridge needs before it can run, checked against the network as scanned.

Each check is {"key", "state", "title", "detail"}, its state one of:

    ok        in place
    warning   may be a problem; it can't be told from here, or it's worth checking
    blocked   must be put right first
    todo      a part of the bridge itself that isn't built yet
"""

import os
import sys

from .config import BridgeConfig

STATES = ("ok", "warning", "blocked", "todo")


def raw_ethernet():
    """Whether this computer can send and receive raw Ethernet (AVB) frames now."""
    if sys.platform == "darwin":
        from .. import engine
        try:
            return bool(engine.bpf_ready())
        except Exception:  # an odd system: say no rather than fail
            return False
    if sys.platform.startswith("linux"):
        return hasattr(os, "geteuid") and os.geteuid() == 0
    return False  # Windows: Npcap, still to be tried


def _check(key, state, title, detail):
    """One checklist item: {"key", "state" (ok / warning / blocked / todo), "title", "detail"}."""
    return {"key": key, "state": state, "title": title, "detail": detail}


def checks(config, model, allow_changes, raw_ok=None):
    """The checklist for `config` (a BridgeConfig or its dict) on the network `model`."""
    if not isinstance(config, BridgeConfig):
        config = BridgeConfig.from_dict(config)
    model = model or {"devices": [], "clock": {}}
    devices = model.get("devices") or []
    names = {d["id"]: d["name"] for d in devices}
    names.update({s.get("mac"): s["name"] for s in model.get("switches") or [] if s.get("mac")})

    def who(entry):
        """A clock's name: its device, its switch, else its IP, MAC or grandmaster id."""
        return names.get(entry.get("device")) or names.get(entry.get("mac")) or \
            entry.get("ip") or entry.get("mac") or entry.get("grandmaster")
    out = []
    out.append(_check("changes", "ok" if allow_changes else "blocked", "Bridge turned on",
                      "Settings → Beta → Dante ↔ Milan Bridge: the bridge sends streams and "
                      "announces itself on the network." if not allow_changes else
                      "The bridge may send streams and announce itself."))
    problems = config.problems()
    out.append(_check("config", "blocked" if problems else "ok", "Bridge settings",
                      "; ".join(problems) if problems else "%s at %g kHz: %d channels to Milan, "
                      "%d to Dante" % (config.name, config.rate / 1000, config.to_milan,
                                       config.to_dante)))
    # The Dante side.
    dante = [d for d in devices if d.get("dante")]
    clock = model.get("clock") or {}
    leaders = clock.get("leaders") or []
    if not dante:
        out.append(_check("dante", "blocked", "Dante devices", "None found on the network"))
    else:
        out.append(_check("dante", "ok", "Dante devices", "%d found" % len(dante)))
        out.append(_check("ptp", "ok" if leaders else "warning", "Dante clock (PTP)",
                          "Leader: %s" % ", ".join(str(who(x)) for x in leaders) if leaders else
                          "No PTP leader seen: AES67 needs one on PTPv2 (Dante's AES67 mode "
                          "provides it)"))
        rates = sorted({d.get("sample_rate") for d in dante if d.get("sample_rate")})
        if rates and config.rate not in rates:
            out.append(_check("rate", "blocked", "Sample rate", "The bridge is set to %g kHz; "
                              "the Dante devices run at %s" % (config.rate / 1000, ", ".join(
                                  "%g kHz" % (r / 1000) for r in rates))))
        elif len(rates) > 1:
            out.append(_check("rate", "warning", "Sample rate", "Dante devices at more than one "
                              "rate (%s): only those at %g kHz can be bridged" % (
                                  ", ".join("%g kHz" % (r / 1000) for r in rates),
                                  config.rate / 1000)))
        else:
            out.append(_check("rate", "ok", "Sample rate", "%g kHz on both sides"
                              % (config.rate / 1000)))
        out.append(_check("aes67", "warning", "AES67 mode on the Dante devices",
                          "Dante devices speak to the bridge in AES67: turn it on for each one "
                          "in Dante Controller (Device View → AES67 Config) and reboot it. "
                          "This scan can't see that setting."))
    # The Milan side.
    entities = [d for d in devices if d.get("avb")]
    gptp = clock.get("gptp") or []
    if not entities:
        out.append(_check("milan", "warning", "Milan / AVB devices",
                          "None found: the bridge can still offer its streams, for Milan "
                          "devices added later"))
    else:
        milan = sum(1 for d in entities if "Milan" in (d.get("protocols") or []))
        out.append(_check("milan", "ok", "Milan / AVB devices", "%d found (%d Milan)"
                          % (len(entities), milan)))
    out.append(_check("gptp", "ok" if gptp else "blocked", "AVB clock (gPTP)",
                      "Grandmaster: %s" % ", ".join(str(who(g)) for g in gptp) if gptp else
                      "No gPTP grandmaster seen: AVB streams need AVB switches running gPTP"))
    raw = raw_ethernet() if raw_ok is None else raw_ok
    out.append(_check("raw", "ok" if raw else "blocked", "Raw Ethernet access",
                      "This computer can send AVB frames" if raw else
                      "AVB needs raw Ethernet: on a Mac, Scan → Set Up Milan / AVB Access; on "
                      "Linux, run as root"))
    # The bridge itself.
    out.append(_check("clocks", "todo", "One clock for both sides",
                      "Dante's PTP and AVB's gPTP are separate clocks. The bridge will resample "
                      "between them (or follow one, when both share a grandmaster)."))
    out.append(_check("entity", "todo", "Milan entity (AECP, ACMP, MSRP)",
                      "Answering Hive and Milan Manager, accepting connections and reserving "
                      "bandwidth: not built yet."))
    out.append(_check("engine", "todo", "Audio engine",
                      "Receiving and sending the audio in time on both sides: not built yet."))
    return out


def can_start(results):
    """True if nothing on the checklist is blocked or still to be built."""
    return all(c["state"] in ("ok", "warning") for c in results)


def blocking(results):
    """The checklist items that stop the bridge starting: blocked, or not built yet."""
    return [c for c in results if c["state"] in ("blocked", "todo")]
