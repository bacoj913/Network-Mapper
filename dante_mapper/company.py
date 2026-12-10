"""Company profiles: one file, usually locked with a vendor key (profilelock.py), that carries a
company's settings for the whole application.

    naming      the naming convention for amplifiers (see docs/naming-profiles.md)
    switches    the SNMP read and write communities, the SNMPv3 user, switches to read, and
                logins for the switches' command line (cli_logins: SSH / Telnet)
    logins      logins for particular devices (Powersoft amplifiers, SNMPv2c and SNMPv3
                switches), as in Settings → Device Logins
    powersoft   the default Powersoft amplifier login
    vlans       labels for VLAN numbers ({"4000": "Management"}), under the user's own
    color_code  the company's PA View settings (as exported from Settings → PA View)

A company profile fills in what the user has not set: the user's own settings and logins come
first. Its passwords are never shown in Settings, written to maps or exports, or logged.

A plain naming profile (a file with only "shapes") is a company profile with naming only.
The format is documented in docs/company-profiles.md; the Manager is profilemanager.py.
"""

import ipaddress
import json
import re

from . import colorcode

FORMAT = 1
LOGIN_KINDS = ("powersoft", "snmp", "snmpv3", "ccm", "artist", "glensound",
               "lacoustics", "standard")
SNMP_V3_KEYS = ("user", "auth", "auth_password", "priv", "priv_password")


def parse(text):
    """A company profile's JSON (unlocked) as a dict in the current format. A plain naming
    profile becomes {"naming": it}. Raises ValueError if it is neither."""
    try:
        data = json.loads(text) if isinstance(text, (str, bytes)) else dict(text)
    except (ValueError, TypeError):
        raise ValueError("Not a company profile: not JSON") from None
    if not isinstance(data, dict):
        raise ValueError("Not a company profile: not a JSON object")
    if "company_profile" not in data:
        if "shapes" in data or "pattern" in data:
            return {"company_profile": FORMAT, "name": data.get("name") or "", "naming": data}
        raise ValueError("Not a company profile or naming profile")
    return data


def load(text):
    """A company profile, checked and ready to use: {"name", "naming" (colorcode.load_profile,
    or None), "switches", "logins", "powersoft", "ccm", "color_code", "standard_logins" (the
    standard device logins, standards.device_logins.logins), "subnets" (subnets())}. Raises
    ValueError with the first problem found."""
    data = parse(text)
    problems = check(data)
    if problems:
        raise ValueError("Company profile: %s" % problems[0])
    naming = data.get("naming")
    switches = dict(data.get("switches") or {})
    standard = ((data.get("standards") or {}).get("device_logins") or {}).get("logins")
    standard = [{"user": str(x["user"]), "password": str(x.get("password") or "")}
                for x in (standard if isinstance(standard, list) else [])
                if isinstance(x, dict) and x.get("user")]
    use = ((data.get("standards") or {}).get("device_logins") or {}).get("use")
    return {"standard_logins": standard,
            # (the kinds of device they are for; none chosen: switches only, as before the
            # choice existed, so that a company's logins never go to more kinds unasked)
            "standard_for": [str(x) for x in use] if isinstance(use, list) else ["switch"],
            "name": data.get("name") or (naming or {}).get("name") or "",
            "naming": colorcode.load_profile(naming) if naming else None,
            "switches": switches,
            "logins": [dict(x) for x in data.get("logins") or []],
            "powersoft": dict(data.get("powersoft") or {}),
            "ccm": dict(data.get("ccm") or {}),
            "vlans": {vid: v["label"] for vid, v in vlan_info(data).items() if v.get("label")},
            "vlan_info": vlan_info(data),
            "subnets": subnets(data),
            "color_code": colorcode.canonical(dict(data.get("color_code") or {}))}


def vlan_entry(value):
    """A VLAN's entry, a label or {"label", "color", "usage"}, as that object."""
    if isinstance(value, dict):
        return {k: str(value[k]) for k in ("label", "color", "usage") if value.get(k)}
    return {"label": str(value)} if value else {}


def vlan_info(data):
    """{VLAN number as text: {"label", "color", "usage"}}: the profile's "vlans" (labels or
    objects), with any colors and usage notes from its standards' VLAN list."""
    out = {}
    for v in (data.get("standards") or {}).get("vlans") or []:
        if isinstance(v, dict) and str(v.get("vlan", "")).isdigit():
            out[str(int(v["vlan"]))] = vlan_entry(v)
    for vid, value in (data.get("vlans") or {}).items():
        out.setdefault(str(vid), {}).update(vlan_entry(value))
    return {k: v for k, v in out.items() if v}


def address_range(text):
    """"192.0.2.10 - 192.0.2.40" (or with an en dash, or one address) → (first, last) as
    ipaddress.IPv4Address. Raises ValueError."""
    parts = [p.strip() for p in re.split(r"\s*[-–]\s*", str(text or "").strip()) if p.strip()]
    if not 1 <= len(parts) <= 2:
        raise ValueError("%s is not an address range" % text)
    first = ipaddress.IPv4Address(parts[0])
    last = ipaddress.IPv4Address(parts[-1])
    if last < first:
        raise ValueError("%s ends before it starts" % text)
    return first, last


