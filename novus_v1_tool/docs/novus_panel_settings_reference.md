# Novus 300 (XOR bus, TFT panel): panel values ↔ bus frames

The panel screenshots were taken on 14.12.2026 at 21:13–21:15 (panel clock). The bus captures used are in `captures/` (local, not in Git; the screenshots are in `screenshots/tft/`):
- `novus_capture*.bin`: raw;
- `*.log`: `novus_timing.py` format.

## Address roles

The first byte of a frame is the **destination**. The join tests (`novus_bus.py`) confirmed this.

| Address | Role (menu "Angeschlossene Geräte") | Evidence |
|---|---|---|
| `00` | broadcast (clock frame, type 00) | Byte 0 is the fault code: `00` = no fault, else 0x5a + address of the missing device (see "Settings test 16.12.2026"). |
| `01` | **Master** | Every reply and ack goes to `01`: `01 02 02 <src> 10`, `01 00 0f`. |
| `02` | **Bedieneinheit** (TFT panel) | The master grants the write to `02` (`02:03 00 10`). The panel then sends `01:04` (command to the master). |
| `04` | **Lüfter-Slave** | Polled every cycle. Gets pages 00–50. |
| `05` | **Defroster** | Polled every cycle. Gets page 00 (`02 06 … ec ff … dc 00 c8 0a`). |
| `03` | free panel slot (scan) | Joins via the scan, gets the 16-page dump once, no regular polls. A stale registration gives fault 93 ("Fehler 093"). |
| `06` | **Heizregister** (when ticked in Setup) | Ticking it makes the master send record 90 as page 00 to `06` (16.12.2026). With page acks and the poll reply `06 01 00`, `06` gets a **regular poll slot** (18.12.2026, see "Heizregister at 06"). Fault 96 if nobody acks. Also answered the scan in the 06+07 test. |
| `07` | **EWT-Klappe** (when ticked in Setup) | Ticking it makes the master send its 16-page dump to `07` (page 00 = record a0). With page acks and the poll reply `07 01 00`, `07` gets a **regular poll slot** (16.12.2026, see "EWT-Klappe at 07: regular poll slot"). Fault 97 if nobody answers. |
| `12`–`17` | probably `02`–`07` with bit 0x10 set: a second address group, not accessory slots (see "Address bit 0x10" below) | Answering at 12/13 made the master send fan-slave/defroster pages to `14`/`15` as well (no ack, 11 retries each). The master then stalled: only clock + `02` polls, "Kommunikationsfehler Defroster". |

> **Correction to earlier notes and the issue draft.** The earlier notes and the issue draft treated `01` as the panel and `01:02 04 06 xx` as the "panel status byte". With destination-first addressing, `01:02 04 06 xx` is the **fan slave 04's** reply to the master, so `1d`/`09`/`08`/`0d` describe the fan slave's state. The panel itself replies `01:02 02 10`, or `01:02 82 10` when it has a command pending.

## Values from the screenshots

### Lüfterstufen (Menü/Information/Lüfterstufen): matched

| Panel | Value | Frame | Bytes |
|---|---|---|---|
| Lüfterstufe 1 | 38 % | `04:04` p10 (and dump record `30` to `02`) | byte 1 = `26` |
| Lüfterstufe 2 | 55 % | same | byte 2 = `37` |
| Lüfterstufe 3 | 74 % | same | byte 3 = `4a` |
| Stoßlüftung | 45 min | same | byte 10 = `2d` |
| Abwesend | 45 min | same | byte 11 = `2d` |

Full page: `10 | 26 37 4a 08 00 0e 00 0e 00 2d 2d 5a 02 64 01 00`. Bytes 4–9 hold the disbalance values (see Setup below).

### Bypass (Menü/Information/Bypass): matched

| Panel | Value | Frame | Bytes |
|---|---|---|---|
| Obere Schwelle | 21,0 °C | `04:04` p20 | bytes 1–2 `d2 00` = 210 (int16 LE, 0.1 °C) |
| Untere Schwelle | 13,0 °C | same | bytes 3–4 `82 00` = 130 |

Full page: `20 | d2 00 82 00 05 06 00 a4 5d 12 64 28 c8 00 00 11`.

### Setup menu (screenshots 16.12.2026, 19:12–19:14)

#### Menü/Setup/Lüfterstufen: matched (page `04:04` p10)

| Panel | Value | Bytes in p10 |
|---|---|---|
| Stufe 1 Zuluft-Lüfter (range 17…100 %) | 38 % | byte 1 `26` |
| Stufe 1 Disbalance (range −50…+50 %) | 8 % | bytes 4–5 `08 00` (int16 LE, signed) |
| Stufe 2 Zuluft-Lüfter | 55 % | byte 2 `37` |
| Stufe 2 Disbalance | 14 % | bytes 6–7 `0e 00` |
| Stufe 3 Zuluft-Lüfter | 74 % | byte 3 `4a` |
| Stufe 3 Disbalance | 14 % | bytes 8–9 `0e 00` |

The panel help text says "Einstellung Sollwert Zuluftlüfter / Balanceabgleich Abluftlüfter". So the percentage is the supply-fan setpoint, and the extract fan presumably runs at setpoint + disbalance (38+8 = 46 %, 55+14 = 69 %, 74+14 = 88 %).

The 7-stage table in p50 (17/29/41/53/65/74/100) starts at 17 % and ends at 100 %. These are the same limits as the slider range.

p10 is now decoded up to byte 11: `26 37 4a | 08 00 | 0e 00 | 0e 00 | 2d 2d`. Still unknown: `5a 02 64 01 00` (bytes 12–16, 0x5a = 90, 0x64 = 100).

#### Menü/Setup/Bypass/Bypass-Temperaturen: matched (page `04:04` p20, partly p30)

| Panel | Value | Bytes | Status |
|---|---|---|---|
| Obere Schwelle | 21,0 °C | p20 bytes 1–2 `d2 00` | confirmed |
| Untere Schwelle | 13,0 °C | p20 bytes 3–4 `82 00` | confirmed |
| Hysterese | 0,5 K | p20 byte 5 `05` (×0.1 K) | very likely (directly after the thresholds) |
| Bypass geschl. unterhalb | 12,0 °C | p30 bytes 4–5 `78 00` = 120 | likely: the only value 120 in all pages |

#### Menü/Setup/Bypass/Motor-Endlagen: matched (page `04:04` p20)

| Panel | Value | Bytes |
|---|---|---|
| Bypass auf | 164 (163 after the settings test on 16.12.2026, see there) | p20 byte 8 `a4` |
| Bypass zu | 93 | p20 byte 9 `5d` |

p20 now reads `d2 00 | 82 00 | 05 | 06 00 | a4 | 5d | 12 64 28 c8 00 00 11`. Bytes 6–7 (`06 00`) and 10–16 are still unknown. They are perhaps the bypass motor speed or timing values, or other Setup screens.

#### Menü/Setup/Frostschutz/Temperaturen: matched (page `04:04` p30, defroster page `05:04` p00)

| Panel | Value | Bytes | Status |
|---|---|---|---|
| min. Zulufttemperatur | 5,0 °C | p30 bytes 1–2 `32 00` = 50 | likely |
| Außenluft ECO | −2,0 °C | p30 bytes 9–10 `ec ff` = −20; the same value is in `05:04` p00 bytes 6–7 | likely |
| Außenluft SICHER | 0,0 °C | one of the zero pairs in p30 (bytes 6–8) or `05:04` p00 bytes 3–5 | ambiguous: zero is everywhere |
| selected mode | ECO (highlighted) or SICHER | unknown; perhaps p30 byte 3 `05`, or `05:04` p00 byte 1 `02` | unknown |

p30 reads `32 00 | 05 | 78 00 | 00 00 00 | ec ff | 00 …`.

To pin down the SICHER value and the ECO/SICHER selection, change the SICHER threshold by one step (0,0 → 0,5 °C) and back while a capture runs. This is a change at the panel itself, not a bus write.

### Betriebsstunden (Menü/Information/Betriebsstunden): matched

| Panel (21:15) | insgesamt | Lüfter |
|---|---|---|
| Jahre | 13 | 13 |
| Tage | 171 | 86 |
| Stunden | 17 | 2 |
| Minuten | 9 | 26 |

These values are in frame `02:04` pf0, which the master sends to the panel every 60 s at second :03:
- bytes 3–7: total time as `[min, h, days lo, days hi, years]`;
- bytes 8–12: fan time in the same format;
- bytes 13–16: `00 00 7c 00`. `0x7c` = 124 days, maybe the filter.

The first frame after the photo is from 23:21:03: `38 12 ab 00 0d` = 13 y 171 d 18 h 56 min.
- Elapsed since 21:15: 2 h 06 min. The total counter rose by 1 h 47 min.
- The missing ~19 min is the mains-off time for installing the adapter.
- The power-on timestamp below confirms this: it says 22:00:03.

### Angeschlossene Geräte: matched (new)

| Menu entry | Ticked | Bus address | Bit in mask |
|---|---|---|---|
| Master | ✓ | 01 | bit 1 |
| Bedieneinheit | ✓ | 02 | bit 2 |
| Lüfter-Slave | ✓ | 04 | bit 4 |
| Defroster | ✓ | 05 | bit 5 |
| Heizregister | — (tickable in Setup) | **06** (found 16.12.2026) | bit 6 (not seen set by the menu yet) |
| EWT-Klappe | — (tickable in Setup) | **07** (found 16.12.2026) | bit 7 (not seen set by the menu yet) |

The match is in **dump record `e0`** to the panel, payload `e0 | 00 00 36 00 00 …`, byte 3:
- `0x36` = `0011 0110` = bits 1, 2, 4, 5 = addresses 01, 02, 04, 05.
- This is exactly the four ticked devices.
- In `join06_07.log`, after addresses 06 and 07 answered the scan, the same byte became **`0xf6`** (bits 6 and 7 added). This confirms that it is a bitmask by bus address.
- In the successful join as 03 (`join03_send_recovered.txt`), the master sent 03 the same record with **`0x3e`** (bit 3 added).
- Answering at 12/13 did **not** change bytes 3–5. If 12–17 are a second address group (see "Address bit 0x10"), that would explain it, as an 8-bit mask cannot hold them. The Heizregister and EWT-Klappe ticks turned out to be records 90 and a0, with the devices at `06` and `07` (see "Settings test 16.12.2026").

Byte 1 of dump record `10` (`0e 55 55 55 55 55 55 55 55 55`) is `0x0e` = bits 1–3. Its meaning is unknown, possibly a configuration mask. It does not change in any capture.

