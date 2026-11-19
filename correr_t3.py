#!/usr/bin/env python3
"""Runner del experimento T3: Tamaño del buffer (t3-buffer)."""

from __future__ import annotations

import argparse
import datetime as dt
import json
import random
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

from correr import (
    CONTAINERS_TCP,
    IP_SRV,
    check_containers_running,
    configure_netem,
    configure_tbf,
    diff_cpu,
    docker_exec,
    read_tc_state,
    reset_network,
    seed_from_name,
    snapshot_cpu,
)

RATE_MBIT = 100.0
RTT_MS = 20.0
BDP_BYTES = int(round((RATE_MBIT * 1e6 / 8.0) * (RTT_MS / 1000.0)))  # 250_000 B
COLA_SCRIPT = Path(__file__).resolve().parent / "config" / "cola.py"


def build_tasks(args: argparse.Namespace) -> list[dict[str, Any]]:
    tasks: list[dict[str, Any]] = []
    selected = set(args.series)

    if "un-flujo" in selected:
        b_vals = [0.05, 0.1, 0.25, 0.5, 1.0, 2.0]
        algs = ["reno", "cubic", "bbr"]
        for b in b_vals:
            b_tag = str(b).replace(".", "p")
            buf = int(round(b * BDP_BYTES))
            for alg in algs:
                for rep in range(1, args.reps + 1):
                    tasks.append(
                        {
                            "serie": "un-flujo",
                            "corrida": f"b{b_tag}_{alg}_r{rep}",
                            "params": {
                                "rate_mbit": RATE_MBIT,
                                "rtt_ms": RTT_MS,
                                "bdp_bytes": BDP_BYTES,
                                "b_ratio": b,
                                "buffer_bytes": buf,
                                "alg": alg,
                                "n_flows": 1,
                                "omit_s": args.omit,
                                "duration_s": args.duracion,
                                "rep": rep,
                            },
                        }
                    )

    if "n-flujos" in selected:
        for n_flows in (4, 16):
            for b in (0.1, 0.25, 0.5, 1.0):
                b_tag = str(b).replace(".", "p")
                buf = int(round(b * BDP_BYTES))
                for rep in range(1, args.reps + 1):
                    tasks.append(
                        {
                            "serie": "n-flujos",
                            "corrida": f"n{n_flows}_b{b_tag}_reno_r{rep}",
                            "params": {
                                "rate_mbit": RATE_MBIT,
                                "rtt_ms": RTT_MS,
                                "bdp_bytes": BDP_BYTES,
                                "b_ratio": b,
                                "buffer_bytes": buf,
                                "alg": "reno",
                                "n_flows": n_flows,
                                "omit_s": args.omit,
                                "duration_s": args.duracion,
                                "rep": rep,
                            },
                        }
                    )

    return tasks


