#!/usr/bin/env python3
"""Runner de experimentos Parte 1: TCP (Etapa 1: t1-calibracion)."""

from __future__ import annotations

import argparse
import datetime as dt
import json
import random
import subprocess
import sys
import time
import zlib
from pathlib import Path
from typing import Any

CONTAINERS_TCP = ("r_wan", "r_bn", "cli", "srv")
IP_SRV = "198.18.3.10"


def seed_from_name(name: str) -> int:
    """Semilla determinista derivada del nombre (nunca usar hash() de Python)."""
    return zlib.crc32(name.encode("utf-8")) & 0xFFFFFFFF


def run_cmd(cmd: list[str], timeout: int = 120) -> subprocess.CompletedProcess[str]:
    return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, check=False)


def docker_exec(container: str, args: list[str], timeout: int = 120) -> subprocess.CompletedProcess[str]:
    return run_cmd(["docker", "exec", container, *args], timeout=timeout)


def get_container_id(container: str) -> str | None:
    res = run_cmd(["docker", "inspect", "--format", "{{.Id}}", container], timeout=10)
    if res.returncode != 0:
        return None
    cid = res.stdout.strip()
    return cid if cid else None


def resolve_cpu_stat_path(container_id: str) -> Path | None:
    """Resuelve cpu.stat en cgroups v2 (driver systemd o cgroupfs)."""
    candidates = (
        Path(f"/sys/fs/cgroup/system.slice/docker-{container_id}.scope/cpu.stat"),
        Path(f"/sys/fs/cgroup/docker/{container_id}/cpu.stat"),
    )
    for path in candidates:
        if path.is_file():
            return path
    return None


def read_cpu_stat(container: str) -> dict[str, int] | None:
    cid = get_container_id(container)
    if not cid:
        return None
    path = resolve_cpu_stat_path(cid)
    if path is None:
        return None
    stats: dict[str, int] = {}
    try:
        for line in path.read_text(encoding="utf-8").splitlines():
            parts = line.split()
            if len(parts) == 2:
                stats[parts[0]] = int(parts[1])
    except OSError:
        return None
    return stats


def snapshot_cpu(containers: tuple[str, ...]) -> dict[str, dict[str, int] | None]:
    return {c: read_cpu_stat(c) for c in containers}


def diff_cpu(
    before: dict[str, dict[str, int] | None],
    after: dict[str, dict[str, int] | None],
) -> dict[str, dict[str, int] | None]:
    delta: dict[str, dict[str, int] | None] = {}
    for c in before:
        b = before.get(c)
        a = after.get(c)
        if b is None or a is None:
            delta[c] = None
        else:
            delta[c] = {k: a[k] - b.get(k, 0) for k in a if k in b}
    return delta


def read_tc_state(container: str) -> Any:
    res = docker_exec(container, ["/config/tc.sh", "show"], timeout=15)
    if res.returncode != 0:
        return {"error": res.stderr.strip()}
    try:
        return json.loads(res.stdout)
    except json.JSONDecodeError:
        return {"raw": res.stdout.strip()}


def reset_network() -> None:
    for router in ("r_wan", "r_bn"):
        res = docker_exec(router, ["/config/tc.sh", "reset"], timeout=15)
        if res.returncode != 0:
            raise RuntimeError(f"Error limpiando tc en {router}: {res.stderr.strip()}")


def configure_netem(
    rtt_ms: float = 0.0,
    jitter_ms: float = 0.0,
    loss_pct: float = 0.0,
    limit: int = 100000,
    force_netem: bool = False,
) -> None:
    cmd = [
        "/config/tc.sh",
        "netem",
        "--rtt",
        f"{rtt_ms}",
        "--jitter",
        f"{jitter_ms}",
        "--loss",
        f"{loss_pct}",
        "--limit",
        str(limit),
    ]
    if force_netem:
        cmd.append("--force-netem")
    res = docker_exec("r_wan", cmd, timeout=15)
    if res.returncode != 0:
        raise RuntimeError(f"Error configurando netem en r_wan: {res.stderr.strip()}")


def configure_tbf(rate_mbit: float, limit_bytes: int, burst_bytes: int | None = None) -> None:
    cmd = ["/config/tc.sh", "tbf", "--rate", f"{rate_mbit}", "--limit", str(limit_bytes)]
    if burst_bytes is not None:
        cmd.extend(["--burst", str(burst_bytes)])
    res = docker_exec("r_bn", cmd, timeout=15)
    if res.returncode != 0:
        raise RuntimeError(f"Error configurando tbf en r_bn: {res.stderr.strip()}")


