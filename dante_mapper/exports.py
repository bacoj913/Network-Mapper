"""Exports (File → Export): the network as tables, for Excel, Numbers, Google Sheets or a show
file.

    Routing         every receive channel and stream: its source, and its status
    Devices         every device: type, maker, model, addresses, switch port, rate, clock
    Switch Ports    every port: state, speed, VLANs, PoE, errors, cable, connected devices
    VLANs           every VLAN on every switch: its ports, tagged and untagged, IGMP
    Clocks          every device's clock: Dante's PTP, AVB's gPTP, media clock lock
    Errors          every current problem
    ConnectCAD Devices  every device and switch, for Vectorworks ConnectCAD (Create Devices
                    from Worksheet), with its addresses, VLAN and switch port

Each is a table: (headers, rows). The tables are written as CSV (one table) or as an Excel
workbook (.xlsx, one sheet per table, written here without any extra package).
"""

from . import units
import csv
import io
import time
import zipfile
from xml.sax.saxutils import escape

from . import topology

TABLES = ("Routing", "Devices", "Switch Ports", "VLANs", "Clocks", "Errors")


def _names(model):
    """Every device's and switch's name, by its id."""
    names = {d["id"]: d["name"] for d in model["devices"]}
    names.update({s["id"]: s["name"] for s in model["switches"]})
    return names


def routing(model):
    """Every receive channel (Dante) and stream input (Milan / AVB), with its source if any."""
    headers = ["Receiver", "Receive Channel", "Transmitter", "Transmit Channel", "Protocol",
               "Status", "Severity"]
    rows, routed = [], set()
    names = _names(model)
    for flow in model["flows"]:
        protocol = "Milan / AVB" if flow.get("transport") == "avb" else "Dante"
        for ch in flow["channels"]:
            routed.add((flow["rx"], ch["rx"]))
            rows.append([names.get(flow["rx"], flow["rx_name"]), ch["rx"],
                         names.get(flow["tx"], flow["tx_name"]), ch["tx"], protocol,
                         ch.get("status") or "", ch.get("severity") or ""])
    for d in model["devices"]:
        for ch in d.get("rx_channels") or []:  # Dante channels subscribed to nothing
            if (d["id"], ch["name"]) not in routed:
                source = ch.get("tx_device")
                rows.append([d["name"], ch["name"], source or "", ch.get("tx_channel") or "",
                             "Dante", ch.get("status_text") or "Not subscribed",
                             ch.get("severity") if source else ""])
        avb = d.get("avb") or {}
        for uid in range(avb.get("listener_streams") or 0):
            if (d["id"], "Stream in %d" % uid) not in routed:
                rows.append([d["name"], "Stream in %d" % uid, "", "", "Milan / AVB",
                             "Not connected", ""])
    rows.sort(key=lambda r: (_natural(r[0]), _natural(r[1])))
    return headers, rows


def _natural(text):
    """A sort key for names in numerical order: 2 before 10, 192.168.0.9 before 192.168.0.10."""
    import re
    return re.sub(r"\d+", lambda m: m.group().zfill(10), str(text or "").lower())


def devices(model):
    """Every device: its type, addresses, switch port, clock and problems."""
    headers = ["Name", "Type", "Protocols", "Maker", "Model", "IP Addresses", "MAC Addresses",
               "Switch", "Port", "VLAN", "Speed (Mb/s)", "Sample Rate", "Clock", "Transmit",
               "Receive", "Errors", "Warnings"]
    names = _names(model)
    problems = {}
    for issue in model["issues"]:
        if issue.get("device"):
            problems.setdefault(issue["device"], []).append(issue["severity"])
    rows = []
    for d in sorted(model["devices"], key=lambda d: _natural(d["name"])):
        a = topology.primary_attachment(d) or {}
        clock = d.get("clock") or {}
        mine = problems.get(d["id"], [])
        rows.append([
            d["name"], d.get("role") or d.get("kind") or "", ", ".join(d.get("protocols") or []),
            d.get("manufacturer") or "", d.get("model") or "", ", ".join(d.get("ips") or []),
            ", ".join(d.get("macs") or []), names.get(a.get("switch"), ""), a.get("port") or "",
            a.get("vlan") if a.get("vlan") is not None else "", a.get("speed") or "",
            d.get("sample_rate") or "",
            ("Leader" if clock.get("role") == "leader" else "Follower") if clock else "",
            d.get("tx_count") if d.get("tx_count") is not None else "",
            d.get("rx_count") if d.get("rx_count") is not None else "",
            mine.count("error"), mine.count("warning")])
    return headers, rows


