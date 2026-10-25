"""Device logins (Settings → Device Logins): the defaults for each kind of device that the
application logs in to, and logins for particular devices.

    powersoft   a Powersoft amplifier's API: user and password (read its power state, flash it)
    snmp        a managed switch: its read community (to read it), and its write community
                (for cable tests)

A login is {"device": the name or IP that the user entered, "ip": the address where it was
found (filled in from the map), "kind", "user", "password"}; for a switch, "user" is the read
community and "password" the write community. The scanner matches logins by IP.
"""

KINDS = {
    "powersoft": ("Powersoft amp", "User", "Password"),
    "snmp": ("Switch (SNMP)", "Read community", "Write community"),
}


def find(logins, kind, ip):
    """The login for a device (by its IP), or None."""
    for login in logins or []:
        if login.get("kind") == kind and ip and login.get("ip") == ip:
            return login
    return None


def credentials(logins, kind, ip, user, password):
    """(user, password) for a device: those of its own login, else the given defaults. A field
    left empty in its login takes the default."""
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
