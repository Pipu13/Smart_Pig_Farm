#!/usr/bin/env python3
"""Đầu mối duy nhất của chuồng heo: ESP32-S3 (USB Serial, JSON từng dòng) <-> trình duyệt (WebSocket) và HTTP API.

  python3 server.py           chạy với board thật
  python3 server.py --demo    board mô phỏng, dữ liệu riêng (barn_demo.db), không cần ESP32

Biến môi trường (không bắt buộc): BARN_PORT (cổng Serial), BARN_HTTP_PORT (mặc định 8080).

HTTP API:  GET  /api/state  /api/pigs  /api/pigs/<số>  /api/report?day=2026-12-24&fmt=json|md|csv
           POST /api/cmd    cùng lệnh JSON với WebSocket, ví dụ {"weigh": 42, "age": 88}

Servo:  s1 = mái che mưa, quay liên tục, giá trị là tốc độ -3..3
        s2 = cổng chuồng nuôi lớn, giá trị là góc 0..180
        s3 = cổng chuồng xuất bán, giá trị là góc 0..180

Phần dữ liệu nằm ở db.py, dự báo và gợi ý ở analytics.py, báo cáo ngày ở report.py.
"""
import asyncio
import glob
import json
import os
import random
import re
import sys
import threading
import time
from collections import deque
from datetime import date
from pathlib import Path
from urllib.parse import urlsplit

from aiohttp import WSMsgType, web

import analytics
import report
from db import DB

HERE = Path(__file__).resolve().parent
LIMITS = {"s1": (-3, 3), "s2": (0, 180), "s3": (0, 180), "fan": (0, 1), "light": (0, 1), "alarm": (0, 1)}
ROOF = "s1"
GATES = ("s2", "s3")
GAP = 100      # vùng đệm quanh ngưỡng A0 và LDR để thiết bị không bật tắt liên tục
SWING_S = 1.0  # giây chờ cổng xoay xong
FEED_S = 10  # đèn báo cho ăn chớp bao nhiêu giây
NUM = {"d1": (0.5, 120), "dry": (1, 3600), "rainTh": (0, 4095), "ldrTh": (0, 4095), "fanTh": (0, 60),
       "c2": (0, 180), "o2": (0, 180), "c3": (0, 180), "o3": (0, 180),
       "hold": (1, 120), "kgSell": (1, 500), "kgOut": (30, 200)}
DEFAULT = {"n1": "Mái che mưa", "n2": "Cổng nuôi lớn", "n3": "Cổng xuất bán",
           "d1": 3.0, "r1": False,          # giây mái chạy hết hành trình ở tốc độ 3; đảo chiều mái
           "c2": 0.0, "o2": 180.0, "c3": 0.0, "o3": 180.0,  # góc đóng, góc mở của từng cổng
           "rainAuto": True, "dry": 30.0,   # tự che khi mưa, khô bao nhiêu giây thì thu mái
           "rainTh": 2500.0, "rainAoHigh": False,   # A0 dưới ngưỡng là mưa (True: trên ngưỡng)
           "lightAuto": True, "ldrTh": 1200.0, "ldrDark": False,  # LDR dưới ngưỡng là tối (True: trên)
           "fanAuto": True, "fanTh": 30.0,  # trên mức này thì bật quạt, hạ 1 độ thì tắt
           "sortAI": True, "kgSell": 90.0,  # model chọn khu; tắt đi thì dùng mốc số ký này
           "kgOut": 100.0,                  # cân nặng mục tiêu khi xuất bán
           "hold": 5.0,                     # giữ cổng mở cho heo đi qua (giây)
           "feeds": ["06:30", "11:00", "17:00"]}
STALE = 4.0  # giây không có telemetry thì coi như mất dữ liệu


def set_cfg(cfg, c):
    for k, old in DEFAULT.items():
        if k not in c:
            continue
        v = c[k]
        if isinstance(old, bool):
            cfg[k] = bool(v)
        elif isinstance(old, float):
            v = float(v)
            if NUM[k][0] <= v <= NUM[k][1]:
                cfg[k] = v
        elif isinstance(old, list):
            ok = {t for t in v if isinstance(t, str) and re.fullmatch(r"([01]\d|2[0-3]):[0-5]\d", t)}
            cfg[k] = sorted(ok)[:12]
        elif isinstance(v, str) and v.strip():
            cfg[k] = v.strip()[:24]


