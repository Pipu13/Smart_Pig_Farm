"""Bộ não trên Pi: dự báo tăng trọng, phân loại, khẩu phần, hiệu quả chuyển đổi, bất thường, gợi ý thuốc và vaccine.

Tăng trọng dự đoán = w x (số đo thật) + (1 - w) x (model), w = số ngày theo dõi / (số ngày theo dõi + mix_days).
Heo mới w = 0 nên dựa hoàn toàn vào model; càng cân nhiều càng dựa vào số thật.
"""
import math
import subprocess
import sys
import warnings
from bisect import bisect_right
from datetime import date, timedelta
from pathlib import Path

HERE = Path(__file__).resolve().parent
PEN = {"s2": "nuôi lớn", "s3": "xuất bán"}
# NRC (2012), bảng heo thịt ăn tự do, giá trị giữa mỗi khoảng cân nặng: kg tăng/ngày, kg cám/ngày, kcal ME/kg cám
NRC = {"kg": [6, 9, 18, 37.5, 62.5, 87.5, 117.5], "gain": [0.210, 0.335, 0.585, 0.758, 0.900, 0.917, 0.867],
       "feed": [0.280, 0.493, 0.953, 1.582, 2.229, 2.636, 2.933], "me": [3400, 3400, 3350, 3300, 3300, 3300, 3300]}
# mã, tên, tuổi từ, tới (ngày), bắt buộc, tùy địa phương, lý do
VAC = (("myc", "Suyễn heo (Mycoplasma)", 12, 14, 0, 0, "ho kéo dài làm heo chậm lớn, cần tiêm từ lúc theo mẹ"),
       ("pcv", "Còi cọc PCV2", 14, 21, 0, 0, "virus gây còi cọc sau cai sữa"),
       ("prrs1", "Tai xanh PRRS, mũi 1", 15, 17, 0, 0, "bệnh hô hấp, kháng thể mẹ truyền đang giảm"),
       ("salm", "Phó thương hàn, 2 mũi cách 7 ngày", 20, 27, 0, 0, "phòng tiêu chảy do Salmonella quanh cai sữa"),
       ("csf", "Dịch tả heo cổ điển", 30, 45, 1, 0, "bệnh thuộc danh mục bắt buộc tiêm phòng"),
       ("prrs2", "Tai xanh PRRS, mũi 2", 43, 45, 0, 0, "nhắc lại sau mũi 1 khoảng 28 ngày"),
       ("fmd", "Lở mồm long móng", 45, 50, 1, 0, "bệnh thuộc danh mục bắt buộc tiêm phòng"),
       ("past", "Tụ huyết trùng", 55, 60, 1, 0, "bệnh thuộc danh mục bắt buộc tiêm phòng"),
       ("asf", "Dịch tả heo châu Phi", 28, 70, 0, 1, "chỉ tiêm theo hướng dẫn của thú y địa phương"),
       ("worm1", "Tẩy giun lần 1", 56, 84, 0, 0, "giun làm giảm hấp thu cám"),
       ("worm2", "Tẩy giun lần 2", 112, 140, 0, 0, "nhắc lại ở giai đoạn vỗ béo"))
CODES = dict({v[0]: v[1] for v in VAC}, dien_giai="Điện giải", vitamin="Vitamin", thu_y="Thuốc theo đơn thú y", khac="Bổ sung khác")


def nrc(kg, col):
    x, y = NRC["kg"], NRC[col]
    if kg <= x[0]:
        return y[0]
    if kg >= x[-1]:
        return y[-1]
    i = bisect_right(x, kg)
    return y[i - 1] + (y[i] - y[i - 1]) * (kg - x[i - 1]) / (x[i] - x[i - 1])


def mean_gain(a, b):
    """Tăng trọng NRC trung bình khi heo đi từ a kg tới b kg."""
    return sum(nrc(a + (b - a) * i / 4, "gain") for i in range(5)) / 5


REF = [7.5]  # cân nặng tham chiếu từng ngày tuổi, bắt đầu 7,5 kg lúc 28 ngày
for _ in range(28, 400):
    REF.append(REF[-1] + nrc(REF[-1], "gain"))


def ref_kg(age):
    return REF[min(max(int(age) - 28, 0), len(REF) - 1)]


def guess_age(kg):
    return 28 + min(bisect_right(REF, kg), len(REF) - 1)


