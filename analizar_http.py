#!/usr/bin/env python3
"""Análisis, modelos analíticos, simuladores de traza y distfit para Parte 2 (H1–H5)."""

from __future__ import annotations

import argparse
import heapq
import math
from pathlib import Path
from typing import Any

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np
import pandas as pd
from scipy import stats

from analizar import ETA, load_series_runs, t_ci_95

__all__ = [
    "ETA",
    "batch_means_ci",
    "erlang_c",
    "fit_sojourn_distfit",
    "kingman_et",
    "little_law_metrics",
    "load_pedidos",
    "load_series_runs",
    "md1_et",
    "mm1_et",
    "mmk_et",
    "pk_et",
    "rho_from_cgroup",
    "sim_lindley_fifo",
    "sim_multiserver",
    "sim_ps",
    "sim_tandem_2stage",
    "t_ci_95",
]


# ---------------------------------------------------------------------------
# Lectura y estadística de trazas HTTP
# ---------------------------------------------------------------------------
def load_pedidos(run_dir: Path, drop_warmup: bool = True) -> tuple[pd.DataFrame, dict[str, int]]:
    """Lee pedidos.csv, reporta errores HTTP y opcionalmente descarta calentamiento."""
    df = pd.read_csv(run_dir / "pedidos.csv")
    stats_counts = {
        "total": int(len(df)),
        "warmup": int((df["warmup"] == 1).sum()) if "warmup" in df.columns else 0,
        "errors": int((df["status"] != 200).sum()) if "status" in df.columns else 0,
    }
    if drop_warmup and "warmup" in df.columns:
        df = df[df["warmup"] == 0]
    if "status" in df.columns:
        df = df[df["status"] == 200]
    df = df.reset_index(drop=True)
    return df, stats_counts