def _ranges(value):
    """A range or a list of ranges, as a list (none: [])."""
    if not value:
        return []
    return [value] if isinstance(value, str) else list(value)


def subnets(data):
    """The profile's "subnets": [{"name", "subnet" (IPv4Network), "gateway", "vlans" [int],
    "types" [Trunk Mode row types], "computer" [(first, last)]: the ranges for this computer's
    own static addresses, in order, "reserved" [(first, last)]: never chosen}]. Entries that
    cannot be read are left out (check() names them)."""
    out = []
    for entry in data.get("subnets") or [] if isinstance(data.get("subnets"), list) else []:
        if not isinstance(entry, dict):
            continue
        try:
            net = ipaddress.IPv4Network(str(entry.get("subnet")), strict=False)
            computer = [address_range(r) for r in _ranges(entry.get("computer"))]
            reserved = [address_range(r) for r in entry.get("reserved") or []]
        except (ValueError, TypeError):
            continue
        out.append({"name": str(entry.get("name") or net), "subnet": net,
                    "gateway": str(entry.get("gateway") or ""),
                    "vlans": [int(v) for v in entry.get("vlans") or [] if str(v).isdigit()],
                    "types": [str(t) for t in entry.get("types") or []],
                    "computer": computer, "reserved": reserved})
    return out


def check(data):
    """The problems in a company profile (its parsed JSON), as sentences; [] if none."""
    problems = []
    if not isinstance(data.get("name", ""), str):
        problems.append("name must be text")
    naming = data.get("naming")
    if naming:
        try:
            colorcode.load_profile(naming)
        except ValueError as err:
            problems.append(str(err))
    switches = data.get("switches") or {}
    if not isinstance(switches, dict):
        problems.append("switches must be an object")
        switches = {}
    v3 = switches.get("snmp_v3") or {}
    if not isinstance(v3, dict):
        problems.append("switches.snmp_v3 must be an object")
    else:
        from . import usm
        if v3.get("auth") not in (None, "") and v3["auth"] not in usm.AUTH:
            problems.append("SNMPv3 authentication must be one of %s" % ", ".join(usm.AUTH))
        if v3.get("priv") not in (None, "") and v3["priv"] not in usm.PRIV:
            problems.append("SNMPv3 privacy must be one of %s" % ", ".join(usm.PRIV))
    if not isinstance(switches.get("switches", []), list):
        problems.append("switches.switches must be a list of addresses")
    cli = switches.get("cli_logins") or []
    if not isinstance(cli, list) or not all(isinstance(x, dict) and (x.get("user") or "").strip()
                                            for x in cli):
        problems.append("switches.cli_logins must be a list of logins with a user")
    logins = data.get("logins") or []
    if not isinstance(logins, list):
        problems.append("logins must be a list")
        logins = []
    for i, login in enumerate(logins, 1):
        if not isinstance(login, dict) or not (login.get("device") or "").strip():
            problems.append("login %d has no device" % i)
        elif login.get("kind") not in LOGIN_KINDS:
            problems.append("login %d (%s): kind must be one of %s" % (
                i, login["device"], ", ".join(LOGIN_KINDS)))
    vlans = data.get("vlans") or {}
    if not isinstance(vlans, dict) or not all(str(k).isdigit() and 1 <= int(k) <= 4094
                                              for k in vlans):
        problems.append("vlans must be VLAN numbers (1-4094) with labels")
    if not isinstance(data.get("color_code") or {}, dict):
        problems.append("color_code must be an object")
    entries = data.get("subnets") or []
    if not isinstance(entries, list):
        problems.append("subnets must be a list")
        entries = []
    for i, entry in enumerate(entries, 1):
        if not isinstance(entry, dict):
            problems.append("subnet %d must be an object" % i)
            continue
        name = "subnet %d (%s)" % (i, entry.get("name") or entry.get("subnet") or "?")
        try:
            net = ipaddress.IPv4Network(str(entry.get("subnet")), strict=False)
        except ValueError:
            problems.append("%s: %s is not a subnet" % (name, entry.get("subnet")))
            continue
        ranges = [("computer", r) for r in _ranges(entry.get("computer"))] + [
            ("reserved", r) for r in entry.get("reserved") or []]
        for key, text in ranges:
            try:
                first, last = address_range(text)
            except ValueError as err:
                problems.append("%s: %s" % (name, err))
                continue
            if first not in net or last not in net:
                problems.append("%s: %s range %s is outside %s" % (name, key, text, net))
        if not all(str(v).isdigit() and 1 <= int(v) <= 4094 for v in entry.get("vlans") or []):
            problems.append("%s: vlans must be VLAN numbers (1-4094)" % name)
    return problems


