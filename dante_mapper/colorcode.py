"""The AV industry color code for switches, and the side and boxes of each amplifier.

Each switch gets two colors, like the tape on a cable:

    its network      primary brown, secondary red (from the network the switch is on; a
                     name with PRI or SEC decides when the network is not known)
    its place        an amp rack on stage left or right: the side's color (blue, red); a
                     switch in a zone or compass direction (in the round): the zone's color;
                     any other: the first switch of a network along the signal path is its
                     color alone, and each further one adds a second color, counting back
                     through the resistor code: white, gray, violet, blue, green, yellow,
                     orange, red, black (a network's own color is skipped). Any switch's
                     second color can be set by hand.

and a side tag from its name: stage left (blue), stage right (red), or, for shows in the
round, a zone or compass direction, colored in resistor order going clockwise.

Amplifiers get a side, the colors of the cable they feed, and a label for its fanout
("BRN 1&2"). These come from a naming profile: a file your company keeps and imports in
Settings → PA View, which says how its amplifier names read (which parts are the zone, the
side, the cable and the boxes, and what color each zone adds). The app ships with no profile
and knows no company's convention; without one, amplifiers' colors and labels are set by
hand. Every color can be changed in Settings → PA View; these are the defaults.
"""

import re

# The resistor color code, 0 to 9, with the color drawn for each.
RESISTOR = ("black", "brown", "red", "orange", "yellow", "green", "blue", "violet", "gray",
            "white")
PALETTE = {"black": "#1c1c1c", "brown": "#7a4a26", "red": "#d23b33", "orange": "#f08a24",
           "yellow": "#f2c623", "green": "#2f9e44", "blue": "#2c6fd6", "violet": "#8a3fd1",
           "gray": "#9a9a9a", "white": "#f2f2f2", "pink": "#e8609e"}

# The short names written on cable labels.
ABBREVIATIONS = {"black": "BLK", "brown": "BRN", "red": "RED", "orange": "ORG", "yellow": "YEL",
                 "green": "GRN", "blue": "BLU", "violet": "VIO", "gray": "GRY", "white": "WHT",
                 "pink": "PNK"}

# Compass points, clockwise from north (each takes the next zone color).
COMPASS = ("N", "NE", "E", "SE", "S", "SW", "W", "NW")
COMPASS_WORDS = {"NORTH": "N", "NORTHEAST": "NE", "EAST": "E", "SOUTHEAST": "SE",
                 "SOUTH": "S", "SOUTHWEST": "SW", "WEST": "W", "NORTHWEST": "NW"}

DEFAULTS = {
    "enabled": True,
    "style": "tape",  # "tape" (the app's header with a cable-tape marker) or "split"
    "palette": dict(PALETTE),
    "primary": "brown",
    "secondary": "red",
    # The second colors, in order along the signal path: the resistor code backwards.
    "sequence": ["white", "gray", "violet", "blue", "green", "yellow", "orange", "red",
                 "black"],
    "stage_left": "blue",
    "stage_right": "red",
    # Zones and compass points, clockwise from zone 1 / north: the resistor code from 1.
    "zones": ["brown", "red", "orange", "yellow", "green", "blue", "violet", "gray"],
    # True: the switch zones take the amp zones' secondary colors (the naming convention's
    # zone_colors), in order: the first amp zone's color for Z1, and so on.
    "zones_from_amps": False,
    # True: a switch whose amplifiers (read with the naming profile) are all in one zone
    # takes that zone's color as its second color.
    "stripe_from_amps": False,
    # Spare and hot-spare amplifiers (a naming profile says which names are spares).
    "spare": "pink",
    # "L" and "R" in a name are the audience's left and right (as in "Main L"): L is
    # stage right. "stage": L is stage left.
    "left_right": "audience",
    # Second colors set by hand, by switch name: {"DELAY-RACK-PRI": "green"} ("" for none).
    "switch_colors": {},
    # PA View: the stripe of an amplifier with no cable colors; a "Boxes not set"
    # place for its label; and, with both networks shown, each device listed under its
    # secondary switch too (grayed there, as missing, when it is not on that network).
    "no_tape": "gray",
    "placeholder": True,
    "secondary_rows": True,
}

_WORD = r"(?:^|[^A-Z0-9])%s(?:[^A-Z0-9]|$)"


def _has(name, *words):
    """True if `name` (upper case) contains one of `words` as a whole word."""
    return any(re.search(_WORD % re.escape(w), name) for w in words)


