# XOR profile: fan stage read from wrong byte on a second XOR unit (always shows stage 1)

**Version:** 2026.11.30b1, hardware profile **XOR**
**Connection:** Waveshare RS485 TO POE ETH (B), firmware V1.523, transparent TCP server, `socket://…:4196`
**Unit:** Paul Novus 300 with **TFT touch panel** and **XOR framing** (so XOR is not limited to LED panels). <!-- add: year, type plate / serial range, installed options -->
**Software versions** (panel *Information / Software-Versionen*, device type "novus 300"):
`SWZ.0015.B.2.9G`, `SWZ.0016.B.2.5F`, `ETA.0017.E.2.8M`, `ST0.0040.E.2.4E`
All component families are older than those of the CRC16 units in the README
(SWZ0024/0025, ETA0036, ST00064), which suggests XOR vs. CRC16 follows the controller/component generation
rather than the panel type. The version strings were not found as ASCII anywhere in the XOR bus captures.

## Summary
Reception works: `xor_frames_received` counts up and `xor_clock` matches real time.
However, `xor_fan_stage` always shows **1**. On this unit the stage is not at data offset 12
(`FAN_STAGE_OFFSET`) of the `04:00` page but at **payload bytes 1 and 8** (page byte = byte 0).
Byte 13 (the one the beta reads) is constantly `01` here.

## Addressing (notation `dd:tt` = destination address : frame type)
The first byte of every frame is the **destination**. Replies carry their **source** in payload byte 0.
| Address | Device (panel menu *Angeschlossene Geräte*) |
|---|---|
| `00` | broadcast (clock frame) |
| `01` | **master** (controller): all poll replies (`01:02 <src> …`) and page acks (`01:0f`) go to it |
| `02` | **TFT panel** (*Bedieneinheit*) |
| `04` | **fan slave** (*Lüfter-Slave*) |
| `05` | **defroster** |

How the roles were established:
- The master polls `dd:01` and each device replies `01:02 <own address> …`.
- When a test host answered the start-up scan at a free address, the master began polling it and sending it pages.
- The master's start-up dump to the panel contains a byte `0x36` = bits 1, 2, 4, 5, i.e. exactly the four devices the panel lists as connected.

So `01:04` is the **panel's command to the master**, and `01:02 04 06 xx` is the **fan slave's** status reply,
not the panel's.

## Labelled capture (passive, ~100 s, 46,290 bytes, 6,801 XOR frames, 0 discarded bytes)
Owner-confirmed action at the panel: **stage 2 → 1 → 2**.

| Bus clock | Master → fan slave `04:04` page `00` payload | Panel stage |
|---|---|---|
| 23:20:18 | `00 02 01 00 04 7f 00 00 02 00 c0 a8 00 01 01 00 00` | 2 |
| 23:20:54 | `00 01 01 00 04 7f 00 00 01 00 c0 a8 00 01 01 00 00` | 1 |
| 23:21:25 | `00 02 01 00 04 7f 00 00 02 00 c0 a8 00 01 01 00 00` | 2 |

A later capture confirms it again: owner switched **2 → 1** at the panel; at bus time 23:42:40 the panel sent
`01:04` page `00` `00 02 27 2a 17 00 0e 0c 1a 01 01 …` (23:42:39, stage 1) and unit page `00` changed to
`00 01 01 00 04 7f 00 00 01 …`. Three owner-confirmed stage changes in total.

The same value also appears in:
- **Clock frame `00:00`, payload byte 8**: `00 SS MM HH 00 DD MM YY <stage> 01` (BCD time), changes 2→1 at 23:20:55 and 1→2 at 23:21:26.
- **Panel frame `01:04` page `00`** at each button press (binary time + date, then stage):
  - `00 02 34 14 17 00 0e 0c 1a 01 01 …` → 23:20:52, 14.12.26, stage **1**
  - `00 02 17 15 17 00 0e 0c 1a 02 01 …` → 23:21:23, 14.12.26, stage **2**
  - each accompanied by `01:02` payload `82 10` (instead of the usual `02 10`).

