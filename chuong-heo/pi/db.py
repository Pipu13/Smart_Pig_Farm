"""Kho dữ liệu SQLite (barn.db): heo, lần cân, thuốc và vaccine, thức ăn, môi trường, nhật ký."""
import sqlite3
import time
from datetime import date
from pathlib import Path

HERE = Path(__file__).resolve().parent
SCHEMA = """
CREATE TABLE IF NOT EXISTS pigs(id INTEGER PRIMARY KEY AUTOINCREMENT, pen TEXT NOT NULL, est INTEGER NOT NULL DEFAULT 0,
  created TEXT NOT NULL, due TEXT, sold TEXT);
CREATE TABLE IF NOT EXISTS weights(id INTEGER PRIMARY KEY AUTOINCREMENT, pig_id INTEGER NOT NULL REFERENCES pigs(id) ON DELETE CASCADE,
  age INTEGER NOT NULL, kg REAL NOT NULL, day TEXT NOT NULL, time TEXT NOT NULL, pred REAL);
CREATE TABLE IF NOT EXISTS treatments(id INTEGER PRIMARY KEY AUTOINCREMENT, pig_id INTEGER REFERENCES pigs(id) ON DELETE CASCADE,
  code TEXT NOT NULL, note TEXT NOT NULL DEFAULT '', day TEXT NOT NULL, time TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS feed(id INTEGER PRIMARY KEY AUTOINCREMENT, day TEXT NOT NULL, time TEXT NOT NULL, pen TEXT NOT NULL,
  kind TEXT NOT NULL, kg REAL NOT NULL, pigs INTEGER NOT NULL, src TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS env(day TEXT NOT NULL, time TEXT NOT NULL, temp REAL, hum REAL, rain_ao REAL, ldr REAL,
  rain INTEGER, fan INTEGER, light INTEGER, roof REAL, PRIMARY KEY(day, time));
CREATE TABLE IF NOT EXISTS events(id INTEGER PRIMARY KEY AUTOINCREMENT, day TEXT NOT NULL, time TEXT NOT NULL, kind TEXT NOT NULL, text TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS w_pig ON weights(pig_id, age);
CREATE INDEX IF NOT EXISTS t_pig ON treatments(pig_id);
CREATE INDEX IF NOT EXISTS f_day ON feed(day);
CREATE INDEX IF NOT EXISTS e_day ON events(day);
"""
DONE = ("myc", "pcv", "prrs1", "prrs2", "salm", "csf", "past", "worm1")
# 4 heo mẫu: khu, các lần cân (tuổi, kg), mũi đã làm. Số 2 cố tình chậm lớn và thiếu mũi lở mồm long móng.
SEED = (("s2", ((74, 32.4), (88, 42.0)), DONE + ("fmd",)), ("s2", ((104, 44.5), (118, 52.0)), DONE),
        ("s3", ((138, 84.0), (152, 96.5)), DONE + ("fmd", "worm2")), ("s3", ((144, 91.5), (158, 103.0)), DONE + ("fmd", "worm2")))


def now():
    return date.today().isoformat(), time.strftime("%H:%M")


