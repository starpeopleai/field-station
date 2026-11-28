#!/usr/bin/env python3
"""Continuously summarize HackRF sweep power into one JSON record per UTC minute."""

from __future__ import annotations

import argparse
import base64
import io
from PIL import Image
from collections import deque
import json
import math
import os
import signal
import socket
import statistics
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path


def utc_minute(timestamp: float | None = None) -> datetime:
    return datetime.fromtimestamp(timestamp or time.time(), timezone.utc).replace(second=0, microsecond=0)


class MinuteAccumulator:
    def __init__(self, minute: datetime, low_hz: int, high_hz: int, bin_width: int):
        self.minute = minute
        self.low_hz = low_hz
        self.high_hz = high_hz
        self.bin_width = bin_width
        self.size = math.ceil((high_hz - low_hz) / bin_width)
        self.sums = [0.0] * self.size
        self.linear_sums = [0.0] * self.size
        self.maxima = [float("-inf")] * self.size
        self.counts = [0] * self.size
        self.rows = 0

    def add(self, row_low: int, row_width: int, powers: list[float]) -> None:
        self.rows += 1
        for offset, power in enumerate(powers):
            frequency = row_low + offset * row_width + row_width // 2
            if frequency < self.low_hz or frequency >= self.high_hz:
                continue
            index = (frequency - self.low_hz) // self.bin_width
            if 0 <= index < self.size:
                self.linear_sums[index] += 10.0 ** (power / 10.0)
                self.sums[index] += power
                self.counts[index] += 1
                self.maxima[index] = max(self.maxima[index], power)

    def record(self, threshold_db: float) -> dict:
        averages = [round(self.sums[i] / self.counts[i], 1) if self.counts[i] else None for i in range(self.size)]
        maxima = [round(self.maxima[i], 1) if self.counts[i] else None for i in range(self.size)]
        present = [value for value in averages if value is not None]
        floor = round(statistics.median(present), 1) if present else None
        active = [i for i, value in enumerate(maxima) if value is not None and floor is not None and value >= floor + threshold_db]
        detections = []
        if active:
            start = previous = active[0]
            for index in active[1:] + [None]:
                if index is not None and index == previous + 1:
                    previous = index
                    continue
                peak_index = max(range(start, previous + 1), key=lambda i: maxima[i])
                detections.append({
                    "low_hz": self.low_hz + start * self.bin_width,
                    "high_hz": min(self.high_hz, self.low_hz + (previous + 1) * self.bin_width),
                    "peak_hz": self.low_hz + peak_index * self.bin_width + self.bin_width // 2,
                    "peak_db": maxima[peak_index],
                    "above_floor_db": round(maxima[peak_index] - floor, 1),
                })
                if index is None:
                    break
                start = previous = index
        return {
            "schema": 1,
            "minute_utc": self.minute.isoformat().replace("+00:00", "Z"),
            "range_hz": [self.low_hz, self.high_hz],
            "bin_width_hz": self.bin_width,
            "noise_floor_db": floor,
            "sweep_rows": self.rows,
            "sample_counts": self.counts,
            "average_db": averages,
            "average_power_db": [round(10.0 * math.log10(total / count), 1) if total > 0 else None
                                 for total, count in zip(self.linear_sums, self.counts)],
            "maximum_db": maxima,
            "detections": detections,
        }


