"""The AV industry colour code for switches, and the side and boxes of each amplifier.

Each switch gets two colours, like the tape on a cable:

    its network      primary brown, secondary red (from the network the switch is on; a
                     name with PRI or SEC decides when the network is not known)
    its place        the first switch of a network along the signal path is its colour alone;
                     each further one adds a second colour, counting back through the
                     resistor code: white, grey, violet, blue, green, yellow, orange, red,
                     black (a network's own colour is skipped)

and a side tag from its name: stage left (blue), stage right (red), or, for shows in the
round, a zone or compass direction, coloured in resistor order going clockwise.

Amplifiers get a side and a label for the boxes they drive. Both come from a naming
profile: a file your company keeps and imports in Settings → Colour Code, which says how its
amplifier names read (which parts are the zone, the side, the cable and the boxes). The app
ships with no profile and knows no company's convention; without one, amplifiers' labels are
set by hand. Every colour can be changed in Settings → Colour Code; these are the defaults.
"""

import re

# The resistor colour code, 0 to 9, with the colour drawn for each.
RESISTOR = ("black", "brown", "red", "orange", "yellow", "green", "blue", "violet", "grey",
            "white")
PALETTE = {"black": "#1c1c1c", "brown": "#7a4a26", "red": "#d23b33", "orange": "#f08a24",
           "yellow": "#f2c623", "green": "#2f9e44", "blue": "#2c6fd6", "violet": "#8a3fd1",
           "grey": "#9a9a9a", "white": "#f2f2f2", "pink": "#e8609e"}

# Compass points, clockwise from north (each takes the next zone colour).
COMPASS = ("N", "NE", "E", "SE", "S", "SW", "W", "NW")
COMPASS_WORDS = {"NORTH": "N", "NORTHEAST": "NE", "EAST": "E", "SOUTHEAST": "SE",
                 "SOUTH": "S", "SOUTHWEST": "SW", "WEST": "W", "NORTHWEST": "NW"}

DEFAULTS = {
    "enabled": True,
    "style": "tape",  # "tape" (the app's header with a cable-tape marker) or "split"
    "palette": dict(PALETTE),
    "primary": "brown",
    "secondary": "red",
    # The second colours, in order along the signal path: the resistor code backwards.
    "sequence": ["white", "grey", "violet", "blue", "green", "yellow", "orange", "red",
                 "black"],
    "stage_left": "blue",
    "stage_right": "red",
    # Zones and compass points, clockwise from zone 1 / north: the resistor code from 1.
    "zones": ["brown", "red", "orange", "yellow", "green", "blue", "violet", "grey"],
    # Spare and hot-spare amplifiers (a naming profile says which names are spares).
    "spare": "pink",
    # "L" and "R" in a name are the audience's left and right (as in "Main L"): L is
    # stage right. "stage": L is stage left.
    "left_right": "audience",
}

_WORD = r"(?:^|[^A-Z0-9])%s(?:[^A-Z0-9]|$)"


def _has(name, *words):
    """True if `name` (upper case) contains one of `words` as a whole word."""
    return any(re.search(_WORD % re.escape(w), name) for w in words)