def switch_ports(model):
    """Every port of every switch: its state and settings, error counters, cable test result, and
    the devices connected to it."""
    headers = ["Switch", "Port", "Interface", "Description", "Up", "Speed (Mb/s)", "Mode",
               "VLAN (Untagged)", "Tagged VLANs", "PoE", "Input Errors", "Output Discards",
               "Cable", "Connected To"]
    on_port = {}
    for d in model["devices"]:
        for a in d.get("attachments") or []:
            on_port.setdefault((a.get("switch"), str(a.get("if"))), []).append(d["name"])
    links = {}
    names = _names(model)
    for link in model.get("links") or []:
        for here, there in ((link["a"], link["b"]), (link["b"], link["a"])):
            links[(here["switch"], str(here["if"]))] = names.get(there["switch"], "")
    rows = []
    for s in sorted(model["switches"], key=lambda s: _natural(s["name"])):
        for key in sorted(s.get("ports") or {}, key=_natural):
            p = s["ports"][key]
            cable = p.get("cable") or {}
            # The cable test: a length range for a good pair, else the distance to a fault.
            cable_text = (
                "%s, %s" % (cable.get("status"), units.length_range(
                    cable["min_m"], cable.get("max_m") or cable["min_m"]))
                if cable.get("min_m") is not None
                else "%s at %s" % (cable.get("status"), units.length(cable["fault_m"]))
                if cable.get("fault_m") is not None
                else cable.get("status") or "")
            poe = (p.get("poe") or {}).get("status") or ""
            there = links.get((s["id"], str(key)))
            rows.append([
                s["name"], p.get("name") or key, p.get("ifname") or "", p.get("alias") or "",
                "yes" if p.get("up") else "no", p.get("speed") or "", p.get("mode") or "",
                p.get("pvid") if p.get("pvid") is not None else "",
                ", ".join(str(v) for v in p.get("tagged") or []), poe,
                p.get("in_errors") or 0, p.get("out_discards") or 0, cable_text,
                ("Switch: %s" % there) if there else ", ".join(
                    on_port.get((s["id"], str(key)), []))])
    return headers, rows


def _port_vlans(switch):
    """A switch's VLANs from its ports' settings, when its VLAN table was not read:
    {vid: {"untagged": [port names], "tagged": [port names]}}."""
    out = {}
    for index, port in sorted((switch.get("ports") or {}).items(),
                              key=lambda kv: _natural(str(kv[0]))):
        name = port.get("name") or str(index)
        native = topology.native_vlan(port) if "tagged" in port else None
        if native:
            out.setdefault(str(native), {"untagged": [], "tagged": []})["untagged"].append(name)
        for vid in port.get("tagged") or []:
            out.setdefault(str(vid), {"untagged": [], "tagged": []})["tagged"].append(name)
    return out


def vlans(model):
    """Every VLAN on every switch: its ports (untagged and tagged) and IGMP."""
    headers = ["Switch", "VLAN", "Label", "Name", "Untagged Ports", "Tagged Ports",
               "IGMP Snooping", "IGMP Querier"]
    rows = []
    for s in sorted(model["switches"], key=lambda s: _natural(s["name"])):
        vlans = s.get("vlans") or _port_vlans(s)  # (no VLAN table read: from its ports)
        for vid in sorted(vlans, key=lambda v: int(v)):
            v = vlans[vid]
            igmp = v.get("igmp") or {}
            rows.append([s["name"], int(vid), v.get("label") or "", v.get("name") or "",
                         ", ".join(str(p) for p in v.get("untagged") or []),
                         ", ".join(str(p) for p in v.get("tagged") or []),
                         "on" if igmp.get("snooping") else "off" if igmp else "",
                         (igmp.get("querier_address") or "this switch") if igmp.get("querier")
                         else ""])
    return headers, rows