def feed_kg(kg, g):
    """Cám/ngày: phần duy trì 197 kcal ME x kg^0,60 giữ nguyên, phần tăng trọng tỉ lệ với mức tăng muốn đạt."""
    full = nrc(kg, "feed")
    keep = min(full * 0.6, 197 * kg ** 0.6 / nrc(kg, "me"))
    return keep + (full - keep) * min(1.2, max(0.6, g / nrc(kg, "gain")))


def thi(t, h):
    """Chỉ số nóng ẩm (độ F)."""
    if t is None or h is None:
        return None
    return (1.8 * t + 32) - (0.55 - 0.0055 * h) * (1.8 * t - 26)


def heat(v):
    """Mức stress nhiệt của heo thịt: 0 bình thường, 1 cảnh báo, 2 nguy hiểm, 3 khẩn cấp."""
    return 0 if v is None or v < 74 else 1 if v < 79 else 2 if v < 84 else 3


HEAT = ("bình thường", "cảnh báo", "nguy hiểm", "khẩn cấp")
vn = lambda v, d=1: ("%.*f" % (d, v)).replace(".", ",")
dm = lambda s: "%s/%s" % (s[8:10], s[5:7])


class Brain:
    def __init__(self, auto_train=True):
        self.m = self.load()
        if not self.m and auto_train:
            print("model.joblib chưa có hoặc khác phiên bản sklearn, đang train lại...", flush=True)
            r = subprocess.run([sys.executable, str(HERE / "train.py")], cwd=HERE, capture_output=True, text=True)
            self.m = self.load() if r.returncode == 0 else None
            if not self.m:
                print("Không train được, tạm dùng bảng NRC 2012 và mốc số ký:\n" + r.stderr[-400:], flush=True)

    @staticmethod
    def load():
        try:
            import joblib
            from sklearn.exceptions import InconsistentVersionWarning
            with warnings.catch_warnings():  # model lưu bằng sklearn khác phiên bản thì coi như chưa có
                warnings.simplefilter("error", InconsistentVersionWarning)
                m = joblib.load(HERE / "model.joblib")
            return m if "growth" in m and "mix_days" in m else None
        except Exception:
            return None

    # ---------- dự báo ----------
    def known(self, kg, age):
        """Model đã học vùng số ký và tuổi này chưa."""
        return bool(self.m) and self.m["lo"][1] <= age <= self.m["hi"][1] and kg <= self.m["hi"][0] and 0.5 <= kg / ref_kg(age) <= 1.6

    def model_gain(self, pts):
        """Tăng trọng từ model cho nhiều cặp (kg, tuổi) một lúc; ngoài vùng đã học thì lấy NRC."""
        ok = [self.known(*p) for p in pts]
        ask = [list(map(float, p)) for p, o in zip(pts, ok) if o]
        got = iter(self.m["growth"].predict(ask) if ask else [])
        return [min(1.4, max(0.05, float(next(got)))) if o else nrc(p[0], "gain") for p, o in zip(pts, ok)]

    def blend(self, ws):
        """(tỉ lệ so với NRC theo số đo, trọng số của số đo), tính trên các lần cân trong 35 ngày gần nhất."""
        b = ws[-1]
        win = [w for w in ws[:-1] if 5 <= b["age"] - w["age"] <= 35] or [w for w in ws[-2:-1] if b["age"] - w["age"] > 35]
        if not win:
            return None, 0.0
        a, days = win[0], b["age"] - win[0]["age"]
        return max(0.0, (b["kg"] - a["kg"]) / days / mean_gain(a["kg"], b["kg"])), min(days, 35) / (min(days, 35) + (self.m or {}).get("mix_days", 14))

    def gains(self, herd):
        """Tăng trọng dự đoán cho cả đàn (một lần gọi model)."""
        base = self.model_gain([(p["w"][-1]["kg"], p["w"][-1]["age"]) for p in herd])
        out = []
        for p, g in zip(herd, base):
            r, w = self.blend(p["w"])
            out.append(g if r is None else max(0.05, w * r * nrc(p["w"][-1]["kg"], "gain") + (1 - w) * g))
        return out

    def path(self, ws, g0, weeks):
        """Cân nặng từng tuần tới. Tỉ lệ so với NRC của số đo được giữ nguyên trong phần trộn."""
        r, w = self.blend(ws)
        kg, age, g, out = ws[-1]["kg"], ws[-1]["age"], g0, []
        for i in range(1, weeks + 1):
            kg += 7 * g
            out.append((age + 7 * i, kg, g))
            m = self.model_gain([(kg, age + 7 * i)])[0]
            g = m if r is None else max(0.05, w * r * nrc(kg, "gain") + (1 - w) * m)
        return out

    def classify(self, kg, age, adg, cfg):
        """Chọn khu cho heo. Trả về (cổng, giải thích)."""
        goal = cfg["kgOut"]
        if cfg["sortAI"] and kg >= goal:
            return "s3", "đã đạt mục tiêu %s kg" % vn(goal, 0)
        if cfg["sortAI"] and self.known(kg, age):
            x = [goal - kg, age] + ([] if adg is None else [adg])
            p = float(self.m["sell_new" if adg is None else "sell_old"].predict_proba([x])[0][1])
            return ("s3" if p >= 0.5 else "s2"), "model: khả năng đạt %s kg trong 14 ngày tới là %d%%" % (vn(goal, 0), round(p * 100))
        return ("s3" if kg >= cfg["kgSell"] else "s2"), "theo mốc %s kg%s" % (vn(cfg["kgSell"], 0), " vì số liệu ngoài vùng model đã học" if cfg["sortAI"] else "")

    # ---------- hồ sơ từng con ----------
    @staticmethod
    def adg(ws):
        return None if len(ws) < 2 else (ws[-1]["kg"] - ws[-2]["kg"]) / (ws[-1]["age"] - ws[-2]["age"])

    def status(self, p):
        """[nhãn, mức 0..2, giải thích]"""
        ws = p["w"]
        b, adg = ws[-1], self.adg(ws)
        if adg is None:
            if not 0.5 <= b["kg"] / ref_kg(b["age"]) <= 1.6:
                return ["Số liệu lạ", 1, "%s kg không khớp với %d ngày tuổi, hãy kiểm tra số đã nhập." % (vn(b["kg"]), b["age"])]
            if not p["est"] and b["kg"] / ref_kg(b["age"]) < 0.8:
                return ["Nhẹ so với tuổi", 1, "Mức tham chiếu NRC ở %d ngày tuổi là %s kg." % (b["age"], vn(ref_kg(b["age"])))]
            return ["Mới nhập", 0, "Mới cân một lần, tăng trọng hoàn toàn do model dự đoán."]
        a = ws[-2]
        gap, r = b["age"] - a["age"], adg / mean_gain(a["kg"], b["kg"])
        if gap < 5:
            return ["Cân quá gần nhau", 0, "Hai lần cân nên cách ít nhất 7 ngày để sai số cân không át mất tăng trọng thật."]
        if adg < 0:
            return ["Sụt cân", 2, "Giảm %s kg trong %d ngày." % (vn(-adg * gap), gap)]
        if adg > 1.5:
            return ["Số cân bất thường", 1, "Tăng %s kg/ngày là quá nhanh, có thể cân sai hoặc nhầm số heo." % vn(adg, 2)]
        if r < 0.75:
            return ["Chậm lớn", 1, "Tăng %s kg/ngày, chỉ bằng %d%% mức tham chiếu NRC." % (vn(adg, 2), round(r * 100))]
        if a["pred"] and gap >= 7 and adg - a["pred"] < -0.2:
            return ["Thấp hơn dự báo", 1, "Dự báo %s kg/ngày nhưng chỉ tăng %s." % (vn(a["pred"], 2), vn(adg, 2))]
        return ["Lớn nhanh" if r > 1.15 else "Bình thường", 0, "Tăng %s kg/ngày, bằng %d%% mức tham chiếu NRC." % (vn(adg, 2), round(r * 100))]

    def today(self, p, g, day):
        last = p["w"][-1]
        n = max(0, (date.fromisoformat(day) - date.fromisoformat(last["day"])).days)
        return last["age"] + n, last["kg"] + g * min(n, 60)

    @staticmethod
    def to_goal(weeks, kg, goal, scale):
        """(số ngày, kg cám) để đạt mục tiêu khi heo tăng bằng scale lần dự đoán; None nếu quá 210 ngày."""
        eaten, d = 0.0, 0
        while kg < goal:
            if d >= 210:
                return None, eaten
            s = weeks[min(d // 7, 29)][2] * scale
            eaten += feed_kg(kg, s)
            kg, d = kg + s, d + 1
        return d, eaten

    def plan(self, p, g, kg, day, cfg):
        """Khẩu phần một ngày: mức tăng muốn đạt theo ngày bán, giới hạn trong khả năng của con heo."""
        goal, want, note = cfg["kgOut"], g, ""
        if kg >= goal:
            note = "Đã đạt mục tiêu %s kg, nên bán sớm vì nuôi thêm tốn cám hơn cho mỗi kg tăng." % vn(goal, 0)
        elif p["due"]:
            left = (date.fromisoformat(p["due"]) - date.fromisoformat(day)).days
            weeks = self.path(p["w"], g, 30)
            # mức tăng thấp nhất trong khoảng 80–110% dự đoán mà vẫn kịp ngày bán
            fit = [k / 100 for k in range(80, 111) if (self.to_goal(weeks, kg, goal, k / 100)[0] or 999) <= left]
            want = g * (fit[0] if fit else 1.1)
        kg_feed = feed_kg(kg, want)
        return {"kg": round(kg_feed, 2), "want": want, "fcr": round(kg_feed / want, 2), "note": note}

    def light(self, herd, day, cfg):
        """Bản gọn cho danh sách và cảnh 3D, kèm tổng cám từng khu."""
        out, total = [], {k: {"kg": 0.0, "n": 0} for k in PEN}
        for p, g in zip(herd, self.gains(herd)):
            age, kg = self.today(p, g, day)
            f, last, adg = self.plan(p, g, kg, day, cfg), p["w"][-1], self.adg(p["w"])
            total[p["pen"]]["kg"] += f["kg"]
            total[p["pen"]]["n"] += 1
            out.append({"id": p["id"], "k": p["pen"], "n": last["id"], "kg": last["kg"], "a": last["age"], "age": age, "now": round(kg, 1),
                        "adg": None if adg is None else round(adg, 3), "g": round(g, 3), "feed": f["kg"], "fcr": f["fcr"], "status": self.status(p)[:2]})
        return out, total

    def vaccines(self, p, age):
        done = {}
        for t in p["tr"]:
            done[t["code"]] = t
        out = []
        for c, name, a, b, req, opt, why in VAC:
            s = "xong" if c in done else "chua_toi" if age < a else "toi_lich" if age <= b else "thieu"
            out.append({"c": c, "name": name, "from": a, "to": b, "req": req, "opt": opt, "why": why, "s": s, "day": done[c]["day"] if c in done else None})
        return out

    def advice(self, p, age, env, cfg, vacs, st, day):
        """Danh sách {lv, t: việc cần làm, why: vì sao}. Không kê thuốc điều trị và không ghi liều."""
        out, sick, h = [], st[0] == "Sụt cân", heat(env.get("thi"))
        if sick:
            out.append({"lv": 2, "t": "Tách riêng và gọi bác sĩ thú y ngay hôm nay", "why": "sụt cân là dấu hiệu bệnh; xem thêm sốt, ho, tiêu chảy, bỏ ăn"})
        elif st[0] in ("Chậm lớn", "Nhẹ so với tuổi", "Thấp hơn dự báo"):
            out.append({"lv": 1, "t": "Kiểm tra máng ăn, vòi nước, mật độ, ho và tiêu chảy", "why": "tăng cám khi heo có bệnh không giải quyết được; nhờ thú y khám nếu lần cân sau vẫn chậm"})
        if h >= 2:
            given = any(t["code"] == "dien_giai" and t["day"] == day for t in p["tr"])
            out.append({"lv": 0 if given else 1, "t": "Đã bổ sung điện giải hôm nay, tiếp tục cho uống nước mát" if given else "Nước mát liên tục, có thể thêm điện giải theo nhãn",
                        "why": "THI %s, mức %s: heo thở nhanh, uống nhiều và mất điện giải" % (vn(env["thi"], 0), HEAT[h])})
        if h >= 1:
            out.append({"lv": 0, "t": "Dồn phần lớn cám vào sáng sớm và chiều mát", "why": "heo ăn ít đi khi nóng, bữa mát giúp giữ lượng ăn"})
        due = [v for v in vacs if v["s"] == "toi_lich" and not v["opt"]]
        miss = [v for v in vacs if v["s"] == "thieu" and v["req"]]
        for v in due + miss:
            out.append({"lv": 1, "t": ("Tới lịch: " if v["s"] == "toi_lich" else "Hỏi thú y về tiêm bù: ") + v["name"],
                        "why": "%s; tuổi tham khảo %d–%d ngày, heo đang %d ngày" % (v["why"], v["from"], v["to"], age)})
        if (due or miss) and (sick or h >= 3):
            out.append({"lv": 1, "t": "Khoan tiêm vaccine lúc này", "why": "chỉ tiêm khi heo khỏe và không bị sốc nhiệt"})
        if p["pen"] == "s3":
            out.append({"lv": 0, "t": "Hỏi thú y trước khi dùng thuốc hay vaccine", "why": "heo sắp bán phải đủ thời gian ngưng thuốc ghi trên nhãn trước khi giết mổ"})
        return out

    def profile(self, p, day, env, cfg):
        """Hồ sơ đầy đủ khi bấm vào một con."""
        ws, g = p["w"], self.gains([p])[0]
        age, kg = self.today(p, g, day)
        st, f, last, goal = self.status(p), self.plan(p, g, kg, day, cfg), ws[-1], cfg["kgOut"]
        weeks = self.path(ws, g, 30)
        ok, days, eaten = self.known(last["kg"], last["age"]), None, 0.0
        if kg < goal:
            days, eaten = self.to_goal(weeks, kg, goal, f["want"] / g)
        if kg < goal and p["due"]:
            left = (date.fromisoformat(p["due"]) - date.fromisoformat(day)).days
            if left <= 0:
                f["note"] = "Đã qua ngày muốn bán %s." % dm(p["due"])
            elif days is None or days > left:
                f["note"] = "Không kịp ngày muốn bán %s dù đã đặt khẩu phần cao nhất hợp lý, nên lùi ngày bán." % dm(p["due"])
            elif days < left - 3:
                f["note"] = "Dư thời gian so với ngày muốn bán %s, khẩu phần đã ở mức thấp nhất hợp lý." % dm(p["due"])
            else:
                f["note"] = "Khẩu phần đã chỉnh để kịp ngày muốn bán %s." % dm(p["due"])
        n = len(cfg["feeds"]) or 1
        vacs = self.vaccines(p, age)
        adg, mix = self.adg(ws), self.blend(ws)[1]
        a0, a1 = max(28, ws[0]["age"] - 7), last["age"] + 37
        return {"type": "pig", "id": p["id"], "k": p["pen"], "est": bool(p["est"]) and len(ws) < 2, "age": age, "kg": last["kg"], "now": round(kg, 1),
                "when": "%s/%s %s" % (dm(last["day"]), last["day"][:4], last["time"]), "adg": adg, "g": g, "mix": round(mix * 100), "ok": ok, "status": st,
                "gate": self.classify(kg, age, adg, cfg)[1], "due": p["due"], "goal": goal,
                "feed": dict(f, meal=round(f["kg"] / n, 2), meals=n, water=[round(f["kg"] * 2, 1), round(f["kg"] * 3, 1)], days=days,
                             date=(date.fromisoformat(day) + timedelta(days)).isoformat() if days else None,
                             total=round(eaten) if days else None, fcrGoal=round(eaten / (goal - kg), 2) if days else None),
                "w": [[w["age"], w["kg"]] for w in ws], "fc": [[a, round(k, 1)] for a, k, _ in weeks[:5]] if ok else [],
                "ref": [[a, round(ref_kg(a), 1)] for a in range(a0, a1 + 1, 3)], "vac": vacs, "advice": self.advice(p, age, env, cfg, vacs, st, day),
                "log": [{"day": t["day"], "time": t["time"], "name": CODES.get(t["code"], t["code"]), "note": t["note"], "all": t["pig_id"] is None} for t in p["tr"][::-1][:12]]}

    def preview(self, kg, age, p, cfg):
        """Dự đoán khi người dùng còn đang gõ số ký và tuổi."""
        est = age is None and p is None
        age = guess_age(kg) if est else age
        ws = ([w for w in p["w"] if w["age"] < age] if p else []) + [{"age": age, "kg": kg}]
        g = self.gains([{"w": ws}])[0]
        k, why = self.classify(kg, age, self.adg(ws), cfg)
        f = feed_kg(kg, g)
        return {"type": "preview", "est": est, "age": age, "adg": self.adg(ws), "g": g, "mix": round(self.blend(ws)[1] * 100), "ok": self.known(kg, age),
                "k": k, "why": why, "feed": f, "fcr": f / g}