class SweepWaterfall:
    # Render at native bin resolution; byte 0 denotes an unmeasured bin.
    def __init__(self, low, width, bins):
        self.low, self.high = low, low + width * bins
        self.width, self.bins = width, bins
        self.stamp = None
        self.rows = deque(maxlen=120)
        self.restore_pending = True
        self.display_rows = deque(maxlen=576)
        self.slot = None
        self.pixels = bytearray(bins)

    def start_display_slot(self, slot):
        if self.slot is not None:
            row = bytearray(self.bins)
            for i, count in enumerate(self.counts):
                if count:
                    db = 10 * math.log10(self.energy[i] / count)
                    row[i] = 1 + round(254 * max(0, min(1, (db + 88) / 68)))
            self.display_rows.append((self.slot, bytes(row)))
        self.slot = slot
        self.energy = [0.0] * self.bins
        self.counts = [0] * self.bins

    def display_image(self):
        if not self.display_rows:
            return None
        end = self.display_rows[-1][0]
        # Extra rows cover playback latency while showing a full 60-second window.
        image = Image.new('L', (self.bins + 1, 576))
        for slot, pixels in reversed(self.display_rows):
            y = end - slot
            if y >= image.height:
                break
            if y >= 0:
                image.paste(Image.frombytes('L', (self.bins, 1), pixels), (1, y))
                image.putpixel((0, y), 255)
        encoded = io.BytesIO()
        image.save(encoded, format='PNG', compress_level=1)
        return dict(end_slot=end, fps=9, levels_db=[-88,-20], png=base64.b64encode(encoded.getvalue()).decode('ascii'))

    def add(self, stamp, low, width, powers):
        if width != self.width:
            self.width = width
            self.bins = math.ceil((self.high - self.low) / width)
            self.stamp = None
            self.rows.clear()
            self.slot = None
            self.display_rows.clear()
        if stamp != self.stamp:
            if self.stamp is not None and any(self.pixels):
                self.rows.append([self.stamp, base64.b64encode(self.pixels).decode('ascii')])
            slot = math.floor(datetime.fromisoformat(stamp).timestamp() * 9)
            if slot != self.slot:
                self.start_display_slot(slot)
            self.stamp = stamp
            self.pixels = bytearray(self.bins)
        for offset, value in enumerate(powers):
            i = math.floor((low + (offset + 0.5) * width - self.low) / self.width)
            if self.low <= low + (offset + 0.5) * width < self.high:
                self.energy[i] += 10 ** (value / 10)
                self.counts[i] += 1
                self.pixels[i] = 1 + round(254 * max(0, min(1, (value + 80) / 40)))

    def restore_display(self, path, now):
        # Carry the previous minute through a receiver restart on the same band.
        try:
            previous = json.loads(path.read_text())
            display = previous['display']
            end = display['end_slot']
            if display.get('levels_db') != [-88,-20] or previous['low_hz'] != self.low or previous['bin_width_hz'] != self.width or not 0 <= now - end / 9 < 64:
                return
            with Image.open(io.BytesIO(base64.b64decode(display['png']))) as image:
                if image.size != (self.bins + 1, 576):
                    return
                earliest = self.display_rows[0][0] if self.display_rows else self.slot
                for y in range(image.height):
                    slot = end - y
                    if slot < earliest and image.getpixel((0,y)):
                        self.display_rows.appendleft((slot, image.crop((1,y,image.width,y+1)).tobytes()))
                    if len(self.display_rows) == self.display_rows.maxlen:
                        break
        except (OSError, ValueError, TypeError, KeyError):
            pass

    def publish(self, directory, timestamp):
        if self.rows:
            if self.restore_pending:
                self.restore_pending = False
                self.restore_display(directory / 'waterfall.json', timestamp)
            path = directory / 'waterfall.tmp'
            path.write_text(json.dumps(dict(timestamp=timestamp, low_hz=self.low,
                bin_width_hz=self.width, bins=self.bins, rows=list(self.rows), display=self.display_image()), separators=(',', ':')))
            path.replace(directory / 'waterfall.json')


