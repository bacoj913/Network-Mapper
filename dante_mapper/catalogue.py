"""What a Dante or Milan / AVB device is: console, stagebox, amplifier, wireless receiver, …

Devices are matched on what they report: the manufacturer and model (Dante's mDNS TXT "mf" and
"model", or the AVB entity's) and the device name. The list covers equipment common in live
production and installations; any other device keeps its reported manufacturer and model.

Audinate's own products report short model codes (an AVIO adapter, Dante Virtual Soundcard);
these are also given their product name.
"""

import re

# Audinate model codes and names -> (type, product name)
AUDINATE = [
    (r"^(dvs|dante virtual soundcard)", ("Computer", "Dante Virtual Soundcard")),
    (r"^(via|dante via)", ("Computer", "Dante Via")),
    (r"^(dcs|dante connect)", ("Computer", "Dante Connect")),
    (r"^(dante studio|dstudio)", ("Computer", "Dante Studio")),
    (r"usb", ("Adapter", "AVIO USB")),
    (r"(bt|bluetooth)", ("Adapter", "AVIO Bluetooth")),
    (r"aes", ("Adapter", "AVIO AES3")),
    (r"(ai2|analog.?in)", ("Adapter", "AVIO Analog Input")),
    (r"(ao2|analog.?out)", ("Adapter", "AVIO Analog Output")),
    (r"(aio|2x2)", ("Adapter", "AVIO Analog 2x2")),
    (r"(avio|^dio)", ("Adapter", "AVIO adapter")),
    (r"(ultimo|brooklyn|broadway|hc|pcie)", ("Audio interface", None)),
]

