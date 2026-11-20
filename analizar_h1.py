#!/usr/bin/env python3
"""Análisis estadístico y gráficos de H1: Caracterización del servicio."""

from __future__ import annotations

import argparse
import math
from pathlib import Path

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np
import pandas as pd
from scipy import stats

from analizar_http import load_pedidos, load_series_runs, t_ci_95


def analyze_demanda(root: Path) -> str:
    runs = load_series_runs(root, "demanda")
    if not runs:
        return "## 1. Serie Demanda (`D ∈ {0, 1, 2, 5, 10, 20}` ms × `{fifo, ps}`)\n\n_Sin datos disponibles._\n"

    rows = []
    for run_dir, meta in runs:
        df, counts = load_pedidos(run_dir, drop_warmup=False)
        if df.empty:
            continue
        p = meta["params"]
        cpu_ms = df["cpu_used"].mean() * 1000.0
        hdl_ms = df["handler_time"].mean() * 1000.0
        resp_ms = df["resp_time"].mean() * 1000.0
        c0_ms = (df["resp_time"] - df["handler_time"]).mean() * 1000.0
        rows.append(
            {
                "mode": p["service_mode"],
                "d_ms": float(p["d_ms"]),
                "rep": p["rep"],
                "cpu_ms": cpu_ms,
                "hdl_ms": hdl_ms,
                "resp_ms": resp_ms,
                "c0_ms": c0_ms,
                "errors": counts["errors"],
            }
        )

    df_all = pd.DataFrame(rows)
    lines = [
        "## 1. Serie Demanda (`D ∈ {0, 1, 2, 5, 10, 20}` ms × `{fifo, ps}`, cupo 100 %)",
        "",
        "| Modo | D pedido (ms) | n | CPU medida (ms) | Handler (ms) | Resp. total (ms) | IC 95% resp (±ms) | Costo externo $c_0$ (ms) |",
        "| :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
    ]

    summary = []
    for (mode, d_ms), grp in df_all.groupby(["mode", "d_ms"], sort=True):
        r_mean, r_half, _ = t_ci_95(grp["resp_ms"].to_numpy())
        r_half_s = f"{r_half:.3f}" if not math.isnan(r_half) else "—"
        lines.append(
            f"| {mode} | {d_ms:.0f} | {len(grp)} | {grp['cpu_ms'].mean():.3f} | {grp['hdl_ms'].mean():.3f} | "
            f"{r_mean:.3f} | {r_half_s} | {grp['c0_ms'].mean():.3f} |"
        )
        summary.append(
            {
                "mode": mode,
                "d_ms": d_ms,
                "cpu_ms": grp["cpu_ms"].mean(),
                "hdl_ms": grp["hdl_ms"].mean(),
                "resp_ms": r_mean,
                "c0_ms": grp["c0_ms"].mean(),
            }
        )

    # Estimar s0 (intercepto de handler_time vs D) y c0 medio
    lines.extend(["", "### Parámetros del modelo de servicio ($S = D + s_0$, latencia externa $c_0$)", ""])
    for mode, grp in df_all.groupby("mode", sort=True):
        lr = stats.linregress(grp["d_ms"].to_numpy(), grp["hdl_ms"].to_numpy())
        c0 = float(grp["c0_ms"].mean())
        s0_d0 = float(grp[grp["d_ms"] == 0.0]["hdl_ms"].mean()) if (grp["d_ms"] == 0.0).any() else lr.intercept
        lines.append(
            f"- **{mode.upper()}:** pendiente `handler vs D` = {lr.slope:.4f} ($R^2={lr.rvalue**2:.6f}$), "
            f"$s_0$ (pedido vacío $D=0$) = **{s0_d0:.3f} ms**, $c_0$ medio (red + cliente) = **{c0:.3f} ms**."
        )

    sdf = pd.DataFrame(summary)
    fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(12, 4.8))
    d_vals = sorted(sdf["d_ms"].unique())
    ax1.plot(d_vals, d_vals, "k--", label="Ideal y = D")
    for mode, grp in sdf.groupby("mode"):
        grp = grp.sort_values("d_ms")
        ax1.plot(grp["d_ms"], grp["cpu_ms"], "o-", label=f"{mode} CPU (thread_time)")
        ax1.plot(grp["d_ms"], grp["resp_ms"], "s--", label=f"{mode} Resp. total")
        ax2.plot(grp["d_ms"], grp["c0_ms"], "o-", label=f"{mode} c₀ = resp − handler")

    ax1.set_xlabel("Demanda configurada D (ms)")
    ax1.set_ylabel("Tiempo (ms)")
    ax1.set_title("H1: Linealidad de CPU y tiempo de respuesta")
    ax1.grid(True, alpha=0.3)
    ax1.legend(fontsize=8)

    ax2.set_xlabel("Demanda configurada D (ms)")
    ax2.set_ylabel("Latencia externa c₀ (ms)")
    ax2.set_title("H1: Costo fuera del servidor (red + cliente)")
    ax2.grid(True, alpha=0.3)
    ax2.legend()

    fig.tight_layout()
    fig.savefig(root / "h1_caracterizacion.png", dpi=150)
    plt.close(fig)

    return "\n".join(lines) + "\n"


