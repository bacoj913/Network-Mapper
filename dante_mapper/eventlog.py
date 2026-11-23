"""The event log: the changes from one scan to the next.

Each scan's map is compared with the previous one, and each difference becomes an entry:

    problems    an issue appearing (as an error, warning or note) and clearing again; these
                include problems that devices report themselves (Dante subscription failures,
                AVB and Powersoft errors) and the switch checks
    devices     a device or switch going offline, and coming back or appearing
    clock       the clock leader changing, or no leader at all
    ports       a switch port's input errors or output discards increasing
    Milan       the error counters that a Milan / AVB device keeps increasing: on a stream
                input (media lock lost, interrupted, lost packets, late or early timestamps),
                on its network link (down, CRC errors, gPTP grandmaster changed) and on its
                media clock (lock lost); and its counters being reset (it restarted)

Entries are plain dicts, so that they can be saved as JSON:

    {"time": seconds since 1970, "severity": "error" | "warning" | "info" | "ok",
     "source": "AMP-FILL" or "SW-STAGE Gi1/0/6", "text": "...",
     "device": device id or None, "switch": switch id or None}
"""

import csv
import io
import re
import time


def _natural(text):
    """A sort key for names in numerical order: 2 before 10, 192.168.0.9 before 192.168.0.10."""
    return re.sub(r"\d+", lambda m: m.group().zfill(12), str(text or "").lower())


SEVERITIES = ("error", "warning", "info", "ok")
LABELS = {"error": "Error", "warning": "Warning", "info": "Info", "ok": "Cleared"}
LIMIT = 1000  # the number of entries kept


def entry(severity, source, text, device=None, switch=None, when=None):
    """One log entry (see the module docstring); `when` defaults to now."""
    return {"time": when if when is not None else time.time(), "severity": severity,
            "source": source or "", "text": text, "device": device, "switch": switch}


def _issue_key(issue):
    """The key that identifies two issues as the same problem from one scan to the next."""
    # Counts in an issue's text change from scan to scan ("1342 input errors") while the
    # problem stays the same. The port counters are logged separately.
    return (issue.get("device"), issue.get("switch"), re.sub(r"\d+", "#", issue["text"]))


def _names(model):
    """The map's names: ({device id: name}, {switch id: name})."""
    devices = {d["id"]: d["name"] for d in model["devices"]}
    switches = {s["id"]: s["name"] for s in model["switches"]}
    return devices, switches


def _source(issue, devices, switches):
    """The subject of an issue, for the Log's Source column: its device, switch, or "Network"."""
    return devices.get(issue.get("device")) or switches.get(issue.get("switch")) or "Network"


def _leaders(model):
    """The map's clock leaders, by device id (or by MAC or IP when they are not on the map)."""
    leaders = (model.get("clock") or {}).get("leaders") or []
    return {(leader.get("device") or leader.get("mac") or leader.get("ip")): leader
            for leader in leaders}


def _leader_name(leader, devices):
    """A clock leader's name for the Log: its device's name, else its IP or MAC."""
    return devices.get(leader.get("device")) or leader.get("ip") or leader.get("mac") or "?"


def _on_port(model):
    """{(switch id, port key): [device names]}"""
    out = {}
    for d in model["devices"]:
        for a in d.get("attachments") or []:
            out.setdefault((a["switch"], str(a["if"])), []).append(d["name"])
    return out


# Milan / AVB GET_COUNTERS: (counter, severity, the text for an increase of n)
STREAM_COUNTERS = (
    ("media_unlocked", "error", "lost media lock {times}"),
    ("stream_interrupted", "error", "interrupted {times}"),
    ("unsupported_format", "error", "{n} packets in an unsupported format"),
    ("seq_num_mismatch", "warning", "{n} packets lost (sequence number errors)"),
    ("media_reset", "warning", "{n} media resets"),
    ("late_timestamp", "warning", "{n} late timestamps (latency possibly too short)"),
    ("early_timestamp", "warning", "{n} early timestamps"),
    ("timestamp_uncertain", "warning", "{n} uncertain timestamps"),
)
INTERFACE_COUNTERS = (
    ("link_down", "error", "went down {times}"),
    ("rx_crc_error", "warning", "{n} frames with CRC errors (possibly a cable fault)"),
    ("gptp_gm_changed", "warning", "gPTP grandmaster changed {times}"),
)
CLOCK_COUNTERS = (("unlocked", "error", "lost lock {times}"),)


