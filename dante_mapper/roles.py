"""The role of a non-audio device: router, Wi-Fi access point, switch, printer, and so on.

The role is derived from what the scan already knows about the device, strongest clue first:

    the router      this computer's default gateway
    its services    what it advertises over mDNS (_ipp = a printer, _googlecast = a TV, …)
    its name        the host name it reports (gs308ep, unifi-ap, hp-laserjet, shelly1-…)
    its maker       the manufacturer in its MAC address (Ubiquiti, Synology, Espressif, …)

Routers, access points, switches and firewalls are "network" devices: network equipment, with
its own color and tag on the map. Every other device keeps the kind "other", with its role as
a label. Audio Devices Only hides "other" devices and keeps the network equipment.

The role values below are internal keys, used for lookups and comparisons throughout the code;
display() gives the Title Case name shown to the user.
"""

import re

NETWORK_ROLES = ("Router", "Wi-Fi access point", "Switch", "Firewall")

# (role, regular expression on the device's names, lower case). The first four are network
# equipment, which classify() checks before services. Each pattern is bounded by "not a
# letter" on both sides, so that "ap" does not match inside "laptop".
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
               r"aruba-?\d{4}|tl-sg\w*|sx\d{4}|crs\d+\w*|css\d+\w*|"
               # Luminex GigaCore (GigaCore 16Xt, GC-10) and Araneo; not LumiNode, a DMX node.
               r"giga-?core\w*|gc-?\d{2}\w*|araneo)([^a-z]|$)"),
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

# (role, Apple's model code or product name): Apple devices put their model code in mDNS TXT
# records (AirPlay "am" / "model", _device-info "model"). HomePods, Apple TVs, iPhones and
# iPads advertise the same services as Macs (_companion-link, _airplay), so the model decides.
_APPLE_MODELS = [
    ("Speaker", r"audioaccessory\d|homepod"),
    ("TV / streaming", r"appletv\d|apple-?tv"),
    ("Phone / tablet", r"(iphone|ipad|ipod|watch)\d+,\d+"),
    ("Computer", r"(macbook\w*|macmini|macpro|imac\w*|mac)\d+,\d+"),
]

# (role, the mDNS service types that identify it)
_SERVICES = [
    ("Printer", ("_ipp", "_ipps", "_printer", "_pdl-datastream", "_scanner", "_uscan")),
    ("NAS", ("_adisk", "_afpovertcp", "_nfs")),
    ("Smart home", ("_hap", "_hue", "_matter", "_matterc", "_shelly", "_esphomelib",
                    "_homekit", "_myq")),
    ("TV / streaming", ("_googlecast", "_androidtvremote", "_androidtvremote2", "_amzn-wplay",
                        "_viziocast", "_roku")),
    ("Speaker", ("_sonos",)),
    ("Computer", ("_smb", "_ssh", "_sftp-ssh", "_workstation", "_rfb", "_companion-link")),
    # AirPlay alone (a receiver, an AV amplifier, a smart TV): checked after Computer, because
    # Macs also advertise it.
    ("AirPlay receiver", ("_raop", "_airplay")),
]

# (role, regular expression on the manufacturer's name from the MAC address)
_MAKERS = [
    ("Wi-Fi access point", r"ruckus|aruba|meraki|cambium|engenius|eero|ubiquiti"),
    ("Router", r"mikrotik|arris|technicolor|sagemcom|hitron|avm|gl technologies|gl\.inet"),
    ("NAS", r"synology|qnap"),
    ("Printer", r"brother|seiko epson|xerox|lexmark|kyocera|ricoh|canon"),
    ("Smart home", r"espressif|shelly|signify|philips lighting|tuya|ecobee|nest labs|"
                   r"chamberlain|lutron|belkin"),
    ("Speaker", r"sonos|bose"),
    ("TV / streaming", r"roku|amazon|google"),
    ("Computer", r"raspberry"),
]


# Words kept in lower case inside a Title Case name (Apple's Human Interface Guidelines).
_MINOR_WORDS = {"a", "an", "and", "as", "at", "by", "for", "in", "of", "on", "or", "the", "to"}


def display(role):
    """The Title Case name of a role, as shown to the user: "Wi-Fi access point" becomes
    "Wi-Fi Access Point", "Phone / tablet" becomes "Phone / Tablet". Words that already begin
    with a capital letter (NAS, TV, Wi-Fi, AirPlay) are kept as they are. None gives ""."""
    words = (role or "").split(" ")
    return " ".join(w[:1].upper() + w[1:] if w and (i == 0 or w not in _MINOR_WORDS) else w
                    for i, w in enumerate(words))


def role_text(device):
    """A device's role as shown to the user, in Title Case. The default gateway (the router
    that leads off this network) is marked with a note: "Router (default gateway)"."""
    role = display(device.get("role"))
    return "%s (default gateway)" % role if role and device.get("gateway") else role


def classify(device, gateways=()):
    """The role of a device that the scan found but did not identify as audio equipment, or
    None."""
    if set(device.get("ips") or []) & set(gateways):
        return "Router"
    services = {s.split(".")[0].lower() for s in device.get("services") or []}
    # Its names, and what it reports itself to be: its model and its web page title (gear.py).
    names = " ".join(str(x) for x in (device.get("name"), device.get("host"), device.get("model"),
                                      (device.get("web") or {}).get("web_title")) if x).lower()
    # A name that identifies network equipment takes precedence over services (a router may
    # also offer _smb), as does one that identifies a phone, tablet or computer: iPhones and
    # iPads advertise _companion-link, as Macs do, so their services alone would classify them
    # as computers; and Macs advertise AirPlay (_raop), which would classify them as speakers.
    for role, pattern in _NAMES[:4] + _APPLE_MODELS + [
            r for r in _NAMES if r[0] in ("Phone / tablet", "Computer")]:
        if re.search(pattern, names):
            return role
    # Luminex makes switches (GigaCore, Araneo; named LUM and a serial number when not
    # renamed) and LumiNode DMX nodes: a Luminex device is a switch unless named LumiNode.
    maker = (device.get("manufacturer") or "").lower()
    if (maker.startswith("luminex") or "luminex" in services) and \
            not re.search(r"lumi-?node", names):
        return "Switch"
    for role, types in _SERVICES:
        if services & set(types):
            return role
    for role, pattern in _NAMES[4:]:
        if re.search(pattern, names):
            return role
    for role, pattern in _MAKERS:
        if maker and re.search(pattern, maker):
            return role
    # An Apple device with no other clue could be a Mac, an iPhone, an Apple TV, …: no role is
    # guessed (it remains "Other", named by its manufacturer).
    return None
