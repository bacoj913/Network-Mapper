"""The placement of everything on the network map: pure geometry without drawing, so that it
can be tested.

Each switch is a node: a header (name, address) with its devices listed under it, one compact
row each (name, port, status). Switches are placed under the switch they connect to, as a tree:

                  [SW-CORE      ]--+     the link leaves the side of the switch
                  | FOH-CONSOLE  1|  |
                  | RECORDER     5|  |
                                     |
          +------------+-------------+       a rail over the switches under it
          | 45 ↔ 24    | 46 ↔ 24             each link labeled with its ports and speed
        [SW-STAGE-L ]  [SW-STAGE-R ]         and going into the top of the switch
        | AMP-1      3|| AMP-5      3|

Each switch is centered over the switches under it, so the root of the tree is at the top
center. All lines run at right angles in the gaps between nodes, so none crosses a node or a
label. A switch with many switches under it arranges them in rows (CHILD_COLS per row), joined
by a lane on the left, which the link reaches from the switch's left side. Devices on no known
switch are placed under a "Network" node in the same way, and switches with no known link to
the others start new trees, also in rows.

build() puts up to ROW_MAX switches side by side under a switch, always, and arranges
separate trees in the shape that best fits the window;
check() lists any drawing problems (overlaps, lines through nodes) for the tests.

PA View (build(pa=True)) lays out a PA as seen from FOH: the tree rooted at the
FOH or drive rack, switches on stage right to the left and stage left to the right, and an
amp rack across the stage from the one it is fed by beside it, joined by the cross-stage
link straight across between their headers:

                         [FOH-DRIVE-PRI ]--+
                                           |
          [SR-AMP-PRI ]------------[SL-AMP-PRI ]--+
                                                  |
                                         [MAIN-R-HANG ]
"""

import re
import math

NODE_W = 230  # a switch card's width (Settings → Map → Card width: Wide sets 290)
CARD_WIDTHS = {"standard": 230, "wide": 290}
FIT_W = {}  # Card width Fit Contents: {switch id: its card's width}
FIT_MAX = 520  # the widest a card is made
# Sizes, in map units (pixels at 100% zoom).
HEAD_H = 42  # a switch card's header height (name and address)
ROW_H = 24  # the height of one device row

TALL_ROW_H = 36  # a row with a second line (PA System: an amplifier's fanout label)
LIST_PAD = 4  # padding under the last row
GROUP_GAP = 6  # space after an open group's last row, before the next row
H_GAP = 34  # the gap between neighboring subtrees
V_GAP = 76  # the gap from the bottom of a node to the nodes under it
LANE = 26  # the lane left of a block of child rows, for the line joining them
DROP_X = 20  # a link enters the top of a switch this far in from its left edge
SIDE = 16  # the distance a link runs out of the side of a switch before turning down
CHILD_COLS = 24  # the maximum number of switches side by side under one switch
ROW_MAX = 6  # the switches side by side under one switch before the next row
ROOT_COLS = 24  # the maximum number of separate trees side by side
TARGET_ASPECT = 1.5  # the target width : height, unless the window's shape is given
ROOT_GAP_Y = 110  # the gap between rows of separate trees
ACROSS_GAP = 150  # PA System: the gap between amp racks either side of the cross-stage
PA_SIDES = {"SR": 0, None: 1, "SL": 2}  # PA System, seen from FOH: stage right on the left

# Hidden by Audio devices only: devices that are neither audio devices nor network equipment
# (routers, access points and switches, of kind "network", remain visible).
HIDDEN_KINDS = ("other", "group", "self")


def group_row_name(hub_id, key, members):
    """The header row of devices on one switch port or with one MAC: "Port 7 · 3 devices"."""
    first = members[0][0]
    if key.startswith("port:"):
        a = next((a for a in first.get("attachments") or [] if a.get("switch") == hub_id), {})
        where = "Port %s" % (a.get("port") or key[5:]) if not str(
            a.get("port") or "").lower().startswith(("port", "eth", "ge", "gi", "te"))\
            else a["port"]
    else:
        where = key[4:]
    return "%s · %d devices" % (where, len(members))


def port_row_name(port):
    """A joined device's port, as its row under it on the map: "Dante · 192.168.1.5"."""
    where = (port.get("ips") or port.get("macs") or [""])[0]
    return " · ".join(x for x in (port.get("what"), where) if x)


def set_card_width(name, fit=None):
    """Settings → Map → Card width: "standard", "wide" (names shortened to fit, if necessary),
    or "fit": each card as wide as its own fullest row requires (`fit`: {switch id: width},
    calculated by the map), at least Standard. The next build() uses these widths."""
    global NODE_W
    NODE_W = CARD_WIDTHS.get(name, CARD_WIDTHS["standard"])
    FIT_W.clear()
    if name == "fit" and fit:
        FIT_W.update({k: max(NODE_W, min(int(w), FIT_MAX)) for k, w in fit.items()})


def card_w(hub):
    """A switch card's width: its own (Fit Contents), else the width for every card."""
    return FIT_W.get(hub.id, NODE_W)


class Rect:
    """An axis-aligned rectangle: x, y (top left), width and height."""

    def __init__(self, x, y, w, h):
        self.x, self.y, self.w, self.h = x, y, w, h

    @property
    def right(self):
        return self.x + self.w

    @property
    def bottom(self):
        return self.y + self.h

    @property
    def cx(self):
        return self.x + self.w / 2

    def intersects(self, other):
        """Whether the two rectangles overlap (touching edges do not count)."""
        return (self.x < other.right and other.x < self.right and
                self.y < other.bottom and other.y < self.bottom)

    def __repr__(self):
        return "Rect(%.0f, %.0f, %.0f, %.0f)" % (self.x, self.y, self.w, self.h)


class Hub:
    """A switch, or the "Network" node for devices on no known switch."""

    def __init__(self, data, cloud=False):
        self.data = data
        self.id = data["id"]
        self.cloud = cloud
        self.devices = []  # [(device, port key or None)]
        self.indent = set()  # the ids of rows drawn indented (in a group under a header row)
        self.gap_before = set()  # the ids of rows after an open group (GROUP_GAP above)
        self.children = []
        self.child_rows = []
        self.parent = None
        self.link = None
        self.uplink = None  # this switch's end of the link to its parent
        self.downlink = None  # the parent's end
        self.rect = None  # header + list
        self.head = None
        self.gear = None  # the device, for a router, access point or switch not read over SNMP
        self.attached = False  # ... and whether it is on a managed switch's port


class Layout:
    """The result of build(): placed hubs, each device's row, and the lines and labels."""

    def __init__(self):
        self.hubs = []
        self.rows = {}  # device id -> Rect of its row
        self.row_hub = {}  # device id -> Hub
        self.row_port = {}  # device id -> port key or None
        self.indented = set()  # the rows in a group, under its header row
        self.lines = []  # {"kind": "link"|"rail", "points": [...], ...}
        self.labels = []  # {"text", "x", "y" (baseline), "max_width", ...}
        self.bounds = Rect(0, 0, 0, 0)
        self.base_lines = []  # the lines as first laid out, before switches were moved
        self.moved = {}  # the moves applied: {hub id: (dx, dy)}