def side_of(name, rules=DEFAULTS):
    """A switch's or amplifier's side from its name: ("SL" or "SR", colour name), ("Z2" or
    "NE", colour name) in the round, or None."""
    up = (name or "").upper().replace("_", " ")
    if _has(up, "SL", "STAGE LEFT", "STAGE-LEFT", "STAGELEFT"):
        return "SL", rules["stage_left"]
    if _has(up, "SR", "STAGE RIGHT", "STAGE-RIGHT", "STAGERIGHT"):
        return "SR", rules["stage_right"]
    zones = rules["zones"]
    match = re.search(r"(?:^|[^A-Z0-9])(?:ZONE ?|Z)(\d{1,2})(?:[^A-Z0-9]|$)", up)
    if match and zones:
        n = int(match.group(1))
        return "Z%d" % n, zones[(n - 1) % len(zones)]
    for word, point in COMPASS_WORDS.items():
        if _has(up, word):
            return point, zones[COMPASS.index(point) % len(zones)]
    # Short compass points. "SW" is left out: it is the usual short form of "switch" (written
    # out, SOUTHWEST counts).
    words = up.replace("-", " ").split()
    for point in COMPASS:
        if point != "SW" and point in words:
            return point, zones[COMPASS.index(point) % len(zones)]
    # Left or right ("MAIN-L-HANG"): the audience's, unless Settings says the stage's.
    left = "L" in words or "LEFT" in words
    if left or "R" in words or "RIGHT" in words:
        stage_left = left != (rules.get("left_right", "audience") == "audience")
        return ("SL", rules["stage_left"]) if stage_left else ("SR", rules["stage_right"])
    return None


def amp_label(name, profile, rules=DEFAULTS):
    """What an amplifier's name says it drives, read with a naming profile (load_profile):
    {"label", "zone", "side", "side_color"}, or None without a profile or when the name does
    not follow it. The profile's pattern names its parts (zone, side, cable, boxes); its
    label template puts them together; its zones give each zone code a name; and its left
    and right say which side codes mean left and right."""
    if not profile:
        return None
    up = (name or "").strip().upper()
    # The first of the profile's name shapes that fits.
    found = next(((m, label, spare) for regex, label, spare in profile["shapes"]
                  for m in [regex.match(up)] if m), None)
    if found is None:
        return None
    match, template, spare = found
    parts = {k: v or "" for k, v in match.groupdict().items()}
    if parts.get("boxes"):
        parts["boxes"] = parts["boxes"].replace("-", profile.get("join", "&"))
    try:
        label = template.format(**dict(dict.fromkeys(("zone", "side", "cable", "boxes"), ""),
                                       **parts)).strip()
    except (KeyError, IndexError, ValueError):
        return None
    side = parts.get("side", "")
    tag = None
    if side and side in profile.get("left", ("L",)):
        left = True
    elif side and side in profile.get("right", ("R",)):
        left = False
    else:
        left = None
    if left is not None:
        audience = rules.get("left_right", "audience") == "audience"
        tag = "SR" if left == audience else "SL"  # the audience's left is stage right
    return {"label": " ".join(label.split()), "spare": spare,
            "spare_color": rules.get("spare", "pink") if spare else None,
            "zone": profile.get("zones", {}).get(parts.get("zone"), parts.get("zone") or None),
            "side": tag,
            "side_color": None if tag is None else
            rules["stage_right"] if tag == "SR" else rules["stage_left"]}


def load_profile(data):
    """A naming profile from its file's contents (JSON): {"name", "shapes" (a list of the
    name shapes the convention uses, first match wins: each {"pattern": a regular expression
    with named parts, any of zone / side / cable / boxes, "label": a template such as
    "{zone}-{side}{cable} {boxes}", "spare": true for a spare's name}), "zones" ({code:
    name}), "left" and "right" (the side codes), "join" (put between box numbers)}. A single
    "pattern" and "label" may stand for a one-shape list. Raises ValueError if it is not a
    profile."""
    import json
    try:
        profile = json.loads(data) if isinstance(data, (str, bytes)) else dict(data)
        if not isinstance(profile, dict):
            raise ValueError("not a JSON object")
        shapes = profile.get("shapes")
        if shapes is None and isinstance(profile.get("pattern"), str):
            shapes = [{"pattern": profile["pattern"],
                       "label": profile.get("label", "{zone}-{side}{cable} {boxes}")}]
        if not isinstance(shapes, list) or not shapes:
            raise ValueError("no name shapes")
        profile["shapes"] = [(re.compile(shape["pattern"]),
                              shape.get("label", "{zone}-{side}{cable} {boxes}"),
                              bool(shape.get("spare")))
                             for shape in shapes]
        for key in ("left", "right"):
            profile[key] = tuple(profile.get(key) or (("L",) if key == "left" else ("R",)))
        if not isinstance(profile.get("zones", {}), dict):
            raise ValueError("zones must name each zone code")
    except (ValueError, TypeError, KeyError, re.error) as err:
        raise ValueError("Not a naming profile: %s" % err) from None
    return profile


