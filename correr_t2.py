#!/usr/bin/env python3
"""Runner del experimento T2: Ventana y BDP (t2-ventana)."""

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
COLA_SCRIPT = Path(__file__).resolve().parent / "config" / "cola.py"


def bdp_bytes(rate_mbit: float, rtt_ms: float) -> int:
    return int(round((rate_mbit * 1e6 / 8.0) * (rtt_ms / 1000.0)))


def ensure_tcp_window_sysctls() -> dict[str, dict[str, str]]:
    """Configura límites de buffers TCP (hasta 4 MB) en cli y srv y reporta valores efectivos."""
    desired = {
        "net.ipv4.tcp_rmem": "4096 131072 4194304",
        "net.ipv4.tcp_wmem": "4096 16384 4194304",
        "net.core.rmem_max": "4194304",
        "net.core.wmem_max": "4194304",
    }
    effective: dict[str, dict[str, str]] = {}
    for container in ("cli", "srv"):
        effective[container] = {}
        for key, val in desired.items():
            docker_exec(container, ["sysctl", "-w", f"{key}={val}"], timeout=10)
            res = docker_exec(container, ["sysctl", "-n", key], timeout=10)
            eff_val = res.stdout.strip() if res.returncode == 0 else "desconocido"
            effective[container][key] = eff_val
            if key in ("net.core.rmem_max", "net.core.wmem_max"):
                try:
                    if int(eff_val) < 2_097_152:
                        print(
                            f"[WARN] {container}: {key}={eff_val} (< 2 MB). "
                            f"Si el kernel no permite modificarlo en contenedor, ejecutá en el host: "
                            f"sudo sysctl -w {key}=4194304",
                            file=sys.stderr,
                        )
                except ValueError:
                    pass
    return effective


def build_tasks(args: argparse.Namespace) -> list[dict[str, Any]]:
    tasks: list[dict[str, Any]] = []
    selected = set(args.series)
    algs = ["reno", "cubic", "bbr"]

    if "fija" in selected:
        windows_kb = [32, 64, 128, 256, 512, 1024]
        rtts_ms = [10, 20, 50, 100, 200]
        for w_kb in windows_kb:
            for rtt_ms in rtts_ms:
                bdp = bdp_bytes(RATE_MBIT, rtt_ms)
                buf = max(2_097_152, 4 * bdp)
                for alg in algs:
                    for rep in range(1, args.reps + 1):
                        tasks.append(
                            {
                                "serie": "fija",
                                "corrida": f"w{w_kb}k_rtt{rtt_ms}_{alg}_r{rep}",
                                "params": {
                                    "rate_mbit": RATE_MBIT,
                                    "window_kb": w_kb,
                                    "rtt_ms": float(rtt_ms),
                                    "bdp_bytes": bdp,
                                    "buffer_bytes": buf,
                                    "alg": alg,
                                    "omit_s": args.omit_fija,
                                    "duration_s": args.duracion_fija,
                                    "rep": rep,
                                },
                            }
                        )

    if "libre" in selected:
        for rtt_ms in (20, 100):
            bdp = bdp_bytes(RATE_MBIT, rtt_ms)
            for alg in algs:
                for rep in range(1, args.reps + 1):
                    tasks.append(
                        {
                            "serie": "libre",
                            "corrida": f"rtt{rtt_ms}_{alg}_r{rep}",
                            "params": {
                                "rate_mbit": RATE_MBIT,
                                "rtt_ms": float(rtt_ms),
                                "bdp_bytes": bdp,
                                "buffer_bytes": bdp,
                                "alg": alg,
                                "omit_s": args.omit_libre,
                                "duration_s": args.duracion_libre,
                                "rep": rep,
                            },
                        }
                    )

    return tasks


