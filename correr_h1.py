#!/usr/bin/env python3
"""Runner del experimento H1: Caracterización del servicio (h1-caracterizacion)."""

from __future__ import annotations

import argparse
import datetime as dt
import json
import random
import sys
import time
from pathlib import Path
from typing import Any

from correr_http import (
    CONTAINERS_HTTP,
    IP_API1,
    check_http_containers,
    diff_cpu,
    read_tc_state,
    reset_network,
    run_generator,
    seed_from_name,
    set_cpu_quota,
    snapshot_cpu,
    start_uvicorn,
)


def build_tasks(args: argparse.Namespace) -> list[dict[str, Any]]:
    tasks: list[dict[str, Any]] = []
    selected = set(args.series)

    # Serie 1: Demanda D en {0, 1, 2, 5, 10, 20} ms x {fifo, ps} con cupo 100%
    if "demanda" in selected:
        for mode in ("fifo", "ps"):
            for d_ms in (0, 1, 2, 5, 10, 20):
                for rep in range(1, args.reps + 1):
                    tasks.append(
                        {
                            "serie": "demanda",
                            "corrida": f"{mode}_d{d_ms}ms_r{rep}",
                            "params": {
                                "service_mode": mode,
                                "d_ms": float(d_ms),
                                "mean_d_s": float(d_ms) / 1000.0,
                                "r_bytes": 64,
                                "cpu_quota_pct": 100.0,
                                "count": args.count,
                                "rep": rep,
                            },
                        }
                    )

    # Serie 2: Cupo de CPU en {100, 50, 25}% con D = 10 ms en modo FIFO
    if "cupo" in selected:
        for quota_pct in (100, 50, 25):
            for rep in range(1, args.reps + 1):
                tasks.append(
                    {
                        "serie": "cupo",
                        "corrida": f"fifo_d10ms_q{quota_pct}_r{rep}",
                        "params": {
                            "service_mode": "fifo",
                            "d_ms": 10.0,
                            "mean_d_s": 0.010,
                            "r_bytes": 64,
                            "cpu_quota_pct": float(quota_pct),
                            "count": args.count,
                            "rep": rep,
                        },
                    }
                )

    return tasks


def execute_task(task: dict[str, Any], out_root: Path, current_state: dict[str, Any]) -> None:
    serie = task["serie"]
    corrida = task["corrida"]
    params = task["params"]
    run_dir = out_root / serie / corrida
    meta_path = run_dir / "meta.json"

    if meta_path.is_file():
        print(f"[SKIP] {serie}/{corrida} (meta.json ya existe)")
        return

    run_dir.mkdir(parents=True, exist_ok=True)
    seed = seed_from_name(f"h1-caracterizacion/{serie}/{corrida}")
    t_start_iso = dt.datetime.now(dt.timezone.utc).isoformat()
    t0 = time.monotonic()

    print(f"[RUN ] h1-caracterizacion/{serie}/{corrida} ...", flush=True)

    # Ajustar cupo de CPU y modo del servicio solo si cambió
    if current_state.get("quota") != params["cpu_quota_pct"]:
        set_cpu_quota("api1", params["cpu_quota_pct"], period_us=10000)
        current_state["quota"] = params["cpu_quota_pct"]

    if current_state.get("mode") != params["service_mode"]:
        start_uvicorn("api1", IP_API1, mode=params["service_mode"], server_id="api1")
        current_state["mode"] = params["service_mode"]

    cpu_before = snapshot_cpu(CONTAINERS_HTTP)

    gen_args = [
        "--url",
        f"http://{IP_API1}:8000/t",
        "--mode",
        "closed",
        "--count",
        str(params["count"]),
        "--dist",
        "det",
        "--mean-d",
        f"{params['mean_d_s']:.6f}",
        "--r-dist",
        "fixed",
        "--mean-r",
        str(params["r_bytes"]),
        "--seed",
        str(seed),
    ]
    est_s = max(30, int(params["count"] * max(0.005, params["mean_d_s"]) * (100.0 / params["cpu_quota_pct"]) * 3 + 30))
    run_generator(gen_args, run_dir / "pedidos.csv", timeout_s=est_s)

    cpu_after = snapshot_cpu(CONTAINERS_HTTP)
    elapsed_s = time.monotonic() - t0

    meta = {
        "experimento": "h1-caracterizacion",
        "serie": serie,
        "corrida": corrida,
        "semilla": seed,
        "inicio_utc": t_start_iso,
        "fin_utc": dt.datetime.now(dt.timezone.utc).isoformat(),
        "duracion_real_s": round(elapsed_s, 3),
        "params": params,
        "archivo_datos": "pedidos.csv",
        "cpu_delta": diff_cpu(cpu_before, cpu_after),
        "tc": {"r_wan": read_tc_state("r_wan"), "r_bn": read_tc_state("r_bn")},
    }
    meta_path.write_text(json.dumps(meta, indent=2), encoding="utf-8")
    print(f"[ OK ] h1-caracterizacion/{serie}/{corrida} ({elapsed_s:.1f} s)", flush=True)


def run(args: argparse.Namespace) -> int:
    if getattr(args, "rapido", False):
        args.reps = 1
        args.count = 40
        if args.out == "results/h1-caracterizacion":
            args.out = "results/h1-caracterizacion-verificacion"

    check_http_containers(CONTAINERS_HTTP)
    reset_network()
    out_root = Path(args.out)
    tasks = build_tasks(args)

    order_rng = random.Random(seed_from_name(f"h1-caracterizacion-order-{len(tasks)}"))
    order_rng.shuffle(tasks)

    print(
        f"Iniciando h1-caracterizacion: {len(tasks)} corridas en {out_root} "
        f"(series={','.join(args.series)}, reps={args.reps}, count={args.count})"
    )

    current_state: dict[str, Any] = {}
    failures = 0
    try:
        for idx, task in enumerate(tasks, 1):
            try:
                execute_task(task, out_root, current_state)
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
    finally:
        set_cpu_quota("api1", 100.0, period_us=10000)
        reset_network()

    print(f"Finalizado h1-caracterizacion. Corridas con error: {failures}/{len(tasks)}")
    return 0 if failures == 0 else 2


def add_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--reps", type=int, default=3, help="Repeticiones por punto (default: 3)")
    parser.add_argument("--count", type=int, default=200, help="Pedidos secuenciales por corrida (default: 200)")
    parser.add_argument(
        "--series",
        nargs="+",
        choices=("demanda", "cupo"),
        default=["demanda", "cupo"],
        help="Series a ejecutar",
    )
    parser.add_argument("--out", default="results/h1-caracterizacion", help="Directorio de salida")
    parser.add_argument(
        "--rapido",
        action="store_true",
        help="Modo verificación rápida: reps=1, count=40, out=results/h1-caracterizacion-verificacion",
    )


def main() -> int:
    parser = argparse.ArgumentParser(description="Runner H1: Caracterización del servicio")
    add_arguments(parser)
    return run(parser.parse_args())


if __name__ == "__main__":
    raise SystemExit(main())