def load_cfg(path):
    """Trả về (cấu hình, toàn bộ nội dung file). Đọc được cả config.json của các bản trước."""
    cfg, d = dict(DEFAULT), {}
    try:
        d = json.loads(path.read_text("utf8"))
        old = dict(d.get("cfg", {}))
        if d.get("v") not in (3, 4, 5):  # bản đầu đặt tên và đánh số servo khác
            for k in ("n1", "n2"):
                old.pop(k, None)
        set_cfg(cfg, old)
    except FileNotFoundError:
        pass
    except (ValueError, TypeError, AttributeError) as e:
        print("Bỏ qua config.json bị lỗi:", e, flush=True)
        d = {}
    return cfg, d if isinstance(d, dict) else {}


BAD = (ValueError, KeyError, TypeError, AttributeError, OverflowError)


def same_site(req):
    """Chặn trang web lạ điều khiển chuồng qua trình duyệt của người dùng."""
    origin = req.headers.get("Origin")
    if origin and urlsplit(origin).netloc != req.host:
        raise web.HTTPForbidden(text="Sai nguồn trang")


class SimBoard:
    """Đóng vai ESP32 khi chạy --demo: nhận cùng lệnh và gửi cùng telemetry với main.cpp."""

    def __init__(self, barn):
        self.barn, self.wet, self.light = barn, False, 3300
        self.st = {"s1": 0, "s2": 0, "s3": 0, "fan": 0, "light": 0, "alarm": 0}
        self.temp, self.hum = 29.5, 68.0

    def say(self, m):
        self.barn.on_line(json.dumps(m).encode())

    def write(self, data):
        self.st.update(json.loads(data))
        self.barn.loop.call_later(0.05, self.say, dict(self.st, type="ack", key="*"))

    def flush(self):
        pass

    async def run(self):
        self.barn.on_open(self)
        j = lambda a: random.uniform(-a, a)
        while True:
            self.temp += ((25.5 if self.wet else 32) - 2.5 * self.st["fan"] - self.temp) * 0.02 + j(0.05)
            self.hum += ((88 if self.wet else 68) - 6 * self.st["fan"] - self.hum) * 0.02 + j(0.25)
            self.say(dict(self.st, type="telemetry", temp=round(self.temp, 1), hum=round(self.hum, 1), rain_do=int(not self.wet), i2c_err=0,
                          rain_ao=int((1100 if self.wet else 3900) + j(60)), ldr=max(0, min(4095, int(self.light + j(30))))))
            await asyncio.sleep(0.5)


def find_port():
    if os.environ.get("BARN_PORT"):
        return os.environ["BARN_PORT"]
    for pat in ("/dev/serial/by-id/*", "/dev/ttyACM*", "/dev/ttyUSB*"):
        hits = sorted(glob.glob(pat))
        if hits:
            return hits[0]
    return None


