#!/usr/bin/env python3
"""Browser GUI for the Novus 300 XOR bus tests (NiceGUI). Uses the bus logic of novus_bus.py.

Start (from the project folder, with the local venv):
    cd novus_v1_tool
    python3 -m venv .venv && .venv/bin/pip install nicegui      # once
    .venv/bin/python novus_gui.py            # opens http://localhost:8085

What it does:
  - connects to the RS-485 converter (TCP, Transfer Protocol = None) and logs like novus_bus.py
    (<out>.log raw chunks, <out>.txt events, <out>.pages; a bare name goes to captures/);
  - shows clock, mode/run, fault code, polls per second per address and the 16 panel records,
    collected from every page on the bus (02 and 01 = record numbering, 03/07 page = record + 60,
    06 + 70, 05 + 80, 04 p00-p50 = records 20-70); bytes that changed in the last 30 s are red;
  - optional accessory, one of 07 (EWT-Klappe) or 06 (Heizregister, test): page acks and poll reply
    (07 01 00 / 06 01 00), answered only after the master has sent pages to it in this session
    (tick it in Setup) or with Resume;
  - one write at a time from that address: request page in its own numbering (07 = record + 60,
    06 = record + 70) in the poll reply, on the grant send the 16 bytes to the master 01 as page = record.

Experiments that failed on the unit (unsolicited data, EWT tick from the power-on scan, the 03
type test) are hidden; show them with NOVUS_GUI_DEBUG=1 or --debug.

Nothing is sent unless "Send" is switched on. Writes additionally need a confirmation.
Safety: tick the accessory only while this tool is answering; untick it BEFORE disconnecting. Nothing
else answers 06 (the keep-alive and Home Assistant only do 07). After a test
with Send on: mains reset, then a dry check that 04/05 are polled (see novus_bus.py).
"""

from __future__ import annotations

import collections
import os
import socket
import sys
import threading
import time

from nicegui import ui

DEBUG = os.environ.get("NOVUS_GUI_DEBUG") not in (None, "", "0") or "--debug" in sys.argv


def dbg(el):
    """Show a failed experiment only in debug mode (NOVUS_GUI_DEBUG=1 or --debug)."""
    el.visible = DEBUG
    return el


from novus_bus import (ACCESSORIES, MODES, RECORD, Session, build, fault_text, mask_addresses, mode_fan_record, mode_record,
                       out_path, own_page, request_flag, untick_record)

# page -> record: record = (page + K[dest]) & 0xff
RECORD_OFFSET = {0x01: 0x00, 0x02: 0x00, 0x03: 0xA0, 0x07: 0xA0, 0x06: 0x90, 0x05: 0x80, 0x04: 0x20}

FIELDS = {  # record -> [(first byte, length, name, decoder)], byte 0 = page byte as in the reference
    0x00: [(1, 1, "flag 02/01=set clock", "hex"), (4, 1, "h", "dec"), (3, 1, "min", "dec"),
           (2, 1, "s", "dec"), (9, 1, "mode", "dec")],
    0x20: [(1, 1, "mode", "dec"), (3, 1, "filter days", "dec"), (4, 1, "flags", "hex"),
           (8, 1, "last stage", "dec"), (10, 2, "filter counter", "u16")],
    0x30: [(1, 1, "stage1 %", "dec"), (2, 1, "stage2 %", "dec"), (3, 1, "stage3 %", "dec")],
    0x40: [(1, 2, "bypass upper °C", "t10"), (3, 2, "lower °C", "t10"), (5, 1, "hyst K", "d10"),
           (6, 1, "flags (04=bypass on)", "hex"), (7, 1, "setup", "hex"), (8, 1, "auf", "dec"),
           (9, 1, "zu", "dec")],
    0x50: [(1, 2, "min supply °C", "t10"), (4, 2, "bypass closed below °C", "t10"), (9, 2, "frost °C", "t10")],
    0x80: [(6, 2, "frost °C", "t10")],
    0x90: [(1, 1, "Heizregister type (01 electric, 02 water)", "hex"), (2, 1, "flags", "hex")],
    0xA0: [(1, 1, "EWT present", "hex")],
    0xE0: [(3, 1, "device mask", "mask")],
}
NAMES = {0x00: "time/mode", 0x10: "0e 55..", 0x20: "fan p00", 0x30: "fan p10 stages", 0x40: "fan p20 bypass",
         0x50: "fan p30 frost", 0x60: "fan p40", 0x70: "fan p50", 0x80: "defroster p00", 0x90: "Heizregister",
         0xA0: "EWT-Klappe", 0xB0: "?", 0xC0: "?", 0xD0: "?", 0xE0: "device mask", 0xF0: "counters"}