def natural_key(text):
    """Sorts text with numbers in number order: 192.168.0.9 before 192.168.0.10 before
    192.168.0.101, Gi1/0/2 before Gi1/0/10, AMP-2 before AMP-10."""
    return re.sub(r"\d+", lambda m: m.group().zfill(12), str(text or "").lower())


def port_key(a):
    """An attachment's port as the map groups devices by it, or None (no port, or unknown)."""
    return str(a["if"]) if a and a.get("if") is not None else None


def _port_sort(key):
    """Sort key for a port: numeric ports in number order, anything else last."""
    return int(key) if str(key).isdigit() else 10 ** 9


def _rows_of(items, size):
    """`items` split into rows of at most `size`."""
    return [items[i:i + size] for i in range(0, len(items), size)]


def speed_text(mbps):
    """A link speed in Mb/s as "100 Mb/s" or "1 Gb/s" ("" if unknown)."""
    if not mbps:
        return ""
    return "%g Gb/s" % (mbps / 1000) if mbps >= 1000 else "%d Mb/s" % mbps


def across_points(start, top, side):
    """A cross-stage link's line: out of the side of the feeding switch's header (`start`,
    going `side`: -1 left, 1 right), up to a rail above the rack it feeds, and down into the
    top of that rack (`top`, its drop point), as every link enters a switch."""
    rail_y = min(start[1], top[1]) - V_GAP / 2
    out_x = start[0] + side * SIDE
    return [start, (out_x, start[1]), (out_x, rail_y), (top[0], rail_y), top]


def _link_text(child):
    """The label of the link up to `child`: its ports and speed ("Port 8  ·  1 Gb/s")."""
    ends = [child.downlink.get("port") if child.downlink else None,
            child.uplink.get("port") if child.uplink else None]
    text = " ↔ ".join(str(p) for p in ends if p)
    speed = child.link.get("speed") if child.link else None
    if speed:
        text = (text + "  ·  " if text else "") + speed_text(speed)
    return text


def in_line_points(start, end):
    """The link to a hub beside another, in line with it (the default gateway beside the clock
    leader's switch): straight across between their headers' sides, with a bend half way if
    one was moved out of line."""
    if abs(start[1] - end[1]) < 0.5:
        return [start, end]
    middle = (start[0] + end[0]) / 2
    return [start, (middle, start[1]), (middle, end[1]), end]


def in_line_label(points):
    """Where an in-line link's label goes, as (x, y, max_width): above the longest level part
    of the link, from its left end."""
    parts = [(a, b) for a, b in zip(points, points[1:]) if abs(a[1] - b[1]) < 0.5]
    if not parts:
        return None
    a, b = max(parts, key=lambda ab: abs(ab[1][0] - ab[0][0]))
    return min(a[0], b[0]) + 7, a[1] - 9, abs(b[0] - a[0]) - 14


def _is_foh(hub):
    """Whether a switch is at FOH or in the drive rack (from its name): the root of the tree."""
    from . import colorcode
    return colorcode.is_foh(hub.data.get("name") or "")


def _is_router(hub):
    """A router that is a node of its own: the top of its tree, whatever else is shown."""
    return hub.gear is not None and (hub.data.get("role") or "").lower() == "router"


def _pa_side(hub):
    """PA System: a switch's side of the stage ("SL", "SR" or None), and whether it is an amp
    rack: from its name, else from the amplifiers on it (hub.place, read with the naming
    profile)."""
    from . import colorcode
    name = hub.data.get("name") or ""
    side = colorcode.side_of(name)
    side = side[0] if side and side[0] in ("SL", "SR") else None
    place = getattr(hub, "place", None)
    if side is None and place:
        return place["side"], True
    return side, colorcode.is_rack(name) or bool(place)


def _below_side(hub):
    """PA System: the side of a switch with no side of its own (a distribution switch, no
    amps on it): the side the amp racks below it all share, else None."""
    sides = set()
    stack = list(hub.children) + list(hub.left) + list(hub.right)
    while stack:
        child = stack.pop()
        side = _pa_side(child)[0]
        if side:
            sides.add(side)
        stack += list(child.children) + list(child.left) + list(child.right)
    return sides.pop() if len(sides) == 1 else None


def _stage_side(hub):
    """PA System: a switch's side, its own (_pa_side) or that of the racks below it."""
    return _pa_side(hub)[0] or _below_side(hub)


def _row_side(hub):
    """PA System: the side a switch goes on in its row: its own or its racks' (_stage_side),
    else, for network equipment with no amps on it or below it (an access point), the side
    of the switch that feeds it."""
    side = _stage_side(hub)
    if side is None and not (getattr(hub, "place", None) or {}).get("zone"):
        parent = getattr(hub, "parent", None)
        side = _stage_side(parent) if parent is not None else None
    return side


def _pa_order(hub):
    """PA System, seen from FOH: stage right on the left, then the switches on neither side
    (a center sub rack), then stage left; on each side the first zone (A) nearest the
    center, the others outward. A switch with no amps on it takes the side of the amp racks
    below it (a distribution switch); with none below either (an access point, other network
    equipment) it goes on the side of the switch that feeds it, nearest the center, or, fed
    from a switch on neither side, at the right end, so it does not split the stage."""
    from . import colorcode
    side = _stage_side(hub)
    zone = (getattr(hub, "place", None) or {}).get("zone")
    if side is None and not zone:
        fed = _row_side(hub)
        if fed:  # (on its feeding switch's side, nearest the center: next to its uplink)
            return PA_SIDES[fed], (False, "")
        return len(PA_SIDES), (True, "~")
    return PA_SIDES[side], colorcode.zone_rank(zone) if zone else (True, "~")


def _pa_sorted(children):
    """Children in PA order (_pa_order); stage right's reversed, as outward is to the left."""
    ordered = sorted(children, key=_pa_order)
    right = [c for c in ordered if _row_side(c) == "SR"]
    return right[::-1] + [c for c in ordered if _row_side(c) != "SR"]


