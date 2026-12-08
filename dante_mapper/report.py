"""File → Export → Network Report (PDF): the network on a few pages, to hand over or to keep
with a show file. It is written here as HTML, which the window prints to PDF with Qt (no extra
package is needed):

    the summary     devices by kind, switches, flows, the clock leader, sample rates, problems
    the map         an image of the map as it is displayed
    problems        every error and warning, worst first
    switches        model, firmware, address, uptime, CPU, temperatures, optics
    devices         name, type, address, switch port, rate, clock
    routing         every receive channel and stream, and its source
    VLANs           every VLAN on every switch
"""

from . import units
import time
from html import escape

from . import exports

SEVERITY_TEXT = {"error": "Error", "warning": "Warning", "info": "Note"}


# The columns that fit on a page (the exports include every column).
COLUMNS = {"Devices": ["Name", "Type", "Protocols", "Maker", "Model", "IP Addresses", "Switch",
                       "Port", "Sample Rate", "Clock", "Errors", "Warnings"],
           "Routing": ["Receiver", "Receive Channel", "Transmitter", "Transmit Channel",
                       "Protocol", "Status"],
           "VLANs": None}


def _columns(headers, rows, wanted):
    """Only the `wanted` columns of a table, in that order (all of them if `wanted` is None)."""
    if not wanted:
        return headers, rows
    keep = [headers.index(h) for h in wanted if h in headers]
    return [headers[i] for i in keep], [[row[i] for i in keep] for row in rows]


def _table(headers, rows, colors=None, limit=None):
    """An HTML table (without a header row if `headers` is None); `colors` maps a row index to
    the color of that row's text."""
    shown = rows if limit is None else rows[:limit]
    out = ["<table class='t' cellspacing='0' cellpadding='3' width='100%'>"]
    if headers:
        out.append("<tr>%s</tr>" % "".join("<th>%s</th>" % escape(str(h)) for h in headers))
    for i, row in enumerate(shown):
        style = " style='color:%s'" % colors[i] if colors and colors.get(i) else ""
        out.append("<tr%s>%s</tr>" % (" class='odd'" if i % 2 else "", "".join(
            "<td%s>%s</td>" % (style, escape("" if v is None else str(v))) for v in row)))
    out.append("</table>")
    if limit is not None and len(rows) > limit:
        out.append("<p class='muted'>… and %d more (File → Export → Everything includes all "
                   "of them)</p>" % (len(rows) - limit))
    return "".join(out)


def _leaders(model):
    """"FOH-CONSOLE (PTPv1 _DFLT)": each clock leader and its domain, for the summary."""
    names = {d["id"]: d["name"] for d in model["devices"]}
    out = []
    for leader in (model.get("clock") or {}).get("leaders") or []:
        name = names.get(leader.get("device")) or leader.get("mac") or "?"
        domain = " ".join(x for x in ("PTPv%s" % leader["version"] if leader.get("version")
                                      else "", leader.get("domain")) if x)
        out.append("%s (%s)" % (name, domain or "PTP"))
    return ", ".join(out)


def summary_rows(model):
    """The summary at the top of the report: [(label, value)]."""
    devices = model["devices"]
    dante = sum(1 for d in devices if d.get("dante"))
    avb = sum(1 for d in devices if d.get("avb"))
    rates = sorted({d.get("sample_rate") for d in devices if d.get("sample_rate")})
    issues = model.get("issues") or []
    errors = sum(1 for i in issues if i["severity"] == "error")
    warnings = sum(1 for i in issues if i["severity"] == "warning")
    return [
        ("Devices", "%d (%d Dante, %d Milan / AVB)" % (len(devices), dante, avb)),
        ("Switches", str(len(model["switches"]))),
        ("Audio flows", str(len(model["flows"]))),
        ("Clock leader", _leaders(model) or "None found"),
        ("Sample rates", ", ".join("%g kHz" % (r / 1000) for r in rates) or "–"),
        ("Problems", "%d errors, %d warnings" % (errors, warnings)),
    ]