### Software-Versionen: **not found on the bus**

Panel values: Gerätetyp novus 300, SWZ.0015.B.2.9G, SWZ.0016.B.2.5F, ETA.0017.E.2.8M, ST0.0040.E.2.4E.

No frame in any capture contains these numbers as ASCII, BCD or as the plain bytes `0f/10/11/28` together with 2.9/2.5/2.8/2.4. The panel probably requests them when the menu opens, or knows them itself.

**Next capture to find them:** start a capture, then open Menü/Information/Software-Versionen and Angeschlossene Geräte. Leave each open for 10 s, and note the times.
```bash
python3 novus_timing.py capture 192.168.178.15 4196 --seconds 120 --out menu_info.log
```

## Standby → on (`novus_capture_restart.bin`, `novus_capture_off_and_on.bin`)

The two files start identically (01:08:02 on 15.12). `off_and_on` runs on to 01:27. **Both are panel standby/on, not a mains cycle.**

| Time | Frame | Meaning |
|---|---|---|
| 01:08:32 | `01:02 82 10` → `02:03 00 10` → `01:04 p00 00 02 1f 08 01 01 0f 0c 1a 08 01` | Panel command 01:08:31 Mon? 15.12.26 (weekday byte 01), mode **08 = standby**. |
| 01:08:32 | `04:04 p00` byte 1 → `08` | Master tells the fan slave: standby (byte 8 keeps the last stage `01`). |
| 01:08:32 | fan-slave reply `04 06 1d` → `04 06 09` | Fan slave: fans stopped (bit 0x10 cleared). |
| 01:08:33 | clock: mode 8, run 0 | — |
| 01:09:47 | `01:04 p00 00 02 22 09 01 01 0f 0c 1a 00 00` | Power-on command (mode 00, on 00). |
| 01:09:47 | fan-slave reply `04 06 08` | Start-up. |
| 01:09:47 | **dump to panel `02:04` records 00–f0** (see below) | — |
| 01:09:47 | `04:04 p00` mode `01`; `05:04 p00` | Fan slave and defroster get their pages. |
| 01:09:54 | clock: mode 1, run 0 | Starting. |
| 01:09:57 | fan-slave reply `04 06 0d` | — |
| 01:10:09 | fan-slave reply `04 06 1d`; clock run 1 | Running again, **22 s** after the power-on command. |
| 01:10:03 onwards | `02:04 pf0` every minute at :03 | Counters run again. |

The total counter went from `2b 14` (20:43) at 01:08:03 to `2c 14` at 01:09:47 and `2d 14` at 01:10:03. It does not visibly pause for the 75 s standby, so the "total" counter may count mains-on time, not run time. Check this with a longer standby.

## Power-on dump to the panel (16 records, sent after every standby → on)

| Rec | Payload (after the record byte) | Content |
|---|---|---|
| 00 | `00 03 00 16 00 0e 0c 1a 01 …` | **Timestamp, binary `[00] s m h wd d m y [01]`** = 14.12.26 22:00:03, weekday 0 (Mon). See below. When the panel writes this record, byte 1 is `02` (normal) or `01` (set the clock). |
| 10 | `0e 55 55 55 55 55 55 55 55 55 …` | unknown (mask `0e`, then 9 × `55`) |
| 20 | `01 01 00 04 7f 00 00 01 00 c0 a8 00 01 01 …` | copy of fan-slave page p00 (byte 1 = mode, byte 8 = last stage, byte 3 = filter days, byte 4 bit 0 = filter reset command, bytes 10–11 = filter runtime counter) |
| 30 | `26 37 4a 08 00 0e 00 0e 00 2d 2d 5a 02 64 01 00` | copy of p10: **stages 38/55/74 %, disbalance 8/14/14 %, 45/45 min** |
| 40 | `d2 00 82 00 05 06 00 a4 5d 12 64 28 c8 00 00 11` | copy of p20: **bypass 21.0/13.0 °C, hysteresis 0.5 K, motor end positions 164/93** |
| 50 | `32 00 05 78 00 00 00 00 ec ff …` | copy of p30: min. supply 5.0 °C, bypass closed below 12.0 °C, frost ECO −2.0 °C |
| 60 | `11 14 50 50 32 14 be 50 0x …` | copy of p40 (byte 9 alternates 01/02) |
| 70 | `11 1d 29 35 41 4a 64 …` | copy of p50 (7-stage table 17…100 %) |
| 80 | `02 06 00 00 00 ec ff 00 dc 00 c8 0a …` | copy of the defroster page `05:04` p00 (−2.0 / 22.0 / ? °C) |
| 90 | `00 00 0a f4 01 32 00 05 00 28 …` | **Heizregister config** (sent to `06`): byte 1 = type (`00` none, `01` electric, `02` hot water), byte 2 `00`/`06`/`0e`; rest unknown (`f4 01` = 500, `28` = 40) |
| a0 | `00 32 00 dc 00 05 …` | **EWT-Klappe config** (sent to `07`): byte 1 = present (`00`/`02`); bytes 2–5 probably thresholds 5.0 / 22.0 °C, byte 6 `05` |
| b0–d0 | all zero | unknown (not the Heizregister/EWT configs, those are 90/a0) |
| e0 | `00 00 36 00 00 …` | **connected-devices bitmask** (above) |
| f0 | `00 00 2c 14 ab 00 0d 06 05 56 00 0d 00 00 7c 00` | **operating counters** |

The record numbering rotates per destination: a newly joined device (03, 06, 07, 12) gets the same 16 records starting at a different index. The offset seems fixed per address; see "Page numbering per address" below.

### Record 00 = time of the last mains power-on (strong hypothesis)

| Capture | Value in record 00 | Matching event |
|---|---|---|
| restart / off_and_on (15.12 01:09) | 14.12 **22:00:03** | Mains on after installing the adapter. The counter gap (above) independently gives "off until ~22:00". |
| join06_07 (15.12 19:23) | 14.12 22:00:03 | No mains cycle yet. Standby → on did not change it. |
| join12_13 (15.12 19:43) | 15.12 **19:38:24** | Mains reset after the error-093 test. |
| join03 (15.12 19:51) | 15.12 **19:51:06** | Mains reset after the defroster-error test. The capture starts while the unit is still starting. |

Standby → on never changes it; a mains cycle always does. Please confirm the approximate times of the two mains resets on 15.12.

## Address bit 0x10: scan addresses 12–17 = 02–07 in a second group (`join12_13.log`)

Found by replaying `join12_13.log` with `novus_bus.py --replay` (15.12.2026, bus clock ~19:43). Corrected 16.12.2026 after a closer look at the timeline: the master did **not** move `04`/`05` to `14`/`15`.

Timeline after `12` and `13` answered the power-on scan (seconds into the log):
- 66.5 s: normal polls to `04` and `05`.
- 66.7–66.8 s: scan polls to `14` and `15`, 3× each, no answer.
- 67.7–68.0 s: normal pages to `04` (p00–p50) and `05` (p00). The real devices were served as usual.
- `12` got the normal 16-page dump in panel numbering (offset 00, like the panel `02`). `13` never got its pages.
- 68.7–69.2 s: fan-slave page p00 (`01 01 00 04 7f …`, identical to the `04` copy) sent to **`14`** 11×, about every 50 ms, no ack.
- 69.3–69.8 s: defroster page p00 (`02 06 00 00 00 ec ff …`, identical to the `05` copy) sent to **`15`** 11×, no ack.
- From 70 s on: only the clock broadcast `00:00` and polls to `02` (~113 per 5 s). Nobody else is polled: not `04`, `05`, `12` or `13`. The TFT showed "Kommunikationsfehler Defroster".

Interpretation (hypothesis, one recording):
- The scan addresses 12–17 are 02–07 with bit 0x10 set: a second group, probably a second unit (twin or cascade installation) on the same bus. `12` is that group's panel position.
- When a panel answers at `12`, the master assumes a complete second group with the same device mask as its own (`04`+`05`) and sends that group's fan slave and defroster (`14`/`15`) the same configuration pages as its own. This is **in addition to** `04`/`05`, not instead of them.
- Missing acks to those pages stall the master's start-up: after the retries it falls back to clock + `02` polls only. That stops the real `04`/`05` communication, hence the defroster fault. The master presumably names the device type it was waiting for.
- This replaces the earlier reading of 12–17 as accessory slots for Heizregister/EWT-Klappe. Those accessories sit at `06` and `07` (see "Settings test 16.12.2026").

## Same mechanism behind error 093 (`join06_07.log`)

`join06_07.log` shows the same pattern: the master sends page p00 to **`03`** about 10×, without an ack. `03` was still registered from the earlier `03` run; the script answered only `06`/`07` this time. From 70 s on the log again contains only the clock and polls to `02`. So error 093 was caused by the stale `03` registration, not by `06`/`07` themselves. The `03`-only run (`join03_send_recovered.txt`) had no fault because every expected device answered.

The other scan recordings (`novus_capture_off_and_on.bin`, `novus_capture_restart.bin`, `join03.log`) contain only the three scan polls to 12–17, no pages to `14`/`15` and no retries.

**Rule:** a device the master expects that does not ack its pages stalls the master's start-up. Therefore:
- Every address that has joined must keep answering (polls and pages) until the next mains reset. Standby → on does not clear registrations.
- Never answer at `12`–`17`: the master then expects `14`/`15` too, which nobody can serve safely.
- After every `--send` test, do a mains reset and check with a dry run that `04:01`/`05:01` are polled again.

## Settings test 16.12.2026 (`tick_ewt.log`, dry run, screenshots in `screenshots/all-settings/`)

The user changed most Setup and Einstellungen values at the panel during a dry run (bus clock 15:38–15:50, then set to 15:39) and set them back. Every change is a panel write (request → grant → full 16-byte record to `01`), followed by the master forwarding the record to the fan slave (and the defroster where relevant). Byte numbers count the page byte as 0, as elsewhere in this file. Times are seconds into the run.

