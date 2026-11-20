#!/usr/bin/env python3
"""Generador de carga HTTP de lazo abierto (Poisson) y lazo cerrado (Parte 2: H1–H5).

Características:
- Lazo abierto: instantes de llegada sorteados de antemano (Poisson) independientes de las respuestas.
- Espera híbrida (asyncio.sleep + asyncio.sleep(0)) para minimizar el atraso del event loop (~1 ms).
- Demandas D: determinista (`det`), exponencial (`exp`), hiperexponencial H2 balanceada (`h2`, c^2=4)
  y Pareto (`pareto`, cola pesada opcional).
- Tamaños de respuesta R: fijo (`fixed`) o exponencial (`exp`, para H4 tándem).
- Conexiones HTTP keep-alive pre-calentadas y registro completo por pedido en CSV.
"""

from __future__ import annotations

import argparse
import asyncio
import csv
import math
import time
from pathlib import Path
from typing import Any

import aiohttp
import numpy as np


def sample_demands(
    rng: np.random.Generator,
    n: int,
    dist: str,
    mean_d: float,
    h2_c2: float = 4.0,
    pareto_alpha: float = 2.2,
) -> np.ndarray:
    """Genera n demandas de CPU (en segundos) con media `mean_d`."""
    if mean_d <= 0.0 or dist == "det":
        return np.full(n, mean_d, dtype=float)
    if dist == "exp":
        return rng.exponential(mean_d, size=n)
    if dist == "h2":
        # Hiperexponencial H2 balanceada con media m y coeficiente de variación al cuadrado c^2
        if h2_c2 <= 1.0:
            return rng.exponential(mean_d, size=n)
        p1 = 0.5 * (1.0 + math.sqrt((h2_c2 - 1.0) / (h2_c2 + 1.0)))
        m1 = mean_d / (2.0 * p1)
        m2 = mean_d / (2.0 * (1.0 - p1))
        choose_1 = rng.random(n) < p1
        out = np.empty(n, dtype=float)
        n1 = int(np.sum(choose_1))
        out[choose_1] = rng.exponential(m1, size=n1)
        out[~choose_1] = rng.exponential(m2, size=n - n1)
        return out
    if dist == "pareto":
        # Pareto tipo I con media mean_d y parámetro de forma alpha > 1: x_m = mean_d*(alpha-1)/alpha
        xm = mean_d * (pareto_alpha - 1.0) / pareto_alpha
        return xm * (1.0 + rng.pareto(pareto_alpha, size=n))
    raise ValueError(f"Distribución de demanda desconocida: {dist}")


def sample_sizes(rng: np.random.Generator, n: int, r_dist: str, mean_r: float) -> np.ndarray:
    """Genera n tamaños de respuesta en bytes."""
    if r_dist == "fixed":
        return np.full(n, int(round(mean_r)), dtype=int)
    if r_dist == "exp":
        vals = np.rint(rng.exponential(mean_r, size=n)).astype(int)
        return np.clip(vals, 64, 4 * 1024 * 1024)
    raise ValueError(f"Distribución de tamaño desconocida: {r_dist}")


async def prewarm_connections(session: aiohttp.ClientSession, base_url: str, n_conns: int = 8) -> None:
    """Abre conexiones keep-alive antes de iniciar la medición."""
    health_url = base_url.rsplit("/", 1)[0] + "/health"
    tasks = [session.get(health_url) for _ in range(n_conns)]
    responses = await asyncio.gather(*tasks, return_exceptions=True)
    for resp in responses:
        if isinstance(resp, aiohttp.ClientResponse):
            await resp.read()
            resp.release()


async def send_one(
    session: aiohttp.ClientSession,
    url: str,
    seq: int,
    is_warmup: int,
    t_sched: float,
    t0: float,
    d_req: float,
    r_req: int,
    records: list[dict[str, Any]],
) -> None:
    t_send = time.perf_counter() - t0
    delay_send = t_send - t_sched
    status = 0
    r_bytes = 0
    cpu_used = float("nan")
    handler_time = float("nan")
    t_enter = float("nan")
    t_exit = float("nan")
    server_id = ""

    try:
        async with session.get(url, params={"d": f"{d_req:.6f}", "r": str(r_req)}) as resp:
            body = await resp.read()
            status = resp.status
            r_bytes = len(body)
            hdr = resp.headers
            server_id = hdr.get("X-Server-Id", "")
            if "X-Cpu-Used" in hdr:
                cpu_used = float(hdr["X-Cpu-Used"])
            if "X-Handler-Time" in hdr:
                handler_time = float(hdr["X-Handler-Time"])
            if "X-T-Enter" in hdr:
                t_enter = float(hdr["X-T-Enter"])
            if "X-T-Exit" in hdr:
                t_exit = float(hdr["X-T-Exit"])
    except Exception:
        status = -1

    t_done = time.perf_counter() - t0
    resp_time = t_done - t_send

    records.append(
        {
            "seq": seq,
            "warmup": is_warmup,
            "t_sched": f"{t_sched:.9f}",
            "t_send": f"{t_send:.9f}",
            "t_done": f"{t_done:.9f}",
            "delay_send": f"{delay_send:.9f}",
            "resp_time": f"{resp_time:.9f}",
            "d_req": f"{d_req:.9f}",
            "r_req": r_req,
            "r_bytes": r_bytes,
            "cpu_used": f"{cpu_used:.9f}" if not math.isnan(cpu_used) else "",
            "handler_time": f"{handler_time:.9f}" if not math.isnan(handler_time) else "",
            "t_enter": f"{t_enter:.9f}" if not math.isnan(t_enter) else "",
            "t_exit": f"{t_exit:.9f}" if not math.isnan(t_exit) else "",
            "status": status,
            "server_id": server_id,
        }
    )


