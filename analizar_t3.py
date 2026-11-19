#!/usr/bin/env python3
"""Análisis estadístico, modelo de fluido y gráficos de T3: Tamaño del buffer."""

from __future__ import annotations

import argparse
import json
import math
from pathlib import Path
from typing import Any

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np
import pandas as pd

from analizar import ETA, load_series_runs, t_ci_95
from analizar_t2 import extract_iperf_tcp, extract_queue_stats

MSS_BYTES = 1448.0
RATE_MBIT = 100.0
RTT0_MS = 20.0
BDP_BYTES = (RATE_MBIT * 1e6 / 8.0) * (RTT0_MS / 1000.0)  # 250_000 B


def sawtooth_reno_util(b: float) -> float:
    """Fórmula cerrada del diente de sierra de Reno: U(b) = (3/4)*(1+b)^2/(1+b+b^2) para b < 1."""
    if b >= 1.0:
        return 1.0
    return 0.75 * ((1.0 + b) ** 2) / (1.0 + b + b * b)


def simulate_fluid(
    alg: str,
    b_ratio: float,
    c_mbit: float = RATE_MBIT,
    rtt0_ms: float = RTT0_MS,
    dt_s: float = 0.001,
    total_s: float = 40.0,
    warmup_s: float = 10.0,
) -> tuple[float, float]:
    """Modelo de fluido numérico para 1 flujo (Reno o Cubic RFC 9438).

    Integra dW/dt con RTT(t) = RTT_0 + q(t)/C y descarte cuando q(t) >= B.
    Devuelve (utilización media en [0, 1], cola media en bytes).
    """
    c_bps = c_mbit * 1e6 / 8.0
    rtt0 = rtt0_ms / 1000.0
    bdp = c_bps * rtt0
    buf = max(MSS_BYTES, b_ratio * bdp)

    w_max = bdp + buf
    w = 0.6 * w_max
    w_reno = w
    t_since_loss = 0.0
    c_cub = 0.4
    beta_cub = 0.7
    alpha_cub_reno = 3.0 * (1.0 - beta_cub) / (1.0 + beta_cub)

    steps = int(total_s / dt_s)
    warm_steps = int(warmup_s / dt_s)
    util_acc = 0.0
    q_acc = 0.0
    n_acc = 0

    for step in range(steps):
        q = max(0.0, w - bdp)
        rtt = rtt0 + q / c_bps
        rate = min(c_bps, w / rtt)

        if step >= warm_steps:
            util_acc += rate / c_bps
            q_acc += min(q, buf)
            n_acc += 1

        if q >= buf:
            if alg == "reno":
                w = max(2.0 * MSS_BYTES, 0.5 * w)
            elif alg == "cubic":
                w_max = w
                w = max(2.0 * MSS_BYTES, beta_cub * w)
                w_reno = w
                t_since_loss = 0.0
        else:
            if alg == "reno":
                w += MSS_BYTES * (dt_s / rtt)
            elif alg == "cubic":
                t_since_loss += dt_s
                k_sec = ((w_max / MSS_BYTES) * (1.0 - beta_cub) / c_cub) ** (1.0 / 3.0)
                w_cub = ((w_max / MSS_BYTES) + c_cub * ((t_since_loss - k_sec) ** 3)) * MSS_BYTES
                w_reno += MSS_BYTES * alpha_cub_reno * (dt_s / rtt)
                w = max(2.0 * MSS_BYTES, w_cub, w_reno)

    return util_acc / max(1, n_acc), q_acc / max(1, n_acc)


def mean_flow_synchronization(iperf: dict[str, Any]) -> float:
    """Correlación de Pearson media fuera de la diagonal entre las tasas por segundo de N flujos."""
    valid_ivs = [
        iv
        for iv in iperf.get("intervals", [])
        if not iv.get("sum", {}).get("omitted", False)
    ]
    if len(valid_ivs) <= 2:
        return float("nan")
    trimmed = valid_ivs[1:]
    n_streams = len(trimmed[0].get("streams", []))
    if n_streams < 2:
        return float("nan")

    mat = np.zeros((n_streams, len(trimmed)), dtype=float)
    for t_idx, iv in enumerate(trimmed):
        streams = iv.get("streams", [])
        if len(streams) != n_streams:
            return float("nan")
        for s_idx, st in enumerate(streams):
            mat[s_idx, t_idx] = st.get("bits_per_second", 0.0) / 1e6

    # Evitar flujos constantes (std == 0)
    stds = np.std(mat, axis=1)
    if np.any(stds == 0):
        return float("nan")
    corr = np.corrcoef(mat)
    iu = np.triu_indices(n_streams, k=1)
    return float(np.mean(corr[iu]))


