#!/usr/bin/env python3
"""Análisis estadístico, modelos teóricos y gráficos de T4: Pérdida aleatoria."""

from __future__ import annotations

import argparse
import json
import math
from pathlib import Path

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np
import pandas as pd
from scipy import stats

from analizar import ETA, load_series_runs, t_ci_95
from analizar_t2 import extract_iperf_tcp

MSS_BYTES = 1448.0
RATE_MBIT = 100.0


def mathis_mbit(p: float, rtt_s: float, c_mbit: float = RATE_MBIT) -> float:
    x = (MSS_BYTES * 8.0 / rtt_s) * math.sqrt(1.5 / p) / 1e6
    return min(ETA * c_mbit, x)


def pftk_mbit(p: float, rtt_s: float, c_mbit: float = RATE_MBIT, b_ack: float = 1.0) -> float:
    """Modelo PFTK (Padhye et al. 1998) con término de timeout T_0 = max(0.2 s, 4*RTT)."""
    t0 = max(0.2, 4.0 * rtt_s)
    denom = rtt_s * math.sqrt(2.0 * b_ack * p / 3.0) + t0 * min(
        1.0, 3.0 * math.sqrt(3.0 * b_ack * p / 8.0)
    ) * p * (1.0 + 32.0 * p * p)
    x = (MSS_BYTES * 8.0 / denom) / 1e6
    return min(ETA * c_mbit, x)


def cubic_rfc9438_mbit(p: float, rtt_s: float, c_mbit: float = RATE_MBIT) -> float:
    """Cubic (RFC 9438): región cúbica x ∝ RTT^(-1/4) p^(-3/4) con piso TCP-friendly (Mathis)."""
    c_cub = 0.4
    beta = 0.7
    const = (c_cub * (3.0 + beta) / (4.0 * (1.0 - beta))) ** 0.25  # ≈ 1.0538
    x_cub = (MSS_BYTES * 8.0 * const / ((rtt_s ** 0.25) * (p ** 0.75))) / 1e6
    x_reno = mathis_mbit(p, rtt_s, c_mbit)
    return min(ETA * c_mbit, max(x_cub, x_reno))


def bbr_mbit(p: float, c_mbit: float = RATE_MBIT) -> float:
    return ETA * c_mbit * (1.0 - p)