def build(model, show_other=True, aspect=TARGET_ASPECT, moved=None, pa=False, tall=(),
          copies=(), places=None):
    """Lay out a map model (topology.build output), in a shape near `aspect` (width : height:
    the window's, so the map fills it). `moved`: {hub id: (dx, dy)}, switches dragged on the
    map (see apply_moves). `pa`: PA View (see the module's docstring); `tall`:
    the ids of devices whose rows have a second line; `copies`: [(device id, switch id,
    missing)], a device listed again under another switch (PA System, both networks: under
    its secondary switch too, or grayed as missing from it). A copy's row is keyed
    "device id@switch id". `places`: PA View, {switch id: {"side", "zone"}} from the
    amplifiers on each switch (colorcode.amp_places), for switches whose names give no
    side."""
    tall = set(tall)

    def row_h(device):
        """The height of a device's row."""
        return TALL_ROW_H if device.get("copy_of", device["id"]) in tall else ROW_H
    devices = [d for d in model["devices"] if show_other or d["kind"] not in HIDDEN_KINDS]
    switches = [Hub(s) for s in model["switches"]]
    by_id = {h.id: h for h in switches}
    links = list(model["links"])

    # Network equipment (routers, access points, switches not read over SNMP) is a node of its
    # own: on the managed switch port it is connected to (with the devices seen on that same
    # port under it, because they are behind it), or, when no switch reports its location,
    # under the router, which is the root of the tree.
    gear = []
    gear_on_port = {}  # (switch id, port key) -> gear hub
    first_hop = {"Switch": 0, "Router": 1, "Firewall": 2}  # likely connection order
    for d in sorted((d for d in devices if d["kind"] == "network"),
                    key=lambda d: (first_hop.get(d.get("role"), 3), d["name"].lower())):
        hub = Hub({"id": d["id"], "name": d["name"], "ip": (d.get("ips") or [""])[0],
                   "ports": {}, "role": d.get("role"), "gateway": d.get("gateway"),
                   "descr": d.get("descr") or d.get("role") or "",
                   "subtitle": d.get("subtitle")})
        hub.gear = d
        gear.append(hub)
        by_id[hub.id] = hub
        a = next((a for a in d["attachments"] if a["switch"] in by_id and
                  a["switch"] not in {g.id for g in gear}), None)
        hub.attached = a is not None
        # (A port that is not known is not one port: no gear stands for it.)
        first = gear_on_port.get((a["switch"], port_key(a))) if port_key(a) else None
        if first:  # further equipment on that port: behind the first
            links.append({"a": {"switch": first.id, "if": None, "port": None},
                          "b": {"switch": hub.id, "if": None, "port": None},
                          "speed": None, "source": "gear"})
        elif a:
            links.append({"a": {"switch": a["switch"], "if": a["if"], "port": a.get("port")},
                          "b": {"switch": hub.id, "if": None, "port": None},
                          "speed": a.get("speed"), "source": "gear"})
            if port_key(a):
                gear_on_port[(a["switch"], port_key(a))] = hub
    # Separate networks (devices found through different cards of this computer, even on the
    # same subnet) are drawn apart: each has its own router, or its own Network node, at the
    # top of its own tree. A router whose card is not known serves any network without its own.
    cards = {s["card"]: s.get("subnet") for s in model.get("subnets") or []}
    apart = len({d.get("via") for d in devices if d["kind"] != "self"} - {None}) > 1

    def subnet_of(d):
        """The card the device is reached through when networks are drawn apart, else None
        (one network)."""
        return d.get("via") if apart else None
    routers = {}  # card -> the router at the top of that network's tree
    for g in gear:
        if g.data["role"] == "Router" and not g.attached:
            routers.setdefault(subnet_of(g.gear), g)
    for g in gear:
        router = routers.get(subnet_of(g.gear)) or routers.get(None)
        if router is not None and g is not router and not g.attached:
            links.append({"a": {"switch": router.id, "if": None, "port": None},
                          "b": {"switch": g.id, "if": None, "port": None},
                          "speed": None, "source": "gear"})
    switches = switches + gear
    name = "Network" if not model["switches"] else "Not on a managed switch"
    clouds = {}  # card -> its Network node ("__net", or "__net:<card>" for each network)

    def cloud_for(card):
        """The Network node for devices reached through `card` whose place is not known."""
        if card not in clouds:
            title = name if not apart else "%s  ·  %s" % (
                name, "%s (%s)" % (cards[card], card) if card in cards else "other devices")
            clouds[card] = Hub({"id": "__net:%s" % (card or "other") if apart else "__net",
                                "name": title, "ip": "", "ports": {}}, cloud=True)
        return clouds[card]
    for d in devices:
        if d["kind"] == "network":
            continue
        # Placed manually (under an unmanaged switch or access point): keep it there.
        chosen = by_id.get(d.get("placed_under"))
        if chosen is not None and chosen.gear is not None:
            chosen.devices.append((d, None))
            continue
        a = next((a for a in sorted(d["attachments"], key=lambda a: a.get("network") ==
                                    "secondary") if a["switch"] in by_id), None)
        behind = gear_on_port.get((a["switch"], port_key(a))) if port_key(a) else None
        if behind:
            behind.devices.append((d, None))
        elif a:  # (port unknown, on a switch read without a MAC table: under no port)
            by_id[a["switch"]].devices.append((d, port_key(a)))
        elif by_id.get(d.get("behind")) is not None and by_id[d["behind"]].gear is not None:
            # Port unknown, but known to be behind a network device (an AVB switch on its
            # clock's path, the switch this computer receives over LLDP): place it there.
            by_id[d["behind"]].devices.append((d, None))
        else:  # port unknown: under its network's router, else its network's Network node
            (routers.get(subnet_of(d)) or routers.get(None) or
             cloud_for(subnet_of(d))).devices.append((d, None))
    if not clouds and not model["switches"] and not gear:
        cloud_for(None)  # (an empty map: the Network node alone)
    shown = {d["id"]: d for d in devices}
    for device_id, switch_id, missing in copies:
        d, hub = shown.get(device_id), by_id.get(switch_id)
        if d is None or hub is None or hub.gear is not None:
            continue
        a = next((a for a in d["attachments"] if a["switch"] == switch_id), None)
        hub.devices.append((dict(d, id="%s@%s" % (device_id, switch_id), copy_of=device_id,
                                 missing=missing), port_key(a)))
    opened = set(model.get("ports_open") or ())
    for hub in switches + list(clouds.values()):
        hub.devices.sort(key=lambda dp: (_port_sort(dp[1]) if dp[1] else 10 ** 9,
                                         natural_key(dp[0]["name"])))
    closed = set(model.get("rows_closed") or ())
    for hub in switches + list(clouds.values()):  # (switches includes the gear)
        # Devices on one switch port, or with one MAC address: under a header row ("Port 7 ·
        # 3 devices"), which closes and opens them. A device with several network ports
        # (joined): its ports in rows under it, when opened (its row's triangle).
        rows = []

        def key(d, port):
            if d.get("copy_of"):
                return None  # (a device shown on a second switch too)
            if port:
                return "port:" + port
            return "mac:" + d["macs"][0] if d.get("macs") else None
        counts = {}
        for d, port in hub.devices:
            k = key(d, port)
            if k:
                counts[k] = counts.get(k, 0) + 1
        done = set()
        ordered = []
        for d, port in hub.devices:
            k = key(d, port)
            if k and counts[k] > 1:
                if k in done:
                    continue
                done.add(k)
                members = [(m, p) for m, p in hub.devices if key(m, p) == k]
                group = "%s|%s" % (hub.id, k)
                ordered.append(({"id": "%s#group:%s" % (hub.id, k), "group_header": True,
                                 "group_key": group, "kind": "group", "count": len(members),
                                 "name": group_row_name(hub.id, k, members), "ips": [],
                                 "macs": [], "attachments": [],
                                 # (#94: its stripe, closed, the blend of theirs)
                                 "member_kinds": [m["kind"] for m, _ in members]}, None))
                if group not in closed:
                    ordered += members
                    hub.indent |= {m["id"] for m, _ in members}
                    ordered.append((None, "gap"))
            else:
                ordered.append((d, port))
        while ordered and ordered[-1][0] is None:  # (no gap after the last row)
            ordered.pop()
        gap = False
        clean = []
        for d, port in ordered:
            if d is None:
                gap = True
                continue
            if gap:
                hub.gap_before.add(d["id"])
                gap = False
            clean.append((d, port))
        ordered = clean
        for d, port in ordered:
            rows.append((d, port))
            if d.get("ports") and d.get("copy_of", d["id"]) in opened:
                for i, pt in enumerate(d["ports"]):
                    a = pt.get("attachment")
                    rows.append(({"id": "%s#port%d" % (d["id"], i), "copy_of": d.get(
                        "copy_of", d["id"]), "port_row": pt, "kind": d["kind"],
                        "name": port_row_name(pt), "ips": pt.get("ips") or [],
                        "macs": pt.get("macs") or [], "attachments": [a] if a else []},
                        port_key(a) if a and a["switch"] == hub.id else None))
        hub.devices = rows

    # The tree: each group of connected switches is rooted at its most central switch (usually
    # the core), so that the tree is as shallow as possible. Neighbors are in port order.
    adj = {h.id: [] for h in switches}
    for link in links:
        a, b = link["a"], link["b"]
        if a["switch"] in adj and b["switch"] in adj and a["switch"] != b["switch"]:
            adj[a["switch"]].append((b["switch"], link, a, b))
            adj[b["switch"]].append((a["switch"], link, b, a))

    def distances(start):
        """{hub id: hops from `start`} for every hub connected to it (breadth-first)."""
        dist = {start: 0}
        queue = [start]
        while queue:
            here = queue.pop(0)
            for other, *_ in adj[here]:
                if other not in dist:
                    dist[other] = dist[here] + 1
                    queue.append(other)
        return dist

    # The switches to which the PTP clock leaders are connected.
    leader_hubs = {a["switch"] for d in devices
                   if (d.get("clock") or {}).get("role") == "leader"
                   for a in d["attachments"][:1]}
    # Of these, the switches with a Dante clock leader (the audio network's clock), ahead of
    # one with another clock leader (an intercom's AES67 clock on its own VLAN).
    dante_leader_hubs = {a["switch"] for d in devices
                         if (d.get("clock") or {}).get("role") == "leader" and d.get("dante")
                         for a in d["attachments"][:1]}
    roots, seen = [], set()
    beside = {}  # the clock leader's switch -> the default gateway, drawn in line with it
    gm_beside = {}  # the lead switch -> the AVB grandmaster switch, drawn in line with it
    mine = {a["switch"] for d in devices if d["kind"] == "self" for a in d["attachments"]}
    for hub in sorted(switches, key=lambda h: natural_key(h.data["name"])):
        if hub.id in seen:
            continue
        group = distances(hub.id)
        seen.update(group)
        # The center is a read switch (or a router) ahead of a switch only found (an AVB
        # switch on a read switch's port: under it, whatever its links), then the hub with the
        # smallest eccentricity (fewest hops to the farthest hub), then the most links, then
        # the router (ahead of how full a hub is, so that hiding devices with Audio Devices
        # Only does not move the root).
        internet = next((i for i in group if (by_id[i].data.get("role") or "") == "Internet"),
                        None)
        center = min((i for i in group if i != internet),
                     key=lambda i: (not (pa and _is_foh(by_id[i])),
                                    by_id[i].gear is not None and not _is_router(by_id[i]),
                                    max(d for j, d in distances(i).items() if j != internet),
                                    -len(adj[i]),
                                    i not in leader_hubs, not _is_router(by_id[i]),
                                    -len(by_id[i].devices), by_id[i].data["name"]),
                     default=internet)
        # An audio network reads from the clock leader down: unless the center is the router
        # (a venue network, read from the Internet down), the root is the clock leader's
        # switch, else the managed switch at FOH or in the drive rack (by its name).
        if center != internet and not _is_router(by_id[center]):
            audio = [i for i in group if by_id[i].gear is None and
                     (i in leader_hubs or _is_foh(by_id[i]))]
            if audio:
                # (Several clock leaders: a Dante one first, then the most central switch.)
                center = min(audio, key=lambda i: (
                    i not in leader_hubs, i not in dante_leader_hubs,
                    max(d for j, d in distances(i).items() if j != internet),
                    natural_key(by_id[i].data["name"])))
        # An AVB network led by a switch read over its HTTP API that is its own gPTP
        # grandmaster (an LS10): the lead switch on top (a switch read over SNMP or its command
        # line, this computer's first, then the one nearest the grandmaster), the grandmaster
        # beside it, in line, when they are linked. With no such switch (LS10s only), the
        # grandmaster on top.
        gms = [i for i in group if by_id[i].gear is None and
               by_id[i].data.get("gptp_grandmaster") is True and
               by_id[i].data.get("read_over") == "HTTP API"]
        if gms and center != internet and not _is_router(by_id[center]):
            leads = [i for i in group if by_id[i].gear is None and i not in gms and
                     by_id[i].data.get("read_over") not in (None, "HTTP API")]
            if leads:
                hops = distances(gms[0])
                center = min(leads, key=lambda i: (i not in mine, hops.get(i, 10 ** 6),
                                                   natural_key(by_id[i].data["name"])))
                if any(other == gms[0] for other, *_ in adj[center]):
                    gm_beside[center] = gms[0]
            else:
                center = gms[0]
        # A router plugged into this switch (the default gateway first): beside it when the
        # switch is the clock leader's (in line with it), else at the top. (A router further
        # down stays where it is: re-rooting every switch from its branch would stretch the
        # map into a tall chain.)
        routers = [other for other, *_ in adj[center] if _is_router(by_id[other])]
        routers.sort(key=lambda i: not by_id[i].data.get("gateway"))  # (the gateway first)
        gateway = routers[0] if routers and center != internet else None
        if gateway is not None:
            if center in leader_hubs:
                beside[center] = gateway
            else:
                center = gateway
        # The Internet node (View → Internet) goes at the top when its router is the root
        # in any case: a network map reads from the Internet down. A router connected to a switch
        # further down (a venue's office network on an access port) keeps the Internet node
        # directly above it instead: re-rooting every switch from that branch would stretch
        # the map into one tall chain.
        if internet is not None and any(other == center for other, *_ in adj[internet]):
            center = internet
        roots.append(by_id[center])
    # Largest trees first. Then attach every hub to its root breadth-first, so that each hub's
    # parent is the one nearest the root.
    roots.sort(key=lambda h: (-len(distances(h.id)), -len(h.devices),
                              natural_key(h.data["name"])))
    placed = set()
    for root in roots:
        placed.add(root.id)
        queue = [root]
        while queue:
            hub = queue.pop(0)
            for other_id, link, mine, theirs in sorted(
                    adj[hub.id], key=lambda e: _port_sort(e[2]["if"])):
                if other_id in placed:
                    continue
                placed.add(other_id)
                child = by_id[other_id]
                child.parent, child.link, child.downlink, child.uplink = hub, link, mine, theirs
                hub.children.append(child)
                queue.append(child)
    roots += [c for c in clouds.values() if c.id not in placed]
    for hub in switches + list(clouds.values()):
        hub.left, hub.right = [], []  # PA System: the amp racks beside it, across the stage
    if pa:
        for hub in switches:
            hub.place = (places or {}).get(hub.id)
        # Seen from FOH: stage right to the left, stage left to the right. An amp rack fed
        # across the stage from another goes beside it, on its own side.
        for hub in switches:
            side, rack = _pa_side(hub)
            keep = []
            for child in hub.children:
                child_side, child_rack = _pa_side(child)
                if rack and child_rack and side and child_side and side != child_side:
                    (hub.left if child_side == "SR" else hub.right).append(child)
                    # (straight across between their headers: a link along a rail above
                    # would run on top of the rail of the switch that feeds them both)
                    child.in_line = True
                else:
                    keep.append(child)
            hub.children = _pa_sorted(keep)
    for hub_id, gm_id in gm_beside.items():  # (the AVB grandmaster, beside the lead switch)
        hub, gm = by_id[hub_id], by_id[gm_id]
        if gm in hub.children:
            hub.children.remove(gm)
            hub.right.append(gm)
            gm.in_line = True
    for hub_id, router_id in beside.items():  # (the default gateway, beside its switch)
        hub, router = by_id[hub_id], by_id[router_id]
        if router in hub.children:
            hub.children.remove(router)
            hub.right.append(router)
            router.in_line = True  # (its link straight across from the switch's side)

    def node_h(hub):
        """A switch card's height: header plus a row per device."""
        return HEAD_H + sum(row_h(d) for d, _ in hub.devices) + \
            GROUP_GAP * len(hub.gap_before) + (LIST_PAD if hub.devices else 0)

    def measure(hub, cols):
        """Calculate each hub's child rows and the width and height of its whole subtree
        (tree_w, tree_h), bottom up. cols: (switches per row under a switch whose children
        are all edge switches, under one whose children have switches of their own)."""
        for c in hub.children + hub.left + hub.right:
            measure(c, cols)
        branch = any(c.children for c in hub.children)
        hub.child_rows = _rows_of(hub.children, cols[1] if branch else cols[0])
        hub.row_offsets = []
        widths = []
        for r in hub.child_rows:
            offsets, width = _pack(r)
            hub.row_offsets.append(offsets)
            widths.append(width)
        lane = LANE if len(hub.child_rows) > 1 else 0
        hub.rows_w = max(widths) if widths else 0
        # Room beside the node for the line out of its side, when it has switches under it.
        own = card_w(hub) + (2 * SIDE if hub.children else 0)
        hub.main_w = max(own, hub.rows_w + lane)
        hub.tree_h = node_h(hub) + sum(V_GAP + max(c.tree_h for c in r) for r in hub.child_rows)
        # The amp racks beside it (PA System), each with its own subtree.
        hub.left_w = sum(c.tree_w + ACROSS_GAP for c in hub.left)
        hub.tree_w = hub.left_w + hub.main_w + sum(c.tree_w + ACROSS_GAP for c in hub.right)
        hub.tree_h = max([hub.tree_h] + [c.tree_h for c in hub.left + hub.right])
        hub.outline = _outline(hub)

    def _outline(hub):
        """The space a hub's subtree takes, as rectangles (x, y, w, h) from its left edge and
        top: its node's band (the node, and the line out of its side), everything under its
        node, and the amp racks beside it. A small neighbor can then sit beside the node,
        over the empty space next to it, instead of beside the whole subtree under it."""
        many = len(hub.child_rows) > 1
        lane = LANE if many else 0
        x0 = hub.left_w
        rows_x = x0 + lane + (hub.main_w - lane - hub.rows_w) / 2
        if hub.children:
            node_x = rows_x + hub.rows_w / 2 - card_w(hub) / 2
            node_x = min(max(node_x, x0 + (LANE if many else SIDE)),
                         x0 + hub.main_w - card_w(hub) - SIDE)
        else:
            node_x = x0 + (hub.main_w - card_w(hub)) / 2
        h = node_h(hub)
        side = SIDE if hub.children else 0
        # (Several rows: the line out of its left side runs to the lane at the subtree's left
        # edge, so the band reaches that far.)
        band_x = x0 if many else node_x - side
        rects = [(band_x, 0, node_x + card_w(hub) + side - band_x, h)]
        if hub.children:
            rects.append((x0, h, hub.main_w, hub.tree_h - h))
        x = 0
        for child in hub.left:  # (each by its own outline)
            rects += [(x + cx, cy, cw, ch) for cx, cy, cw, ch in child.outline]
            x += child.tree_w + ACROSS_GAP
        x = x0 + hub.main_w + ACROSS_GAP
        for child in hub.right:
            rects += [(x + cx, cy, cw, ch) for cx, cy, cw, ch in child.outline]
            x += child.tree_w + ACROSS_GAP
        return rects

    def _pack(row):
        """Each subtree's left edge in a row of them, left to right, as close as their
        outlines allow (H_GAP apart where they are side by side), and the row's width."""
        placed, offsets = [], []
        for child in row:
            at = None
            for ox, oy, ow, oh in placed:
                for x, y, w, h in child.outline:
                    if y < oy + oh and oy < y + h:  # (side by side: keep them apart)
                        need = ox + ow + H_GAP - x
                        at = need if at is None else max(at, need)
            at = 0.0 if at is None else at
            if offsets:  # (never to the left of the one before it: the order is kept)
                before = row[len(offsets) - 1]
                at = max(at, offsets[-1] + _node_left(before) + card_w(before) + H_GAP -
                         _node_left(child))
            offsets.append(at)
            placed += [(at + x, y, w, h) for x, y, w, h in child.outline]
        left = min(x for x, _, _, _ in placed)
        right = max(x + w for x, _, w, _ in placed)
        return [o - left for o in offsets], right - left

    def _node_left(hub):
        """Where a hub's node is, from its subtree's left edge."""
        x, _, w, _ = hub.outline[0]
        return x + w - card_w(hub) - (SIDE if hub.children else 0)

    def place(hub, x0, y, out):
        """Place `hub`'s subtree with its left edge at x0 and top at y, adding its node,
        rows, lines and labels to `out`."""
        # The node is centered over the switches under it (a tree, root at the top center). Its
        # link down leaves from the side of its header and drops into the top of each switch
        # under it: with one row of them, from the right side down to a rail over the row;
        # with several rows, from the left side to a lane down the left joining their rails.
        hub.tree_x = x0
        # The amp racks beside it (PA System) first, on either side of its own subtree.
        beside_x = x0
        for child in hub.left:
            place(child, beside_x, y, out)
            beside_x += child.tree_w + ACROSS_GAP
        x0 += hub.left_w
        many = len(hub.child_rows) > 1
        lane = LANE if many else 0
        rows_x = x0 + lane + (hub.main_w - lane - hub.rows_w) / 2
        if hub.children:
            # Centered over its rows, but kept clear of the lane (or the side run) and inside
            # its own subtree.
            node_x = rows_x + hub.rows_w / 2 - card_w(hub) / 2
            node_x = min(max(node_x, x0 + (LANE if many else SIDE)),
                         x0 + hub.main_w - card_w(hub) - SIDE)
        else:
            node_x = x0 + (hub.main_w - card_w(hub)) / 2
        hub.rect = Rect(node_x, y, card_w(hub), node_h(hub))
        hub.head = Rect(node_x, y, card_w(hub), HEAD_H)
        out.hubs.append(hub)
        row_y = y + HEAD_H
        out.indented |= hub.indent
        for d, port in hub.devices:
            if d["id"] in hub.gap_before:
                row_y += GROUP_GAP
            out.rows[d["id"]] = Rect(node_x, row_y, card_w(hub), row_h(d))
            out.row_hub[d["id"]] = hub
            out.row_port[d["id"]] = port
            row_y += row_h(d)
        beside_x = x0 + hub.main_w + ACROSS_GAP
        for child in hub.right:
            place(child, beside_x, y, out)
            beside_x += child.tree_w + ACROSS_GAP
        # The cross-stage links, drawn as every link is: out of the side of this switch's
        # header, along a rail above, and down into the top of the rack beside it.
        for child in hub.left + hub.right:
            on_left = child in hub.left
            side = -1 if on_left else 1
            start = (hub.rect.x if on_left else hub.rect.right, y + HEAD_H / 2)
            if getattr(child, "in_line", False):
                end = (child.rect.right if on_left else child.rect.x,
                       child.rect.y + HEAD_H / 2)
                out.lines.append({"kind": "link", "in_line": True,
                                  "points": in_line_points(start, end),
                                  "link": child.link, "parent": hub.id, "child": child.id})
                text = _link_text(child)
                if text:
                    out.labels.append({"text": text, "x": min(start[0], end[0]) + 7,
                                       "y": start[1] - 9,
                                       "max_width": abs(end[0] - start[0]) - 14,
                                       "kind": "link", "child": child.id, "link": child.link})
                continue
            drop = child.rect.x + DROP_X
            out.lines.append({"kind": "link", "across": True, "side": side,
                              "points": across_points(start, (drop, child.rect.y), side),
                              "link": child.link, "parent": hub.id, "child": child.id})
            ends = [child.downlink.get("port") if child.downlink else None,
                    child.uplink.get("port") if child.uplink else None]
            text = " ↔ ".join(str(p) for p in ends if p)
            speed = child.link.get("speed") if child.link else None
            if speed:
                text = (text + "  ·  " if text else "") + speed_text(speed)
            if text:
                out.labels.append({"text": text, "x": drop + 7, "y": child.rect.y - 9,
                                   "max_width": child.tree_x + child.tree_w - drop - 13,
                                   "kind": "link", "child": child.id, "link": child.link})
        if not hub.children:
            return
        top = hub.rect.bottom
        head_y = y + HEAD_H / 2
        rails = []
        for row in hub.child_rows:
            rail_y = top + V_GAP / 2
            drops = []
            for child, offset in zip(row, hub.row_offsets[hub.child_rows.index(row)]):
                place(child, rows_x + offset, top + V_GAP, out)
                drop = child.rect.x + DROP_X
                drops.append(drop)
                out.lines.append({"kind": "link",
                                  "points": [(drop, rail_y), (drop, child.rect.y)],
                                  "link": child.link, "parent": hub.id, "child": child.id})
                # The link's label ("45 ↔ 24  ·  1 Gb/s") is placed directly above the child, right
                # of the drop line, and may extend no further than the child's subtree.
                ends = [child.downlink.get("port") if child.downlink else None,
                        child.uplink.get("port") if child.uplink else None]
                text = " ↔ ".join(str(p) for p in ends if p)
                speed = child.link.get("speed") if child.link else None
                if speed:
                    text = (text + "  ·  " if text else "") + speed_text(speed)
                if text:
                    out.labels.append({"text": text, "x": drop + 7, "y": child.rect.y - 9,
                                       "max_width": child.tree_x + child.tree_w - drop - 13,
                                       "kind": "link", "child": child.id, "link": child.link})
            rails.append((rail_y, drops))
            top += V_GAP + max(c.tree_h for c in row)
        # The trunk: out of the side of the header and down to the last rail (several rows:
        # the left side into the lane; one row: the right side).
        if many:
            trunk_x = x0 + LANE / 2
            out.lines.append({"kind": "rail",
                              "points": [(hub.rect.x, head_y), (trunk_x, head_y),
                                         (trunk_x, rails[-1][0])],
                              "hub": hub.id})
        else:
            trunk_x = hub.rect.right + SIDE
            out.lines.append({"kind": "rail", "points": [(hub.rect.right, head_y),
                                                         (trunk_x, head_y),
                                                         (trunk_x, rails[0][0])], "hub": hub.id})
        # Each row's rail runs from the trunk across all its drop lines.
        for rail_y, drops in rails:
            xs = drops + [trunk_x]
            if max(xs) > min(xs):
                out.lines.append({"kind": "rail", "points": [(min(xs), rail_y),
                                                             (max(xs), rail_y)], "hub": hub.id})

    def arrange(cols, root_cols):
        """A whole Layout with these columns per row under switches, and `root_cols` trees
        per row."""
        result = Layout()
        for r in roots:
            measure(r, cols)
        y = 0
        for row in _rows_of(roots, root_cols):
            x = 0
            for root in row:
                place(root, x, y, result)
                x += root.tree_w + H_GAP * 2
            y += max(r.tree_h for r in row) + ROOT_GAP_Y
        return result

    # Try several widths and keep the one whose shape best fits the window (aspect).
    best = None

    def most(branch):
        """The most switches under any one switch (of that kind), capped at CHILD_COLS: the
        widest row worth trying."""
        return min(CHILD_COLS, max([len(h.children) for h in switches if h.children and
                                    any(c.children for c in h.children) == branch] + [1]))
    # Up to ROW_MAX switches side by side under one switch, always: the same network is laid
    # out the same way in any window (only the trees' own arrangement follows its shape).
    choices = [(min(ROW_MAX, most(False)), min(ROW_MAX, most(True)))]
    for cols in choices:
        for root_cols in range(1, min(len(roots), ROOT_COLS) + 1):
            trial = arrange(cols, root_cols)
            xs = [h.rect.x for h in trial.hubs] + [h.rect.right for h in trial.hubs]
            ys = [h.rect.y for h in trial.hubs] + [h.rect.bottom for h in trial.hubs]
            w, h = max(xs) - min(xs), max(ys) - min(ys)
            # The deviation from the window's shape (log of the ratio, so that too wide and too
            # tall count equally), plus a small area term that breaks ties toward compactness.
            score = abs(math.log(max(w, 1) / max(h, 1) / aspect)) + w * h * 1e-8
            if best is None or score < best[0] - 1e-9:
                best = (score, cols, root_cols)
    out = arrange(best[1], best[2])
    out.columns = best[1]
    out.base_lines = [dict(line) for line in out.lines]  # as laid out, before any moves
    moved = clear_moves(out.hubs, moved) if moved else moved
    out.moved = dict(moved or {})
    if moved:
        apply_moves(out, moved)
    set_bounds(out)
    return out