def check_containers_running() -> None:
    missing = []
    for c in CONTAINERS_TCP:
        res = run_cmd(["docker", "inspect", "-f", "{{.State.Running}}", c], timeout=10)
        if res.returncode != 0 or res.stdout.strip() != "true":
            missing.append(c)
    if missing:
        raise RuntimeError(
            f"Contenedores no activos: {', '.join(missing)}. "
            "Levantá el stack con: docker compose --profile tcp up -d"
        )


def build_t1_tasks(args: argparse.Namespace) -> list[dict[str, Any]]:
    tasks: list[dict[str, Any]] = []
    selected = set(args.series)

    # Serie 1: Capacidad
    if "capacidad" in selected:
        rates = [10, 25, 50, 100]
        algs = ["reno", "cubic", "bbr"]
        for c_mbit in rates:
            for alg in algs:
                for rep in range(1, args.reps + 1):
                    name = f"c{c_mbit}_{alg}_r{rep}"
                    tasks.append(
                        {
                            "serie": "capacidad",
                            "corrida": name,
                            "params": {
                                "rate_mbit": c_mbit,
                                "alg": alg,
                                "rtt_ms": 2.0,
                                "buffer_bytes": 2_097_152,
                                "omit_s": args.omit,
                                "duration_s": args.duracion,
                                "rep": rep,
                            },
                        }
                    )

    # Serie 2: RTT y jitter
    if "rtt" in selected:
        # Base sin netem
        for rep in range(1, args.reps + 1):
            tasks.append(
                {
                    "serie": "rtt",
                    "corrida": f"base_r{rep}",
                    "params": {
                        "modo": "base",
                        "rtt_ms": 0.0,
                        "jitter_ms": 0.0,
                        "pings": args.pings,
                        "ping_interval_s": args.ping_interval,
                        "rep": rep,
                    },
                }
            )
        # Barrido de RTT (jitter = 0)
        for rtt_ms in (0, 10, 50, 100, 200):
            for rep in range(1, args.reps + 1):
                tasks.append(
                    {
                        "serie": "rtt",
                        "corrida": f"rtt{rtt_ms}_j0_r{rep}",
                        "params": {
                            "modo": "netem",
                            "rtt_ms": float(rtt_ms),
                            "jitter_ms": 0.0,
                            "pings": args.pings,
                            "ping_interval_s": args.ping_interval,
                            "rep": rep,
                        },
                    }
                )
        # Barrido de jitter con RTT = 50 ms (j=0 ya cubierto arriba)
        for jitter_ms in (2, 10):
            for rep in range(1, args.reps + 1):
                tasks.append(
                    {
                        "serie": "rtt",
                        "corrida": f"rtt50_j{jitter_ms}_r{rep}",
                        "params": {
                            "modo": "netem",
                            "rtt_ms": 50.0,
                            "jitter_ms": float(jitter_ms),
                            "pings": args.pings,
                            "ping_interval_s": args.ping_interval,
                            "rep": rep,
                        },
                    }
                )

    # Serie 3: Pérdida UDP
    if "perdida" in selected:
        for loss_pct in (0.1, 1.0, 5.0):
            loss_tag = str(loss_pct).replace(".", "p")
            for rep in range(1, args.reps + 1):
                tasks.append(
                    {
                        "serie": "perdida",
                        "corrida": f"loss{loss_tag}_r{rep}",
                        "params": {
                            "loss_pct": loss_pct,
                            "rtt_ms": 2.0,
                            "udp_rate": "10M",
                            "udp_len": 1400,
                            "duration_s": args.duracion,
                            "rep": rep,
                        },
                    }
                )

    return tasks


