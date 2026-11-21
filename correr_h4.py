#!/usr/bin/env python3
"""Runner del experimento H4: Tándem CPU -> enlace (h4-tandem)."""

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
    configure_netem,
    configure_tbf,
    diff_cpu,
    read_tc_state,
    reset_network,
    run_generator,
    seed_from_name,
    set_cpu_quota,
    snapshot_cpu,
    start_uvicorn,
)

ETA = 1448.0 / 1514.0
S_OVH_S = 0.00075  # Overhead de CPU por pedido del stack HTTP (0.75 ms)


def build_tasks(args: argparse.Namespace) -> list[dict[str, Any]]:
    tasks: list[dict[str, Any]] = []
    mean_d_s = args.mean_d_ms / 1000.0
    mean_s_total = mean_d_s + S_OVH_S
    eff_link_Bps = ETA * args.rate_mbit * 1e6 / 8.0

    for rho_cpu in (0.5, 0.7):
        rate_rps = rho_cpu / mean_s_total
        for rho_net in (0.5, 0.7):
            mean_r_bytes = int(round(rho_net * eff_link_Bps / rate_rps))
            rc_tag = str(rho_cpu).replace(".", "p")
            rn_tag = str(rho_net).replace(".", "p")
            for rep in range(1, args.reps + 1):
                tasks.append(
                    {
                        "serie": "tandem",
                        "corrida": f"cpu{rc_tag}_red{rn_tag}_r{rep}",
                        "params": {
                            "service_mode": "fifo",
                            "dist": "exp",
                            "r_dist": "exp",
                            "rho_cpu_cfg": rho_cpu,
                            "rho_red_cfg": rho_net,
                            "mean_d_ms": args.mean_d_ms,
                            "mean_d_s": mean_d_s,
                            "s_ovh_s": S_OVH_S,
                            "rate_rps": rate_rps,
                            "mean_r_bytes": mean_r_bytes,
                            "link_rate_mbit": args.rate_mbit,
                            "link_buffer_bytes": 2_097_152,
                            "rtt_ms": 2.0,
                            "warmup_s": args.warmup,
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
    seed = seed_from_name(f"h4-tandem/{serie}/{corrida}")
    t_start_iso = dt.datetime.now(dt.timezone.utc).isoformat()
    t0 = time.monotonic()

    print(f"[RUN ] h4-tandem/{serie}/{corrida} ...", flush=True)
    reset_network()
    configure_netem(rtt_ms=params["rtt_ms"], limit=100000)
    configure_tbf(rate_mbit=params["link_rate_mbit"], limit_bytes=params["link_buffer_bytes"])

    cpu_before = snapshot_cpu(CONTAINERS_HTTP)

    gen_args = [
        "--url",
        f"http://{IP_API1}:8000/t",
        "--mode",
        "open",
        "--rate",
        f"{params['rate_rps']:.6f}",
        "--warmup",
        f"{params['warmup_s']}",
        "--duration",
        f"{params['duration_s']}",
        "--dist",
        "exp",
        "--mean-d",
        f"{params['mean_d_s']:.6f}",
        "--r-dist",
        "exp",
        "--mean-r",
        str(params["mean_r_bytes"]),
        "--seed",
        str(seed),
    ]
    timeout_s = int(params["warmup_s"] + params["duration_s"] + 90)
    run_generator(gen_args, run_dir / "pedidos.csv", timeout_s=timeout_s)

    cpu_after = snapshot_cpu(CONTAINERS_HTTP)
    elapsed_s = time.monotonic() - t0

    meta = {
        "experimento": "h4-tandem",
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
    print(f"[ OK ] h4-tandem/{serie}/{corrida} ({elapsed_s:.1f} s)", flush=True)


def run(args: argparse.Namespace) -> int:
    if getattr(args, "rapido", False):
        args.reps = 1
        args.duracion = 15
        args.warmup = 3
        if args.out == "results/h4-tandem":
            args.out = "results/h4-tandem-verificacion"

    check_http_containers(CONTAINERS_HTTP)
    set_cpu_quota("api1", 100.0, period_us=10000)
    start_uvicorn("api1", IP_API1, mode="fifo", server_id="api1")

    out_root = Path(args.out)
    tasks = build_tasks(args)

    order_rng = random.Random(seed_from_name(f"h4-tandem-order-{len(tasks)}"))
    order_rng.shuffle(tasks)

    print(
        f"Iniciando h4-tandem: {len(tasks)} corridas en {out_root} "
        f"(rate={args.rate_mbit} Mbit/s, reps={args.reps}, duracion={args.duracion}s)"
    )

    failures = 0
    try:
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
    finally:
        reset_network()

    print(f"Finalizado h4-tandem. Corridas con error: {failures}/{len(tasks)}")
    return 0 if failures == 0 else 2


def add_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--reps", type=int, default=2, help="Repeticiones por punto (default: 2)")
    parser.add_argument("--duracion", type=float, default=120.0, help="Duración efectiva en s (default: 120)")
    parser.add_argument("--warmup", type=float, default=10.0, help="Calentamiento en s (default: 10)")
    parser.add_argument("--mean-d-ms", type=float, default=10.0, help="Demanda media E[D] en ms (default: 10)")
    parser.add_argument("--rate-mbit", type=float, default=25.0, help="Capacidad tbf del enlace en Mbit/s (default: 25)")
    parser.add_argument("--out", default="results/h4-tandem", help="Directorio de salida")
    parser.add_argument(
        "--rapido",
        action="store_true",
        help="Modo verificación rápida: reps=1, duracion=15s, warmup=3s, out=results/h4-tandem-verificacion",
    )


def main() -> int:
    parser = argparse.ArgumentParser(description="Runner H4: Tándem CPU -> enlace")
    add_arguments(parser)
    return run(parser.parse_args())


if __name__ == "__main__":
    raise SystemExit(main())
