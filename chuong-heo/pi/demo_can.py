#!/usr/bin/env python3
"""Demo nhập số ký heo trong terminal. Cần server.py đang chạy.

  python3 demo_can.py                      chạy ngay trên Pi
  python3 demo_can.py 192.168.1.20:8080    chạy từ máy khác
"""
import asyncio
import json
import sys

import aiohttp

LOAI = {"s2": "NUÔI LỚN", "s3": "XUẤT BÁN"}
BUOC = {"prep": "đóng cổng còn lại", "open": "đang mở cổng", "hold": "cổng mở, heo đi qua", "close": "đang đóng cổng"}


async def main():
    host = sys.argv[1] if len(sys.argv) > 1 else "127.0.0.1:8080"
    async with aiohttp.ClientSession() as http, http.ws_connect("ws://%s/ws" % host, heartbeat=10) as ws:
        idle, ready = asyncio.Event(), asyncio.Event()
        info = {"kg": 90}

        async def listen():
            old = None
            async for msg in ws:
                m = json.loads(msg.data)
                if m["type"] == "error":
                    print("  !", m["text"])
                    idle.set()
                elif m["type"] == "pi":
                    if "cfg" in m:
                        info["kg"] = m["cfg"]["kgOut"]
                        info["ai"] = m["cfg"]["sortAI"] and m["ai"]
                        ready.set()
                    s = m["sort"]
                    if s and not old:
                        print("  Heo số %d, %g kg -> %s, servo %s (%s)" % (s["id"], s["kg"], LOAI[s["k"]], s["k"][1], s["why"]))
                    if s and (not old or old["phase"] != s["phase"]):
                        print("   -", BUOC[s["phase"]])
                    if old and not s:
                        p = info["pigs"].get(old["id"])
                        if p:
                            do = "" if p["adg"] is None else "vừa đo %.2f, " % p["adg"]
                            print("  %d ngày tuổi, tăng trọng %sdự đoán %.2f kg/ngày, cám %.2f kg/ngày. %s" % (p["a"], do, p["g"], p["feed"], p["status"][0]))
                        print("  Xong.")
                        idle.set()
                    old = s
                elif m["type"] == "pigs":
                    info["pigs"] = {p["id"]: p for p in m["list"]}
                    info["next"] = m["next"]
            print("\nMất kết nối với server.")
            idle.set()

        task = asyncio.ensure_future(listen())
        await asyncio.wait_for(ready.wait(), 5)
        print("Phân loại bằng %s, mục tiêu xuất bán %g kg." % ("model AI" if info["ai"] else "mốc số ký", info["kg"]))
        print("Heo mới: gõ số ký và tuổi (ngày), ví dụ 40 85. Cân lại: #2 60 128. Gõ 'an' để cho ăn ngay, 'q' để thoát.\n")
        loop = asyncio.get_running_loop()
        while not task.done():
            try:
                t = (await loop.run_in_executor(None, input, "Heo: ")).strip().lower().replace(",", ".")
            except EOFError:
                break
            if t == "q":
                break
            if t == "an":
                await ws.send_json({"feed": 1})
                print("  Đèn cho ăn chớp 10 giây.")
                continue
            try:
                v = t.lstrip("#").split()
                pid = int(v.pop(0)) if t.startswith("#") else None
                kg, age = float(v[0]), int(v[1]) if len(v) > 1 else None
                if len(v) > 2 or not 1 <= kg <= 500:
                    raise ValueError
            except (ValueError, IndexError):
                print("  Chưa đúng. Ví dụ: 40 85, hoặc #2 60 128")
                continue
            idle.clear()
            await ws.send_json({"weigh": kg, "age": age, "id": pid})
            await idle.wait()
        task.cancel()


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        print()
    except (aiohttp.ClientError, OSError, asyncio.TimeoutError) as e:
        sys.exit("Không nối được server: %s" % e)