CLEAR_GAP = 12  # px: a dragged switch is kept at least this far from any other card


def clear_moves(hubs, moved, rounds=20):
    """`moved` with each dragged switch pushed sideways, as little as needed, until its cards
    (it and everything under it) overlap no other card. A move saved on an earlier map can
    land on a card the new layout put there (a new device made a switch longer or wider)."""
    moved = {k: tuple(v) for k, v in moved.items()}
    by_id = {h.id: h for h in hubs}

    def under(hub):
        """The ids of a hub and everything under it."""
        ids, todo = set(), [hub]
        while todo:
            h = todo.pop()
            ids.add(h.id)
            todo += list(h.children) + list(getattr(h, "left", [])) + \
                list(getattr(h, "right", []))
        return ids

    def depth(hub_id):
        n, h = 0, by_id[hub_id]
        while h.parent is not None:
            n, h = n + 1, h.parent
        return n
    for hub_id in sorted((k for k in moved if k in by_id), key=depth):
        group = under(by_id[hub_id])
        for _ in range(rounds):
            shift = shifts(hubs, moved)
            boxes = {h.id: (h.rect.x + shift[h.id][0], h.rect.y + shift[h.id][1],
                            h.rect.w, h.rect.h) for h in hubs if h.rect}
            push = None
            for a in group & set(boxes):
                ax, ay, aw, ah = boxes[a]
                for b, (bx, by, bw, bh) in boxes.items():
                    if b in group or not (ax < bx + bw + CLEAR_GAP and
                                          bx < ax + aw + CLEAR_GAP and
                                          ay < by + bh and by < ay + ah):
                        continue
                    right = bx + bw + CLEAR_GAP - ax
                    left = bx - CLEAR_GAP - (ax + aw)
                    step = right if right < -left else left
                    if push is None or abs(step) > abs(push):
                        push = step
            if push is None:
                break
            dx, dy = moved[hub_id]
            moved[hub_id] = (dx + push, dy)
    return moved


