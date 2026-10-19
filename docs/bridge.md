# The built-in Dante ↔ Milan / AVB bridge (beta)

Dante and Milan devices can't hear each other:

- Dante's own audio transport belongs to Audinate.
- Milan streams are IEEE 1722 on AVB.

Today, connecting them takes a hardware bridge. This page is the plan for doing it on the
computer running Network Mapper.

**Where to find it:** turn on **Settings → Beta → Turn on beta features** and **Dante ↔ Milan
Bridge**, then open **View → Dante ↔ Milan Bridge**.

```
 Dante devices ──AES67──▶ ┌───────────────┐ ──AAF (Milan talker streams)──▶ Milan listeners
 (AES67 mode)  ◀──AES67── │    bridge     │ ◀──AAF (Milan listener streams)── Milan talkers
                          │ this computer │
                          └───────────────┘
        PTPv2 (Dante's clock)    resampling    gPTP (AVB's clock)
```

## The Dante side: AES67

Dante devices also speak **AES67**, the open standard, once AES67 mode is turned on in Dante
Controller (**Device View → AES67 Config**, then a reboot). That gives the bridge a standard
way in and out, with no Audinate licence:

- **Dante to the bridge:** Dante devices send AES67 multicast streams, and the bridge receives
  them.
- **The bridge to Dante:** the bridge sends AES67 streams and announces them over SAP. Dante
  Controller lists them, and Dante devices subscribe to them like any other transmitter.

The rules AES67 brings:

- L24 audio;
- 1 ms packets;
- at most 8 channels a stream;
- multicast in 239.69.x.x (Dante's range);
- timing from PTPv2 (IEEE 1588-2008).

## The Milan side

The bridge is an ATDECC entity (IEEE 1722.1), named after the bridge:

- **Streams out:** a talker stream for every 8 channels going to Milan.
- **Streams in:** a listener stream for every 8 channels coming from Milan.
- **Format:** Milan's base format: AAF with 8 channels, 32-bit samples carrying 24 bits, at 48
  or 96 kHz.
- **Timing:** 8000 packets a second (SR class A), clocked by gPTP (IEEE 802.1AS).

Hive and Milan Manager then see the bridge as one more Milan device, and connect it like any
other.

## The hard part: two clocks

Dante's clock (PTPv2 in AES67 mode) and AVB's clock (gPTP) are separate. Each side's audio runs
at *its own* clock's 48 kHz, and the two drift apart by a few parts per million. There are two
ways to deal with that:

- **Asynchronous resampling (the general case).** The audio crossing over is resampled. The
  bridge measures how far apart the two clocks are, and a high-quality resampler (ASRC) follows
  the drift. This costs some latency (a few milliseconds) and processing.
- **One clock (when it can be arranged).** If the PTP leader and the gPTP grandmaster follow the
  same reference, the bridge can pass audio straight through. A future check can tell whether
  they do.

## Built so far (groundwork)

| Part | Where | State |
|---|---|---|
| Settings and channel map (name, rate, channels each way, AES67 addresses) | `dante_mapper/bridge/config.py` | Done, tested |
| AES67 SDP (write and read), SAP announce and delete, RTP with L24 audio | `dante_mapper/bridge/aes67.py` | Done, tested |
| Milan entity model, ADP advertisement, AAF audio packets, VLAN-tagged frames | `dante_mapper/bridge/milan.py` | Done, tested |
| Readiness checklist from the scan | `dante_mapper/bridge/readiness.py` | Done, tested |
| The Bridge window (Beta only) | `dante_mapper/gui/bridgewindow.py` | Done |

The readiness checklist covers:

- changing devices allowed;
- the bridge's settings;
- Dante devices and their PTP leader;
- the sample rate;
- AES67 mode;
- Milan devices and the gPTP grandmaster;
- raw Ethernet access.

It also lists the parts still to come.

**Nothing is sent yet.** An entity that advertises itself but doesn't answer controllers would
confuse Hive and Milan Manager, so **Start** stays off until the steps below are done.

## Still to come, in order

1. **Milan entity.** Answer AECP (READ_DESCRIPTOR for the entity, configuration, streams, audio
   unit and clock domain; GET_COUNTERS; IDENTIFY) and ACMP (connect and disconnect streams).
   Then send ADP for real. Test against the existing `fake_avb` loopback entity
   (`tests/fake_avb.py`), then Hive.
2. **gPTP.** Follow the AVB grandmaster (802.1AS: Sync, Follow_Up, path delay). On macOS this
   may lean on the system's own AVB stack (Audio MIDI Setup → Network Device Browser).
3. **MSRP.** Reserve bandwidth for the bridge's talker streams, and register to hear the ones
   it listens to.
4. **AES67 receive and send.** Join the Dante devices' multicast streams; send the bridge's own
   with SAP announcements; follow PTPv2.
5. **Audio engine.** Buffers between the two sides, the resampler, latency settings, and
   counters for late or lost packets (reported in the Log, like other devices' errors).
6. **On the map.** The bridge as a device of its own, with its streams on the Flows and
   Connections pages, so routing to and from it works like any other device.
