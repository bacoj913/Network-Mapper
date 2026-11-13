"""PA View, as a view plugin: the map laid out as a PA seen from FOH, in the AV industry color
code, and everything that belongs to it.

    map_codes        each switch's cable tape and side tag, each amplifier's cable colors and
                     fanout label (from its name read with the company's amp name formats, or
                     set by hand), and, with both networks shown, the amplifiers listed under
                     their secondary switch too
    device_menu      Set Cable Tape… on an audio device
    details_rows     Amp Names: an amplifier whose name matches no format, with examples
    settings page    Settings → PA View (gui/colorpage.py)

The color code itself (colorcode.py) and the PA layout (layout.py) are the engine it uses.
"""

import json
import re

from .. import colorcode, topology
from . import View, register


def color_rules(window):
    """The color code's rules: the defaults, with what Settings and the company profile have
    saved over them."""
    try:
        saved = json.loads(window.settings.value("color_code", "") or "{}")
    except ValueError:
        saved = {}
    company = window.active_company() or {}
    rules = colorcode.merged(saved if isinstance(saved, dict) else {},
                             company.get("color_code"))
    return colorcode.amp_zone_colors(rules, company.get("naming"))


def amp_tapes(window):
    """The cable colors set by hand (Set Cable Tape…): {amplifier MAC: {"tape": [color
    names], "label"}} (the PA demo's under the user's own)."""
    try:
        saved = json.loads(window.settings.value("amp_tapes", "") or "{}")
    except ValueError:
        saved = {}
    saved = saved if isinstance(saved, dict) else {}
    if window.options.get("demo") == "pa" and window.model:
        from .. import demo
        for d in window.model["devices"]:
            if d["name"] in demo.PA_TAPES and d.get("macs"):
                saved.setdefault(d["macs"][0], demo.PA_TAPES[d["name"]])
    return saved


def naming(window):
    """The company's amp name formats, when its profile is in use, else None."""
    return window.naming_profile if window.act_use_profile.isChecked() else None


def map_codes(window):
    """PA View's color code for the map: {"switches": {switch id: {"tape": [colors], "side",
    "side_color", "text"}}, "amps": {device id: {"tape", "label", "hand", "spare_color"}},
    "copies", "style"}, the colors as drawn (hex)."""
    model = window.model
    rules = color_rules(window)

    def hex_of(name):
        """A color name as drawn."""
        return colorcode.hex_of(name, rules)
    switches = {}
    for switch_id, code in colorcode.assign(model, rules).items():
        switches[switch_id] = {
            "tape": [hex_of(c) for c in (code["base"], code["stripe"]) if c],
            "side": code["side"],
            "side_color": hex_of(code["side_color"]) if code["side_color"] else None,
            "text": code["text"]}
    by_hand = amp_tapes(window)
    amps = {}
    for d in model["devices"]:
        # Any audio device: the amp name formats say which names are amplifiers'.
        if d["kind"] not in topology.AUDIO_KINDS:
            continue
        if d["kind"] == "amplifier" or (d.get("role") or "").lower() == "amplifier":
            # No cable colors yet: the no-tape stripe, and (if wanted) a place for its label.
            amps[d["id"]] = {"amp": True, "tape": [hex_of(rules["no_tape"])],
                             "placeholder": bool(rules["placeholder"])}
        hand = next((by_hand[m] for m in d.get("macs") or [] if m in by_hand), None)
        if hand:
            amps[d["id"]] = {"tape": [hex_of(c) for c in hand.get("tape") or []],
                             "label": hand.get("label") or "", "hand": True,
                             "spare_color": None, "amp": True}
            continue
        read = colorcode.amp_label(d.get("original_name") or d["name"], naming(window), rules)
        if read and (read["tape"] or read["label"] != d["name"]):
            amps[d["id"]] = {"tape": [hex_of(c) for c in read["tape"]],
                             "label": read["label"], "hand": False,
                             "spare_color": hex_of(read["spare_color"])
                             if read["spare_color"] else None, "amp": True}
    try:
        style = json.loads(window.settings.value("color_code", "") or "{}").get("style")
    except (ValueError, AttributeError):
        style = None
    return {"switches": switches, "amps": amps,
            "copies": copies(window) if rules["secondary_rows"] else [],
            "style": style or "tape"}