def decode(rec: int, data: bytes) -> str:
    out = []
    for first, n, name, kind in FIELDS.get(rec, []):
        raw = data[first - 1:first - 1 + n]
        if len(raw) < n:
            continue
        v = int.from_bytes(raw, "little", signed=kind == "t10")
        text = {"hex": f"{v:02x}", "dec": f"{v}", "u16": f"{v}", "t10": f"{v / 10:.1f}",
                "d10": f"{v / 10:.1f}", "mask": f"{v:02x} = {mask_addresses(v)}"}[kind]
        out.append(f"{name} {text}")
    return ", ".join(out)


class Engine:
    """Bus connection in a background thread; the GUI reads its state."""

    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.events: collections.deque[tuple[int, str]] = collections.deque(maxlen=500)
        self.event_seq = 0
        self.records: dict[int, dict] = {}
        self.thread: threading.Thread | None = None
        self.stop_flag = False
        self.send = True  # default on (GUI switch shows it)
        self.session: Session | None = None
        self.connected = False
        self.t0 = time.perf_counter()
        self.rates: dict[str, float] = {}
        self._last_stats: dict[str, int] = {}
        self.acc_busy = False  # polls or pages to our accessory in the last second
        self.out = ""

    def now_ms(self) -> float:
        return (time.perf_counter() - self.t0) * 1000

    def event(self, text: str) -> None:
        line = f"{self.now_ms():10.1f} ms  {text}"
        with self.lock:
            self.event_seq += 1
            self.events.append((self.event_seq, line))
        if self._ev:
            self._ev.write(line + "\n")
            self._ev.flush()

    _ev = None

    def on_frame(self, frame: bytes, now: float) -> None:
        dest, _, kind = frame[:3]
        if kind != 0x04 or dest not in RECORD_OFFSET:
            return
        page, data = frame[3], frame[4:-1]
        if len(data) != 16:  # short write (byte address + 1-15 bytes): patch the record we have
            rec, off = (page + RECORD_OFFSET[dest]) & 0xF0, page & 0x0F
            with self.lock:
                old = self.records.get(rec)
                if old and off + len(data) <= 16:
                    new = old["data"][:off] + bytes(data) + old["data"][off + len(data):]
                    changed = dict(old["changed"])
                    for i in range(off, off + len(data)):
                        if old["data"][i] != new[i]:
                            changed[i] = now
                    self.records[rec] = dict(data=new, t=now, src=f"{dest:02x}:{page:02x} short", changed=changed)
            return
        if dest == 0x04 and page > 0x50:
            return
        rec = (page + RECORD_OFFSET[dest]) & 0xFF
        with self.lock:
            old = self.records.get(rec)
            changed = dict(old["changed"]) if old else {}
            if old:
                for i, (a, b) in enumerate(zip(old["data"], data)):
                    if a != b:
                        changed[i] = now
            self.records[rec] = dict(data=bytes(data), t=now, src=f"{dest:02x}:p{page:02x}", changed=changed)

    def start(self, host: str, port: int, accessory: int | None, poll_reply: bytes | None, out: str,
              resume: bool = False) -> None:
        self.stop_flag = False
        self.out = out
        self.resume = resume
        self.thread = threading.Thread(target=self._run, args=(host, port, accessory, poll_reply, out), daemon=True)
        self.thread.start()

    def stop(self) -> None:
        self.stop_flag = True

    def _run(self, host: str, port: int, accessory: int | None, poll_reply: bytes | None, out: str) -> None:
        self.t0 = time.perf_counter()
        out = out_path(out)
        try:
            rawlog, self._ev, pages = open(out + ".log", "xb"), open(out + ".txt", "x"), open(out + ".pages", "x")
        except OSError as e:
            self.event(f"cannot open log files: {e}")
            return
        try:
            with socket.create_connection((host, port), timeout=5) as sock, rawlog, pages:
                sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
                sock.settimeout(0.2)
                addrs = [accessory] if accessory else []
                self._last_stats, self.rates, self.acc_busy = {}, {}, False
                self.session = Session(addrs, False, self.event, pages, ack_only=bool(accessory),
                                       poll_reply=poll_reply if accessory else None,
                                       resume=bool(accessory) and self.resume)
                self.session.frame_hook = self.on_frame
                self.connected = True
                self.event(f"connected to {host}:{port}, accessory "
                           f"{f'{accessory:02x}, reply ' + poll_reply.hex(' ') if accessory and poll_reply else 'off'}"
                           f"{', RESUME (answering polls at once)' if accessory and self.resume else ''}, "
                           f"logging to {out}.*")
                last_tick = 0.0
                while not self.stop_flag:
                    if self.now_ms() - last_tick >= 1000:
                        last_tick = self.now_ms()
                        self.session.tick(last_tick, False)
                        self._rates()
                        rawlog.flush()
                    try:
                        data = sock.recv(4096)
                    except socket.timeout:
                        continue
                    t_rx = self.now_ms()
                    if not data:
                        self.event("connection closed by the converter")
                        break
                    rawlog.write(RECORD.pack(t_rx / 1000, len(data)) + data)
                    for reply, label in self.session.feed(data, t_rx, self.now_ms()):
                        if self.send:
                            sock.sendall(reply)
                        if label:
                            self.event(("" if self.send else "would send: ") + label)
                    pages.flush()
        except OSError as e:
            self.event(f"connection error: {e}")
        finally:
            self.connected = False
            self.event("disconnected")
            if self._ev:
                self._ev.close()
                self._ev = None

    def _rates(self) -> None:
        stats = dict(self.session.stats)
        rates = {}
        for key, v in stats.items():
            if key.endswith(":01"):
                rates[key[:2]] = v - self._last_stats.get(key, 0)
        self.acc_busy = any(stats.get(f"{a:02x}:{k}", 0) > self._last_stats.get(f"{a:02x}:{k}", 0)
                            for a in self.session.addrs for k in ("01", "04"))
        self._last_stats = stats
        self.rates = rates

    @property
    def accessory(self) -> int | None:
        """The accessory address of the running (or last) session."""
        return self.session.addrs[0] if self.session and self.session.addrs else None