def family(switch, rules=DEFAULTS):
    """"primary" or "secondary": the network a switch is on, else what its name says."""
    if switch.get("network") in ("primary", "secondary"):
        return switch["network"]
    up = (switch.get("name") or "").upper()
    if _has(up, "SEC", "SECONDARY"):
        return "secondary"
    return "primary"


def assign(model, rules=DEFAULTS):
    """Every switch's colours: {switch id: {"base", "stripe" (or None), "side", "side_color",
    "text" ("Brown / White")}}. The order along the signal path starts at the switch named
    for FOH or the drive rack (else the best-connected one) and goes outward, link by link;
    switches the same number of links away go in name order."""
    switches = {s["id"]: s for s in model.get("switches", [])}
    links = {}
    for link in model.get("links", []):
        a, b = (link.get("a") or {}).get("switch"), (link.get("b") or {}).get("switch")
        if a in switches and b in switches:
            links.setdefault(a, set()).add(b)
            links.setdefault(b, set()).add(a)
    out = {}
    for fam in ("primary", "secondary"):
        members = sorted((s for s in switches.values() if family(s, rules) == fam),
                         key=lambda s: _natural(s.get("name")))
        if not members:
            continue
        base = rules[fam]
        seconds = [c for c in rules["sequence"] if c != base]
        order, seen = [], set()
        while len(seen) < len(members):  # each separate tree, from its own first switch
            rest = [s for s in members if s["id"] not in seen]
            first = next((s for s in rest if _has((s.get("name") or "").upper(),
                                                  "FOH", "DRIVE")), None) or \
                max(rest, key=lambda s: (len(links.get(s["id"], ())), -members.index(s)))
            level = [first["id"]]
            seen.add(first["id"])
            while level:
                order += level
                nxt = sorted({n for i in level for n in links.get(i, ())
                              if n not in seen and family(switches[n], rules) == fam},
                             key=lambda i: _path_order(switches[i].get("name")))
                seen.update(nxt)
                level = nxt
        for i, switch_id in enumerate(order):
            stripe = seconds[(i - 1) % len(seconds)] if i and seconds else None
            side = side_of(switches[switch_id].get("name"), rules)
            out[switch_id] = {
                "base": base, "stripe": stripe,
                "side": side[0] if side else None, "side_color": side[1] if side else None,
                "text": " / ".join(c.capitalize() for c in (base, stripe) if c)}
    return out


def hex_of(name, rules=DEFAULTS):
    """The colour drawn for a colour name (the palette in Settings → Colour Code)."""
    return (rules.get("palette") or PALETTE).get(name) or PALETTE.get(name) or "#888888"


def merged(saved):
    """The rules: the defaults, with whatever Settings has saved over them."""
    rules = {k: (dict(v) if isinstance(v, dict) else list(v) if isinstance(v, list) else v)
             for k, v in DEFAULTS.items()}
    for key, value in (saved or {}).items():
        if key in rules and type(value) is type(rules[key]):
            if isinstance(value, dict):
                rules[key].update(value)
            else:
                rules[key] = value
    return rules


def _path_order(name):
    """Among switches the same number of links along the path: racks first (the amp racks, fed
    by the drive snake and the cross-stage), then the rest (the hangs), each in name order."""
    up = (name or "").upper()
    return (0 if _has(up, "AMP", "RACK", "GROUND", "FOH", "DRIVE") else 1,
            _natural(name))


def _natural(text):
    """Name order with numbers in number order ("AMP-2" before "AMP-10")."""
    return re.sub(r"\d+", lambda m: m.group().zfill(8), (text or "").lower())