class Barn:
    def __init__(self, demo=False):
        self.demo = demo
        self.file = HERE / ("config_demo.json" if demo else "config.json")
        self.cfg, saved = load_cfg(self.file)
        self.db = DB(HERE / ("barn_demo.db" if demo else "barn.db"))
        self.brain = analytics.Brain()
        self.roof = 0.0        # 0 = thu hết, 1 = che hết (ước tính theo thời gian chạy)
        self.auto = None       # mái đang tự chạy tới cuối hành trình
        self.owner = None      # trình duyệt đang chạy tay mái che
        self.rule = {"rain": None, "light": None, "fan": None}  # trạng thái đã xác nhận
        self.rule_t = {}       # lúc số đo bắt đầu khác trạng thái đó
        self.roof_want = 0     # 1 = cần che, -1 = cần thu
        self.sort = None                       # con heo đang đi qua cổng
        self.feed_until = 0.0                  # > 0 là đang cho ăn
        self.feed_sent = 0.0
        self.meal = None                       # bữa đang cho: {src, t}
        self.env = {}                          # cộng dồn số đo trong phút
        self.day = date.today().isoformat()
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
            self.fed = str(saved.get("fed", ""))
            self.roof = min(1.0, max(0.0, float(saved.get("roof", 0))))
        except (ValueError, TypeError):
            pass
        if self.db.fresh:
            self.import_old(saved) or self.db.seed()
        self.save()

    def import_old(self, d):
        """Chuyển đàn heo từ config.json bản trước sang SQLite, giữ nguyên số heo."""
        try:
            pigs = [p for p in d.get("pigs", []) if p["w"]]
            if not pigs:
                return False
            with self.db.c as c:
                for p in pigs:
                    c.execute("INSERT INTO pigs(id, pen, est, created) VALUES(?,?,?,?)", (int(p["id"]), p["k"], int(bool(p.get("est"))), p["w"][0]["d"]))
                    c.executemany("INSERT INTO weights(pig_id, age, kg, day, time) VALUES(?,?,?,?,?)", [(int(p["id"]), int(w["a"]), float(w["kg"]), w["d"], w["t"]) for w in p["w"]])
                    c.executemany("INSERT INTO treatments(pig_id, code, note, day, time) VALUES(?,?,'từ bản cũ',?,?)", [(int(p["id"]), v, p["w"][-1]["d"], p["w"][-1]["t"]) for v in p["vac"]])
                c.execute("UPDATE sqlite_sequence SET seq=? WHERE name='pigs'", (max(int(d.get("next_id", 1)) - 1, max(int(p["id"]) for p in pigs)),))
            print("Đã chuyển %d con heo từ config.json sang barn.db" % len(pigs), flush=True)
            return True
        except (KeyError, TypeError, ValueError, AttributeError) as e:
            print("Không chuyển được đàn heo cũ:", e, flush=True)
            return False

    def save(self):
        tmp = self.file.with_suffix(".tmp")
        try:
            tmp.write_text(json.dumps({"v": 5, "cfg": self.cfg, "roof": self.roof, "fed": self.fed}, ensure_ascii=False, indent=1), "utf8")
            tmp.replace(self.file)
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
        import serial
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
        self.end_meal()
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
            for k in ("temp", "hum", "rain_ao", "ldr"):
                if isinstance(m.get(k), (int, float)) and not (k in ("temp", "hum") and not self.st.get("temp")):  # 0 độ: DHT20 chưa đọc được
                    self.env.setdefault(k, []).append(m[k])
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

    def today(self):
        return date.today().isoformat()

    def find(self, pid):
        p = self.db.herd(pid=int(pid))
        if not p:
            raise RuntimeError("Không có heo số %s." % pid)
        return p[0]

    def check_weight(self, kg, age, p):
        if not 1 <= kg <= 500:
            raise RuntimeError("Nhập số ký từ 1 đến 500.")
        if age is not None and not 1 <= age <= 1000:
            raise RuntimeError("Nhập tuổi từ 1 đến 1000 ngày.")
        if p:
            last = p["w"][-1]
            age = last["age"] + max(0, (date.today() - date.fromisoformat(last["day"])).days) if age is None else age
            if age < last["age"]:
                raise RuntimeError("Heo số %d lần trước đã %d ngày tuổi, không thể nhỏ hơn." % (p["id"], last["age"]))
        return age

    def weigh(self, kg, age=None, pid=None):
        if self.sort:
            raise RuntimeError("Đang có heo đi qua cổng, chờ cổng đóng lại.")
        p = self.find(pid) if pid is not None else None
        age = self.check_weight(kg, age, p)
        if not p and len(self.db.herd()) >= 200:
            raise RuntimeError("Đã đủ 200 con, hãy đánh dấu bớt heo đã bán.")
        self.need_board()
        kg = round(kg, 1)
        if not p:
            pid = self.db.add_pig("s2", age is None)
            age = analytics.guess_age(kg) if age is None else age
        ws = ([w for w in p["w"] if w["age"] < age] if p else []) + [{"age": age, "kg": kg}]
        k, why = self.brain.classify(kg, age, self.brain.adg(ws), self.cfg)
        self.db.add_weight(pid, age, kg, k, round(self.brain.gains([{"w": ws}])[0], 3))
        self.db.event("can", "Heo số %d cân %s kg, %d ngày tuổi, vào khu %s (%s)" % (pid, analytics.vn(kg), age, analytics.PEN[k], why))
        self.sort = {"id": pid, "k": k, "kg": kg, "why": why, "phase": "prep", "sent": 0.0, "until": 0.0}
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
        self.db.event("loi", text)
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
                self.db.event("tu_dong", "Tự động %s %s, %s = %s" % ("bật" if on else "tắt", "đèn" if name == "light" else "quạt", key, analytics.vn(v)))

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
                    self.db.event("tu_dong", "Mưa, che mái" if d > 0 else "Tạnh, thu mái")
                except RuntimeError as e:
                    print("Mái che:", e, flush=True)

    # ---------- cho ăn: chân đèn "alarm" của board tự chớp khi bằng 1 ----------
    def feed(self, on, src="bấm tay"):
        if not self.write({"alarm": 1 if on else 0}):
            raise RuntimeError("Pi chưa nối được với board.")
        self.end_meal()
        self.feed_until = time.monotonic() + FEED_S if on else 0.0
        self.feed_sent = time.monotonic()
        if on:
            self.last_feed = time.strftime("%H:%M")
            self.meal = {"src": src, "t": time.monotonic()}
        self.push(cfg=False)

    def end_meal(self):
        """Ghi lượng cám của bữa vừa cho; dừng sớm thì tính theo tỉ lệ thời gian."""
        m, self.meal = self.meal, None
        if not m:
            return
        part = min(1.0, (time.monotonic() - m["t"]) / FEED_S)
        herd = self.db.herd()
        for k, t in self.brain.light(herd, self.today(), self.cfg)[1].items() if herd else ():
            if t["n"]:
                self.db.fed(k, t["kg"] / (len(self.cfg["feeds"]) or 1) * part, t["n"], m["src"])

    def feed_step(self, now):
        t = time.strftime("%H:%M")
        stamp = time.strftime("%Y-%m-%d ") + t
        # board đang rớt thì thử lại cho tới hết phút hẹn
        if t in self.cfg["feeds"] and stamp != self.fed and self.alive():
            try:
                self.feed(True, "hẹn giờ")
                self.fed = stamp
                self.save()
            except RuntimeError:
                pass
        if self.feed_until and now >= self.feed_until:
            try:
                self.feed(False)
            except RuntimeError:
                self.end_meal()
            self.feed_until = 0.0
        elif not self.feed_until and self.st.get("alarm") and now - self.feed_sent > 1:
            self.feed_sent = now  # đèn chưa tắt: gửi lại
            self.write({"alarm": 0})
        if t != self.minute:
            self.new_minute(t)

    def new_minute(self, t):
        """Mỗi phút: ghi môi trường của phút vừa qua; sang ngày mới thì chốt báo cáo hôm qua."""
        e, self.env = self.env, {}
        if self.minute and e:
            r = {k: round(sum(v) / len(v), 1) for k, v in e.items()}
            ao, th = r.get("rain_ao"), self.cfg["rainTh"]
            r.update(rain=None if ao is None else int(ao > th if self.cfg["rainAoHigh"] else ao < th),
                     fan=self.st.get("fan"), light=self.st.get("light"), roof=round(self.roof, 2))
            self.db.add_env(self.day, self.minute, r)
        self.minute = t
        if self.today() != self.day:
            self.close_day(self.day)
            self.day = self.today()
            self.push_pigs()
        self.push(cfg=False)

    def close_day(self, day):
        try:
            report.store(report.build(self.db, self.brain, self.cfg, day))
            print("Đã chốt báo cáo", day, flush=True)
        except OSError as e:
            print("Không lưu được báo cáo:", e, flush=True)

    def catch_up(self):
        """Pi tắt qua nửa đêm thì chốt bù các ngày có số liệu mà chưa có báo cáo."""
        if self.demo:
            return
        for d in self.db.q("SELECT DISTINCT day FROM env WHERE day<? ORDER BY day DESC LIMIT 31", self.today()):
            if not (HERE / "reports" / (d["day"] + ".json")).exists():
                self.close_day(d["day"])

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
             "sort": s and {"id": s["id"], "k": s["k"], "kg": s["kg"], "why": s["why"], "phase": s["phase"]},
             "now": time.strftime("%H:%M"), "last": self.last_feed, "demo": self.demo, "ai": bool(self.brain.m)}
        if cfg:
            m["cfg"] = self.cfg
        return m

    def env_now(self):
        t, h = (self.st.get("temp") or None, self.st.get("hum")) if self.alive() else (None, None)
        return {"temp": t, "hum": h, "thi": analytics.thi(t, h)}

    def pig_msg(self):
        pigs, total = self.brain.light(self.db.herd(), self.today(), self.cfg)
        nxt = self.db.q("SELECT seq FROM sqlite_sequence WHERE name='pigs'")
        return {"type": "pigs", "next": (nxt[0]["seq"] if nxt else 0) + 1, "list": pigs,
                "feed": {k: round(t["kg"], 2) for k, t in total.items()}, "meals": len(self.cfg["feeds"]) or 1}

    def pig(self, pid):
        return self.brain.profile(self.find(pid), self.today(), self.env_now(), self.cfg)

    def report(self, day=None):
        day = date.fromisoformat(day).isoformat() if day else self.today()
        return report.build(self.db, self.brain, self.cfg, day)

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
        """Chạy một lệnh. Giá trị trả về (nếu có) chỉ gửi cho người hỏi."""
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
        elif "preview" in m:
            q = m["preview"]
            p, kg = self.find(q["id"]) if q.get("id") is not None else None, float(q["kg"])
            return self.brain.preview(kg, self.check_weight(kg, None if q.get("age") is None else int(q["age"]), p), p, self.cfg)
        elif "detail" in m:
            return self.pig(m["detail"])
        elif "report" in m:
            return {"type": "report", "r": self.report(m["report"])}
        elif "feed" in m:
            self.feed(bool(m["feed"]))
        elif "vac" in m:  # tick hoặc bỏ tick một mũi trong lịch
            p, code = self.find(m["vac"]), m["code"]
            if code not in {v[0] for v in analytics.VAC}:
                raise ValueError
            if m["on"]:
                self.db.treat(p["id"], code)
            else:
                self.db.x("DELETE FROM treatments WHERE pig_id=? AND code=?", p["id"], code)
            self.push_pigs()
        elif "treat" in m:  # ghi nhận đợt bổ sung cho một con, hoặc cả đàn nếu treat = null
            if m["code"] not in analytics.CODES:
                raise ValueError
            pid = None if m["treat"] is None else self.find(m["treat"])["id"]
            self.db.treat(pid, m["code"], str(m.get("note") or "").strip()[:120])
            self.push_pigs()
        elif "due" in m:  # ngày muốn bán, null để bỏ
            p, d = self.find(m["due"]), m.get("day")
            self.db.x("UPDATE pigs SET due=? WHERE id=?", date.fromisoformat(d).isoformat() if d else None, p["id"])
            self.push_pigs()
        elif "left" in m:  # cám thừa cân được trong máng
            kg = float(m["kg"])
            if m["left"] not in GATES or not 0 < kg <= 1000:
                raise RuntimeError("Nhập số ký cám thừa lớn hơn 0.")
            self.db.fed(m["left"], kg, 0, "cân máng", "thua")
        elif "close" in m:
            report.store(self.report())
            return {"type": "saved", "text": "Đã lưu báo cáo hôm nay vào thư mục reports."}
        elif "sim" in m and self.demo and self.ser:
            self.ser.wet, self.ser.light = bool(m["sim"]["rain"]), min(4095, max(0, int(m["sim"]["light"])))
        elif "sold" in m or "reset" in m:
            if self.sort:
                raise RuntimeError("Đang có heo đi qua cổng, chờ cổng đóng lại.")
            if "reset" in m:
                self.db.backup("barn_truoc_reset%s.db" % ("_demo" if self.demo else ""))
                self.db.seed()
                self.db.event("dan", "Đặt lại đàn về 4 heo mẫu")
            else:
                p = self.find(m["sold"])
                self.db.x("UPDATE pigs SET sold=? WHERE id=?", self.today(), p["id"])
                self.db.event("dan", "Heo số %d đã bán, lần cân cuối %s kg" % (p["id"], analytics.vn(p["w"][-1]["kg"])))
            self.push_pigs()
        elif m.get("pos") == ROOF:
            self.roof = 1.0 if m["val"] else 0.0
            self.save()
            self.push(cfg=False)
        elif "cfg" in m:
            old = dict(self.cfg)
            set_cfg(self.cfg, m["cfg"])
            for name, keys in {"rain": ("rainAuto", "rainTh", "rainAoHigh"), "light": ("lightAuto", "ldrTh", "ldrDark"),
                               "fan": ("fanAuto", "fanTh")}.items():
                if any(old[k] != self.cfg[k] for k in keys):  # đổi ngưỡng thì xét lại từ đầu
                    self.rule[name] = None
                    self.rule_t.pop(name, None)
            self.save()
            self.push()
            self.push_pigs()
        else:
            raise ValueError

    async def ws(self, req):
        same_site(req)
        ws = web.WebSocketResponse(heartbeat=5, max_msg_size=4096)
        await ws.prepare(req)
        q = asyncio.Queue(maxsize=200)
        q.put_nowait(json.dumps({"type": "hist", **{k: list(v) for k, v in self.hist.items()}}))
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
                    a = self.command(json.loads(msg.data), ws)
                    if a:
                        q.put_nowait(json.dumps(a, ensure_ascii=False))
                except RuntimeError as e:
                    q.put_nowait(json.dumps({"type": "error", "text": str(e)}, ensure_ascii=False))
                except BAD:
                    q.put_nowait(json.dumps({"type": "error", "text": "Lệnh không hợp lệ."}, ensure_ascii=False))
        finally:
            task.cancel()
            self.clients.discard(q)
            if self.owner is ws:  # người đang chạy tay bị rớt mạng: dừng mái
                self.owner = None
                self.write({ROOF: 0})
        return ws


