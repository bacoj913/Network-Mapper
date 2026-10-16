"""What a Dante or Milan / AVB device is: console, stagebox, amplifier, wireless receiver, …

Matched on what the device reports: its maker and model (Dante's mDNS TXT "mf" and "model",
or the AVB entity's) and its name. The list covers the gear common on shows and in
installations; anything else keeps its plain maker and model.

Audinate's own products report short model codes (an AVIO adapter, Dante Virtual Soundcard);
those also get their product name.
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
RULES = [
    # Consoles
    (r"yamaha", r"\b(cl[135]|ql[15]|tf[135]|tf-?rack|rivage|pm\d+|dm7|dm3|cs-r\d|dsp-r\d)\b",
     "Console"),
    (r"allen|a&h|heath", r"\b(dlive|sq-?[567]|avantis|dm\d{2}|c\d{4}|ahm|ilive)\b", "Console"),
    (r"digico", r"\b(sd\d+|quantum|s21|s31|q\d+)\b", "Console"),
    (r"midas", r"\b(pro\d|hd96|heritage)\b", "Console"),
    (r"soundcraft", r"\b(vi\d+|vi\s?series|si)\b", "Console"),
    (r"avid", r"\b(s6l|venue|e6l)\b", "Console"),
    (r"solid state|ssl", r"\b(live|l\d{3}|system t)\b", "Console"),
    (r"lawo", r"\b(mc2|mc\d+|diamond|crystal)\b", "Console"),
    # Stageboxes and I/O
    (r"yamaha", r"\b(rio\d+|ri8|ro8|rpio|tio\d+|rsio|ri8-d|ro8-d|rup8)\b", "Stagebox / I/O"),
    (r"allen|a&h|heath", r"\b(dx\d+|gx\d+|ar\d+|ab\d+|dt\d+|dx168|dx32)\b", "Stagebox / I/O"),
    (r"digico", r"\b(sd-?rack|d2-?rack|sd-?mini|orange box|mini-?rack)\b", "Stagebox / I/O"),
    (r"focusrite", r"\b(a16r|a8r|mp8r|d16r|d64r|hd32r|d16|a16|x2p|am2|rednet [0-9]|r1)\b",
     "Stagebox / I/O"),
    (r"direct ?out|ferrofish|appsys|ross|riedel", r"\b(prodigy|exbox|a32|pulse|mediornet)\b",
     "Stagebox / I/O"),
    (r"glensound", r"", "Stagebox / I/O"),
    # Amplifiers (Powersoft is found by its own discovery too)
    (r"powersoft", r"", "Amplifier"),
    (r"lab\.?\s?gruppen", r"", "Amplifier"),
    (r"crown|harman", r"\b(dci|i-?tech|cdi|xti)\b", "Amplifier"),
    (r"d&b|d ?& ?b|dbaudio", r"\b(d\d+|\d+d|30d|40d|d80|d20|d40)\b", "Amplifier"),
    (r"l-?acoustics", r"\b(la\d+|la\d+x|la7\.16|la12x|la4x)\b", "Amplifier"),
    (r"qsc", r"\b(cxd|pld|dpa|cx-q|spa)", "Amplifier"),
    (r"yamaha", r"\b(pc\d+-?d|xmv\d+|px\d+|ma2030)\b", "Amplifier"),
    (r"bose", r"\b(powermatch|powershare|pm\d+|ps\d+)\b", "Amplifier"),
    (r"linea research|dynacord|crest|camco|mc2|lea professional|ashly", r"", "Amplifier"),
    # Wireless
    (r"shure", r"\b(ulxd\w*|qlxd\w*|slxd\w*|ad4\w*|axient|ad600|ulx-d)", "Wireless receiver"),
    (r"sennheiser", r"\b(ew-?dx|ew-?d|em ?\d+|6000|em6000|em9046|spectera|speechline)\b",
     "Wireless receiver"),
    (r"audio-?technica", r"\b(atw|3000|5000|atw-?r)", "Wireless receiver"),
    (r"lectrosonics|wisycom|sony|zaxcom", r"", "Wireless receiver"),
    # Microphones and conferencing
    (r"shure", r"\b(mxa\d+|mxw|mxn|mxcw|ani\d+)\b", "Microphone"),
    (r"sennheiser", r"\b(teamconnect|tcc ?2|tcc ?m)\b", "Microphone"),
    (r"audio-?technica", r"\b(atnd|es9|atuc)\b", "Microphone"),
    (r"", r"\b(ceiling mic|mic array|microphone)\b", "Microphone"),
    # Processors
    (r"qsc", r"\b(core|q-?sys|i/o-?frame|qio)\b", "DSP / processor"),
    (r"biamp", r"\b(tesira|forte|server)\b", "DSP / processor"),
    (r"bss|harman", r"\b(soundweb|blu-?\d+)\b", "DSP / processor"),
    (r"symetrix|xilica|attero|lake|galileo|meyer", r"\b(prism|radius|edge|solaris|neutrino|"
     r"galaxy|lm ?\d+|lake)\b", "DSP / processor"),
    (r"yamaha", r"\b(mrx|dme|mtx)\b", "DSP / processor"),
    (r"l-?acoustics", r"\b(p1|lm44)\b", "DSP / processor"),
    (r"d&b|d ?& ?b|dbaudio", r"\b(ds10|ds100|ds20)\b", "DSP / processor"),
    # Intercom
    (r"riedel", r"\b(bolero|artist|smartpanel|1200|2300)\b", "Intercom"),
    (r"clear-?com", r"", "Intercom"),
    (r"green-?go|unity|pliant|asl", r"", "Intercom"),
    # Loudspeakers and ceiling speakers
    (r"genelec|atlas|fohhn|tannoy|k-?array", r"", "Loudspeaker"),
    (r"bose", r"\b(edgemax|arenamatch|designmax)\b", "Loudspeaker"),
    (r"", r"\b(ceiling speaker|speaker|loudspeaker|soundbar)\b", "Loudspeaker"),
    # Recording, interfaces, computers
    (r"joeco|tascam|sound devices|merging|jo-?co", r"", "Recorder / interface"),
    (r"focusrite", r"\b(pcie|pcier|rednet pcie|red \d+)\b", "Audio interface"),
    (r"rme|motu|universal audio|presonus|antelope", r"", "Audio interface"),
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
    for maker_pattern, model_pattern, kind in RULES:
        if maker_pattern and not re.search(maker_pattern, maker):
            continue
        if model_pattern and not re.search(model_pattern, text):
            continue
        if not maker_pattern and not model_pattern:
            continue
        return kind, None
    # Names say a lot on show networks: "STAGEBOX-1", "FOH-CONSOLE", "AMP-L", "IEM-RX".
    for pattern, kind in ((r"console|desk|foh|mon(itor)?[- ]?desk", "Console"),
                          (r"stage ?box|rack|i/o|\bio\b", "Stagebox / I/O"),
                          (r"\bamp|amplifier", "Amplifier"),
                          (r"wireless|\brx\b|receiver|ulxd|qlxd|ew-?d", "Wireless receiver"),
                          (r"record|playback|\bpc\b|laptop|mac", "Computer")):
        if re.search(pattern, name):
            return kind, None
    return None, None