def clocks(model):
    """Every device that has a clock: PTP version or gPTP, leader or follower, and (AVB) whether
    its media clock is locked."""
    headers = ["Device", "Clock", "Role", "Domain", "Media Clock"]
    rows = []
    for d in sorted(model["devices"], key=lambda d: _natural(d["name"])):
        clock = d.get("clock")
        if not clock:
            continue
        media = ""
        counters = ((d.get("avb") or {}).get("counters") or {}).get("clock") or {}
        if counters:
            media = "Locked" if counters.get("locked", 0) >= counters.get("unlocked", 0) \
                else "Unlocked"
        version = clock.get("version")
        rows.append([d["name"], "gPTP" if version == "gPTP" else "PTPv%s" % version,
                     "Leader" if clock.get("role") == "leader" else "Follower",
                     clock.get("domain") if clock.get("domain") is not None else "", media])
    return headers, rows


def errors(model, issues=None):
    """Every problem, errors first. `issues`, if given, replaces the map's own list."""
    headers = ["Severity", "Where", "Problem"]
    names = _names(model)
    order = {"error": 0, "warning": 1, "info": 2}
    rows = [[i["severity"], names.get(i.get("device")) or names.get(i.get("switch")) or
             "Network", i["text"]]
            for i in sorted(issues if issues is not None else model["issues"],
                            key=lambda i: order.get(i["severity"], 3))]
    return headers, rows


CONNECTCAD_HEADERS = ["Name", "Make", "Model", "Quantity", "Category", "IP Address",
                      "MAC Address", "VLAN", "Switch", "Switch Port", "Secondary IP Address",
                      "Secondary MAC Address", "Secondary VLAN", "Secondary Switch",
                      "Secondary Switch Port", "Location", "Receives", "Sends To"]


def _connectcad_routing(model):
    """{device name: (receives, sends to)}: each routed receive channel as "In 1 ← FOH L"
    on the receiver, and each receiver it feeds on the transmitter, from the Routing table."""
    receives, sends = {}, {}
    for rx, rx_ch, tx, tx_ch, *_ in routing(model)[1]:
        if not tx:
            continue
        receives.setdefault(rx, []).append("%s ← %s %s" % (rx_ch, tx, tx_ch))
        if rx not in sends.setdefault(tx, []):
            sends[tx].append(rx)
    return {name: ("; ".join(receives.get(name, [])), ", ".join(sends.get(name, [])))
            for name in set(receives) | set(sends)}


def connectcad_devices(model):
    """Every device and switch, for ConnectCAD > Update > Create Devices from Worksheet: Name,
    Make, Model and Quantity (1), then its network details, which ConnectCAD keeps in the
    record "Imported Device Data" on each device, and its audio routing (Receives, Sends To).
    ConnectCAD skips a row with no make or model:
    those not known are "Generic" and the device type."""
    names = _names(model)
    routes = _connectcad_routing(model)
    rows = []
    for d in sorted(model["devices"], key=lambda d: _natural(d["name"])):
        if d.get("kind") == "self":
            continue
        ips, nets = list(d.get("ips") or []), list(d.get("networks") or [])
        by_net = dict(zip(nets, ips)) if len(nets) == len(ips) else {}
        sides = []
        for net in ("primary", "secondary"):
            a = next((a for a in d.get("attachments") or [] if a.get("network") == net),
                     None) or (topology.primary_attachment(d) or {} if net == "primary" else {})
            ip = by_net.get(net) or (ips[0] if net == "primary" and ips else "")
            sides.append([ip, a.get("mac") or (
                (d.get("macs") or [""])[0] if net == "primary" else ""),
                a.get("vlan") if a.get("vlan") is not None else "",
                names.get(a.get("switch"), ""), a.get("port") or ""])
        kind = d.get("role") or d.get("kind") or "Network Device"
        rows.append([d["name"], d.get("manufacturer") or "Generic", d.get("model") or kind, 1,
                     kind] + sides[0] + sides[1] + [""] +
                    list(routes.get(d["name"], ("", ""))))
    for s in sorted(model["switches"], key=lambda s: _natural(s["name"])):
        info = s.get("info") or {}
        rows.append([s["name"], info.get("vendor") or "Generic", info.get("model") or
                     "Network Switch", 1,
                     "Network Switch", s.get("ip") or "", s.get("mac") or "", "", "", ""] +
                    [""] * 5 + [info.get("location") or "", "", ""])
    return CONNECTCAD_HEADERS, rows