def side_of(name, rules=DEFAULTS):
    """A switch's or amplifier's side from its name: ("SL" or "SR", color name), ("Z2" or
    "NE", color name) in the round, or None."""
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
    words = re.split(r"[-. /]+", up.strip())
    for point in COMPASS:
        if point != "SW" and point in words:
            return point, zones[COMPASS.index(point) % len(zones)]
    # Left or right ("MAIN-L-HANG"): the audience's, unless Settings says the stage's.
    # (L or R alone, or with a number after it: MAIN-L1, MAIN.R.2)
    sides = {re.sub(r"\d+$", "", w) for w in words}
    left = "L" in sides or "LEFT" in words
    if left or "R" in sides or "RIGHT" in words:
        stage_left = left != (rules.get("left_right", "audience") == "audience")
        return ("SL", rules["stage_left"]) if stage_left else ("SR", rules["stage_right"])
    return None


def name_examples(name, profile):
    """For an amplifier name that follows none of the profile's name formats: example names
    of the formats for the same zone code (its first part, "LOW" in LOW-R1), taken from their
    descriptions ("… MAIN.L.2 → BRN"); else every format's example."""
    if not profile:
        return []
    code = re.split(r"[-._ ]", (name or "").strip().upper())[0]
    examples, same = [], []
    for _, shape in profile["shapes"]:
        for example in re.findall(r"([A-Z][A-Z0-9]*(?:[-.][A-Z0-9&]+)+)\s*→",
                                  shape.get("about") or ""):
            examples.append(example)
            if code and re.search(r"(?<![A-Z])%s(?![A-Z])" % re.escape(code),
                                  shape.get("pattern") or ""):
                same.append(example)
    return list(dict.fromkeys(same or examples))


def amp_label(name, profile, rules=DEFAULTS):
    """What an amplifier's name says it feeds, read with a naming profile (load_profile):
    {"label", "tape", "spare", "spare_color", "zone", "zone_color", "side", "side_color"}, or
    None without a profile or when the name does not follow it. The profile's name shapes name
    the parts (zone, side, cable, boxes); a shape's label template puts them together, with
    {tape} for the cable's colors as written on a label ("BRN", "BRN/WHT"). The cable's colors
    ("tape", a list of color names) are the cable number in the resistor code (1 brown, 2 red,
    ...) followed by the zone's own color from the profile's zone_colors, unless the shape lists
    them itself; a shape with "tape_from": "boxes" takes the first color from the box pair
    instead (1&2 brown, 3&4 red, ...); a spare's are the spare color (pink)."""
    if not profile:
        return None
    up = (name or "").strip().upper()
    # The first of the profile's name shapes that fits.
    found = next(((m, shape) for regex, shape in profile["shapes"]
                  for m in [regex.match(up)] if m), None)
    if found is None:
        return None
    match, shape = found
    parts = {k: v or "" for k, v in match.groupdict().items()}
    if parts.get("boxes"):
        parts["boxes"] = parts["boxes"].replace("-", profile.get("join", "&"))
    zone = parts.get("zone", "")
    if shape["spare"]:
        tape = [rules.get("spare", "pink")]
    elif shape["tape"] is not None:  # listed by the shape ([]: none)
        tape = list(shape["tape"])
    elif shape["tape_from"] == "boxes" and re.match(r"\d+", parts.get("boxes", "")):
        # The box pair's own color (1&2 brown, 3&4 red, ...), then the zone's.
        tape = [RESISTOR[(int(re.match(r"\d+", parts["boxes"]).group()) + 1) // 2 % 10]]
        second = profile.get("zone_colors", {}).get(zone)
        if second:
            tape.append(second)
    elif parts.get("cable", "").isdigit():
        tape = [RESISTOR[int(parts["cable"]) % 10]]
        second = profile.get("zone_colors", {}).get(zone)
        if second:
            tape.append(second)
    else:
        tape = []
    parts["tape"] = "/".join(ABBREVIATIONS.get(c, c.upper()) for c in tape)
    try:
        label = shape["label"].format(**dict(
            dict.fromkeys(("zone", "side", "cable", "boxes"), ""), **parts)).strip()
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
        # The profile's own reading of L and R, else Settings' (the audience's, by default).
        audience = profile.get("left_right") or rules.get("left_right", "audience")
        tag = "SR" if left == (audience == "audience") else "SL"
    return {"label": " ".join(label.split()), "tape": tape, "spare": shape["spare"],
            "spare_color": rules.get("spare", "pink") if shape["spare"] else None,
            "zone": profile.get("zones", {}).get(zone, zone or None),
            "zone_color": profile.get("zone_colors", {}).get(zone),
            "zone_code": zone or None,
            "side": tag,
            "side_color": None if tag is None else
            rules["stage_right"] if tag == "SR" else rules["stage_left"]}


def load_profile(data):
    """A naming profile from its file's contents (JSON): {"name", "shapes" (a list of the
    name shapes the convention uses, first match wins: each {"pattern": a regular expression
    with named parts, any of zone / side / cable / boxes, "label": a template such as "{tape}
    {boxes}", "tape": the cable's colors when the cable number does not give them, "tape_from":
    "boxes" for a first color from the box pair (1&2 brown, 3&4 red, ...) in place of the cable
    number, "spare": true for a spare's name}), "zones" ({code: name}), "zone_colors" ({code:
    the color the zone adds to its cables}), "left" and "right" (the side codes), "join" (put
    between box numbers)}. A single "pattern" and "label" may stand for a one-shape list. Raises
    ValueError if it is not a profile."""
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
                              {"label": shape.get("label", "{zone}-{side}{cable} {boxes}"),
                               "tape": None if shape.get("tape") is None else
                               [canonical(str(c)) for c in shape["tape"]],
                               "spare": bool(shape.get("spare")),
                               "tape_from": shape.get("tape_from") or "cable",
                               "pattern": shape["pattern"], "about": shape.get("about") or ""})
                             for shape in shapes]
        for key in ("left", "right"):
            profile[key] = tuple(profile.get(key) or (("L",) if key == "left" else ("R",)))
        for key in ("zones", "zone_colors"):
            if not isinstance(profile.get(key, {}), dict):
                raise ValueError("%s must be given for each zone code" % key)
        profile["zone_colors"] = canonical(profile.get("zone_colors") or {})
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


