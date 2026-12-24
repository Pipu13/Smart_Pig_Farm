"""Dự đoán tăng trưởng của heo từ growth_model.json. Chỉ dùng thư viện có sẵn của Python."""
import json
import math
from bisect import bisect_right
from pathlib import Path

MODEL = json.loads(Path(__file__).with_name("growth_model.json").read_text("utf8"))
NRC = MODEL["nrc"]


def nrc(kg, col):
    """Nội suy bảng NRC 2012 theo số ký: gain (kg/ngày), feed (kg cám/ngày), me (kcal/kg)."""
    x, y = NRC["kg"], NRC[col]
    if kg <= x[0]:
        return y[0]
    if kg >= x[-1]:
        return y[-1]
    i = bisect_right(x, kg)
    return y[i - 1] + (y[i] - y[i - 1]) * (kg - x[i - 1]) / (x[i] - x[i - 1])


def net(kg, age, adg=None):
    n = MODEL["nets"]["new" if adg is None else "known"]
    v = [kg, age] if adg is None else [kg, age, adg]
    z = [(min(h, max(lo, a)) - m) / s for a, lo, h, m, s in zip(v, n["lo"], n["hi"], n["mu"], n["sd"])]
    h = [math.tanh(sum(w * a for w, a in zip(row, z)) + b) for row, b in zip(n["w1"], n["b1"])]
    y = (sum(w * a for w, a in zip(n["w2"], h)) + n["b2"]) * n["ys"] + n["ym"]
    return min(1.4, max(0.05, y))


def ref_kg(age):
    """Cân nặng tham chiếu theo tuổi: cộng dồn tăng trọng NRC từ 7,5 kg lúc 28 ngày."""
    w = 7.5
    for _ in range(28, min(400, int(age))):
        w += nrc(w, "gain")
    return w


def guess_age(kg):
    w, a = 7.5, 28
    while w < kg and a < 400:
        w += nrc(w, "gain")
        a += 1
    return a


def measured(ws):
    """Tăng trọng đo được giữa hai lần cân gần nhất, None nếu mới cân một lần."""
    if len(ws) < 2:
        return None
    a, b = ws[-2], ws[-1]
    return (b["kg"] - a["kg"]) / (b["a"] - a["a"])


def predict(ws):
    """ws: các lần cân [{a: tuổi, kg}]. Trả về tăng trọng đo được, dự đoán và cân nặng 5 tuần tới."""
    kg, age, adg = ws[-1]["kg"], ws[-1]["a"], measured(ws)
    n = MODEL["nets"]["new"]
    ok = n["lo"][1] <= age <= n["hi"][1] and kg <= n["hi"][0] and 0.5 <= kg / ref_kg(age) <= 1.6
    if not ok:  # ngoài vùng model đã học: lấy số tham chiếu NRC, không đoán bừa
        return {"adg": None if adg is None else round(adg, 3), "g": round(nrc(kg, "gain"), 3), "fc": [], "ok": False}
    g = net(kg, age, adg)
    path, w, s = [], kg, g
    for i in range(5):
        w += 7 * s
        path.append(round(w, 1))
        s = net(w, age + 7 * (i + 1), None if adg is None else s)
    return {"adg": None if adg is None else round(adg, 3), "g": round(g, 3), "fc": path, "ok": True}
