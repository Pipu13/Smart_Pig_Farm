#!/usr/bin/env python3
"""Thử model trong terminal, không cần board hay server."""
import analytics as A
from db import HERE
from server import load_cfg

brain, cfg = A.Brain(), load_cfg(HERE / "config.json")[0]
if brain.m:
    m = brain.m
    print("Sai số tăng trọng %.3f kg/ngày, F1 phân loại %.3f, đã học %d lần cân thật." % (m["mae"]["tron"], m["sell_new_f1"], m["real"]))
print("Gõ số ký và tuổi: 85 150. Thêm lần cân trước (kg, tuổi) để thấy phần trộn: 85 150 72 136. Gõ q để thoát.\n")
while True:
    try:
        t = input("Heo: ").strip().lower().replace(",", ".")
    except (EOFError, KeyboardInterrupt):
        break
    if t == "q":
        break
    try:
        v = [float(x) for x in t.split()]
        if len(v) not in (1, 2, 4) or not 1 <= v[0] <= 500 or len(v) == 4 and v[3] >= v[1]:
            raise ValueError
    except ValueError:
        print("  Chưa đúng. Ví dụ: 85 150")
        continue
    old = {"w": [{"kg": v[2], "age": int(v[3])}]} if len(v) == 4 else None
    r = brain.preview(v[0], int(v[1]) if len(v) > 1 else None, old, cfg)
    print("  %s ngày tuổi%s, tăng %.2f kg/ngày (%d%% từ số đo), cám %.2f kg/ngày, FCR %.2f" % (r["age"], " (ước tính)" if r["est"] else "", r["g"], r["mix"], r["feed"], r["fcr"]))
    print("  -> khu %s, servo %s (%s)" % (A.PEN[r["k"]].upper(), r["k"][1], r["why"]))
