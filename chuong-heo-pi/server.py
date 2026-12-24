#!/usr/bin/env python3
"""Cầu nối chuồng heo: ESP32-S3 (USB Serial, JSON từng dòng) <-> trình duyệt (WebSocket).

Biến môi trường (không bắt buộc):
  BARN_PORT       cổng Serial, ví dụ /dev/ttyACM0. Bỏ trống thì tự dò.
  BARN_HTTP_PORT  cổng web, mặc định 8080.

Servo:  s1 = mái che mưa, quay liên tục, giá trị là tốc độ -3..3
        s2 = cổng chuồng nuôi lớn, giá trị là góc 0..180
        s3 = cổng chuồng xuất bán, giá trị là góc 0..180

Mỗi con heo có mã số riêng, lịch sử cân và sổ tiêm phòng; growth.py dự đoán tăng trọng ngay trên Pi.

Pi lo: phân loại heo theo số ký rồi mở đúng cổng, cho ăn theo giờ hẹn, và tự động
theo ngưỡng: mưa (chân A0) thì che mái, trời tối (LDR) thì bật đèn, nóng thì bật quạt.
"""
import asyncio
import glob
import json
import os
import re
import threading
import time
from collections import deque
from datetime import date
from pathlib import Path
from urllib.parse import urlsplit

import serial
from aiohttp import WSMsgType, web

import growth

HERE = Path(__file__).resolve().parent
SAVE = HERE / "config.json"
LIMITS = {"s1": (-3, 3), "s2": (0, 180), "s3": (0, 180), "fan": (0, 1), "light": (0, 1), "alarm": (0, 1)}
ROOF = "s1"
GATES = ("s2", "s3")
GAP = 100      # vùng đệm quanh ngưỡng A0 và LDR để thiết bị không bật tắt liên tục
SWING_S = 1.0  # giây chờ cổng xoay xong
FEED_S = 10  # đèn báo cho ăn chớp bao nhiêu giây
NUM = {"d1": (0.5, 120), "dry": (1, 3600), "rainTh": (0, 4095), "ldrTh": (0, 4095), "fanTh": (0, 60),
       "c2": (0, 180), "o2": (0, 180), "c3": (0, 180), "o3": (0, 180),
       "hold": (1, 120), "kgSell": (1, 500)}
VACCINES = {"myc", "pcv", "prrs1", "prrs2", "salm", "csf", "fmd", "past", "asf", "worm1", "worm2"}
# 4 con heo mẫu khi mới cài hoặc bấm đặt lại: các lần cân (tuổi, kg) và mũi tiêm còn thiếu
SAMPLES = [([(74, 32.4), (88, 42.0)], {"asf", "worm2"}), ([(104, 44.5), (118, 52.0)], {"asf", "fmd", "worm2"}),
           ([(138, 84.0), (152, 96.5)], {"asf"}), ([(144, 91.5), (158, 103.0)], {"asf"})]
STALE = 4.0  # giây không có telemetry thì coi như mất dữ liệu


def find_port():
    if os.environ.get("BARN_PORT"):
        return os.environ["BARN_PORT"]
    for pat in ("/dev/serial/by-id/*", "/dev/ttyACM*", "/dev/ttyUSB*"):
        hits = sorted(glob.glob(pat))
        if hits:
            return hits[0]
    return None