def batch_means_ci(values: np.ndarray, n_batches: int = 20) -> tuple[float, float]:
    """Calcula (media, semi_ancho_IC95) mediante medias por lotes (series correlacionadas)."""
    vals = np.asarray(values, dtype=float)
    vals = vals[np.isfinite(vals)]
    if len(vals) == 0:
        return float("nan"), float("nan")
    k = min(n_batches, len(vals) // 5)
    if k < 2:
        mean, half, _ = t_ci_95(vals)
        return mean, half
    batches = np.array_split(vals, k)
    means = np.array([float(np.mean(b)) for b in batches], dtype=float)
    mean, half, _ = t_ci_95(means)
    return mean, half


def little_law_metrics(df: pd.DataFrame) -> dict[str, float]:
    """Verifica la Ley de Little L = λ·W sobre el tramo efectivo de la traza."""
    if len(df) < 2:
        return {"lam": float("nan"), "W": float("nan"), "L_little": float("nan"), "L_emp": float("nan")}
    t_span = float(df["t_send"].iloc[-1] - df["t_send"].iloc[0])
    if t_span <= 0:
        return {"lam": float("nan"), "W": float("nan"), "L_little": float("nan"), "L_emp": float("nan")}
    lam = (len(df) - 1) / t_span
    w_mean = float(df["resp_time"].mean())
    l_little = lam * w_mean
    # Ocupación media empírica: integral de N(t) dt / T = sum(resp_time) / t_span
    l_emp = float(df["resp_time"].sum()) / t_span
    return {"lam": lam, "W": w_mean, "L_little": l_little, "L_emp": l_emp}


def rho_from_cgroup(meta: dict[str, Any], container: str = "api1") -> float:
    """Calcula ρ = uso_CPU_cgroup / duración_real desde meta.json."""
    delta = (meta.get("cpu_delta") or {}).get(container)
    dur = float(meta.get("duracion_real_s", 0.0))
    if not delta or dur <= 0 or "usage_usec" not in delta:
        return float("nan")
    return float(delta["usage_usec"]) / (1e6 * dur)


# ---------------------------------------------------------------------------
# Modelos analíticos de colas
# ---------------------------------------------------------------------------
def mm1_et(mean_s: float, rho: float) -> float:
    if rho >= 1.0:
        return float("inf")
    return mean_s / (1.0 - rho)


def md1_et(mean_s: float, rho: float) -> float:
    if rho >= 1.0:
        return float("inf")
    return mean_s * (1.0 + rho / (2.0 * (1.0 - rho)))


def pk_et(mean_s: float, c2_s: float, rho: float) -> float:
    """Pollaczek-Khinchine M/G/1 FIFO."""
    if rho >= 1.0:
        return float("inf")
    return mean_s * (1.0 + (rho / (1.0 - rho)) * (1.0 + c2_s) / 2.0)


def kingman_et(mean_s: float, c2_a: float, c2_s: float, rho: float) -> float:
    """Aproximación de Kingman G/G/1 FIFO."""
    if rho >= 1.0:
        return float("inf")
    return mean_s * (1.0 + (rho / (1.0 - rho)) * (c2_a + c2_s) / 2.0)


def erlang_c(k: int, a: float) -> float:
    """Probabilidad de espera de Erlang C para M/M/K con carga ofrecida A = λ·E[S]."""
    rho = a / k
    if rho >= 1.0:
        return 1.0
    sum_terms = sum((a ** i) / math.factorial(i) for i in range(k))
    top = ((a ** k) / math.factorial(k)) * (1.0 / (1.0 - rho))
    return top / (sum_terms + top)


def mmk_et(k: int, mean_s: float, rho: float) -> float:
    """Tiempo de respuesta medio en M/M/K (cola central)."""
    if rho >= 1.0:
        return float("inf")
    a = k * rho
    c_val = erlang_c(k, a)
    return mean_s + (c_val * mean_s) / (k * (1.0 - rho))


# ---------------------------------------------------------------------------
# Simuladores de traza (Lindley, PS, Tándem 2 etapas, K servidores)
# ---------------------------------------------------------------------------
def sim_lindley_fifo(arrivals: np.ndarray, services: np.ndarray) -> np.ndarray:
    """Recursión de Lindley exacta para cola FIFO de un servidor."""
    n = len(arrivals)
    t_resp = np.empty(n, dtype=float)
    libre = 0.0
    for i in range(n):
        a_i = float(arrivals[i])
        s_i = float(services[i])
        libre = max(a_i, libre) + s_i
        t_resp[i] = libre - a_i
    return t_resp


def sim_tandem_2stage(arrivals: np.ndarray, s1: np.ndarray, s2: np.ndarray) -> np.ndarray:
    """Simulador de traza de tándem FIFO de 2 etapas (CPU -> enlace)."""
    n = len(arrivals)
    t_total = np.empty(n, dtype=float)
    libre1 = 0.0
    libre2 = 0.0
    for i in range(n):
        a_i = float(arrivals[i])
        d1 = max(a_i, libre1) + float(s1[i])
        libre1 = d1
        d2 = max(d1, libre2) + float(s2[i])
        libre2 = d2
        t_total[i] = d2 - a_i
    return t_total


def sim_ps(arrivals: np.ndarray, services: np.ndarray) -> np.ndarray:
    """Simulador exacto dirigido por eventos para M/G/1 Processor Sharing (PS)."""
    n = len(arrivals)
    if n == 0:
        return np.array([], dtype=float)
    t_resp = np.empty(n, dtype=float)

    # Usamos tiempo virtual de trabajo acumulado `v`: un trabajo con demanda `s` que entra
    # en tiempo virtual `v` termina cuando el tiempo virtual alcanza `v + s`.
    # Cuando hay m trabajos activos, dv/dt = 1/m -> dt = m * dv.
    heap: list[tuple[float, int]] = []  # (v_finish, idx)
    t_now = float(arrivals[0])
    v_now = 0.0
    next_arr = 0

    while next_arr < n or heap:
        m = len(heap)
        if m == 0:
            t_now = float(arrivals[next_arr])
            heapq.heappush(heap, (v_now + float(services[next_arr]), next_arr))
            next_arr += 1
            continue

        next_v_fin = heap[0][0]
        dt_to_dep = (next_v_fin - v_now) * m
        t_dep = t_now + dt_to_dep

        if next_arr < n and float(arrivals[next_arr]) <= t_dep:
            t_new = float(arrivals[next_arr])
            v_now += (t_new - t_now) / m
            t_now = t_new
            heapq.heappush(heap, (v_now + float(services[next_arr]), next_arr))
            next_arr += 1
        else:
            v_fin, idx = heapq.heappop(heap)
            t_now = t_dep
            v_now = v_fin
            t_resp[idx] = t_now - float(arrivals[idx])

    return t_resp


def sim_multiserver(
    arrivals: np.ndarray,
    services: np.ndarray,
    k: int,
    policy: str,
    seed: int = 42,
    server_ids: list[str] | None = None,
) -> np.ndarray:
    """Simulador de traza para K servidores FIFO bajo diversas políticas de balanceo."""
    n = len(arrivals)
    t_resp = np.empty(n, dtype=float)

    if policy == "central":
        # Cola central M/G/K: cada pedido va al servidor que se libera antes
        free_times = [0.0] * k
        heapq.heapify(free_times)
        for i in range(n):
            a_i = float(arrivals[i])
            s_i = float(services[i])
            earliest = heapq.heappop(free_times)
            dep = max(a_i, earliest) + s_i
            heapq.heappush(free_times, dep)
            t_resp[i] = dep - a_i
        return t_resp

    rng = np.random.default_rng(seed)
    # Para políticas con cola por servidor, mantenemos las salidas pendientes de cada servidor
    # (para poder contar `in_flight` exacto al instante a_i en leastconn / random2)
    dep_heaps: list[list[float]] = [[] for _ in range(k)]
    free_at = [0.0] * k

    id_map: dict[str, int] = {}
    if policy == "replay" and server_ids is not None:
        uniq = sorted({sid for sid in server_ids if sid})
        id_map = {sid: idx % k for idx, sid in enumerate(uniq)}

    for i in range(n):
        a_i = float(arrivals[i])
        s_i = float(services[i])

        # Limpiar pedidos ya completados en cada servidor hasta a_i
        for j in range(k):
            while dep_heaps[j] and dep_heaps[j][0] <= a_i:
                heapq.heappop(dep_heaps[j])

        if policy == "random":
            chosen = int(rng.integers(0, k))
        elif policy == "roundrobin":
            chosen = i % k
        elif policy == "leastconn":
            counts = [len(h) for h in dep_heaps]
            min_c = min(counts)
            cands = [j for j, c in enumerate(counts) if c == min_c]
            chosen = int(rng.choice(cands))
        elif policy == "random2":
            if k <= 2:
                cands = list(range(k))
            else:
                cands = list(rng.choice(k, size=2, replace=False))
            chosen = min(cands, key=lambda j: len(dep_heaps[j]))
        elif policy == "replay" and server_ids is not None:
            chosen = id_map.get(server_ids[i], i % k)
        else:
            raise ValueError(f"Política desconocida: {policy}")

        dep = max(a_i, free_at[chosen]) + s_i
        free_at[chosen] = dep
        heapq.heappush(dep_heaps[chosen], dep)
        t_resp[i] = dep - a_i

    return t_resp


# ---------------------------------------------------------------------------
# Ajuste de distribuciones de sojourn time con distfit
# ---------------------------------------------------------------------------
def fit_sojourn_distfit(
    samples_ms: np.ndarray,
    label: str,
    out_png: Path | None = None,
    top_n: int = 5,
) -> pd.DataFrame:
    """Ajusta y rankea distribuciones de probabilidad sobre tiempos de respuesta (ms) con distfit."""
    from distfit import distfit

    arr = np.asarray(samples_ms, dtype=float)
    arr = arr[np.isfinite(arr) & (arr > 0)]
    if len(arr) < 30:
        return pd.DataFrame()

    # Recortar muestra a 20 000 obs si es enorme para mantener el ajuste ágil
    if len(arr) > 20000:
        rng = np.random.default_rng(12345)
        arr = rng.choice(arr, size=20000, replace=False)

    dfit = distfit(
        distr=["expon", "gamma", "lognorm", "weibull_min", "pareto", "genpareto", "norm"],
        verbose=0,
    )
    dfit.fit_transform(arr, verbose=0)
    summary = dfit.summary.head(top_n).copy()

    if out_png is not None:
        fig, ax = plt.subplots(figsize=(8.0, 4.8))
        p99 = float(np.percentile(arr, 99))
        clipped = arr[arr <= p99]
        ax.hist(clipped, bins=45, density=True, alpha=0.4, color="steelblue", label="Empírico (≤ p99)")

        xs = np.linspace(float(np.min(clipped)), p99, 300)
        for idx in range(min(3, len(summary))):
            row = summary.iloc[idx]
            name = str(row["name"])
            dist_obj = getattr(stats, name, None)
            if dist_obj is None:
                continue
            params = row["params"]
            try:
                ys = dist_obj.pdf(xs, *params)
                ax.plot(xs, ys, lw=2, label=f"{name} (RSS={float(row['score']):.4g})")
            except Exception:
                continue

        ax.set_xlabel("Tiempo de respuesta W (ms)")
        ax.set_ylabel("Densidad")
        ax.set_title(f"Ajuste distfit — {label}")
        ax.grid(True, alpha=0.3)
        ax.legend(fontsize=8)
        fig.tight_layout()
        fig.savefig(out_png, dpi=150)
        plt.close(fig)

    return summary


# ---------------------------------------------------------------------------
# Despachador CLI
# ---------------------------------------------------------------------------
def parse_args() -> argparse.Namespace:
    import analizar_h1
    import analizar_h2
    import analizar_h3
    import analizar_h4
    import analizar_h5

    parser = argparse.ArgumentParser(description="Análisis Parte 2 (Colas HTTP: H1–H5)")
    sub = parser.add_subparsers(dest="exp", required=True)

    p_h1 = sub.add_parser("h1-caracterizacion", help="Analiza H1: Caracterización del servicio")
    analizar_h1.add_arguments(p_h1)

    p_h2 = sub.add_parser("h2-fifo", help="Analiza H2: M/G/1 FIFO")
    analizar_h2.add_arguments(p_h2)

    p_h3 = sub.add_parser("h3-ps", help="Analiza H3: M/G/1-PS")
    analizar_h3.add_arguments(p_h3)

    p_h4 = sub.add_parser("h4-tandem", help="Analiza H4: Tándem CPU -> enlace")
    analizar_h4.add_arguments(p_h4)

    p_h5 = sub.add_parser("h5-balanceo", help="Analiza H5: Balanceo con HAProxy")
    analizar_h5.add_arguments(p_h5)

    return parser.parse_args()


def main() -> int:
    args = parse_args()
    if args.exp == "h1-caracterizacion":
        import analizar_h1
        analizar_h1.analyze(Path(args.dir))
        return 0
    if args.exp == "h2-fifo":
        import analizar_h2
        analizar_h2.analyze(Path(args.dir))
        return 0
    if args.exp == "h3-ps":
        import analizar_h3
        analizar_h3.analyze(Path(args.dir))
        return 0
    if args.exp == "h4-tandem":
        import analizar_h4
        analizar_h4.analyze(Path(args.dir))
        return 0
    if args.exp == "h5-balanceo":
        import analizar_h5
        analizar_h5.analyze(Path(args.dir))
        return 0
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