| Time | Menu action | Request / page | Change |
|---|---|---|---|
| 48–60 s | Setup: EWT-Klappe ticked | `d2` / a0 | byte 1 `00` → `02`; the master sends a0 as page 00 to **`07`** |
| 108 s | EWT-Klappe unticked | `d2` / a0 | byte 1 → `00` |
| 158 s | Nachheizung: Elektroheizregister | `ca` / 90 | bytes 1–2 `00 00` → `01 06`; the master sends 90 as page 00 to **`06`** |
| 211 s | unticked | `ca` / 90 | → `00 00` |
| 230 s | Nachheizung: Warmwasser-Heizregister | `ca` / 90 | → `02 0e`; sent to `06` |
| 269 s | unticked | `ca` / 90 | → `00 00` |
| 331 / 348 s | Frostschutz −2.0 → −1.5 → −2.0 °C | `aa` / 50 | bytes 9–10 `ec ff` → `f1 ff` → `ec ff` (int16, 0.1 °C). Forwarded to `04` p30 and to the defroster (`05` p00 byte 6 and a full 16-page dump to `05`) |
| 361 / 405 s | entering / leaving the fan-level setup | `a2` / 40 | byte 7 `00` → `15` → `00` |
| 380 / 398 s | Lüfterstufe 1 Zuluft 38 → 39 → 38 % | `9a` / 30 | byte 1 `26` → `27` → `26`; forwarded to `04` p10 |
| 428 / 450 s | Bypass upper threshold 21.0 → 20.5 → 21.0 °C | `a2` / 40 | bytes 1–2 `d2 00` → `cd 00` → `d2 00`; forwarded to `04` p20 |
| 456 / 491 s | entering / leaving the end-position setup | `a2` / 40 | byte 7 `00` → `01` → `00` |
| 484 s | Bypass auf 164 → 163 | `a2` / 40 | byte 8 `a4` → `a3`. **Still `a3` at the end of the log**, so the unit now has 163, not the original 164. |
| 542–554 s | Einstellungen: set the clock to 15:39 | `82` / 00 | byte 1 = `01` (set clock), bytes 2–4 = s/min/h binary: `1d 27 0f` = 15:39:29. The broadcast jumped from 15:47:29 to 15:39:29. While the clock was being edited, the panel wrote record 00 four times with `01` and the same time, and the broadcast seconds held still. |
| 590 / 602 s | Bypass freigegeben off / on | `a2` / 40 | byte 6 `06` → `02` → `06` (bit 0x04 = bypass enabled) |
| 649 s | Filterlaufzeit reset (90 days) | `92` / 20 | Panel sends record 20 with byte 4 `04` → `05` (bit 0 = reset command). The master then sends `04` p00 with byte 3 `00` → `5a` (90 days) and bytes 10–11 `c0 a8` → `00 00` (runtime counter cleared), byte 4 back to `04`. |

Writable records (panel numbering, request page = record):

| Record | Content | Fields found |
|---|---|---|
| 00 | time + mode | byte 1 `02` normal / `01` set clock; 2–4 s/min/h; 5 weekday; 6–8 d/m/y; 9 mode |
| 20 | fan-slave p00 | 1 mode, 3 filter days, 4 bit 0 filter reset, 8 last stage, 10–11 filter counter |
| 30 | fan-slave p10 | 1–3 supply stages (38/55/74 %), … |
| 40 | fan-slave p20 | 1–2 / 3–4 bypass thresholds, 5 hysteresis, 6 bit 0x04 bypass enabled, 7 setup screen open (`15` fan setup, `01` end-position setup), 8–9 end positions |
| 50 | fan-slave p30 | 9–10 frost protection |
| 90 | Heizregister config | 1 type, 2 flags |
| a0 | EWT-Klappe config | 1 present, 2–6 thresholds |

### Ticked accessories: pages, not polls

- When an accessory is ticked, the master does **not** poll its address. It sends the config record as page 00, once a second, 11 times (`07` at 48.4–58.8 s, `06` at 158.1–168.6 s and 230.6–241.2 s). With no ack, the fault code is set (see below).
- While the fault lasts, the master **stops polling `04` and `05`** (49–107 s, 158–210 s, 231–268 s). The panel `02` is not polled during the 11 retries, then again.
- Unticking clears the fault and the master polls `04`/`05` again within a second. **No mains reset is needed.** This is a much safer way back than the scan joins.
- The Frostschutz change also paused all polling for about 9 s twice (332–341 s, 349–358 s), while the master re-sent the defroster its 16 pages (`05` numbering: page = record + 80).

### Clock frame byte 0 = fault code

| Log | Byte 0 | Decimal | Panel message | Missing device |
|---|---|---|---|---|
| `join06_07` | `5d` | 93 | "Fehler 093" | `03` (stale registration) |
| `join12_13` | `5f` | 95 | Kommunikationsfehler Defroster | `05` group (`15`) |
| `tick_ewt` | `60` | 96 | Kommunikationsfehler (Heizregister) | `06` |
| `tick_ewt` | `61` | 97 | Kommunikationsfehler (EWT-Klappe) | `07` |

Other code seen: **`05` = "Fehler Zuluft.temp zu niedrig"** (panel text: supply air temperature too low), i.e. frost protection: fans stopped because the outside air is near 0 °C (user, 17.12.2026, `gui_20261217-010205`). It was in the first clock frame after connecting (mode 1 run 0) and cleared to `00` at 13.2 s, right after the fan slave wrote its p00 (`84 06 19`, byte 9 `05` → `00` at 15.2 s): fan p00 byte 9 mirrors the fault. Run 1 at 28.1 s.

Second frost stop in the same log, seen from the start (bus clock 01:09:08):

| Time | Bus |
|---|---|
| until 377 s | fan slave replies `04 06 1d` (running), fault `00`, run 1 |
| 377.147 s | fan slave **requests a write**: `84 06 0a` (status `1d` → `0a`: bit 0x10 "fans running" cleared, bit 0x02 set) |
| 377.17–377.25 s | grant `04:03 00 10`, fan slave sends the **short write `01 02 04 28 05`** (record 20 byte 9 := `05`) to the master; the master then sends record 20 to the panel |
| 377.331 s | clock: **fault `05`, run 0** |
| 380.19 s | master forwards the record to `04` p00 (byte 9 `05`) |

End of the first stop (13.0–28.1 s): status `0a` → write request `84 06 19` (bit 0x02 cleared), p00 byte 9 `00` → fault `00` at 13.2 s, then a normal restart `09` → `0d` → `1d` and run 1 about 15 s later. The defroster (`05 01 00`) did not change during either stop.

End of the second stop: 449.842 s `84 06 19` (write, p00 byte 9 `00`) → 450.03 s fault `00` (01:10:20) → status `09`, `0d` (452.8 s), `1d` (465.0 s) → run 1 at 465.06 s. **The stop lasted 72.7 s (01:09:08–01:10:20), fans off about 88 s in all** with the 15 s restart. Same sequence as the end of the first stop.

**Overnight recording `gui_20261217-011500` (01:15–09:22, 8.1 h, outside around 0 °C, EWT-Klappe unticked, nothing sent):**

- 2.0 million frames, no unknown frame type, no clock gap over 2 s, no bus silence, after the parser fix no discarded bytes. Defroster `05 01 00` the whole night. The only panel write: record 00 at 01:17:39, mode 1 (unchanged).
- Clock states only: fault `00` running (run 1), fault `05` stopped (run 0), fault `00` starting (run 0).
- **114 frost stops**, 01:20 to 08:51, every 72–499 s (median 218 s, i.e. about every 3.6 min), 6 per hour at 01:00 rising to 18 per hour at 05:00–06:00. Each stop lasted 73–88 s (median 77 s); two lasted only 11 s (04:10) and 13 s (06:44). Fans stopped (fault `05`) 145 min in all, plus about 15 s restart each (28 min): the fans were off about **36 % of the night**.
- Two ways a stop ends: `84 06 19` (102×) and `84 06 09` (12×; then `0d` 3 s later and `1d` after another 12 s). The two 11–13 s stops ended with `19` and went straight back to `1d`. What decides `19` or `09` is unknown.
- p00 byte 10/11 of the fan slave is a counter (+1 about every 3 min, rolled over `ff` → `00` into byte 11 at 04:54).

- **Frost protection is decided by the fan slave**, not the master or the defroster. The slave stops the fans and reports it with a one-byte write to the master (`01 02 04 28 05`, record 20 byte 9 := `05`; `… 28 00` at the end); the master copies byte 9 into the clock's fault byte and sets run 0.
- Fan-slave status byte (poll reply byte 3) so far: `1d` running, `0a` frost stop, `19` frost over, `09` stopped/standby, `08` start-up, `0d` starting. Bit 0x10 = fans running, bit 0x02 = frost (or fault) active.
- For Home Assistant: frost protection = fault byte `05` (or fan status bit 0x02), and it is not a communication fault.

So **fault code = 0x5a + address** (90 + address, decimal). `00` = no fault. Home Assistant can show it from the clock frame it already reads. `novus_bus.py` logs it as "fault code …" since commit `19ac7cc`.

### Consequences for writing

- All the important settings are single records the panel writes with the same handshake. The mode is record 00, but the time must be correct in the same frame (byte 1 = `02`, or the clock is set).
- A writer needs a regular poll slot. **Found:** the EWT-Klappe at `07` (next section).

## EWT-Klappe at `07`: regular poll slot (`ack07.log`, `ack07_0100.log`, 16.12.2026)

Two `--send` tests with `novus_bus.py --ack-only` (only page acks, and in the second run a poll reply). In both, the user ticked EWT-Klappe in Setup during the run and unticked it at the end.

**Run 1, `ack07`: page acks only, polls unanswered**

| Time | Event |
|---|---|
| 47.0 s | Tick: the panel writes record a0 (`02 32 00 dc 00 05 …`). |
| 47.0–58.5 s | The master sends `07` its **full 16-page dump** (page = record + 60, page 00 = record a0) **16 times in a row**, 256 pages, every one acked and accepted. No polls to anyone during this time. |
| 58.6–68.9 s | The master polls `07`, once a second, 11 times. No answer. |
| 68.9 s | Fault code 97. |
| 98.1 s | Untick: fault 00, `04`/`05` polled again. |

