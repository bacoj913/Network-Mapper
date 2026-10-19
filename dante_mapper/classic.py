"""The original map style: where everything goes. Pure geometry, no drawing, so it can be tested.

Each switch is a faceplate with a square for each port in use. Its devices are cards in a row
under it, each joined to its port by a cable. Switches hang under the switch they connect to,
centred under it, the cable between them running from port to port (down a lane left between
the parent's device cards, in port order):

                    [ SW-FOH            192.168.10.2 ]
                    [ ■ ■ ■ □ ■ ■ □ ■ ■ ■            ]
                  /     |      \\              \\
          [CONSOLE] [THIS PC] [DESK]   lane   [TALKBACK]
                                         |
                    [ SW-STAGE ... ]

Audio flows are drawn as arrows from transmitter to receiver, arcing under the cards.
"""

from .layout import HIDDEN_KINDS, Hub, Rect, speed_text, _port_sort

CARD_W, CARD_H, CARD_GAP = 178, 86, 22
PORT_W, PORT_GAP = 15, 4
SW_H, TIER_GAP, DEV_DROP = 74, 120, 86
SUBTREE_GAP, TRUNK_GAP = 60, 56
MAX_PORTS = 52  # a bigger switch shows only the ports in use


class ClassicLayout:
    def __init__(self):
        self.hubs = []  # switches (and the "Network" node), each with .rect, .ports, .cx
        self.rows = {}  # device id -> Rect of its card
        self.row_hub = {}  # device id -> Hub
        self.row_port = {}  # device id -> port key or None
        self.wires = []  # {"kind", "path": [("M", x, y), ("C", ...), ("L", x, y)], ...}
        self.labels = []  # {"text", "x", "y" (baseline), "anchor": "start"|"middle", "kind"}
        self.lines = []  # (none: kept so code that reads compact layouts still works)
        self.bounds = Rect(0, 0, 0, 0)


def short_port(name):
    """The number at the end of a port's name, for the label under its square."""
    import re
    text = str(name or "")
    m = re.search(r"(\d+)$", text)
    return m.group(1) if m and len(text) > 4 else text


