#!/usr/bin/env python3
"""Runner del experimento T5: Equidad (t5-equidad)."""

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
RTT_BASE_MS = 20.0
BDP_20MS = int(round((RATE_MBIT * 1e6 / 8.0) * (RTT_BASE_MS / 1000.0)))  # 250_000 B


def ensure_dual_iperf_servers() -> None:
    """Verifica que srv escuche iperf3 en los puertos 5201 y 5202; levanta 5202 si falta."""
    res = docker_exec("srv", ["ss", "-tln"], timeout=10)
    listening = res.stdout if res.returncode == 0 else ""
    if ":5201" not in listening:
        raise RuntimeError("iperf3 -s no está escuchando en el puerto 5201 dentro de srv.")
    if ":5202" not in listening:
        print("[INFO] Levantando servidor iperf3 secundario en srv:5202 ...", flush=True)
        res2 = docker_exec("srv", ["iperf3", "-s", "-p", "5202", "-J", "-D"], timeout=10)
        if res2.returncode != 0:
            raise RuntimeError(f"No se pudo iniciar iperf3 -s en 5202: {res2.stderr.strip()}")
        time.sleep(0.5)


def configure_netem_dual(
    rtt1_ms: float,
    rtt2_ms: float,
    port1: int = 5201,
    port2: int = 5202,
    limit: int = 100000,
) -> None:
    cmd = [
        "/config/tc.sh",
        "netem-dual",
        "--rtt1",
        f"{rtt1_ms}",
        "--rtt2",
        f"{rtt2_ms}",
        "--port1",
        str(port1),
        "--port2",
        str(port2),
        "--limit",
        str(limit),
    ]
    res = docker_exec("r_wan", cmd, timeout=15)
    if res.returncode != 0:
        raise RuntimeError(f"Error configurando netem-dual en r_wan: {res.stderr.strip()}")


def build_tasks(args: argparse.Namespace) -> list[dict[str, Any]]:
    tasks: list[dict[str, Any]] = []
    selected = set(args.series)
    algs = ["reno", "cubic", "bbr"]

    # Serie (a): Intra-protocolo
    if "intra" in selected:
        for n_flows in (2, 4, 8):
            for alg in algs:
                for rep in range(1, args.reps + 1):
                    tasks.append(
                        {
                            "serie": "intra",
                            "corrida": f"n{n_flows}_{alg}_r{rep}",
                            "params": {
                                "rate_mbit": RATE_MBIT,
                                "rtt_ms": RTT_BASE_MS,
                                "buffer_bytes": BDP_20MS,
                                "n_flows": n_flows,
                                "alg": alg,
                                "omit_s": args.omit,
                                "duration_s": args.duracion,
                                "rep": rep,
                            },
                        }
                    )

    # Serie (b): Sesgo por RTT (2 flujos del mismo algoritmo en puertos 5201 y 5202)
    if "rtt" in selected:
        for rtt2_ms in (40, 80, 160):
            for alg in algs:
                for rep in range(1, args.reps + 1):
                    tasks.append(
                        {
                            "serie": "rtt",
                            "corrida": f"rtt20_vs_{rtt2_ms}_{alg}_r{rep}",
                            "params": {
                                "rate_mbit": RATE_MBIT,
                                "rtt1_ms": RTT_BASE_MS,
                                "rtt2_ms": float(rtt2_ms),
                                "port1": 5201,
                                "port2": 5202,
                                "buffer_bytes": BDP_20MS,
                                "alg": alg,
                                "omit_s": args.omit,
                                "duration_s": args.duracion,
                                "rep": rep,
                            },
                        }
                    )

    # Serie (c): Inter-protocolo (2 flujos de algoritmos distintos en puertos 5201 y 5202)
    if "inter" in selected:
        pairs = [("cubic", "reno"), ("bbr", "cubic"), ("bbr", "reno")]
        for alg1, alg2 in pairs:
            for b in (0.25, 1.0, 4.0):
                b_tag = str(b).replace(".", "p")
                buf = int(round(b * BDP_20MS))
                for rep in range(1, args.reps + 1):
                    tasks.append(
                        {
                            "serie": "inter",
                            "corrida": f"{alg1}_vs_{alg2}_b{b_tag}_r{rep}",
                            "params": {
                                "rate_mbit": RATE_MBIT,
                                "rtt_ms": RTT_BASE_MS,
                                "b_ratio": b,
                                "buffer_bytes": buf,
                                "alg1": alg1,
                                "alg2": alg2,
                                "port1": 5201,
                                "port2": 5202,
                                "omit_s": args.omit,
                                "duration_s": args.duracion,
                                "rep": rep,
                            },
                        }
                    )

    return tasks