def apply_moves(lay, moved):
    """Move switches the user dragged: each by its (dx, dy) from where the layout put it, and
    everything under it (its devices, and the switches below it) with it; then route the lines
    again (route). Ids no longer on the map are ignored."""
    shift = shifts(lay.hubs, moved)

    def move(rect, d):
        """`rect`, moved by `d`."""
        return Rect(rect.x + d[0], rect.y + d[1], rect.w, rect.h) if rect else rect

    for hub in lay.hubs:
        d = shift[hub.id]
        hub.rect, hub.head = move(hub.rect, d), move(hub.head, d)
    for device_id, rect in list(lay.rows.items()):
        lay.rows[device_id] = move(rect, shift.get(lay.row_hub[device_id].id, (0, 0)))
    lay.lines = route(lay.base_lines, shift)
    in_line = {x["child"]: x["points"] for x in lay.lines if x.get("in_line")}
    for label in lay.labels:
        place = in_line.get(label.get("child")) if label.get("kind") == "link" else None
        place = in_line_label(place) if place else None
        if place:  # (from the link as routed now: both its ends may have moved)
            label["x"], label["y"], label["max_width"] = place
            continue
        d = shift.get(label.get("child"), (0, 0))
        label["x"], label["y"] = label["x"] + d[0], label["y"] + d[1]