## Frame statistics
| dest | type | len | count | meaning |
|---|---|---|---|---|
| 00 | 00 | 10 | 939 | clock broadcast from the master |
| 01 | 02 | 2 | 921 (`02 10`, 2× `82 10`) | panel → master poll reply |
| 01 | 02 | 3 | 1880 (`04 06 1d`, `05 01 00`) | fan slave / defroster → master poll replies |
| 01 | 04 | 17 | 2 | panel → master command |
| 01 | 0f | 0 | 128 | page ack → master |
| 02 | 01 | 0 | 921 | master polls panel |
| 02 | 03 | 2 | 2 (`00 10`) | master grants panel a write |
| 02 | 04 | 17 | 2 | master → panel page (counters) |
| 04 | 01 | 0 | 940 | master polls fan slave |
| 04 | 04 | 17 | 126 | master → fan slave pages |
| 05 | 01 | 0 | 940 | master polls defroster |

## Settings page `10` – confirmed against the panel
Panel menu *Information / Lüfterstufen* shows stage 1/2/3 = **38 / 55 / 74 %**, boost **45 min**, away **45 min**.
Page `10`: `10 26 37 4a 08 00 0e 00 0e 00 2d 2d 5a 02 64 01 00`
- bytes 1–3 `26 37 4a` = **38 / 55 / 74 %** (fan stage 1–3 percentages)
- bytes 10–11 `2d 2d` = **45 / 45 min** (boost / away duration)
- remaining bytes unknown

## Bypass page `20` – confirmed against the panel
Panel menu *Information / Bypass* shows upper threshold **21.0 °C**, lower threshold **13.0 °C**.
Page `20`: `20 d2 00 82 00 05 06 00 a4 5d 12 64 28 c8 00 00 11`
- bytes 1–2 `d2 00` = 210 → **21.0 °C** upper bypass threshold
- bytes 3–4 `82 00` = 130 → **13.0 °C** lower bypass threshold
- encoding: uint16 little-endian, 0.1 °C; remaining bytes unknown

## Operating-time counters – master → panel `02:04`, page `f0` (sent every ~60 s)
A 14-minute capture shows the frame once per minute, both counters advancing by exactly 1 minute each time.
Two frames 10 minutes apart:
```
23:21:03  f0 00 00 38 12 ab 00 0d 13 03 56 00 0d 00 00 7c 00
23:31:03  f0 00 00 06 13 ab 00 0d 1d 03 56 00 0d 00 00 7c 00
```
Decoded as 5-byte durations `[minute, hour, days lo, days hi, years]` (same layout as the CRC16 counters):
- bytes 3–7: 18:56 → **19:06**, 171 days, 13 years – counter A (+10 min)
- bytes 8–12: 3:19 → **3:29**, 86 days, 13 years – counter B (+10 min)
- bytes 13–16: `00 00 7c 00` = 124 days – unchanged, probably filter interval/remaining
**Confirmed against the panel** (*Information / Betriebsstunden*, photo at panel time 21:15):
total = 13 years, 171 days, 17:09 h; fan = 13 years, 86 days, 2:26 h.
→ **counter A (bytes 3–7) = total operating time**, **counter B (bytes 8–12) = fan operating time**.
(At bus time 23:21 the bus showed 18:56 / 3:19, i.e. +1:47 h total and +0:53 h fan within 2:06 h wall time,
consistent with the unit having been switched off for the RS-485 installation in between: the total counter
pauses while the unit is off, the fan counter additionally while the fans are not running.)

## All operating modes (labelled capture, cabled LAN, 300 s, 16,693 frames)
Owner switched at the panel: 1 → 2 → 3 → boost → auto → boost → 3 → 2 → 1 → minimum → 1 → standby → power on.
All 12 changes appear as panel command frames `01:04` page `00`; the mode byte (payload byte 9) maps as:

| Panel action | Command byte | Unit `04:04` p00 byte 1 / byte 8 | Clock bytes 8 / 9 |
|---|---|---|---|
| stage 1 / 2 / 3 | `01` / `02` / `03` | same / same | same / `01` |
| Stoßlüftung (boost) | `04` | `04` / `04` | `04` / `01` |
| Minimum | `05` | `05` / `05` | `05` / `01` |
| Automatik | `06` | `06` / `06` | `06` / `01` |
| Standby | `08` | `08` / last stage | `08` / `00` |
| Power on | `00` (last byte `00`) | → stage 1 after restart | `01` / `00` → `01` |

The numbering matches the CRC16 `VENTILATION_MODES` (4 boost, 5 away/minimum, 6 automatic).
So `04:00` byte 1 is the **ventilation mode**, not only the stage; values 4–8 must not be shown as fan stages 4–8.

