# Notes for Claude

## Writing (interface text, docs, comments, commit messages)

- Use simple, technical wording: short sentences, the plain name for each thing, no filler
  ("Use PA View", not "Use PA View (the map laid out as a PA seen from FOH)").
- Use the terms an audio and network engineer uses: switch, port, link, VLAN, SNMP community,
  stage left / stage right, amp rack, cable tape, fanout, primary / secondary network,
  "Secondary link down", "Redundancy lost".
- Labels and buttons: a few words, Title Case for menu items, buttons, form labels, table
  column headers, headings and window titles; sentence case for checkboxes and notes. Put detail in a tooltip or a note under the setting, not in the label.
- American spelling everywhere (color, gray, center, behavior, meter, catalog).
- No casual wording ("say", "just", "a piece of"), and no marketing tone.

## Finishing work

- Do every part of a request. Do not leave a part out and list it as "not covered yet" or "a
  second pass". If a part cannot be done, say so before starting, with the real reason, and ask.

## Confidentiality

- Nothing company-specific goes in the repository: no company naming convention, zone codes,
  logins or vendor key. Those live only in `private/` (git-ignored) or in locked
  `.nmprofile` files.

## Checks before every commit

```
python -m pycodestyle dante_mapper tests
python -m pyflakes dante_mapper tests
python -m unittest discover -s tests
QT_QPA_PLATFORM=offscreen python -m dante_mapper --demo --selftest /tmp/st.png   # "problems": []
```

Commit and push to the work branch and to `main`. Do not merge into `original-map-style`.