def amp_zone_stripes(model, profile):
    """{switch id: color}: the zone color of the amplifiers on each switch, where every
    amplifier on it the naming profile reads is in one zone with a color."""
    if not profile:
        return {}
    colors = {}
    for d in model.get("devices", []):
        read = amp_label(d.get("original_name") or d.get("name"), profile)
        if not read or read["spare"]:
            continue
        color = read["zone_color"]
        for a in d.get("attachments") or []:
            if a.get("switch"):
                colors.setdefault(a["switch"], set()).add(color)
    return {i: c.pop() for i, c in colors.items() if len(c) == 1 and None not in c}


def zone_rank(code):
    """A zone's place out from the center of the stage: single-letter zones (A, B, C, ...) in
    order, then the others in name order."""
    return (len(code) != 1, code)


def amp_places(model, profile, rules=DEFAULTS):
    """{switch id: {"side": "SL" / "SR" / None, "zone": zone code or None}}: where each switch
    is, from the amplifiers on it, read with the naming profile: the side and zone they all
    share (None where they differ). Only switches with such amplifiers are listed."""
    if not profile:
        return {}
    found = {}
    for d in model.get("devices", []):
        read = amp_label(d.get("original_name") or d.get("name"), profile, rules)
        if not read or read["spare"]:
            continue
        for a in d.get("attachments") or []:
            if a.get("switch"):
                found.setdefault(a["switch"], []).append(read)
    out = {}
    for switch_id, reads in found.items():
        sides = {r["side"] for r in reads}
        zones = {r["zone_code"] for r in reads}
        out[switch_id] = {"side": sides.pop() if len(sides) == 1 else None,
                          "zone": zones.pop() if len(zones) == 1 else None}
    return out


def _is_amp(device):
    """Whether a device is an amplifier."""
    return device.get("kind") == "amplifier" or device.get("unica") is not None or \
        bool(device.get("lacoustics"))


def amp_sides(model, profile=None, rules=DEFAULTS):
    """{switch id: "SL" / "SR"}: the side all the amplifiers on a switch share, read with the
    naming profile, else from each amplifier's name. Switches with amplifiers on both sides,
    or none, are left out."""
    places = amp_places(model, profile, rules)
    found = {}
    for d in model.get("devices", []):
        if not d.get("attachments"):
            continue
        read = amp_label(d.get("original_name") or d.get("name"), profile, rules) \
            if profile else None
        if not (read if profile else _is_amp(d)):
            continue
        # (the profile's reading of its side, else the name's)
        side = read["side"] if read and read["side"] else \
            (side_of(d.get("original_name") or d.get("name"), rules) or (None,))[0]
        for a in d["attachments"]:
            if a.get("switch"):
                found.setdefault(a["switch"], set()).add(side)
    out = {}
    for switch_id, sides in found.items():
        side = (places.get(switch_id) or {}).get("side")
        if side is None and len(sides) == 1:
            side = next(iter(sides))
        if side in ("SL", "SR"):
            out[switch_id] = side
    return out