def copies(window):
    """Both networks shown: each device on both is listed under its secondary switch too; one
    on the primary only, in a rack whose secondary switch has the others, is listed there
    grayed, as missing. [(device id, switch id, missing)]."""
    model = window.model
    if window._network_switch() != "both" or not topology.has_secondary(model):
        return []
    names = {s["id"]: s["name"] for s in model["switches"]}
    twins = {}  # primary switch id → its secondary twin's (by name: -PRI → -SEC)
    by_name = {n.upper(): i for i, n in names.items()}
    for i, n in names.items():
        twin = by_name.get(re.sub(r"PRI(MARY)?\b", lambda m: "SEC" if m.group(0) ==
                                  "PRI" else "SECONDARY", n.upper()))
        if twin and twin != i:
            twins[i] = twin
    out, on_twin = [], set()
    for d in model["devices"]:
        atts = [a for a in d["attachments"] if a["switch"] in names]
        first = next((a for a in atts if a.get("network") != "secondary"), None)
        for a in atts:
            if a is not first and a.get("network") == "secondary":
                out.append((d["id"], a["switch"], False))
                on_twin.add(a["switch"])
    for d in model["devices"]:
        atts = [a for a in d["attachments"] if a["switch"] in names]
        if len(atts) == 1 and atts[0].get("network") != "secondary" and \
                twins.get(atts[0]["switch"]) in on_twin:
            out.append((d["id"], twins[atts[0]["switch"]], True))
    return out


def set_cable_tape(window, device_id):
    """Set Cable Tape…: an amplifier's cable colors (one or two) and fanout label, by hand,
    in one window. Kept by its MAC address; Clear forgets them."""
    from PySide6.QtWidgets import QDialog
    from ..gui.tapedialog import TapeDialog
    d = window._device(device_id)
    if not d or not d.get("macs"):
        return
    tapes = amp_tapes(window)
    mine = next((tapes[m] for m in d["macs"] if m in tapes), {})
    dialog = TapeDialog(d["name"], mine.get("tape"), mine.get("label") or "")
    if dialog.exec() != QDialog.Accepted:
        return
    for m in d["macs"]:
        tapes.pop(m, None)
    tape = dialog.tape()
    if tape and not dialog.cleared:  # (no color, or Clear: the tape is removed)
        tapes[d["macs"][0]] = {"tape": tape, "label": dialog.fanout_label()}
    window.settings.setValue("amp_tapes", json.dumps(tapes))
    if window.model:
        window._redraw()


@register
class PaView(View):
    """The map laid out as a PA seen from FOH, in the AV industry color code."""

    key = "pa"
    title = "PA View"
    icon = "pa"
    about = "The map laid out as a PA seen from FOH, in the color code"
    shortcut = "Ctrl+Shift+P"
    pa_layout = True
    workspace = {"status": True, "details": True, "page": "Network", "network": "both"}
    settings_title = "PA View"

    def map_codes(self, window):
        return map_codes(window) if window.model else None

    def device_menu(self, window, device, menu):
        if device["kind"] in topology.AUDIO_KINDS:
            menu.addAction("Set Cable Tape…", lambda: set_cable_tape(window, device["id"]))

    def details_rows(self, window, device):
        """An amplifier whose name matches none of the company's amp name formats: why it has
        no cable colors, with examples of the formats for its zone."""
        from html import escape
        profile = naming(window)
        name = device.get("original_name") or device["name"]
        if not profile or not (device.get("unica") or device.get("role") == "Amplifier") or \
                any(m in amp_tapes(window) for m in device.get("macs") or []) or \
                colorcode.amp_label(name, profile) is not None:
            return []
        examples = colorcode.name_examples(name, profile)
        like = " (for example %s)" % ", ".join(examples[:3]) if examples else ""
        return [("Amp Names", escape(
            "Name matches no amp name format%s, so it has no cable colors. Rename it, or use "
            "Set Cable Tape…" % like))]

    def settings_page(self, dialog, form):
        from ..gui.colorpage import ColorCodePage
        dialog.color = ColorCodePage(dialog, form, dialog.prefs.get("color_code") or "",
                                     dialog.prefs)

    def settings_restore(self, dialog):
        dialog.color.restore()

    def settings_values(self, dialog):
        return {"pa_view": dialog.color.pa_view.isChecked(),
                "color_code": json.dumps(dialog.color.values())}