class DB:
    def __init__(self, path=HERE / "barn.db"):
        self.path = Path(path)
        self.c = sqlite3.connect(self.path, timeout=5)
        self.c.row_factory = sqlite3.Row
        self.c.execute("PRAGMA journal_mode=WAL")
        self.c.execute("PRAGMA foreign_keys=ON")
        self.c.executescript(SCHEMA)
        self.fresh = not self.q("SELECT 1 FROM sqlite_sequence WHERE name='pigs'")  # chưa từng có con heo nào

    def q(self, sql, *a):
        return [dict(r) for r in self.c.execute(sql, a)]

    def x(self, sql, *a):
        with self.c:
            return self.c.execute(sql, a).lastrowid

    # ---------- đàn heo ----------
    def seed(self):
        """Xóa đàn hiện tại, tạo 4 heo mẫu chia đều hai khu. Nhật ký cám và môi trường vẫn giữ."""
        d, t = now()
        with self.c:
            for table in ("treatments", "weights", "pigs"):
                self.c.execute("DELETE FROM " + table)
            self.c.execute("DELETE FROM sqlite_sequence WHERE name='pigs'")
            for pen, ws, done in SEED:
                pid = self.c.execute("INSERT INTO pigs(pen, created) VALUES(?,?)", (pen, d)).lastrowid
                self.c.executemany("INSERT INTO weights(pig_id, age, kg, day, time) VALUES(?,?,?,?,?)", [(pid, a, kg, d, t) for a, kg in ws])
                self.c.executemany("INSERT INTO treatments(pig_id, code, note, day, time) VALUES(?,?,'heo mẫu',?,?)", [(pid, c, d, t) for c in done])
        self.fresh = False

    def backup(self, name):
        dst = sqlite3.connect(self.path.with_name(name))
        with dst:
            self.c.backup(dst)
        dst.close()

    def add_pig(self, pen, est):
        return self.x("INSERT INTO pigs(pen, est, created) VALUES(?,?,?)", pen, int(est), now()[0])

    def add_weight(self, pid, age, kg, pen, pred=None):
        d, t = now()
        with self.c:  # cân lại trong cùng ngày tuổi: lấy số mới nhất
            self.c.execute("DELETE FROM weights WHERE pig_id=? AND age=?", (pid, age))
            self.c.execute("INSERT INTO weights(pig_id, age, kg, day, time, pred) VALUES(?,?,?,?,?,?)", (pid, age, kg, d, t, pred))
            self.c.execute("UPDATE pigs SET pen=? WHERE id=?", (pen, pid))

    def herd(self, day=None, pid=None):
        """Đàn còn nuôi tính tới hết ngày `day`, kèm các lần cân và đợt bổ sung của từng con."""
        day = day or now()[0]
        one, a = (" AND id=?", (day, day, pid)) if pid is not None else ("", (day, day))
        pigs = {p["id"]: dict(p, w=[], tr=[]) for p in self.q("SELECT * FROM pigs WHERE created<=? AND (sold IS NULL OR sold>?)" + one, *a)}
        one, a = (" AND pig_id=?", (day, pid)) if pid is not None else ("", (day,))
        for w in self.q("SELECT * FROM weights WHERE day<=?" + one + " ORDER BY age", *a):
            if w["pig_id"] in pigs:
                pigs[w["pig_id"]]["w"].append(w)
        one = " AND (pig_id=? OR pig_id IS NULL)" if pid is not None else ""
        for t in self.q("SELECT * FROM treatments WHERE day<=?" + one + " ORDER BY id", *a):
            for p in pigs.values() if t["pig_id"] is None else [pigs[t["pig_id"]]] if t["pig_id"] in pigs else []:
                if p["created"] <= t["day"]:
                    p["tr"].append(t)
        return [p for p in pigs.values() if p["w"]]

    def treat(self, pid, code, note=""):
        d, t = now()
        return self.x("INSERT INTO treatments(pig_id, code, note, day, time) VALUES(?,?,?,?,?)", pid, code, note, d, t)

    # ---------- nhật ký ----------
    def event(self, kind, text):
        self.x("INSERT INTO events(day, time, kind, text) VALUES(?,?,?,?)", *now(), kind, text)

    def fed(self, pen, kg, pigs, src, kind="cho_an"):
        self.x("INSERT INTO feed(day, time, pen, kind, kg, pigs, src) VALUES(?,?,?,?,?,?,?)", *now(), pen, kind, round(kg, 2), pigs, src)

    def add_env(self, day, tm, r):
        k = ("temp", "hum", "rain_ao", "ldr", "rain", "fan", "light", "roof")
        self.x("INSERT OR REPLACE INTO env(day, time, %s) VALUES(?,?%s)" % (", ".join(k), ",?" * len(k)), day, tm, *(r.get(i) for i in k))
