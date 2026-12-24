"""Framed serial link between the Raspberry Pi and the ESP32-S3.

Frame (both directions):
    0xAA | length (2 bytes, low first) | sequence (1) | JSON payload (1..900 bytes) | CRC (2 bytes, low first)
The CRC is CRC-16/CCITT-FALSE over length, sequence and payload.

Rules:
    - The ESP32 confirms each command with {"type":"ack","ack":<seq>}.
    - A command without confirmation is resent after 0.3 s, at most 3 times, then counted as lost.
    - Commands use sequence numbers 1..255; heartbeats use 0 and are never confirmed.
    - A heartbeat goes out every second; the ESP32 enters its safe state after 5 s without frames.
    - A frame with a wrong length or CRC, or cut off for 100 ms, is discarded and counted.

Pure Python, no I/O: the caller passes received bytes to on_bytes() and gives a write function.
"""
import json
import random
import time
from collections import deque

START = 0xAA
MAX_PAYLOAD = 900
RESEND_S = 0.3
MAX_RESEND = 3
HEARTBEAT_S = 1.0
FRAME_GAP_S = 0.1


def crc16(data, crc=0xFFFF):
    """CRC-16/CCITT-FALSE: polynomial 0x1021, initial value 0xFFFF, no reflection."""
    for b in data:
        crc ^= b << 8
        for _ in range(8):
            crc = ((crc << 1) ^ 0x1021) & 0xFFFF if crc & 0x8000 else (crc << 1) & 0xFFFF
    return crc


def encode(seq, payload):
    if not 1 <= len(payload) <= MAX_PAYLOAD:
        raise ValueError("payload must be 1..%d bytes" % MAX_PAYLOAD)
    body = bytes((len(payload) & 0xFF, len(payload) >> 8, seq & 0xFF)) + payload
    c = crc16(body)
    return bytes((START,)) + body + bytes((c & 0xFF, c >> 8))


class Parser:
    """Byte-by-byte frame parser. feed() returns the list of (seq, payload) of complete, valid frames."""

    def __init__(self):
        self.buf = bytearray()
        self.need = 0
        self.last = 0.0
        self.frames = self.bad_crc = self.bad_len = self.cut = 0

    def feed(self, data, now=None):
        now = time.monotonic() if now is None else now
        out = []
        if self.buf and now - self.last > FRAME_GAP_S:  # frame cut off
            self.cut += 1
            self.buf.clear()
        if data:
            self.last = now
        for b in data:
            if not self.buf:
                if b == START:
                    self.buf.append(b)
                continue
            self.buf.append(b)
            if len(self.buf) == 3:
                n = self.buf[1] | self.buf[2] << 8
                if not 1 <= n <= MAX_PAYLOAD:
                    self.bad_len += 1
                    self.buf.clear()
                    continue
                self.need = 1 + 2 + 1 + n + 2
            if len(self.buf) > 3 and len(self.buf) == self.need:
                body, got = bytes(self.buf[1:-2]), self.buf[-2] | self.buf[-1] << 8
                self.buf.clear()
                if crc16(body) != got:
                    self.bad_crc += 1
                    continue
                self.frames += 1
                out.append((body[2], body[3:]))
        return out


class Link:
    def __init__(self, write, clock=time.monotonic, corrupt=0.0, rng=None):
        """write(bytes) sends to the port. corrupt > 0 flips one byte in that share of outgoing frames (test T7)."""
        self.write, self.clock, self.corrupt = write, clock, corrupt
        self.rng = rng or random.Random()
        self.parser = Parser()
        self.seq = 0
        self.pending = {}  # seq -> {frame, obj, first, last, tries}
        self.last_hb = 0.0
        self.on_lost = None
        self.reset_stats()

    def reset_stats(self):
        self.sent = self.resent = self.lost = self.acked = self.rx = self.corrupted = 0
        self.rtt = deque(maxlen=2000)
        self.parser.frames = self.parser.bad_crc = self.parser.bad_len = self.parser.cut = 0

    def _put(self, frame):
        if self.corrupt and self.rng.random() < self.corrupt:
            frame = bytearray(frame)
            frame[self.rng.randrange(4, len(frame))] ^= 0x5A
            self.corrupted += 1
        self.write(bytes(frame))

    def send(self, obj, reliable=True):
        """Send one JSON object. Reliable messages get a sequence number 1..255 and are resent until confirmed."""
        payload = json.dumps(obj, separators=(",", ":")).encode()
        if not reliable:
            self._put(encode(0, payload))
            return 0
        self.seq = self.seq % 255 + 1
        while self.seq in self.pending:  # 255 commands in flight cannot happen in practice
            self.seq = self.seq % 255 + 1
        frame, now = encode(self.seq, payload), self.clock()
        self.pending[self.seq] = {"frame": frame, "obj": obj, "first": now, "last": now, "tries": 0}
        self.sent += 1
        self._put(frame)
        return self.seq

    def on_bytes(self, data):
        """Feed received bytes; returns the decoded messages other than ACKs."""
        msgs = []
        for _, payload in self.parser.feed(data, self.clock()):
            try:
                m = json.loads(payload.decode("utf8"))
            except ValueError:
                continue
            if not isinstance(m, dict):
                continue
            self.rx += 1
            if m.get("type") == "ack":
                p = self.pending.pop(m.get("ack"), None)
                if p:
                    self.acked += 1
                    self.rtt.append(self.clock() - p["first"])
                continue
            msgs.append(m)
        return msgs

    def tick(self):
        """Call every 100 ms: heartbeat and resend."""
        now = self.clock()
        if now - self.last_hb >= HEARTBEAT_S:
            self.last_hb = now
            self.send({"hb": 1}, reliable=False)
        for seq, p in list(self.pending.items()):
            if now - p["last"] < RESEND_S:
                continue
            if p["tries"] >= MAX_RESEND:
                del self.pending[seq]
                self.lost += 1
                if self.on_lost:
                    self.on_lost(p["obj"])
                continue
            p["tries"] += 1
            p["last"] = now
            self.resent += 1
            self._put(p["frame"])

    def clear(self):
        """Port closed: drop everything in flight."""
        self.pending.clear()
        self.parser.buf.clear()

    def stats(self):
        r = sorted(self.rtt)
        pct = lambda q: round(r[min(len(r) - 1, int(q * len(r)))] * 1000, 1) if r else None
        return {"sent": self.sent, "resent": self.resent, "lost": self.lost, "acked": self.acked, "pending": len(self.pending),
                "rx": self.rx, "bad_crc": self.parser.bad_crc, "bad_len": self.parser.bad_len, "cut": self.parser.cut,
                "corrupted": self.corrupted, "rtt_med_ms": pct(0.5), "rtt_p95_ms": pct(0.95), "rtt_n": len(r)}