def assign(model, rules=DEFAULTS, profile=None):
    """Every switch's colors: {switch id: {"base", "stripe" (or None), "side", "side_color",
    "text" ("Brown / Blue")}}. The second color ("stripe"): one set by hand (the rules'
    switch_colors, by name); else, with stripe_from_amps and a naming profile, the zone
    color of the amplifiers on it, when they are all in one zone; else an amp rack's side
    color, or a switch's zone color in the
    round; else the next color along the signal path. The path starts at the switch named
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
    from_amps = amp_zone_stripes(model, profile) if rules.get("stripe_from_amps") else {}
    amp_side = amp_sides(model, profile, rules)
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
            first = next((s for s in rest if is_foh(s.get("name"))), None) or \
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
        by_hand = {k.upper(): v for k, v in (rules.get("switch_colors") or {}).items()}
        counted = 0  # the switches given a second color along the path so far
        for i, switch_id in enumerate(order):
            name = switches[switch_id].get("name") or ""
            side = side_of(name, rules)
            if not side and switch_id in amp_side:  # no side in the name: the amps' side
                tag = amp_side[switch_id]
                side = tag, rules["stage_left" if tag == "SL" else "stage_right"]
            if name.upper() in by_hand:
                stripe = by_hand[name.upper()] or None
            elif switch_id in from_amps:
                stripe = from_amps[switch_id]
            elif side and side[0] in ("SL", "SR") and is_rack(name):
                stripe = side[1]  # the amp racks at the ends of the cross-stage
            elif side and side[0] not in ("SL", "SR"):
                stripe = side[1]  # a zone in the round
            elif i and seconds:
                stripe = seconds[counted % len(seconds)]
                counted += 1
            else:
                stripe = None
            out[switch_id] = {
                "base": base, "stripe": stripe,
                "side": side[0] if side else None, "side_color": side[1] if side else None,
                "text": " / ".join(c.capitalize() for c in (base, stripe) if c)}
    return out


def is_rack(name):
    """Whether a switch's name says it is in an amp rack."""
    return _has((name or "").upper(), "AMP", "AMPS", "RACK")


def is_foh(name):
    """Whether a switch's name says it is at FOH or in the drive rack."""
    return _has((name or "").upper(), "FOH", "DRIVE", "DRV")


# Color names saved by earlier versions, and their current names.
OLD_NAMES = {"grey": "gray"}


def canonical(value):
    """A color name (or a list or dict of them) with old names replaced ("grey" → "gray")."""
    if isinstance(value, str):
        return OLD_NAMES.get(value, value)
    if isinstance(value, list):
        return [canonical(v) for v in value]
    if isinstance(value, dict):
        return {OLD_NAMES.get(k, k): canonical(v) for k, v in value.items()}
    return value


def hex_of(name, rules=DEFAULTS):
    """The color drawn for a color name (the palette in Settings → PA View)."""
    name = canonical(name)
    return (rules.get("palette") or PALETTE).get(name) or PALETTE.get(name) or "#888888"


def amp_zone_colors(rules, profile):
    """The rules with the switch zones' colors taken from the amp zones (a naming profile's
    zone_colors, in its zones' order) when rules["zones_from_amps"] is set; unchanged
    otherwise. Switch zones beyond the amp zones keep their own colors."""
    if not rules.get("zones_from_amps") or not profile:
        return rules
    colors = [c for c in (profile.get("zone_colors", {}).get(code)
                          for code in profile.get("zones", {})) if c]
    rules = dict(rules)
    rules["zones"] = (colors + list(rules["zones"])[len(colors):])[:len(rules["zones"])]
    return rules


def merged(saved, base=None):
    """The rules: the defaults, with `base` (a company profile's color code) over them, then
    whatever Settings has saved."""
    rules = {k: (dict(v) if isinstance(v, dict) else list(v) if isinstance(v, list) else v)
             for k, v in DEFAULTS.items()}
    for layer in (base, saved):
        for key, value in canonical(layer or {}).items():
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