def times(n):
    """A count as words: "once", "twice", "3 times"."""
    return {1: "once", 2: "twice"}.get(n, "%d times" % n)


def link_name(index, links):
    """A Milan device's network link, as the Log and Details name it."""
    if links < 2:
        return "Network link"
    return ("Primary link", "Secondary link")[int(index)] if int(index) < 2 else \
        "Link %s" % index


def _avb_changes(old_device, device, add):
    """Log what a Milan / AVB device's own error counters show between two scans: each counter
    that increased becomes an entry via `add`; counters that decreased mean it restarted."""
    before = (old_device.get("avb") or {}).get("counters")
    after = (device.get("avb") or {}).get("counters")
    if not before or not after:
        return
    parts = [("Stream in %s" % uid, before["streams_in"].get(uid), counters, STREAM_COUNTERS)
             for uid, counters in sorted(after["streams_in"].items(), key=lambda kv: int(kv[0]))]
    parts += [(link_name(index, len(after["interfaces"])),
               before["interfaces"].get(index), counters, INTERFACE_COUNTERS)
              for index, counters in sorted(after["interfaces"].items())]
    parts.append(("Media clock", before.get("clock"), after.get("clock"), CLOCK_COUNTERS))
    restarted = False
    for where, was, now, wanted in parts:
        if not was or not now:
            continue
        if any(now.get(k, 0) < was.get(k, 0) for k in was if k in now):
            restarted = True  # counters reset: nothing to compare until the next scan
            continue
        for counter, severity, what in wanted:
            n = now.get(counter, 0) - was.get(counter, 0)
            if counter in now and counter in was and n > 0:
                add(severity, device["name"], "%s: %s (%d in all)" % (
                    where, what.format(n=n, times=times(n)), now[counter]),
                    device=device["id"])
    if restarted:
        add("info", device["name"], "Restarted: its error counters started again from 0",
            device=device["id"])


def summary(model):
    """"12 devices, 3 switches, 20 flows": the size of a map in a few words; after a scan,
    how long it took and each stage of it (#70): "… in 34.2 s: mDNS 4.0 s, …"."""
    text = "%d devices, %d switches, %d flows" % (
        len(model["devices"]), len(model["switches"]), len(model["flows"]))
    if model.get("timings"):
        from . import topology
        text += " in " + topology.stages_text(model["timings"])
    return text


def _about(device):
    """" (Amplifier, 192.168.10.31)": a device's role and address, for a Log entry."""
    parts = [x for x in (device.get("role"), ", ".join(device.get("ips") or [])) if x]
    return " (%s)" % " · ".join(parts) if parts else ""


def compact(model):
    """The parts of a map that changes() needs to compare a later map with it. It is kept between
    runs, so that the first scan after starting the application logs what changed while it
    was closed."""
    # Only what changes() reads: names and addresses, AVB counters, switch uptimes and port
    # error counters, the issues and the clock leaders. Flows are omitted: they are not compared.
    return {
        "generated": model.get("generated"),
        "devices": [{k: d.get(k) for k in ("id", "name", "kind", "role", "ips", "host")} |
                    ({"avb": {"counters": (d.get("avb") or {}).get("counters")}}
                     if d.get("avb") else {}) for d in model["devices"]],
        "switches": [{"id": s["id"], "name": s["name"], "ip": s.get("ip"),
                      "info": {"uptime_s": (s.get("info") or {}).get("uptime_s")}, "ports": {
            key: {k: p.get(k) for k in ("name", "in_errors", "out_discards")}
            for key, p in (s.get("ports") or {}).items()}} for s in model["switches"]],
        "issues": model["issues"],
        "clock": {"leaders": (model.get("clock") or {}).get("leaders") or []},
        "flows": [],
    }


