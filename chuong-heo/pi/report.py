#!/usr/bin/env python3
"""Báo cáo ngày của chuồng heo.

  python3 report.py                      in báo cáo hôm nay (Markdown)
  python3 report.py 2026-12-24 json      ngày khác, định dạng khác: md, json, csv
  python3 report.py 2026-12-24 luu       lưu cả 3 file vào thư mục reports/
"""
import csv
import io
import json
import sys
from datetime import date
from pathlib import Path

import analytics as A

HERE = Path(__file__).resolve().parent
vn = A.vn


def build(db, brain, cfg, day):
    herd = db.herd(day)
    pigs, total = brain.light(herd, day, cfg) if herd else ([], {k: {"kg": 0, "n": 0} for k in A.PEN})
    env = db.q("SELECT * FROM env WHERE day=? ORDER BY time", day)
    feed = db.q("SELECT * FROM feed WHERE day=? ORDER BY id", day)
    T, H = [e["temp"] for e in env if e["temp"] is not None], [e["hum"] for e in env if e["hum"] is not None]
    X = [v for v in (A.thi(e["temp"], e["hum"]) for e in env) if v is not None]
    avg = lambda v, n=1: round(sum(v) / len(v), n) if v else None
    gave, left = (sum(f["kg"] for f in feed if f["kind"] == k) for k in ("cho_an", "thua"))
    plan, gain = sum(t["kg"] for t in total.values()), sum(p["g"] for p in pigs)
    today = date.today().isoformat()
    rep = {
        "ngay": day, "da_het_ngay": day < today,
        "dan": {"tong_con": len(pigs), "tong_kg": round(sum(p["now"] for p in pigs), 1),
                "khu": {A.PEN[k]: {"con": total[k]["n"], "kg_trung_binh": avg([p["now"] for p in pigs if p["k"] == k])} for k in A.PEN},
                "nhap_moi": [r["id"] for r in db.q("SELECT id FROM pigs WHERE created=?", day)],
                "da_ban": [r["id"] for r in db.q("SELECT id FROM pigs WHERE sold=?", day)],
                "lan_can": len(db.q("SELECT 1 FROM weights WHERE day=?", day))},
        "tang_truong": {"kg_ngay_trung_binh": avg([p["g"] for p in pigs], 2)},
        "cam": {"ke_hoach_kg": round(plan, 1), "da_cho_kg": round(gave, 1), "thua_kg": round(left, 1),
                "hao_phi_phan_tram": round(100 * left / gave, 1) if gave else None,
                "lech_ke_hoach_kg": round(gave - plan, 1),
                "fcr_ke_hoach": round(plan / gain, 2) if gain else None,
                "fcr_uoc_tinh": round((gave - left) / gain, 2) if gain and gave and day < today else None,
                "cac_bua": [{"gio": f["time"], "khu": A.PEN.get(f["pen"], f["pen"]), "loai": "thừa" if f["kind"] == "thua" else "cho ăn", "kg": f["kg"], "nguon": f["src"]} for f in feed]},
        "moi_truong": {"so_phut_do": len(env), "nhiet_do": [min(T), avg(T), max(T)] if T else None, "do_am_trung_binh": avg(H),
                       "thi_cao_nhat": round(max(X), 1) if X else None, "gio_stress_nhiet": round(sum(A.heat(v) >= 2 for v in X) / 60, 1),
                       "phut_mua": sum(bool(e["rain"]) for e in env), "phut_bat_quat": sum(bool(e["fan"]) for e in env)},
        "bo_sung": [{"gio": t["time"], "heo": t["pig_id"] or "cả đàn", "loai": A.CODES.get(t["code"], t["code"]), "ghi_chu": t["note"]}
                    for t in db.q("SELECT * FROM treatments WHERE day=? AND note<>'heo mẫu' ORDER BY id", day)],
        "canh_bao": [], "nhat_ky": [{"gio": e["time"], "viec": e["text"]} for e in db.q("SELECT * FROM events WHERE day=? ORDER BY id", day)],
        "heo": [{"id": p["id"], "khu": A.PEN[p["k"]], "tuoi": p["age"], "kg_can": p["kg"], "kg_hom_nay": p["now"], "tang_do_duoc": p["adg"],
                 "tang_du_doan": p["g"], "cam_kg": p["feed"], "fcr": p["fcr"], "tinh_trang": p["status"][0]} for p in pigs]}
    for p, h in zip(pigs, herd):
        if p["status"][1]:
            rep["canh_bao"].append("Heo số %d: %s" % (p["id"], brain.status(h)[2]))
        miss = [v["name"] for v in brain.vaccines(h, p["age"]) if v["s"] == "thieu" and v["req"]]
        if miss:
            rep["canh_bao"].append("Heo số %d chưa ghi nhận mũi bắt buộc: %s" % (p["id"], ", ".join(miss)))
    if rep["moi_truong"]["gio_stress_nhiet"] >= 1:
        rep["canh_bao"].append("Chuồng nóng ở mức nguy hiểm trong %s giờ" % vn(rep["moi_truong"]["gio_stress_nhiet"]))
    if gave and left / gave > 0.05:
        rep["canh_bao"].append("Cám thừa %s%%, xem lại lượng mỗi bữa và máng ăn" % vn(100 * left / gave))
    return rep


