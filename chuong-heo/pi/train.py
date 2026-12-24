#!/usr/bin/env python3
"""Huấn luyện model.joblib.  Cần: sudo apt install python3-sklearn python3-pandas

  python3 train.py                  train từ CSV, cộng các lần cân thật trong barn.db nếu có
  python3 train.py --tao-du-lieu    tạo lại heo_so_ky_mo_phong.csv

  growth    mạng nơ-ron 8 nơ-ron ẩn: số ký, tuổi -> tăng trọng 14 ngày tới (dùng khi heo mới nhập)
  mix_days  số ngày theo dõi để số đo thật nặng ngang model khi trộn
  sell_new, sell_old   phân loại: 14 ngày tới có đạt mục tiêu xuất bán không
  fan, light           học từ chuong_heo_training_mo_phong.csv, chỉ để thử trong thu_model.py

HAI FILE CSV LÀ DỮ LIỆU MÔ PHỎNG: heo lớn quanh đường tăng trọng NRC 2012, cộng khác biệt giữa các con,
12% chậm lớn, dao động theo tuần và sai số cân.
"""
import sys
from datetime import date
from pathlib import Path

import joblib
import numpy as np
import pandas as pd
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import f1_score
from sklearn.neural_network import MLPRegressor
from sklearn.pipeline import make_pipeline
from sklearn.preprocessing import StandardScaler
from sklearn.tree import DecisionTreeClassifier

import analytics as A

HERE = Path(__file__).resolve().parent
PIG_CSV, ENV_CSV = HERE / "heo_so_ky_mo_phong.csv", HERE / "chuong_heo_training_mo_phong.csv"


def make_csv(n=1500, seed=7):
    r = np.random.default_rng(seed)
    m = np.clip(r.normal(0.97, 0.10, n), 0.6, 1.3) * np.where(r.random(n) < 0.12, r.uniform(0.55, 0.85, n), 1)
    w, drift = np.clip(r.normal(7.5, 1.1, n), 4.5, 11), np.zeros(n)
    W = [w]
    for _ in range(28, 215):
        drift = 0.9 * drift + r.normal(0, 0.05, n)
        w = w + np.interp(w, A.NRC["kg"], A.NRC["gain"]) * np.clip(m + drift, 0, 1.6)
        W.append(w)
    W, rows, order = np.array(W), [], r.permutation(n)
    for i in range(n):
        split = "train" if order[i] < 0.7 * n else "val" if order[i] < 0.85 * n else "test"
        for age in np.sort(r.integers(42, 198, 8)):
            d = int(age) - 28
            gap = min(int(r.integers(7, 36)), d)
            if W[d, i] > 130:
                continue
            kg, old = round(W[d, i] + r.normal(0, 0.5), 1), round(W[d - gap, i] + r.normal(0, 0.5), 1)
            nxt = (W[d + 14, i] - W[d, i]) / 14
            rows.append((i + 1, age, kg, gap, old, round((kg - old) / gap, 3), round(nxt, 3), int(W[d + 14, i] >= 100), split))
    pd.DataFrame(rows, columns=["heo_id", "tuoi_ngay", "so_ky", "so_ngay_giua", "so_ky_truoc", "tang_kg_ngay",
                                "tang_14_ngay_toi", "xuat_ban", "split"]).to_csv(PIG_CSV, index=False)


def real_rows():
    """Ba lần cân liên tiếp của heo thật. Chỉ nhận khi số ngày trên lịch khớp số ngày tuổi, nên số demo bị loại."""
    path = HERE / "barn.db"
    if not path.exists():
        return pd.DataFrame()
    from db import DB
    by, rows = {}, []
    for w in DB(path).q("SELECT * FROM weights ORDER BY pig_id, age"):
        by.setdefault(w["pig_id"], []).append(w)
    for ws in by.values():
        for a, b, c in zip(ws, ws[1:], ws[2:]):
            g1, g2 = b["age"] - a["age"], c["age"] - b["age"]
            cal = lambda x, y: (date.fromisoformat(y["day"]) - date.fromisoformat(x["day"])).days
            if g1 >= 5 and 7 <= g2 <= 28 and abs(cal(a, b) - g1) <= 1 and abs(cal(b, c) - g2) <= 1:
                rows.append({"tuoi_ngay": b["age"], "so_ky": b["kg"], "so_ngay_giua": g1, "so_ky_truoc": a["kg"],
                             "tang_kg_ngay": (b["kg"] - a["kg"]) / g1, "tang_14_ngay_toi": (c["kg"] - b["kg"]) / g2, "split": "train"})
    return pd.DataFrame(rows)