SCANNER_TROUBLE = re.compile(r"failed|error|not searched|timed? ?out|denied|no answer|"
                             r"refused|unreachable|^\s*AVB: |^\s*Switch [^:]+: |names: ", re.I)


def scanner_entries(lines, seen, when=None):
    """The scanner's own warnings (a switch not answering, AVB not searched, a cable test
    failing) among its progress lines, each once; `seen` is the set of lines already logged."""
    out = []
    for line in lines:
        text = line.strip()
        if text and text not in seen and SCANNER_TROUBLE.search(text):
            seen.add(text)
            out.append(entry("warning", "Scanner", text, when=when))
    return out


def still_present(old_device, devices):
    """Whether a device of an earlier map is in `devices` under another id: the same address
    (a device renamed, or two entries for one switch merged), the same MAC (a new address from
    DHCP), or its name as a device's name or DNS host name."""
    ips = set(old_device.get("ips") or [])
    if ips and any(ips & set(d.get("ips") or []) for d in devices):
        return True
    macs = {m.lower() for m in old_device.get("macs") or []}
    if macs and any(macs & {m.lower() for m in d.get("macs") or []} for d in devices):
        return True
    name = (old_device.get("name") or "").lower()
    return bool(name) and any(name in {(d.get("name") or "").lower(),
                                       (d.get("host") or "").lower(),
                                       (d.get("host") or "").lower().split(".")[0]}
                              for d in devices)