def api(barn):
    """HTTP API, dùng chung dữ liệu và lệnh với WebSocket."""
    def answer(o, status=200):
        return web.json_response(o, status=status, dumps=lambda x: json.dumps(x, ensure_ascii=False))

    def safe(fn):
        async def run(req):
            try:
                return await fn(req)
            except RuntimeError as e:
                return answer({"error": str(e)}, 409)
            except BAD:
                return answer({"error": "Yêu cầu không hợp lệ."}, 400)
        return run

    async def state(_):
        return answer(dict(barn.state(), board=barn.st, env=barn.env_now()))

    async def pigs(_):
        return answer(barn.pig_msg())

    async def pig(req):
        return answer(barn.pig(req.match_info["id"]))

    async def rep(req):
        fmt, r = req.query.get("fmt", "json"), barn.report(req.query.get("day"))
        fn, mime = report.FORMATS[fmt]
        return web.Response(text=fn(r), content_type=mime, charset="utf-8",
                            headers={"Content-Disposition": 'attachment; filename="bao-cao-%s.%s"' % (r["ngay"], fmt)})

    async def cmd(req):
        same_site(req)
        if req.content_type != "application/json":
            raise ValueError
        return answer(barn.command(await req.json(), None) or {"ok": True})

    return [web.get("/api/state", safe(state)), web.get("/api/pigs", safe(pigs)), web.get(r"/api/pigs/{id:\d+}", safe(pig)),
            web.get("/api/report", safe(rep)), web.post("/api/cmd", safe(cmd))]


