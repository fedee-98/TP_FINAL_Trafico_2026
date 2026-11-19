#!/usr/bin/env python3
"""Runner del experimento T4: Pérdida aleatoria (t4-perdida)."""

from __future__ import annotations

import argparse
import datetime as dt
import json
import random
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


def bdp_bytes(rate_mbit: float, rtt_ms: float) -> int:
    return int(round((rate_mbit * 1e6 / 8.0) * (rtt_ms / 1000.0)))


def build_tasks(args: argparse.Namespace) -> list[dict[str, Any]]:
    tasks: list[dict[str, Any]] = []
    rtts_ms = [20, 100]
    losses_pct = [0.01, 0.1, 0.5, 1.0, 2.0, 5.0]
    algs = ["reno", "cubic", "bbr"]

    for rtt_ms in rtts_ms:
        bdp = bdp_bytes(RATE_MBIT, rtt_ms)
        for loss_pct in losses_pct:
            p_tag = str(loss_pct).replace(".", "p")
            for alg in algs:
                for rep in range(1, args.reps + 1):
                    tasks.append(
                        {
                            "serie": "perdida",
                            "corrida": f"rtt{rtt_ms}_p{p_tag}_{alg}_r{rep}",
                            "params": {
                                "rate_mbit": RATE_MBIT,
                                "rtt_ms": float(rtt_ms),
                                "loss_pct": float(loss_pct),
                                "bdp_bytes": bdp,
                                "buffer_bytes": bdp,
                                "alg": alg,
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
    seed = seed_from_name(f"t4-perdida/{serie}/{corrida}")
    t_start_iso = dt.datetime.now(dt.timezone.utc).isoformat()
    t0 = time.monotonic()

    print(f"[RUN ] t4-perdida/{serie}/{corrida} ...", flush=True)
    reset_network()
    configure_netem(rtt_ms=params["rtt_ms"], loss_pct=params["loss_pct"], limit=100000)
    configure_tbf(rate_mbit=params["rate_mbit"], limit_bytes=params["buffer_bytes"])

    cpu_before = snapshot_cpu(CONTAINERS_TCP)

    cmd = [
        "iperf3",
        "-c",
        IP_SRV,
        "-R",
        "-C",
        params["alg"],
        "-O",
        str(params["omit_s"]),
        "-t",
        str(params["duration_s"]),
        "-J",
        "--get-server-output",
    ]
    res = docker_exec("cli", cmd, timeout=params["omit_s"] + params["duration_s"] + 45)
    if res.returncode != 0:
        raise RuntimeError(f"iperf3 falló (rc={res.returncode}): {res.stderr.strip()}")
    parsed = json.loads(res.stdout)
    if "error" in parsed:
        raise RuntimeError(f"iperf3 reportó error: {parsed['error']}")
    (run_dir / "iperf.json").write_text(res.stdout, encoding="utf-8")

    cpu_after = snapshot_cpu(CONTAINERS_TCP)
    elapsed_s = time.monotonic() - t0

    meta = {
        "experimento": "t4-perdida",
        "serie": serie,
        "corrida": corrida,
        "semilla": seed,
        "inicio_utc": t_start_iso,
        "fin_utc": dt.datetime.now(dt.timezone.utc).isoformat(),
        "duracion_real_s": round(elapsed_s, 3),
        "params": params,
        "archivo_datos": "iperf.json",
        "cpu_delta": diff_cpu(cpu_before, cpu_after),
        "tc": {
            "r_wan": read_tc_state("r_wan"),
            "r_bn": read_tc_state("r_bn"),
        },
    }
    meta_path.write_text(json.dumps(meta, indent=2), encoding="utf-8")
    print(f"[ OK ] t4-perdida/{serie}/{corrida} ({elapsed_s:.1f} s)", flush=True)


def run(args: argparse.Namespace) -> int:
    if getattr(args, "rapido", False):
        args.reps = 1
        args.duracion = 6
        args.omit = 2
        if args.out == "results/t4-perdida":
            args.out = "results/t4-perdida-verificacion"

    check_containers_running()
    out_root = Path(args.out)
    tasks = build_tasks(args)

    order_rng = random.Random(seed_from_name(f"t4-perdida-order-{len(tasks)}"))
    order_rng.shuffle(tasks)

    print(
        f"Iniciando t4-perdida: {len(tasks)} corridas en {out_root} "
        f"(reps={args.reps}, duracion={args.duracion}s)"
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
    print(f"Finalizado t4-perdida. Corridas con error: {failures}/{len(tasks)}")
    return 0 if failures == 0 else 2


def add_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--reps", type=int, default=3, help="Repeticiones por punto (default: 3)")
    parser.add_argument("--duracion", type=int, default=30, help="Duración efectiva en s (default: 30)")
    parser.add_argument("--omit", type=int, default=5, help="Segundos omitidos -O (default: 5)")
    parser.add_argument("--out", default="results/t4-perdida", help="Directorio de salida")
    parser.add_argument(
        "--rapido",
        action="store_true",
        help="Modo verificación rápida: reps=1, duracion=6s, omit=2s, out=results/t4-perdida-verificacion",
    )


def main() -> int:
    parser = argparse.ArgumentParser(description="Runner T4: Pérdida aleatoria")
    add_arguments(parser)
    return run(parser.parse_args())


if __name__ == "__main__":
    raise SystemExit(main())
