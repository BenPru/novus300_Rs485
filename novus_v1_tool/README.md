# Novus 300 v1 – XOR bus test tools

Test and analysis tools for the internal RS-485 bus ("XOR bus") of the **Paul Novus 300, first generation (v1)**: units up to serial number about 15000, built until about 2015, with the TFT panel. Later units (v2) are different. These tools are separate from the Home Assistant integration in `custom_components/`.

What is known about the bus is in [docs/novus_panel_settings_reference.md](docs/novus_panel_settings_reference.md).

## Contents

| Path | What |
|---|---|
| `novus_bus.py` | bus logic used by the GUI and the keep-alive (framing, parser, recording, replay; until 17.12.2026 `novus_join03.py`), and a CLI: dry runs (passive recording), joining a scan address, accessory ack mode (`--ack-only`, `--poll-reply`), replay of recordings (`--replay`) |
| `novus_gui.py` | Browser GUI (NiceGUI): live status, fault code, polls per address, the 16 panel records, one accessory (07 EWT-Klappe, or 06 Heizregister as a test), writing one record |
| `novus_keepalive.py` | keep-alive for `07`: runs next to the GUI / Home Assistant on its own converter connection and answers `07` only while nobody else does (takes over after 2 missed polls; while active it stays silent on one poll every 5 s to find out whether the real client is back). `--replay` for recordings |
| `test_keepalive.py` | its tests against a simulated master (`.venv/bin/python -m unittest test_keepalive`) |
| `test_accessory.py` | tests for the accessory addresses `07` and `06`, with replay of the local recordings |
| `novus_realcom.py` | REAL_COM decoder (copy of `custom_components/novus300bus/realcom.py`, keep both equal) |
| `novus_timing.py`, `novus_probe.py`, `novus_realcom_probe.py` | earlier timing, protocol and converter probes |
| `docs/` | protocol reference and the issue draft |
| `captures/` | recordings (`.log` raw chunks, `.txt` events, `.pages`, `.bin`) – local only, not in Git |
| `screenshots/` | panel screenshots used for matching values – local only, not in Git |

New logs from `novus_bus.py` and the GUI go to `captures/` when the log name has no folder. `--replay NAME` also finds files in `captures/`.

## Setup

The converter (Waveshare RS485 TO POE ETH) must use Transfer Protocol = None, TCP server.

```bash
cd novus_v1_tool
python3 -m venv .venv && .venv/bin/pip install nicegui   # once, only for the GUI
.venv/bin/python novus_gui.py                             # http://localhost:8085
.venv/bin/python novus_gui.py --debug                     # also the failed experiments (or NOVUS_GUI_DEBUG=1)
python3 novus_bus.py 192.168.178.15 4196               # dry run until Ctrl+C
python3 novus_bus.py --replay tick_ewt.log             # offline analysis
python3 novus_keepalive.py 192.168.178.15 4196 --send     # keep-alive for 07 (dry run without --send)
```

### Keep-alive as a service on a Raspberry Pi

Needs only Python 3.8+ (standard library). Copy the folder, then on the Pi:

```bash
scp -r novus_keepalive.py novus_bus.py novus_realcom.py deploy commander@pi1:novus_v1_tool/   # from the Mac (mkdir novus_v1_tool on the Pi first)
sh ~/novus_v1_tool/deploy/install_keepalive.sh          # dry run
journalctl -u novus-keepalive -f                        # after 10 s: "frames received, ... polls to 07"
sh ~/novus_v1_tool/deploy/install_keepalive.sh --send   # then for real
```

Only one keep-alive may run: stop the one on the Mac first.

## Safety rules (learned the hard way)

- Nothing is sent without `--send` (CLI) or the Send switch (GUI). Dry runs and replays are always safe.
- A device the master expects that does not answer stalls the master: fault code in clock byte 0 = 0x5a + address (93 = `03`, 95 = defroster, 96 = Heizregister `06`, 97 = EWT-Klappe `07`), and `04`/`05` are no longer polled.
- Never answer at `12`–`17` (blocked in the script).
- At most one extra address per `--send` test. An address that has joined must keep answering until the next mains reset; standby → on does not clear it.
- Accessory tests at `07` (EWT-Klappe) or `06` (Heizregister): tick it only while the tool answers, untick it **before** stopping the tool and wait until the pages after unticking have ended (about 12 s). Unticking clears a fault at once. The keep-alive does not cover `06`.
- After every test with sending: mains reset (30 s), then a dry run to check that `04:01`/`05:01` are polled and the fault code is `00`.
