#!/usr/bin/env python3
"""Checks that the C inference in esp32/model.h gives the same result as the scikit-learn models on the Pi.

    python3 tests/test_model_equivalence.py        (run from the chuong-heo folder, after pi/train.py)

Compiles a small C++ program with model.h on this computer, feeds it 300 test pigs and compares:
the sorting decision (p >= 0.5), the probability and the growth forecast.
"""
import subprocess
import sys
import tempfile
from pathlib import Path

import joblib
import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parent.parent
HARNESS = r'''
#include <cstdio>
#include "model.h"
int main() {
  float kg, age, goal, adg; int has;
  while (std::scanf("%f %f %f %d %f", &kg, &age, &goal, &has, &adg) == 5)
    std::printf("%.9g %.9g\n", model::sellProb(kg, age, goal, has != 0, adg), model::growth(kg, age));
}
'''


def main(n=300):
    m = joblib.load(ROOT / "pi" / "model.joblib")
    d = pd.read_csv(ROOT / "pi" / "heo_so_ky_mo_phong.csv")
    d = d[(d["split"] == "test") & (d["so_ky"] < 125)].sample(n, random_state=11)
    r = np.random.default_rng(5)
    goal = r.uniform(90, 125, n)
    has = r.random(n) < 0.5
    rows = np.c_[d["so_ky"], d["tuoi_ngay"], goal, has, d["tang_kg_ngay"]]

    with tempfile.TemporaryDirectory() as tmp:
        src, exe = Path(tmp) / "h.cpp", Path(tmp) / "h"
        src.write_text(HARNESS)
        subprocess.run(["c++", "-O2", "-std=c++17", "-I", str(ROOT / "esp32"), str(src), "-o", str(exe)], check=True)
        stdin = "\n".join("%.4f %.4f %.4f %d %.4f" % (a, b, c, int(h), e) for a, b, c, h, e in rows)
        out = subprocess.run([str(exe)], input=stdin, capture_output=True, text=True, check=True).stdout.split("\n")
    c = np.array([[float(x) for x in ln.split()] for ln in out if ln.strip()])

    p_ref = np.array([m["sell_old"].predict_proba([[g - kg, a, e]])[0][1] if h else m["sell_new"].predict_proba([[g - kg, a]])[0][1]
                      for kg, a, g, h, e in rows])
    g_ref = m["growth"].predict(rows[:, :2])
    same = int(((c[:, 0] >= 0.5) == (p_ref >= 0.5)).sum())
    dp, dg = float(np.abs(c[:, 0] - p_ref).max()), float(np.abs(c[:, 1] - g_ref).max())
    print("Same sorting decision: %d of %d" % (same, n))
    print("Largest probability difference: %.2e" % dp)
    print("Largest growth difference: %.2e kg/day" % dg)
    ok = same == n and dp < 1e-4 and dg < 1e-4
    print("PASS" if ok else "FAIL")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