def shifts(hubs, moved):
    """{hub id: (dx, dy)}: each hub's total move, its own plus that of every hub above it."""
    shift = {}

    def offset(hub):
        """A hub's total move."""
        if hub.id not in shift:
            own = moved.get(hub.id) or (0, 0)
            up = offset(hub.parent) if hub.parent is not None else (0, 0)
            shift[hub.id] = (own[0] + up[0], own[1] + up[1])
        return shift[hub.id]
    for hub in hubs:
        offset(hub)
    return shift


def route(lines, shift):
    """The layout's lines (as first laid out) with the hubs in `shift` moved, routed as the tree
    draws them: a moved switch drops straight down from its parent's rail, which now reaches
    across to it; one moved above that rail is reached with a bend. The lines come back in
    the same order, one for one, then any rail a move made necessary."""
    out, reach, trunk = [], {}, {}
    for line in lines:
        if line["kind"] == "rail":
            d = shift.get(line.get("hub"), (0, 0))
            points = [(x + d[0], y + d[1]) for x, y in line["points"]]
            if len(points) == 3:  # the trunk, down the side of the hub
                trunk[line["hub"]] = points[-1][0]
            out.append(dict(line, points=points))
            continue
        top, child = shift.get(line.get("parent"), (0, 0)), shift.get(line.get("child"), (0, 0))
        (x0, y0), (x1, y1) = line["points"][0], line["points"][-1]
        if line.get("in_line"):  # beside, in line: straight across between the headers
            a, b = (x0 + top[0], y0 + top[1]), (x1 + child[0], y1 + child[1])
            out.append(dict(line, points=in_line_points(a, b)))
            continue
        if line.get("across"):  # a cross-stage link: from the side, along a rail, down
            a, b = (x0 + top[0], y0 + top[1]), (x1 + child[0], y1 + child[1])
            out.append(dict(line, points=across_points(a, b, line.get("side", 1))))
            continue
        rail_y = y0 + top[1]
        if top == child:  # moved together (or not at all): as laid out
            points = [(x + top[0], y + top[1]) for x, y in line["points"]]
        else:
            x, y = x1 + child[0], y1 + child[1]
            if y > rail_y + 6:  # below the rail: straight down from it
                points = [(x, rail_y), (x, y)]
            else:  # level with it or above: a bend from the rail where it was
                middle = rail_y + (y - rail_y) / 2
                points = [(x0 + top[0], rail_y), (x0 + top[0], middle), (x, middle), (x, y)]
        reach.setdefault((line.get("parent"), rail_y), []).append(points[0][0])
        out.append(dict(line, points=points))
    # Each rail runs from the trunk across every drop on it, wherever the drops now are.
    done = set()
    for i, line in enumerate(out):
        pts = line["points"]
        if line["kind"] == "rail" and len(pts) == 2 and pts[0][1] == pts[1][1]:
            key = (line["hub"], pts[0][1])
            xs = reach.get(key, []) + ([trunk[key[0]]] if key[0] in trunk else [])
            if xs:
                out[i] = dict(line, points=[(min(xs), key[1]), (max(xs), key[1])])
            done.add(key)
    for key, xs in reach.items():
        xs = xs + ([trunk[key[0]]] if key[0] in trunk else [])
        if key not in done and max(xs) > min(xs):
            out.append({"kind": "rail", "points": [(min(xs), key[1]), (max(xs), key[1])],
                        "hub": key[0]})
    return out


