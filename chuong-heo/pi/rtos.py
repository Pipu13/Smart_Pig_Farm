"""Small RTOS-style scheduler for the Pi program (element E12).

- Tasks have a fixed priority and are released either periodically or by a message in a queue.
- The kernel always runs the ready task with the highest priority; equal priorities run in the order they were added.
- Scheduling is cooperative and non-preemptive: each run is one short job, and the kernel yields to the
  asyncio event loop (web server, WebSocket) after every job.
- Every run is measured (count, mean and worst execution time, release jitter) for the dashboard and measure.py.

Threads (the serial reader) hand data to the kernel with Queue.put_threadsafe().
"""
import asyncio
import time
from collections import deque


class Queue:
    def __init__(self, kernel, size=256, name="q"):
        self.k, self.name, self.items, self.size, self.dropped = kernel, name, deque(), size, 0

    def put(self, item):
        """Non-blocking; a full queue drops the oldest item and counts it."""
        if len(self.items) >= self.size:
            self.items.popleft()
            self.dropped += 1
        self.items.append(item)
        self.k.wake()

    def put_threadsafe(self, item):
        self.k.loop.call_soon_threadsafe(self.put, item)

    def get(self):
        return self.items.popleft()

    def __len__(self):
        return len(self.items)


class Semaphore:
    """Counting semaphore; binary when limit = 1. take() never blocks in a cooperative kernel."""

    def __init__(self, kernel, value=0, limit=1):
        self.k, self.value, self.limit = kernel, value, limit

    def give(self):
        self.value = min(self.limit, self.value + 1)
        self.k.wake()

    def take(self):
        if self.value:
            self.value -= 1
            return True
        return False


class Task:
    def __init__(self, name, prio, fn, period=None, queue=None, sem=None):
        self.name, self.prio, self.fn, self.period, self.queue, self.sem = name, prio, fn, period, queue, sem
        self.release = time.monotonic()
        self.runs, self.total, self.worst, self.jitter, self.last_start, self.errors = 0, 0.0, 0.0, 0.0, None, 0

    def ready(self, now):
        if self.period is not None:
            return now >= self.release
        if self.queue is not None:
            return len(self.queue) > 0
        return bool(self.sem and self.sem.value)

    def kind(self):
        if self.period is not None:
            return "%g ms" % (self.period * 1000)
        return "queue %s" % self.queue.name if self.queue is not None else "semaphore"


class Kernel:
    def __init__(self):
        self.tasks, self.loop, self.event, self.started = [], None, None, time.monotonic()

    def periodic(self, name, prio, period, fn):
        self.tasks.append(Task(name, prio, fn, period=period))

    def on_queue(self, name, prio, queue, fn):
        self.tasks.append(Task(name, prio, fn, queue=queue))

    def queue(self, name, size=256):
        return Queue(self, size, name)

    def wake(self):
        if self.event:
            self.event.set()

    def run_one(self, t, now):
        start = time.perf_counter()
        if t.period is not None:
            t.jitter = max(t.jitter, now - t.release)
            t.release += t.period
            if t.release < now:  # overrun: skip missed releases instead of bursting
                t.release = now + t.period
        try:
            if t.queue is not None:
                t.fn(t.queue.get())
            elif t.sem is not None:
                t.sem.take()
                t.fn()
            else:
                t.fn(now)
        except Exception as e:  # one failing job must not stop the scheduler
            t.errors += 1
            print("Task %s: %r" % (t.name, e), flush=True)
        dt = time.perf_counter() - start
        t.runs += 1
        t.total += dt
        t.worst = max(t.worst, dt)
        t.last_start = now

    async def run(self):
        self.loop = asyncio.get_running_loop()
        self.event = asyncio.Event()
        now = time.monotonic()
        for t in self.tasks:
            t.release = now
        while True:
            now = time.monotonic()
            ready = [t for t in self.tasks if t.ready(now)]
            if ready:
                best = max(t.prio for t in ready)
                self.run_one(next(t for t in ready if t.prio == best), now)
                await asyncio.sleep(0)  # let the web server run between jobs
                continue
            nxt = min((t.release for t in self.tasks if t.period is not None), default=now + 1)
            self.event.clear()
            try:
                await asyncio.wait_for(self.event.wait(), max(0.0, nxt - time.monotonic()))
            except asyncio.TimeoutError:
                pass

    def reset_stats(self):
        self.started = time.monotonic()
        for t in self.tasks:
            t.runs, t.total, t.worst, t.jitter, t.errors = 0, 0.0, 0.0, 0.0, 0

    def stats(self):
        up = max(1e-9, time.monotonic() - self.started)
        return [{"name": t.name, "prio": t.prio, "release": t.kind(), "runs": t.runs,
                 "mean_us": round(t.total / t.runs * 1e6) if t.runs else 0, "max_us": round(t.worst * 1e6),
                 "jitter_ms": round(t.jitter * 1000, 1), "load": round(t.total / up * 100, 2), "errors": t.errors,
                 "queue": len(t.queue) if t.queue is not None else None}
                for t in sorted(self.tasks, key=lambda t: -t.prio)]
