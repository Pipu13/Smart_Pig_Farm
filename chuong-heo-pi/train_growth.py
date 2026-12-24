#!/usr/bin/env python3
"""Train model dự đoán tốc độ tăng trọng của heo, lưu ra growth_model.json.

Cần: sudo apt install python3-sklearn     Chạy: python3 train_growth.py

DỮ LIỆU MÔ PHỎNG: mỗi con heo lớn quanh đường tăng trọng NRC 2012, cộng khác biệt giữa các con,
một nhóm chậm lớn, dao động theo tuần và sai số cân. Có số cân thật thì thay hàm simulate().
Hai mạng nơ-ron nhỏ (8 nơ-ron ẩn, tanh), đầu ra là tăng trọng trung bình 14 ngày tới (kg/ngày):
  new   : heo mới nhập, chỉ biết số ký và tuổi
  known : heo đã cân ít nhất 2 lần, biết thêm tăng trọng vừa đo
"""
import json
from pathlib import Path

import numpy as np
from sklearn.neural_network import MLPRegressor

# NRC (2012) Nutrient Requirements of Swine, bảng heo thịt ăn tự do, giá trị giữa mỗi khoảng cân nặng
NRC = {"kg": [6, 9, 18, 37.5, 62.5, 87.5, 117.5],
       "gain": [0.210, 0.335, 0.585, 0.758, 0.900, 0.917, 0.867],   # kg/ngày
       "feed": [0.280, 0.493, 0.953, 1.582, 2.229, 2.636, 2.933],   # kg cám/ngày, gồm hao hụt
       "me": [3400, 3400, 3350, 3300, 3300, 3300, 3300]}            # kcal/kg cám


def simulate(n, seed):
    r = np.random.default_rng(seed)
    m = np.clip(r.normal(0.97, 0.10, n), 0.6, 1.3) * np.where(r.random(n) < 0.12, r.uniform(0.55, 0.85, n), 1)
    w, drift = np.clip(r.normal(7.5, 1.1, n), 4.5, 11), np.zeros(n)
    W = [w]
    for _ in range(28, 215):
        drift = 0.9 * drift + r.normal(0, 0.05, n)
        w = w + np.interp(w, NRC["kg"], NRC["gain"]) * np.clip(m + drift, 0, 1.6)
        W.append(w)
    W = np.array(W)  # [ngày tuổi - 28][con]
    rows = []
    for i in range(n):
        for age in r.integers(42, 198, 8):
            gap, d = int(r.integers(7, 22)), int(age) - 28
            gap = min(gap, d)
            if W[d, i] > 130:
                continue
            kg, before = W[d, i] + r.normal(0, 0.5), W[d - gap, i] + r.normal(0, 0.5)
            rows.append((kg, age, (kg - before) / gap, (W[d + 14, i] - W[d, i]) / 14))
    return np.array(rows)


def fit(x, y):
    mu, sd = x.mean(0), x.std(0)
    ym, ys = y.mean(), y.std()
    net = MLPRegressor(hidden_layer_sizes=(8,), activation="tanh", alpha=1e-3, max_iter=400, early_stopping=True, random_state=1)
    net.fit((x - mu) / sd, (y - ym) / ys)
    f = lambda a: np.round(a, 6).tolist()
    return {"mu": f(mu), "sd": f(sd), "lo": f(x.min(0)), "hi": f(x.max(0)), "w1": f(net.coefs_[0].T), "b1": f(net.intercepts_[0]),
            "w2": f(net.coefs_[1][:, 0]), "b2": round(float(net.intercepts_[1][0]), 6), "ym": round(ym, 6), "ys": round(ys, 6)}


def run(n, x):
    z = (np.clip(x, n["lo"], n["hi"]) - n["mu"]) / np.array(n["sd"])
    return np.tanh(z @ np.array(n["w1"]).T + n["b1"]) @ np.array(n["w2"]) * n["ys"] + n["b2"] * n["ys"] + n["ym"]


if __name__ == "__main__":
    tr, te = simulate(3000, 1), simulate(800, 2)  # heo trong tập test không có trong tập train
    out = {"nrc": NRC, "nets": {}, "mae": {}}
    err = lambda p: float(np.abs(p - te[:, 3]).mean())
    print("Sai số trung bình trên %d lần cân của heo chưa từng thấy (kg/ngày):" % len(te))
    print("  chỉ tra bảng NRC             %.3f" % err(np.interp(te[:, 0], NRC["kg"], NRC["gain"])))
    print("  lấy luôn tăng trọng vừa đo   %.3f" % err(te[:, 2]))
    for name, cols in (("new", [0, 1]), ("known", [0, 1, 2])):
        out["nets"][name] = fit(tr[:, cols], tr[:, 3])
        out["mae"][name] = round(err(run(out["nets"][name], te[:, cols])), 3)
        print("  model %-5s                  %.3f" % (name, out["mae"][name]))
    Path(__file__).with_name("growth_model.json").write_text(json.dumps(out))
    print("Đã lưu growth_model.json")