def analyze_un_flujo(root: Path) -> str:
    runs = load_series_runs(root, "un-flujo")
    if not runs:
        return "## 1. Serie Un Flujo (`RTT = 20 ms`, `C = 100 Mbit/s`)\n\n_Sin datos disponibles._\n"

    rows = []
    for run_dir, meta in runs:
        iperf = json.loads((run_dir / "iperf.json").read_text(encoding="utf-8"))
        m = extract_iperf_tcp(iperf)
        p = meta["params"]
        q = extract_queue_stats(run_dir / "cola.jsonl", omit_s=float(p["omit_s"]))
        eta_c = ETA * float(p["rate_mbit"])
        rows.append(
            {
                "b": float(p["b_ratio"]),
                "alg": p["alg"],
                "rep": p["rep"],
                "util": m["goodput_mbit"] / eta_c,
                "q_mean_bytes": q["q_mean_bytes"],
                "buf_bytes": float(p["buffer_bytes"]),
            }
        )

    df = pd.DataFrame(rows)
    b_vals = sorted(df["b"].unique())

    # Calcular modelo de fluido para Reno y Cubic en todos los b
    fluid_cache: dict[tuple[str, float], tuple[float, float]] = {}
    for alg in ("reno", "cubic"):
        for b in b_vals:
            fluid_cache[(alg, b)] = simulate_fluid(alg, b)

    lines = [
        "## 1. Serie Un Flujo (`RTT = 20 ms`, `BDP = 250 kB`, 60 s)",
        "",
        "| b = B/BDP | Algoritmo | n | Util. medida (%) | IC 95% (±%) | Diente sierra Reno (%) | Fluido U (%) | Cola medida (kB) | Cola fluido (kB) |",
        "| ---: | :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
    ]
    summary = []
    for (b, alg), grp in df.groupby(["b", "alg"], sort=True):
        u_mean, u_half, _ = t_ci_95(grp["util"].to_numpy() * 100.0)
        q_kb = float(grp["q_mean_bytes"].mean()) / 1024.0
        saw = sawtooth_reno_util(b) * 100.0 if alg == "reno" else float("nan")
        fl_u, fl_q = fluid_cache.get((alg, b), (float("nan"), float("nan")))
        fl_u_pct = fl_u * 100.0 if not math.isnan(fl_u) else float("nan")
        fl_q_kb = fl_q / 1024.0 if not math.isnan(fl_q) else float("nan")

        u_half_s = f"{u_half:.2f}" if not math.isnan(u_half) else "—"
        saw_s = f"{saw:.1f}" if not math.isnan(saw) else "—"
        fl_u_s = f"{fl_u_pct:.1f}" if not math.isnan(fl_u_pct) else "—"
        fl_q_s = f"{fl_q_kb:.1f}" if not math.isnan(fl_q_kb) else "—"
        lines.append(
            f"| {b:g} | {alg} | {len(grp)} | {u_mean:.2f}% | {u_half_s} | {saw_s} | {fl_u_s} | {q_kb:.1f} | {fl_q_s} |"
        )
        summary.append(
            {
                "b": b,
                "alg": alg,
                "u_mean": u_mean,
                "u_half": 0.0 if math.isnan(u_half) else u_half,
                "q_kb": q_kb,
            }
        )

    # Gráfico T3 un flujo
    sdf = pd.DataFrame(summary)
    fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(13, 5.0))
    colors = {"reno": "tab:blue", "cubic": "tab:orange", "bbr": "tab:green"}

    b_dense = np.logspace(np.log10(min(b_vals)), np.log10(max(b_vals)), 100)
    ax1.plot(b_dense, [sawtooth_reno_util(x) * 100.0 for x in b_dense], "k--", lw=1.6, label="Diente de sierra Reno")

    for alg in ("reno", "cubic"):
        fl_us = [fluid_cache[(alg, b)][0] * 100.0 for b in b_vals]
        fl_qs = [fluid_cache[(alg, b)][1] / 1024.0 for b in b_vals]
        ax1.plot(b_vals, fl_us, ":", color=colors[alg], lw=1.8, label=f"Fluido {alg}")
        ax2.plot(b_vals, fl_qs, ":", color=colors[alg], lw=1.8, label=f"Fluido {alg}")

    for alg, grp in sdf.groupby("alg"):
        grp = grp.sort_values("b")
        ax1.errorbar(
            grp["b"], grp["u_mean"], yerr=grp["u_half"], marker="o", capsize=4,
            color=colors.get(alg), label=f"{alg} (medido)"
        )
        ax2.plot(grp["b"], grp["q_kb"], marker="o", color=colors.get(alg), label=f"{alg} (medido)")

    for ax in (ax1, ax2):
        ax.set_xscale("log")
        ax.set_xlabel("Tamaño de buffer b = B / BDP")
        ax.grid(True, which="both", alpha=0.3)
        ax.legend(fontsize=8)

    ax1.set_ylabel("Utilización respecto de η·C (%)")
    ax1.set_title("T3 Un flujo: Utilización medida vs modelos")
    ax2.set_ylabel("Cola media en tbf (kB)")
    ax2.set_title("T3 Un flujo: Cola media medida vs modelo de fluido")

    fig.tight_layout()
    fig.savefig(root / "t3_un_flujo.png", dpi=150)
    plt.close(fig)

    return "\n".join(lines) + "\n"


