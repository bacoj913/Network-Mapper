# The built-in Dante ↔ Milan / AVB bridge (beta)

Dante and Milan devices cannot exchange audio directly:

- Dante's own audio transport is proprietary to Audinate.
- Milan streams use IEEE 1722 over AVB.

At present, connecting them requires a hardware bridge. This page describes the plan for
performing this function on the computer running Network Mapper.

**Location:** turn on **Settings → Beta → Enable beta features** and **Enable the Dante ↔ Milan bridge**, then open **View → Dante ↔ Milan Bridge**.

```
 Dante devices ──AES67──▶ ┌───────────────┐ ──AAF (Milan talker streams)──▶ Milan listeners
 (AES67 mode)  ◀──AES67── │    bridge     │ ◀──AAF (Milan listener streams)── Milan talkers
                          │ this computer │
                          └───────────────┘
        PTPv2 (Dante's clock)    resampling    gPTP (AVB's clock)
```

## The Dante side: AES67

Dante devices also support **AES67**, the open standard, once AES67 mode is enabled in Dante
Controller (**Device View → AES67 Config**, followed by a reboot). This provides the bridge
with a standard input and output path that requires no Audinate licence:

- **From Dante to the bridge:** Dante devices send AES67 multicast streams, which the bridge
  receives.
- **From the bridge to Dante:** the bridge sends AES67 streams and announces them over SAP.
  Dante Controller lists these streams, and Dante devices subscribe to them as they would to
  any other transmitter.

AES67 imposes the following requirements:

- L24 audio;
- 1 ms packets;
- a maximum of 8 channels per stream;
- multicast in 239.69.x.x (Dante's range);
- timing from PTPv2 (IEEE 1588-2008).

## The Milan side

The bridge is an ATDECC entity (IEEE 1722.1), named after the bridge:

- **Output streams:** one talker stream for every 8 channels sent to Milan.
- **Input streams:** one listener stream for every 8 channels received from Milan.
- **Format:** Milan's base format: AAF with 8 channels, 32-bit samples carrying 24 bits, at 48
  or 96 kHz.
- **Timing:** 8000 packets per second (SR class A), clocked by gPTP (IEEE 802.1AS).

Hive and Milan Manager then recognize the bridge as an additional Milan device and connect it
like any other.

## Clock synchronization

Dante's clock (PTPv2 in AES67 mode) and AVB's clock (gPTP) are independent. Each side's audio
runs at the 48 kHz of *its own* clock, and the two clocks drift apart by several parts per
million. This can be addressed in two ways:

- **Asynchronous resampling (the general case).** The audio passing between the two sides is
  resampled. The bridge measures the offset between the two clocks, and a high-quality
  asynchronous sample rate converter (ASRC) tracks the drift. This adds some latency (several
  milliseconds) and processing load.
- **A single clock (where this can be arranged).** If the PTP leader and the gPTP grandmaster
  follow the same reference, the bridge can pass audio through directly. A future check will
  be able to determine whether this is the case.

## Current status (groundwork)

| Part | Location | Status |
|---|---|---|
| Settings and channel map (name, rate, channels in each direction, AES67 addresses) | `dante_mapper/bridge/config.py` | Complete, tested |
| AES67 SDP (write and read), SAP announce and delete, RTP with L24 audio | `dante_mapper/bridge/aes67.py` | Complete, tested |
| Milan entity model, ADP advertisement, AAF audio packets, VLAN-tagged frames | `dante_mapper/bridge/milan.py` | Complete, tested |
| Readiness checklist from the scan | `dante_mapper/bridge/readiness.py` | Complete, tested |
| The Bridge window (Beta only) | `dante_mapper/gui/bridgewindow.py` | Complete |

The readiness checklist covers:

- whether device changes are permitted;
- the bridge's settings;
- Dante devices and their PTP leader;
- the sample rate;
- AES67 mode;
- Milan devices and the gPTP grandmaster;
- raw Ethernet access.

It also lists the parts that remain to be implemented.

**No packets are sent yet.** An entity that advertises itself but does not respond to
controllers would confuse Hive and Milan Manager, so **Start** remains disabled until the steps
below are complete.

## Remaining work, in order

1. **Milan entity.** Respond to AECP (READ_DESCRIPTOR for the entity, configuration, streams,
   audio unit and clock domain; GET_COUNTERS; IDENTIFY) and ACMP (connecting and disconnecting
   streams). Then begin sending ADP advertisements. Test against the existing `fake_avb`
   loopback entity (`tests/fake_avb.py`), then against Hive.
2. **gPTP.** Follow the AVB grandmaster (802.1AS: Sync, Follow_Up, path delay). On macOS, this
   may rely on the system's own AVB stack (Audio MIDI Setup → Network Device Browser).
3. **MSRP.** Reserve bandwidth for the bridge's talker streams, and register for the streams it
   listens to.
4. **AES67 receive and send.** Join the Dante devices' multicast streams; send the bridge's own
   streams with SAP announcements; follow PTPv2.
5. **Audio engine.** Buffers between the two sides, the resampler, latency settings, and
   counters for late or lost packets (reported in the Log, as other devices' errors are).
6. **Map integration.** The bridge as a device in its own right, with its streams on the Flows
   and Connections pages, so that routing to and from it works as for any other device.
