#!/usr/bin/env python3
"""Runner del experimento H5: Balanceo con HAProxy (h5-balanceo, K=2 en host de 4 núcleos)."""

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
    CONTAINERS_HTTP_LB,
    IP_API1,
    IP_API2,
    IP_LB,
    check_http_containers,
    configure_haproxy,
    diff_cpu,
    read_tc_state,
    reset_network,
    run_generator,
    seed_from_name,
    set_cpu_quota,
    snapshot_cpu,
    start_uvicorn,
)

K_SERVERS = 2
S_OVH_S = 0.00075  # Overhead de CPU por pedido del stack HTTP (0.75 ms)
POLICIES = ("random", "roundrobin", "leastconn", "random2", "central")


def build_tasks(args: argparse.Namespace) -> list[dict[str, Any]]:
    tasks: list[dict[str, Any]] = []
    mean_d_s = args.mean_d_ms / 1000.0
    mean_s_total = mean_d_s + S_OVH_S
    for rho in (0.6, 0.9):
        rho_tag = str(rho).replace(".", "p")
        rate_rps = K_SERVERS * rho / mean_s_total
        for policy in args.policies:
            for rep in range(1, args.reps + 1):
                tasks.append(
                    {
                        "serie": f"k{K_SERVERS}",
                        "corrida": f"{policy}_rho{rho_tag}_r{rep}",
                        "params": {
                            "k_servers": K_SERVERS,
                            "policy": policy,
                            "service_mode": "fifo",
                            "dist": "exp",
                            "rho_cfg": rho,
                            "mean_d_ms": args.mean_d_ms,
                            "mean_d_s": mean_d_s,
                            "s_ovh_s": S_OVH_S,
                            "rate_rps": rate_rps,
                            "r_bytes": 64,
                            "warmup_s": args.warmup,
                            "duration_s": args.duracion,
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
    seed = seed_from_name(f"h5-balanceo/{serie}/{corrida}")
    t_start_iso = dt.datetime.now(dt.timezone.utc).isoformat()
    t0 = time.monotonic()

    print(f"[RUN ] h5-balanceo/{serie}/{corrida} ...", flush=True)

    if current_state.get("policy") != params["policy"]:
        configure_haproxy(params["policy"])
        current_state["policy"] = params["policy"]

    cpu_before = snapshot_cpu(CONTAINERS_HTTP_LB)

    gen_args = [
        "--url",
        f"http://{IP_LB}:8000/t",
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
        "fixed",
        "--mean-r",
        str(params["r_bytes"]),
        "--seed",
        str(seed),
    ]
    timeout_s = int(params["warmup_s"] + params["duration_s"] + 90)
    run_generator(gen_args, run_dir / "pedidos.csv", timeout_s=timeout_s)

    cpu_after = snapshot_cpu(CONTAINERS_HTTP_LB)
    elapsed_s = time.monotonic() - t0

    meta = {
        "experimento": "h5-balanceo",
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
    print(f"[ OK ] h5-balanceo/{serie}/{corrida} ({elapsed_s:.1f} s)", flush=True)


def run(args: argparse.Namespace) -> int:
    if getattr(args, "rapido", False):
        args.reps = 1
        args.duracion = 15
        args.warmup = 3
        if args.out == "results/h5-balanceo":
            args.out = "results/h5-balanceo-verificacion"

    check_http_containers(CONTAINERS_HTTP_LB)
    reset_network()
    for api_c, api_ip in (("api1", IP_API1), ("api2", IP_API2)):
        set_cpu_quota(api_c, 100.0, period_us=10000)
        start_uvicorn(api_c, api_ip, mode="fifo", server_id=api_c)

    out_root = Path(args.out)
    tasks = build_tasks(args)

    order_rng = random.Random(seed_from_name(f"h5-balanceo-order-{len(tasks)}"))
    order_rng.shuffle(tasks)

    print(
        f"Iniciando h5-balanceo (K={K_SERVERS}): {len(tasks)} corridas en {out_root} "
        f"(políticas={','.join(args.policies)}, reps={args.reps}, duracion={args.duracion}s)"
    )

    current_state: dict[str, Any] = {}
    failures = 0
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

    print(f"Finalizado h5-balanceo. Corridas con error: {failures}/{len(tasks)}")
    return 0 if failures == 0 else 2


def add_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--reps", type=int, default=2, help="Repeticiones por punto (default: 2)")
    parser.add_argument("--duracion", type=float, default=120.0, help="Duración efectiva en s (default: 120)")
    parser.add_argument("--warmup", type=float, default=10.0, help="Calentamiento en s (default: 10)")
    parser.add_argument("--mean-d-ms", type=float, default=10.0, help="Demanda media E[D] en ms (default: 10)")
    parser.add_argument(
        "--policies",
        nargs="+",
        choices=POLICIES,
        default=list(POLICIES),
        help="Políticas HAProxy a evaluar",
    )
    parser.add_argument("--out", default="results/h5-balanceo", help="Directorio de salida")
    parser.add_argument(
        "--rapido",
        action="store_true",
        help="Modo verificación rápida: reps=1, duracion=15s, warmup=3s, out=results/h5-balanceo-verificacion",
    )


def main() -> int:
    parser = argparse.ArgumentParser(description="Runner H5: Balanceo con HAProxy")
    add_arguments(parser)
    return run(parser.parse_args())


if __name__ == "__main__":
    raise SystemExit(main())
