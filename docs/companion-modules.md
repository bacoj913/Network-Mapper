# Companion modules: what each one reaches

Bitfocus Companion modules (MIT licensed) used as references for monitoring and controlling
devices: which products each covers, how it reaches them, and what it reads and sets. They
are the starting point for the plugin work (Companion modules hosted by the app) and the
Monitor tab. Copies are kept outside the repository; each is at
`https://github.com/bitfocus/companion-module-<name>`.

"Reads" are values a module can monitor (its variables and feedbacks); "Sets" are its
actions. The app reads devices only, unless control is added on purpose.

## Wireless microphones and in-ear monitors

| Module | Products | Connection | Reads | Sets |
|---|---|---|---|---|
| shure-wireless | ULX-D, QLX-D, SLX-D, Axient Digital (AD4D, AD4Q) | TCP 2202 (Shure command strings) | per channel: name, frequency, audio level, RF level, transmitter battery, mute | name, mute, gain, frequency, flash |
| shure-ulxd | ULX-D, QLX-D, SLX-D, Axient Digital | TCP 2202 | as shure-wireless (older module) | as shure-wireless |
| shure-psm1000 | PSM1000 | TCP 2202 | channel name, RF level and mute, audio mode | name, input level, frequency, RF power, RF mute, audio mode |
| shure-mxw | Microflex Wireless (MXW) | TCP 2202 | channel status, battery | mute, levels |
| shure-mxcw | Microflex Complete Wireless | TCP 2202 | units, battery, mic status | mic on/off, levels |
| shure-chargers | SBRC, SBC220/240/441/840M | TCP | battery charge per bay | none listed |
| sennheiser-ewdx | EW-DX EM2, EM2 Dante, EM4; CHG70N, CHG70N-C chargers | UDP (SSC v1; firmware 4.0+: Legacy Mode on in WSM) | per channel: battery or runtime, name, frequency, RSQI, AF peak, warnings, encryption | channel settings |
| sennheiser-digital6000 | EM 6000, EM 6000 Dante, L 6000 | UDP (Sennheiser Sound Control Protocol) | RF meters (A/B), LQI, receiver status | antenna booster, output level, bank and channel, frequency, encryption, mute, name, identify |
| sennheiser-evolutionwireless | Evolution Wireless (ew G4), SR 2000 IEM, SR 2050 IEM | Media Control Protocol (UDP) | channel status | channel settings |
| sennheiser-spectera | Spectera base station and mobile devices | HTTP (password) | per device: name, battery, RF, audio interfaces | RF frequency, audio inputs and outputs (with confirmation) |

## Intercom

| Module | Products | Connection | Reads | Sets |
|---|---|---|---|---|
| clearcom-freespeakii | FreeSpeak II base (FSII-BASE-II) | HTTP 80 (no login) | beltpacks, roles, channels | roles, keys |
| clearcom-rest | Arcadia, Edge (stations with the REST API) | HTTP (CCM REST, admin password) | stations, channels | roles, keys |
| clearcom-station-ic | Station-IC (software, on the same computer) | WebSocket (127.0.0.1:16000) | station state | keys, levels |
| riedel-rrcs | Artist (RRCS gateway) | XML-RPC 8193 | ports, conferences, IFBs, groups, keys | crosspoints, conferences, IFBs, keys, gains |
| riedel-smartpanel | SmartPanel RSP-1216HL, RSP-1232HL | WebSocket (`ws://PANEL/websocket`) | interfaces, health, alarms, PTP, Artist connection | network settings, identify, reboot |
| riedel-mediornet | MediorNet | (see module) | routing | routing |
| greengo-intercom | Green-GO (with its OSC remote script) | OSC | channels: talk, call, cue, levels | talk, call, levels |

## Amplifiers and processors

| Module | Products | Connection | Reads | Sets |
|---|---|---|---|---|
| lacoustics-amplifiers | LA1.16i, LA7.16i, LA7.16, LA12X, LA4X, LA2Xi, LA8, LA4, LC16D, LS10, P1 (firmware 2.16+) | HTTP REST | AVDECC lock and entity ID, clock lock and status, output state | output delay, gain, mute, polarity; power; reboot |
| dbaudiotechnik-amps | 5D, 10D, 30D, 40D, D20, D40, D80 | AES70 (OCA) | channel state, mute, levels | mute, gain, power |
| dbaudiotechnik-dsp | DS100, DS100M | OSC | sound object positions, matrix | positions, matrix, mutes |
| powersoft-amplifiers | Powersoft amplifiers | UDP (feedback on 1234) | power, mutes, alarms | standby, mute |
| nexo-nxamp | NXAMP | TCP | state | mute, levels |
| lea-amplifier | LEA amplifiers | WebSocket | state | mute, levels |

## Switches and network

| Module | Products | Connection | Reads | Sets |
|---|---|---|---|---|
| netgear-avline | M4250, M4300, M4350, M4500 (AV Line) | HTTP REST (admin login) | per port: PoE, enabled, VLAN, link | PoE, port enable, port VLAN, save configuration, reboot |
| luminex-gigacore | GigaCore Gen 2 (10i, 10t, 16i, 16t, 18t, 20t, 30i, O26-I, S30-I) firmware 1.2.0+; Gen 1 (10, 12, 14R, 16Xt, 16RFO, 26i) firmware 3.0.2+ | WebSocket | ports, groups (VLANs), PoE | groups, PoE, profiles |
| luminex-luminode | LumiNode, LumiCore (firmware 2.5.0+) | HTTP / WebSocket (password if set) | process blocks, DMX / RDM | identify, reboot, profiles, play |
| ubiquiti-unifi | UniFi switches, through the UniFi controller | HTTPS 8443 (controller login) | port PoE | PoE mode, PoE power cycle |

## Dante and other audio

| Module | Products | Connection | Reads | Sets |
|---|---|---|---|---|
| audinate-dantecontroller | Dante devices | UDP (Dante control) | devices, subscriptions | subscriptions |
| audinate-dante-ddm | Dante Domain Manager | HTTP (GraphQL) | domains, devices | subscriptions |
| yamaha-rcp | Yamaha consoles (RCP) | TCP | console parameters | console parameters |
| focusrite-mp8r | Focusrite RedNet MP8R | TCP | preamp settings | gain, phantom power, pad |
| shure-ani4in | ANI4IN, ANI4IN-BLOCK, ANI4IN-XLR | TCP 2202 | channel levels, mute | gain, mute |
| shure-mxa910, shure-dca901, shure-p300, shure-mxn5, shure-scm820, shure-dis-ccu | MXA910, MXA920, DCA901, IntelliMix P300, MXN-5, SCM820, DIS CCU | TCP 2202 (DIS CCU: 3142) | levels, mutes, mic states | mutes, levels, presets |
| hive-beebox | Hive Beeblade, Beebox, Beehive, Nucleus; older Player 1–4 (media servers) | HTTP | playback state | playback |

## Video conferencing

| Module | Products | Connection |
|---|---|---|
| cisco-roomos, cisco-webex | Cisco RoomOS codecs (Room Kit, Board) | WebSocket / SSH (xAPI) |
| cisco-cms | Cisco Meeting Server | (see module) |

## Notes

- shure-dis-ccu and cisco-cms are older modules: no `companion/manifest.json`, only
  `package.json`.

- **RMS:** no module of that name among Bitfocus's bundled modules.