# ConnectCAD's circuit list (a circuit report turned into a list: Compare Cable List and
# Drawing): three header rows, then one row a cable.
CONNECTCAD_CABLE_GROUPS = ["Cable"] + [""] * 4 + ["Source"] + [""] * 7 + ["Destination"] + \
    [""] * 8
_END = ["Room", "Rack", "U", "Slot", "Device Name", "Socket_Name", "Adapter", "Connector"]
CONNECTCAD_CABLE_LABELS = ["Number", "Cable", "Signal", "Circuits", "Est. Length"] + _END + \
    _END + ["Route"]
_FIELDS = ["Room", "Rack", "RackU", "Slot", "Dev_Name", "Skt_Name", "Adapter", "Skt_Conn"]
CONNECTCAD_CABLE_FIELDS = ["Number", "Cable", "Signal", "Circuits", "Est. Length"] + \
    ["Src_" + f for f in _FIELDS] + ["Dst_" + f for f in _FIELDS] + ["Route"]


def connectcad_cables(model):
    """Every network cable found, for ConnectCAD > Compare > Compare Cable List and Drawing:
    a device's network port (Primary or Secondary, by the Dante network it is on) to its
    switch port, and each link between switches. Signal DANTE for a Dante device, else LAN;
    RJ45 at both ends."""
    names = _names(model)
    ports = {s["id"]: s.get("ports") or {} for s in model["switches"]}

    def port_name(sw, index, fallback=None):
        return (ports.get(sw, {}).get(str(index)) or {}).get("name") or fallback or \
            ("Port %s" % index if index is not None else "")

    def row(signal, src, src_socket, dst, dst_socket):
        return ["", "", signal, 1, "---", "", "", "", "", src, src_socket, "", "RJ45",
                "", "", "", "", dst, dst_socket, "", "RJ45", "N/A"]

    rows = []
    for d in sorted(model["devices"], key=lambda d: _natural(d["name"])):
        if d.get("kind") in ("self", "group"):
            continue
        for a in d.get("attachments") or []:
            if a.get("if") is None or a.get("switch") not in names:
                continue  # (its port not known)
            rows.append(row("DANTE" if d.get("dante") else "LAN", d["name"],
                            "Secondary" if a.get("network") == "secondary" else "Primary",
                            names[a["switch"]], port_name(a["switch"], a["if"], a.get("port"))))
    for link in model.get("links") or []:
        a, b = link.get("a") or {}, link.get("b") or {}
        if a.get("switch") in names and b.get("switch") in names:
            rows.append(row("LAN", names[a["switch"]], port_name(a["switch"], a.get("if")),
                            names[b["switch"]], port_name(b["switch"], b.get("if"))))
    return CONNECTCAD_CABLE_GROUPS, [CONNECTCAD_CABLE_LABELS, CONNECTCAD_CABLE_FIELDS] + rows


BUILDERS = {"Routing": routing, "Devices": devices, "Switch Ports": switch_ports,
            "VLANs": vlans, "Clocks": clocks, "Errors": errors,
            "ConnectCAD Devices": connectcad_devices, "ConnectCAD Cables": connectcad_cables}


def table(model, name):
    """One table by its name (one of TABLES): (headers, rows)."""
    return BUILDERS[name](model)


def all_tables(model):
    """Every table, in order: [(name, (headers, rows))]."""
    return [(name, table(model, name)) for name in TABLES]


# --- writing ---------------------------------------------------------------------------------

def to_csv(headers, rows):
    """One table as CSV text."""
    out = io.StringIO()
    writer = csv.writer(out)
    writer.writerow(headers)
    writer.writerows(rows)
    return out.getvalue()