**Run 2, `ack07_0100`: page acks plus poll reply `07 01 00`** (frame `01 03 02 07 01 00 f8`, module style like the defroster's `05 01 00`)

| Phase | Polls per second `02` / `04` / `05` / `07` |
|---|---|
| before ticking | 9.3 / 9.5 / 9.5 / – |
| dump after ticking (41.6–53.1 s, 16 × 16 pages) | 0 / 0 / 0 / 0 |
| ticked, `07` answering (55–119 s) | 7.2 / 7.4 / 7.4 / **7.4** |
| dump after unticking (120.5–131.9 s, 16 × 16 pages, record a0 byte 1 = `00`) | 0 / 0 / 0 / 0 |
| after unticking | 9.3 / 9.4 / 9.6 / – |

- The poll cycle becomes `04 05 07 02 04 05 07 02 …`: **`07` gets the same regular slot as the fan slave and the defroster.** 496 polls answered (host reaction about 0.1 ms over TCP), no fault code at any time.
- While ticked, the master sends `07` nothing else: no pages, no requests. It only polls.
- Ticking and unticking both start the 16 × 16-page dump to `07` (about 11 s without any other polls). After unticking, the polls to `07` stop by themselves.
- The device mask (record e0) stays `36`: the accessory is not in the scan mask.
- So the poll reply's byte 2 = `01` is accepted for an accessory (`07 10`, panel style, was not tried). Byte 3 (`00`) is presumably the status, as with the defroster.

### Heizregister at `06`: the same poll slot (`ack06.log`, 18.12.2026)

`novus_bus.py --send --addr 06 --ack-only --poll-reply '06 01 00'`. EWT-Klappe was still ticked and `07` was answered by another client during the whole run.

| Time | Event |
|---|---|
| 140.0 s | Tick Elektroheizregister: the panel writes record 90 (`01 06 0a f4 01 32 00 05 00 28 …`) |
| 140.4–151.6 s | dump to `06`: 16 × 16 pages, all acked; no polls to anyone |
| 151.6–208.6 s | `02`, `04`, `05`, `06` and `07` each polled about 6/s, fault `00` |
| 208.6 s | the panel writes the same record again: second dump |
| 224.6 s | Untick (record 90 bytes 1–2 = `00 00`): third dump |
| 236.2 s | last poll to `06`; `04`/`05`/`07` go on, fault `00` |

- All 351 polls answered with `06 01 00` (type byte `01`, as `05` and `07`). `06` and `07` can be served at the same time.
- `06` numbering confirmed: page = record + 70 (page 00 = record 90, record 00 = page 70).
- After each dump the fan slave reported `04 06 19` for about 3 s, then `1d` again. The same happened in `ack07_0100`.
- **Writes from `06` work** (GUI, `gui_20261219-153706`, 19.12.2026; `06` ticked for 166 s, 900 polls answered, fault `00` throughout):
  - Mode 1 → 2: request `01 03 02 be 01 00 41` at 90.44 s → grant `06 02 03 70 10` → `01 02 04 08 02 f3`; clock mode 2 at 90.68 s, fan slave p00 byte 8 := `02` at 91.0 s. Byte 1 followed only at 226.9 s, after the panel had written record 00.
  - Untick ("Leave bus"): request `01 03 02 86 01 00 79` at 211.57 s → grant `06 02 03 00 10` → record 90 with bytes 1–2 = `00 00`; last poll to `06` at 211.76 s, no dump. `04`/`05`/`07` went on, fault `00`.
- In the same recording `07` (another client) missed 6 single polls, one of them before `06` was ticked and two after it had left (4 in `ack06`); each cost a 1.03 s pause. `06` missed none.
- Not tested: a pause, a power-on with `06` ticked, a long run, the effect on heating/frost control, Warmwasser-Heizregister.
- The GUI has `06` as a selectable accessory (test). The keep-alive and Home Assistant only answer `07`.

**Consequences: `07` can request writes**

The next step is a write request in `07`'s poll reply. By the numbering rules (grant page = writer's numbering, data page = destination's numbering):

| Target | `07` page | Poll reply | Expected grant | Data frame |
|---|---|---|---|---|
| record 40 (bypass setup) | a0 | `d7 01 00` (`0x80 \| 0x50 \| 0x07`) | `07:03 a0 10` | `01:04` page **40** + 16 bytes |
| record 00 (time + mode) | 60 | `b7 01 00` (`0x80 \| 0x30 \| 0x07`) | `07:03 60 10` | `01:04` page **00** + 16 bytes |

Planned first test: write record 40 **unchanged** (taken from the dump `07` has just received), as the panel does when the bypass menu is only viewed. Then one visible change (e.g. upper threshold 21.0 → 20.5 °C) and back.

### First writes from `07`: successful (`gui_20261216-164627`, 16.12.2026)

Done with `novus_gui.py`, EWT-Klappe ticked, `07` answering polls with `07 01 00`. Three writes of record 40, each one request → grant → data, no retry needed, fault code `00` throughout, normal poll cycle afterwards:

| Time | Data (bytes 1–2) | Our request (poll reply) | Grant | Master → panel `02` record 40 | Master → fan slave `04` p20 |
|---|---|---|---|---|---|
| 163.59 s | `d2 00` (unchanged, 21.0 °C) | `d7 01 00` | `07:03 a0 10` +32 ms | 163.68 s, ack `01 00 0f f0` | (no change visible) |
| 310.38 s | `cd 00` (20.5 °C) | `d7 01 00` | +32 ms | 310.49 s, `1:d2>cd` | 313.83 s, `1:d2>cd` |
| 343.57 s | `d2 00` (21.0 °C) | `d7 01 00` | +32 ms | 343.67 s, `1:cd>d2` | 343.93 s |

- Each data frame was `01 11 04 40 <16 bytes> <xor>`, byte-identical to the panel's own record-40 write.
- **The master forwards a write from `07` to the panel as well** (65–70 ms after the grant), so the panel menu shows the new value at once. When the panel itself writes, it gets nothing back; the fan slave gets the record on its next p20 slot in both cases (0.3–3.5 s).
- The panel menu showed 20.5 °C and then 21.0 °C again (user check).
- Confirms the numbering rules: the request flag carries `07`'s page (bits 3–6), the grant echoes it, the data frame uses the master's page.

**Mode writes (record 00, next test).** The panel's own mode writes all have the same shape: `02 s m h wd d m y <mode> 01 00 00 00 00 00 00`, time in binary (not BCD, unlike the clock frame). Mode values seen: `01` stage 1, `04` boost, `08` standby; switching on from standby is `00 00` in bytes 9–10. `novus_bus.mode_record()` builds this from the last clock broadcast, so the clock is rewritten with its current value. Request `b7 01 00` (page 60), expected grant `07:03 60 10`, data page `00`. Stages 2/3, away (5) and automatic (6) are expected from the integration's mode numbers but not yet seen from the panel.

### First mode write from `07`: works, but only via the panel (`gui_20261216-165834`, 16.12.2026)

Mode 2 (stage 2) written as `07`; the fans changed to stage 2 after a while, without anyone touching the panel (user check):

| Time | Frames | Meaning |
|---|---|---|
| 147.87 s | `07:01` → `01:02 b7 01 00` | our request (page 60) |
| 147.90 s | `07:03 60 10` → `01:04 p00 02 36 01 11 02 10 0c 1a 02 01 00 …` | grant, our record 00 (17:01:54, mode 2) |
| 147.97 s | `02:04 p00` = our record | master forwards record 00 to the panel |
| 148.11 s | clock: mode **2**, run 1 | master takes the mode at once |
| 150.45 s | `04:04 p00` byte 8 `01` → `02` | fan slave: only the **last stage** changes, **byte 1 (mode) stays `01`** |
| 161.47 s | `02:04 p20` byte 8 `01` → `02` | panel gets the fan-slave copy |
| 250.11 s | `01:02 82 10` → `02:03 00 10` → `01:04 p00 02 23 03 11 … 02 01` | **the panel writes record 00 itself**, mode 2 (17:03:35) |
| 250.19 s | `04:04 p00` byte 1 `01` → `02` | fan slave switches to stage 2 (+40 ms) |

- The master accepts a record-00 write from `07`, but passes only the last stage to the fan slave. The running mode (fan p00 byte 1) is set only when **the panel** writes record 00, as in all earlier panel writes (fan slave changed within 40 ms).
- The panel picked the new mode up from the forwarded record and wrote it back about 100 s later by itself. Unknown whether this delay is a fixed panel cycle.
- Comparison from the panel in the same session: stage 1 at 542.08 s and stage 2 at 597.89 s, each `04:04 p00` bytes 1 **and** 8 changed 37 ms later, fans react at once (watt meter). The fans followed our write too (stage 2 from 250 s), the watt meter only lagged.
- Faster route: write **record 20** (fan p00 copy) to the master, see below.

### Record-20 write from `07`: fans switch at once (same session, 1231 s)

Record 20 = current fan p00 copy with bytes 1 and 8 set to `01` (stage 1); request `c7 01 00` (page 80), grant `07:03 80 10`, data `01 11 04 20 01 01 5a 00 7f 00 00 01 00 20 00 00 01 01 00 00`.

| Time | Frames | Meaning |
|---|---|---|
| 1231.13 s | `07:01` → `01:02 c7 01 00` | request |
| 1231.16 s | `07:03 80 10` → `01:04 p20 …` | grant, our record 20 |
| 1231.23 s | `02:04 p20` byte 1 `02` → `01` | master forwards record 20 to the panel |
| 1235.51 s | `04:04 p00` byte 1 `02` → `01` | fan slave on its next p00 slot; fans slowed down at once (user check) |

- The master takes **byte 1** (mode) from record 20 and sends it to the fan slave. **Byte 8 (last stage) stayed `02`**, and the clock frame stayed at mode 2, so the **panel display stayed at stage 2**.
- So the two records split the job: record 00 sets the master's mode (clock frame, panel display, fan byte 8); record 20 sets the running mode of the fan slave (byte 1). The panel writes only record 00 and the master then sets both fan bytes; a writer at `07` needs both writes.
- `novus_gui.py` therefore writes record 00 and then record 20 for a mode change (second write queued, started in the next poll after the first grant).

### `07` unticks itself: record a0 write (same session, 1524 s)

Record a0 = `00 32 00 dc 00 05 00 …` (byte 1 `02` → `00`, EWT-Klappe not present). In `07`'s numbering record a0 is page 00: request `87 01 00`, grant `07:03 00 10`, data `01 11 04 a0 00 32 00 dc 00 05 00 … a1`.

| Time | Frames | Meaning |
|---|---|---|
| 1524.05 s | `07:01` → `01:02 87 01 00` | request |
| 1524.08 s | `07:03 00 10` → `01:04 pa0 00 32 00 dc …` | grant, our record a0 |
| 1524.15 s | `02:04 pa0 00 32 00 dc …`, ack `01 00 0f f0` | master forwards record a0 to the panel |
| 1524.25 s | `07:01` | **last poll to `07`**, then the cycle is `02 04 05` only |

- Unlike unticking on the panel, the master sends **no** 16 × 16-page dump to `07`: it drops `07` at once. Fault code `00` throughout, `04`/`05` polled normally (about 10/s each).
- So a writer at `07` can leave the bus cleanly by itself. Ticking needs the panel (or another writer), because `07` is only polled while ticked.

### Mode write with both records, and data without a grant (`gui_20261216-175444`, 16.12.2026)

**Mode 1 as record 00 + record 20 (GUI "Set mode"):** request `b7` → grant `07:03 60 10` → record 00 (mode `01 01`) at 118.72 s; next poll request `c7` → grant `07:03 80 10` → record 20 (bytes 1 and 8 = `01`) at 118.92 s. Panel record 20 `1:02>01 8:02>01` at 118.99 s, clock mode 1 at 119.13 s, fan slave p00 bytes 1 and 8 at 122.37 s (its next p00 slot). Display and fans switched at once (user check). This is the complete mode write for a writer at `07`.

**Unsolicited data (no request, no grant):** at 188.11 s `07` answered a poll with `01 11 04 40 <record 40 unchanged>` instead of the poll reply. The master **ignored it**: no forwarding to the panel, no fault, the next poll to `07` came in the normal cycle (188.26 s). So the master takes data only after its own grant; a write needs a poll slot. (Not tested: an unsolicited frame in the standby gap; very likely ignored for the same reason.)

`00` is the broadcast address, but only for the clock frame: all 79 961 frames to `00` in all captures are type 00.

### Standby and power-on with EWT-Klappe ticked (`gui_20261216-175444`, `-180536`, `-181427`, `-182106`, `-182954`, 16.12.2026)

**Standby written by `07`:** record 00 mode `08 01` (record 00 only) → clock mode 8 at once, run 0 about 6 s later. From run 0 on the master polls **only `02`** (1/s) plus the clock (1/s); `04`, `05` and `07` are not polled at all (none in 70 s). Fault `00`: in standby the master does not miss `07`.

**Unsolicited writes in the standby gap** (about 960 ms idle after each clock frame): record 00 with mode 1, mode 0 (on) and mode 8 to the master `01`, and record 00 as "master" to the panel `02` (`02 11 04 00 …`). **All ignored**: no mode change, no write-back by the panel, no fault.

**Power-on (mains) while in standby, EWT-Klappe ticked, `07` not answering:**

| Time (`-181427`) | Bus |
|---|---|
| 290.1–290.7 s | scan polls 03, 06, 07 (3 fast polls), 12–17 |
| 290.7–291.7 s | dump to the panel (16 pages), pages to `04` (p00–p50) and `05` (p00) |
| 291.73–291.81 s | one poll each to `02`, `04`, `05`, `07` |
| from 291.81 s | **only polls to `07`, 1/s, no clock frames, no other polls** – indefinitely (minutes) |

- The master **waits for `07` at start-up without a time-out and without a fault code**. The panel is not polled, so it stays dark and cannot be woken (the 5 s press has no effect).
- As soon as `07` answered (`-182954`, GUI with Resume), the master went on at once: clock frames, mode 8, run 0 (it came back in standby, as before the power cut), panel polled 1/s again. No dump to `07` this time.
- **Consequence: with EWT-Klappe ticked the unit does not start after a power cut unless `07` answers.** A responder for `07` must be running (or the accessory unticked) before mains power returns.
- `novus_bus.py` now answers by itself when the master keeps polling the accessory (3 polls more than 0.5 s apart after a silence or in total), so the scan alone still never joins it.

### Writing at power-on (`gui_20261216-183844`, 16.12.2026)

The first poll to `07` after the power-on scan (the master waits there) carried a write request. **The master granted it at once**, before starting its normal cycle.

| Test | Our record 00 | Result |
|---|---|---|
| 1 (95.9 s, from standby) | mode `01 01` (stage 1) | grant +32 ms. Master forwarded record 00 to the panel as **`01 00`**; clock **mode 1, run 0**; fan slave p00 stayed `08` (standby); from 103 s only `02` polled. Panel showed stage 1, fans off. Panel stage changes then wrote `02 00` (byte 10 `00`) → clock mode 2, run 0, fans still off. |
| 2 (706.3 s, from that state) | `00 00` (on) | grant +31 ms; clock **mode 0, run 0**, fan slave byte 8 → `02` (4 s later), clock **run 1** at 721.0 s, fans at stage 2, normal cycle `02 04 05 07` (7.4/s each). Panel got mode `00` and showed **off**. |
| then | GUI "Set mode 2" (record 00 `02 01` + record 20) | panel shows stage 2 again, fans unchanged |

- **Record 00 byte 10 is the run state**, not a constant `01`. The master sets it; the panel copies it from the master's record 00 and writes it back with every mode change. With `00` there, panel stage changes did not start the unit.
- **Only mode 0 ("on") starts the unit.** A stage alone sets mode and stage but leaves it off. After our "on" the master kept mode 0 literally (the panel's own wake from standby showed the last stage instead; here the start state was "mode 2, run 0", which may explain the difference).
- So a remote wake is: "on" (mode 0), then, once run 1, the stage as record 00 + record 20. `novus_bus` does this for "At next power-on" (GUI).
- Device mask in the power-on dump: `b6` = 01 02 04 05 **07** (before: `36`). Bit 7 = `07`, set once `07` had answered at start-up.

### Modes 3, 5, 6 from `07` (same session, 16.12.2026)

GUI "Set mode" (record 00 + record 20), all with display and fans correct (user check):

| Time | Mode | Clock | Fan slave p00 |
|---|---|---|---|
| 1295.88 s | 3 (stage 3) | mode 3, run 1 | +26 ms: bytes 1 and 8 `02` → `03` |
| 1331.25 s | 5 (away) | mode 5, run 1 | +26 ms: bytes 1 and 8 → `05` |
| 1382.09 s | 6 (automatic) | mode 6, run 1 | +2.5 s: bytes 1 and 8 → `06` |

So the mode numbers 1–6 and 8 of the integration's `TFT_MODES` are all confirmed for writing. Open: whether the panel itself also sets byte 8 ("last stage") to `05`/`06` for away/automatic (our record 20 does).


### Pause test: how long `07` may be silent (`gui_20261216-233038`, 16.12.2026)

EWT-Klappe ticked on the panel at 219 s (panel write `d2` = record a0), unit running, `07` polled 7.2–7.4/s. GUI "Pause answering" (no poll replies, no acks):

| Pause | Polls to `07` not answered | Master during the pause | After the pause |
|---|---|---|---|
| 3 s (303.4 s) | 3 | after the first miss, one poll every **1.03 s** | 7.0/s at once, fault `00` |
| 6 s (366.5 s) | 6 | same | 7.0/s, fault `00` |
| 9 s (441.5 s) | 9 | same | 7.4/s, fault `00` |
| **12 s** (656.8 s) | 11, then **fault 97** at 667.2 s | same | `07`, `04`, `05` no longer polled; only clock + `02` (about 22/s each), clock still mode 1 run 1 with fault byte `61` |

- After a missed poll the master **polls only `07`**, once every 1.03 s: no clock frames, no panel or fan polls (9 s pause: 10 polls to `07`, nothing else but one late frame of each). The whole bus waits for `07`, as at power-on.
- After 11 misses (first miss + 10 retries, about 10.3 s) it gives up: fault 97, and from then on only the clock and the panel are polled. `04`/`05` are no longer served (the GUI's "093" watchdog fires 10 s later). Same as `ack07_0100`.
- **Recovery from fault 97 by a mains cycle, responder running (same log, 16.12.2026):** mains off at about 753 s for 15 s. Scan at 769.24 s (3 polls to `07`, not answered as a scan), dump to the panel (record a0 byte 1 `02`, EWT still ticked), first poll to `07` after the dump at 770.72 s answered at once, first clock frame 40 ms later with **fault `00`**, run 1 at 785.5 s. Last 10 s: `02`, `04`, `05`, `07` about 7.4/s each. So a socket power cycle with the responder running clears fault 97 without the panel.
- **A responder restart must stay under about 10 s;** 9 s was fine, 12 s gave fault 97. Even a short outage freezes the bus for its duration. A service restart (a few seconds) fits; a host reboot does not, and then needs a mains cycle with the responder running.

### Keep-alive next to the GUI (`keepalive_20261217-100402`, `gui_20261217-100543`, 17.12.2026)

`novus_keepalive.py --send` on a third converter connection (Home Assistant passive, GUI, keep-alive: the Waveshare accepts all three).

- EWT-Klappe ticked with only the keep-alive running: the master sent page 00 to `07` twice about 1 s apart without an ack (2 misses), the keep-alive took over and acked, then answered the polls. No fault.
- GUI started with Resume: one collision (one 0.95 s retry gap in the GUI log), keep-alive back to passive.
- GUI pause 8 s: 2 misses (1.03 s gaps), keep-alive active. When the pause ended **both answered every poll with no miss**: the converter queues two clients' replies one after the other instead of mixing them, so a returning client is not always seen as a collision. GUI pause 12 s afterwards: no gap at all (the keep-alive answered), no fault (before: fault 97 after 11 misses).
- Hence the probe: while active the keep-alive stays silent on one poll every N s; if the master moves on, someone else answers and it goes passive.
- `--probe 5` (now the default), `keepalive_20261217-101556`: GUI pause 8 s → 2 misses, takeover, one quiet probe miss during the pause, handback "found by a probe" 5 s after the pause ended. 3 misses in all, fault `00`.
- Open: while both answer, a GUI write request may lose against the keep-alive's plain reply (the master takes the first one); the GUI then reports "WRITE FAILED" after 3 s.

### Tick EWT-Klappe from the power-on scan: no grant (`gui_20261216-224900`)

Idea: the power-on scan polls `07` even with EWT-Klappe unticked (3 fast polls, 20 ms apart, e.g. 289.39/289.41/289.43 s in `-181427`). Answer one of them with a write request for record a0 and set byte 1 to `02`. Then a mains power cycle (remote socket) gives `07` bus access from any state, without the panel.

| Step | Frame |
|---|---|
| poll reply with request (07 page 00 = record a0) | `01 03 02 87 01 00 78` |
| expected grant | `07 02 03 00 10` |
| data | `01 11 04 a0 02 32 00 dc 00 05 00 00 00 00 00 00 00 00 00 00 a3` |

- GUI "At next power-on: tick EWT-Klappe (in the scan)". The request goes into the first poll to `07` after a bus silence of more than 3 s and is repeated on the next 2 scan polls. Once the grant arrives, the tool answers `07` polls (resume).
- `07` rather than `03`: same numbering (page 00 = record a0), and only the one address we keep answering anyway. Fallback if the scan gets no grant: `03` (`01 02 02 83 10 6c`), which must then also ack its pages until a mains reset.
- Open: does the master grant during the scan at all? Does the tick take effect in the same start-up?
- Answering the scan joins `07` even without a grant. Keep the tool running until the next mains reset.
- Replay of `-181427` with the option armed: request at 289.39 s, repeated twice, no grant in the recording (of course), "WRITE FAILED" after 3 s.

**Result (16.12.2026, EWT unticked, mains off ~17 s):**

| Time | Bus |
|---|---|
| 118.38–118.59 s | scan polls `03` ×3 and `06` ×3, 19 ms apart (no answer) |
| 118.606 s | poll `07`; our reply `01 03 02 87 01 00 78` (request page 00) |
| 118.636 s | poll `07` again after **30 ms**; our request again. **No grant.** |
| 118.666 s | scan goes on with `12` |
| 119.64 s | panel dump: device mask **`b6`** (07 registered) |
| 120.03 s | one page to `07`: page 00 = record a0 `00 32 00 dc 00 05 …` (EWT unticked); acked |
| 120.16 / 134.90 s | clock mode 1 run 0, then run 1; fault `00`. `07` never polled again (none up to 187 s) |

- Our own transmissions are not in the receive log (no echo from the converter). The master's timing shows that it got the reply: answered scan addresses get 2 polls 28–30 ms apart (`04`, `05`, `07` here), silent ones 3 polls 19 ms apart.
- **The scan registers a replying address but does not grant writes.** After the scan the master sends `07` record a0 once. With byte 1 `00` (unticked), it does not poll `07` after that.
- So a power cycle cannot tick EWT-Klappe by itself. `03` would very likely behave the same: it also gets only the scan polls.
- What does work: with EWT-Klappe **ticked**, every power-on waits for `07` and grants its writes (see "Writing at power-on"). Keep it ticked and keep a responder running. After a stall (fault 97), a mains cycle with the responder running should bring the unit back (verified from standby in `-182954`, not yet from fault 97). Only the initial tick needs the panel.
- `07` was registered (mask `b6`) by this test. Keep answering until the next mains reset.

### `03` with another type byte (`gui_20261216-231634`)

Both `03` joins answered the scan with the panel-style reply `03 10` and got no poll after the scan. Poll-reply byte 2 looks like a device type (`10` panel, `06` fan slave, `01` defroster/accessory). The GUI card "03 type test" answers `03` with `03 01 00` or `03 06 08` from the next scan on (standby → on at the panel is enough) and acks its pages. If the master then polls `03` regularly, `03` would have a write slot without any panel setting. Expected: no change, since even `07` gets regular polls only once ticked. `03` is registered from its first answer: keep answering until a mains reset.

**Result with `03 01 00` (16.12.2026, mains on at about 167.6 s):**

| Time | Bus |
|---|---|
| 167.670 / 167.699 s | scan polls `03`, both answered with `03 01 00` (2 polls, so the master heard us) |
| 168.92 s | device mask `3e` (03 registered) |
| 169.002 s | **one** page to `03`: page 00 = record a0 `00 32 00 dc 00 05 …` |
| 169.4 / 185.1 s | run 0, then run 1, fault `00` |
| up to 206 s | no further poll or page to `03` |

- **No regular poll slot**, as with `03 10`.
- But the **type byte changes what the master sends**: as a panel (`03 10`) `03` got the full 16-page dump; as an accessory (`03 01 00`) only record a0, exactly what `07` got with the same reply type earlier tonight. So byte 2 of the scan reply really is a device type, and the master treats a type-01 device at `03` like the accessory at `07`.

## Comparison with the LED unit from issue #10

Source: the passive recordings attached to [BenPru/novus300_Rs485#10](https://github.com/BenPru/novus300_Rs485/issues/10). That unit is a first-generation Novus 300 with an LED panel, a fan slave `04`, no `05`, and the same XOR framing. The files used are `fan.stages.json`, `boost-extract-supply.json`, `XOR.write.json`, `boost.json` and `boost-expiry-stage2.json`, recorded 26.11.–05.12.2026.

### Pages: same layout, the "setting" bytes differ, the "constant" bytes do not

| Page / bytes | Meaning (this reference) | TFT (this unit) | LED (#10) |
|---|---|---|---|
| p10 1–3 | supply fan % stages 1–3 | 38 / 55 / 74 | 17 / 50 / 80 |
| p10 4–9 | disbalance, int16 LE | 8 / 14 / 14 | 9 / 15 / 17 |
| p10 10–11 | boost / away minutes | 45 / 45 | 15 / 15. Boost actually ran 14:46:06 → 15:01:52. |
| p10 12–16 | unknown | `5a 02 64 01 00` | identical |
| p20 1–4 | bypass upper / lower | 21.0 / 13.0 °C | 21.0 / 18.0 °C |
| p20 5 | hysteresis | 0.5 K | **1.0 K** (`0a`) |
| p20 6–7 | unknown | `06 00` | identical |
| p20 8–9 | bypass motor end positions | 164 / 93 | **150 / 100** |
| p20 10–16 | unknown | `12 64 28 c8 00 00 11` | identical |
| p30 1–2 | min. supply temperature | 5.0 °C | 5.0 °C |
| p30 3 | unknown | `05` | `05` |
| p30 4–5 | bypass closed below | 12.0 °C | **13.0 °C** (`82 00`) |
| p30 9–10 | frost ECO | −2.0 °C | −2.0 °C |
| p40 | unknown | `11 14 50 50 32 14 be 50 0x` | identical; byte 9 also alternates 0/1 |
| p50 | 7-stage table | 17/29/41/53/65/74/100 | identical |
| `02:04` pf0 3–7 | total operating time | 13 y 171 d | 14 y 307 d |
| `02:04` pf0 8–12 | fan operating time | 13 y 86 d | 14 y 108 d |
| `02:04` pf0 13–16 | maybe filter | `7c` = 124 days | `81` = 129 days |

Conclusions:
- Hysteresis (p20 byte 5), bypass closed below (p30 bytes 4–5) and the motor end positions (p20 bytes 8–9) differ between the units. This supports reading them as settings or calibration.
- p10 bytes 12–16 and p20 bytes 6–7 and 10–16 are identical on both units. They are probably constants or factory defaults, so they are low priority.
- The LED unit counts its operating time in `02:04` pf0 as well, also every 60 s.

### Fan-slave page 00: LED-only fields

LED p00 reads `03 01 4d 00 7f 00 00 03 00 d6 19 00 07 04 01 00` (boost, stage 7). This unit reads `01 01 00 04 7f 00 00 01 00 c0 a8 00 01 01 00 00`.

| Bytes | TFT | LED |
|---|---|---|
| 1 / 8 | mode / last stage | always `03` |
| 3 | `00` | 85 (26.11) → 84 (28.11) → 80 (01.12) → 77 (05.12): slowly falling. Unknown. |
| 10–11 | constant `c0 a8` = 43200 | **counter, +1 every 3.02 min**, see below |
| 13 | always `01` | LED stage 1–7 |
| 14 | `01` | air mode: 1 supply+extract, 2 extract only, 3 supply only, 4 boost |
| 15 | always `00` (14,922 pages) | always `01` (167 pages) |

Byte 15 tells the panel type (19.12.2026). The same byte in panel record 20 (`02:20`, `01:20`) agrees in all recordings. The 2016 Arduino project [paulFanSpeed](https://github.com/arduinoProjz/paulFanSpeed) (written for a Focus 200) uses it the same way: record 20 data byte 14, not counting the page byte, 1 = LED, 0 = TFT. We have recordings of three units only, so it might describe the unit's configuration rather than the panel itself.

**Second TFT unit (issue #10, recorded 19.12.2026, level 2):** p00 `02 01 00 04 7f 00 00 02 00 00 e1 00 01 01 00 00`, p10 `1c 36 44 00 00 fe ff fc ff 0f 1e 78 02 64 03 00`.

- Byte 15 is `00` here too, but its fan slave answers the poll with status `15`, like the LED unit. The poll status therefore does not tell the panel type.
- p10 byte 12 = `78` (120) and the p00 counter is 57600 = 120 days in 3-minute steps, with 0 days left: byte 12 is the filter interval and the counter stops there.
- Record a0 byte 1 was `02` in a page sent to `07` (never acked) and `04` in the last record the panel wrote. The meaning of `04` is unknown.

The bytes 10–11 counter (uint16 LE):

| Recording | Value |
|---|---|
| 26.11 18:51 | 2416 |
| 28.11 14:24 | 3281 |
| 01.12 20:20 | 4830 |
| 05.12 14:02 | 6615 |

- The rate between every pair of recordings is the same, 3.02 min per step. Extrapolated, the counter started at 0 on **≈ 21.11 17:00**.
- The mains reset after the write fault on 28.11 did **not** reset it, so it is stored permanently.
- Hypothesis: filter runtime since the last filter reset, in 3-minute units. Check whether the owner reset the filter around 21.11.
- On this unit, 43200 would be a fixed value, for example 90 days in 3-minute units or 30 days in minutes.

### Short writes: data frames carry a byte address (`gui_20261217-011500`, 17.12.2026)

A data frame is `[dest] [len] 04 [address] [1–16 bytes] [xor]`. The address byte is a byte address in 16-byte records (record = address & f0, byte = address & 0f, +1 in the 1-based byte numbers used here), and len = 1 + number of bytes. Full pages are the special case address = record, 16 bytes (len `11`).

The fan slave uses one-byte writes to the master after its grant:

| Frame | Meaning | Seen |
|---|---|---|
| `01 02 04 28 05 d4` | record 20 byte 9 := `05` (fault "Zuluft.temp zu niedrig") | 114× overnight 17.12. |
| `01 02 04 28 00 d1` | record 20 byte 9 := `00` (fault cleared) | 114× |
| `01 02 04 20 01 d8` | record 20 byte 1 := `01` (boost over, back to stage 1) | `join03_send_20261216-120141`, 2900.82 s |

- Until 17.12.2026 `novus_bus`, the GUI and the integration only accepted len `11` for type 04, so these frames were dropped as "discarded bytes" (1368 bytes overnight, 0 after the fix).
- The grant (`04:03 00 10`) still says 16 bytes: it is the maximum, not the length.
- **One-byte writes from `07` work** (`gui_20261217-122217`, 17.12.2026, bypass upper threshold, record 40 byte 1):

  | Time | Frame | Meaning |
  |---|---|---|
  | 272.08 s | `01 03 02 d7 01 00 28` | poll reply: request page a0 (= record 40 in 07 numbering) |
  | 272.11 s | `07 02 03 a0 10 48` → `01 02 04 40 cd 74` | grant, then record 40 byte 1 := `cd` (21.0 → 20.5 °C) |
  | 272.16 s | master → `02` page 40: `cd 00 82 …` | forwarded to the panel 48 ms later |
  | 276.55 s | master → `04` page 20: `cd 00 82 …` | forwarded to the fan slave 4.4 s later |
  | 308.86 s | `01 02 04 40 d2 6b` | restored to `d2` (21.0 °C); panel 48 ms, fan slave 2.6 s later |

  Bytes 2–16 of record 40 stayed as they were; no fault, no missed poll. The master treats a short write from `07` like one from the fan slave, so a setting can be changed without a copy of the record. The panel always writes full records.
- **Mode via record 20 byte 1 alone is not enough** (`gui_20261217-123154`, 17.12.2026): `01 02 04 20 02 db` (stage 2) after grant `07 02 03 80 10`. The master forwarded record 20 to the panel (+48 ms) and the fan slave (+0.6 s, byte 1 `01` → `02`), but the clock stayed **mode 1, run 1** and the panel kept showing stage 1; the panel did not write record 00 (unlike after the fan slave's boost expiry). Next: record 00 byte 9 := mode (`01 02 04 08 0m`, request `b7`) first, then record 20 byte 1, like the full-record path.
- **Mode by two one-byte writes works** (`gui_20261217-123635`, 17.12.2026, stage 1 → 2, user check: panel and fans at 2):

  | Time | Frame | Meaning |
  |---|---|---|
  | 40.47 s | `01 03 02 b7 01 00 48` → grant `07 02 03 60 10` | request record 00 (page 60 in 07 numbering) |
  | 40.51 s | `01 02 04 08 02 f3` | record 00 byte 9 := `02` |
  | 40.55 s | master → `02` page 00: `02 06 0d 0c 03 11 0c 1a 02 01 …` | master's record 00 to the panel: its own time, mode `02`, run `01` |
  | 40.66 s | `01 03 02 c7 01 00 38` → grant `07 02 03 80 10` | request record 20 |
  | 40.69 s | `01 02 04 20 02 db` | record 20 byte 1 := `02`; master → panel page 20 at 40.74 s |
  | 40.87 s | clock **mode 2, run 1** | first clock after the write |
  | 43.61 s | panel `82 10` → grant → `01 11 04 00 02 08 26 0c 03 11 0c 1a 02 01 …` | the panel writes record 00 itself (mode 2, run 1) |
  | 43.69 s | master → `04` p00: bytes 1 and 8 `01` → `02` | fan slave switched |

  - The master takes record 00 byte 9 as the mode and keeps its time and run state, so the run-state byte is never at risk.
  - The fan slave got the new mode only after the panel's own write (3.2 s), not directly from our record 20 byte.
- **Record 00 byte 9 alone is enough** (`gui_20261217-124031`, 17.12.2026, mode 2 → 1; user check: display at once, fans followed):

  | Time | Frame | Meaning |
  |---|---|---|
  | 161.35 s | `01 03 02 b7 01 00 48` → grant `07 02 03 60 10` | request record 00 |
  | 161.39 s | `01 02 04 08 01 f0` | record 00 byte 9 := `01` |
  | 161.43 s | master → `02` page 00: `02 06 0d 0c 03 11 0c 1a 01 01 …` | panel gets mode 1, run 1 (+44 ms) |
  | 161.58 s | clock **mode 1, run 1** | |
  | 163.19 s | master → `04` p00 byte 8 `02` → `01` | in the master's 5 s page cycle to the fan slave |
  | 163.99 s | panel writes record 00 itself (mode 1, run 1) | |
  | 164.02 s | master → `04` p00 byte 1 `02` → `01` | fan slave switched |

  - One 6-byte frame changes the mode; no record 20 write needed. The fan slave follows within one 5 s page cycle (here 1.8 s + 0.8 s).
- **Standby by one byte works too** (`gui_20261217-124031`, 17.12.2026, GUI "Write one byte": record 00 byte 9 := `08`; user check: unit went to standby):

  | Time | Frame | Meaning |
  |---|---|---|
  | 701.95 s | `01 03 02 b7 01 00 48` → grant `07 02 03 60 10` | request record 00 |
  | 701.99 s | `01 02 04 08 08 f9` | record 00 byte 9 := `08` |
  | 702.03 s | master → `02` page 00: `02 06 0d 0c 03 11 0c 1a 08 01 …` | panel gets mode 8 (run still `01`) |
  | 702.18 s | clock **mode 8, run 1** | normal cycle `02 04 05 07` goes on; fan slave still reports `1d` |
  | 708.04 s | clock **mode 8, run 0** | 6 s later: the master stops; from here only `02` and the clock, 1/s |

  - No page to the fan slave in those 6 s and no panel write afterwards; the master runs the stop itself.
  - After that `07` is no longer polled, so the way back is the panel (5 s press) or "At next power-on".
- **Power-on wake by one-byte writes works** (`gui_20261217-131203`, 17.12.2026; standby by `01 02 04 08 08` at 240.70 s, mains off/on, "At next power-on" armed with stage 2):

  | Time | Frame / event | Meaning |
  |---|---|---|
  | 297.5–298.1 s | scan 03, 06, 12–17 | power-on scan; device mask `36` |
  | 299.22 s | `01 03 02 b7 01 00 48` → grant `07 02 03 60 10` | first slow poll to `07`: request record 00 |
  | 299.25 s | `01 02 04 08 00 f1` | record 00 byte 9 := `00` (on) |
  | 299.30 s | master → `02` page 00 byte 9 `08` → `00` | |
  | 299.45 s | clock **mode 0, run 0** | |
  | 299.58 s | clock **mode 1, run 0** | the master replaced 0 by the last stage itself (the full-record wake of 16.12. stayed at mode 0) |
  | 313.99 s | clock **mode 1, run 1** | running 14.8 s after the write |
  | 314.11 s | `01 02 04 08 02 f3` | stage 2; clock mode 2 run 1 at 314.30 s, fan slave byte 8 at 314.59 s, byte 1 at 316.71 s (after the panel's own record 00 write) |

  - The bus clock was right after the mains cycle (13:18:08), so the master keeps its time across a power cut; the host time of the full-record wake is not needed.
  - No fault. The whole remote cycle (standby, mains cycle, on, stage) now uses only `01 02 04 08 0m`.
- The LED-unit sequence below (#10) was decoded with the old parser; it may contain short frames to `01` as well.

### Write handshake: the fan slave can write too (boost expiry)

On the LED unit, the **fan slave `04` ends boost itself**. The same sequence ran twice, one cycle apart:

```
04 00 01 fb                                  master polls 04
01 03 02 84 06 15 69                         04 replies with 0x80 set (normally 04 06 15)
04 02 03 00 10 eb                            master grants to 04
02 11 04 20 03 01 4d … 00 07 01 01 00 32     04 → panel record 20: byte 14 boost 04 → 01
01 00 0f f0                                  ack
… next cycle, same handshake …
02 11 04 20 03 01 4d … 00 02 01 01 00 37     byte 13 stage 07 → 02
```

What this shows:
- A device other than the panel can ask for a grant, so the grant mechanism is generic. The granted device chooses the destination: `04` wrote directly to the panel, without the master relaying.
- The request and grant frames are byte-identical whether the unit returns to stage 1 (`boost.json`) or stage 2 (`boost-expiry-stage2.json`). So the fan slave stores the stage to return to after boost internally; nothing on the bus carries it beforehand.
- On this TFT unit the fan slave writes the same way at boost expiry: see "Boost expiry on the TFT unit" below (16.12.2026).

### Grant byte = page number in the writer's own numbering

| Writer | Request (poll reply) | Grant | Page that follows |
|---|---|---|---|
| TFT panel (this unit) | `82 10` | `02:03 00 10` | `01:04` p00: time + mode command |
| LED panel (#10) | `92 10` | `02:03 20 10` | `01:04` p20: full copy of fan-slave p00 with new byte 13/14 |
| fan slave 04 (#10) | `84 06 15` | `04:03 00 10` | `02:04` p20: its own p00, written to the panel's copy of it |
| TFT panel (this unit, Setup/Bypass) | `a2 10` | `02:03 40 10` | `01:04` p40: bypass settings (copy of fan-slave p20) |

How to read the table:
- Grant byte 2 (`10`) is the length: 16 bytes after the page byte.
- Grant byte 1 equals the request flag's **bits 3–6** shifted left by one: page = `(flag & 0x78) << 1`. The sender is bits 0–2 (`flag & 0x07`). Seen: `82` → `00`, `92` → `20`, `9a` → `30`, `a2` → `40`, `aa` → `50`, `ca` → `90`, `d2` → `a0`, `84` → `00`. Corrected 16.12.2026: earlier notes said bits 4–6, which only fits even pages.
- With the rotating record numbering above, all three cases are consistent: **grant byte 1 = the page in the writer's own numbering.** In the panel's numbering, record 00 is the time/mode page and record 20 is fan-slave p00. The fan slave's own p00 sits at the panel's record 20.
- For a writer at `03`, the grant therefore means whatever `03`'s numbering says. That numbering is **not** the panel's (see the next section).

### Settings write: the panel writes the bypass setup as record 40 (`join03_send_20261216-120141`)

Seen on 16.12.2026 during the `03` observation run, while the user opened Menü/Setup (bypass screens) without changing anything. Times are seconds into the run.

| Time | Poll reply | Grant | Data frame to `01` |
|---|---|---|---|
| 1655.8 s | `82 10` | `02:03 00 10` | page 00: time + mode `04 01` (boost still active) |
| 1707.6 s | `a2 10` | `02:03 40 10` | page 40: `d2 00 82 00 05 06 00 a4 5d 12 64 28 c8 00 00 11` |
| 1769.6 s | `a2 10` | `02:03 40 10` | page 40: same data |
| 1780.1 s | `a2 10` | `02:03 40 10` | page 40: same data |
| 1795.2 s | `82 10` | `02:03 00 10` | page 00: time + mode `04 01` |

What this shows:
- Page 40 is panel record 40 = copy of fan-slave p20: bypass upper/lower threshold 21.0/13.0 °C, hysteresis 0.5 K, motor end positions 164/93 (see "Bypass" above). The panel wrote the unchanged values back, probably once per confirmed or left Setup screen.
- **Settings use the same handshake as the mode command**: request flag in the poll reply, grant with the page, then the full 16-byte record to the master. Only the page differs.
- For the panel, request bits, grant page, data page and record number all agree: `a2` → grant `40` → data page `40` = record 40.
- The time/mode page (record 00) was written on entering and leaving the menu, with the mode unchanged.
- In this capture the master did not report a change to `04` p20 or to `03`. That fits unchanged data: the script only logs changes, and `03` gets no updates after its start-up dump.

Consequences:
- A bypass threshold is a better first write test than the mode: we choose the value, the menu shows it, and it is easy to set back. The candidate is the panel's own frame with one changed byte, e.g. upper threshold 21.5 °C = `d7 00`.
- What is still missing is a writer address that the master polls regularly (see "Angeschlossene Geräte" and the poll-slot question).
- Open: does the master forward a changed record 40 to `04` as p20? Test by changing one bypass value at the panel during a dry run.

### Page numbering per address (`join03_send_recovered.txt`, `join06_07.txt`, `join12_13.txt`)

The successful join as `03` (15.12, bus clock 19:00:38–19:03:46) was recovered from the terminal output. The raw log of that run was overwritten by a later dry run. The master sent `03` these 16 pages:

| `03` page | Content | Panel record |
|---|---|---|
| 00 | `00 32 00 dc 00 05 …` | a0 |
| 10–30 | all zero | b0–d0 |
| 40 | device mask **`00 00 3e`** | e0 |
| 50 | operating counters (13 y 172 d 14:36) | f0 |
| 60 | timestamp 14.12 22:00:03 | 00 |
| 70 | `0e 55 55 …` | 10 |
| 80 | fan-slave p00 | 20 |
| 90 / a0 / b0 | p10 / p20 / p30 | 30 / 40 / 50 |
| c0 / d0 | p40 / p50 | 60 / 70 |
| e0 | defroster page | 80 |
| f0 | `00 00 0a f4 01 …` | 90 |

So **`03` page n = panel record n + a0**, modulo 0x100.
- The mask is `0x3e` instead of `0x36`: bit 3 is set, so `03` counted as connected. This is the third confirmation of the bitmask.
- The timestamp fits "last mains power-on": the first mains reset on 15.12 came later.

Offsets seen so far:

| Address | Its page 00 = panel record | Source |
|---|---|---|
| `02` | 00 | power-on dump |
| `12` | 00 | `join12_13.txt` |
| `03` | a0 | recovered `--send` run, joined alone |
| `07` | a0 | `join06_07.txt`, joined right after `06` |
| `06` | 90 | `join06_07.txt` |

`03` (alone) and `07` (after `06`) got the same offset, so it looks fixed per address rather than a continuing send counter.

Working model: the master holds one 16-page table, and each address's page 00 is its own block in it. In panel records:

| Block | Panel record |
|---|---|
| panel `02` (time/mode) | 00 |
| fan slave `04` | 20 |
| defroster `05` | 80 |
| `06`-type device | 90 |
| `03`/`07`-type device | a0 |
| other slots (zero) | b0–d0 |

`12` breaks the pattern, because it got offset 00 like the panel. That is unexplained.

### Boost expiry on the TFT unit (`join03_send_20261216-120141`, 16.12.2026)

Boost started at the panel at 12:13:53 (bus clock) and ran out by itself at 12:58:53, so it lasted **exactly 45 min**. Times are seconds into the run.

| Time | Frame | Meaning |
|---|---|---|
| 201.3 s | `01:02 82 10` → `02:03 00 10` → `01:04` p00 `… 04 01 …` | panel starts boost (mode bytes 1 and 8 = `04`) |
| 201.4 s | `04:04` p00 bytes 1 and 8: 01 → 04 | master forwards the mode to the fan slave |
| 2900.80 s | `01:02 84 06 1d` | fan slave asks to write (0x80 + its normal status `1d`) |
| 2900.82 s | `04:03 00 10` | grant: page 00 in the fan slave's own numbering |
| 2900.821 s | `01 02 04 20 01 d8` | fan slave: **short write to the master**, record 20 byte 1 := `01` (found 17.12.2026; the parser dropped it before) |
| 2900.85 s | `02:04` page **20**: `01 01 00 04 7f 00 00 01 00 c0 a8 00 01 01 00 00` | the master sends the updated record 20 to the panel |
| 2902.59 s | `01:02 82 10` → `02:03 00 10` → `01:04` p00 `… 01 01 …` | 1.7 s later the panel sends the mode command to the master |
| 2902.67 s | `04:04` p00 bytes 1 and 8: 04 → 01 | master forwards it to the fan slave |

What this shows:
- **The fan slave runs the boost timer** (45 min on this unit). Nothing on the bus counts down.
- **The mode travels in a loop:** fan slave → panel (record 20) → panel → master (record 00) → fan slave. The master took the change from the panel, not from `04` directly.
- Unlike the LED unit (two writes: boost byte, then stage byte), this unit's fan slave sent **one** write with bytes 1 and 8 changed together.
- **Corrected 17.12.2026:** the fan slave did not write to the panel. It sent the one-byte write `01 02 04 20 01` to the master, and the master passed record 20 on to the panel. So every write seen goes to the master `01`. The data frame's address byte is in the master's numbering (record 20 = fan-slave p00); the grant page is in the writer's numbering (`00`).
- The panel then re-sends the mode (record 00) itself, 1.7 s later.

### Poll slots: joined devices are not polled (16.12.2026)

| | Device mask (record e0) | Polled after the scan |
|---|---|---|
| normal | `36` = 01 02 04 05 | `02`, `04`, `05` (about 20/s each) |
| joined as `03` (15.12 and 16.12) | `3e` | `03`: 2 polls (scan only), then pages once, never again |
| joined as `06`+`07` | `f6` | `06`/`07`: 2 polls each, then nothing |

- A device that joins via the scan enters the mask and gets the 16-page dump once. It gets **no regular poll slot** and no updates afterwards. In 50 min `03` received nothing after start-up, not even after the boost or the bypass writes.
- A device can only ask to write in its poll reply. So an address without a regular poll slot cannot write.
- Both `03` joins happened at **standby → on**, not at a mains cycle: the panel wrote "on" (record 00 `00 00`), and about 5 s later the master ran the same scan as at mains-on (`03`, `06`, `07`, `12`–`17`). In `join03_send_20261216-120141` this was at 62.6 s → 67.7 s. `03` answered both scan polls and got the 16-page dump, then no poll in the remaining 49 min. `03` never asked to write (the script never sets the flag), so it never had a write slot. The only chance would have been the 2 scan polls, and the scan grants nothing (see "Tick EWT-Klappe from the power-on scan").
- The menu "Angeschlossene Geräte" still showed only the 4 ticks while `03` was joined. It shows the **configuration**, not the mask. Under Setup the user can tick "EWT-Klappe" and "Heizregister". The configured devices are probably the poll list. (Test 16.12.2026: a ticked accessory gets pages, not polls, at least while it does not ack.)
- Poll replies (all captures): panel `02 10`, fan slave `04 06 xx`, defroster `05 01 00`, on both TFT and LED units. Byte 2 looks like a device type (`10` panel, `06` fan slave, `01` defroster). Byte 3 is a status, present only on the fan slave and defroster. The write flag never changes byte 2.
- Defroster traffic is minimal: every poll answered with `05 01 00`; one config page at start-up, acked. It never sends data.

**Done 16.12.2026:** see "Settings test 16.12.2026". Ticked accessories are not polled; the master sends them their config page and waits for an ack.

### Consequences for a writer at `03` (superseded 16.12.2026)

> **Superseded.** `03` gets no regular poll slot after joining (see "Poll slots" above), so it cannot send a write request at all. The data page byte uses the destination's numbering (see "Boost expiry on the TFT unit"), so the page-60 candidate below would at best have sent page 00. Kept for the record.

- **Withdrawn candidate:** `01 02 02 83 10 6c` with the expected grant `03 02 03 00 10 ec`. In `03`'s numbering it would request page 00 = panel record a0, which is an unknown settings block (`32 00` 50, `dc 00` 220, `05`). It is not the time/mode command page.
- In `03`'s numbering, the panel's time/mode page is page **60** and the fan-slave p00 copy is page **80**. (Earlier note: "bits 4–6 can only encode even pages". Wrong; bits 3–6 encode all 16 pages.)

Page-60 candidate, with checksums verified against known frames:

| Frame | Bytes |
|---|---|
| request | `01 02 02 b3 10 5c` |
| expected grant | `03 02 03 60 10 8c` |

- **Settled 16.12.2026 (destination numbering, see "Boost expiry on the TFT unit"): which numbering the data frame's page byte uses.**
  - Fan slave: the grant said `00` (its own numbering), but the data frame carried page `20` (the destination's, i.e. the panel's numbering).
  - Panel → master: both numberings are the same, so these cases cannot tell.
  - From `03` to the master, the command would therefore be either `01:04` page `00` (master/panel numbering, matching the fan-slave case) or page `60`.
- **Done 16.12.2026:** natural boost expiry captured on this TFT unit (see "Boost expiry on the TFT unit").

### Other #10 observations

- The issue's withdrawn write beta answered the master's poll as `02`, the real panel, with `92 10`. The real panel answers the same poll, so the replies collided. The unit then showed the fan-slave communication fault, cleared only by a mains reset.
- The LED panel sends no `01:04` p00 time/mode command. It drives the 7-step stage (byte 13) and the air mode (byte 14) through record 20. The TFT panel drives the mode (byte 1) through p00.

## Not yet matched

- Software versions: see the capture plan above.
- Heizregister / EWT-Klappe: found 16.12.2026 (records 90/a0, addresses 06/07). Records b0–d0 are still unexplained zeros.
- Still unexplained:
  - p10 bytes 12–16 (identical on the LED unit, probably constant);
  - p20 bytes 6–7 and 10–16 (identical on the LED unit, probably constant);
  - fan-slave p00 byte 3 and bytes 10–11 (a counter on the LED unit, constant here);
  - why `12` gets the panel's page offset (00) while `03`/`07` get a0 and `06` gets 90;
  - which numbering the page byte of a data frame uses (writer's or destination's);
  - panel records 90 and a0, which may be the own blocks of the `06`-type and `03`/`07`-type devices;
  - p30 byte 3 and the frost SICHER value and mode;
  - p40.
- Screenshots of the remaining Setup screens (Filter, Defroster, Zeitprogramm, Stoßlüftung/Abwesend, Service) would help.