def analyze_n_flujos(root: Path) -> str:
    runs = load_series_runs(root, "n-flujos")
    if not runs:
        return "## 2. Serie N Flujos Reno (regla `BDP / √N`)\n\n_Sin datos disponibles._\n"

    rows = []
    for run_dir, meta in runs:
        iperf = json.loads((run_dir / "iperf.json").read_text(encoding="utf-8"))
        m = extract_iperf_tcp(iperf)
        p = meta["params"]
        q = extract_queue_stats(run_dir / "cola.jsonl", omit_s=float(p["omit_s"]))
        eta_c = ETA * float(p["rate_mbit"])
        sync = mean_flow_synchronization(iperf)
        rows.append(
            {
                "N": int(p["n_flows"]),
                "b": float(p["b_ratio"]),
                "rep": p["rep"],
                "util_pct": 100.0 * m["goodput_mbit"] / eta_c,
                "q_mean_kb": q["q_mean_bytes"] / 1024.0,
                "sync_corr": sync,
            }
        )

    df = pd.DataFrame(rows)
    lines = [
        "## 2. Serie N Flujos Reno (regla $B = \\text{BDP}/\\sqrt{N}$)",
        "",
        "Valores teóricos de la regla $\\text{BDP}/\\sqrt{N}$: para $N=4$, $b = 0.50$; para $N=16$, $b = 0.25$. "
        "La sincronización se cuantifica con la correlación de Pearson media entre pares de flujos por intervalo de 1 s.",
        "",
        "| N flujos | b = B/BDP | $1/\\sqrt{N}$ | n | Utilización (%) | IC 95% (±%) | Cola media (kB) | Correlación sincr. ($\\bar{\\rho}$) |",
        "| ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
    ]
    summary = []
    for (n_f, b), grp in df.groupby(["N", "b"], sort=True):
        u_mean, u_half, _ = t_ci_95(grp["util_pct"].to_numpy())
        q_kb = float(grp["q_mean_kb"].mean())
        sync = float(grp["sync_corr"].mean())
        u_half_s = f"{u_half:.2f}" if not math.isnan(u_half) else "—"
        sync_s = f"{sync:+.3f}" if not math.isnan(sync) else "—"
        lines.append(
            f"| {n_f} | {b:g} | {1.0/math.sqrt(n_f):.2f} | {len(grp)} | {u_mean:.2f}% | {u_half_s} | {q_kb:.1f} | {sync_s} |"
        )
        summary.append(
            {
                "N": n_f,
                "b": b,
                "u_mean": u_mean,
                "u_half": 0.0 if math.isnan(u_half) else u_half,
                "sync": sync,
            }
        )

    sdf = pd.DataFrame(summary)
    fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(12, 4.8))
    for n_f, grp in sdf.groupby("N"):
        grp = grp.sort_values("b")
        ax1.errorbar(grp["b"], grp["u_mean"], yerr=grp["u_half"], marker="o", capsize=4, label=f"N={n_f} Reno")
        ax1.axvline(1.0 / math.sqrt(n_f), linestyle="--", alpha=0.5, label=f"1/√{n_f} = {1.0/math.sqrt(n_f):.2f}")
        ax2.plot(grp["b"], grp["sync"], marker="s", label=f"N={n_f} Reno")

    ax1.set_xscale("log")
    ax1.set_xlabel("b = B / BDP")
    ax1.set_ylabel("Utilización respecto de η·C (%)")
    ax1.set_title("T3 N flujos Reno: Utilización vs regla BDP/√N")
    ax1.grid(True, which="both", alpha=0.3)
    ax1.legend(fontsize=8)

    ax2.axhline(0.0, color="k", linestyle=":", alpha=0.6)
    ax2.set_xscale("log")
    ax2.set_xlabel("b = B / BDP")
    ax2.set_ylabel("Correlación media entre flujos")
    ax2.set_title("Sincronización de flujos Reno")
    ax2.grid(True, which="both", alpha=0.3)
    ax2.legend()

    fig.tight_layout()
    fig.savefig(root / "t3_n_flujos.png", dpi=150)
    plt.close(fig)

    return "\n".join(lines) + "\n"


def analyze(root: Path) -> None:
    sec1 = analyze_un_flujo(root)
    sec2 = analyze_n_flujos(root)
    md = "\n".join(
        [
            f"# Resultados — T3 Tamaño del Buffer (`{root}`)",
            "",
            sec1,
            sec2,
        ]
    )
    out_md = root / "resumen.md"
    out_md.write_text(md, encoding="utf-8")
    print(f"Resumen escrito en: {out_md}")


def add_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--dir", default="results/t3-buffer", help="Directorio de resultados")


def main() -> int:
    parser = argparse.ArgumentParser(description="Análisis T3: Tamaño del buffer")
    add_arguments(parser)
    args = parser.parse_args()
    analyze(Path(args.dir))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
