"""What a non-audio device is: router, Wi-Fi access point, switch, printer, and so on.

Worked out from what the scan already knows about it, best clue first:

    the router      this computer's default gateway
    its services    what it advertises over mDNS (_ipp = a printer, _googlecast = a TV, …)
    its name        the host name it gives (gs308ep, unifi-ap, hp-laserjet, shelly1-…)
    its maker       from its MAC address (Ubiquiti, Synology, Espressif, …)

Routers, access points and switches are "network" devices: the network's own gear, with its
own colour and tag on the map. Everything else keeps the kind "other", with its role as a
label. Audio Devices Only hides "other" devices and keeps the network's gear.
"""

import re

NETWORK_ROLES = ("Router", "Wi-Fi access point", "Switch", "Firewall")

# (role, regular expression on the device's names, lower case). The first four are the
# network's own gear, which classify() checks before services. Each pattern is fenced by
# "not a letter" on both sides so "ap" doesn't match inside "laptop".
_NAMES = [
    ("Router", r"(^|[^a-z])(gw|gateway|router|docsis|fritz\.?box|edgerouter|er-?\d|udm|uxg|"
               r"dream-?machine|mikrotik|routerboard|archer|nighthawk|livebox|speedport|"
               r"hitron|arris|technicolor|sagemcom|xfinity|bgw\d+|cgm?\d+)([^a-z]|$)"),
    ("Firewall", r"(^|[^a-z])(pfsense|opnsense|fortigate|fortinet|sonicwall|watchguard|"
                 r"firewall|usg)([^a-z]|$)"),
    ("Wi-Fi access point", r"(^|[^a-z])(wap|uap|u6|u7|eap\d*|ap\d*|unifi-?ap|access-?point|"
                           r"aruba|instant-?on|ruckus|meraki|mr\d+|cambium|engenius|deco|orbi|"
                           r"eero|velop|airport|omada|wifi|wi-fi|mesh)([^a-z]|$)"),
    ("Switch", r"(^|[^a-z])(gs\d{3}\w*|gsm\d+\w*|xs\d{3}\w*|m4[23]\d0\w*|jgs\d+|sg\d{3}\w*|"
               r"sf\d{3}\w*|cbs\d+\w*|usw\w*|switch|sw\d*|ex\d{4}|catalyst|procurve|"
               r"aruba-?\d{4}|tl-sg\w*|sx\d{4}|crs\d+\w*|css\d+\w*)([^a-z]|$)"),
    ("Printer", r"(^|[^a-z])(printer|laserjet|officejet|deskjet|envy|pixma|imageclass|"
                r"brother|epson|xerox|lexmark|kyocera|ricoh|mfc-?\w*|hl-?\w*|et-\d+)([^a-z]|$)"),
    ("NAS", r"(^|[^a-z])(nas|synology|diskstation|ds\d{3,4}\w*|qnap|truenas|freenas|"
            r"unraid|readynas|mycloud)([^a-z]|$)"),
    ("Camera", r"(^|[^a-z])(cam|camera|ipcam|hikvision|dahua|axis|reolink|wyze|"
               r"doorbell)([^a-z]|$)"),
    ("Smart home", r"(^|[^a-z])(shelly\w*|hue|hue-?bridge|tasmota|esp[-_]?\w*|myq\S*|nest|"
                   r"ecobee|tuya|sonoff|wemo|lutron|caseta|hubitat|smartthings|wiz\w*|"
                   r"kasa|hs\d{3}|ring|homepod|google-?home|nest-?\w*|echo|alexa|"
                   r"thermostat|plug)([^a-z]|$)"),
    ("TV / streaming", r"(^|[^a-z])(tv|appletv|apple-?tv|roku|chromecast|firetv|fire-?tv|"
                       r"shield|bravia|webos|tizen|vizio|amzn\S*)([^a-z]|$)"),
    ("Speaker", r"(^|[^a-z])(sonos|bose|speaker|soundbar)([^a-z]|$)"),
    ("AirPlay receiver", r"(^|[^a-z])(airplay)([^a-z]|$)"),
    ("Phone / tablet", r"(^|[^a-z])(iphone|ipad|android|pixel|galaxy|oneplus|watch)"
                       r"([^a-z]|$)"),
    ("Computer", r"(^|[^a-z])(macbook\S*|imac|mac-?mini|mac-?pro|mac-?studio|desktop|laptop|"
                 r"pc|workstation|thinkpad|surface|raspberrypi|raspberry)([^a-z]|$)"),
]