class Barn:
    def __init__(self):
        # d1 = giây mái chạy hết hành trình ở tốc độ 3, r1 = đảo chiều mái
        # c = góc đóng, o = góc mở của từng cổng
        self.cfg = {"n1": "Mái che mưa", "n2": "Cổng nuôi lớn", "n3": "Cổng xuất bán",
                    "d1": 3.0, "r1": False,
                    "c2": 0.0, "o2": 180.0, "c3": 0.0, "o3": 180.0,
                    "rainAuto": True, "dry": 30.0,  # tự che khi mưa, khô bao nhiêu giây thì thu mái
                    "rainTh": 2500.0, "rainAoHigh": False,   # A0 dưới ngưỡng là mưa (True: trên ngưỡng)
                    "lightAuto": True, "ldrTh": 1200.0, "ldrDark": False,  # LDR dưới ngưỡng là tối (True: trên)
                    "fanAuto": True, "fanTh": 30.0,         # trên mức này thì bật quạt, hạ 1 độ thì tắt
                    "kgSell": 90.0,  # từ mức này trở lên thì xuất bán
                    "hold": 5.0,     # giữ cổng mở cho heo đi qua (giây)
                    "feeds": ["06:30", "11:00", "17:00"]}
        self.roof = 0.0        # 0 = thu hết, 1 = che hết (ước tính theo thời gian chạy)
        self.auto = None       # mái đang tự chạy tới cuối hành trình
        self.owner = None      # trình duyệt đang chạy tay mái che
        self.rule = {"rain": None, "light": None, "fan": None}  # trạng thái đã xác nhận
        self.rule_t = {}       # lúc số đo bắt đầu khác trạng thái đó
        self.roof_want = 0     # 1 = cần che, -1 = cần thu
        self.sort = None                       # con heo đang đi qua cổng
        self.pigs = []         # {id, k: cổng, n: thứ tự cân, w: [{a: tuổi, kg, d: ngày, t: giờ}], vac, est}
        self.next_id = 1
        self.seq = 0
        self.feed_until = 0.0                  # > 0 là đang cho ăn
        self.feed_sent = 0.0
        self.fed = ""                          # lần hẹn gần nhất đã chạy (ngày giờ)
        self.last_feed = ""
        self.minute = ""
        self.st = {}
        self.last_rx = 0.0
        self.hist = {"temp": deque(maxlen=240), "hum": deque(maxlen=240)}
        self.clients = set()
        self.ser = None
        self.closing = False
        self.loop = None
        try:
            d = json.loads(SAVE.read_text("utf8"))
            old = dict(d.get("cfg", {}))
            if d.get("v") not in (3, 4):  # bản cũ đặt tên và đánh số servo khác
                for k in ("n1", "n2"):
                    old.pop(k, None)
            self.set_cfg(old)
            if d.get("v") == 4:
                self.next_id, self.seq = int(d["next_id"]), int(d["seq"])
                self.pigs = [{"id": int(x["id"]), "k": x["k"], "n": int(x["n"]), "est": bool(x.get("est")),
                              "vac": sorted(VACCINES & set(x["vac"])),
                              "w": [{"a": int(y["a"]), "kg": float(y["kg"]), "d": str(y["d"]), "t": str(y["t"])} for y in x["w"]]}
                             for x in d["pigs"] if x["k"] in GATES and x["w"]]
            else:  # danh sách cũ không có tuổi heo: giữ bản sao rồi bắt đầu bằng heo mẫu
                SAVE.with_name("config.cu.json").write_text(json.dumps(d, ensure_ascii=False, indent=1), "utf8")
                self.samples()
            self.fed = str(d.get("fed", ""))
            self.roof = min(1.0, max(0.0, float(d.get("roof", 0))))
        except FileNotFoundError:
            self.samples()
        except (ValueError, TypeError, AttributeError, KeyError) as e:
            print("Bỏ qua config.json bị lỗi:", e, flush=True)
            self.samples()

    # ---------- cấu hình ----------
    def set_cfg(self, c):
        for k, old in self.cfg.items():
            if k not in c:
                continue
            v = c[k]
            if isinstance(old, bool):
                self.cfg[k] = bool(v)
            elif isinstance(old, float):
                v = float(v)
                if NUM[k][0] <= v <= NUM[k][1]:
                    self.cfg[k] = v
            elif isinstance(old, list):
                ok = {t for t in v if isinstance(t, str) and re.fullmatch(r"([01]\d|2[0-3]):[0-5]\d", t)}
                self.cfg[k] = sorted(ok)[:12]
            elif isinstance(v, str) and v.strip():
                self.cfg[k] = v.strip()[:24]

    def save(self):
        tmp = SAVE.with_suffix(".tmp")
        try:
            tmp.write_text(json.dumps({"v": 4, "cfg": self.cfg, "roof": self.roof, "fed": self.fed, "next_id": self.next_id, "seq": self.seq, "pigs": self.pigs}, ensure_ascii=False, indent=1), "utf8")
            tmp.replace(SAVE)
        except OSError as e:
            print("Không lưu được config.json:", e, flush=True)

    def sign(self):
        return -1 if self.cfg["r1"] else 1

    def angle(self, g, opened):
        return round(self.cfg[("o" if opened else "c") + g[1]])

    def gate_pos(self, g):
        """0 = đóng, 1 = mở, tính từ góc board báo về."""
        c, o = self.angle(g, False), self.angle(g, True)
        return min(1.0, max(0.0, (self.st.get(g, c) - c) / (o - c))) if o != c else 0.0

    def pos(self):
        return {"s1": self.roof, "s2": self.gate_pos("s2"), "s3": self.gate_pos("s3")}

    def alive(self):
        return bool(self.ser and self.st) and time.monotonic() - self.last_rx < STALE

    def need_board(self):
        if not self.alive():
            raise RuntimeError("Board chưa gửi dữ liệu nên chưa điều khiển được.")
        if "s3" not in self.st:
            raise RuntimeError("ESP32 đang chạy firmware cũ, chưa có servo 3. Hãy nạp main.cpp mới.")

    # ---------- Serial ----------
    def serial_thread(self):
        warned = False
        while not self.closing:
            port, ser = find_port(), None
            try:
                if not port:
                    raise OSError("chưa thấy board nào cắm USB")
                ser = serial.Serial()
                ser.port, ser.baudrate, ser.timeout, ser.write_timeout = port, 115200, 1, 1
                ser.dtr, ser.rts = True, False
                ser.open()
                print("Đã mở", port, flush=True)
                warned = False
                self.loop.call_soon_threadsafe(self.on_open, ser)
                buf = b""
                while not self.closing:
                    buf += ser.read(ser.in_waiting or 1)
                    *lines, buf = buf.split(b"\n")
                    buf = buf[-2000:]
                    for ln in lines:
                        self.loop.call_soon_threadsafe(self.on_line, ln)
            except Exception as e:  # rút dây, thiếu quyền, cổng đang bận...
                if not warned:
                    print("Serial:", e, flush=True)
                    warned = True
            if ser:
                try:
                    ser.close()
                except Exception:
                    pass
                if not self.closing:
                    self.loop.call_soon_threadsafe(self.on_close)
            if not self.closing:
                time.sleep(2)

    def on_open(self, ser):
        self.ser = ser
        self.last_rx = time.monotonic()
        self.write({"s1": 0, "s2": self.angle("s2", False), "s3": self.angle("s3", False), "alarm": 0})  # có thể còn chạy từ trước khi rớt USB
        self.push()

    def on_close(self):
        self.ser = None
        self.st = {}
        self.sort = None
        self.feed_until = 0.0
        self.auto = self.owner = None
        self.rule = dict.fromkeys(self.rule)
        self.rule_t = {}
        self.roof_want = 0
        self.push()

    def write(self, o):
        if not self.ser:
            return False
        try:
            self.ser.write((json.dumps(o, separators=(",", ":")) + "\n").encode())
            return True
        except Exception as e:
            print("Không gửi được lệnh:", e, flush=True)
            return False

    def on_line(self, raw):
        try:
            m = json.loads(raw.decode("utf8", "replace"))
        except ValueError:
            return  # log khởi động của ESP32
        if not isinstance(m, dict) or m.get("type") not in ("telemetry", "ack"):
            return
        self.last_rx = time.monotonic()
        before = [self.st.get(g) for g in GATES]
        self.st.update({k: v for k, v in m.items() if isinstance(v, (int, float))})
        if m["type"] == "telemetry":
            self.check_rules(m)
            for k, q in self.hist.items():
                if isinstance(m.get(k), (int, float)):
                    q.append(m[k])
        if before != [self.st.get(g) for g in GATES]:
            self.push(cfg=False)
        self.cast(m)

    # ---------- phân loại heo theo số ký ----------
    def gate(self, g, opened):
        self.need_board()
        if not self.write({g: self.angle(g, opened)}):
            raise RuntimeError("Pi chưa nối được với board.")

    def samples(self):
        self.pigs, self.next_id, self.seq = [], 1, 0
        for ws, missing in SAMPLES:
            p = self.new_pig(False)
            for a, kg in ws:
                self.add_weight(p, kg, a)
            p["vac"] = sorted(VACCINES - missing)

    def new_pig(self, est):
        p = {"id": self.next_id, "k": "s2", "n": 0, "est": est, "vac": [], "w": []}
        self.next_id += 1
        self.pigs.append(p)
        return p

    def add_weight(self, p, kg, age):
        if p["w"] and p["w"][-1]["a"] == age:
            p["w"].pop()  # cân lại trong cùng ngày tuổi: lấy số mới nhất
        self.seq += 1
        p["w"] = (p["w"] + [{"a": age, "kg": kg, "d": date.today().isoformat(), "t": time.strftime("%H:%M")}])[-60:]
        p["n"], p["k"] = self.seq, "s3" if kg >= self.cfg["kgSell"] else "s2"

    def find(self, pid):
        for p in self.pigs:
            if p["id"] == pid:
                return p
        raise RuntimeError("Không có heo số %s." % pid)

    def weigh(self, kg, age=None, pid=None):
        if not 1 <= kg <= 500:
            raise RuntimeError("Nhập số ký từ 1 đến 500.")
        if age is not None and not 1 <= age <= 1000:
            raise RuntimeError("Nhập tuổi từ 1 đến 1000 ngày.")
        if self.sort:
            raise RuntimeError("Đang có heo đi qua cổng, chờ cổng đóng lại.")
        p = self.find(pid) if pid is not None else None
        if p:
            last = p["w"][-1]
            if age is None:
                age = last["a"] + max(0, (date.today() - date.fromisoformat(last["d"])).days)
            if age < last["a"]:
                raise RuntimeError("Heo số %d lần trước đã %d ngày tuổi, không thể nhỏ hơn." % (p["id"], last["a"]))
        elif len(self.pigs) >= 200:
            raise RuntimeError("Đã đủ 200 con, hãy xóa bớt heo đã bán.")
        self.need_board()
        kg = round(kg, 1)
        p = p or self.new_pig(age is None)
        self.add_weight(p, kg, growth.guess_age(kg) if age is None else age)
        self.sort = {"id": p["id"], "k": p["k"], "kg": kg, "phase": "prep", "sent": 0.0, "until": 0.0}
        self.save()
        self.push(cfg=False)
        self.push_pigs()

    def sort_step(self, now):
        """prep: đóng cổng kia -> open -> hold -> close. Mỗi bước chờ board xác nhận góc rồi mới đi tiếp."""
        s = self.sort
        if not self.alive():
            return self.sort_fail("Mất dữ liệu từ board, đã dừng phân loại.")
        k, other = s["k"], "s2" if s["k"] == "s3" else "s3"
        if s["phase"] == "hold":
            if now >= s["until"]:
                self.phase("close")
            return
        g, opened, nxt = {"prep": (other, False, "open"), "open": (k, True, "hold"), "close": (k, False, None)}[s["phase"]]
        done = self.st.get(g) == self.angle(g, opened)
        if not s["sent"]:
            if done and s["phase"] == "prep":
                return self.phase(nxt)  # cổng kia vốn đang đóng
            try:
                self.gate(g, opened)
            except RuntimeError as e:
                return self.sort_fail(str(e))
            s["sent"] = now
        elif done and now - s["sent"] >= SWING_S:
            if nxt:
                self.phase(nxt)
            else:
                self.sort = None
                self.push(cfg=False)
        elif not done and now - s["sent"] > 2:
            self.sort_fail("Servo %s không nhận lệnh, đã dừng phân loại." % g[1])

    def phase(self, p):
        self.sort.update(phase=p, sent=0.0, until=time.monotonic() + self.cfg["hold"])
        self.push(cfg=False)

    def sort_fail(self, text):
        self.sort = None
        self.cast({"type": "error", "text": text})
        self.push(cfg=False)

    # ---------- mái che mưa ----------
    def run_roof(self, d):
        self.need_board()
        if not self.write({ROOF: 3 * d * self.sign()}):
            raise RuntimeError("Pi chưa nối được với board.")
        self.owner = None
        self.auto = {"dir": d, "t": time.monotonic(), "stop": None}

    def check_rules(self, m):
        """Chỉ phản ứng khi số đo vượt qua ngưỡng, nên người dùng vẫn bật tắt tay được giữa hai lần vượt."""
        c, now = self.cfg, time.monotonic()

        def passed(name, v, th, gap, above):
            """Đã vượt ngưỡng chưa; muốn quay lại thì phải lùi quá ngưỡng một khoảng gap."""
            if self.rule[name]:
                th += -gap if above else gap
            return v > th if above else v < th

        checks = (("rain", "rain_ao", "rainTh", GAP, c["rainAoHigh"], c["dry"]),
                  ("light", "ldr", "ldrTh", GAP, c["ldrDark"], 1.5),
                  ("fan", "temp", "fanTh", 1.0, True, 1.5))
        for name, key, th, gap, above, off_wait in checks:
            v = m.get(key)
            if not isinstance(v, (int, float)):
                continue
            on = passed(name, v, c[th], gap, above)
            if on == self.rule[name]:
                self.rule_t.pop(name, None)
                continue
            t0 = self.rule_t.setdefault(name, now)
            if now - t0 < (1.5 if on else off_wait):
                continue
            if name == "fan" and not self.st.get("temp"):
                continue  # DHT20 chưa đọc được lần nào
            self.rule[name] = on
            self.rule_t.pop(name, None)
            if not c[name + "Auto"]:
                continue
            if name == "rain":
                self.roof_want = 1 if on else -1
            elif self.st.get(name) != int(on) and self.write({name: int(on)}):
                print("Tự động %s %s (%s = %g)" % ("bật" if on else "tắt", "đèn" if name == "light" else "quạt", key, v), flush=True)

    def roof_step(self, now):
        if not self.alive():
            return
        s, a = self.st.get(ROOF, 0) * self.sign(), self.auto
        if a:
            end = self.roof >= 1 if a["dir"] > 0 else self.roof <= 0
            if a["stop"] is None:
                # board không nhận lệnh chạy thì bỏ lượt này và gửi dừng cho chắc
                if end or (not s and now - a["t"] > 2):
                    a["stop"] = now
                    self.write({ROOF: 0})
            elif not s and now - a["stop"] > 0.3:
                self.auto = None
            elif s and now - a["stop"] > 0.8:  # chưa dừng: gửi lại
                a["stop"] = now
                self.write({ROOF: 0})
        elif self.roof_want and not s:
            d, self.roof_want = self.roof_want, 0
            if self.roof < 1 if d > 0 else self.roof > 0:
                try:
                    self.run_roof(d)
                    print("Mưa, đang che mái" if d > 0 else "Tạnh, đang thu mái", flush=True)
                except RuntimeError as e:
                    print("Mái che:", e, flush=True)

    # ---------- cho ăn: chân đèn "alarm" của board tự chớp khi bằng 1 ----------
    def feed(self, on):
        if not self.write({"alarm": 1 if on else 0}):
            raise RuntimeError("Pi chưa nối được với board.")
        self.feed_until = time.monotonic() + FEED_S if on else 0.0
        self.feed_sent = time.monotonic()
        if on:
            self.last_feed = time.strftime("%H:%M")
        self.push(cfg=False)

    def feed_step(self, now):
        t = time.strftime("%H:%M")
        stamp = time.strftime("%Y-%m-%d ") + t
        # board đang rớt thì thử lại cho tới hết phút hẹn
        if t in self.cfg["feeds"] and stamp != self.fed and self.alive():
            try:
                self.feed(True)
                self.fed = stamp
                self.save()
                print("Cho ăn lúc", t, flush=True)
            except RuntimeError:
                pass
        if self.feed_until and now >= self.feed_until:
            self.feed(False) if self.ser else None
            self.feed_until = 0.0
        elif not self.feed_until and self.st.get("alarm") and now - self.feed_sent > 1:
            self.feed_sent = now  # đèn chưa tắt: gửi lại
            self.write({"alarm": 0})
        if t != self.minute:
            self.minute = t
            self.push(cfg=False)

    # ---------- servo: Pi tự đếm thời gian và tự dừng ----------
    async def servo_loop(self):
        prev, shown, moving = time.monotonic(), 0.0, False
        while True:
            await asyncio.sleep(0.05)
            now = time.monotonic()
            dt, prev = min(now - prev, 1.0), now
            was, moving = moving, False
            s = self.st.get(ROOF, 0) * self.sign()
            if s and self.alive():
                moving = True
                self.roof = min(1.0, max(0.0, self.roof + s / 3 * dt / self.cfg["d1"]))
            self.roof_step(now)
            if self.sort:
                self.sort_step(now)
            self.feed_step(now)
            if moving and now - shown > 0.2:
                shown = now
                self.push(cfg=False)
            if was and not moving:
                self.save()
                self.push(cfg=False)

    # ---------- trình duyệt ----------
    def state(self, cfg=True):
        s = self.sort
        m = {"type": "pi", "port": bool(self.ser), "pos": self.pos(), "feed": bool(self.feed_until),
             "sort": s and {"id": s["id"], "k": s["k"], "kg": s["kg"], "phase": s["phase"]},
             "now": time.strftime("%H:%M"), "last": self.last_feed}
        if cfg:
            m["cfg"] = self.cfg
        return m

    def pig_msg(self):
        return {"type": "pigs", "next": self.next_id, "list": [dict(p, **growth.predict(p["w"])) for p in self.pigs]}

    def push(self, cfg=True):
        self.cast(self.state(cfg))

    def push_pigs(self):
        self.cast(self.pig_msg())

    def cast(self, m):
        text = json.dumps(m, ensure_ascii=False)
        for q in list(self.clients):
            if q.full():
                q.get_nowait()  # máy xem quá chậm: bỏ tin cũ nhất
            q.put_nowait(text)

    def command(self, m, who):
        if "set" in m:
            o = {}
            for k, v in m["set"].items():
                lo, hi = LIMITS[k]
                o[k] = min(hi, max(lo, int(v)))
            if not o:
                return
            if any(g in o for g in GATES):
                self.need_board()
                self.sort = None  # người dùng giành quyền điều khiển cổng
            if ROOF in o:
                self.auto, self.roof_want = None, 0
                self.owner = who if o[ROOF] else None
            if "alarm" in o:
                self.feed(o["alarm"])
            if not self.write(o):
                raise RuntimeError("Pi chưa nối được với board.")
            self.push(cfg=False)
        elif "move" in m:
            d = 1 if m["dir"] > 0 else -1
            if m["move"] != ROOF or (self.roof >= 1 if d > 0 else self.roof <= 0):
                return
            self.roof_want = 0
            self.run_roof(d)
        elif "weigh" in m:
            self.weigh(float(m["weigh"]), *(None if m.get(k) is None else int(m[k]) for k in ("age", "id")))
        elif "feed" in m:
            self.feed(bool(m["feed"]))
        elif "vac" in m:
            p, code = self.find(int(m["vac"])), m["code"]
            if code not in VACCINES:
                return
            p["vac"] = sorted(set(p["vac"]) | {code} if m["on"] else set(p["vac"]) - {code})
            self.save()
            self.push_pigs()
        elif "del" in m or "reset" in m:
            if self.sort:
                raise RuntimeError("Đang có heo đi qua cổng, chờ cổng đóng lại.")
            if "reset" in m:
                self.samples()
            else:
                self.pigs.remove(self.find(int(m["del"])))
            self.save()
            self.push_pigs()
        elif m.get("pos") == ROOF:
            self.roof = 1.0 if m["val"] else 0.0
            self.save()
            self.push(cfg=False)
        elif "cfg" in m:
            old = dict(self.cfg)
            self.set_cfg(m["cfg"])
            for name, keys in {"rain": ("rainAuto", "rainTh", "rainAoHigh"), "light": ("lightAuto", "ldrTh", "ldrDark"),
                               "fan": ("fanAuto", "fanTh")}.items():
                if any(old[k] != self.cfg[k] for k in keys):  # đổi ngưỡng thì xét lại từ đầu
                    self.rule[name] = None
                    self.rule_t.pop(name, None)
            self.save()
            self.push()

    async def ws(self, req):
        origin = req.headers.get("Origin")
        if origin and urlsplit(origin).netloc != req.host:
            raise web.HTTPForbidden(text="Sai nguồn trang")  # chặn trang web lạ điều khiển chuồng
        ws = web.WebSocketResponse(heartbeat=5, max_msg_size=4096)
        await ws.prepare(req)
        q = asyncio.Queue(maxsize=200)
        q.put_nowait(json.dumps({"type": "hist", **{k: list(v) for k, v in self.hist.items()}}))
        q.put_nowait(json.dumps({"type": "model", "m": growth.MODEL}))
        q.put_nowait(json.dumps(self.state(), ensure_ascii=False))
        q.put_nowait(json.dumps(self.pig_msg(), ensure_ascii=False))
        self.clients.add(q)

        async def pump():
            while True:
                await ws.send_str(await q.get())

        task = asyncio.ensure_future(pump())
        try:
            async for msg in ws:
                if msg.type != WSMsgType.TEXT:
                    continue
                try:
                    self.command(json.loads(msg.data), ws)
                except RuntimeError as e:
                    q.put_nowait(json.dumps({"type": "error", "text": str(e)}, ensure_ascii=False))
                except (ValueError, KeyError, TypeError, AttributeError, OverflowError):
                    q.put_nowait(json.dumps({"type": "error", "text": "Lệnh không hợp lệ."}, ensure_ascii=False))
        finally:
            task.cancel()
            self.clients.discard(q)
            if self.owner is ws:  # người đang chạy tay bị rớt mạng: dừng mái
                self.owner = None
                self.write({ROOF: 0})
        return ws


async def lifespan(app):
    barn = app["barn"]
    barn.loop = asyncio.get_running_loop()
    th = threading.Thread(target=barn.serial_thread, daemon=True)
    th.start()
    task = asyncio.ensure_future(barn.servo_loop())
    yield
    task.cancel()
    barn.write({"s1": 0, "alarm": 0})
    if barn.ser:
        try:
            barn.ser.flush()
        except Exception:
            pass
    barn.closing = True
    barn.save()
    await barn.loop.run_in_executor(None, th.join, 3)


def main():
    barn = Barn()
    app = web.Application()
    app["barn"] = barn

    async def index(_):
        return web.FileResponse(HERE / "web" / "index.html", headers={"Cache-Control": "no-cache"})

    async def lib(_):
        return web.FileResponse(HERE / "web" / "three.min.js", headers={"Cache-Control": "max-age=604800"})

    app.router.add_get("/", index)
    app.router.add_get("/three.min.js", lib)
    app.router.add_get("/ws", barn.ws)
    app.cleanup_ctx.append(lifespan)
    web.run_app(app, host="0.0.0.0", port=int(os.environ.get("BARN_HTTP_PORT", 8080)), access_log=None, shutdown_timeout=3)


if __name__ == "__main__":
    main()