def execute_t1_task(task: dict[str, Any], out_root: Path) -> None:
    serie = task["serie"]
    corrida = task["corrida"]
    params = task["params"]
    run_dir = out_root / serie / corrida
    meta_path = run_dir / "meta.json"

    if meta_path.is_file():
        print(f"[SKIP] {serie}/{corrida} (meta.json ya existe)")
        return

    run_dir.mkdir(parents=True, exist_ok=True)
    seed = seed_from_name(f"t1-calibracion/{serie}/{corrida}")
    t_start_iso = dt.datetime.now(dt.timezone.utc).isoformat()
    t0 = time.monotonic()

    print(f"[RUN ] {serie}/{corrida} ...", flush=True)
    reset_network()

    cpu_before = snapshot_cpu(CONTAINERS_TCP)

    if serie == "capacidad":
        configure_netem(rtt_ms=params["rtt_ms"], limit=100000)
        configure_tbf(rate_mbit=params["rate_mbit"], limit_bytes=params["buffer_bytes"])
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
        ]
        res = docker_exec("cli", cmd, timeout=params["duration_s"] + params["omit_s"] + 45)
        if res.returncode != 0:
            raise RuntimeError(f"iperf3 falló (rc={res.returncode}): {res.stderr.strip()}")
        # Validar que el JSON sea parseable y no tenga campo error
        parsed = json.loads(res.stdout)
        if "error" in parsed:
            raise RuntimeError(f"iperf3 reportó error: {parsed['error']}")
        (run_dir / "iperf.json").write_text(res.stdout, encoding="utf-8")
        data_file = "iperf.json"

    elif serie == "rtt":
        if params["modo"] == "netem":
            configure_netem(
                rtt_ms=params["rtt_ms"],
                jitter_ms=params["jitter_ms"],
                limit=100000,
                force_netem=True,
            )
        cmd = [
            "ping",
            "-c",
            str(params["pings"]),
            "-i",
            f"{params['ping_interval_s']}",
            IP_SRV,
        ]
        est_timeout = int(params["pings"] * params["ping_interval_s"] + 30)
        res = docker_exec("cli", cmd, timeout=est_timeout)
        if res.returncode != 0:
            raise RuntimeError(f"ping falló (rc={res.returncode}): {res.stderr.strip()}")
        (run_dir / "ping.txt").write_text(res.stdout, encoding="utf-8")
        data_file = "ping.txt"

    elif serie == "perdida":
        configure_netem(rtt_ms=params["rtt_ms"], loss_pct=params["loss_pct"], limit=100000)
        cmd = [
            "iperf3",
            "-c",
            IP_SRV,
            "-u",
            "-R",
            "-b",
            params["udp_rate"],
            "-l",
            str(params["udp_len"]),
            "-t",
            str(params["duration_s"]),
            "-J",
        ]
        res = docker_exec("cli", cmd, timeout=params["duration_s"] + 45)
        if res.returncode != 0:
            raise RuntimeError(f"iperf3 UDP falló (rc={res.returncode}): {res.stderr.strip()}")
        parsed = json.loads(res.stdout)
        if "error" in parsed:
            raise RuntimeError(f"iperf3 UDP reportó error: {parsed['error']}")
        (run_dir / "iperf.json").write_text(res.stdout, encoding="utf-8")
        data_file = "iperf.json"

    else:
        raise ValueError(f"Serie desconocida: {serie}")

    cpu_after = snapshot_cpu(CONTAINERS_TCP)
    elapsed_s = time.monotonic() - t0

    meta = {
        "experimento": "t1-calibracion",
        "serie": serie,
        "corrida": corrida,
        "semilla": seed,
        "inicio_utc": t_start_iso,
        "fin_utc": dt.datetime.now(dt.timezone.utc).isoformat(),
        "duracion_real_s": round(elapsed_s, 3),
        "params": params,
        "archivo_datos": data_file,
        "cpu_delta": diff_cpu(cpu_before, cpu_after),
        "tc": {
            "r_wan": read_tc_state("r_wan"),
            "r_bn": read_tc_state("r_bn"),
        },
    }
    meta_path.write_text(json.dumps(meta, indent=2), encoding="utf-8")
    print(f"[ OK ] {serie}/{corrida} ({elapsed_s:.1f} s)", flush=True)


def run_t1(args: argparse.Namespace) -> int:
    check_containers_running()
    out_root = Path(args.out)
    tasks = build_t1_tasks(args)

    # Orden aleatorio reproducible de todas las corridas
    order_rng = random.Random(seed_from_name(f"t1-calibracion-order-{len(tasks)}"))
    order_rng.shuffle(tasks)

    print(
        f"Iniciando t1-calibracion: {len(tasks)} corridas totales en {out_root} "
        f"(series={','.join(args.series)}, reps={args.reps}, duracion={args.duracion}s)"
    )

    failures = 0
    for idx, task in enumerate(tasks, 1):
        try:
            execute_t1_task(task, out_root)
        except Exception as exc:
            failures += 1
            serie = task["serie"]
            corrida = task["corrida"]
            err_dir = out_root / serie / corrida
            err_dir.mkdir(parents=True, exist_ok=True)
            (err_dir / "error.txt").write_text(f"{type(exc).__name__}: {exc}\n", encoding="utf-8")
            print(f"[ERR ] ({idx}/{len(tasks)}) {serie}/{corrida}: {exc}", file=sys.stderr, flush=True)

    reset_network()
    print(f"Finalizado t1-calibracion. Corridas con error: {failures}/{len(tasks)}")
    return 0 if failures == 0 else 2