def changes(old, new, when=None):
    """The entries for the change from map `old` (None for the first scan) to map `new`."""
    when = when if when is not None else (new.get("generated") or time.time())
    devices, switches = _names(new)
    out = []

    def add(*args, **kwargs):
        """Log an entry at the time of this scan."""
        out.append(entry(*args, when=when, **kwargs))

    if old is None:  # nothing to compare with: list what is present, device by device
        add("info", "Scan", "Scanned: %s" % summary(new))
        for d in sorted(new["devices"], key=lambda d: _natural(d["name"])):
            if d["kind"] != "self":
                add("info", d["name"], "Found%s" % _about(d), device=d["id"])
        for sw in sorted(new["switches"], key=lambda s: _natural(s["name"])):
            add("info", sw["name"], "Switch answering (%s)" % (sw.get("ip") or "?"),
                switch=sw["id"])
        for issue in new["issues"]:
            add(issue["severity"], _source(issue, devices, switches), issue["text"],
                device=issue.get("device"), switch=issue.get("switch"))
        return out

    old_devices, old_switches = _names(old)

    # Devices and switches that disappeared or returned
    old_by = {d["id"]: d for d in old["devices"]}
    new_by = {d["id"]: d for d in new["devices"]}

    def everything(model):
        """Its devices, and its switches as devices (a switch not answering is a device on
        the map; read again, it is a switch: the same one)."""
        return model["devices"] + [{"ips": [s["ip"]] if s.get("ip") else [],
                                    "macs": [s["mac"]] if s.get("mac") else [],
                                    "name": s.get("name")} for s in model["switches"]]
    for dev_id, name in old_devices.items():
        if dev_id not in devices and old_by[dev_id].get("kind") != "self" and \
                not still_present(old_by[dev_id], everything(new)):
            add("error", name, "Went offline%s" % _about(old_by[dev_id]), device=dev_id)
    for dev_id, name in devices.items():
        if dev_id not in old_devices and new_by[dev_id].get("kind") != "self" and \
                not still_present(new_by[dev_id], everything(old)):
            add("info", name, "Online%s" % _about(new_by[dev_id]), device=dev_id)
    for sw_id, name in old_switches.items():
        if sw_id not in switches:
            add("error", name, "Switch stopped answering", switch=sw_id)
    for sw_id, name in switches.items():
        if sw_id not in old_switches:
            add("info", name, "Switch answering", switch=sw_id)
    # A switch that restarted: up for less time than it was before.
    old_up = {s["id"]: (s.get("info") or {}).get("uptime_s") for s in old["switches"]}
    for sw in new["switches"]:
        now, then = (sw.get("info") or {}).get("uptime_s"), old_up.get(sw["id"])
        if now is not None and then is not None and now < then:
            add("warning", sw["name"], "Restarted (up %s; it was up %s)" % (
                _duration(now), _duration(then)), switch=sw["id"])

    # The clock leader
    before, after = _leaders(old), _leaders(new)
    if set(before) != set(after):
        if not after:
            add("error", "Clock", "No clock leader (was %s)" % ", ".join(
                _leader_name(leader, old_devices) for leader in before.values()))
        else:
            was = ", ".join(_leader_name(leader, old_devices)
                            for leader in before.values()) or "none"
            add("warning", "Clock", "Clock leader is now %s (was %s)" % (", ".join(
                _leader_name(leader, devices) for leader in after.values()), was))

    # Problems appearing and clearing
    old_issues = {_issue_key(i): i for i in old["issues"]}
    new_issues = {_issue_key(i): i for i in new["issues"]}
    for key, issue in new_issues.items():
        if key not in old_issues:
            add(issue["severity"], _source(issue, devices, switches), issue["text"],
                device=issue.get("device"), switch=issue.get("switch"))
    for key, issue in old_issues.items():
        if key not in new_issues and issue["severity"] in ("error", "warning"):
            add("ok", _source(issue, old_devices, old_switches), "Cleared: " + issue["text"],
                device=issue.get("device"), switch=issue.get("switch"))

    # Milan / AVB devices' own error counters increasing
    old_by_id = {d["id"]: d for d in old["devices"]}
    for device in new["devices"]:
        if device.get("avb") and device["id"] in old_by_id:
            _avb_changes(old_by_id[device["id"]], device, add)

    # Switch port counters increasing (a decrease means the counter was reset: not logged)
    old_ports = {s["id"]: s.get("ports") or {} for s in old["switches"]}
    on_port = _on_port(new)
    for sw in new["switches"]:
        before_ports = old_ports.get(sw["id"])
        if before_ports is None:
            continue
        for key, port in (sw.get("ports") or {}).items():
            was = before_ports.get(key) or {}
            for counter, what, severity in (("in_errors", "input errors", "error"),
                                            ("out_discards", "output discards", "warning")):
                now, then = port.get(counter), was.get(counter)
                if now is None or then is None or now <= then:
                    continue
                where = port.get("name") or str(key)
                attached = on_port.get((sw["id"], str(key)))
                add(severity, "%s %s" % (sw["name"], where),
                    "%d new %s (%d in all)%s" % (
                        now - then, what, now, " · " + ", ".join(attached) if attached else ""),
                    switch=sw["id"])
    return out


def _duration(seconds):
    """A switch's uptime in a few words: "3d 4h", "2h 15m" or "12 min"."""
    days, seconds = divmod(int(seconds), 86400)
    hours, seconds = divmod(seconds, 3600)
    return "%dd %dh" % (days, hours) if days else "%dh %dm" % (hours, seconds // 60) if hours \
        else "%d min" % (seconds // 60)


def keep(entries, limit=None):
    """The newest `limit` entries (default LIMIT, from Settings → Errors & Log), oldest first."""
    return entries[-(limit or LIMIT):]


def to_table(entries):
    """The log as a table, (headers, rows): time, severity, source, event."""
    return (["Time", "Severity", "Source", "Event"],
            [[time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(e["time"])),
              LABELS.get(e["severity"], e["severity"]), e["source"], e["text"]]
             for e in entries])


def to_csv(entries):
    """The log as CSV text: time, severity, source, event."""
    out = io.StringIO()
    writer = csv.writer(out)
    headers, rows = to_table(entries)
    writer.writerow(headers)
    writer.writerows(rows)
    return out.getvalue()
