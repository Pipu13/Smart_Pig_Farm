#!/usr/bin/env python3
"""Đầu mối duy nhất của chuồng heo: ESP32-S3 (USB Serial, khung có CRC, xem link.py) <-> trình duyệt (WebSocket) và HTTP API.

  python3 server.py           chạy với board thật
  python3 server.py --demo    board mô phỏng, dữ liệu riêng (barn_demo.db), không cần ESP32

Biến môi trường (không bắt buộc): BARN_PORT (cổng Serial), BARN_HTTP_PORT (mặc định 8080),
BARN_CORRUPT (chỉ để test T7: tỉ lệ khung gửi đi bị làm hỏng, ví dụ 0.05).

Các tác vụ trên Pi chạy trong bộ lập lịch rtos.py (ưu tiên cao chạy trước):
  Dispatch 6 (hàng đợi rx), Link 5 (100 ms), Roof 4 (50 ms), Feeder 3 (200 ms),
  Logger 2 (hàng đợi log), Clock 1 (1 s), Monitor 1 (2 s).

HTTP API:  GET  /api/state  /api/pigs  /api/pigs/<số>  /api/tasks  /api/report?day=2026-12-24&fmt=json|md|csv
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
from link import Link, Parser, encode
from rtos import Kernel

HERE = Path(__file__).resolve().parent
LIMITS = {"s1": (-3, 3), "s2": (0, 180), "s3": (0, 180), "fan": (0, 1), "light": (0, 1), "alarm": (0, 1)}
ROOF = "s1"
GATES = ("s2", "s3")
GAP = 100      # vùng đệm quanh ngưỡng A0 và LDR để thiết bị không bật tắt liên tục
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
ESP_TASKS = (("Control", 5, 0, 1), ("CommRx", 4, 10, 0), ("Input", 4, 20, 1), ("AI", 3, 0, 1),
             ("Sensor", 3, 500, 1), ("CommTx", 2, 0, 0), ("Display", 1, 0, 0), ("Stats", 1, 5000, 0))  # tên, ưu tiên, chu kỳ ms (0 = sự kiện), core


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
    """Đóng vai ESP32 khi chạy --demo: cùng khung CRC, cùng lệnh, cùng máy trạng thái cổng và model như main.cpp.
    Không gửi số đo thời gian task vì đó phải là số đo trên board thật."""

    def __init__(self, barn):
        self.barn, self.wet, self.light = barn, False, 3300
        self.st = {"s1": 0, "s2": 0, "s3": 0, "fan": 0, "light": 0, "alarm": 0}
        self.temp, self.hum = 29.5, 68.0
        self.parser, self.seq, self.fsm, self.timer = Parser(), 0, "idle", None
        self.cfg = {"c2": 0, "o2": 180, "c3": 0, "o3": 180, "hold": 5}
        self.job, self.k, self.p = {}, "s2", -1.0

    def say(self, m):
        frame = encode(self.seq, json.dumps(m, separators=(",", ":")).encode())
        self.seq = (self.seq + 1) % 256
        self.barn.loop.call_later(0.005, self.barn.on_bytes, frame)

    def out(self):
        self.say(dict(self.st, type="out"))

    def write(self, data):
        for seq, payload in self.parser.feed(data):
            m = json.loads(payload)
            if "hb" in m:
                continue
            self.say({"type": "ack", "ack": seq})
            if "weigh" in m:
                self.weigh(m["weigh"])
            elif "cfg" in m:
                self.cfg.update(m["cfg"])
            elif not ({"stats_reset", "corrupt"} & set(m)):
                if ("s2" in m or "s3" in m) and self.fsm != "idle":
                    self.enter("idle", "manual")
                self.st.update({k: v for k, v in m.items() if k in self.st})
                self.out()

    def flush(self):
        pass

    def weigh(self, w):
        if self.fsm != "idle":
            return self.say({"type": "fsm", "st": self.fsm, "id": w["id"], "err": "busy"})
        self.job, self.p = w, -1.0
        if w.get("gate") in (2, 3) or w["kg"] >= w["goal"]:
            self.k = "s%d" % (w.get("gate") or 3)
            return self.enter("prep", "pi" if w.get("gate") else "at_goal")
        m = self.barn.brain.m
        x = [w["goal"] - w["kg"], w["age"]] + ([w["adg"]] if "adg" in w else [])
        self.p = float(m["sell_old" if "adg" in w else "sell_new"].predict_proba([x])[0][1])
        self.k = "s3" if self.p >= 0.5 else "s2"
        self.say({"type": "ai", "id": w["id"], "p": round(self.p, 6), "us": 0})
        self.enter("prep")

    def enter(self, st, why=None):
        if self.timer:
            self.timer.cancel()
        self.fsm, other, later = st, "s2" if getattr(self, "k", "s2") == "s3" else "s3", None
        if st == "prep":
            if self.st[other] == self.cfg["c" + other[1]]:
                self.fsm = "prep"
                self.report(why)
                return self.enter("open")
            self.st[other] = self.cfg["c" + other[1]]
            later = (1.0, "open")
        elif st == "open":
            self.st[self.k] = self.cfg["o" + self.k[1]]
            later = (1.0, "hold")
        elif st == "hold":
            later = (self.cfg["hold"], "close")
        elif st == "close":
            self.st[self.k] = self.cfg["c" + self.k[1]]
            later = (1.0, "idle")
        if st in ("prep", "open", "close"):
            self.out()
        self.timer = later and self.barn.loop.call_later(later[0], self.enter, later[1])
        self.report(why)

    def report(self, why):
        m = {"type": "fsm", "st": self.fsm, "id": self.job.get("id"), "k": getattr(self, "k", ""), "p": round(self.p, 4), "us": 0}
        if why:
            m["why"] = why
        self.say(m)

    async def run(self):
        self.barn.on_open(self)
        j = lambda a: random.uniform(-a, a)
        t0 = time.monotonic()
        while True:
            self.temp += ((25.5 if self.wet else 32) - 2.5 * self.st["fan"] - self.temp) * 0.02 + j(0.05)
            self.hum += ((88 if self.wet else 68) - 6 * self.st["fan"] - self.hum) * 0.02 + j(0.25)
            self.say(dict(self.st, type="telemetry", ms=int((time.monotonic() - t0) * 1000), temp=round(self.temp, 1), hum=round(self.hum, 1),
                          rain_do=int(not self.wet), i2c_err=0, fsm=self.fsm, link=1,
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
        self.link = Link(self.raw_write, corrupt=float(os.environ.get("BARN_CORRUPT", 0) or 0))
        self.link.on_lost = self.on_lost
        self.esp_stats = None                  # bản tin stats mới nhất của ESP32
        self.esp_ms = 0                        # thời gian chạy của ESP32, giảm xuống nghĩa là board vừa khởi động lại
        self.ai_us = deque(maxlen=1000)        # thời gian suy luận trên ESP32
        self.k = Kernel()
        self.rxq, self.logq = self.k.queue("rx", 512), self.k.queue("log", 512)
        self.k.on_queue("Dispatch", 6, self.rxq, self.on_msg)
        self.k.periodic("Link", 5, 0.1, lambda now: self.ser and self.link.tick())
        self.k.periodic("Roof", 4, 0.05, self.roof_task)
        self.k.periodic("Feeder", 3, 0.2, self.feed_step)
        self.k.on_queue("Logger", 2, self.logq, lambda job: job())
        self.k.periodic("Clock", 1, 1.0, self.clock_step)
        self.k.periodic("Monitor", 1, 2.0, lambda now: self.cast(self.task_msg()))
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

    def ev(self, kind, text):
        """Ghi nhật ký qua tác vụ Logger để tác vụ gọi không phải chờ SQLite."""
        self.logq.put(lambda: self.db.event(kind, text))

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
                while not self.closing:
                    data = ser.read(ser.in_waiting or 1)
                    if data:
                        self.loop.call_soon_threadsafe(self.on_bytes, data)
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
        self.link.clear()
        self.last_rx = time.monotonic()
        self.esp_ms = 0
        self.send_cfg()
        self.write({"s1": 0, "s2": self.angle("s2", False), "s3": self.angle("s3", False), "alarm": 0})  # có thể còn chạy từ trước khi rớt USB
        self.push()

    def send_cfg(self):
        c = self.cfg
        self.write({"cfg": {"c2": self.angle("s2", False), "o2": self.angle("s2", True), "c3": self.angle("s3", False),
                            "o3": self.angle("s3", True), "hold": round(c["hold"]), "fanTh": c["fanTh"]}})

    def on_lost(self, obj):
        """Lệnh đã gửi 4 lần mà board không xác nhận."""
        self.ev("loi", "Mất lệnh gửi ESP32 sau 3 lần gửi lại: %s" % json.dumps(obj)[:80])
        if "cfg" in obj and self.ser:  # board có thể đang khởi động: gửi lại cấu hình
            self.send_cfg()

    def on_close(self):
        self.ser = None
        self.link.clear()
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
        """Gửi một lệnh tới ESP32 qua link.py: đánh số, tính CRC, gửi lại nếu board chưa xác nhận."""
        if not self.ser:
            return False
        self.link.send(o)
        return True

    def raw_write(self, data):
        try:
            self.ser.write(data)
        except Exception as e:
            print("Không gửi được lệnh:", e, flush=True)

    def on_bytes(self, data):
        """Byte từ cổng Serial: tách khung, kiểm CRC, rồi xếp tin vào hàng đợi cho tác vụ Dispatch."""
        for m in self.link.on_bytes(data):
            self.rxq.put(m)

    def on_msg(self, m):
        """Tác vụ Dispatch: xử lý một tin từ ESP32."""
        kind = m.get("type")
        self.last_rx = time.monotonic()
        if kind == "stats":
            self.esp_stats = dict(m, at=time.time())
            return
        if kind == "fsm":
            self.on_fsm(m)
        elif kind == "ai":
            if isinstance(m.get("us"), int) and not self.demo:
                self.ai_us.append(m["us"])
        elif kind == "btn" and not self.feed_until:
            try:
                self.feed(True, "nút trên board")
            except RuntimeError:
                pass
        if kind not in ("telemetry", "out"):
            self.cast(m)
            return
        before = [self.st.get(g) for g in GATES]
        self.st.update({k: v for k, v in m.items() if isinstance(v, (int, float)) and k != "ms"})
        if kind == "telemetry":
            ms = m.get("ms")
            if isinstance(ms, int):
                if ms < self.esp_ms:  # ESP32 vừa khởi động lại và mất cấu hình
                    self.send_cfg()
                self.esp_ms = ms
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
        adg = self.brain.adg(ws)
        k, why = self.brain.classify(kg, age, adg, self.cfg)
        goal = self.cfg["kgOut"]
        # ESP32 tự suy luận khi số liệu nằm trong vùng model đã học; ngoài vùng đó Pi chỉ định cổng và ghi lý do
        on_esp = self.cfg["sortAI"] and self.brain.known(kg, age) and kg < goal
        job = {"id": pid, "kg": kg, "age": age, "goal": goal}
        if on_esp and adg is not None:
            job["adg"] = round(adg, 4)
        if not on_esp:
            job["gate"] = int(k[1])
        self.db.add_weight(pid, age, kg, k, round(self.brain.gains([{"w": ws}])[0], 3))
        self.ev("can", "Heo số %d cân %s kg, %d ngày tuổi, %s" % (pid, analytics.vn(kg), age,
                "gửi ESP32 suy luận" if on_esp else "vào khu %s (%s)" % (analytics.PEN[k], why)))
        if not self.write({"weigh": job}):
            raise RuntimeError("Pi chưa nối được với board.")
        self.sort = {"id": pid, "k": k, "kg": kg, "why": "model AI trên ESP32 đang tính" if on_esp else why,
                     "phase": "infer" if on_esp else "prep", "esp": on_esp, "t0": time.monotonic()}
        self.push(cfg=False)
        self.push_pigs()

    def on_fsm(self, m):
        """Máy trạng thái cổng chạy trên ESP32; Pi chỉ theo dõi, ghi nhật ký và hiển thị."""
        s = self.sort
        if not s or m.get("id") != s["id"]:
            return
        why = m.get("why")
        if m.get("err"):
            return self.sort_fail("ESP32 đang bận với một con khác, chưa phân loại heo số %d." % s["id"])
        if s["esp"] and m.get("k") in GATES and isinstance(m.get("p"), (int, float)) and m["p"] >= 0 and s["phase"] == "infer":
            k = m["k"]
            s["why"] = "model trên ESP32: khả năng đạt %s kg trong 14 ngày tới là %d%%" % (analytics.vn(self.cfg["kgOut"], 0), round(m["p"] * 100))
            if k != s["k"]:
                s["k"] = k
                self.db.x("UPDATE pigs SET pen=? WHERE id=?", k, s["id"])
                self.push_pigs()
            self.ev("can", "Heo số %d vào khu %s (%s)" % (s["id"], analytics.PEN[k], s["why"]))
        if why in ("manual", "link_lost", "ai_timeout"):
            self.ev("loi", {"manual": "Cổng bị điều khiển tay, đã hủy phân loại heo số %d.",
                            "link_lost": "ESP32 mất liên lạc với Pi, đã đóng cổng khi đang phân loại heo số %d.",
                            "ai_timeout": "Model trên ESP32 không trả kết quả kịp, đã hủy phân loại heo số %d."}[why] % s["id"])
        if m.get("st") == "idle":
            self.sort = None
        else:
            s["phase"] = m.get("st", s["phase"])
        self.push(cfg=False)

    def sort_fail(self, text):
        self.sort = None
        self.ev("loi", text)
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
                self.ev("tu_dong", "Tự động %s %s, %s = %s" % ("bật" if on else "tắt", "đèn" if name == "light" else "quạt", key, analytics.vn(v)))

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
                    self.ev("tu_dong", "Mưa, che mái" if d > 0 else "Tạnh, thu mái")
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

    def clock_step(self, now):
        """Tác vụ Clock: sang phút mới, sang ngày mới, và canh thời gian phân loại."""
        t = time.strftime("%H:%M")
        if t != self.minute:
            self.new_minute(t)
        s = self.sort
        if s and (not self.alive() or now - s["t0"] > self.cfg["hold"] + 10):
            self.sort_fail("Không nhận được trạng thái cổng từ ESP32, đã dừng theo dõi phân loại.")

    def new_minute(self, t):
        """Mỗi phút: ghi môi trường của phút vừa qua; sang ngày mới thì chốt báo cáo hôm qua."""
        e, self.env = self.env, {}
        if self.minute and e:
            r = {k: round(sum(v) / len(v), 1) for k, v in e.items()}
            ao, th = r.get("rain_ao"), self.cfg["rainTh"]
            r.update(rain=None if ao is None else int(ao > th if self.cfg["rainAoHigh"] else ao < th),
                     fan=self.st.get("fan"), light=self.st.get("light"), roof=round(self.roof, 2))
            self.logq.put(lambda d=self.day, m=self.minute, r=r: self.db.add_env(d, m, r))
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

    # ---------- tác vụ Roof: mái che không có cảm biến vị trí, Pi tự đếm thời gian và tự dừng ----------
    def roof_task(self, now):
        prev, self.roof_prev = getattr(self, "roof_prev", now), now
        dt = min(now - prev, 1.0)
        was, moving = getattr(self, "roof_moving", False), False
        s = self.st.get(ROOF, 0) * self.sign()
        if s and self.alive():
            moving = True
            self.roof = min(1.0, max(0.0, self.roof + s / 3 * dt / self.cfg["d1"]))
        self.roof_moving = moving
        self.roof_step(now)
        if moving and now - getattr(self, "roof_shown", 0.0) > 0.2:
            self.roof_shown = now
            self.push(cfg=False)
        if was and not moving:
            self.save()
            self.push(cfg=False)

    # ---------- tác vụ Monitor: trạng thái các tác vụ của cả hai board ----------
    def task_msg(self):
        e = self.esp_stats
        esp = None
        if e and isinstance(e.get("t"), list) and len(e["t"]) == len(ESP_TASKS):
            esp = {"age_s": round(time.time() - e["at"], 1), "up_s": round(e.get("up", 0) / 1000), "heap": e.get("heap"), "heap_min": e.get("heap_min"),
                   "link": {k: e.get(k) for k in ("rx", "crc", "len", "cut", "dup", "tx", "drop", "lost")},
                   "tasks": [{"name": n, "prio": p, "period_ms": T, "core": c, "runs": v[0], "mean_us": v[1], "max_us": v[2], "stack_free": v[3]}
                             for (n, p, T, c), v in zip(ESP_TASKS, e["t"])]}
        ai = sorted(self.ai_us)
        return {"type": "tasks", "pi": self.k.stats(), "esp": esp, "link": self.link.stats(),
                "ai": {"n": len(ai), "mean_us": round(sum(ai) / len(ai), 1) if ai else None, "max_us": ai[-1] if ai else None}}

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
                if self.sort:  # người dùng giành quyền điều khiển cổng; ESP32 cũng tự hủy phân loại
                    self.ev("loi", "Cổng bị điều khiển tay, đã hủy phân loại heo số %d." % self.sort["id"])
                self.sort = None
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
        elif "stats_reset" in m:  # measure.py: bắt đầu một lần đo mới
            self.link.reset_stats()
            self.k.reset_stats()
            self.ai_us.clear()
            self.esp_stats = None
            self.write({"stats_reset": 1})
        elif "corrupt" in m:  # chỉ để test T7: tỉ lệ khung Pi gửi bị hỏng, và cứ N khung ESP32 gửi thì hỏng 1
            self.link.corrupt = min(0.5, max(0.0, float(m["corrupt"])))
            self.write({"corrupt": int(m.get("esp_every", 0))})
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
                self.ev("dan", "Đặt lại đàn về 4 heo mẫu")
            else:
                p = self.find(m["sold"])
                self.db.x("UPDATE pigs SET sold=? WHERE id=?", self.today(), p["id"])
                self.ev("dan", "Heo số %d đã bán, lần cân cuối %s kg" % (p["id"], analytics.vn(p["w"][-1]["kg"])))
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
            if self.ser:
                self.send_cfg()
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

    async def tasks(_):
        return answer(barn.task_msg())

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
            web.get("/api/report", safe(rep)), web.get("/api/tasks", safe(tasks)), web.post("/api/cmd", safe(cmd))]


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
    tasks.append(asyncio.ensure_future(barn.k.run()))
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
    while len(barn.logq):  # ghi nốt nhật ký còn trong hàng đợi
        barn.logq.get()()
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