def to_md(r):
    s = lambda v, u="", d=1: "chưa có" if v is None else (vn(v, d) if isinstance(v, float) else str(v)) + u
    cell = lambda v: str(v).replace("|", "/").replace("\n", " ")
    d, c, e = r["dan"], r["cam"], r["moi_truong"]
    o = ["# Báo cáo chuồng heo ngày %s" % "/".join(r["ngay"].split("-")[::-1]), ""]
    if not r["da_het_ngay"]:
        o += ["Ngày chưa kết thúc, số liệu tính tới lúc xuất.", ""]
    o += ["## Đàn heo", "", "- Tổng %d con, %s kg" % (d["tong_con"], vn(float(d["tong_kg"])))]
    o += ["- Khu %s: %d con, trung bình %s" % (k, v["con"], s(v["kg_trung_binh"], " kg")) for k, v in d["khu"].items()]
    o += ["- Nhập mới: %s. Đã bán: %s. Số lần cân: %d" % (", ".join(map(str, d["nhap_moi"])) or "không", ", ".join(map(str, d["da_ban"])) or "không", d["lan_can"]),
          "- Tăng trọng dự đoán trung bình: %s" % s(r["tang_truong"]["kg_ngay_trung_binh"], " kg/ngày", 2), "",
          "## Thức ăn", "", "- Kế hoạch %s kg, đã cho %s kg, thừa %s kg (hao phí %s)" % (vn(float(c["ke_hoach_kg"])), vn(float(c["da_cho_kg"])), vn(float(c["thua_kg"])), s(c["hao_phi_phan_tram"], "%")),
          "- FCR kế hoạch %s, FCR ước tính cả ngày %s" % (s(c["fcr_ke_hoach"], "", 2), s(c["fcr_uoc_tinh"], "", 2)), "",
          "## Môi trường", "", "- Nhiệt độ thấp nhất/trung bình/cao nhất: %s" % ("/".join(vn(float(v)) for v in e["nhiet_do"]) + " °C" if e["nhiet_do"] else "chưa có"),
          "- Độ ẩm trung bình %s, THI cao nhất %s, nóng nguy hiểm %s giờ" % (s(e["do_am_trung_binh"], "%"), s(e["thi_cao_nhat"]), vn(float(e["gio_stress_nhiet"]))),
          "- Mưa %d phút, bật quạt %d phút" % (e["phut_mua"], e["phut_bat_quat"]), "", "## Cần chú ý", ""]
    o += ["- " + x for x in r["canh_bao"]] or ["- Không có"]
    o += ["", "## Bổ sung đã làm", ""] + (["- %s, heo %s: %s%s" % (b["gio"], b["heo"], b["loai"], ". " + cell(b["ghi_chu"]) if b["ghi_chu"] else "") for b in r["bo_sung"]] or ["- Không có"])
    o += ["", "## Từng con", "", "| Heo | Khu | Tuổi | Kg cân | Kg hôm nay | Tăng đo được | Tăng dự đoán | Cám/ngày | FCR | Tình trạng |", "|---|---|---|---|---|---|---|---|---|---|"]
    o += ["| %d | %s | %d | %s | %s | %s | %s | %s | %s | %s |" % (h["id"], h["khu"], h["tuoi"], vn(h["kg_can"]), vn(h["kg_hom_nay"]), s(h["tang_do_duoc"], "", 2), vn(h["tang_du_doan"], 2), vn(h["cam_kg"], 2), vn(h["fcr"], 2), h["tinh_trang"]) for h in r["heo"]]
    return "\n".join(o + ["", "Lượng cám là khẩu phần tính toán, không phải số cân thật. Tăng trọng và FCR là ước tính.", ""])


def to_csv(r):
    f = io.StringIO()
    w = csv.DictWriter(f, ["ngay", "id", "khu", "tuoi", "kg_can", "kg_hom_nay", "tang_do_duoc", "tang_du_doan", "cam_kg", "fcr", "tinh_trang"])
    w.writeheader()
    w.writerows(dict(h, ngay=r["ngay"]) for h in r["heo"])
    return "\ufeff" + f.getvalue()  # để Excel đọc đúng tiếng Việt


FORMATS = {"md": (to_md, "text/markdown"), "csv": (to_csv, "text/csv"), "json": (lambda r: json.dumps(r, ensure_ascii=False, indent=1), "application/json")}


def store(r):
    folder = HERE / "reports"
    folder.mkdir(exist_ok=True)
    for ext, (fn, _) in FORMATS.items():
        (folder / ("%s.%s" % (r["ngay"], ext))).write_text(fn(r), "utf8")
    return folder


if __name__ == "__main__":
    from db import DB
    from server import load_cfg
    day = date.fromisoformat(sys.argv[1]).isoformat() if len(sys.argv) > 1 else date.today().isoformat()
    fmt = sys.argv[2] if len(sys.argv) > 2 else "md"
    if fmt not in FORMATS and fmt != "luu":
        sys.exit(__doc__)
    r = build(DB(), A.Brain(auto_train=False), load_cfg(HERE / "config.json")[0], day)
    print("Đã lưu vào", store(r)) if fmt == "luu" else print(FORMATS[fmt][0](r).lstrip("\ufeff"))