def parse_args() -> argparse.Namespace:
    import correr_t2
    import correr_t3
    import correr_t4
    import correr_t5

    parser = argparse.ArgumentParser(description="Runner Parte 1 (TCP: T1–T5)")
    sub = parser.add_subparsers(dest="exp", required=True)

    p_t1 = sub.add_parser("t1-calibracion", help="Ejecuta el experimento T1: Calibración")
    p_t1.add_argument("--reps", type=int, default=3, help="Repeticiones por punto (default: 3)")
    p_t1.add_argument("--duracion", type=int, default=20, help="Duración iperf3 en s (default: 20)")
    p_t1.add_argument("--omit", type=int, default=5, help="Segundos omitidos -O en TCP (default: 5)")
    p_t1.add_argument("--pings", type=int, default=200, help="Cantidad de pings por corrida (default: 200)")
    p_t1.add_argument("--ping-interval", type=float, default=0.05, help="Intervalo ping en s (default: 0.05)")
    p_t1.add_argument(
        "--series",
        nargs="+",
        choices=("capacidad", "rtt", "perdida"),
        default=["capacidad", "rtt", "perdida"],
        help="Series a ejecutar",
    )
    p_t1.add_argument("--out", default="results/t1-calibracion", help="Directorio de salida")
    p_t1.add_argument(
        "--rapido",
        action="store_true",
        help="Modo verificación rápida: reps=1, duracion=5s, omit=2s, pings=50, out=results/t1-verificacion",
    )

    p_t2 = sub.add_parser("t2-ventana", help="Ejecuta el experimento T2: Ventana y BDP")
    correr_t2.add_arguments(p_t2)

    p_t3 = sub.add_parser("t3-buffer", help="Ejecuta el experimento T3: Tamaño del buffer")
    correr_t3.add_arguments(p_t3)

    p_t4 = sub.add_parser("t4-perdida", help="Ejecuta el experimento T4: Pérdida aleatoria")
    correr_t4.add_arguments(p_t4)

    p_t5 = sub.add_parser("t5-equidad", help="Ejecuta el experimento T5: Equidad")
    correr_t5.add_arguments(p_t5)

    import correr_h1
    import correr_h2
    import correr_h3
    import correr_h4
    import correr_h5

    p_h1 = sub.add_parser("h1-caracterizacion", help="Ejecuta H1: Caracterización del servicio")
    correr_h1.add_arguments(p_h1)

    p_h2 = sub.add_parser("h2-fifo", help="Ejecuta H2: M/G/1 FIFO")
    correr_h2.add_arguments(p_h2)

    p_h3 = sub.add_parser("h3-ps", help="Ejecuta H3: M/G/1-PS")
    correr_h3.add_arguments(p_h3)

    p_h4 = sub.add_parser("h4-tandem", help="Ejecuta H4: Tándem CPU -> enlace")
    correr_h4.add_arguments(p_h4)

    p_h5 = sub.add_parser("h5-balanceo", help="Ejecuta H5: Balanceo con HAProxy")
    correr_h5.add_arguments(p_h5)

    args = parser.parse_args()
    if args.exp == "t1-calibracion" and args.rapido:
        args.reps = 1
        args.duracion = 5
        args.omit = 2
        args.pings = 50
        if args.out == "results/t1-calibracion":
            args.out = "results/t1-verificacion"
    return args


def main() -> int:
    args = parse_args()
    if args.exp == "t1-calibracion":
        return run_t1(args)
    if args.exp == "t2-ventana":
        import correr_t2
        return correr_t2.run(args)
    if args.exp == "t3-buffer":
        import correr_t3
        return correr_t3.run(args)
    if args.exp == "t4-perdida":
        import correr_t4
        return correr_t4.run(args)
    if args.exp == "t5-equidad":
        import correr_t5
        return correr_t5.run(args)
    if args.exp == "h1-caracterizacion":
        import correr_h1
        return correr_h1.run(args)
    if args.exp == "h2-fifo":
        import correr_h2
        return correr_h2.run(args)
    if args.exp == "h3-ps":
        import correr_h3
        return correr_h3.run(args)
    if args.exp == "h4-tandem":
        import correr_h4
        return correr_h4.run(args)
    if args.exp == "h5-balanceo":
        import correr_h5
        return correr_h5.run(args)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