def _switch_rows(model):
    """The switches table: (headers, rows, {row index: color}); a switch running hot or with a
    weak fiber optic is shown in amber."""
    rows, colors = [], {}
    for i, sw in enumerate(sorted(model["switches"],
                                  key=lambda s: exports._natural(s["name"]))):
        info = sw.get("info") or {}
        health = sw.get("health") or {}
        temps = [s["value"] for s in health.get("sensors") or [] if s["kind"] == "temperature"]
        optics = [s for s in health.get("sensors") or [] if s["kind"] == "optic_rx"]
        # Received light below -14 dBm approaches the sensitivity limit of most SFPs.
        weak = [s for s in optics if s["value"] < -14]
        maker_model = " ".join(x for x in (info.get("vendor"), info.get("model")) if x)
        rows.append([sw["name"], maker_model, info.get("firmware") or "", sw.get("ip") or "",
                     info.get("uptime") or "",
                     "%d%%" % health["cpu"] if health.get("cpu") is not None else "",
                     units.temp(max(temps)) if temps else "",
                     ("%d, %d weak" % (len(optics), len(weak)) if weak else str(len(optics)))
                     if optics else ""])
        if weak or any(t > 70 for t in temps):
            colors[i] = "#b26b00"
    return ["Switch", "Model", "Firmware", "Address", "Uptime", "CPU", "Hottest", "SFP optics"], \
        rows, colors


def html(model, title="Network Report", image="map.png", issues=None):
    """The report as HTML. `image` is the map image's resource name (None for no image);
    `issues` are the problems to list (the window's, including live ones), else the map's."""
    when = time.strftime("%d %B %Y, %H:%M",
                         time.localtime(model.get("generated") or time.time()))
    issues = list(issues if issues is not None else model.get("issues") or [])
    order = {"error": 0, "warning": 1}
    issues.sort(key=lambda i: order.get(i["severity"], 2))
    colors = {"error": "#c62828", "warning": "#b26b00"}
    # Qt's HTML printing understands only simple CSS: plain tables and colors.
    parts = ["""<html><head><style>
        body { font-family: Helvetica, Arial, sans-serif; font-size: 9pt; color: #1b1f24; }
        h1 { font-size: 18pt; margin: 0; }
        h2 { font-size: 12pt; margin-top: 14pt; margin-bottom: 4pt; color: #1d4ed8; }
        .muted { color: #6b7280; }
        table.t { border-collapse: collapse; }
        table.t th { background: #e5e7eb; text-align: left; font-weight: bold; }
        table.t tr.odd td { background: #f5f6f8; }
        </style></head><body>"""]
    parts.append("<h1>%s</h1><p class='muted'>%s · Network Mapper</p>" % (
        escape(title), escape(when)))
    parts.append(_table(None, summary_rows(model)))
    if image:
        parts.append("<p><img src='%s' width='%d'></p>" % (image, 1000))
    parts.append("<h2>Problems (%d)</h2>" % len([i for i in issues
                                                 if i["severity"] in order]))
    shown = [i for i in issues if i["severity"] in order] or []
    if shown:
        parts.append(_table(["", "Problem"], [[SEVERITY_TEXT[i["severity"]], i["text"]]
                                              for i in shown],
                            {n: colors[i["severity"]] for n, i in enumerate(shown)}))
    else:
        parts.append("<p>None.</p>")
    if model["switches"]:
        headers, rows, row_colors = _switch_rows(model)
        parts.append("<h2>Switches (%d)</h2>" % len(rows))
        parts.append(_table(headers, rows, row_colors))
    for name, limit in (("Devices", 400), ("Routing", 600), ("VLANs", 200)):
        headers, rows = _columns(*exports.table(model, name), COLUMNS.get(name))
        if not rows:
            continue
        parts.append("<h2>%s (%d)</h2>" % (name, len(rows)))
        parts.append(_table(headers, rows, limit=limit))
    parts.append("</body></html>")
    return "".join(parts)
