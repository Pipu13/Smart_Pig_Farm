#!/usr/bin/env python3
"""Huấn luyện model.joblib và xuất ../esp32/model.h cho ESP32-S3.  Cần: sudo apt install python3-sklearn python3-pandas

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
    export_header(out, ESP_HEADER)
    print("Đã xuất %s cho ESP32-S3. Nhớ nạp lại firmware." % ESP_HEADER.relative_to(HERE.parent))


ESP_HEADER = HERE.parent / "esp32" / "model.h"


def export_header(out, path):
    """Xuất model sang C cho ESP32: không cần thư viện, không cấp phát động, dùng float như firmware."""
    def f(x):
        t = "%.9g" % x
        return t + ("" if any(c in t for c in ".en") else ".0") + "f"

    def arr(name, v):
        v = np.asarray(v, dtype=float).ravel()
        return "constexpr float %s[%d] = {%s};" % (name, len(v), ", ".join(f(x) for x in v))

    g_sc, g_nn = out["growth"].steps[0][1], out["growth"].steps[-1][1]
    lines = ["// Generated by pi/train.py from the SIMULATED pig dataset (heo_so_ky_mo_phong.csv). Do not edit.",
             "// Retrain with `python3 train.py`, then rebuild and upload the firmware.",
             "#pragma once", "#include <math.h>", "", "namespace model {", "",
             "// Growth: weight (kg), age (days) -> gain over the next 14 days (kg/day). StandardScaler + MLP 2-8-1, tanh.",
             arr("G_MEAN", g_sc.mean_), arr("G_SCALE", g_sc.scale_),
             arr("G_W1", g_nn.coefs_[0].T),  # [8][2], hàng = nơ-ron ẩn
             arr("G_B1", g_nn.intercepts_[0]), arr("G_W2", g_nn.coefs_[1].ravel()),
             "constexpr float G_B2 = %s;" % f(g_nn.intercepts_[1][0]), ""]
    for tag, key, n in (("SN", "sell_new", 2), ("SO", "sell_old", 3)):
        sc, lr = out[key].steps[0][1], out[key].steps[-1][1]
        lines += ["// %s: [target - kg, age%s] -> P(reach target within 14 days). StandardScaler + logistic regression."
                  % (key, ", measured gain" if n == 3 else ""),
                  arr(tag + "_MEAN", sc.mean_), arr(tag + "_SCALE", sc.scale_), arr(tag + "_COEF", lr.coef_[0]),
                  "constexpr float %s_B = %s;" % (tag, f(lr.intercept_[0])), ""]
    lines += ["// Range of the training data; the Pi names the gate itself outside it.",
              "constexpr float LO_KG = %s, HI_KG = %s, LO_AGE = %s, HI_AGE = %s;" % tuple(f(v) for v in (out["lo"][0], out["hi"][0], out["lo"][1], out["hi"][1])),
              "constexpr int MIX_DAYS = %d;" % out["mix_days"], "",
              "inline float growth(float kg, float age) {",
              "  const float x0 = (kg - G_MEAN[0]) / G_SCALE[0], x1 = (age - G_MEAN[1]) / G_SCALE[1];",
              "  float y = G_B2;",
              "  for (int i = 0; i < 8; i++) y += G_W2[i] * tanhf(G_W1[2 * i] * x0 + G_W1[2 * i + 1] * x1 + G_B1[i]);",
              "  return y;", "}", "",
              "// hasAdg = false for a pig weighed for the first time (no measured gain yet).",
              "inline float sellProb(float kg, float age, float goal, bool hasAdg, float adg) {",
              "  const float x[3] = {goal - kg, age, adg};",
              "  const bool old = hasAdg;",
              "  const float *m = old ? SO_MEAN : SN_MEAN, *s = old ? SO_SCALE : SN_SCALE, *c = old ? SO_COEF : SN_COEF;",
              "  float z = old ? SO_B : SN_B;",
              "  for (int i = 0; i < (old ? 3 : 2); i++) z += c[i] * (x[i] - m[i]) / s[i];",
              "  return 1.0f / (1.0f + expf(-z));", "}", "", "}  // namespace model", ""]
    path.parent.mkdir(exist_ok=True)
    path.write_text("\n".join(lines))


if __name__ == "__main__":
    main()