# (role, mDNS service types it advertises)
_SERVICES = [
    ("Printer", ("_ipp", "_ipps", "_printer", "_pdl-datastream", "_scanner", "_uscan")),
    ("NAS", ("_adisk", "_afpovertcp", "_nfs")),
    ("Smart home", ("_hap", "_hue", "_matter", "_matterc", "_shelly", "_esphomelib",
                    "_homekit", "_myq")),
    ("TV / streaming", ("_googlecast", "_androidtvremote", "_androidtvremote2", "_amzn-wplay",
                        "_viziocast", "_roku")),
    ("Speaker", ("_sonos",)),
    ("Computer", ("_smb", "_ssh", "_sftp-ssh", "_workstation", "_rfb", "_companion-link")),
    # AirPlay alone (a receiver, an AV amp, a smart TV): after Computer, as Macs offer it too.
    ("AirPlay receiver", ("_raop", "_airplay")),
]

# (role, regular expression on the maker's name from the MAC address)
_MAKERS = [
    ("Wi-Fi access point", r"ruckus|aruba|meraki|cambium|engenius|eero|ubiquiti"),
    ("Router", r"mikrotik|arris|technicolor|sagemcom|hitron|avm"),
    ("NAS", r"synology|qnap"),
    ("Printer", r"brother|seiko epson|xerox|lexmark|kyocera|ricoh|canon"),
    ("Smart home", r"espressif|shelly|signify|philips lighting|tuya|ecobee|nest labs|"
                   r"chamberlain|lutron|belkin"),
    ("Speaker", r"sonos|bose"),
    ("TV / streaming", r"roku|amazon|google"),
    ("Computer", r"raspberry"),
]


def role_text(device):
    """A device's role as shown: "Router (default gateway)" for this network's way out."""
    role = device.get("role") or ""
    return "%s (default gateway)" % role if role and device.get("gateway") else role


def classify(device, gateways=()):
    """The role of a device the scan found but doesn't know as audio gear, or None."""
    if set(device.get("ips") or []) & set(gateways):
        return "Router"
    services = {s.split(".")[0].lower() for s in device.get("services") or []}
    # Its names, and what it says it is: its model, its web page's title (gear.py).
    names = " ".join(str(x) for x in (device.get("name"), device.get("host"), device.get("model"),
                                      (device.get("web") or {}).get("web_title")) if x).lower()
    # A name naming network gear outright beats services (a router may also offer _smb), and
    # so does one naming a phone, tablet or computer: iPhones and iPads advertise
    # _companion-link, as Macs do, so their services alone would make them computers; and Macs
    # advertise AirPlay (_raop), so theirs would make them speakers.
    for role, pattern in _NAMES[:4] + [r for r in _NAMES
                                       if r[0] in ("Phone / tablet", "Computer")]:
        if re.search(pattern, names):
            return role
    for role, types in _SERVICES:
        if services & set(types):
            return role
    for role, pattern in _NAMES[4:]:
        if re.search(pattern, names):
            return role
    maker = (device.get("manufacturer") or "").lower()
    for role, pattern in _MAKERS:
        if maker and re.search(pattern, maker):
            return role
    # An Apple device with nothing else to go on could be a Mac, an iPhone, a TV…: no guess
    # (it's "Other", named by its maker).
    return None