def apply_options(options, profile):
    """The scan options with the company profile's values where the user has none: the read
    and write communities (when left at public / private), the SNMPv3 user (when none is
    set), the default Powersoft login (when left at the default), the additional switches,
    the per-device logins after the user's own, and the switch command-line logins (after
    the user's switch login): switches.cli_logins, then the standard device logins
    (standards.device_logins.logins)."""
    if not profile:
        return dict(options)
    out = dict(options)
    sw = profile.get("switches") or {}
    if sw.get("read_community") and out.get("read_community", "public") in ("", "public"):
        out["read_community"] = sw["read_community"]
    if sw.get("write_community") and out.get("write_community", "private") in ("", "private"):
        out["write_community"] = sw["write_community"]
    v3 = sw.get("snmp_v3") or {}
    if v3.get("user") and not (out.get("snmp_v3") or {}).get("user"):
        out["snmp_v3"] = {k: v3.get(k) for k in SNMP_V3_KEYS if k in v3}
    out["switches"] = list(dict.fromkeys(list(out.get("switches") or []) +
                                         list(sw.get("switches") or [])))
    ps = profile.get("powersoft") or {}
    if ps.get("user") and (out.get("unica_user"), out.get("unica_password")) in (
            ("powersoft", "powersoft"), ("", ""), (None, None)):
        out["unica_user"], out["unica_password"] = ps["user"], ps.get("password") or ""
    cc = profile.get("ccm") or {}  # the CCM login for every station (yours comes first)
    if cc.get("user") and not out.get("ccm_user"):
        out["ccm_user"], out["ccm_password"] = cc["user"], cc.get("password") or ""
    # The standard logins, for the kinds of device ticked (logins.standard_for).
    out["standard_logins"] = [{"user": x["user"], "password": x.get("password") or ""}
                              for x in profile.get("standard_logins") or [] if x.get("user")]
    out["standard_for"] = profile.get("standard_for")
    cli = list(sw.get("cli_logins") or [])
    out["switch_cli_logins"] = list({
        (x["user"], x.get("password") or ""): {"user": x["user"],
                                               "password": x.get("password") or ""}
        for x in cli if x.get("user")}.values())
    own = list(out.get("logins") or [])
    out["logins"] = own + [dict(x) for x in profile.get("logins") or []]
    return out


def summary(profile):
    """What a company profile carries, in a line ("naming, 3 switch logins, SNMPv3, PA View");
    no names or passwords."""
    if not profile:
        return ""
    parts = []
    if profile.get("naming"):
        parts.append("amp names")
    sw = profile.get("switches") or {}
    if (sw.get("snmp_v3") or {}).get("user"):
        parts.append("SNMPv3")
    if sw.get("read_community") or sw.get("write_community"):
        parts.append("SNMP communities")
    if sw.get("switches"):
        parts.append("%d switch%s" % (len(sw["switches"]),
                                      "" if len(sw["switches"]) == 1 else "es"))
    if sw.get("cli_logins"):
        parts.append("switch login%s" % ("" if len(sw["cli_logins"]) == 1 else "s"))
    count = len(profile.get("logins") or [])
    if count:
        parts.append("%d device login%s" % (count, "" if count == 1 else "s"))
    if (profile.get("powersoft") or {}).get("user"):
        parts.append("Powersoft login")
    if (profile.get("ccm") or {}).get("user"):
        parts.append("Clear-Com CCM login")
    if profile.get("standard_logins"):
        count = len(profile["standard_logins"])
        parts.append("standard login%s" % ("" if count == 1 else "s"))
    if profile.get("vlans"):
        parts.append("VLAN labels")
    if profile.get("color_code"):
        parts.append("PA View")
    return ", ".join(parts) or "empty"


def template():
    """A new, empty company profile (the Manager starts from it)."""
    return {"company_profile": FORMAT, "name": "",
            "naming": None,
            "switches": {"read_community": "", "write_community": "",
                         "snmp_v3": {"user": "", "auth": "SHA", "auth_password": "",
                                     "priv": "AES-128", "priv_password": ""},
                         "switches": [], "cli_logins": []},
            "logins": [],
            "powersoft": {"user": "", "password": ""},
            "ccm": {"user": "", "password": ""},
            "vlans": {},
            "color_code": {}}


def clean(data):
    """A profile for saving: empty values left out."""
    def prune(value):
        if isinstance(value, dict):
            value = {k: prune(v) for k, v in value.items()}
            return {k: v for k, v in value.items() if v not in ("", None, [], {})}
        if isinstance(value, list):
            return [prune(v) for v in value]
        return value
    out = prune(dict(data))
    out["company_profile"] = FORMAT
    out.setdefault("name", "")
    v3 = (out.get("switches") or {}).get("snmp_v3")
    if v3 and not v3.get("user"):
        del out["switches"]["snmp_v3"]
        if not out["switches"]:
            del out["switches"]
    return out