# (maker pattern, model-or-name pattern, type). The first match wins; "" matches anything.
# Dante devices report their manufacturer and model in mDNS; Milan / AVB devices report them
# in their entity model (read by the AVB scan); otherwise the manufacturer is the MAC's
# registered owner.
YAMAHA = r"yamaha"
L_ACOUSTICS = r"l-?\s?acoustics"
D_AND_B = r"d\s?&\s?b|d\s?and\s?b|dbaudio|audiotechnik"
FOCUSRITE = r"focusrite"
RULES = [
    # --- Yamaha (Dante) --------------------------------------------------------------------
    (YAMAHA, r"\b(cl[135]|ql[15]|tf[135]|tf-?rack|rivage|pm\d+|dm7|dm3|cs-r\d+|dsp-r\d+|"
     r"dsp-rx)", "Console"),
    (YAMAHA, r"\b(rio\d+|ri8|ro8|rpio\d*|tio\d+|rsio\d*|ruio\d*|rup8|ri8-d|ro8-d)",
     "Stagebox / I/O"),
    (YAMAHA, r"\b(pc\d+-?di?|pc-d|xmv\d+|xmv\d+-d|ma2030|pa2030)", "Amplifier"),
    (YAMAHA, r"\b(mrx\d*|dme\d*|mtx\d*|vxc|qmx)", "DSP / processor"),
    (YAMAHA, r"\b(adecia|rm-c[gr]|rm-tt|rm-wap|rm-cr)", "Microphone"),
    (YAMAHA, r"\b(dzr\d*|dxs\d*|vxl\d*|vxc\d*f?|dzr-d|dxs-xlf-d)", "Loudspeaker"),
    (YAMAHA, r"\b(ny64-d|my16|dante-my16|hy144|hy256|ny64)", "Console card"),
    (YAMAHA, r"\b(ur\w*-?d|steinberg|nuendo)", "Audio interface"),
    # --- L-Acoustics (Milan / AVB) ---------------------------------------------------------
    (L_ACOUSTICS, r"\b(la\d+(\.\d+)?x?i?|la-?rak\w*|la4x|la8|la12x|la7\.16i?|la2xi)",
     "Amplifier"),
    (L_ACOUSTICS, r"\b(p1|lm44|l-?isa|processor)", "DSP / processor"),
    (L_ACOUSTICS, r"\b(ls10)", "Network switch"),
    (L_ACOUSTICS, r"", "Amplifier"),  # most L-Acoustics devices on a network are amplifiers
    # --- d&b audiotechnik (Dante and Milan) ------------------------------------------------
    (D_AND_B, r"\b(ds10|ds100|ds20|ds-?\d+|soundscape|en-?scene)", "DSP / processor"),
    (D_AND_B, r"\b(d\d+|\d+d|d80|d40|d20|d12|d6|10d|30d|40d|5d)\b", "Amplifier"),
    (D_AND_B, r"", "Amplifier"),
    # --- Focusrite (RedNet, Red: Dante) ----------------------------------------------------
    (FOCUSRITE, r"\b(pcie(r|nx)?|rednet pcie\w*|red ?\d+\s?(pre|line)|red ?16line|"
     r"red ?8pre|red ?4pre)", "Audio interface"),
    (FOCUSRITE, r"\b(a16r|a8r|mp8r|d16r|d64r|hd32r|d16|a16|x2p|am2|r1|mp1|"
     r"rednet ?[0-9]+|rednet)", "Stagebox / I/O"),
    (FOCUSRITE, r"", "Stagebox / I/O"),
    # --- Consoles --------------------------------------------------------------------------
    (r"allen|a&h|heath", r"\b(dlive|sq-?[567]|avantis|dm\d{2}|c\d{4}|ahm|ilive|qu-?\d+)\b",
     "Console"),
    (r"digico", r"\b(sd\d+|quantum|s21|s31|q\d+|t\b)", "Console"),
    (r"midas|behringer|music tribe", r"\b(pro\d|hd96|heritage|m32|x32|wing)\b", "Console"),
    (r"soundcraft", r"\b(vi\d+|vi\s?series|si)\b", "Console"),
    (r"avid", r"\b(s6l|venue|e6l)\b", "Console"),
    (r"solid state|ssl", r"\b(live|l\d{3}|system t)\b", "Console"),
    (r"lawo", r"\b(mc2|mc\d+|diamond|crystal)\b", "Console"),
    (r"calrec", r"", "Console"),
    (r"presonus", r"\b(studiolive|sl\d+|32r|32sx|32sc|64s)\b", "Console"),
    (r"roland", r"\b(m-?5000|m-?\d{3}|v-?mixer)", "Console"),
    # --- Stageboxes and I/O ----------------------------------------------------------------
    (r"allen|a&h|heath", r"\b(dx\d+|gx\d+|ar\d+|ab\d+|dt\d+|dx168|dx32)\b", "Stagebox / I/O"),
    (r"digico", r"\b(sd-?rack|d2-?rack|sd-?mini|orange box|mini-?rack)\b", "Stagebox / I/O"),
    (r"midas|behringer|music tribe", r"\b(dl\d+|s16|s32|sd\d+|dn32|dn9680)", "Stagebox / I/O"),
    (r"avid", r"\b(stage ?\d+|mtrx|pro ?mon)", "Stagebox / I/O"),
    (r"presonus", r"\b(nsb|ns\d+)", "Stagebox / I/O"),
    (r"direct ?out|ferrofish|appsys|ross|riedel", r"\b(prodigy|exbox|a32|pulse|mediornet)\b",
     "Stagebox / I/O"),
    (r"glensound|sonifex|studio technologies", r"", "Stagebox / I/O"),
    # --- Amplifiers (Powersoft is also found by its own discovery) ---------------------------
    (r"powersoft", r"", "Amplifier"),
    (r"lab\.?\s?gruppen", r"", "Amplifier"),
    (r"crown|harman", r"\b(dci|i-?tech|cdi|xti)\b", "Amplifier"),
    (r"adamson", r"", "Amplifier"),  # CS7p, CS10 and the like (Milan)
    (r"coda", r"\b(linus|lf)\w*", "Amplifier"),
    (r"meyer", r"\b(mdm|ultra|panther|leopard|lyon|lina|ula|2100)", "Loudspeaker"),
    (r"qsc", r"\b(cxd|pld|dpa|cx-q|spa)", "Amplifier"),
    (r"bose", r"\b(powermatch|powershare|pm\d+|ps\d+)\b", "Amplifier"),
    (r"nexo", r"\b(nxamp|dtd)", "Amplifier"),
    (r"martin audio|outline|rcf|electro-?voice", r"\b(ik\d+|ia\d+|dsp|tg-?\d+|amp)",
     "Amplifier"),
    (r"linea research|dynacord|crest|camco|mc2|lea professional|ashly", r"", "Amplifier"),
    # --- Wireless --------------------------------------------------------------------------
    (r"shure", r"\b(ulxd\w*|qlxd\w*|slxd\w*|ad4\w*|axient|ad600|ulx-d)", "Wireless receiver"),
    (r"sennheiser", r"\b(ew-?dx|ew-?d|em ?\d+|6000|em6000|em9046|spectera|speechline)\b",
     "Wireless receiver"),
    (r"audio-?technica", r"\b(atw|3000|5000|atw-?r)", "Wireless receiver"),
    (r"lectrosonics|wisycom|sony|zaxcom", r"", "Wireless receiver"),
    # --- Microphones and conferencing -------------------------------------------------------
    (r"shure", r"\b(mxa\d+|mxw|mxn|mxcw|ani\d+|p300|imx)", "Microphone"),
    (r"sennheiser", r"\b(teamconnect|tcc ?2|tcc ?m)\b", "Microphone"),
    (r"audio-?technica", r"\b(atnd|es9|atuc)\b", "Microphone"),
    (r"clearone", r"", "Microphone"),
    (r"", r"\b(ceiling mic|mic array|microphone)\b", "Microphone"),
    # --- Processors ------------------------------------------------------------------------
    (r"qsc", r"\b(core|q-?sys|i/o-?frame|qio)\b", "DSP / processor"),
    (r"biamp", r"\b(tesira|forte|server|parl[eé])\b", "DSP / processor"),
    (r"bss|harman", r"\b(soundweb|blu-?\d+)\b", "DSP / processor"),
    (r"meyer", r"\b(galaxy|spacemap|d-?mitri|compass)", "DSP / processor"),
    (r"symetrix|xilica|attero|lake|galileo", r"\b(prism|radius|edge|solaris|neutrino|"
     r"galaxy|lm ?\d+|lake)\b", "DSP / processor"),
    (r"symetrix|xilica|attero|ateis", r"", "DSP / processor"),
    # --- Intercom --------------------------------------------------------------------------
    (r"riedel", r"\b(bolero|artist|smartpanel|1200|2300)\b", "Intercom"),
    (r"clear-?com", r"", "Intercom"),
    (r"green-?go|unity intercom|pliant|\basl\b|\brts\b|bosch", r"", "Intercom"),
    # --- Loudspeakers and ceiling speakers ---------------------------------------------------
    (r"genelec|atlas|fohhn|tannoy|k-?array|jbl", r"", "Loudspeaker"),
    (r"bose", r"\b(edgemax|arenamatch|designmax)\b", "Loudspeaker"),
    (r"", r"\b(ceiling speaker|speaker|loudspeaker|soundbar)\b", "Loudspeaker"),
    # --- Recording, interfaces, computers -----------------------------------------------------
    (r"joeco|tascam|sound devices|merging|jo-?co", r"", "Recorder / interface"),
    (r"\brme\b", r"\b(m-?32|m-?1610|m-?16|12mic|digiface|avb ?tool|madiface|hdspe|fireface)",
     "Audio interface"),
    (r"\brme\b|motu|universal audio|presonus|antelope|digigram|apogee", r"", "Audio interface"),
    (r"apple", r"", "Computer"),
]