def _column(n):
    """A spreadsheet column's letters from its zero-based number: 0 is A, 25 is Z, 26 is AA."""
    name = ""
    n += 1
    while n:
        n, rest = divmod(n - 1, 26)
        name = chr(65 + rest) + name
    return name


def _cell(ref, value, style=0):
    """One cell of a sheet's XML at `ref` ("B3"): numbers as numbers, everything else as text.
    `style` 1 is the bold header style (see styles.xml in to_xlsx)."""
    s = ' s="%d"' % style if style else ""
    if isinstance(value, bool):
        value = "yes" if value else "no"
    if isinstance(value, (int, float)):
        return '<c r="%s"%s><v>%s</v></c>' % (ref, s, value)
    text = escape(str(value))
    return '<c r="%s" t="inlineStr"%s><is><t xml:space="preserve">%s</t></is></c>' % (ref, s, text)


def _sheet(headers, rows):
    """One worksheet's XML: the header row, the rows, fitted column widths (at most 60
    characters), a frozen header row and a filter on every column."""
    widths = [len(str(h)) for h in headers]
    for row in rows:
        for i, value in enumerate(row[:len(widths)]):
            widths[i] = max(widths[i], min(60, len(str(value))))
    cols = "".join('<col min="%d" max="%d" width="%d" customWidth="1"/>' % (i + 1, i + 1, w + 3)
                   for i, w in enumerate(widths))
    lines = ['<row r="1">%s</row>' % "".join(_cell("%s1" % _column(i), h, 1)
                                             for i, h in enumerate(headers))]
    # Rows are numbered from 1 (the headers); empty cells are omitted, as Excel does.
    for r, row in enumerate(rows, 2):
        lines.append('<row r="%d">%s</row>' % (r, "".join(
            _cell("%s%d" % (_column(i), r), v) for i, v in enumerate(row) if v != "")))
    last = "%s%d" % (_column(max(0, len(headers) - 1)), max(1, len(rows) + 1))
    return ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
            '<sheetViews><sheetView workbookViewId="0"><pane ySplit="1" topLeftCell="A2" '
            'activePane="bottomLeft" state="frozen"/></sheetView></sheetViews>'
            '<cols>%s</cols><sheetData>%s</sheetData><autoFilter ref="A1:%s"/></worksheet>'
            % (cols, "".join(lines), last))


