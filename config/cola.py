#!/usr/bin/env python3
"""Muestreador de ocupación de cola tc tbf en r_bn (usado en T3 y depuración)."""

from __future__ import annotations

import argparse
import json
import subprocess
import time
from pathlib import Path


def sample_qdisc(container: str, interval: float, duration: float, output: Path) -> None:
    """Registra tc -s -j qdisc show cada `interval` segundos en formato JSONL."""
    t_end = time.monotonic() + duration
    output.parent.mkdir(parents=True, exist_ok=True)
    with output.open("w", encoding="utf-8") as fh:
        while True:
            now = time.monotonic()
            if now >= t_end:
                break
            ts = time.time()
            res = subprocess.run(
                ["docker", "exec", container, "tc", "-s", "-j", "qdisc", "show"],
                capture_output=True,
                text=True,
                check=False,
            )
            if res.returncode == 0:
                try:
                    qdiscs = json.loads(res.stdout)
                except json.JSONDecodeError:
                    qdiscs = []
                record = {"t": ts, "qdiscs": qdiscs}
                fh.write(json.dumps(record) + "\n")
            sleep_for = interval - (time.monotonic() - now)
            if sleep_for > 0:
                time.sleep(sleep_for)


def main() -> None:
    parser = argparse.ArgumentParser(description="Muestrea la cola tbf en r_bn.")
    parser.add_argument("--container", default="r_bn")
    parser.add_argument("--interval", type=float, default=0.1, help="Periodo en segundos")
    parser.add_argument("--duration", type=float, required=True, help="Duración total en segundos")
    parser.add_argument("--output", type=Path, required=True, help="Archivo JSONL de salida")
    args = parser.parse_args()
    sample_qdisc(args.container, args.interval, args.duration, args.output)


if __name__ == "__main__":
    main()
