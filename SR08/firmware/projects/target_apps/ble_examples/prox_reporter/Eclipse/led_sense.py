#!/usr/bin/env python3
"""The display LEDs of a ring as light sensors (firmware: src/ledsense/led_sense.h).

  led_sense.py sense ADDRESS [--what lines|segments|both] [--seconds S] [--csv FILE]
      Measure and print the discharge times (shorter = brighter), e.g. a ring in a dark
      box, or a finger over the display.
  led_sense.py emit ADDRESS [--line L] [--segments MASK] [--seconds S]
      Light some LEDs of one line steadily (the ring must stay connected).
  led_sense.py pair SENSOR EMITTER [--line L] [--segments MASK] [--phase S] [--cycles N]
      Two rings, displays facing each other: the emitter alternates off / on phases,
      the sensor measures; prints the mean time of each pin per phase.

Times: microseconds from the float of a pin to its change ("-": none before --max).
Lines 0-4 = digits (0 leftmost), 5 = indicators; segment pins 0-6 (bit i of a mask).
Requires: pip install bleak
"""
import argparse
import asyncio
import csv
import statistics
import sys
import time

from bleak import BleakClient, BleakScanner

PPG = "e7da0718-b8b6-44b6-912c-e0bfb05d562d"  # commands and results (PPG characteristic)
CMD = 0xF3
NO_CHANGE = 0xFFFFFFFF
KINDS = {0: "lines", 1: "segments"}


async def connect(address, retries=5):
    for attempt in range(1, retries + 1):
        # rescan each time: after a failed connection BlueZ may drop the device
        dev = await BleakScanner.find_device_by_address(address, timeout=10)
        if dev is None:
            print(f"{address}: not found ({attempt}/{retries})")
            continue
        client = BleakClient(dev, timeout=20)
        try:
            await client.connect()
            return client
        except Exception as e:
            print(f"{address}: connection failed ({attempt}/{retries}): {e!r}")
            await asyncio.sleep(2)
    sys.exit(f"{address}: could not connect")


class Sensor:
    """Sensing results of one ring: (host time, kind, [times])"""

    def __init__(self, client):
        self.client = client
        self.results = []
        self.listeners = []

    def on_notify(self, _, data):
        d = bytes(data)
        if len(d) < 4 or d[0] != CMD or len(d) != 4 + 4 * d[3]:
            return  # not a sensing result (e.g. a PPG packet before the stop)
        times = [int.from_bytes(d[4 + 4 * i:8 + 4 * i], "little") for i in range(d[3])]
        r = (time.monotonic(), d[2], times)
        self.results.append(r)
        for f in self.listeners:
            f(r)

    async def start(self, what, period, max_100ms):
        # the subscription starts the PPG sensor: the sensing command stops it
        await self.client.start_notify(PPG, self.on_notify)
        await self.client.write_gatt_char(PPG, bytes([CMD, 1, what, period, max_100ms]), response=True)


async def stop(client):
    try:
        await client.write_gatt_char(PPG, bytes([CMD, 0]), response=True)
    except Exception:
        pass  # a disconnection stops it anyway


def fmt(t):
    return "       -" if t == NO_CHANGE else f"{t:8d}"


def what_code(name):
    return {"lines": 1, "segments": 2, "both": 3}[name]


def print_result(r):
    t, kind, times = r
    print(f"{KINDS[kind]:8s} " + " ".join(fmt(x) for x in times), flush=True)