def execute_task(
    task: dict[str, Any],
    out_root: Path,
    sysctls_info: dict[str, dict[str, str]],
) -> None:
    serie = task["serie"]
    corrida = task["corrida"]
    params = task["params"]
    run_dir = out_root / serie / corrida
    meta_path = run_dir / "meta.json"

    if meta_path.is_file():
        print(f"[SKIP] {serie}/{corrida} (meta.json ya existe)")
        return

    run_dir.mkdir(parents=True, exist_ok=True)
    seed = seed_from_name(f"t2-ventana/{serie}/{corrida}")
    t_start_iso = dt.datetime.now(dt.timezone.utc).isoformat()
    t0 = time.monotonic()

    print(f"[RUN ] t2-ventana/{serie}/{corrida} ...", flush=True)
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
        "-O",
        str(params["omit_s"]),
        "-t",
        str(params["duration_s"]),
        "-J",
        "--get-server-output",
    ]
    if serie == "fija":
        cmd.extend(["-w", f"{params['window_kb']}K"])

    cola_proc: subprocess.Popen[str] | None = None
    cola_file: str | None = None
    try:
        if serie == "libre":
            cola_path = run_dir / "cola.jsonl"
            cola_file = "cola.jsonl"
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

        res = docker_exec("cli", cmd, timeout=params["omit_s"] + params["duration_s"] + 45)
        if res.returncode != 0:
            raise RuntimeError(f"iperf3 falló (rc={res.returncode}): {res.stderr.strip()}")
        parsed = json.loads(res.stdout)
        if "error" in parsed:
            raise RuntimeError(f"iperf3 reportó error: {parsed['error']}")
        (run_dir / "iperf.json").write_text(res.stdout, encoding="utf-8")
    finally:
        if cola_proc is not None:
            cola_proc.terminate()
            try:
                cola_proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                cola_proc.kill()

    cpu_after = snapshot_cpu(CONTAINERS_TCP)
    elapsed_s = time.monotonic() - t0

    meta = {
        "experimento": "t2-ventana",
        "serie": serie,
        "corrida": corrida,
        "semilla": seed,
        "inicio_utc": t_start_iso,
        "fin_utc": dt.datetime.now(dt.timezone.utc).isoformat(),
        "duracion_real_s": round(elapsed_s, 3),
        "params": params,
        "archivo_datos": "iperf.json",
        "archivo_cola": cola_file,
        "sysctls": sysctls_info,
        "cpu_delta": diff_cpu(cpu_before, cpu_after),
        "tc": {
            "r_wan": read_tc_state("r_wan"),
            "r_bn": read_tc_state("r_bn"),
        },
    }
    meta_path.write_text(json.dumps(meta, indent=2), encoding="utf-8")
    print(f"[ OK ] t2-ventana/{serie}/{corrida} ({elapsed_s:.1f} s)", flush=True)


def run(args: argparse.Namespace) -> int:
    if getattr(args, "rapido", False):
        args.reps = 1
        args.duracion_fija = 4
        args.omit_fija = 2
        args.duracion_libre = 5
        args.omit_libre = 2
        if args.out == "results/t2-ventana":
            args.out = "results/t2-ventana-verificacion"

    check_containers_running()
    sysctls_info = ensure_tcp_window_sysctls()
    out_root = Path(args.out)
    tasks = build_tasks(args)

    order_rng = random.Random(seed_from_name(f"t2-ventana-order-{len(tasks)}"))
    order_rng.shuffle(tasks)

    print(
        f"Iniciando t2-ventana: {len(tasks)} corridas en {out_root} "
        f"(series={','.join(args.series)}, reps={args.reps})"
    )

    failures = 0
    for idx, task in enumerate(tasks, 1):
        try:
            execute_task(task, out_root, sysctls_info)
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
    print(f"Finalizado t2-ventana. Corridas con error: {failures}/{len(tasks)}")
    return 0 if failures == 0 else 2


def add_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--reps", type=int, default=3, help="Repeticiones por punto (default: 3)")
    parser.add_argument("--duracion-fija", type=int, default=10, help="Duración serie fija en s (default: 10)")
    parser.add_argument("--omit-fija", type=int, default=3, help="Omit -O serie fija en s (default: 3)")
    parser.add_argument("--duracion-libre", type=int, default=20, help="Duración serie libre en s (default: 20)")
    parser.add_argument("--omit-libre", type=int, default=5, help="Omit -O serie libre en s (default: 5)")
    parser.add_argument(
        "--series",
        nargs="+",
        choices=("fija", "libre"),
        default=["fija", "libre"],
        help="Series a ejecutar",
    )
    parser.add_argument("--out", default="results/t2-ventana", help="Directorio de salida")
    parser.add_argument(
        "--rapido",
        action="store_true",
        help="Modo verificación rápida: reps=1, duraciones acotadas, out=results/t2-ventana-verificacion",
    )


def main() -> int:
    parser = argparse.ArgumentParser(description="Runner T2: Ventana y BDP")
    add_arguments(parser)
    return run(parser.parse_args())


if __name__ == "__main__":
    raise SystemExit(main())