def run_dual_iperf(
    alg1: str,
    alg2: str,
    port1: int,
    port2: int,
    omit_s: int,
    duration_s: int,
    run_dir: Path,
) -> list[str]:
    timeout = omit_s + duration_s + 50
    cmd1 = [
        "docker",
        "exec",
        "cli",
        "iperf3",
        "-c",
        IP_SRV,
        "-p",
        str(port1),
        "-R",
        "-C",
        alg1,
        "-O",
        str(omit_s),
        "-t",
        str(duration_s),
        "-J",
        "--get-server-output",
    ]
    cmd2 = [
        "docker",
        "exec",
        "cli",
        "iperf3",
        "-c",
        IP_SRV,
        "-p",
        str(port2),
        "-R",
        "-C",
        alg2,
        "-O",
        str(omit_s),
        "-t",
        str(duration_s),
        "-J",
        "--get-server-output",
    ]
    p1 = subprocess.Popen(cmd1, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    p2 = subprocess.Popen(cmd2, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    try:
        out1, err1 = p1.communicate(timeout=timeout)
        out2, err2 = p2.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        p1.kill()
        p2.kill()
        raise RuntimeError("Timeout ejecutando los dos flujos iperf3 en paralelo.")

    if p1.returncode != 0:
        raise RuntimeError(f"iperf3 flujo 1 (puerto {port1}) falló (rc={p1.returncode}): {err1.strip()}")
    if p2.returncode != 0:
        raise RuntimeError(f"iperf3 flujo 2 (puerto {port2}) falló (rc={p2.returncode}): {err2.strip()}")

    j1 = json.loads(out1)
    j2 = json.loads(out2)
    if "error" in j1:
        raise RuntimeError(f"iperf3 flujo 1 reportó error: {j1['error']}")
    if "error" in j2:
        raise RuntimeError(f"iperf3 flujo 2 reportó error: {j2['error']}")

    (run_dir / "iperf_f1.json").write_text(out1, encoding="utf-8")
    (run_dir / "iperf_f2.json").write_text(out2, encoding="utf-8")
    return ["iperf_f1.json", "iperf_f2.json"]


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
    seed = seed_from_name(f"t5-equidad/{serie}/{corrida}")
    t_start_iso = dt.datetime.now(dt.timezone.utc).isoformat()
    t0 = time.monotonic()

    print(f"[RUN ] t5-equidad/{serie}/{corrida} ...", flush=True)
    reset_network()

    cpu_before = snapshot_cpu(CONTAINERS_TCP)

    if serie == "intra":
        configure_netem(rtt_ms=params["rtt_ms"], limit=100000)
        configure_tbf(rate_mbit=params["rate_mbit"], limit_bytes=params["buffer_bytes"])
        cmd = [
            "iperf3",
            "-c",
            IP_SRV,
            "-p",
            "5201",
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
        res = docker_exec("cli", cmd, timeout=params["omit_s"] + params["duration_s"] + 50)
        if res.returncode != 0:
            raise RuntimeError(f"iperf3 falló (rc={res.returncode}): {res.stderr.strip()}")
        parsed = json.loads(res.stdout)
        if "error" in parsed:
            raise RuntimeError(f"iperf3 reportó error: {parsed['error']}")
        (run_dir / "iperf.json").write_text(res.stdout, encoding="utf-8")
        data_files: Any = "iperf.json"

    elif serie == "rtt":
        configure_netem_dual(
            rtt1_ms=params["rtt1_ms"],
            rtt2_ms=params["rtt2_ms"],
            port1=params["port1"],
            port2=params["port2"],
            limit=100000,
        )
        configure_tbf(rate_mbit=params["rate_mbit"], limit_bytes=params["buffer_bytes"])
        data_files = run_dual_iperf(
            alg1=params["alg"],
            alg2=params["alg"],
            port1=params["port1"],
            port2=params["port2"],
            omit_s=params["omit_s"],
            duration_s=params["duration_s"],
            run_dir=run_dir,
        )

    elif serie == "inter":
        configure_netem(rtt_ms=params["rtt_ms"], limit=100000)
        configure_tbf(rate_mbit=params["rate_mbit"], limit_bytes=params["buffer_bytes"])
        data_files = run_dual_iperf(
            alg1=params["alg1"],
            alg2=params["alg2"],
            port1=params["port1"],
            port2=params["port2"],
            omit_s=params["omit_s"],
            duration_s=params["duration_s"],
            run_dir=run_dir,
        )

    else:
        raise ValueError(f"Serie desconocida: {serie}")

    cpu_after = snapshot_cpu(CONTAINERS_TCP)
    elapsed_s = time.monotonic() - t0

    meta = {
        "experimento": "t5-equidad",
        "serie": serie,
        "corrida": corrida,
        "semilla": seed,
        "inicio_utc": t_start_iso,
        "fin_utc": dt.datetime.now(dt.timezone.utc).isoformat(),
        "duracion_real_s": round(elapsed_s, 3),
        "params": params,
        "archivo_datos": data_files,
        "cpu_delta": diff_cpu(cpu_before, cpu_after),
        "tc": {
            "r_wan": read_tc_state("r_wan"),
            "r_bn": read_tc_state("r_bn"),
        },
    }
    meta_path.write_text(json.dumps(meta, indent=2), encoding="utf-8")
    print(f"[ OK ] t5-equidad/{serie}/{corrida} ({elapsed_s:.1f} s)", flush=True)


def run(args: argparse.Namespace) -> int:
    if getattr(args, "rapido", False):
        args.reps = 1
        args.duracion = 6
        args.omit = 2
        if args.out == "results/t5-equidad":
            args.out = "results/t5-equidad-verificacion"

    check_containers_running()
    ensure_dual_iperf_servers()
    out_root = Path(args.out)
    tasks = build_tasks(args)

    order_rng = random.Random(seed_from_name(f"t5-equidad-order-{len(tasks)}"))
    order_rng.shuffle(tasks)

    print(
        f"Iniciando t5-equidad: {len(tasks)} corridas en {out_root} "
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
    print(f"Finalizado t5-equidad. Corridas con error: {failures}/{len(tasks)}")
    return 0 if failures == 0 else 2


def add_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--reps", type=int, default=3, help="Repeticiones por punto (default: 3)")
    parser.add_argument("--duracion", type=int, default=30, help="Duración efectiva en s (default: 30)")
    parser.add_argument("--omit", type=int, default=5, help="Segundos omitidos -O (default: 5)")
    parser.add_argument(
        "--series",
        nargs="+",
        choices=("intra", "rtt", "inter"),
        default=["intra", "rtt", "inter"],
        help="Series a ejecutar",
    )
    parser.add_argument("--out", default="results/t5-equidad", help="Directorio de salida")
    parser.add_argument(
        "--rapido",
        action="store_true",
        help="Modo verificación rápida: reps=1, duracion=6s, omit=2s, out=results/t5-equidad-verificacion",
    )


def main() -> int:
    parser = argparse.ArgumentParser(description="Runner T5: Equidad")
    add_arguments(parser)
    return run(parser.parse_args())


if __name__ == "__main__":
    raise SystemExit(main())
