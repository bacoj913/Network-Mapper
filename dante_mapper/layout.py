"""The placement of everything on the network map: pure geometry without drawing, so that it
can be tested.

Each switch is a node: a header (name, address) with its devices listed under it, one compact
row each (name, port, status). Switches are placed under the switch they connect to, as a tree:

                  [SW-CORE      ]--+     the link leaves the side of the switch
                  | FOH-CONSOLE  1|  |
                  | RECORDER     5|  |
                                     |
          +------------+-------------+       a rail over the switches under it
          | 45 ↔ 24    | 46 ↔ 24             each link labelled with its ports and speed
        [SW-STAGE-L ]  [SW-STAGE-R ]         and going into the top of the switch
        | AMP-1      3|| AMP-5      3|

Each switch is centred over the switches under it, so the root of the tree is at the top
centre. All lines run at right angles in the gaps between nodes, so none crosses a node or a
label. A switch with many switches under it arranges them in rows (CHILD_COLS per row), joined
by a lane on the left, which the link reaches from the switch's left side. Devices on no known
switch are placed under a "Network" node in the same way, and switches with no known link to
the others start new trees, also in rows.

build() tries a range of row widths and keeps the layout whose shape best fits the window;
check() lists any drawing problems (overlaps, lines through nodes) for the tests.
"""

import re
import math

NODE_W = 230  # a switch card's width (Settings → Map → Card width: Wide sets 290)
CARD_WIDTHS = {"standard": 230, "wide": 290}
# Sizes, in map units (pixels at 100% zoom).
HEAD_H = 42  # a switch card's header height (name and address)
ROW_H = 24  # the height of one device row
LIST_PAD = 4  # padding under the last row
H_GAP = 34  # the gap between neighbouring subtrees
V_GAP = 76  # the gap from the bottom of a node to the nodes under it
LANE = 26  # the lane left of a block of child rows, for the line joining them
DROP_X = 20  # a link enters the top of a switch this far in from its left edge
SIDE = 16  # the distance a link runs out of the side of a switch before turning down
CHILD_COLS = 24  # the maximum number of switches side by side under one switch
ROOT_COLS = 24  # the maximum number of separate trees side by side
TARGET_ASPECT = 1.5  # the target width : height, unless the window's shape is given
ROOT_GAP_Y = 110  # the gap between rows of separate trees

# Hidden by Audio Devices Only: devices that are neither audio devices nor network equipment
# (routers, access points and switches, of kind "network", remain visible).
HIDDEN_KINDS = ("other", "group", "self")


def set_card_width(name, fit=None):
    """Settings → Map → Card width: "standard", "wide" (names shortened to fit, if necessary),
    or "fit": as wide as the widest row requires (`fit`, calculated by the map), the same for
    every card. The next build() uses this width."""
    global NODE_W
    if name == "fit" and fit:
        NODE_W = max(CARD_WIDTHS["standard"], min(int(fit), 520))
    else:
        NODE_W = CARD_WIDTHS.get(name, CARD_WIDTHS["standard"])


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
        self.lines = []  # {"kind": "link"|"rail", "points": [...], ...}
        self.labels = []  # {"text", "x", "y" (baseline), "max_width", ...}
        self.bounds = Rect(0, 0, 0, 0)
        self.base_lines = []  # the lines as first laid out, before switches were moved
        self.moved = {}  # the moves applied: {hub id: (dx, dy)}


def natural_key(text):
    """Sorts text with numbers in number order: 192.168.0.9 before 192.168.0.10 before
    192.168.0.101, Gi1/0/2 before Gi1/0/10, AMP-2 before AMP-10."""
    return re.sub(r"\d+", lambda m: m.group().zfill(12), str(text or "").lower())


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


def _is_router(hub):
    """A router that is a node of its own: the top of its tree, whatever else is shown."""
    return hub.gear is not None and (hub.data.get("role") or "").lower() == "router"