def join_corners(lines, radius):
    """The lines as drawn with rounded corners (radius > 0): a corner where two lines meet end
    to end (a rail and the drop at its end, a trunk and the rail it turns into) is otherwise
    drawn as two separate lines, and stays square. At each such corner one line is cut back a
    little and the other extended round the corner, so that the corner belongs to one line and
    is rounded like every other. The lines come back one for one (in the same order); a point
    where three or more lines meet (a rail passing a drop) is left as it is."""
    if radius <= 0:
        return [dict(line) for line in lines]
    out = [dict(line, points=list(line["points"])) for line in lines]

    def key(point):
        """A point, to the hundredth: lines meeting there share it."""
        return (round(point[0], 2), round(point[1], 2))

    ends = {}  # point → [(line index, 0 for its start, -1 for its end)]
    for i, line in enumerate(out):
        pts = line["points"]
        if len(pts) < 2:
            continue
        ends.setdefault(key(pts[0]), []).append((i, 0))
        ends.setdefault(key(pts[-1]), []).append((i, -1))

    def inside(point, skip):
        """Whether `point` lies inside a segment of another line (where lines meet in a T)."""
        x, y = point
        for j, line in enumerate(out):
            if j in skip:
                continue
            pts = line["points"]
            for (ax, ay), (bx, by) in zip(pts, pts[1:]):
                if abs(ax - bx) < 0.01 and abs(x - ax) < 0.01 and \
                        min(ay, by) + 0.01 < y < max(ay, by) - 0.01:
                    return True
                if abs(ay - by) < 0.01 and abs(y - ay) < 0.01 and \
                        min(ax, bx) + 0.01 < x < max(ax, bx) - 0.01:
                    return True
        return False

    def toward(line_index, end):
        """The point next to a line's end, along it."""
        pts = out[line_index]["points"]
        return pts[1] if end == 0 else pts[-2]

    for point, meeting in list(ends.items()):
        if len(meeting) != 2 or meeting[0][0] == meeting[1][0]:
            continue
        (i, end_i), (j, end_j) = meeting
        p = out[i]["points"][end_i]
        qi, qj = toward(i, end_i), toward(j, end_j)
        di = (qi[0] - p[0], qi[1] - p[1])
        dj = (qj[0] - p[0], qj[1] - p[1])
        if abs(di[0] * dj[0] + di[1] * dj[1]) > 0.01 or inside(p, {i, j}):
            continue  # not a right angle, or a T
        # The link (the drop) carries the corner; the rail is cut back.
        carrier, cut = (j, i) if out[j]["kind"] == "link" or out[i]["kind"] != "link" else (i, j)
        end_cut = end_i if cut == i else end_j
        end_carrier = end_j if carrier == j else end_i
        q = toward(cut, end_cut)
        length = ((q[0] - p[0]) ** 2 + (q[1] - p[1]) ** 2) ** 0.5
        if length < 1:
            continue
        t = min(2 * radius, length / 2)
        trimmed = (p[0] + (q[0] - p[0]) / length * t, p[1] + (q[1] - p[1]) / length * t)
        out[cut]["points"][end_cut] = trimmed
        if end_carrier == 0:
            out[carrier]["points"].insert(0, trimmed)
        else:
            out[carrier]["points"].append(trimmed)
    return out