async def run_closed(args: argparse.Namespace) -> list[dict[str, Any]]:
    rng = np.random.default_rng(args.seed)
    n_total = args.count
    demands = sample_demands(rng, n_total, args.dist, args.mean_d, args.h2_c2)
    sizes = sample_sizes(rng, n_total, args.r_dist, args.mean_r)

    connector = aiohttp.TCPConnector(limit=16, keepalive_timeout=60)
    timeout = aiohttp.ClientTimeout(total=args.req_timeout)
    records: list[dict[str, Any]] = []

    async with aiohttp.ClientSession(connector=connector, timeout=timeout) as session:
        await prewarm_connections(session, args.url, n_conns=2)
        t0 = time.perf_counter()
        for seq in range(n_total):
            t_sched = time.perf_counter() - t0
            await send_one(
                session,
                args.url,
                seq=seq,
                is_warmup=0,
                t_sched=t_sched,
                t0=t0,
                d_req=float(demands[seq]),
                r_req=int(sizes[seq]),
                records=records,
            )
    return records


async def run_open(args: argparse.Namespace) -> list[dict[str, Any]]:
    rng = np.random.default_rng(args.seed)
    total_s = args.warmup + args.duration

    # Sortear de antemano todos los instantes de llegada de un proceso de Poisson(rate)
    arrivals: list[float] = []
    t_acc = 0.0
    while True:
        t_acc += float(rng.exponential(1.0 / args.rate))
        if t_acc >= total_s:
            break
        arrivals.append(t_acc)

    n_total = len(arrivals)
    demands = sample_demands(rng, n_total, args.dist, args.mean_d, args.h2_c2)
    sizes = sample_sizes(rng, n_total, args.r_dist, args.mean_r)

    connector = aiohttp.TCPConnector(limit=args.concurrency, keepalive_timeout=120)
    timeout = aiohttp.ClientTimeout(total=args.req_timeout)
    records: list[dict[str, Any]] = []
    pending: list[asyncio.Task[None]] = []

    async with aiohttp.ClientSession(connector=connector, timeout=timeout) as session:
        await prewarm_connections(session, args.url, n_conns=min(16, args.concurrency))
        t0 = time.perf_counter()
        for seq, t_sched in enumerate(arrivals):
            target = t0 + t_sched
            rem = target - time.perf_counter()
            if rem > 0.0015:
                await asyncio.sleep(rem - 0.001)
            while time.perf_counter() < target:
                await asyncio.sleep(0)

            is_warm = 1 if t_sched < args.warmup else 0
            task = asyncio.create_task(
                send_one(
                    session,
                    args.url,
                    seq=seq,
                    is_warmup=is_warm,
                    t_sched=t_sched,
                    t0=t0,
                    d_req=float(demands[seq]),
                    r_req=int(sizes[seq]),
                    records=records,
                )
            )
            pending.append(task)

        if pending:
            await asyncio.gather(*pending)

    records.sort(key=lambda r: r["seq"])
    return records


def write_csv(path: Path, records: list[dict[str, Any]]) -> None:
    fieldnames = [
        "seq",
        "warmup",
        "t_sched",
        "t_send",
        "t_done",
        "delay_send",
        "resp_time",
        "d_req",
        "r_req",
        "r_bytes",
        "cpu_used",
        "handler_time",
        "t_enter",
        "t_exit",
        "status",
        "server_id",
    ]
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(records)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Generador HTTP (lazo abierto/cerrado)")
    parser.add_argument("--url", required=True, help="URL destino (e.g. http://198.18.3.11:8000/t)")
    parser.add_argument("--mode", choices=("open", "closed"), default="open")
    parser.add_argument("--rate", type=float, default=50.0, help="Tasa Poisson λ en req/s (open)")
    parser.add_argument("--duration", type=float, default=120.0, help="Duración efectiva en s (open)")
    parser.add_argument("--warmup", type=float, default=10.0, help="Calentamiento en s (open)")
    parser.add_argument("--count", type=int, default=200, help="Cantidad de pedidos (closed)")
    parser.add_argument("--dist", choices=("det", "exp", "h2", "pareto"), default="exp")
    parser.add_argument("--mean-d", type=float, default=0.010, help="Demanda media E[D] en s")
    parser.add_argument("--h2-c2", type=float, default=4.0, help="c^2 para hiperexponencial H2")
    parser.add_argument("--r-dist", choices=("fixed", "exp"), default="fixed")
    parser.add_argument("--mean-r", type=float, default=64.0, help="Tamaño medio de respuesta en bytes")
    parser.add_argument("--seed", type=int, default=12345)
    parser.add_argument("--concurrency", type=int, default=512)
    parser.add_argument("--req-timeout", type=float, default=60.0)
    parser.add_argument("--output", type=Path, required=True, help="Ruta del CSV de salida")
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    records = asyncio.run(run_closed(args) if args.mode == "closed" else run_open(args))
    write_csv(args.output, records)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