def to_xlsx(sheets):
    """An Excel workbook (bytes) of [(sheet name, (headers, rows))]: a bold, frozen header row
    with filters on each sheet."""
    # An .xlsx file is a zip of XML files (Office Open XML). The smallest set of parts that
    # Excel, Numbers and Google Sheets all open without complaint is written here directly:
    #   [Content_Types].xml          what each part of the zip is
    #   _rels/.rels                  where the workbook and its properties are
    #   docProps/core.xml            title, creator, date
    #   xl/workbook.xml              the sheets' names, and each sheet's filter range
    #   xl/_rels/workbook.xml.rels   which file is each sheet, and the styles
    #   xl/styles.xml                two cell styles: 0 normal, 1 bold on gray (the headers)
    #   xl/worksheets/sheetN.xml     each sheet's cells (see _sheet)
    # Text is written directly into the cells ("inline strings"), so no shared-strings table
    # is needed.
    out = io.BytesIO()
    names = [name[:31] for name, _ in sheets]  # Excel allows at most 31 characters
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("[Content_Types].xml",
                   '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
                   '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
                   '<Default Extension="rels" ContentType="application/vnd.openxmlformats-'
                   'package.relationships+xml"/><Default Extension="xml" ContentType='
                   '"application/xml"/><Override PartName="/xl/workbook.xml" ContentType='
                   '"application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"'
                   '/><Override PartName="/xl/styles.xml" ContentType="application/vnd.'
                   'openxmlformats-officedocument.spreadsheetml.styles+xml"/>' +
                   "".join('<Override PartName="/xl/worksheets/sheet%d.xml" ContentType='
                           '"application/vnd.openxmlformats-officedocument.spreadsheetml.'
                           'worksheet+xml"/>' % (i + 1) for i in range(len(sheets))) +
                   '<Override PartName="/docProps/core.xml" ContentType="application/vnd.'
                   'openxmlformats-package.core-properties+xml"/></Types>')
        z.writestr("_rels/.rels",
                   '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
                   '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/'
                   'relationships"><Relationship Id="rId1" Type="http://schemas.openxmlformats.'
                   'org/officeDocument/2006/relationships/officeDocument" Target="xl/workbook.'
                   'xml"/><Relationship Id="rId2" Type="http://schemas.openxmlformats.org/'
                   'package/2006/relationships/metadata/core-properties" Target="docProps/'
                   'core.xml"/></Relationships>')
        z.writestr("docProps/core.xml",
                   '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
                   '<cp:coreProperties xmlns:cp="http://schemas.openxmlformats.org/package/2006/'
                   'metadata/core-properties" xmlns:dc="http://purl.org/dc/elements/1.1/" '
                   'xmlns:dcterms="http://purl.org/dc/terms/" xmlns:xsi="http://www.w3.org/2001/'
                   'XMLSchema-instance"><dc:title>Network Mapper export</dc:title><dc:creator>'
                   'Network Mapper</dc:creator><dcterms:created xsi:type="dcterms:W3CDTF">%s'
                   '</dcterms:created></cp:coreProperties>'
                   % time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()))
        z.writestr("xl/workbook.xml",
                   '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
                   '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
                   'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/'
                   'relationships"><sheets>%s</sheets><definedNames>%s</definedNames>'
                   '</workbook>' % (
                       "".join('<sheet name="%s" sheetId="%d" r:id="rId%d"/>' % (
                           escape(n), i + 1, i + 1) for i, n in enumerate(names)),
                       "".join('<definedName name="_xlnm._FilterDatabase" localSheetId="%d" '
                               'hidden="1">\'%s\'!$A$1:$%s$%d</definedName>' % (
                                   i, escape(n), _column(max(0, len(t[0]) - 1)),
                                   max(1, len(t[1]) + 1))
                               for i, (n, (_, t)) in enumerate(zip(names, sheets)))))
        z.writestr("xl/_rels/workbook.xml.rels",
                   '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
                   '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/'
                   'relationships">' +
                   "".join('<Relationship Id="rId%d" Type="http://schemas.openxmlformats.org/'
                           'officeDocument/2006/relationships/worksheet" Target="worksheets/'
                           'sheet%d.xml"/>' % (i + 1, i + 1) for i in range(len(sheets))) +
                   '<Relationship Id="rId%d" Type="http://schemas.openxmlformats.org/'
                   'officeDocument/2006/relationships/styles" Target="styles.xml"/>'
                   '</Relationships>' % (len(sheets) + 1))
        z.writestr("xl/styles.xml",
                   '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
                   '<styleSheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/'
                   'main"><fonts count="2"><font><sz val="11"/><name val="Calibri"/></font>'
                   '<font><b/><sz val="11"/><name val="Calibri"/></font></fonts>'
                   '<fills count="3"><fill><patternFill patternType="none"/></fill><fill>'
                   '<patternFill patternType="gray125"/></fill><fill><patternFill '
                   'patternType="solid"><fgColor rgb="FFE4E8EE"/><bgColor indexed="64"/>'
                   '</patternFill></fill></fills><borders count="1"><border/></borders>'
                   '<cellStyleXfs count="1"><xf numFmtId="0" fontId="0" fillId="0" '
                   'borderId="0"/></cellStyleXfs><cellXfs count="2"><xf numFmtId="0" '
                   'fontId="0" fillId="0" borderId="0" xfId="0"/><xf numFmtId="0" fontId="1" '
                   'fillId="2" borderId="0" xfId="0" applyFont="1" applyFill="1"/></cellXfs>'
                   '<cellStyles count="1"><cellStyle name="Normal" xfId="0" builtinId="0"/>'
                   '</cellStyles></styleSheet>')
        for i, (_, (headers, rows)) in enumerate(sheets):
            z.writestr("xl/worksheets/sheet%d.xml" % (i + 1), _sheet(headers, rows))
    return out.getvalue()
