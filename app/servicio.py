"""Servicio FastAPI con demanda de CPU controlada (Parte 2: H1–H5).

Modos de atención (variable de entorno SERVICE_MODE):
- fifo: handler `async def` que bloquea el único event loop (atiende de a uno en FIFO).
- ps:   handler `def` ejecutado en el threadpool de AnyIO con `sys.setswitchinterval(0.001)`
        y límite de hilos elevado (256), aproximando Processor Sharing (PS).
"""

from __future__ import annotations

import os
import sys
import time
from contextlib import asynccontextmanager

import anyio
from fastapi import FastAPI, Query, Response

SERVICE_MODE = os.environ.get("SERVICE_MODE", "fifo").strip().lower()
SERVER_ID = os.environ.get("SERVER_ID", "api1").strip()
PS_SWITCH_INTERVAL = float(os.environ.get("PS_SWITCH_INTERVAL", "0.001"))
PS_MAX_THREADS = int(os.environ.get("PS_MAX_THREADS", "256"))

# Buffer pre-alocado (4 MB) para responder R bytes sin costo de CPU por alocación
_MAX_PAYLOAD = 4 * 1024 * 1024
_PAYLOAD_BUF = b"x" * _MAX_PAYLOAD


def burn_cpu(target_seconds: float) -> float:
    """Quema exactamente `target_seconds` de tiempo de CPU del hilo actual (time.thread_time)."""
    t0 = time.thread_time()
    if target_seconds <= 0.0:
        return time.thread_time() - t0
    deadline = t0 + target_seconds
    acc = 1.0001
    # Bucle aritmético liviano que consulta thread_time() cada ~10 µs
    while True:
        for _ in range(120):
            acc = (acc * 1.0000003 + 0.0000007) % 1e9
        now = time.thread_time()
        if now >= deadline:
            return now - t0


def _build_response(d: float, r: int) -> Response:
    t_enter_wall = time.time()
    t_enter_perf = time.perf_counter()

    cpu_used = burn_cpu(d)

    t_exit_perf = time.perf_counter()
    t_exit_wall = time.time()
    handler_time = t_exit_perf - t_enter_perf

    r_clamped = max(0, min(r, _MAX_PAYLOAD))
    body = _PAYLOAD_BUF[:r_clamped]

    headers = {
        "X-Server-Id": SERVER_ID,
        "X-Mode": SERVICE_MODE,
        "X-Cpu-Used": f"{cpu_used:.9f}",
        "X-Handler-Time": f"{handler_time:.9f}",
        "X-T-Enter": f"{t_enter_wall:.9f}",
        "X-T-Exit": f"{t_exit_wall:.9f}",
    }
    return Response(content=body, media_type="application/octet-stream", headers=headers)


@asynccontextmanager
async def lifespan(_app: FastAPI):
    # Eliminar el límite por defecto de 40 hilos de Starlette/AnyIO
    limiter = anyio.to_thread.current_default_thread_limiter()
    limiter.total_tokens = PS_MAX_THREADS
    if SERVICE_MODE == "ps":
        sys.setswitchinterval(PS_SWITCH_INTERVAL)
    yield


app = FastAPI(title=f"Servicio TP Tráfico 2026 ({SERVICE_MODE})", lifespan=lifespan)


@app.get("/health")
async def health() -> dict[str, str]:
    return {"status": "ok", "mode": SERVICE_MODE, "server_id": SERVER_ID}


if SERVICE_MODE == "ps":

    @app.get("/t")
    def handle_ps(
        d: float = Query(0.0, ge=0.0, le=30.0, description="Demanda de CPU en segundos"),
        r: int = Query(64, ge=0, le=_MAX_PAYLOAD, description="Tamaño de respuesta en bytes"),
    ) -> Response:
        return _build_response(d, r)

else:

    @app.get("/t")
    async def handle_fifo(
        d: float = Query(0.0, ge=0.0, le=30.0, description="Demanda de CPU en segundos"),
        r: int = Query(64, ge=0, le=_MAX_PAYLOAD, description="Tamaño de respuesta en bytes"),
    ) -> Response:
        return _build_response(d, r)
