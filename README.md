# Trabajo Final Tráfico 2026

Emulación de red reproducible con Docker Compose y `tc` para contrastar mediciones de TCP (Parte 1: T1–T5) y colas HTTP (Parte 2: H1–H5) contra modelos analíticos y simulaciones de traza.

## Requisitos del host

- Linux con cgroups v2 (`cgroup2fs`) y al menos 4 núcleos (`0, 1, 2, 3`).
- Módulo `tcp_bbr` cargado (`sudo modprobe tcp_bbr`).
- Docker Engine + Docker Compose v2+.
- Python 3.11+ con entorno virtual `.venv`.

### Entorno de ejecución de referencia (670 corridas)

- **Equipo:** Notebook Lenovo IdeaPad 310-15ABR (`x86-64`, firmware `1LCN46WW`).
- **Sistema Operativo:** Xubuntu 24.04.5 LTS (base Ubuntu 24.04.5 LTS *Noble Numbat*, escritorio XFCE 4.18 / `xubuntu-desktop 2.262`).
- **Kernel y Cgroups:** Linux `6.8.0-149-generic` (revisado en `6.8.0-151-generic`), jerarquía unificada `cgroup2fs` y módulo `tcp_bbr` (`reno`, `cubic`, `bbr`).
- **Procesador:** AMD A12-9700P Radeon R7 (`10 Compute Cores 4C+6G`: 4 CPUs lógicas `0–3`, 2 núcleos/módulos físicos, 2 hilos por núcleo), driver `acpi-cpufreq` con gobernador `schedutil`.
- **Memoria RAM:** 12 GB físicos (`10 GiB` utilizables por el SO; 2 GB reservados para gráficos integrados).

## Topología y asignación de CPU (4 núcleos)

Redes Docker aisladas de Internet (sin `internal: true`, con `gateway_mode_ipv4: nat-unprotected` y sin ruta por defecto en contenedores):

```text
cli / gen (198.18.1.10) ── net_acc (.1.0/24) ── r_wan (.1.2 / .2.2) ── net_core (.2.0/24) ── r_bn (.2.3 / .3.2) ── net_srv (.3.0/24) ── srv / lb / api1..2
```

Asignación de `cpuset` (`cpu_period: 10000`):
- **Núcleo 0:** Host, Docker, runners y análisis (`taskset -c 0`).
- **Parte 1 (`profile: tcp`):** `r_wan` + `r_bn` en núcleo `1`, `cli` en núcleo `2`, `srv` en núcleo `3`.
- **Parte 2 H1–H4 (`profile: http`):** `r_wan` + `r_bn` en núcleo `1`, `gen` en núcleo `2`, `api1` en núcleo `3`.
- **Parte 2 H5 (`profile: http-lb`, `K=2`):** `r_wan` + `r_bn` + `lb` + `gen` en núcleo `1`, `api1` en núcleo `2`, `api2` en núcleo `3`.

## Puesta en marcha

1. Instalar dependencias en `.venv`:

```bash
source .venv/bin/activate
pip install -r requirements.txt
```

2. Construir la imagen y levantar la topología de la Parte 1:

```bash
docker compose --profile tcp build
docker compose --profile tcp up -d
```

3. Verificación rápida de T1 (1 repetición, 5 s, 50 pings en `results/t1-verificacion`):

```bash
taskset -c 0 .venv/bin/python correr.py t1-calibracion --rapido
taskset -c 0 .venv/bin/python analizar.py t1-calibracion --dir results/t1-verificacion
```

4. Corrida completa de T1 (3 repeticiones, 20 s, 200 pings en `results/t1-calibracion`):

```bash
taskset -c 0 .venv/bin/python correr.py t1-calibracion
taskset -c 0 .venv/bin/python analizar.py t1-calibracion
```
