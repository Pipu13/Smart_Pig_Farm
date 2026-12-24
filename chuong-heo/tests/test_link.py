#!/usr/bin/env python3
"""Link-layer tests for pi/link.py against a model of the ESP32 receiver in main.cpp (test T7 in software).

    python3 tests/test_link.py

1. CRC-16/CCITT-FALSE check value: crc("123456789") = 0x29B1.
2. Frames corrupted in both directions: bad frames are dropped, commands are resent, none is lost,
   and no command runs twice on the board.
"""
import json
import random
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "pi"))
from link import Link, Parser, crc16, encode  # noqa: E402


class FakeClock:
    def __init__(self):
        self.t = 0.0

    def __call__(self):
        return self.t


class FakeEsp:
    """Receiver side as in main.cpp: parse, ACK every command, remember the last 16 sequence numbers."""

    def __init__(self, rng, corrupt):
        self.parser, self.recent, self.run, self.dup = Parser(), [], [], 0
        self.rng, self.corrupt, self.out, self.seq = rng, corrupt, [], 0

    def receive(self, data, now):
        for seq, payload in self.parser.feed(data, now):
            m = json.loads(payload)
            if "hb" in m:
                continue
            if seq in self.recent:
                self.dup += 1
            else:
                self.recent = (self.recent + [seq])[-16:]
                self.run.append(m["n"])
            frame = bytearray(encode(self.seq, json.dumps({"type": "ack", "ack": seq}).encode()))
            self.seq = (self.seq + 1) % 256
            if self.rng.random() < self.corrupt:
                frame[self.rng.randrange(4, len(frame))] ^= 0x5A
            self.out.append(bytes(frame))


def main():
    assert crc16(b"123456789") == 0x29B1, hex(crc16(b"123456789"))
    print("CRC check value 0x29B1: PASS")

    rng, clock = random.Random(42), FakeClock()
    esp = FakeEsp(rng, corrupt=0.05)
    link = Link(lambda b: esp.receive(b, clock()), clock=clock, corrupt=0.05, rng=rng)
    n = 175
    for i in range(n):
        link.send({"n": i})
        for _ in range(4):  # 4 x 100 ms of link ticks between commands
            clock.t += 0.1
            while esp.out:
                link.on_bytes(esp.out.pop(0))
            link.tick()
    for _ in range(30):
        clock.t += 0.1
        while esp.out:
            link.on_bytes(esp.out.pop(0))
        link.tick()

    s = link.stats()
    bad_on_esp = esp.parser.bad_crc + esp.parser.bad_len + esp.parser.cut
    bad_on_pi = s["bad_crc"] + s["bad_len"] + s["cut"]
    print("Commands: %d sent, %d resent, %d lost" % (s["sent"], s["resent"], s["lost"]))
    print("Bad frames detected: %d by the Pi, %d by the ESP32 model" % (bad_on_pi, bad_on_esp))
    print("Commands run on the board: %d (each once: %s), duplicates filtered: %d" % (len(esp.run), sorted(esp.run) == list(range(n)), esp.dup))
    ok = s["lost"] == 0 and sorted(esp.run) == list(range(n)) and bad_on_pi + bad_on_esp > 0
    print("PASS" if ok else "FAIL")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
