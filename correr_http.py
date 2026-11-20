#!/usr/bin/env python3
"""Runner y utilidades compartidas de la Parte 2: Colas HTTP (H1–H5)."""

from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path
from typing import Any

from correr import (
    configure_netem,
    configure_tbf,
    diff_cpu,
    docker_exec,
    read_tc_state,
    reset_network,
    run_cmd,
    seed_from_name,
    snapshot_cpu,
)

CONTAINERS_HTTP = ("r_wan", "r_bn", "gen", "api1")
CONTAINERS_HTTP_LB = ("r_wan", "r_bn", "gen", "lb", "api1", "api2")

IP_API1 = "198.18.3.11"
IP_API2 = "198.18.3.12"
IP_LB = "198.18.3.20"

__all__ = [
    "CONTAINERS_HTTP",
    "CONTAINERS_HTTP_LB",
    "IP_API1",
    "IP_API2",
    "IP_LB",
    "check_http_containers",
    "configure_haproxy",
    "configure_netem",
    "configure_tbf",
    "diff_cpu",
    "docker_exec",
    "read_tc_state",
    "reset_network",
    "run_cmd",
    "run_generator",
    "seed_from_name",
    "set_cpu_quota",
    "snapshot_cpu",
    "start_uvicorn",
]


def check_http_containers(containers: tuple[str, ...] = CONTAINERS_HTTP) -> None:
    missing = []
    for c in containers:
        res = run_cmd(["docker", "inspect", "-f", "{{.State.Running}}", c], timeout=10)
        if res.returncode != 0 or res.stdout.strip() != "true":
            missing.append(c)
    if missing:
        profile = "http-lb" if "lb" in containers else "http"
        raise RuntimeError(
            f"Contenedores no activos: {', '.join(missing)}. "
            f"Levantá el stack con: docker compose --profile {profile} up -d"
        )


def wait_http_health(url_health: str, timeout_s: float = 12.0) -> None:
    deadline = time.monotonic() + timeout_s
    py_probe = (
        "import sys, urllib.request; "
        f"r = urllib.request.urlopen('{url_health}', timeout=2); "
        "sys.exit(0 if r.status == 200 else 1)"
    )
    while time.monotonic() < deadline:
        res = docker_exec("gen", ["python3", "-c", py_probe], timeout=5)
        if res.returncode == 0:
            return
        time.sleep(0.25)
    raise RuntimeError(f"Timeout esperando healthcheck en {url_health}")


def start_uvicorn(
    container: str,
    ip: str,
    mode: str = "fifo",
    server_id: str | None = None,
    port: int = 8000,
) -> None:
    """Reinicia uvicorn dentro de `container` en modo `fifo` o `ps` y verifica /health."""
    sid = server_id or container
    # Evitar que pkill -f coincida con el propio shell usando corchetes [u]vicorn
    docker_exec(container, ["bash", "-c", "pkill -f '[u]vicorn servicio:app' 2>/dev/null || true"], timeout=10)
    time.sleep(0.25)

    cmd = [
        "docker",
        "exec",
        "-d",
        "-e",
        f"SERVICE_MODE={mode}",
        "-e",
        f"SERVER_ID={sid}",
        container,
        "uvicorn",
        "servicio:app",
        "--host",
        "0.0.0.0",
        "--port",
        str(port),
        "--log-level",
        "warning",
    ]
    res = run_cmd(cmd, timeout=15)
    if res.returncode != 0:
        raise RuntimeError(f"No se pudo iniciar uvicorn en {container}: {res.stderr.strip()}")
    wait_http_health(f"http://{ip}:{port}/health")


def set_cpu_quota(container: str, pct: float, period_us: int = 10000) -> None:
    """Ajusta el cupo CFS de `container` con período de 10 ms (100% elimina el límite)."""
    quota = -1 if pct >= 100.0 else max(1000, int(round(period_us * (pct / 100.0))))
    res = run_cmd(
        ["docker", "update", "--cpu-period", str(period_us), "--cpu-quota", str(quota), container],
        timeout=15,
    )
    if res.returncode != 0:
        raise RuntimeError(f"Error ajustando cupo CPU ({pct}%) en {container}: {res.stderr.strip()}")


def configure_haproxy(policy: str) -> None:
    """Configura y reinicia HAProxy en `lb` con la política indicada."""
    res = docker_exec("lb", ["/config/haproxy.sh", policy], timeout=15)
    if res.returncode != 0:
        raise RuntimeError(f"Error configurando HAProxy ({policy}): {res.stderr.strip()}")
    wait_http_health(f"http://{IP_LB}:8000/health")


def run_generator(gen_args: list[str], out_csv: Path, timeout_s: int) -> None:
    """Ejecuta /app/generador.py dentro de `gen` y copia el CSV resultante al host."""
    remote_csv = "/tmp/pedidos.csv"
    docker_exec("gen", ["rm", "-f", remote_csv], timeout=10)
    cmd = ["python3", "/app/generador.py", *gen_args, "--output", remote_csv]
    res = docker_exec("gen", cmd, timeout=timeout_s)
    if res.returncode != 0:
        raise RuntimeError(f"generador.py falló (rc={res.returncode}): {res.stderr.strip()}")

    out_csv.parent.mkdir(parents=True, exist_ok=True)
    cp_res = run_cmd(["docker", "cp", f"gen:{remote_csv}", str(out_csv)], timeout=30)
    if cp_res.returncode != 0:
        raise RuntimeError(f"docker cp falló: {cp_res.stderr.strip()}")
    docker_exec("gen", ["rm", "-f", remote_csv], timeout=10)


def parse_args() -> argparse.Namespace:
    import correr_h1
    import correr_h2
    import correr_h3
    import correr_h4
    import correr_h5

    parser = argparse.ArgumentParser(description="Runner Parte 2 (Colas HTTP: H1–H5)")
    sub = parser.add_subparsers(dest="exp", required=True)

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

    return parser.parse_args()


def main() -> int:
    args = parse_args()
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
