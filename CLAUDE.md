# Notes for Claude

## Design

- Follow `docs/design-language.md` for every window, page and control.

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

Test only what changed: lint, the tests for the code changed, and a demo self-test when the
window changed.

```
python -m pycodestyle --max-line-length=100 dante_mapper tests
python -m pyflakes dante_mapper tests
python -m unittest tests.test_<the changed module>
QT_QPA_PLATFORM=offscreen python -m dante_mapper --demo --selftest /tmp/st.png   # "problems": []
```

## Working with the user

- The plan is in `private/plan.md` (git-ignored): read it first; keep it current.
- List problems before fixing them; ask before deciding a design; show previews of new
  windows and pages first.
- Answer every message. Do not delete a task unless it is done.
- Never put real names, addresses, MACs or logins in the repository, tests or commit
  messages: made-up values only. Never print passwords or tokens.

Commit and push to the work branch and to `main`. Do not merge into `original-map-style`.