Panel command frame layout (`01:04`, page `00`, 17-byte payload, 24.1 ms on the wire):
`00 02 [sec] [min] [hour] [weekday] [day] [month] [year] [mode] [on] 00 …` – time/date in **binary**
(e.g. `07 03 09 01 0f 0c 1a` = 09:03:07, Tuesday, 15.12.26), weekday Monday = 0.

### Bus timing (measured via the converter, cabled LAN, ±2 ms)
- Polling cycle ≈ **99 ms**: clock `00:00` → master polls panel `02:01` / reply `01:02 02 …` → fan slave `04:01` / `01:02 04 …` → defroster `05:01` / `01:02 05 …`.
- Every poll is answered **within ≤ 2 ms**; between request/response pairs the bus is idle **14–15 ms**
  (p90 ≤ 16.5 ms; only 2 gaps > 20 ms in 5 min). Bus load 54 %.
- Write sequence, identical for all 12 commands:
  1. `02:01` → panel replies `01:02 82 10` (flag 0x80 set = "data pending") instead of `02 10`
  2. after the normal gap (14.1–15.3 ms): `02:03 00 10` (grant)
  3. panel sends `01:04` **0–2 ms** after the grant (24.1 ms long)
  4. after 12.9–14.0 ms: unit `04:04` p00 already reports the new mode; clock frame follows ~320 ms later
- Power on: after the `00` command the bus is silent for ~5 s, then the start-up scan and the `02` dump.

Implication: a writer has to answer polls and grants within ~2 ms. It would collide with the real panel if it
answered the master's poll to the panel address `02`. A transparent TCP/UDP converter cannot do this; it needs a
bus-side participant (MCU) at its own address, or a design agreed with the maintainer.

## Comparison with the issue #10 recordings (LED panel, 2011)
Replaying `fan.stages.json`, `boost-extract-supply.json` and `XOR.write.json` from issue #10 with the same decoder:

| | This unit (TFT) | Issue #10 (LED) |
|---|---|---|
| Participants | broadcast `00`, master `01`, panel `02`, fan slave `04`, **defroster `05`** | `00`, `01`, `02`, `04` (no `05`) |
| Unit page `10` | 38/55/74 %, boost/away 45/45 min | 17/50/80 %, boost/away **15/15 min** (factory default) |
| Unit page `20` | bypass 21.0 / 13.0 °C | bypass 21.0 / 18.0 °C |
| Unit pages `40`, `50` | identical | identical |
| `04:00` payload byte 1 = byte 8 | **mode**: 1–3, 4 boost, 5 minimum, 6 auto, 8 standby | always `03` |
| `04:00` payload byte 13 | always `01` | **LED stage 1–7** (beta's current source) |
| `04:00` payload byte 14 | `01` | air mode: 1 supply+extract, 2 extract only, 3 supply only, 4 boost |
| Panel request flag | `01:02 82 10` | `01:02 92 10` |
| Grant | `02:03 00 10` | `02:03 20 10` |
| Panel command frame | `01:04` page `00`: time, date, mode | `01:04` page `20`: copy of unit page `00` with new byte 13/14 |

So both variants share the page layout; they differ in which field the panel drives:
the TFT panel sets the 3-stage **mode** (byte 1/8) via its own page `00`, the LED panel sets the 7-step **stage**
(byte 13, matching the 7-entry percentage table in page `50`) via block page `20`.
Suggestion: expose both fields (`mode` from byte 1, `led_stage` from byte 13) instead of choosing one offset.

Panel self-identification: neither panel sends a version string or type ID in normal traffic. The panel's own poll
reply is `01:02 02 10` on both units; the only panel-side difference is the write request (TFT `82` → page `00`,
LED `92` → page `20`). Other differences come from the other devices:
- fan slave → master status (`01:02 04 06 xx`): TFT unit `1d` (standby `09`, start `08`/`0d`), LED unit `15`
  (also `05`, `84 06 15`). Bit `0x08` is set in every value on this unit and in no value on the LED unit. Bit `0x10`
  follows "fans running" on both. (19.12.2026: a second TFT unit also sends `15`, so this does not tell the panel.)
- defroster → master reply (`01:02 05 01 00`) only exists on this unit, because it has a defroster at `05`.
- the LED unit's fan slave additionally sends rare `01:02 04 2c 01` / `2c 02` / `2d 01`; this unit's never did.

The flag's second nibble seems to name the page requested (`82` → grant `00`, `92` → grant `20`).
The withdrawn write trial in #10 transmitted `01 02 02 92 10 7d`: a poll reply to the master with source **`02`,
the real panel's address**, carrying the LED panel's request flag. The real panel answers the same poll `02:01` with
`01:02 02 10`, so both replies collide on the bus. That collision (and no command frame following the grant) is a
plausible cause of the fan-slave communication fault. Any future writer should use its own address instead of
impersonating `02`. The manual allows panel numbers 1–3, and the master's start-up scan polls `03`, `06`, `07`
and `12`–`17`.

Caution from tests on this unit:
- Answering the scan at `06` and `07` at the same time made the master stall at start-up (panel: error 093).
- Answering at `12`/`13` produced "Kommunikationsfehler Defroster", so those are typed accessory slots.
- Joined addresses survive standby → on. Only a mains reset clears them.

## Standby and power-on (labelled capture: owner switched to standby, then on again)
| Bus time | Frame | Note |
|---|---|---|
| 01:08:32 | panel `01:04` p00 `00 02 1f 08 01 01 0f 0c 1a 08 01` | panel command at 01:08:31, value **08** = standby |
| 01:08:32 | unit `04:04` p00 `00 08 01 00 04 7f 00 00 01 …` | byte 1 → **08** (byte 8 keeps last stage 01) |
| 01:08:33 | clock tail `… 08 00` (was `01 01`) | byte 8 → 08, **byte 9 → 00** |
| 01:08:32 | fan slave → master `01:02` `04 06 1d` → `04 06 09` | fan-slave status byte |
| 01:09:47 | panel `01:04` p00 `00 02 22 09 01 01 0f 0c 1a 00 00` | power-on command |
| 01:09:47 | polls of addresses 03, 06, 07, 12–17 (3× each) | **bus scan** for optional devices |
| 01:09:47 | master sends the panel (`02:04`) a **full dump, records 00–f0** | see below |
| 01:09:54 | clock tail `… 01 00` | stage 1, byte 9 still 0 |
| 01:09:57 / 01:10:09 | fan-slave status `08` → `0d` → `1d` | start-up sequence |
| 01:10:09 | clock tail `… 01 01` | byte 9 → 1 = running |

Proposed decoding:
- `04:00` byte 1 / clock byte 8: **1–3 = stage, 8 = standby**
- clock byte 9: **0 = stopped/starting, 1 = running**
- fan-slave status byte (`01:02` `04 06 xx`, source `04`): `1d` running, `09` standby, `08` power-on, `0d` starting
  (bit 0x10 apparently = fans running, bit 0x04 = starting/on)
- fan counter (`f0` bytes 8–12) did not advance during standby, total counter did.

Start-up dump master → panel (`02:04`, records 00–f0). The master copies the other devices' pages to the panel:
- p00 `00 00 03 00 16 00 0e 0c 1a 01 00`: binary `[00] s m h weekday d m y [01]` = Mon 14.12.26 **22:00:03**.
  This is very likely the time of the **last mains power-on**:
  - It was 22:00:03 after the RS-485 installation.
  - It became 19:38:24 and 19:51:06 on 15.12 after two mains resets.
  - Standby → on never changes it.
- p10 `0e 55 55 55 55 55 55 55 55 55` – unknown
- p20–p70 = unit `04` pages 00–50 (identical content)
- p80 = defroster page (`05:04` p00): `02 06 00 00 00 ec ff 00 dc 00 c8 0a` (`ec ff` = −2.0 °C, `dc 00` = 22.0 °C – settings?)
- p90 `00 00 0a f4 01 32 00 05 00 28 00` (500, 50, 5, 40), pa0 `00 32 00 dc 00 05 00` (50, 220, 5)
- pb0–pd0 all zero
- pe0 `00 00 36`: **bitmask of connected bus addresses** (bits 1, 2, 4, 5 = master, panel, fan slave, defroster, matching the panel's *Angeschlossene Geräte* list). It became `f6` when two test hosts answered at `06` and `07`.
- pf0 = operating-time counters
- A newly joined device receives the same 16 records, but rotated to a different start index.

## Temperatures
No measured temperatures found so far (owner reference: ~8 °C outdoor, ~21 °C indoor). In a 14-minute capture
(58,804 frames) every unit page (`10`–`50`) and every short frame stayed byte-identical; only the clock, the stage
and the two counters changed. The TFT panel of this unit
has no temperature menu. Confirmed 0.1 °C uint16 LE values appear only as settings (bypass thresholds, page `20`).

## Other unit pages (constant during the capture)
- `30`: `32 00 05 78 00 00 00 00 ec ff 00 …` (`ec ff` = −20 signed)
- `40`: `11 14 50 50 32 14 be 50 0X …` (byte 9 alternates 01/02 every ~5 s independent of the stage)
- `50`: `11 1d 29 35 41 4a 64` = 17/29/41/53/65/74/100 → monotonic table, meaning unknown (not the panel stage percentages, see page `10`)

## Comparison with the CRC16 protocol: different framing, largely the same data model

**Framing – completely different**

| | CRC16 units | This XOR unit |
|---|---|---|
| Frame | `[addr] [slot] [cmd 0x80–0x87] [len] [CRC lo] [CRC hi] [payload]` | `[addr] [len] [type] [payload] [XOR]` |
| Checksum | CRC-16/CCITT in the header | 1 byte at the end, XOR over the frame = `FE` |
| Data addressing | registers: 2-byte register id + value of register-specific width | pages: page byte + 16 bytes of fixed layout |
| Commands | register write (`0x85`), dump request (`0x83`) | panel `01:04` page `00` with binary time + mode, sent after poll flag `82 10` and grant `02:03 00 10` |
| Clock broadcast | binary | **BCD** (the panel's own command frame uses binary) |
| Line | 9600 baud, MARK parity | 9600 baud, MARK parity (converter set to Mark, 0 unreadable bytes) |

**Data encodings – largely identical**

| Value | CRC16 | XOR | |
|---|---|---|---|
| Operating time total / fan | `0x26` / `0x85`, 5 bytes `[min, hour, days lo, days hi, years]` | `02` page `f0` bytes 3–7 / 8–12, same 5-byte layout | identical, panel-confirmed |
| Filter time | `0x3D` / `0x3E`, 5 bytes | `f0` bytes 13–16 (`00 00 7c 00` = 124 days) | same layout, meaning not confirmed |
| Stage percentages | `0x2E`–`0x30`, 1 byte % | page `10` bytes 1–3 | identical, panel-confirmed |
| Boost / away duration | `0x3B` / `0x3C`, 1 byte minutes | page `10` bytes 10–11 | identical, panel-confirmed |
| Temperature thresholds | uint16 LE, 0.1 °C (e.g. `0x5F`/`0x60` EWT damper) | uint16 LE, 0.1 °C (bypass 21.0 / 13.0) | identical encoding |
| Ventilation mode | `VENTILATION_MODES`: 0 standby, 1–3, 4 boost, 5 away, 6 automatic | 1–3, 4 boost, 5 minimum, 6 automatic, **8 standby** | same numbering except standby |
| Measured temperatures | `0x81`–`0x84`, uint16 LE, 0.1 °C | **not present** in any capture or the start-up dump | – |

Interpretation: both look like the same controller software family with a different bus layer. The data model
(counters, percentages, 0.1 °C values, mode numbers) was apparently kept when the register-based CRC16 bus replaced
the page-based XOR bus. CRC16 register formats/limits can therefore help to identify unknown XOR values, e.g. the
−2.0 °C / 22.0 °C values in the `02` dump page `80` may correspond to CRC16 frost/EWT threshold parameters (unverified).
Commands cannot be carried over: there is no XOR equivalent of the CRC16 register write or `0x83` dump request in the
captures. The absence of any temperature page, even in the full start-up dump, suggests this generation may not put
measured temperatures on the bus at all.

## Suggestion
1. **Mode / stage:** for this unit variant read the ventilation mode from `04:00` payload **byte 1**
   (or clock frame byte 8) and map it like `VENTILATION_MODES`: 1–3 stage, 4 boost, 5 minimum/away,
   6 automatic, **8 standby**. Show a fan stage only for 1–3; byte 8 of `04:00` keeps the last stage during standby.
   Variant detection could check where the value changes or matches the clock byte, or be a profile option.
2. **Run state:** clock frame byte 9 (0 = stopped/starting, 1 = running) as a binary sensor.
3. **Operating time:** decode `02` page `f0` bytes 3–7 (total) and 8–12 (fan) with the existing 5-byte
   duration decoder; bytes 13–16 as a filter-related value once confirmed.
4. **Settings (read-only):** page `10` stage percentages and boost/away minutes, page `20` bypass thresholds.
5. **Temperatures:** none found in 14 min of steady-state capture, the standby/power-on capture or the full
   `02` start-up dump; no further capture is planned unless a request command is found.
6. **Writing:** stays out of scope (see timing above).

Raw captures (normal operation, all modes, standby/power-on, 14 min steady state) can be provided on request.
