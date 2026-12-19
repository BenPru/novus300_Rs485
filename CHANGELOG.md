# Changelog

Date-based versioning: `YEAR.MONTH.DAY`. Deutsch: [CHANGELOG.de.md](CHANGELOG.de.md)

## 2026.12.19b1: first-generation Novus (XOR bus) for LED and TFT panels, write access via EWT-Klappe (beta), REAL_COM

### Highlights
- **One `xor` profile** for all XOR units (Novus up to serial number 14999), with the LED/button panel (issue #10) or the TFT panel. The panel is **detected from the bus** and saved; the integration then reloads once with the matching entities. The pre-release `xor_tft` profile is migrated to `xor` with the TFT panel saved.
  - Detection signs: fan page `00` (TFT mode in byte 1 is not `03`; LED bytes 13/14 are not `01 01`), a clock mode other than `03`, or the TFT panel's record-00 write request `82 10`. Only "TFT stage 3" and "LED stage 1, supply and extract" look alike there; byte 15 tells them apart (`00` TFT, `01` LED; the same in all recordings and in the 2016 Arduino project paulFanSpeed). The first decision needs 3 agreeing and no contradicting signs; a saved panel is replaced only after 20 contradicting and no supporting signs. The fan slave's poll status is not used: a TFT unit in issue #10 sends `15` like the LED unit, which left the panel undecided and hid the write access option and the ventilation mode.
- **Both panels** now get run state, operating/fan time, level percentages, boost/away minutes and the bypass thresholds (pages `10`, `20`, `f0` and the clock have the same layout).
- **New for both panels: `sensor.novus300_filter_time_remaining`** (the LED panel's "Filterwechsel" LED). Unit `04` page `00` byte 3 is the whole filter days left (90 after a reset, 0 when due); bytes 10-11 count the run time since the filter reset in 3-minute steps (43200 = 90 days, capped). The sensor is precise to 3 minutes while page `10` byte 12 (90 on both units, probably the interval, not panel-confirmed) agrees with byte 3, else whole days. Confirmed by the LED unit's countdown from its reset on 21.11.2026 and the TFT unit's reset on 16.12.2026. Raw values in `xor_filter_days`, `xor_filter_runtime`, `xor_filter_interval_days`.
- **TFT panel** maps onto the regular entities:
  - `select.novus300_ventilation_mode` (state): unit `04` page `00` byte 1; 1-3 levels, 4 boost, 5 away/minimum, 6 automatic, 8 standby; the last manual level is the attribute `last_manual_level`
  - `switch.novus300_power` (state, run state): clock bytes 8/9
- **LED panel** keeps `sensor.novus300_xor_fan_stage` (1-7) and `sensor.novus300_xor_operating_mode`, and gains the power switch (run state). On the LED unit the run flag is 0 while only one fan runs, so it is shown as `unknown`, never `stopped`.
- **Messages and bus faults, both panels:** `sensor.novus300_message` now also works on XOR, from clock byte 0: `05` supply air too cold (frost stop), 90 + X (`0x5a` + X) = bus fault: device X does not answer, shown as "Busfehler Gerät X" with the name in brackets where known (2 Bedienteil, 3 zweites Bedienteil, 4 Lüfterslave, 5 Defroster, 6 Heizregister, 7 EWT-Klappe), e.g. 097 = "Busfehler Gerät 7 (EWT-Klappe)". A communication fault also raises a **repair issue** with the cause and how to clear it; it disappears with the fault. Confirmed in the recordings (097 with EWT ticked and `07` silent, 093/095 from join tests, 094 on the LED unit, `05` frost stops). Diagnostics gain the fault, whether EWT-Klappe is ticked (panel record `a0` byte 1 = `02`, read only from frames the panel sent), seconds since each address was last polled, and poll replies seen per address (a reply from `07` means another device answers there).
- **Quiet history:** the per-second sensors (XOR frames received, bus clock, last XOR page) are no longer created for either panel and are removed from the entity registry; frame counts, clock and clock drift stay in the diagnostics.
- **Read-only without write access:** every write raises before anything is sent unless write access via EWT-Klappe is on (TFT panel, below). Not available on the bus: temperatures, bypass state.
- **REAL_COM:** `socket://` connections detect the ZLAN/Waveshare REAL_COM protocol from the first bytes and decode it (`FA 01 01` header, `FA 00` escape, registration packet). Writes are refused on a REAL_COM connection until the converter's handling of `FA` in sent data is verified. Diagnostics gain a `transport` section.

- **Write access via EWT-Klappe (beta, TFT panel only, off by default):** a new options dialog turns it on. It explains the procedure (enable, then tick EWT-Klappe at the panel) and the risk (Home Assistant away for more than about 10 s: fault 097, and with EWT-Klappe ticked the unit does not start after a power cut until `07` answers; the optional keep-alive avoids both), shows the current status, and refuses to enable while the bus shows no data, a bus fault, another device answering at `07`, or a REAL_COM converter. It also checks who answers `07` before enabling, from the master's polls over 30 s (another client of the same converter is never seen directly): the keep-alive is recognized by its check pause (a single repeated poll about every 5 s) and shown in the status; a responder that never pauses (another Home Assistant with write access, the GUI tool) blocks enabling. **"Enable anyway (07 check)"** overrides only this guess, for when it is wrong; replies seen on the bus, faults and the other limits still apply, and the box is not stored. Checked against the recordings: keep-alive alone in all 633 checks of a 6467 s recording, a steady GUI never taken for the keep-alive. Switching it off just returns to read-only: Home Assistant stops answering at `07` and EWT-Klappe stays ticked, so a keep-alive takes `07` over within about 5 s (tested on the unit 17.12.2026); without one, untick EWT-Klappe at the panel. Unregistering `07` is a separate action, the button `button.novus300_ewt_untick` ("Unregister EWT-Klappe (07)", created only with write access): it unticks EWT-Klappe from `07` as tested, writing the full record a0 as the master has it (page 00 of its dump to `07`, or its copy to the panel) with byte 1 = `00`; the master then drops `07` without a fault. The master sends record a0 to `07` only when `07` joins, so after a restart the button may ask to untick at the panel instead. With it on, the regular entities write through `07` (record 00 byte 9, as tested on the unit): `select.novus300_ventilation_mode` (levels 1-3, boost, away, automatic), the boost button (created only with write access), and `switch.novus300_power` **off** (standby, mode 8). Each write waits for the grant, the master's copy to the panel and then the unit's own report of the new mode or run state. **Switching on is not possible from Home Assistant:** in standby the master does not poll `07`; the switch says to switch on at the panel. Without write access the error now points to the option. Live-tested from `07` on 17.12.2026 and released with write access: the **fan levels 1-3 (supply %) and the boost and away durations** in "General and unit settings" (one-byte writes to record 30, changed values only; the filter interval is not writable on the XOR bus), the **filter reset** button and service (record 20 byte 4 bit 0; confirmed by the cleared run-time counter), and **clock synchronization** (service and the daily sync option): the full record 00 with byte 1 = `01`, as the panel sets the clock, built at the moment the master grants, with the unit's current mode and run state. **Fan imbalance per level (live-tested from `07` on 18.12.2026: level 1 8 → 9 → 8 %, panel and fan slave followed, no fault):** now read on both panels from record 30 bytes 4-9 (signed 16-bit little-endian, whole percent; matches the TFT panel's 8/14/14 % and the LED unit's 9/15/17 %) and, with write access, shown in "General and unit settings" (−50 to +50 %, step 1; blank until read). A changed imbalance goes as one two-byte write per level (`01 03 04 <33/35/37> <low> <high>`), so the value never passes through a wrong sign and no other byte is touched. The frost threshold (record 50) stays read-only: written from `07` it reached the panel and the fan slave but not the defroster.
- **Groundwork for writing:** `xor_responder.py` is the EWT-Klappe at `07` as a state machine without I/O, ported from the tested GUI (`novus_bus.Session`). It answers polls (`07 01 00`) and acks pages to `07`, never answers the power-on scan, another address or anything before the master has shown that EWT-Klappe is ticked (a page to `07` or three polls outside the scan; a mains cycle needs a new join), and carries one write at a time: request flag `0x80 | ((page >> 1) & 0x78) | 07`, grant, data frame (full record or 1-15 bytes), repeated for up to 8 s while another client (the keep-alive handing back) answers first. The coordinator runs it in the reader thread (replies go out at once, not through Home Assistant's event loop) once writing is enabled. `async_write_xor(record, byte, data)` takes only whitelisted writes (mode, bypass upper threshold), refuses frames containing `FA` over REAL_COM, waits for the grant and confirms the write by the master's copy to the panel within 2 s. Our own frames read back by a USB RS485 adapter are dropped (once each; the network converter never echoes); a reply from another device at `07` stops the responder and blocks writing. Stopping the integration while joined logs that fault 097 follows unless the keep-alive runs.

### Notes
- **Every test run replays all local recordings** (`tests/test_recordings.py`): 54 captures of one TFT unit, one of a second TFT unit and the 15 LED recordings (both issue #10). Panel detection is never contradicted and right in every recording with at least 3 signs (the others are under 5000 bytes); framing loses at most 1 % of bytes; modes, stages and counters are plausible; the filter time counts down and agrees with the days byte; the labelled recordings show their labelled stages, modes and filter values. Recordings are not in Git; the tests read `NOVUS_CAPTURES` or `novus_v1_tool/captures` and are skipped without them.
- The responder is tested against a simulated master, alone and next to the deployed keep-alive (a write gets through within 8 s while the keep-alive still answers first, at its 5 s probe), and dry-run over every GUI recording: it never answers a scan poll or another address, stays silent where EWT-Klappe was not ticked, and the 37 grants the master gave our GUI at `07` answer its requests (36 sent; the one power-on wake on the first poll after the scan is out of scope).
- 216 offline tests pass (HA 2026.12.2, Python 3.14).

## 2026.11.30b1 (XOR read-only replacement)

### Highlights
- **Withdraws 2026.11.28b2:** its experimental write attempt was followed by a reported fan-slave communication fault requiring a ventilation power cycle. The b2 release/tag have been removed; do not repeat write tests.
- **XOR strictly read-only again:** write implementation, opt-in and control selects removed, not merely switched off. Previously saved `xor_allow_writes: true` cannot enable writing.
- Retains the 2026.11.28b1 stage/mode/boost feedback and passive recording. CRC16 functionality is unchanged.
- 86 offline tests pass, including write rejection with b2's old opt-in enabled; all twelve earlier captures replay successfully (64 chunk-size checks).

### Evidence and remaining test
- The attachment logs only the handshake request `01020292107d`, no grant or stage block. Received data ends about 146 ms after the logged send; the LED fault itself is not captured in the bus recording.
- The panel photo and supplied manual table match LEDs 2/3/4/5/7: fan-slave communication error, not BUS-version incompatibility. They do not establish safe write timing or a bus fault-register mapping.
- **Pending, optional and passive only:** record 120 seconds around boost's natural expiry during normal panel use. Start shortly before expiry, note LED change time, wait at least 125 seconds before downloading. No HA commands, resets or fault reproduction.
- Install this replacement and restart **HA only**, retaining XOR. Remove leftover files when upgrading manually; see [instructions](docs/DIAGNOSTICS.md#xor-beta-20261130b1).

## 2026.11.28b1 (XOR read-only beta)

### Highlights
- **New experimental operating-mode sensor:** supply and extract, extract only, supply only and boost, from the independently observed mode byte.
- **Boost without guessing:** the stage sensor's `boost_status` uses the mode field, never stage 7 alone. Unknown values clear the mode instead of retaining a stale reading.
- **More capture evidence:** stages 1/2/3 and 7 during boost are now capture-confirmed; all seven remain owner-confirmed against the LEDs.

### Notes
- `sensor.novus300_xor_operating_mode` includes raw-value/source attributes and English/German state translations. It reports panel mode, not measured airflow.
- XOR writes, time synchronization, dump requests and 0-10 V output remain blocked; no unlock switch. CRC16 code and controls are unchanged from this branch's previous beta.
- Separate from CRC16/TFT beta **2026.11.26b1**; stable/latest stays **2026.11.21**. No production installation or bridge changes.
- **86 offline regression tests** pass, including read-only protections; all twelve issue #10 recordings replay at four chunk sizes (64 checks across 16 streams), preserving previous readings.
- Install this version through HACS, retain the XOR profile and restart **HA only**. Existing captures need not be repeated; optional natural boost-expiry recording is the next useful check.
- [Installation and capture instructions](docs/DIAGNOSTICS.md#xor-beta-20261128b1).

## 2026.11.24b1 (beta)

### Highlights
- **XOR stages 1-7:** experimental selected-stage sensor; 1/2 capture-confirmed, 3-7 inferred and explicitly labelled.
- **Targeted recordings:** step-by-step stage, boost and LED-button capture instructions in English/German.

### Notes
- Unknown stage bytes remain unknown with raw diagnostics; stage 7 does not imply boost.
- XOR remains read-only: the observed block-transfer handshake is not yet a verified write implementation.
- Stable 2026.11.21 and production installations are unchanged.
- 83 offline regression tests and replay of all six issue #10 recordings pass.
- [Install and record](docs/DIAGNOSTICS.md#xor-beta-20261124b1).

## 2026.11.23b1 (beta)

### Highlights
- **Hardware/firmware profiles:** existing CRC16 reference and issue #10 XOR variant.
- **Strictly read-only XOR:** checked framing, raw-page diagnostics and experimental bus clock; no controls, time sync, dumps or 0-10 V writes.
- **Passive 120-second recording:** diagnostic button, bounded memory and JSON export through the existing connection.

### Notes
- Separate `beta/xor-read-only` branch; stable 2026.11.21 is unchanged.
- Actual XOR hardware/firmware generation and temperature/stage mappings remain unconfirmed; no fallback identities or CRC16 cache are reused.
- 80 offline regression tests and replay of all four issue #10 recordings pass. No production bus commands used.
- [Installation and capture instructions](docs/DIAGNOSTICS.md#xor-beta-20261123b1).

## 2026.11.21

### Highlights
- **Stability:** fix the reload loop, stale bypass values and socket-read errors.
- **Equipment:** detect defroster presence without guessing its type; adjust bypass/summer entity gating.

### Notes
- **Updated in place:** reinstall **2026.11.21** and restart HA. Update/restart the bridge too if not already updated for this release. No ventilation-unit restart.
- **Bypass limitation:** panel-write semantics remain unresolved; direct flap control is unsupported.
- **65 regression tests pass.**

## 2026.11.20

### Highlights
- **Automatable summer ventilation:** new `switch.novus300_summer_ventilation` replaces the activation checkbox in the options. It is offered only when the unit configuration confirms an installed bypass.
- **Fan imbalance fine adjustment:** each of the three ventilation levels now has its own signed adjustment, −50 to +50 % in 0.5-percent steps, next to its speed setting.
- **Dynamic second dashboard view:** the "Sensoren" view now uses a base diagram and separate equipment overlays, with temperatures at the sensor locations and a compact layout. Both views and the independent editable dashboard copy are now documented in English and German.
- **Optional dynamic bus addresses:** experimental receive-only compatibility setting, off by default, available during setup and bus reconfiguration. CRC validation stays enabled; write destinations and bus timing are unchanged.

### Added
- **Dynamic receive headers:** when enabled, accept CRC-valid frames with a first header byte other than `00/01`, including native `00` headers. The second header byte was already unrestricted. Retain the existing missing-marker repair and recover from incomplete false headers. This does not discover device/address mappings, change register layouts or establish a fix for issue #10.
- English/German diagnostic collection and privacy guides, plus a bug/hardware issue form with timestamped actions and raw-buffer limits. The form requires a `.json`/`.zip` diagnostic upload; blank issues are disabled for normal contributors. This does not enforce diagnostic content or prevent CLI/API-created issues. Diagnostics are not anonymized; review attachments before public upload.
- Signed decoding, encoding, persistence and options synchronization for imbalance registers `0x31`, `0x32` and `0x33`. Positive level/imbalance changes and summer on/off frames have regression tests from panel captures; negative values and boundaries are tested with generated frames.
- Summer activation changes only bit `0x80` in the known plant word `0x1B`. Parameter writes share a lock and installation changes merge against the latest word, preserving the summer flag.
- Summer commands wait up to 15 seconds for matching bus feedback and raise an explicit error on missing confirmation or write failure, without an optimistic state change.
- A summer-ventilation tile and automation examples; the existing bypass tile opens its details instead of attempting unsupported flap control.
- Fan attributes for installed bypass, reheater, earth heat exchanger, defroster and brine defroster, plus the automatic subtype when known.
- A structured `message_table` attribute and additional disabled-by-default diagnostic sensors for hardware configuration and system-status bits.

### Changed
- **Grouped options:** each ventilation level and its imbalance share a section. Frost protection (including minimum supply air temperature), reheating and summer ventilation have their own sections with shorter labels. Summer ventilation starts expanded; other sections start collapsed. The EWT installed field is a checkbox.
- **Settings order:** daily time sync, filter interval, automatic mode, then "Show levels instead of automatic" directly underneath, followed by the grouped ventilation levels. EWT is first on the plant page; defroster type precedes frost protection mode. Writable thresholds live in their matching sections; read-only characteristic values appear only on the final advanced page.
- "Summer ventilation active" is in the device's **Configuration** block. Filter reset is a diagnostic button.
- Bypass and summer switch entities are enabled/disabled from the plant flag as values arrive, preserving manual user disabling. Obsolete installed-part binary sensors are removed in favour of fan attributes.
- Replaced `novus300-schema.svg` with `novus300-base.svg` and transparent reheater/EWT/brine/bypass/defroster layers. The overview keeps its airflow graphic; both views need no custom frontend cards.
- Updated earth-heat-exchanger installation labels and English/German entity/dashboard documentation. YAML and editable UI dashboards are maintained independently; README links simplify HACS installation and integration setup.

### Fixed
- **Fan restoration:** preserve the remembered original percentage if a later temporary percentage change fails, allowing subsequent restoration of the inactive stage. Tests cover panel mode feedback, preservation of an active override and retry after write errors.
- **Half-percent imbalance:** accept 0.5 % steps without integer truncation in encoding, decoding and persistence (one signed raw increment = 0.5 %).
- Known unit readings populate section defaults and replace stale form values without writes. Unknown fields stay blank; invalid submissions remain visible for correction. Stored options stay compatible.
- Unknown imbalance fields stay blank and are not silently written as zero when other settings are saved. The existing ordering rule applies to fan speeds only, not imbalance.
- The general settings dialog now reports write failures instead of saving as if they succeeded. Bypass installation cannot be changed with an unknown plant word.
- The bridge whitelist accepts only the new single-register imbalance writes in the supported signed range; CRC checks and restrictions on other registers remain intact.

### Upgrade and validation notes
- This release was updated in place without a version bump. If already installed, re-download/reinstall **2026.11.20** to obtain the additions, then restart Home Assistant. Dynamic bus addresses remain disabled unless explicitly enabled under **Reconfigure → Interface: RS-485 bus**.
- **Update the bridge script** on the serial host as well as the integration, restart the bridge service and Home Assistant, then update the dashboard YAML and any editable copy independently. Integration/HACS updates do not overwrite a UI dashboard.
- Existing entity IDs remain stable. Automations using summer activation should use `switch.novus300_summer_ventilation`; installation and temperature thresholds remain in the options.
- **55 bus-free regression tests** cover protocol, bridge, coordinator, entity registry and config/options flows, including dynamic headers, CRC rejection, fragmented input and resynchronization. No ventilation settings or bypass position were changed for testing.
- Same-stage panel reselection is not established by existing captures. Stage writes do not wait for unit confirmation.
- **Direct bypass opening/closing is still not implemented.** Register `0x1A` is feedback, not a verified actuator command. Summer activation does not force the flap. Bus feedback is not hardware confirmation; physical flap movement was not tested.

## 2026.11.19

### Highlights
- **Writable unit parameters in the options dialog:** new dialogs "Plant parameters" (automatic mode, frost protection, minimum supply air, reheater, defroster, ground-heat-exchanger damper) and "Bypass and summer ventilation" (bypass installed, summer ventilation, thresholds, hysteresis). Temperatures with one decimal.
- **Gate dialog for missing unit values:** if values are missing, a menu names them and offers "Restart unit" (only on request), "Check again" and "Open anyway". Values only the panel sends are listed with the panel menu path and what to do there.
- **Easier dashboard installation:** the integration serves the graphic itself (no more copying to `config/www/`), plus a detailed guide: [docs/DASHBOARD.md](docs/DASHBOARD.md).

### New
- The "Advanced" dialog now lists only registers that are still unassigned; resolved ones live in the new dialogs.
- Diagnostics (`diagnostics.py`) and fr/es/it/nl translations (new dialogs in English for now).
- Temperature sensors with dedicated icons and a fixed order.
- **Error codes:** all codes from the manual (sensors, fans, bypass, bus/communication) are named; the message sensor gets a `hint` attribute with cause and action.
- **New dialog "Thresholds":** hysteresis (frost protection supply air, reheating, earth heat exchanger damper), brine defroster cooling threshold and damper thresholds are writable; the sensor characteristic is shown read-only. "Advanced" shows names and units from the register list of novus2mqtt.
- Fix: the start-up dump is now fully decoded (bypass/summer ventilation, reheating, damper, frost protection mode are read after a unit restart).
- **Bypass switch** is disabled by default (enable it if your unit has a bypass); new attribute bypass_present from the plant flag, writes are rejected with a matching message.
- **New button "Request all values"** (diagnostic): sends the memory dump request (0x83) so the unit resends all registers, e.g. to fill missing values without a restart. It briefly disturbs the panel. The bridge must be updated for it.
- **Dashboard view "Sensors":** own unit diagram (`novus300-schema.svg`) with the temperatures and bypass state in the place of the sensors.
- **Serial bridge (`tools/`):** whitelist extended for the parameter and selection registers (update it on the bridge host).

### Changed
- `dashboards/novus300.yaml` uses `/novus300bus/novus300-airflow.svg`. The SVG now lives in `custom_components/novus300bus/www/`. The integration now depends on `http`.

### Notes
- Writing parameters to the unit is still lightly tested. After updating, restart Home Assistant and update the bridge.

## 2026.11.18

### Highlights
- **Continuously variable fan control over the bus:** `fan.novus300` now works with a slider and percentage directly over RS-485, no 0-10 V hardware (Tinkerforge) needed. Automatic mode shows the real control percentage.
- **Switch the unit on and off** (`switch.novus300_power`) and see bypass and run state.
- **Ready-made dashboard** from standard cards only: airflow graphic, highlighted mode buttons, colour-coded boost / message / filter tiles, status-change history. Screenshots in the README.
- **Clear mode display:** the select stays on "Automatic" while a percentage is set; levels keep their original percentages (optionally show real levels).
- **Messages and status changes** of the unit with history, plus extended documentation, automation examples and a full entity list.

### Added
- **`switch.novus300_power` ("Betriebsstatus")** switches the unit on and off over the bus (panel frames for register 0x07) and shows the run state with its icon and the attribute `run_state`. Switching on is only accepted by the unit about 30 seconds after switching off.
- **`switch.novus300_bypass` ("Bypass geöffnet")**: read-only bypass state (opening/closing is not known yet), attributes `air_path` and `raw_value`.
- **Status changes in `sensor.novus300_message`:** every change of the run state (e.g. "Anlage fährt hoch") or the air path (e.g. "Bypass in Bewegung") is logged in the attribute `status_events`; transitions only ("Anlage startet", "Bypass in Bewegung", unknown values) are shown as the message while they last, taking precedence over the unit's own message. Stable states are not shown (see the switches).
- `fan.novus300` has the attributes `bus_setpoint` and, in away mode, `away_minutes_per_hour`.
- `switch.novus300_power` also exposes the serial numbers of the panel, fan slave and defroster and the current settings (`config_*`) as attributes.
- **Fan (bus mode):** the state is now the percentage (or `off`) like with 0-10 V, so the slider and percentage are shown instead of on/off.
- **Fan (bus mode):** in automatic mode the percentage is the 0-10 V signal the unit measures (`bus_setpoint`, last known value if it drops to 0) instead of 0 %/off.
- **Fan levels:** when the fan percentage temporarily overrides level 1/3, the mode select shows `automatic` by default (new option to show the real level); selecting a level restores its original percentage. The options now show the original level percentage instead of the temporary one.
- **Dashboard:** ready-made `dashboards/novus300.yaml` built from standard Home Assistant cards only (no HACS cards): airflow graphic with clickable temperatures, mode buttons with the active level highlighted (`select-options` tile feature), fan slider, boost / bypass / run-state tiles, colour-highlighted tiles that appear only when relevant (boost active = blue, message present = red, filter remaining time 0 = red), maintenance card, attribute details and status-change list. Screenshots: [docs/images/dashboard.png](docs/images/dashboard.png).
- **Option "Show levels instead of automatic when the fan is set by percentage"** (`show_fan_levels`, off by default): off = the mode select stays on `automatic` while a fan percentage is active; on = it shows level 1/3 like the unit.
- **Documentation:** complete list of all entities and attributes in [docs/ENTITIES.md](docs/ENTITIES.md).
- **Serial bridge (`tools/`):** the power frames (off/on) are now allowed.

### Fixed
- Switching from a level to automatic no longer leaves the unit at 0 %; the last automatic percentage is used.
- `fan.turn_on` failed with an error (also with 0-10 V); 0 % / `turn_off` now select away mode.

### Changed
- **Entity names are now translatable:** English is the default (e.g. "Boost ventilation", "Operating state", "Supply air temperature"), German remains available for German installations. Entity IDs are unchanged. [docs/ENTITIES.md](docs/ENTITIES.md) lists the English names.
- `sensor.novus300_message` is now a diagnostic entity.
- `fan.novus300`, `select.novus300_ventilation_mode` and `button.novus300_boost` and `button.novus300_filter_reset` are unavailable while the unit is off.
- Level percentages in the options dialog start at 17 % (levels must satisfy 17 % ≤ level 1 < level 2 < level 3 ≤ 100 %). `fan.novus300` raises targets of 1–16 % to 17 %, also with 0-10 V (the Home Assistant slider itself cannot be limited). 0 % (and turn off) selects away mode; the fan then shows 0 % / off.

### Documentation
- Table of contents, updated introduction (the integration no longer only reads), screenshots, automation examples and a detailed description of every field in the options dialog.

## 2026.11.17

### Added
- **`fan.novus300` is always available** and shows the percentage of the active level (e.g. level 2). Setting a percentage: with 0-10 V enabled it selects automatic mode and writes the value via Tinkerforge; without 0-10 V it controls the unit over the bus.
- **Fan without 0-10 V:** the bus control works as follows. A target below level 2 selects level 1 and temporarily sets its percentage to the target, above level 2 it selects level 3 likewise; the original level 1/3 percentage is stored (persistently) and written back when the level is left.
- **Device info:** model Novus 300 (FOCUS250), bus version 1.7.1; panel, fan slave and defroster appear as "Paul Novus 300 …" sub-devices whose software versions (ETA0036E29A, SWZ0025B26A, ST00064E24A) are read from the unit's start-up announcement; known values are used as defaults.
- **`sensor.novus300_message`:** current unit message (e.g. "Filter wechseln", code 0x41 in register 0x09) with icon; attributes `previous_message`, `previous_message_2`, `previous_message_3` hold the unit's own last three messages as readable text (time, code, message, translated detail), `occurred_at` gives when the latest message occurred (Home Assistant's own "last updated" cannot be set); message icon (registers 0x0A–0x0C, 0x88–0x8D, broadcast by the unit when it starts up and stored by the integration); `observed` lists changes seen by Home Assistant.
- **Diagnostic raw sensors** (disabled by default) for the still unidentified registers 0x44 and 0x62.
- **Unit off:** `fan.novus300` shows off (0 %, attribute `run_state`) while the unit reports "stopped"; temperatures, fan setpoint, air path and bypass become unavailable instead of showing stale values.
- **Filter runtime reset:** `button.novus300_filter_reset` and `novus300bus.reset_filter` service.
- **Filter interval is now an option** (30–180 d) written to the unit; `sensor.novus300_filter_interval` was removed.
- **Send the ventilation mode over RS-485:** `select.novus300_ventilation_mode` sets automatic, levels 1–3, away and boost directly on the bus.
- **`button.novus300_boost`** triggers the boost level on the bus (no longer via 0-10 V).
- **`novus300bus.sync_clock` service** to trigger the clock synchronization manually.
- **Synchronize time daily:** new option (default: on), syncs every day at 03:00 and verifies the resulting drift.
- **Unit settings over the bus:** fan levels 1–3 (%) and the boost/away durations are written to the unit when the options are saved. The values last seen on the bus are shown.
- **Serial bridge (`tools/`):** write access only for validated frames (mode, date/time, settings) with CRC and range checks; example systemd unit included.
- Documentation (EN/DE) and tests for clock, date and settings frames.

### Changed
- Fan levels are validated like the unit does (17 % ≤ level 1 < level 2 < level 3 ≤ 100 %); written values stay visible until the unit broadcasts them again.
- Menu settings (fan levels, boost, away) sent by the unit are stored in the integration options automatically (no reload).
- Unit settings are no longer cached when written; only values the unit sends itself count as read. The options dialog states which values are still defaults. Boost default 15 min (factory).
- Options dialog reordered: serial connection, daily sync, levels in %, boost duration, away time (min/h), then the 0-10 V settings. Levels are plain number fields (0–100 %), durations are dropdowns, labels unified.
- Away is now "ventilation time per hour" (15 / 30 / 45 min/h, as in the manual) instead of a duration.

- `sensor.novus300_fan_setpoint` shows the level percentage also for boost (level 3) and away (level 1, attribute `away_minutes_per_hour`). On the bus it is only the measured 0-10 V control signal, not the real fan speed.

### Removed
- Percentage values for boost and away.
- `sensor.novus300_clock` and `sensor.novus300_clock_drift`.
- `sensor.novus300_ventilation_mode` (replaced by `select.novus300_ventilation_mode`).

### Fixed
- `fan.py`: callback error on state changes.

### Notes
- The unit cannot be queried; the effect of written settings was only verified with unchanged values.
- The control panel may keep showing the previous mode after a bus command.
- If a dashboard uses the removed sensor, switch it to the select entity.

## 2026.11.2

- First HACS-ready release: RS-485 integration for the Paul Novus 300, English and German setup documentation, optional Tinkerforge guidance, HACS brand icon, GPL-3.0-only license and validation workflows.