async def lifespan(app):
    barn = app["barn"]
    barn.loop = asyncio.get_running_loop()
    th = None
    if barn.demo:
        tasks = [asyncio.ensure_future(SimBoard(barn).run())]
    else:
        tasks = []
        th = threading.Thread(target=barn.serial_thread, daemon=True)
        th.start()
    barn.catch_up()
    tasks.append(asyncio.ensure_future(barn.servo_loop()))
    yield
    for t in tasks:
        t.cancel()
    barn.write({"s1": 0, "alarm": 0})
    if barn.ser:
        try:
            barn.ser.flush()
        except Exception:
            pass
    barn.closing = True
    barn.end_meal()
    barn.save()
    if th:
        await barn.loop.run_in_executor(None, th.join, 3)


def main():
    barn = Barn(demo="--demo" in sys.argv)
    app = web.Application(client_max_size=4096)
    app["barn"] = barn

    async def index(_):
        return web.FileResponse(HERE / "web" / "index.html", headers={"Cache-Control": "no-cache"})

    async def lib(_):
        return web.FileResponse(HERE / "web" / "three.min.js", headers={"Cache-Control": "max-age=604800"})

    app.add_routes([web.get("/", index), web.get("/three.min.js", lib), web.get("/ws", barn.ws)] + api(barn))
    app.cleanup_ctx.append(lifespan)
    port = int(os.environ.get("BARN_HTTP_PORT", 8080))
    print("Mở http://localhost:%d%s" % (port, "  (board mô phỏng)" if barn.demo else ""), flush=True)
    web.run_app(app, host="0.0.0.0", port=port, access_log=None, shutdown_timeout=3, print=None)


if __name__ == "__main__":
    main()
