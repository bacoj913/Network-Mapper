# Company profiles

A company profile is one file that sets up Network Mapper for a company's staff:

- **Amp Names**: how amplifier names are read, the naming convention (see
  [naming-profiles.md](naming-profiles.md)),
- the **switch logins**: SNMP read and write communities, the SNMPv3 user, switches to read,
- **logins for particular devices**: Powersoft amplifiers, SNMPv2c and SNMPv3 switches,
  Clear-Com CCM stations (Arcadia, FreeSpeak Edge),
- the default **Powersoft login** and **Clear-Com CCM login**,
- the company's **PA View** settings (colors, zones, PA View options).

Network Mapper ships with no profile. A company writes its profile with the Company Profile
Manager, locks it with a vendor key, and gives the locked file and the key to its staff.

## Using a profile

1. Choose **File → Import Company Profile…** (or **Settings → General → Company Profile →
   Import…**) and select the file. A locked file asks for the vendor key once: type it, or
   click **Choose File…** and select the text file that holds it.
2. The profile is kept in this computer's settings, with its key. **File → Use Company
   Profile** turns it off and on without forgetting it. **File → Remove Company Profile**
   forgets it and its key.

What the profile fills in, when it is in use:

| Setting | Used when |
|---|---|
| Read community, write community | Settings still has the default (public, private) |
| Switch logins (SSH / Telnet) | Always, after the user's own switch login |
| SNMPv3 user | Settings → Switches has no SNMPv3 user |
| Powersoft login | Settings → Device Logins still has the default login |
| Additional switches | Always, added to the user's list |
| Per-device logins | Always, after the user's own (a user's login for the same device wins) |
| PA View | Always, under the user's own PA View settings |

The profile's passwords are not shown in Settings, and are not written to maps, exports or
the Log. A map keeps only the SNMPv3 user name a switch was read with.

A plain naming profile (from earlier versions) is still accepted: it is a company profile with
naming only.

## The Company Profile Manager

Open it with **File → Company Profile Manager…**, **Settings → General → Profile Manager…**,
the VS Code launch entry "Company Profile Manager", or:

```
python -m dante_mapper.profilemanager
```

Its pages are laid out as in Settings, and each setting that is also in Settings looks the same.
Everything is saved in the one profile file.