engine = Engine()


@ui.page("/")
def main_page() -> None:
    ui.add_css(".rec td, .rec th { padding: 1px 1.2rem 1px 0; text-align: left; vertical-align: top; }")
    ui.label("Novus 300 XOR bus" + ("  (debug: failed experiments shown)" if DEBUG else "")).classes("text-xl font-bold")
    dialogs = ui.element()  # page-level parent, so a dialog opened from another dialog is not nested in it
    with ui.row().classes("items-end"):
        host = ui.input("Host", value="192.168.178.15").classes("w-40")
        port = ui.number("Port", value=4196, format="%d").classes("w-24")
        accessory = ui.select({0: "off (only listen)", **{a: f"{a:02x} {acc.name}" + (" (test)" if a == 0x06 else "")
                                                          for a, acc in ACCESSORIES.items()}},
                              value=(engine.accessory or 0) if engine.connected else 0x07, label="Accessory").classes("w-56")
        reply = ui.input("Poll reply", value=f"{accessory.value or 0x07:02x} 01 00").classes("w-28")
        accessory.on_value_change(lambda e: reply.set_value(f"{e.value:02x} 01 00") if e.value else None)
        resume = ui.checkbox("Resume (still ticked)", value=engine.session.resume if engine.session else True).tooltip(
            "After a restart of this tool while the accessory is ticked: answer polls at once instead of "
            "waiting for the master's pages. Must be back within ~10 s, else fault 97 (07) or 96 (06). Power-on "
            "scan polls are never answered (no scan join). Applies at once.")
        resume.on_value_change(lambda e: setattr(engine.session, "resume", e.value) if engine.session else None)
        out = ui.input("Log name", value="gui_" + time.strftime("%Y%m%d-%H%M%S")).classes("w-56")
        connect_btn = ui.button("Connect")
        ui.button("Leave bus (untick) ...", on_click=lambda: confirm_leave())
        send_sw = ui.switch("Send (really answer on the bus)", value=engine.send)

    def acc_text(make) -> ui.label:
        """A label that follows the selected accessory; make(address, name) gives its text."""
        return ui.label().bind_text_from(accessory, "value", lambda v: make(f"{v or 0x07:02x}", ACCESSORIES[v or 0x07].name))

    def accessory_active() -> bool:
        return engine.connected and (engine.acc_busy
                                     or bool(engine.session and engine.session.t03_joined))

    def toggle_connect() -> None:
        if engine.connected:
            if not accessory_active():
                engine.stop()
                return
            with ui.dialog() as dlg, ui.card():
                addr = engine.accessory
                name = ACCESSORIES[addr].name if addr else ""
                ui.label((f"{addr:02x} ({name}) still gets polls or pages" if addr else "No accessory") + (" / 03 is registered (03 test)" if engine.session.t03_joined
                                                       else "")).classes("font-bold text-red-700")
                if engine.session.t03_joined:
                    ui.label("03 test: after disconnecting, do a mains reset (30 s off) right away, "
                             "then check that 04/05 are polled again.")
                if addr:
                    ui.label(f"If nothing answers {addr:02x}, the master stalls: fault {90 + addr} ({name}), 04/05 no longer "
                             f"polled. Leave the bus first (or untick {name} on the panel) and wait until {addr:02x} "
                             "gets no more polls and pages (the pages after unticking take about 12 s).")
                with ui.row():
                    ui.button("Leave bus first ...", on_click=lambda: (dlg.close(), confirm_leave()))
                    ui.button("Disconnect anyway", on_click=lambda: (dlg.close(), engine.stop())).props("color=red")
                    ui.button("Cancel", on_click=dlg.close)
            dlg.open()
            return
        try:
            pr = bytes.fromhex(reply.value) if accessory.value else None
        except ValueError:
            ui.notify("Poll reply: hex bytes, e.g. 07 01 00 or 06 01 00", type="negative")
            return
        if pr is not None and (len(pr) not in (2, 3) or pr[0] != accessory.value):
            ui.notify(f"Poll reply: 2 or 3 bytes, first byte {accessory.value:02x}", type="negative")
            return
        engine.start(host.value, int(port.value), accessory.value or None, pr, out.value, resume.value)

    def set_send(e) -> None:
        engine.send = e.value
        engine.event(f"Send switched {'ON' if e.value else 'off'}")

    connect_btn.on_click(toggle_connect)
    send_sw.on_value_change(set_send)

    status = ui.label().classes("font-mono")
    rates = ui.label().classes("font-mono")
    records_html = ui.html("").classes("font-mono text-sm")

    with ui.card().classes("w-full"):
        ui.label("Restart test: stop answering for a while (as if the host restarted)").classes("font-bold")
        with ui.row().classes("items-end"):
            pause_s = ui.number("Seconds", value=3, min=0.5, max=30, step=0.5).classes("w-24")
            ui.button("Pause answering ...", on_click=lambda: confirm_pause()).props("color=red")
        acc_text(lambda a, name: "11 unanswered polls (~10 s at 1/s) gave fault 97 as 07, and the master then stopped polling 07. "
                 + ("Not tested as 06 (expect fault 96; nothing else answers 06). " if a == "06" else "")
                 + f"If a fault appears: untick {name} on the panel.").classes("text-xs")

    with ui.card().classes("w-full"):
        acc_text(lambda a, _: f"Mode (as {a}, to the master 01)").classes("font-bold")
        with ui.row().classes("items-end"):
            mode_sel = ui.select({k: f"{k} {v}" for k, v in MODES.items()}, value=1, label="Mode").classes("w-64")
            one_byte = dbg(ui.checkbox("one-byte write: record 00 byte 9 := mode (modes 1-6 and 8)", value=True))
            only00 = dbg(ui.checkbox("record 00 byte only (tested 17.12.); untick to add record 20 byte 1", value=True))
            also_fan = dbg(ui.checkbox("full records: also record 20 (switch fans at once; not for 0/8)", value=True))
            ui.button("Set mode ...", on_click=lambda: confirm_mode()).props("color=red")
            dbg(ui.button("Unsolicited in standby gap (test) ...", on_click=lambda: confirm_mode_gap()).props("color=orange"))
        with ui.row().classes("items-end"):
            arm_mode = ui.select({0: "0 on only (master's last stage)", **{k: f"{k} on, then {v}" for k, v in MODES.items()
                                  if 1 <= k <= 6}}, value=2, label="At next power-on").classes("w-72")
            arm_sw = ui.switch("armed")

            def set_arm(e) -> None:
                s = engine.session
                if not s:
                    ui.notify("Connect first", type="negative")
                    arm_sw.value = False
                    return
                if not e.value and s.power_on_mode is None:
                    return  # switched off by refresh() after it fired
                s.power_on_mode = arm_mode.value if e.value else None
                s.byte_writes = one_byte.value
                engine.event(f"power-on mode request {'ARMED: mode ' + str(arm_mode.value) if e.value else 'disarmed'}")
            arm_sw.on_value_change(set_arm)
        acc_text(lambda a, _: f"Armed: the first poll to {a} after a bus silence (mains off/on) writes 'on' as one byte "
                 "(01 02 04 08 00, record 00 byte 9 := 00); once the clock shows run 1, the stage the same way "
                 "(otherwise the panel shows off). Needs Send on.").classes("text-xs")
        with dbg(ui.row().classes("items-end")):
            tick_sw = ui.switch("At next power-on: tick EWT-Klappe (in the scan)")

            def set_tick(e) -> None:
                s = engine.session
                if not s:
                    ui.notify("Connect first", type="negative")
                    tick_sw.value = False
                    return
                if e.value and engine.accessory != 0x07:
                    ui.notify("Only as 07 (EWT-Klappe)", type="negative")
                    tick_sw.value = False
                    return
                if s.power_on_tick == bool(e.value):
                    return  # switched off by refresh() after it fired
                s.power_on_tick = bool(e.value)
                engine.event(f"power-on EWT tick {'ARMED' if e.value else 'disarmed'}")
            tick_sw.on_value_change(set_tick)
        dbg(ui.label("Tested 16.12.2026: the scan registers 07 but grants nothing (see reference). Armed: the first scan poll to 07 after a bus silence (mains off/on) is answered "
                 "with a write request 01 03 02 87 01 00 78 (page 00 = record a0), repeated on up to 2 more "
                 "scan polls. On grant 07 02 03 00 10: record a0 byte 1 = 02, then 07 answers its polls. "
                 "Answering the scan joins 07 even without a grant: keep the tool running (it acks 07's pages) "
                 "until the next mains reset. Needs Send on; can be combined with the power-on mode.").classes("text-xs"))
        acc_text(lambda a, _: ("Written from 06 so far: 2 (19.12.2026). " if a == "06" else "") + "Written from 07 and confirmed: 1-6 and 8; 0 = on (only from standby/off). Record 00 alone: display at once, fans after the panel re-writes it (~100 s).").classes("text-xs")

    with dbg(ui.card().classes("w-full")):
        ui.label("03 type test: does another type byte give 03 a regular poll slot?").classes("font-bold")
        with ui.row().classes("items-end"):
            t03_in = ui.select({"03 01 00": "03 01 00 (accessory/defroster style)", "03 06 08": "03 06 08 (fan-slave style)",
                                "03 10": "03 10 (panel style, as in the 03 joins)"}, value="03 01 00",
                               label="03 poll reply").classes("w-80")
            t03_sw = ui.switch("armed")

            def set_t03(e) -> None:
                s = engine.session
                if not s:
                    ui.notify("Connect first", type="negative")
                    t03_sw.value = False
                    return
                want = bytes.fromhex(t03_in.value) if e.value else None
                if want == s.t03_reply:
                    return
                try:
                    s.arm_03(want)
                except ValueError as err:
                    ui.notify(str(err), type="negative")
                    t03_sw.value = True
            t03_sw.on_value_change(set_t03)
        ui.label("Armed: every poll to 03 is answered with this reply (the next scan: standby -> on on the panel, "
                 "or mains on), and its pages are acked. Watch polls/s for 03 after the scan and the log for "
                 "'03 IS POLLED AFTER THE SCAN'. Once 03 has answered it is registered: keep the tool running "
                 "until a mains reset (else Fehler 093). The test ends by itself when the bus goes silent "
                 "(mains off), so the next scan is not answered. Needs Send on.").classes("text-xs")

    with ui.card().classes("w-full"):
        acc_text(lambda a, _: f"Write one record (as {a}, to the master 01)").classes("font-bold")
        with ui.row().classes("items-end"):
            rec_sel = ui.select({r: f"{r:02x} {NAMES[r]}" for r in range(0, 0x100, 0x10)}, value=0x40,
                                label="Record").classes("w-56")
            data_in = ui.input("16 data bytes (hex)").classes("w-[34rem] font-mono")
            ui.button("Load current", on_click=lambda: load_current())
            ui.button("Write once ...", on_click=lambda: confirm_write()).props("color=red")
            dbg(ui.button("Unsolicited (test) ...", on_click=lambda: confirm_unsolicited()).props("color=orange"))
        with ui.row().classes("items-end"):
            byte_sel = ui.select({i: f"byte {i}" for i in range(1, 17)}, value=1, label="Byte (of the record above)").classes("w-56")
            byte_val = ui.input("New value (hex)", value="").classes("w-32 font-mono")
            ui.button("Write one byte ...", on_click=lambda: confirm_byte()).props("color=red")
        ui.label("Short write like the fan slave's (01 02 04 28 05 = record 20 byte 9 := 05): only this byte "
                 "changes, no copy of the record needed.").classes("text-xs")
        write_state = ui.label().classes("font-mono")

    def load_current() -> None:
        with engine.lock:
            r = engine.records.get(rec_sel.value)
        if not r:
            ui.notify("Record not seen yet", type="warning")
            return
        data_in.value = r["data"].hex(" ")

    def write_checks():
        s = engine.session
        if not (engine.connected and s and s.addrs):
            ui.notify("Connect with an accessory first", type="negative")
            return None
        if not engine.send:
            ui.notify("Send is off", type="negative")
            return None
        a = s.addrs[0]
        if s.pages_by[a] == 0 and not s.resume:
            ui.notify(f"{a:02x} has no poll slot yet (tick {ACCESSORIES[a].name} first)", type="negative")
            return None
        if s.write_job and s.write_job["state"] in ("pending", "requested"):
            ui.notify("A write is still in progress", type="warning")
            return None
        return s

    def handshake(s, page: int) -> None:
        """Show the write request and the grant it should get, for the session's accessory address."""
        a = s.addrs[0]
        ui.label(f"poll reply with request: {request_flag(a, page):02x} {s.reply_payload[a][1:].hex(' ')} "
                 f"(page {page:02x} in {a:02x}'s numbering)").classes("font-mono")
        ui.label(f"expected grant: {a:02x} 02 03 {page:02x} 10").classes("font-mono")

    def confirm_pause() -> None:
        s = write_checks()
        if not s:
            return
        sec = float(pause_s.value or 0)
        if not 0 < sec <= 30:
            ui.notify("Seconds: 0.5 to 30", type="negative")
            return
        with dialogs, ui.dialog() as dlg, ui.card():
            ui.label(f"Stop answering for {sec:g} s").classes("font-bold")
            ui.label(f"No poll replies and no page acks from {s.addrs[0]:02x} during the pause. Watch the fault code and "
                     f"whether it is still polled afterwards. If fault {90 + s.addrs[0]} appears: untick "
                     f"{ACCESSORIES[s.addrs[0]].name} on the panel "
                     "(clears it at once).")
            with ui.row():
                ui.button("Pause", on_click=lambda: (s.pause(sec, engine.now_ms()), dlg.close())).props("color=red")
                ui.button("Cancel", on_click=dlg.close)
        dlg.open()

    def confirm_mode_gap() -> None:
        s = engine.session
        if not (engine.connected and s and engine.send):
            ui.notify("Connect and switch Send on first", type="negative")
            return
        if s.clock_payload is None or s.clock_payload[8] != 8:
            ui.notify("Only in standby (clock mode 8)", type="negative")
            return
        mode = mode_sel.value
        data = mode_record(s.clock_payload, mode)
        with dialogs, ui.dialog() as dlg, ui.card():
            ui.label(f"Unsolicited record 00, mode {mode} = {MODES[mode]}, after the next clock frame").classes("font-bold")
            ui.label(f"frame: 01 11 04 00 {data.hex(' ')} ..").classes("font-mono")
            ui.label("No request, no grant. The master ignored this in a poll slot; this tests the ~960 ms "
                     "standby gap. Success = clock mode changes.").classes("text-xs")
            ui.label("As master to the panel: the panel takes record 00 like a forwarded write and wrote it "
                     "back to the master ~100 s later on 16.12. (147.9 s -> 250.1 s).").classes("text-xs")
            with ui.row():
                ui.button("Send to master 01", on_click=lambda: (
                    s.send_unsolicited("gap", 0x01, 0x00, mode_record(s.clock_payload, mode)), dlg.close())).props("color=orange")
                ui.button("Send as master to panel 02", on_click=lambda: (
                    s.send_unsolicited("gap", 0x02, 0x00, mode_record(s.clock_payload, mode)), dlg.close())).props("color=orange")
                ui.button("Cancel", on_click=dlg.close)
        dlg.open()

    def confirm_unsolicited() -> None:
        s = engine.session
        if not (engine.connected and s and s.addrs):
            ui.notify("Connect with an accessory first", type="negative")
            return
        if not engine.send:
            ui.notify("Send is off", type="negative")
            return
        try:
            data = bytes.fromhex(data_in.value)
        except ValueError:
            ui.notify("Data: 16 hex bytes", type="negative")
            return
        if len(data) != 16:
            ui.notify(f"Data: 16 bytes needed, got {len(data)}", type="negative")
            return
        rec = rec_sel.value
        frame = f"01 11 04 {rec:02x} {data.hex(' ')}"
        standby = s.clock_payload is not None and s.clock_payload[8] == 8
        polled = s.pages_by[s.addrs[0]] > 0 or s.resume
        with dialogs, ui.dialog() as dlg, ui.card():
            ui.label(f"Unsolicited record {rec:02x} to the master (no request, no grant)").classes("font-bold")
            ui.label(f"frame: {frame} ..").classes("font-mono")
            ui.label("Success = the master forwards the record to the panel (02:04 page "
                     f"{rec:02x}) or acts on it. Otherwise it is ignored.").classes("text-xs")
            with ui.row():
                b1 = ui.button("Instead of next poll reply (accessory ticked)", on_click=lambda: (
                    s.send_unsolicited("poll", 0x01, rec, data), dlg.close()))
                b2 = ui.button("After next clock frame (standby only)", on_click=lambda: (
                    s.send_unsolicited("gap", 0x01, rec, data), dlg.close())).props("color=orange")
                ui.button("Cancel", on_click=dlg.close)
            if not polled:
                b1.disable()
            if not standby:
                b2.disable()
                ui.label("gap mode needs standby (clock mode 8)").classes("text-xs")
        dlg.open()

    def confirm_leave() -> None:
        s = write_checks()
        if not s:
            return
        addr = s.addrs[0]
        acc = ACCESSORIES[addr]
        with engine.lock:
            r = engine.records.get(acc.record)
        data = untick_record(addr, r["data"] if r else None)
        page = own_page(addr, acc.record)
        with dialogs, ui.dialog() as dlg, ui.card():
            ui.label(f"Leave the bus: untick {acc.name} (record {acc.record:02x} byte "
                     f"{'1' if len(acc.off) == 1 else '1-2'} = {acc.off.hex(' ')})").classes("font-bold")
            if not r:
                ui.label(f"record {acc.record:02x} not seen in this session, using the known default").classes("text-xs")
            handshake(s, page)
            ui.label(f"data frame: {build(0x01, 0x04, bytes((acc.record,)) + data).hex(' ')}").classes("font-mono")
            ui.label(f"Seen with 07 (16.12.) and 06 (19.12.2026): the master drops the address at once (last poll ~0.2 s "
                     f"later), no dump. Disconnect when {addr:02x} shows 0 polls/s. If it does not work: untick at the panel.").classes("text-xs")
            with ui.row():
                ui.button("Leave bus", on_click=lambda: (
                    s.request_write(addr, page, 0x01, acc.record, data, engine.now_ms()), dlg.close())).props("color=red")
                ui.button("Cancel", on_click=dlg.close)
        dlg.open()

    def confirm_mode() -> None:
        s = write_checks()
        if not s:
            return
        if s.clock_payload is None:
            ui.notify("No clock broadcast seen yet", type="negative")
            return
        mode = mode_sel.value
        if one_byte.value and mode != 0:  # 0 (on): only at power-on, accessories are not polled in standby
            confirm_mode_byte(s, mode)
            return
        data = mode_record(s.clock_payload, mode)
        rec20 = engine.records.get(0x20)
        # Standby (8) and on (0) start/stop sequences run in the master (on: scan, dumps, fans ~7 s later),
        # so record 00 only; record 20 would set the fan slave directly and might skip them.
        fan = mode_fan_record(rec20["data"], mode) if (rec20 and also_fan.value and 1 <= mode <= 6) else None
        a = s.addrs[0]
        with ui.dialog() as dlg, ui.card():
            ui.label(f"Set mode {mode} = {MODES[mode]}").classes("font-bold")
            ui.label(f"current: {s.last_clock}, fault {fault_text(getattr(s, 'fault', 0))}").classes("font-mono")
            handshake(s, own_page(a, 0x00))
            ui.label(f"data frame: 01 11 04 00 {data.hex(' ')}").classes("font-mono")
            ui.label("time bytes = bus clock now (binary), so the unit's clock is not changed").classes("text-xs")
            if fan:
                ui.label("then record 20 (fan slave switches at once):").classes("font-bold")
                handshake(s, own_page(a, 0x20))
                ui.label(f"data frame: 01 11 04 20 {fan.hex(' ')}").classes("font-mono")
                ui.label("changed: " + (", ".join(f"byte {i + 1}: {a:02x}->{b:02x}" for i, (a, b)
                         in enumerate(zip(rec20["data"], fan)) if a != b) or "none")).classes("font-mono")

            def go() -> None:
                now = engine.now_ms()
                s.request_write(a, own_page(a, 0x00), 0x01, 0x00, mode_record(s.clock_payload, mode), now)
                if fan:
                    s.request_write(a, own_page(a, 0x20), 0x01, 0x20, fan, now, queue=True)
                dlg.close()

            with ui.row():
                ui.button("Set mode", on_click=go).props("color=red")
                ui.button("Cancel", on_click=dlg.close)
        dlg.open()

    def confirm_mode_byte(s, mode: int) -> None:
        """Mode 1-6 as two one-byte writes, in the order of the full-record path: record 00 byte 9 := mode
        (the master's mode; time and run state bytes untouched), then record 20 byte 1 := mode (fan slave
        switches at once). 17.12.2026: record 20 byte 1 alone switched the fans but not the master/panel."""
        val = bytes((mode,))
        a = s.addrs[0]
        steps = [(own_page(a, 0x00), 0x08, "record 00 byte 9 (mode)"), (own_page(a, 0x20), 0x20, "record 20 byte 1 (fan slave mode)")]
        if only00.value or mode == 8:  # standby: the master runs the stop itself, never record 20
            steps = steps[:1]
        with ui.dialog() as dlg, ui.card():
            ui.label(f"Set mode {mode} = {MODES[mode]} ({'record 00 byte only' if len(steps) == 1 else 'two one-byte writes'})").classes("font-bold")
            ui.label(f"current: {s.last_clock}, fault {fault_text(getattr(s, 'fault', 0))}").classes("font-mono")
            for i, (req_page, addr, what) in enumerate(steps, 1):
                ui.label(f"{i}. {what}").classes("font-bold")
                handshake(s, req_page)
                ui.label(f"data frame: {build(0x01, 0x04, bytes((addr,)) + val).hex(' ')}").classes("font-mono")
            ui.label("Expected: clock shows the new mode, panel shows it, fans switch. Only from a running unit "
                     "(run 1); byte 10 of record 00 (run state) is not written.").classes("text-xs")

            def go() -> None:
                now = engine.now_ms()
                for i, (req_page, addr, _) in enumerate(steps):
                    s.request_write(a, req_page, 0x01, addr, val, now, queue=i > 0)
                dlg.close()

            with ui.row():
                ui.button("Set mode", on_click=go).props("color=red")
                ui.button("Cancel", on_click=dlg.close)
        dlg.open()

    def confirm_write() -> None:
        s = write_checks()
        if not s:
            return
        try:
            data = bytes.fromhex(data_in.value)
        except ValueError:
            ui.notify("Data: 16 hex bytes", type="negative")
            return
        if len(data) != 16:
            ui.notify(f"Data: 16 bytes needed, got {len(data)}", type="negative")
            return
        rec = rec_sel.value
        a = s.addrs[0]
        req_page = own_page(a, rec)
        with engine.lock:
            cur = engine.records.get(rec)
        diff = "unknown (record not seen)" if not cur else (
            ", ".join(f"byte {i + 1}: {a:02x}->{b:02x}" for i, (a, b) in enumerate(zip(cur["data"], data)) if a != b)
            or "none (unchanged rewrite)")
        with ui.dialog() as dlg, ui.card():
            ui.label(f"Write record {rec:02x} ({NAMES[rec]})").classes("font-bold")
            handshake(s, req_page)
            ui.label(f"data frame: 01 11 04 {rec:02x} {data.hex(' ')}").classes("font-mono")
            ui.label(f"changes: {diff}").classes("font-mono")
            ui.label(decode(rec, data)).classes("font-mono")
            with ui.row():
                ui.button("Write", on_click=lambda: (s.request_write(a, req_page, 0x01, rec, data, engine.now_ms()),
                                                     dlg.close())).props("color=red")
                ui.button("Cancel", on_click=dlg.close)
        dlg.open()

    def confirm_byte() -> None:
        s = write_checks()
        if not s:
            return
        try:
            val = bytes.fromhex(byte_val.value)
        except ValueError:
            val = b""
        if len(val) != 1:
            ui.notify("New value: one hex byte, e.g. 02", type="negative")
            return
        rec, n = rec_sel.value, byte_sel.value
        addr = rec + n - 1
        a = s.addrs[0]
        req_page = own_page(a, rec)
        frame = build(0x01, 0x04, bytes((addr,)) + val)
        with engine.lock:
            cur = engine.records.get(rec)
        old = f"{cur['data'][n - 1]:02x}" if cur else "unknown (record not seen)"
        with dialogs, ui.dialog() as dlg, ui.card():
            ui.label(f"Write one byte: record {rec:02x} ({NAMES[rec]}) byte {n}: {old} -> {val.hex()}").classes("font-bold")
            handshake(s, req_page)
            ui.label(f"data frame: {frame.hex(' ')}  (address {addr:02x})").classes("font-mono")
            if cur:
                new = cur["data"][:n - 1] + val + cur["data"][n:]
                ui.label(decode(rec, new)).classes("font-mono")
            with ui.row():
                ui.button("Write byte", on_click=lambda: (s.request_write(a, req_page, 0x01, addr, val, engine.now_ms()),
                                                          dlg.close())).props("color=red")
                ui.button("Cancel", on_click=dlg.close)
        dlg.open()

    ui.label("Events").classes("font-bold")
    log = ui.log(max_lines=500).classes("w-full h-72 font-mono text-xs")
    shown = {"seq": 0}

    def refresh() -> None:
        connect_btn.text = "Disconnect" if engine.connected else "Connect"
        accessory.set_enabled(not engine.connected)  # address and reply are fixed for the session
        reply.set_enabled(not engine.connected)
        s = engine.session
        if s:
            fault = getattr(s, "fault", 0)
            status.text = (f"{'CONNECTED' if engine.connected else 'not connected'}   clock {s.last_clock}   "
                           f"fault {fault_text(fault)}   send {'ON' if engine.send else 'off'}")
            rates.text = "polls/s: " + "  ".join(f"{a}={n}" for a, n in sorted(engine.rates.items()))
            job = s.write_job
            if t03_sw.value and s.t03_reply is None:
                t03_sw.value = False  # new session
            if tick_sw.value and not s.power_on_tick:
                tick_sw.value = False  # fired (or new session)
            if arm_sw.value and s.power_on_mode is None:
                arm_sw.value = False
            write_state.text = ((f"write: {job['state']} (record {job['data_page']:02x})" if len(job["data"]) == 16 else
                                 f"write: {job['state']} (address {job['data_page']:02x}, {len(job['data'])} byte)")
                                if job else "write: none")
        now = engine.now_ms()
        rows = []
        with engine.lock:
            recs = dict(engine.records)
            new = [line for seq, line in engine.events if seq > shown["seq"]]
            shown["seq"] = engine.event_seq
        for rec in range(0, 0x100, 0x10):
            r = recs.get(rec)
            if not r:
                rows.append(f"<tr><td>{rec:02x}</td><td>{NAMES[rec]}</td><td colspan=3>-</td></tr>")
                continue
            cells = " ".join(
                f"<span style='color:{'red' if now - r['changed'].get(i, -1e9) < 30000 else 'inherit'}'>{b:02x}</span>"
                for i, b in enumerate(r["data"]))
            rows.append(f"<tr><td>{rec:02x}</td><td>{NAMES[rec]}</td><td>{cells}</td>"
                        f"<td>{decode(rec, r['data'])}</td><td>{r['src']} {(now - r['t']) / 1000:.0f}s</td></tr>")
        records_html.content = ("<table class='rec' style='white-space:nowrap'><tr><th>rec</th><th>name</th><th>bytes 1-16</th>"
                                "<th>decoded</th><th>last seen</th></tr>" + "".join(rows) + "</table>")
        for line in new:
            log.push(line)

    ui.timer(0.5, refresh)


if __name__ in {"__main__", "__mp_main__"}:
    ui.run(title="Novus XOR bus", port=int(os.environ.get("NOVUS_GUI_PORT", "8085")), reload=False,
           show=os.environ.get("NOVUS_GUI_NOSHOW") is None)