def save_csv(path, results, phases=None):
    with open(path, "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["time_s", "kind", "phase"] + [f"t{i}_us" for i in range(7)])
        t0 = results[0][0] if results else 0
        for i, (t, kind, times) in enumerate(results):
            phase = phases[i] if phases else ""
            w.writerow([f"{t - t0:.3f}", KINDS[kind], phase] +
                       ["" if x == NO_CHANGE else x for x in times])
    print(f"saved {path}")


async def cmd_sense(args):
    client = await connect(args.address)
    sensor = Sensor(client)
    sensor.listeners.append(print_result)
    print("pins:    " + " ".join(f"{i:8d}" for i in range(7)))
    try:
        await sensor.start(what_code(args.what), args.period, args.max)
        await asyncio.sleep(args.seconds)
        await stop(client)
    finally:
        await client.disconnect()
    n = len(sensor.results)
    print(f"{n} measurements in {args.seconds:g} s")
    if args.csv:
        save_csv(args.csv, sensor.results)


async def cmd_emit(args):
    client = await connect(args.address)
    try:
        await client.write_gatt_char(PPG, bytes([CMD, 2, args.line, args.segments]), response=True)
        print(f"line {args.line}, segments 0x{args.segments:02X} on for {args.seconds:g} s")
        await asyncio.sleep(args.seconds)
        await stop(client)
    finally:
        await client.disconnect()


def summary(results):
    """Mean and count of each pin's time per kind (no-change results excluded)"""
    out = {}
    for _, kind, times in results:
        for i, x in enumerate(times):
            if x != NO_CHANGE:
                out.setdefault((kind, i), []).append(x)
    return out


async def cmd_pair(args):
    sensor_client = await connect(args.sensor)
    emitter = await connect(args.emitter)
    sensor = Sensor(sensor_client)
    phases = []
    current = ["off"]
    sensor.listeners.append(lambda r: phases.append(current[0]))
    per_phase = {"off": [], "on": []}
    try:
        await sensor.start(what_code(args.what), args.period, args.max)
        for cycle in range(args.cycles):
            for phase in ("off", "on"):
                if phase == "on":
                    await emitter.write_gatt_char(PPG, bytes([CMD, 2, args.line, args.segments]), response=True)
                else:
                    await stop(emitter)
                current[0] = phase
                await asyncio.sleep(0.3)  # settle: results of the previous phase
                start = len(sensor.results)
                await asyncio.sleep(args.phase)
                got = sensor.results[start:]
                per_phase[phase] += got
                s = summary(got)
                line = " ".join(f"{statistics.mean(s[(k, i)]):8.0f}" if (k, i) in s else "       -"
                                for k in sorted(set(k for _, k, _ in got)) for i in range(6 if k == 0 else 7))
                print(f"cycle {cycle + 1} {phase:3s} ({len(got):3d} meas.) {line}", flush=True)
        await stop(emitter)
        await stop(sensor_client)
    finally:
        await emitter.disconnect()
        await sensor_client.disconnect()

    print("\nmean time per pin (us), emitter off -> on:")
    off, on = summary(per_phase["off"]), summary(per_phase["on"])
    for key in sorted(set(off) | set(on)):
        a = statistics.mean(off[key]) if key in off else None
        b = statistics.mean(on[key]) if key in on else None
        ratio = f"x{a / b:.2f} faster" if a and b else ""
        print(f"  {KINDS[key[0]]:8s} {key[1]}: {a if a is None else round(a):>8} -> "
              f"{b if b is None else round(b):>8}  {ratio}")
    if args.csv:
        save_csv(args.csv, sensor.results, phases)


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="command", required=True)

    def sensing_options(q):
        q.add_argument("--what", choices=["lines", "segments", "both"], default="both")
        q.add_argument("--period", type=int, default=0, help="min time between measurements, x 10 ms (0)")
        q.add_argument("--max", type=int, default=10, help="give up after, x 100 ms (10 = 1 s)")
        q.add_argument("--csv", help="save the results")

    def emit_options(q):
        q.add_argument("--line", type=int, default=2, help="line 0-5 (2)")
        q.add_argument("--segments", type=lambda x: int(x, 0), default=0x08,
                       help="segment mask (0x08: one LED; each LED adds current on the line pin, steadily)")

    q = sub.add_parser("sense")
    q.add_argument("address")
    q.add_argument("--seconds", type=float, default=10)
    sensing_options(q)

    q = sub.add_parser("emit")
    q.add_argument("address")
    q.add_argument("--seconds", type=float, default=10)
    emit_options(q)

    q = sub.add_parser("pair")
    q.add_argument("sensor")
    q.add_argument("emitter")
    q.add_argument("--phase", type=float, default=3, help="seconds per off/on phase (3)")
    q.add_argument("--cycles", type=int, default=3)
    sensing_options(q)
    emit_options(q)

    args = p.parse_args()
    asyncio.run({"sense": cmd_sense, "emit": cmd_emit, "pair": cmd_pair}[args.command](args))


if __name__ == "__main__":
    main()
