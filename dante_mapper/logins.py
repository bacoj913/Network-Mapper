"""Device logins (Settings → Device Logins): the defaults for each kind of device that the
application logs in to, and logins for particular devices.

    powersoft   a Powersoft amplifier's API: user and password (read its power state, flash it)
    snmp        a managed switch over SNMPv2c: its read community (to read it), and its write
                community (for cable tests)
    snmpv3      a managed switch over SNMPv3: user, authentication password and privacy
                password (the protocols are those set in Settings → Switches)
    switch      a managed switch's command line (SSH or Telnet): user and password, to read
                a switch that does not answer SNMP
    ccm         a Clear-Com station's CCM page (Arcadia, FreeSpeak Edge): user and password
    artist      a Riedel Artist SNMP Agent: its address (Device) and read community (User),
                to read Artist's alarms and card counts
    lacoustics  an L-Acoustics device's HTTP API (LS10, LA7.16, LA12X, …): user and password
                (HTTP Digest); the factory logins are tried first
    glensound   a Glensound device's password (8 characters; none from the factory)
    standard    one login for everything on a device that asks for a user and password (its
                command line, its CCM page)

Standard logins (Company Profile Manager → Logins → Standard Logins) are one user and
password shared by many devices. They are used only for the kinds of device ticked under them
(STANDARD_TYPES); for those, the order is: the standard logins, the factory login, then the
logins the user entered (the device's own, then the default for its kind). Other devices: the
factory login, then the user's. The login a device accepted is tried first the next time.
"""

from . import usm

KINDS = {
    "powersoft": ("Powersoft amp", "User", "Password"),
    "snmp": ("Switch (SNMPv2c)", "Read community", "Write community"),
    "snmpv3": ("Switch (SNMPv3)", "User", "Password"),
    "switch": ("Switch (SSH / Telnet)", "User", "Password"),
    "ccm": ("Clear-Com CCM", "User", "Password"),
    "artist": ("Artist SNMP Agent", "Read community", ""),
    "glensound": ("Glensound", "", "Password"),
    "lacoustics": ("L-Acoustics", "User", "Password"),
    "standard": ("Standard Login (all devices)", "User", "Password"),
}
FACTORY_SWITCH_LOGIN = ("admin", "")  # a Netgear managed switch as it leaves the factory
FACTORY_CCM_LOGIN = ("admin", "admin")  # a Clear-Com station as it leaves the factory
FACTORY_POWERSOFT_LOGIN = ("powersoft", "powersoft")
# The kinds of device the standard logins can be used for (Company Profile Manager → Logins).
STANDARD_TYPES = (("switch", "Switches"), ("router", "Routers"),
                  ("ccm", "Clear-Com stations"), ("powersoft", "Powersoft amplifiers"),
                  ("lacoustics", "L-Acoustics devices"),
                  ("other", "Other devices that ask for a login"))
_WORKED = {}  # (kind, ip) -> (user, password): the login the device accepted last


def standard_for(kind, standard, use=None):
    """The standard logins to try on a device of `kind` ("switch", "ccm", "powersoft", …):
    all of them when its kind is ticked (`use`: the ticked kinds; None: every kind), else
    none."""
    kinds = {k for k, _ in STANDARD_TYPES} if use is None else set(use)
    return [x for x in standard or [] if isinstance(x, dict) and x.get("user")] \
        if kind in kinds else []


def worked(kind, ip, login):
    """Remember the login a device accepted: tried first the next time."""
    if ip and login:
        _WORKED[(kind, ip)] = tuple(login)


def find(logins, kind, ip):
    """The login for a device (by its IP), or None."""
    for login in logins or []:
        if login.get("kind") == kind and ip and login.get("ip") == ip:
            return login
    return None


def credentials(logins, kind, ip, user, password):
    """(user, password) for a device: the login it accepted last, else those of its own login,
    else the given defaults. A field left empty in its login takes the default."""
    if (kind, ip) in _WORKED:
        return _WORKED[(kind, ip)]
    login = find(logins, kind, ip)
    if not login:
        return user, password
    return login.get("user") or user, login.get("password") or password


