# Naming profiles

A naming profile teaches Network Mapper how a company names its amplifiers, so that each
amplifier on the map shows its side (stage left or stage right) and the boxes it drives, read
from its Dante name. Network Mapper ships with no profile and knows no company's convention:
the profile is a file the company keeps and gives to its staff. Without one, an amplifier's
boxes can be set by hand in its Details panel.

## Importing a profile

1. Open **Settings → Colour Code**.
2. Under **Naming Convention**, choose **Import Profile…** and select the file.
3. Choose **OK**. Amplifiers whose names follow the convention are labelled at once.

The profile is stored in this computer's settings. **Remove Profile** forgets it again.

## Writing a profile

A profile is a JSON file. This example describes a made-up convention in which an amplifier
named `MAIN.L.2.3-4` drives boxes 3 and 4 on cable 2 of the main left hang:

```json
{
  "name": "Example convention",
  "zones": {"MAIN": "Main", "SIDE": "Side", "SUB": "Sub", "SPARE": "Spare"},
  "left": ["L"],
  "right": ["R"],
  "join": "&",
  "shapes": [
    {"about": "A hang: MAIN.L.2.3-4 → MAIN L2 3&4",
     "pattern": "^(?P<zone>MAIN|SIDE)\\.(?P<side>[LR])\\.(?P<cable>\\d+)\\.(?P<boxes>\\d+-\\d+)$",
     "label": "{zone} {side}{cable} {boxes}"},
    {"about": "Subs: SUB.L.FLOWN → SUB L FLOWN",
     "pattern": "^(?P<zone>SUB)\\.(?P<side>[LR])\\.(?P<boxes>FLOWN|GROUND)$",
     "label": "{zone} {side} {boxes}"},
    {"about": "A spare: SPARE.L → SPARE L",
     "pattern": "^(?P<zone>SPARE)\\.(?P<side>[LR])$",
     "label": "{zone} {side}",
     "spare": true}
  ]
}
```

| Key | Meaning |
|---|---|
| `name` | The profile's name, shown in Settings |
| `shapes` | The shapes an amplifier name can take, tried in order; the first that fits is used |
| `pattern` | A regular expression for one shape (names are compared in upper case). Its named parts: `zone`, `side`, `cable` and `boxes`, each optional |
| `label` | How the label is written, from those parts, for example `{zone} {side}{cable} {boxes}` |
| `spare` | `true` if names of this shape are spare or hot-spare amplifiers (shown in the spare colour, pink by default) |
| `zones` | A name for each zone code, shown in the amplifier's tooltip |
| `left`, `right` | The side codes for left and right. Whether left means stage left or stage right is set in Settings → Colour Code ("L" and "R" in names are the audience's, by default) |
| `join` | Put between box numbers: with `&`, "3-4" is written "3&4" |
| `about` | A note for the reader; ignored by the application |

In JSON, a backslash in a pattern is written twice (`\\d` for a digit).