def build(model, show_other=True, aspect=TARGET_ASPECT, moved=None):
    """Lay out a map model (topology.build output), in a shape near `aspect` (width : height:
    the window's, so the map fills it). `moved`: {hub id: (dx, dy)}, switches dragged on the
    map (see apply_moves)."""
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
        first = gear_on_port.get((a["switch"], str(a["if"]))) if a else None
        if first:  # further equipment on that port: behind the first
            links.append({"a": {"switch": first.id, "if": None, "port": None},
                          "b": {"switch": hub.id, "if": None, "port": None},
                          "speed": None, "source": "gear"})
        elif a:
            links.append({"a": {"switch": a["switch"], "if": a["if"], "port": a.get("port")},
                          "b": {"switch": hub.id, "if": None, "port": None},
                          "speed": a.get("speed"), "source": "gear"})
            gear_on_port[(a["switch"], str(a["if"]))] = hub
    router = next((g for g in gear if g.data["role"] == "Router" and not g.attached), None)
    if router:
        for g in gear:
            if g is not router and not g.attached:
                links.append({"a": {"switch": router.id, "if": None, "port": None},
                              "b": {"switch": g.id, "if": None, "port": None},
                              "speed": None, "source": "gear"})
    switches = switches + gear
    cloud = Hub({"id": "__net", "name": "Network" if not model["switches"] else
                 "Not on a managed switch", "ip": "", "ports": {}}, cloud=True)
    for d in devices:
        if d["kind"] == "network":
            continue
        # Placed manually (under an unmanaged switch or access point): keep it there.
        chosen = by_id.get(d.get("placed_under"))
        if chosen is not None and chosen.gear is not None:
            chosen.devices.append((d, None))
            continue
        a = next((a for a in d["attachments"] if a["switch"] in by_id), None)
        behind = gear_on_port.get((a["switch"], str(a["if"]))) if a else None
        if behind:
            behind.devices.append((d, None))
        elif a:
            by_id[a["switch"]].devices.append((d, str(a["if"])))
        elif by_id.get(d.get("behind")) is not None and by_id[d["behind"]].gear is not None:
            # Port unknown, but known to be behind a network device (an AVB switch on its
            # clock's path, the switch this computer receives over LLDP): place it there.
            by_id[d["behind"]].devices.append((d, None))
        else:  # port unknown: under the root of the tree (the router), else the Network node
            (router or cloud).devices.append((d, None))
    for hub in switches + [cloud]:
        hub.devices.sort(key=lambda dp: (_port_sort(dp[1]) if dp[1] else 10 ** 9,
                                         natural_key(dp[0]["name"])))

    # The tree: each group of connected switches is rooted at its most central switch (usually
    # the core), so that the tree is as shallow as possible. Neighbours are in port order.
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
    roots, seen = [], set()
    for hub in sorted(switches, key=lambda h: natural_key(h.data["name"])):
        if hub.id in seen:
            continue
        group = distances(hub.id)
        seen.update(group)
        # The centre is the hub with the smallest eccentricity (fewest hops to the farthest
        # hub), then the most links. After that the clock leader, then the router
        # (ahead of how full a hub is, so that hiding devices with Audio Devices Only does not
        # move the root).
        internet = next((i for i in group if (by_id[i].data.get("role") or "") == "Internet"),
                        None)
        center = min((i for i in group if i != internet),
                     key=lambda i: (max(d for j, d in distances(i).items() if j != internet),
                                    -len(adj[i]),
                                    i not in leader_hubs, not _is_router(by_id[i]),
                                    -len(by_id[i].devices), by_id[i].data["name"]),
                     default=internet)
        # The Internet node (View → Internet) goes at the top when its router is the root
        # anyway: a network map reads from the Internet down. A router connected to a switch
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
    if cloud.id not in placed and (cloud.devices or not switches):
        roots.append(cloud)

    def node_h(hub):
        """A switch card's height: header plus a row per device."""
        return HEAD_H + len(hub.devices) * ROW_H + (LIST_PAD if hub.devices else 0)

    def measure(hub, cols):
        """Calculate each hub's child rows and the width and height of its whole subtree
        (tree_w, tree_h), bottom up. cols: (switches per row under a switch whose children
        are all edge switches, under one whose children have switches of their own)."""
        for c in hub.children:
            measure(c, cols)
        branch = any(c.children for c in hub.children)
        hub.child_rows = _rows_of(hub.children, cols[1] if branch else cols[0])
        widths = [sum(c.tree_w for c in r) + H_GAP * (len(r) - 1) for r in hub.child_rows]
        lane = LANE if len(hub.child_rows) > 1 else 0
        hub.rows_w = max(widths) if widths else 0
        # Room beside the node for the line out of its side, when it has switches under it.
        own = NODE_W + (2 * SIDE if hub.children else 0)
        hub.tree_w = max(own, hub.rows_w + lane)
        hub.tree_h = node_h(hub) + sum(V_GAP + max(c.tree_h for c in r) for r in hub.child_rows)

    def place(hub, x0, y, out):
        """Place `hub`'s subtree with its left edge at x0 and top at y, adding its node,
        rows, lines and labels to `out`."""
        # The node is centred over the switches under it (a tree, root at the top centre). Its
        # link down leaves from the side of its header and drops into the top of each switch
        # under it: with one row of them, from the right side down to a rail over the row;
        # with several rows, from the left side to a lane down the left joining their rails.
        hub.tree_x = x0
        many = len(hub.child_rows) > 1
        lane = LANE if many else 0
        rows_x = x0 + lane + (hub.tree_w - lane - hub.rows_w) / 2
        if hub.children:
            # Centred over its rows, but kept clear of the lane (or the side run) and inside
            # its own subtree.
            node_x = rows_x + hub.rows_w / 2 - NODE_W / 2
            node_x = min(max(node_x, x0 + (LANE if many else SIDE)),
                         x0 + hub.tree_w - NODE_W - SIDE)
        else:
            node_x = x0 + (hub.tree_w - NODE_W) / 2
        hub.rect = Rect(node_x, y, NODE_W, node_h(hub))
        hub.head = Rect(node_x, y, NODE_W, HEAD_H)
        out.hubs.append(hub)
        for i, (d, port) in enumerate(hub.devices):
            out.rows[d["id"]] = Rect(node_x, y + HEAD_H + i * ROW_H, NODE_W, ROW_H)
            out.row_hub[d["id"]] = hub
            out.row_port[d["id"]] = port
        if not hub.children:
            return
        top = hub.rect.bottom
        head_y = y + HEAD_H / 2
        rails = []
        for row in hub.child_rows:
            rail_y = top + V_GAP / 2
            x = rows_x
            drops = []
            for child in row:
                place(child, x, top + V_GAP, out)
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
                x += child.tree_w + H_GAP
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
    choices = [(leaf, branch) for leaf in range(1, most(False) + 1)
               for branch in range(1, most(True) + 1)]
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
    out.moved = dict(moved or {})
    if moved:
        apply_moves(out, moved)
    set_bounds(out)
    return out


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
    for label in lay.labels:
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