| Page | What it holds |
|---|---|
| General | The profile's name, what it contains, and any problems |
| PA View | The color code, with the same controls as **Settings → PA View** (classes, L and R in Names, Secondary Colors by order from FOH, by switch zone and by switch, amp rows, palette; **Use This Computer's Settings**, **Restore Defaults**); and **Amp Names**: name formats (pattern, label, cable colors, spare, description), amp zones (code, name, secondary color), side codes, box join, and a test: enter an amplifier name to see its label, cable colors, side and zone |
| Switches | Read community, additional switches, VLANs (label, color, usage), the SNMPv3 user, switch logins for SSH / Telnet |
| Device Logins | The default Powersoft login, the default Clear-Com CCM login, and logins for particular devices (by name or IP address): Powersoft, switches (SNMPv2c, SNMPv3), Clear-Com CCM |
| Beta | The write community, for cable tests |

**Save…** writes plain JSON, to keep and edit. Keep it private: it holds passwords.
**Save Locked…** asks for the vendor key twice (or once, from a key file chosen with **Choose
File…**) and writes a `.nmprofile` file encrypted with
AES-256-GCM (the key is stretched with PBKDF2-SHA256). The locked file opens only with the
key; a lost key cannot be recovered. **Open…** opens either kind. **Use in This App** makes
the profile being edited the one this computer uses, as if it were saved and imported: its
logins and settings apply at once (a profile only changes in the app when it is imported).

From the command line, a JSON profile can also be locked with:

```
python -m dante_mapper.profilelock lock company.json company.nmprofile
python -m dante_mapper.profilelock lock company.json company.nmprofile --key-file vendor-key.txt
```

A key file is a text file with the key on its first line.

## The file

A company profile is JSON. [example-company-profile.json](example-company-profile.json) is a
complete, made-up example:

```json
{
 "company_profile": 1,
 "name": "Example Audio Co.",
 "naming": {"name": "Example convention", "shapes": ["..."], "zones": {"MAIN": "Main"}},
 "switches": {
  "read_community": "example-ro",
  "write_community": "example-rw",
  "snmp_v3": {"user": "netmapper", "auth": "SHA", "auth_password": "example-auth-pass",
              "priv": "AES-128", "priv_password": "example-priv-pass"},
  "switches": ["192.168.10.2"]
 },
 "logins": [
  {"device": "SW-FOH-PRI", "kind": "snmpv3", "user": "foh", "password": "example-foh-pass"},
  {"device": "192.168.10.40", "kind": "powersoft", "user": "admin", "password": "example"}
 ],
 "powersoft": {"user": "powersoft", "password": "example"},
 "ccm": {"user": "admin", "password": "example"},
 "color_code": {"stage_left": "blue", "stage_right": "red"}
}
```

| Key | Meaning |
|---|---|
| `company_profile` | The format version: 1 |
| `name` | The profile's name, shown in Settings and the File menu |
| `naming` | **Amp Names**: how amplifier names are read (the naming convention), as in [naming-profiles.md](naming-profiles.md) |
| `switches.read_community`, `write_community` | SNMPv2c communities |
| `switches.snmp_v3` | `user`; `auth`: MD5, SHA, SHA-224, SHA-256, SHA-384 or SHA-512 (or none); `auth_password`; `priv`: DES or AES-128 (or none); `priv_password` (empty: the auth password) |
| `switches.switches` | Switches to read that are not found automatically: `IP` or `IP@community` |
| `switches.cli_logins` | Logins for a switch's command line (SSH / Telnet), for switches that do not answer SNMP: a list of `{"user", "password"}`, tried after the factory login (admin, no password), with the user's own switch login |
| `standards.device_logins` | Standard logins: one user and password shared by many devices. `logins`: a list of `{"user", "password"}`; `use`: the kinds of device they are for, any of `switch`, `router`, `ccm` (Clear-Com stations), `powersoft`, `other` (switches only when left out). On those devices they are tried first, then the factory login, then the user's own logins; other devices never get them. The login a device accepts is tried first the next time. In the Company Profile Manager: **Logins → Standard Logins** and **Use For** |
| `logins` | `device` (name or IP address), `kind` (`powersoft`, `snmp`, `snmpv3`, `ccm`), `user`, `password`, and for `snmpv3` `priv_password`. An SNMPv3 login uses the protocols of `switches.snmp_v3` (SHA and AES-128 if none) |
| `powersoft` | The default Powersoft amplifier login: `user`, `password` |
| `ccm` | The Clear-Com CCM login for every station (Arcadia, FreeSpeak Edge) without one of its own: `user`, `password`. Each user's own setting comes first |
| `vlans` | Labels for VLAN numbers: `{"99": "Management", "10": "Dante Primary"}`, or objects with a color and usage note: `{"20": {"label": "Show Audio", "color": "#3366CC", "usage": "Main audio network"}}`. Colors and usage in `standards.vlans` (`vlan`, `label`, `color`, `usage`) are used too. A user's own entries (Settings → Switches → VLANs) come first |
| `color_code` | PA View settings, as written by Settings → PA View → Export… |
| `subnets` | The company's subnet for each VLAN, for Trunk Mode: a list of `{"name", "subnet", "gateway", "vlans", "types", "computer", "reserved"}`. `vlans`: the VLAN numbers it is on (none: any VLAN). `types`: the Trunk Mode row types it is for, when a VLAN has more than one subnet (none: any type). `computer`: the range (or list of ranges, tried in order) for this computer's own static addresses, `"198.51.101.1 - 198.51.101.20"`; none: Automatically asks for the address to be set Manually. `reserved`: ranges never chosen. Trunk Mode's **Automatically** picks the top free address of `computer` (none on the map, none reserved, none taken by another row), VLAN Details shows the subnet and gateway, and an address outside the subnet is a warning |
| `standards` | The company's network standards, for reference: any sections (a subnet plan, reserved address ranges, VLAN colors, QoS, SFP rules, syslog servers). Lists of objects are shown as tables, lists of rows as tables with no header names, objects as two columns. **Settings → General → Company Profile → Show Contents…** shows them, with every other part of the profile; a value named `password` is never shown |

Keep company profiles out of any shared repository. A folder named `private` in the Network
Mapper folder is ignored by git for this purpose.