def square_corners(lines):
    """The points where exactly two lines meet end to end at a right angle: corners drawn
    square however Rounded line corners is set (join_corners leaves none)."""
    ends = {}
    for i, line in enumerate(lines):
        pts = line["points"]
        if len(pts) < 2:
            continue
        for end, nxt in ((pts[0], pts[1]), (pts[-1], pts[-2])):
            ends.setdefault((round(end[0], 2), round(end[1], 2)), []).append(
                (i, (nxt[0] - end[0], nxt[1] - end[1])))
    corners = []
    for point, meeting in ends.items():
        if len(meeting) == 2 and meeting[0][0] != meeting[1][0]:
            (_, a), (_, b) = meeting
            if abs(a[0] * b[0] + a[1] * b[1]) < 0.01:
                corners.append(point)
    return corners


def set_bounds(out):
    """The map's bounds: every node and line, with a 30-unit margin."""
    rects = [h.rect for h in out.hubs]
    if rects:
        pts = [p for ln in out.lines for p in ln["points"]]
        x1 = min([r.x for r in rects] + [p[0] for p in pts]) - 30
        y1 = min([r.y for r in rects] + [p[1] for p in pts]) - 30
        x2 = max([r.right for r in rects] + [p[0] for p in pts]) + 30
        y2 = max([r.bottom for r in rects] + [p[1] for p in pts]) + 30
        out.bounds = Rect(x1, y1, x2 - x1, y2 - y1)


def label_rect(label, char_w=6.4, height=13):
    """The approximate extent of a label's text (the drawing trims it to max_width)."""
    width = min(len(label["text"]) * char_w, label["max_width"])
    return Rect(label["x"], label["y"] - height + 3, width, height)


def check(layout):
    """Drawing problems: overlapping nodes, lines through nodes, labels overlapping other items."""
    problems = []
    boxes = [(h.id, h.rect) for h in layout.hubs]
    for i, (a, ra) in enumerate(boxes):
        for b, rb in boxes[i + 1:]:
            if ra.intersects(rb):
                problems.append("%s overlaps %s" % (a, b))
    segments = [(ln["kind"], p, q) for ln in layout.lines
                for p, q in zip(ln["points"], ln["points"][1:])]  # noqa: B905
    for kind, (x1, y1), (x2, y2) in segments:
        for name, r in boxes:
            if x1 == x2 and r.x < x1 < r.right and min(y1, y2) < r.bottom and \
                    max(y1, y2) > r.y:
                problems.append("%s line runs through %s" % (kind, name))
            elif y1 == y2 and r.y < y1 < r.bottom and min(x1, x2) < r.right and \
                    max(x1, x2) > r.x:
                problems.append("%s line runs through %s" % (kind, name))
    rects = [(lb["text"], label_rect(lb)) for lb in layout.labels]
    for i, (a, ra) in enumerate(rects):
        for b, rb in rects[i + 1:]:
            if ra.intersects(rb):
                problems.append("labels collide: %r / %r" % (a, b))
        for name, r in boxes:
            if ra.intersects(r):
                problems.append("label %r on %s" % (a, name))
        for kind, (x1, y1), (x2, y2) in segments:
            seg = Rect(min(x1, x2), min(y1, y2), abs(x2 - x1) or 0.5, abs(y2 - y1) or 0.5)
            if ra.intersects(seg):
                problems.append("label %r crossed by a %s line" % (a, kind))
    return problems