def build(model, show_other=True):
    devices = [d for d in model["devices"] if show_other or d["kind"] not in HIDDEN_KINDS]
    switches = [Hub(s) for s in model["switches"]]
    by_id = {h.id: h for h in switches}
    cloud = Hub({"id": "__net", "name": "Network" if not switches else "Unmanaged / unknown",
                 "ip": "", "ports": {}}, cloud=True)
    placed = {}
    for d in devices:
        a = next((a for a in d["attachments"] if a["switch"] in by_id), None)
        host = by_id[a["switch"]] if a else cloud
        host.devices.append((d, str(a["if"]) if a else None))
        placed[d["id"]] = host

    # The tree: from the clock leader's switch, else the one with the most devices.
    adj = {h.id: [] for h in switches}
    for link in model["links"]:
        a, b = link["a"], link["b"]
        if a["switch"] in adj and b["switch"] in adj and a["switch"] != b["switch"]:
            adj[a["switch"]].append((b["switch"], link, a, b))
            adj[b["switch"]].append((a["switch"], link, b, a))
    leader = next((d for d in devices if (d.get("clock") or {}).get("role") == "leader"), None)
    leader_host = placed.get(leader["id"]) if leader else None
    # Every device counts, shown or not, so Audio Only doesn't move the top.
    on_switch = {}
    for d in model["devices"]:
        a = next((a for a in d["attachments"] if a["switch"] in by_id), None)
        if a:
            on_switch[a["switch"]] = on_switch.get(a["switch"], 0) + 1
    order = sorted(switches, key=lambda h: (h is not leader_host, -on_switch.get(h.id, 0)))
    roots, seen = [], set()
    for start in order:
        if start.id in seen:
            continue
        roots.append(start)
        seen.add(start.id)
        queue = [start]
        while queue:
            hub = queue.pop(0)
            for other_id, link, mine, theirs in adj[hub.id]:
                if other_id in seen:
                    continue
                seen.add(other_id)
                child = by_id[other_id]
                child.parent, child.link, child.downlink, child.uplink = hub, link, mine, theirs
                hub.children.append(child)
                queue.append(child)
    if cloud.devices:
        roots.append(cloud)

    # Ports shown on each faceplate: those in use, and the rest if the switch isn't too big.
    for hub in switches + [cloud]:
        used = {p for _, p in hub.devices if p}
        for link in model["links"]:
            for end in (link["a"], link["b"]):
                if end["switch"] == hub.id and end["if"] is not None:
                    used.add(str(end["if"]))
        for d in model["devices"]:
            for a in d["attachments"]:
                if a["switch"] == hub.id:
                    used.add(str(a["if"]))
        ports = hub.data.get("ports") or {}
        every = sorted(ports, key=_port_sort)
        shown = [p for p in every if p in used or (ports[p].get("up") and len(every) <= MAX_PORTS)]
        if len(shown) > MAX_PORTS:
            shown = [p for p in shown if p in used]
        shown += [p for p in used if p not in shown]
        hub.ports = sorted(shown, key=_port_sort)
        hub.used = used
        hub.devices.sort(key=lambda dp: (_port_sort(dp[1]) if dp[1] else 10 ** 9,
                                         dp[0]["name"].lower()))
        hub.box_w = max(230, len(hub.ports) * (PORT_W + PORT_GAP) + 24)
        # A lane in the row of cards for each cable down to another switch.
        hub.row_w = (len(hub.devices) * (CARD_W + CARD_GAP) - CARD_GAP +
                     len(hub.children) * TRUNK_GAP) if hub.devices else 0

    def width(hub):
        kids = sum(width(c) for c in hub.children) + max(0, len(hub.children) - 1) * SUBTREE_GAP
        hub.own_w = max(hub.box_w, hub.row_w)
        hub.tree_w = max(hub.own_w, kids)
        return hub.tree_w

    out = ClassicLayout()

    def port_x(hub, port):
        if str(port) not in hub.ports:
            return hub.cx
        total = len(hub.ports) * (PORT_W + PORT_GAP) - PORT_GAP
        return hub.cx - total / 2 + hub.ports.index(str(port)) * (PORT_W + PORT_GAP) + PORT_W / 2

    def place(hub, x0, y):
        hub.cx = x0 + hub.tree_w / 2
        hub.rect = Rect(hub.cx - hub.box_w / 2, y, hub.box_w, SW_H)
        hub.head = hub.rect
        out.hubs.append(hub)
        dev_y = y + SW_H + DEV_DROP
        dx = hub.cx - hub.row_w / 2
        lanes = sorted(hub.children, key=lambda c: _port_sort(str(c.downlink["if"])))
        for c in hub.children:
            c.lane_x = None
        for d, port in hub.devices:
            while lanes and _port_sort(str(lanes[0].downlink["if"])) < \
                    (_port_sort(port) if port else 10 ** 9):
                lanes.pop(0).lane_x = dx + (TRUNK_GAP - CARD_GAP) / 2
                dx += TRUNK_GAP
            out.rows[d["id"]] = Rect(dx, dev_y, CARD_W, CARD_H)
            out.row_hub[d["id"]] = hub
            out.row_port[d["id"]] = port
            dx += CARD_W + CARD_GAP
        if hub.devices:
            while lanes:
                lanes.pop(0).lane_x = dx + (TRUNK_GAP - CARD_GAP) / 2
                dx += TRUNK_GAP
        for c in hub.children:
            c.lane_y = dev_y if hub.devices else None
        child_y = y + SW_H + (DEV_DROP + CARD_H + TIER_GAP if hub.devices else TIER_GAP)
        kids_w = sum(c.tree_w for c in hub.children) + \
            max(0, len(hub.children) - 1) * SUBTREE_GAP
        cx = hub.cx - kids_w / 2
        for c in hub.children:
            place(c, cx, child_y)
            cx += c.tree_w + SUBTREE_GAP

    x = 0
    for root in roots:
        width(root)
        place(root, x, 0)
        x += root.tree_w + SUBTREE_GAP * 2

    # Cables between switches, port to port.
    for hub in out.hubs:
        if hub.parent is None:
            continue
        p = hub.parent
        x1 = port_x(p, hub.downlink["if"]) if hub.downlink["if"] is not None else p.cx
        y1 = p.rect.bottom
        x2 = port_x(hub, hub.uplink["if"]) if hub.uplink["if"] is not None else hub.cx
        y2 = hub.rect.y
        if hub.lane_y is not None:  # down the lane between the parent's cards
            top, bottom, lane = hub.lane_y - 14, hub.lane_y + CARD_H + 14, hub.lane_x
            path = [("M", x1, y1), ("C", x1, (y1 + top) / 2, lane, (y1 + top) / 2, lane, top),
                    ("L", lane, bottom),
                    ("C", lane, (bottom + y2) / 2, x2, (bottom + y2) / 2, x2, y2)]
            lx, ly, anchor = lane + 6, hub.lane_y + CARD_H + 30, "start"
        else:
            mid = (y1 + y2) / 2
            path = [("M", x1, y1), ("C", x1, mid, x2, mid, x2, y2)]
            lx, ly, anchor = (x1 + x2) / 2 + 8, mid - 4, "start"
        out.wires.append({"kind": "trunk", "path": path, "link": hub.link,
                          "parent": p.id, "child": hub.id})
        text = " ⇄ ".join(t for t in (hub.downlink.get("port"),
                                      speed_text((hub.link or {}).get("speed")),
                                      hub.uplink.get("port")) if t)
        if text:
            out.labels.append({"text": text, "x": lx, "y": ly, "anchor": anchor,
                               "kind": "trunk", "child": hub.id})

    # Cables from each port to the devices on it, and to their second (redundant) ports.
    for hub in out.hubs:
        for d, port in hub.devices:
            card = out.rows[d["id"]]
            a = next((a for a in d["attachments"] if a["switch"] == hub.id), None)
            x1, y1 = (port_x(hub, port) if port else hub.cx), hub.rect.bottom
            x2, y2 = card.cx, card.y
            mid = y1 + (y2 - y1) * 0.55
            out.wires.append({"kind": "device", "path": [("M", x1, y1),
                                                         ("C", x1, mid, x2, mid - 10, x2, y2)],
                              "attachment": a, "cloud": hub.cloud, "device": d["id"]})
            if a:
                text = " · ".join(t for t in (short_port(a.get("port")),
                                              speed_text(a.get("speed"))) if t)
                if text:
                    out.labels.append({"text": text, "x": x2, "y": y2 - 6,
                                       "anchor": "middle", "kind": "device"})
            for extra in d["attachments"][1:]:
                other = by_id.get(extra["switch"])
                if other is None or not hasattr(other, "cx"):
                    continue
                x1, y1 = port_x(other, extra["if"]), other.rect.bottom
                x2, y2 = card.right - 14, card.y
                out.wires.append({"kind": "secondary", "attachment": extra, "device": d["id"],
                                  "path": [("M", x1, y1),
                                           ("C", x1, y1 + 80, x2, y2 - 80, x2, y2)]})

    boxes = [h.rect for h in out.hubs] + list(out.rows.values())
    if boxes:
        x1 = min(b.x for b in boxes) - 40
        y1 = min(b.y for b in boxes) - 40
        x2 = max(b.right for b in boxes) + 40
        y2 = max(b.bottom for b in boxes) + 300  # room for the flows arcing under the cards
        out.bounds = Rect(x1, y1, x2 - x1, y2 - y1)
    out.port_x = port_x
    return out


def check(lay):
    """Drawing problems: switches or cards on top of each other."""
    boxes = [("switch " + h.id, h.rect) for h in lay.hubs] + \
        [("card " + i, r) for i, r in lay.rows.items()]
    problems = []
    boxes.sort(key=lambda b: b[1].x)
    for i, (a, ra) in enumerate(boxes):
        for b, rb in boxes[i + 1:]:
            if rb.x >= ra.right:
                break
            if ra.intersects(rb):
                problems.append("%s overlaps %s" % (a, b))
    return problems