class Logger:
    def __init__(self, args: argparse.Namespace):
        self.args = args
        self.stop = False
        self.waterfall = (SweepWaterfall(args.low_hz, args.bin_width, math.ceil((args.high_hz-args.low_hz)/args.bin_width))
                          if args.output.name == 'narrow' and getattr(args,'source','sweep') == 'sweep' else None)
        self.live = MinuteAccumulator(utc_minute(), args.low_hz, args.high_hz, args.bin_width)
        self.live_deadline = time.monotonic() + 1
        self.process: subprocess.Popen[str] | None = None
        self.accumulator = MinuteAccumulator(utc_minute(), args.low_hz, args.high_hz, args.bin_width)

    def request_stop(self, *_args) -> None:
        self.stop = True
        if self.process and self.process.poll() is None:
            self.process.terminate()

    @staticmethod
    def append_record(path: Path, record: dict) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as output:
            output.write(json.dumps(record, separators=(",", ":")) + "\n")
            output.flush()
            os.fsync(output.fileno())

    def flush(self) -> None:
        if not any(self.accumulator.counts):
            return
        record = self.accumulator.record(self.args.threshold_db)
        if getattr(self.args, "source", "sweep") == "openwebrx":
            record["measurement_source"] = "openwebrx_fft"
        if getattr(self.args,"source","sweep") == "iq_survey":
            record["measurement_source"] = "hackrf_iq_survey"
        hour = self.accumulator.minute.strftime("%Y-%m-%dT%H")
        path = self.args.output / "data" / self.accumulator.minute.strftime("%Y/%m/%d") / f"{hour}.jsonl"
        self.append_record(path, record)
        if record["detections"]:
            significant_path = (
                self.args.output / "significant" / self.accumulator.minute.strftime("%Y/%m/%d") / f"{hour}.jsonl"
            )
            significant_record = {
                "schema": record["schema"],
                "minute_utc": record["minute_utc"],
                "range_hz": record["range_hz"],
                "bin_width_hz": record["bin_width_hz"],
                "noise_floor_db": record["noise_floor_db"],
                "sweep_rows": record["sweep_rows"],
                "detections": record["detections"],
                **({"measurement_source": record["measurement_source"]} if "measurement_source" in record else {}),
            }
            self.append_record(significant_path, significant_record)

    def publish_live(self) -> None:
        record = self.live.record(self.args.threshold_db)
        record["timestamp"] = time.time()
        record["device_serial"] = getattr(self.args,"serial",None)
        record["measurement_source"] = "hackrf_sweep" if self.args.source=="sweep" else ("hackrf_iq_survey" if self.args.source=="iq_survey" else "openwebrx_fft")
        path = self.args.output / "live.json"
        temporary = path.with_suffix(".tmp")
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            temporary.write_text(json.dumps(record, separators=(",", ":")), encoding="utf-8")
            temporary.replace(path)
            if self.waterfall:
                self.waterfall.publish(path.parent, record['timestamp'])
        except OSError as error:
            print(f"Live snapshot failed: {error}", file=sys.stderr)
        self.live = MinuteAccumulator(utc_minute(), self.args.low_hz, self.args.high_hz, self.args.bin_width)
        self.live_deadline = time.monotonic() + 1

    def run_openwebrx(self) -> int:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as receiver:
            receiver.bind(("127.0.0.1", 18074))
            receiver.settimeout(1)
            while not self.stop:
                now = utc_minute()
                if now != self.accumulator.minute:
                    self.flush()
                    self.accumulator = MinuteAccumulator(now, self.args.low_hz, self.args.high_hz, self.args.bin_width)
                try:
                    packet, _ = receiver.recvfrom(65535)
                except socket.timeout:
                    continue
                try:
                    frame = json.loads(packet)
                    if frame["range_hz"] != [self.args.low_hz, self.args.high_hz]:
                        continue
                    powers = frame["average_db"]
                    if len(powers) != self.accumulator.size or not all(isinstance(v, (float, int)) and math.isfinite(v) for v in powers):
                        continue
                except (ValueError, KeyError, TypeError):
                    continue
                self.accumulator.add(self.args.low_hz, self.args.bin_width, powers)
                self.live.add(self.args.low_hz, self.args.bin_width, powers)
                if time.monotonic() >= self.live_deadline:
                    self.publish_live()
        self.flush()
        return 0

    def run(self) -> int:
        if getattr(self.args, "source", "sweep") == "openwebrx":
            return self.run_openwebrx()
        if (self.waterfall and self.args.serial and self.args.low_hz==1525000000
                and self.args.high_hz==1660000000 and self.args.bin_width==100000):
            from antenna_survey import run
            self.waterfall = None
            self.args.source = "iq_survey"
            return run(self, MinuteAccumulator, utc_minute)
        command = [
            "hackrf_sweep", "-f", f"{self.args.low_hz // 1_000_000}:{self.args.high_hz // 1_000_000}",
            "-w", str(self.args.bin_width), "-l", str(self.args.lna_gain), "-g", str(self.args.vga_gain),
            "-a", "1" if self.args.amp else "0", "-n",
        ]
        if getattr(self.args,"serial",None):command[1:1]=["-d",self.args.serial]
        self.process = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=sys.stderr, text=True, bufsize=1)
        assert self.process.stdout
        for line in self.process.stdout:
            if self.stop:
                break
            now_minute = utc_minute()
            if now_minute != self.accumulator.minute:
                self.flush()
                self.accumulator = MinuteAccumulator(now_minute, self.args.low_hz, self.args.high_hz, self.args.bin_width)
            fields = [field.strip() for field in line.split(",")]
            try:
                # hackrf_sweep formats bin width as a decimal (for example
                # "100000.00") even when it represents a whole number.
                row_low, row_high = int(fields[2]), int(fields[3])
                row_width = int(float(fields[4]))
                powers = [float(value) for value in fields[6:] if value]
            except (IndexError, ValueError):
                continue
            if row_width <= 0 or not all(math.isfinite(value) for value in powers):
                continue
            expected = max(0, (row_high - row_low) // row_width)
            if self.waterfall:
                self.waterfall.add(fields[0]+' '+fields[1], row_low, float(fields[4]), powers[:expected])
            self.accumulator.add(row_low, row_width, powers[:expected])
            self.live.add(row_low, row_width, powers[:expected])
            if time.monotonic() >= self.live_deadline:
                self.publish_live()
        self.flush()
        return self.process.wait() if not self.stop else 0


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser()
    parser.add_argument("--serial", help="Stable HackRF serial number")
    parser.add_argument("--source", choices=("sweep", "openwebrx"), default="sweep")
    parser.add_argument("--output", type=Path, default=Path("/home/hackrf/signals"))
    parser.add_argument("--low-hz", type=int, default=1_595_000_000)
    parser.add_argument("--high-hz", type=int, default=1_605_000_000)
    parser.add_argument("--bin-width", type=int, default=100_000)
    parser.add_argument("--threshold-db", type=float, default=12.0)
    parser.add_argument("--lna-gain", type=int, default=24)
    parser.add_argument("--vga-gain", type=int, default=20)
    parser.add_argument("--amp", action="store_true")
    return parser.parse_args()


if __name__ == "__main__":
    logger = Logger(parse_args())
    signal.signal(signal.SIGTERM, logger.request_stop)
    signal.signal(signal.SIGINT, logger.request_stop)
    raise SystemExit(logger.run())