def analyze_cupo(root: Path) -> str:
    runs = load_series_runs(root, "cupo")
    if not runs:
        return "## 2. Serie Cupo CFS (`100, 50, 25` %)\n\n_Sin datos disponibles._\n"

    rows = []
    hdl_by_quota: dict[float, list[np.ndarray]] = {}
    for run_dir, meta in runs:
        df, _ = load_pedidos(run_dir, drop_warmup=False)
        if df.empty:
            continue
        p = meta["params"]
        q_pct = float(p["cpu_quota_pct"])
        hdl_ms = df["handler_time"].to_numpy() * 1000.0
        hdl_by_quota.setdefault(q_pct, []).append(hdl_ms)
        throttled = ((meta.get("cpu_delta") or {}).get("api1") or {}).get("nr_throttled", float("nan"))
        rows.append(
            {
                "quota_pct": q_pct,
                "rep": p["rep"],
                "hdl_mean_ms": float(np.mean(hdl_ms)),
                "hdl_p95_ms": float(np.percentile(hdl_ms, 95)),
                "hdl_p99_ms": float(np.percentile(hdl_ms, 99)),
                "nr_throttled": throttled,
            }
        )

    df_all = pd.DataFrame(rows)
    lines = [
        "## 2. Serie Cupo CFS (`D = 10 ms`, período CFS = 10 ms, cupo ∈ `{100, 50, 25}` %)",
        "",
        "| Cupo CPU (%) | n | Teórico D / cupo (ms) | Handler medio (ms) | IC 95% (±ms) | p95 (ms) | p99 (ms) | `nr_throttled` medio |",
        "| ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
    ]
    for q_pct, grp in df_all.groupby("quota_pct", sort=True):
        mean, half, _ = t_ci_95(grp["hdl_mean_ms"].to_numpy())
        half_s = f"{half:.3f}" if not math.isnan(half) else "—"
        thr = float(grp["nr_throttled"].mean())
        thr_s = f"{thr:.1f}" if not math.isnan(thr) else "—"
        lines.append(
            f"| {q_pct:.0f}% | {len(grp)} | {10.0 / (q_pct / 100.0):.2f} | {mean:.3f} | {half_s} | "
            f"{grp['hdl_p95_ms'].mean():.3f} | {grp['hdl_p99_ms'].mean():.3f} | {thr_s} |"
        )

    fig, ax = plt.subplots(figsize=(8.0, 4.8))
    for q_pct in sorted(hdl_by_quota.keys(), reverse=True):
        vals = np.concatenate(hdl_by_quota[q_pct])
        ax.hist(vals, bins=40, density=True, alpha=0.45, label=f"Cupo {q_pct:.0f}% (media={np.mean(vals):.1f} ms)")
    ax.set_xlabel("Tiempo dentro del handler (ms)")
    ax.set_ylabel("Densidad")
    ax.set_title("H1: Distribución del handler bajo throttling CFS (período 10 ms, D=10 ms)")
    ax.grid(True, alpha=0.3)
    ax.legend()
    fig.tight_layout()
    fig.savefig(root / "h1_cupo_cfs.png", dpi=150)
    plt.close(fig)

    return "\n".join(lines) + "\n"


def analyze(root: Path) -> None:
    sec1 = analyze_demanda(root)
    sec2 = analyze_cupo(root)
    md = "\n".join([f"# Resultados — H1 Caracterización del Servicio (`{root}`)", "", sec1, sec2])
    out_md = root / "resumen.md"
    out_md.write_text(md, encoding="utf-8")
    print(f"Resumen escrito en: {out_md}")


def add_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--dir", default="results/h1-caracterizacion", help="Directorio de resultados")


def main() -> int:
    parser = argparse.ArgumentParser(description="Análisis H1: Caracterización del servicio")
    add_arguments(parser)
    args = parser.parse_args()
    analyze(Path(args.dir))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