def execute_task(task: dict[str, Any], out_root: Path) -> None:
    serie = task["serie"]
    corrida = task["corrida"]
    params = task["params"]
    run_dir = out_root / serie / corrida
    meta_path = run_dir / "meta.json"

    if meta_path.is_file():
        print(f"[SKIP] {serie}/{corrida} (meta.json ya existe)")
        return

    run_dir.mkdir(parents=True, exist_ok=True)
    seed = seed_from_name(f"t3-buffer/{serie}/{corrida}")
    t_start_iso = dt.datetime.now(dt.timezone.utc).isoformat()
    t0 = time.monotonic()

    print(f"[RUN ] t3-buffer/{serie}/{corrida} ...", flush=True)
    reset_network()
    configure_netem(rtt_ms=params["rtt_ms"], limit=100000)
    configure_tbf(rate_mbit=params["rate_mbit"], limit_bytes=params["buffer_bytes"])

    cpu_before = snapshot_cpu(CONTAINERS_TCP)

    cmd = [
        "iperf3",
        "-c",
        IP_SRV,
        "-R",
        "-C",
        params["alg"],
        "-P",
        str(params["n_flows"]),
        "-O",
        str(params["omit_s"]),
        "-t",
        str(params["duration_s"]),
        "-J",
        "--get-server-output",
    ]

    cola_path = run_dir / "cola.jsonl"
    total_s = params["omit_s"] + params["duration_s"] + 2
    cola_proc = subprocess.Popen(
        [
            sys.executable,
            str(COLA_SCRIPT),
            "--container",
            "r_bn",
            "--interval",
            "0.1",
            "--duration",
            str(total_s),
            "--output",
            str(cola_path),
        ],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        text=True,
    )
    try:
        res = docker_exec("cli", cmd, timeout=params["omit_s"] + params["duration_s"] + 60)
        if res.returncode != 0:
            raise RuntimeError(f"iperf3 falló (rc={res.returncode}): {res.stderr.strip()}")
        parsed = json.loads(res.stdout)
        if "error" in parsed:
            raise RuntimeError(f"iperf3 reportó error: {parsed['error']}")
        (run_dir / "iperf.json").write_text(res.stdout, encoding="utf-8")
    finally:
        cola_proc.terminate()
        try:
            cola_proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            cola_proc.kill()

    cpu_after = snapshot_cpu(CONTAINERS_TCP)
    elapsed_s = time.monotonic() - t0

    meta = {
        "experimento": "t3-buffer",
        "serie": serie,
        "corrida": corrida,
        "semilla": seed,
        "inicio_utc": t_start_iso,
        "fin_utc": dt.datetime.now(dt.timezone.utc).isoformat(),
        "duracion_real_s": round(elapsed_s, 3),
        "params": params,
        "archivo_datos": "iperf.json",
        "archivo_cola": "cola.jsonl",
        "cpu_delta": diff_cpu(cpu_before, cpu_after),
        "tc": {
            "r_wan": read_tc_state("r_wan"),
            "r_bn": read_tc_state("r_bn"),
        },
    }
    meta_path.write_text(json.dumps(meta, indent=2), encoding="utf-8")
    print(f"[ OK ] t3-buffer/{serie}/{corrida} ({elapsed_s:.1f} s)", flush=True)


def run(args: argparse.Namespace) -> int:
    if getattr(args, "rapido", False):
        args.reps = 1
        args.duracion = 10
        args.omit = 2
        if args.out == "results/t3-buffer":
            args.out = "results/t3-buffer-verificacion"

    check_containers_running()
    out_root = Path(args.out)
    tasks = build_tasks(args)

    order_rng = random.Random(seed_from_name(f"t3-buffer-order-{len(tasks)}"))
    order_rng.shuffle(tasks)

    print(
        f"Iniciando t3-buffer: {len(tasks)} corridas en {out_root} "
        f"(series={','.join(args.series)}, reps={args.reps}, duracion={args.duracion}s)"
    )

    failures = 0
    for idx, task in enumerate(tasks, 1):
        try:
            execute_task(task, out_root)
        except Exception as exc:
            failures += 1
            err_dir = out_root / task["serie"] / task["corrida"]
            err_dir.mkdir(parents=True, exist_ok=True)
            (err_dir / "error.txt").write_text(f"{type(exc).__name__}: {exc}\n", encoding="utf-8")
            print(
                f"[ERR ] ({idx}/{len(tasks)}) {task['serie']}/{task['corrida']}: {exc}",
                file=sys.stderr,
                flush=True,
            )

    reset_network()
    print(f"Finalizado t3-buffer. Corridas con error: {failures}/{len(tasks)}")
    return 0 if failures == 0 else 2


def add_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--reps", type=int, default=3, help="Repeticiones por punto (default: 3)")
    parser.add_argument("--duracion", type=int, default=60, help="Duración efectiva en s (default: 60)")
    parser.add_argument("--omit", type=int, default=5, help="Segundos omitidos -O (default: 5)")
    parser.add_argument(
        "--series",
        nargs="+",
        choices=("un-flujo", "n-flujos"),
        default=["un-flujo", "n-flujos"],
        help="Series a ejecutar",
    )
    parser.add_argument("--out", default="results/t3-buffer", help="Directorio de salida")
    parser.add_argument(
        "--rapido",
        action="store_true",
        help="Modo verificación rápida: reps=1, duracion=10s, omit=2s, out=results/t3-buffer-verificacion",
    )


def main() -> int:
    parser = argparse.ArgumentParser(description="Runner T3: Tamaño del buffer")
    add_arguments(parser)
    return run(parser.parse_args())


if __name__ == "__main__":
    raise SystemExit(main())