def main():
    if "--tao-du-lieu" in sys.argv or not PIG_CSV.exists():
        make_csv()
        print("Đã tạo", PIG_CSV.name)
    d = pd.read_csv(PIG_CSV)
    real = real_rows()
    if len(real):  # số thật quý hơn số mô phỏng nên lặp lại 20 lần
        d = pd.concat([d] + [real] * 20, ignore_index=True)
    print("%d dòng mô phỏng, %d dòng cân thật từ barn.db" % (len(d) - 20 * len(real), len(real)))
    tr, va, te = (d[d["split"] == s] for s in ("train", "val", "test"))
    out = {"real": len(real)}

    X, y = ["so_ky", "tuoi_ngay"], "tang_14_ngay_toi"
    g = make_pipeline(StandardScaler(), MLPRegressor(hidden_layer_sizes=(8,), activation="tanh", alpha=1e-3, max_iter=600, early_stopping=True, random_state=1))
    out["growth"] = g.fit(tr[X].to_numpy(float), tr[y])
    out["lo"], out["hi"] = tr[X].min().tolist(), tr[X].max().tolist()

    def mix(t, days):
        ref = np.array([A.nrc(k, "gain") for k in t["so_ky"]])
        rm = t["tang_kg_ngay"] / np.array([A.mean_gain(a, b) for a, b in zip(t["so_ky_truoc"], t["so_ky"])])
        w = t["so_ngay_giua"] / (t["so_ngay_giua"] + days)
        return w * rm * ref + (1 - w) * g.predict(t[X].to_numpy(float))

    mae = lambda t, p: float(np.abs(p - t[y]).mean())
    out["mix_days"] = min(range(2, 121, 2), key=lambda k: mae(va, mix(va, k)))
    ref = np.array([A.nrc(k, "gain") for k in te["so_ky"]])
    out["mae"] = {"nrc": mae(te, ref), "do": mae(te, te["tang_kg_ngay"]), "model": mae(te, g.predict(te[X].to_numpy(float))), "tron": mae(te, mix(te, out["mix_days"]))}
    print("\nTĂNG TRỌNG 14 ngày tới, sai số trung bình trên test (kg/ngày):")
    print("  tra bảng NRC %(nrc).3f | lấy luôn số đo %(do).3f | model %(model).3f | trộn model và số đo %(tron).3f" % out["mae"])
    print("  số đo nặng ngang model sau %d ngày theo dõi" % out["mix_days"])

    r = np.random.default_rng(3)

    def sell(t):
        goal = r.uniform(90, 125, len(t))  # học với nhiều mục tiêu để người dùng đổi được mục tiêu
        return np.c_[goal - t["so_ky"], t["tuoi_ngay"], t["tang_kg_ngay"]], (t["so_ky"] + 14 * t[y] >= goal).astype(int)

    (a, b), (c, e) = sell(tr), sell(te)
    print("\nPHÂN LOẠI xuất bán, F1 trên test:")
    for name, cols, label in (("sell_new", [0, 1], "heo mới"), ("sell_old", [0, 1, 2], "heo đã cân từ 2 lần")):
        out[name] = make_pipeline(StandardScaler(), LogisticRegression(max_iter=2000)).fit(a[:, cols], b)
        p = out[name].predict(c[:, cols])
        out[name + "_f1"] = float(f1_score(e, p))
        print("  %-20s %.3f" % (label, out[name + "_f1"]))

    if ENV_CSV.exists():
        v = pd.read_csv(ENV_CSV)
        t1, t2 = v[v["split"] == "train"], v[v["split"] == "test"]
        print("\nQUẠT và ĐÈN (học lại luật trong file mô phỏng):")
        for name, cols, lab in (("fan", ["temp", "hum", "fan"], "target_fan"), ("light", ["ldr", "hour", "light"], "target_light")):
            out[name] = DecisionTreeClassifier(max_depth=6, class_weight="balanced", random_state=0).fit(t1[cols].to_numpy(float), t1[lab])
            print("  %-6s F1 %.3f" % (name, f1_score(t2[lab], out[name].predict(t2[cols].to_numpy(float)))))
    joblib.dump(out, HERE / "model.joblib")
    print("\nĐã lưu model.joblib. Thử: python3 thu_model.py")


if __name__ == "__main__":
    main()
