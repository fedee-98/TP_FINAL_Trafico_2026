"""Servicio FastAPI con demanda de CPU controlada (Parte 2: H1–H5).

Se implementará en la etapa correspondiente a la Parte 2:
- Endpoint GET /t?d=D&r=R con quema de CPU medida vía time.thread_time().
- Modos FIFO (async def) y PS (def en threadpool + sys.setswitchinterval(0.001)).
- Cabeceras con CPU consumida e instantes de entrada y salida del handler.
"""

from fastapi import FastAPI

app = FastAPI(title="Servicio TP Tráfico 2026")


@app.get("/health")
async def health() -> dict[str, str]:
    return {"status": "ok"}