def analyze(root: Path) -> None:
    runs = load_series_runs(root, "perdida")
    if not runs:
        out_md = root / "resumen.md"
        out_md.parent.mkdir(parents=True, exist_ok=True)
        out_md.write_text("# Resultados — T4 Pérdida Aleatoria\n\n_Sin datos disponibles._\n", encoding="utf-8")
        return

    rows = []
    for run_dir, meta in runs:
        iperf = json.loads((run_dir / "iperf.json").read_text(encoding="utf-8"))
        m = extract_iperf_tcp(iperf)
        if math.isnan(m["goodput_mbit"]):
            continue
        p = meta["params"]
        rows.append(
            {
                "rtt_ms": float(p["rtt_ms"]),
                "loss_pct": float(p["loss_pct"]),
                "p": float(p["loss_pct"]) / 100.0,
                "alg": p["alg"],
                "rep": p["rep"],
                "goodput_mbit": m["goodput_mbit"],
                "srtt_ms": m["srtt_ms"],
            }
        )

    df = pd.DataFrame(rows)
    lines = [
        f"# Resultados — T4 Pérdida Aleatoria (`{root}`)",
        "",
        "Comparación frente a **Mathis** ($\\propto p^{-0.5}$), **PFTK** ($T_0 = \\max(0.2\\,\\text{s}, 4\\,\\text{RTT})$), "
        "**Cubic RFC 9438** ($\\propto p^{-0.75}$ con piso TCP-friendly) y **BBR** ($\\eta C(1-p)$).",
        "",
        "## 1. Goodput medido vs modelos (Mbit/s)",
        "",
        "| RTT (ms) | p (%) | Algoritmo | n | Medido | IC 95% (±) | Mathis | PFTK | Cubic RFC9438 | BBR ηC(1−p) |",
        "| ---: | ---: | :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
    ]

    summary = []
    for (rtt_ms, loss_pct, alg), grp in df.groupby(["rtt_ms", "loss_pct", "alg"], sort=True):
        mean, half, _ = t_ci_95(grp["goodput_mbit"].to_numpy())
        p_frac = loss_pct / 100.0
        rtt_s = rtt_ms / 1000.0
        m_val = mathis_mbit(p_frac, rtt_s)
        pftk_val = pftk_mbit(p_frac, rtt_s)
        cub_val = cubic_rfc9438_mbit(p_frac, rtt_s)
        bbr_val = bbr_mbit(p_frac)
        half_s = f"{half:.3f}" if not math.isnan(half) else "—"
        lines.append(
            f"| {rtt_ms:.0f} | {loss_pct:g} | {alg} | {len(grp)} | {mean:.3f} | {half_s} | "
            f"{m_val:.2f} | {pftk_val:.2f} | {cub_val:.2f} | {bbr_val:.2f} |"
        )
        summary.append(
            {
                "rtt_ms": rtt_ms,
                "loss_pct": loss_pct,
                "p": p_frac,
                "alg": alg,
                "mean": mean,
                "half": 0.0 if math.isnan(half) else half,
            }
        )

    # Regresión log(x) vs log(p) en la región dominada por pérdida (< 0.85 * eta * C)
    cap_lim = 0.85 * ETA * RATE_MBIT
    lines.extend(
        [
            "",
            "## 2. Exponente empírico en ley de potencia (`log x` vs `log p`, región dominada por pérdida)",
            "",
            "| RTT (ms) | Algoritmo | N puntos | Pendiente empírica | IC 95% (±) | Pendiente teórica | $R^2$ |",
            "| ---: | :--- | ---: | ---: | ---: | ---: | ---: |",
        ]
    )
    teo_slope = {"reno": -0.50, "cubic": -0.75, "bbr": 0.0}
    for (rtt_ms, alg), grp in df.groupby(["rtt_ms", "alg"], sort=True):
        sub = grp[(grp["goodput_mbit"] < cap_lim) & (grp["goodput_mbit"] > 0)]
        if len(sub) >= 3 and sub["p"].nunique() >= 2:
            lx = np.log10(sub["p"].to_numpy())
            ly = np.log10(sub["goodput_mbit"].to_numpy())
            lr = stats.linregress(lx, ly)
            tcrit = float(stats.t.ppf(0.975, df=len(sub) - 2))
            ci_half = tcrit * lr.stderr
            lines.append(
                f"| {rtt_ms:.0f} | {alg} | {len(sub)} | {lr.slope:.3f} | {ci_half:.3f} | {teo_slope[alg]:.2f} | {lr.rvalue**2:.4f} |"
            )
        else:
            lines.append(f"| {rtt_ms:.0f} | {alg} | {len(sub)} | — | — | {teo_slope[alg]:.2f} | — |")

    # Gráfico T4 (dos paneles: RTT=20 ms y RTT=100 ms)
    sdf = pd.DataFrame(summary)
    rtts = sorted(sdf["rtt_ms"].unique())
    fig, axes = plt.subplots(1, len(rtts), figsize=(6.5 * len(rtts), 5.2), squeeze=False)
    colors = {"reno": "tab:blue", "cubic": "tab:orange", "bbr": "tab:green"}

    p_grid = np.logspace(-4, math.log10(0.05), 120)
    for ax, rtt_ms in zip(axes[0], rtts):
        rtt_s = rtt_ms / 1000.0
        ax.plot(p_grid * 100, [mathis_mbit(p, rtt_s) for p in p_grid], "--", color="tab:blue", alpha=0.7, label="Mathis")
        ax.plot(p_grid * 100, [pftk_mbit(p, rtt_s) for p in p_grid], ":", color="navy", alpha=0.8, label="PFTK")
        ax.plot(p_grid * 100, [cubic_rfc9438_mbit(p, rtt_s) for p in p_grid], "--", color="tab:orange", alpha=0.7, label="Cubic RFC9438")
        ax.plot(p_grid * 100, [bbr_mbit(p) for p in p_grid], "--", color="tab:green", alpha=0.7, label="BBR ηC(1−p)")

        sub_r = sdf[sdf["rtt_ms"] == rtt_ms]
        for alg, grp in sub_r.groupby("alg"):
            grp = grp.sort_values("loss_pct")
            ax.errorbar(
                grp["loss_pct"], grp["mean"], yerr=grp["half"],
                marker="o", capsize=4, color=colors.get(alg), label=f"{alg} (medido)"
            )

        ax.set_xscale("log")
        ax.set_yscale("log")
        ax.set_xlabel("Pérdida configurada p (%)")
        ax.set_ylabel("Goodput (Mbit/s)")
        ax.set_title(f"T4 Pérdida aleatoria (RTT = {rtt_ms:.0f} ms)")
        ax.grid(True, which="both", alpha=0.3)
        ax.legend(fontsize=8)

    fig.tight_layout()
    fig.savefig(root / "t4_perdida.png", dpi=150)
    plt.close(fig)

    out_md = root / "resumen.md"
    out_md.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"Resumen escrito en: {out_md}")


def add_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--dir", default="results/t4-perdida", help="Directorio de resultados")


def main() -> int:
    parser = argparse.ArgumentParser(description="Análisis T4: Pérdida aleatoria")
    add_arguments(parser)
    args = parser.parse_args()
    analyze(Path(args.dir))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