def identify(device):
    """(type, product name or None) for an audio device, or (None, None)."""
    maker = (device.get("manufacturer") or "").lower()
    model = (device.get("model") or "").lower()
    name = (device.get("name") or "").lower()
    if "audinate" in maker:
        for pattern, (kind, product) in AUDINATE:
            if re.search(pattern, model) or (not model and re.search(pattern, name)):
                return kind, product
    text = " ".join(x for x in (model, name) if x)
    # A rule needs at least one pattern; an empty pattern matches anything.
    for maker_pattern, model_pattern, kind in RULES:
        if maker_pattern and not re.search(maker_pattern, maker):
            continue
        if model_pattern and not re.search(model_pattern, text):
            continue
        if not maker_pattern and not model_pattern:
            continue
        return kind, None
    # Device names are informative on show networks: "STAGEBOX-1", "FOH-CONSOLE", "AMP-L", "IEM-RX".
    for pattern, kind in ((r"console|desk|foh|mon(itor)?[- ]?desk", "Console"),
                          (r"stage ?box|rack|i/o|\bio\b", "Stagebox / I/O"),
                          (r"\bamp|amplifier", "Amplifier"),
                          (r"wireless|\brx\b|receiver|ulxd|qlxd|ew-?d", "Wireless receiver"),
                          (r"record|playback|\bpc\b|laptop|mac", "Computer")):
        if re.search(pattern, name):
            return kind, None
    return None, None