def resolve(logins, model):
    """Each login with its device's IP filled in from the map (a login given by name gets the
    address where that device was found); logins whose device is not found are unchanged."""
    by_name = {}
    for d in (model or {}).get("devices", []):
        for name in (d.get("name"), d.get("original_name")):
            if name and d.get("ips"):
                by_name[name.lower()] = d["ips"][0]
    for s in (model or {}).get("switches", []):
        if s.get("name") and s.get("ip"):
            by_name.setdefault(s["name"].lower(), s["ip"])
    out = []
    for login in logins or []:
        login = dict(login)
        device = (login.get("device") or "").strip()
        if device and device[0].isdigit() and device.count(".") == 3:
            login["ip"] = device
        elif device.lower() in by_name:
            login["ip"] = by_name[device.lower()]
        out.append(login)
    return out


def v3_user(logins, ip, default=None):
    """The SNMPv3 user for a switch: its own SNMPv3 login (with the default's protocols), else
    the default user from Settings → Switches ({"user", "auth", "auth_password", "priv",
    "priv_password"}). None when neither is set."""
    default = default or {}
    login = find(logins, "snmpv3", ip)
    if login and login.get("user"):
        return usm.User(login["user"], default.get("auth") or "SHA", login.get("password"),
                        default.get("priv") if "priv" in default else "AES-128",
                        login.get("priv_password"))
    return usm.User.from_dict(default)


def snmp_candidates(logins, ip, read_community="public", v3=None):
    """What to try when asking a switch over SNMP, in order: its own logins (SNMPv3, then the
    SNMPv2c read community), the default SNMPv3 user, the read community and "public". Every
    SNMPv2c read community of the logins is tried as well, for switches found by address."""
    out = []
    own = find(logins, "snmpv3", ip)
    if own:
        out.append(v3_user(logins, ip, v3))
    login = find(logins, "snmp", ip)
    if login and login.get("user"):
        out.append(login["user"])
    default = usm.User.from_dict(v3)
    if default:
        out.append(default)
    out += [read_community or "public", "public"]
    out += [x.get("user") for x in logins or [] if x.get("kind") == "snmp" and x.get("user")]
    return list(dict.fromkeys(c for c in out if c))


def candidates(logins, kind, ip, factory, standard=(), defaults=()):
    """The logins to try on a device, in order, as [(user, password)], each once: the login it
    accepted last; then the standard logins (`standard`: those for its kind, see
    standard_for), the factory login, then the user's: the device's own login of this kind,
    its own standard login, then `defaults` (the user's default for this kind)."""
    out = [_WORKED[(kind, ip)]] if (kind, ip) in _WORKED else []
    out += [(x["user"], x.get("password") or "") for x in standard or [] if x.get("user")]
    if factory:
        out.append(tuple(factory))
    for entry in [find(logins, kind, ip), find(logins, "standard", ip)] + list(defaults or []):
        if entry and entry.get("user"):
            out.append((entry["user"], entry.get("password") or ""))
    return list(dict.fromkeys(out))


def cli_candidates(logins, ip, defaults=(), standard=()):
    """The logins to try on a switch's command line (see candidates): the standard logins
    (when switches are ticked), the factory login (admin, no password), then the switch's own
    and `defaults` (Settings, the company profile's switch logins)."""
    return candidates(logins, "switch", ip, FACTORY_SWITCH_LOGIN, standard, defaults)


def switch_credential(switch, logins, read_community="public", v3=None):
    """The community or SNMPv3 user to read a switch from the map with again: the SNMPv3 user
    it was read with (by name), else its community."""
    if switch.get("snmp_user"):
        user = v3_user(logins, switch.get("ip"), v3)
        if user and user.name == switch["snmp_user"]:
            return user
    return switch.get("community") or read_community or "public"


def stored(credential):
    """What a map keeps of the credential a switch was read with: {"community": ...} for
    SNMPv2c, {"snmp_user": name} for SNMPv3 (never a password)."""
    if isinstance(credential, usm.User):
        return {"snmp_user": credential.name}
    return {"community": credential}
