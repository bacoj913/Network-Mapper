# Amp Names (naming profiles)

**Amp Names** (in the Company Profile Manager, under PA View) is a naming profile: it teaches Network Mapper how a company names its amplifiers, so that each
amplifier on the map shows its side (stage left or stage right), the colors of the cable it
feeds, and the label on that cable's fanout ("BRN 3&4"), read from its Dante name. Network
Mapper ships with no profile and knows no company's convention. The naming profile is the
`naming` part of a [company profile](company-profiles.md), which the company writes with the
Company Profile Manager and gives to its staff. Without one, an amplifier's cable colors and
label can be set by hand: in PA View, right-click it and choose **Set Cable
Tape…**.

## Importing a profile

1. Choose **File → Import Company Profile…** and select the file. A plain naming profile (only
   the keys below) is accepted too.
2. Turn on **View → PA View**. Amplifiers whose names follow the convention show their
   cable colors and fanout labels at once.

The profile is stored in this computer's settings. **View → Use Company Profile** turns it
off and on without forgetting it; **File → Remove Company Profile** forgets it (and its key).
Keep the file itself out of any shared repository: a folder named `private` in the Network
Mapper folder is ignored by git for this purpose.

## Locking a profile with a vendor key

A company can lock its profile so that the file alone reveals nothing of its convention: it is
encrypted, and opens only with a vendor key the company gives its staff.

```
python -m dante_mapper.profilelock lock company.json company.nmprofile
```

asks for the key (twice) and writes `company.nmprofile` (the Company Profile Manager's
**Save Locked…** does the same). **File → Import Company Profile…**
then asks for the key once; the profile and key are kept in that computer's settings, so the
key is not asked for again. A wrong key, or a file that has been changed, is refused. Keep
the unlocked `.json` (to edit the convention) somewhere private, and lock it again after
changing it.

## Writing a profile

A profile is a JSON file. This example describes a made-up convention in which an amplifier
named `MAIN.L.2.3-4` drives boxes 3 and 4 on cable 2 of the main left hang. Cable 2 is red
(cables are numbered in the resistor code: 1 brown, 2 red, 3 orange, ...), so the amplifier
is shown with red tape and the label `RED 3&4`; on the side hang, whose zone adds white, it
would be `RED/WHT 3&4`:

```json
{
  "name": "Example convention",
  "zones": {"MAIN": "Main", "SIDE": "Side", "SUB": "Sub", "SPARE": "Spare"},
  "zone_colors": {"SIDE": "white"},
  "left": ["L"],
  "right": ["R"],
  "join": "&",
  "shapes": [
    {"about": "A hang: MAIN.L.2.3-4 → RED 3&4",
     "pattern": "^(?P<zone>MAIN|SIDE)\\.(?P<side>[LR])\\.(?P<cable>\\d+)\\.(?P<boxes>\\d+-\\d+)$",
     "label": "{tape} {boxes}"},
    {"about": "Flown subs, forward and reverse cables: SUB.L.FLOWN → Flown Sub",
     "pattern": "^(?P<zone>SUB)\\.(?P<side>[LR])\\.FLOWN$",
     "label": "Flown Sub",
     "tape": ["brown", "red"]},
    {"about": "A spare: SPARE.L → Spare",
     "pattern": "^(?P<zone>SPARE)\\.(?P<side>[LR])$",
     "label": "Spare",
     "spare": true}
  ]
}
```

| Key | Meaning |
|---|---|
| `name` | The profile's name, shown in Settings |
| `shapes` | The name formats an amplifier name can take (**Name Formats**), tried in order; the first that fits is used |
| `pattern` | A regular expression for one name format (names are compared in upper case). Its named parts: `zone`, `side`, `cable` and `boxes`, each optional |
| `label` | How the label is written, from those parts and `{tape}` (the cable's colors as written on a label: `BRN`, `RED/WHT`), for example `{tape} {boxes}` |
| `tape` | The cable's colors, for a name format with no cable number (for example `["brown", "red"]`) |
| `spare` | `true` if names of this format are spare or hot-spare amplifiers (shown in the spare color, pink by default) |
| `zones` | A name for each zone code, shown in the amplifier's tooltip |
| `zone_colors` | The color a zone adds after its cable number's color (`{"SIDE": "white"}`: cable 1 of the side hang is brown/white) |
| `left`, `right` | The side codes for left and right. "L" and "R" in names are the audience's (L is stage right) unless `left_right` says otherwise |
| `left_right` | `"stage"` if L and R in names are stage left and stage right; `"audience"` (the default) if they are the audience's |
| `join` | Put between box numbers: with `&`, "3-4" is written "3&4" |
| `about` | A note for the reader; ignored by the application |

In JSON, a backslash in a pattern is written twice (`\\d` for a digit).
