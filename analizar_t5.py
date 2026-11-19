#!/usr/bin/env python3
"""Análisis estadístico y gráficos de T5: Equidad (intra, rtt, inter)."""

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
from scipy import stats

from analizar import ETA, load_series_runs, t_ci_95
from analizar_t2 import extract_iperf_tcp

RATE_MBIT = 100.0


def jain_index(xs: np.ndarray) -> float:
    xs = np.asarray(xs, dtype=float)
    if len(xs) == 0 or np.sum(xs * xs) == 0:
        return float("nan")
    return float((np.sum(xs) ** 2) / (len(xs) * np.sum(xs * xs)))


def per_stream_goodputs_mbit(iperf: dict[str, Any]) -> np.ndarray:
    """Goodput por flujo descartando -O y el primer intervalo posterior a -O."""
    valid_ivs = [
        iv
        for iv in iperf.get("intervals", [])
        if not iv.get("sum", {}).get("omitted", False)
    ]
    if len(valid_ivs) <= 1:
        return np.array([], dtype=float)
    trimmed = valid_ivs[1:]
    n_streams = len(trimmed[0].get("streams", []))
    acc = np.zeros(n_streams, dtype=float)
    for iv in trimmed:
        for idx, st in enumerate(iv.get("streams", [])):
            acc[idx] += st.get("bits_per_second", 0.0) / 1e6
    return acc / len(trimmed)


def analyze_intra(root: Path) -> str:
    runs = load_series_runs(root, "intra")
    if not runs:
        return "## 1. Serie (a) Equidad Intra-protocolo\n\n_Sin datos disponibles._\n"

    rows = []
    for run_dir, meta in runs:
        iperf = json.loads((run_dir / "iperf.json").read_text(encoding="utf-8"))
        xs = per_stream_goodputs_mbit(iperf)
        if len(xs) == 0:
            continue
        p = meta["params"]
        rows.append(
            {
                "N": int(p["n_flows"]),
                "alg": p["alg"],
                "rep": p["rep"],
                "jain": jain_index(xs),
                "total_mbit": float(np.sum(xs)),
                "util_pct": 100.0 * float(np.sum(xs)) / (ETA * RATE_MBIT),
            }
        )

    df = pd.DataFrame(rows)
    lines = [
        "## 1. Serie (a) Equidad Intra-protocolo (`RTT = 20 ms`, `B = BDP`)",
        "",
        "| N flujos | Algoritmo | n | Índice de Jain | IC 95% (±) | Utilización total (%) |",
        "| ---: | :--- | ---: | ---: | ---: | ---: |",
    ]
    summary = []
    for (n_f, alg), grp in df.groupby(["N", "alg"], sort=True):
        j_mean, j_half, _ = t_ci_95(grp["jain"].to_numpy())
        u_mean = float(grp["util_pct"].mean())
        j_half_s = f"{j_half:.4f}" if not math.isnan(j_half) else "—"
        lines.append(f"| {n_f} | {alg} | {len(grp)} | {j_mean:.4f} | {j_half_s} | {u_mean:.2f}% |")
        summary.append(
            {"N": n_f, "alg": alg, "j_mean": j_mean, "j_half": 0.0 if math.isnan(j_half) else j_half}
        )

    sdf = pd.DataFrame(summary)
    fig, ax = plt.subplots(figsize=(7.5, 4.8))
    for alg, grp in sdf.groupby("alg"):
        grp = grp.sort_values("N")
        ax.errorbar(grp["N"], grp["j_mean"], yerr=grp["j_half"], marker="o", capsize=4, label=alg)
    ax.axhline(1.0, color="k", linestyle="--", alpha=0.6, label="Equidad perfecta (J=1)")
    ax.set_xticks(sorted(sdf["N"].unique()))
    ax.set_ylim(0.5, 1.05)
    ax.set_xlabel("Cantidad de flujos N")
    ax.set_ylabel("Índice de Jain")
    ax.set_title("T5(a) Equidad intra-protocolo (RTT=20 ms, B=BDP)")
    ax.grid(True, alpha=0.3)
    ax.legend()
    fig.tight_layout()
    fig.savefig(root / "t5_intra.png", dpi=150)
    plt.close(fig)

    return "\n".join(lines) + "\n"


def analyze_rtt(root: Path) -> str:
    runs = load_series_runs(root, "rtt")
    if not runs:
        return "## 2. Serie (b) Sesgo por RTT\n\n_Sin datos disponibles._\n"

    rows = []
    for run_dir, meta in runs:
        j1 = json.loads((run_dir / "iperf_f1.json").read_text(encoding="utf-8"))
        j2 = json.loads((run_dir / "iperf_f2.json").read_text(encoding="utf-8"))
        m1 = extract_iperf_tcp(j1)
        m2 = extract_iperf_tcp(j2)
        p = meta["params"]
        x1, x2 = m1["goodput_mbit"], m2["goodput_mbit"]
        if math.isnan(x1) or math.isnan(x2) or x2 <= 0:
            continue
        rows.append(
            {
                "alg": p["alg"],
                "rtt1_ms": float(p["rtt1_ms"]),
                "rtt2_ms": float(p["rtt2_ms"]),
                "rtt_ratio": float(p["rtt2_ms"]) / float(p["rtt1_ms"]),
                "srtt1_ms": m1["srtt_ms"],
                "srtt2_ms": m2["srtt_ms"],
                "x1_mbit": x1,
                "x2_mbit": x2,
                "x_ratio": x1 / x2,
                "jain": jain_index(np.array([x1, x2])),
                "rep": p["rep"],
            }
        )

    df = pd.DataFrame(rows)
    lines = [
        "## 2. Serie (b) Sesgo por RTT (`RTT₁ = 20 ms` vs `RTT₂ ∈ {40, 80, 160} ms`)",
        "",
        "| Algoritmo | RTT₂ (ms) | n | srtt₁ (ms) | srtt₂ (ms) | x₁ (Mbit/s) | x₂ (Mbit/s) | Razón x₁/x₂ | IC 95% (±) | Jain |",
        "| :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
    ]
    summary = []
    for (alg, rtt2), grp in df.groupby(["alg", "rtt2_ms"], sort=True):
        r_mean, r_half, _ = t_ci_95(grp["x_ratio"].to_numpy())
        r_half_s = f"{r_half:.2f}" if not math.isnan(r_half) else "—"
        lines.append(
            f"| {alg} | {rtt2:.0f} | {len(grp)} | {grp['srtt1_ms'].mean():.1f} | {grp['srtt2_ms'].mean():.1f} | "
            f"{grp['x1_mbit'].mean():.2f} | {grp['x2_mbit'].mean():.2f} | {r_mean:.2f} | {r_half_s} | {grp['jain'].mean():.3f} |"
        )
        summary.append(
            {
                "alg": alg,
                "rtt_ratio": rtt2 / 20.0,
                "r_mean": r_mean,
                "r_half": 0.0 if math.isnan(r_half) else r_half,
            }
        )

    # Estimación del exponente a en x1/x2 = (RTT2/RTT1)^a
    lines.extend(
        [
            "",
            "### Ajuste de exponente $a$ en $x_1 / x_2 = (\\text{RTT}_2 / \\text{RTT}_1)^a$",
            "",
            "| Algoritmo | N puntos | Exponente $a$ | IC 95% (±) | $R^2$ |",
            "| :--- | ---: | ---: | ---: | ---: |",
        ]
    )
    for alg, grp in df.groupby("alg", sort=True):
        if len(grp) >= 3 and grp["rtt_ratio"].nunique() >= 2:
            lx = np.log10(grp["rtt_ratio"].to_numpy())
            ly = np.log10(grp["x_ratio"].to_numpy())
            lr = stats.linregress(lx, ly)
            tcrit = float(stats.t.ppf(0.975, df=len(grp) - 2))
            lines.append(
                f"| {alg} | {len(grp)} | {lr.slope:.3f} | {tcrit * lr.stderr:.3f} | {lr.rvalue**2:.4f} |"
            )
        else:
            lines.append(f"| {alg} | {len(grp)} | — | — | — |")

    sdf = pd.DataFrame(summary)
    fig, ax = plt.subplots(figsize=(7.5, 4.8))
    ratios = np.linspace(1.8, 8.5, 100)
    ax.plot(ratios, ratios, "k--", label="Teórico a = 1 (x₁/x₂ = RTT₂/RTT₁)")
    ax.plot(ratios, ratios ** 2, "k:", label="Referencia a = 2")
    for alg, grp in sdf.groupby("alg"):
        grp = grp.sort_values("rtt_ratio")
        ax.errorbar(grp["rtt_ratio"], grp["r_mean"], yerr=grp["r_half"], marker="o", capsize=4, label=alg)
    ax.set_xscale("log")
    ax.set_yscale("log")
    ax.set_xlabel("Razón RTT₂ / RTT₁")
    ax.set_ylabel("Razón de goodput x₁ / x₂")
    ax.set_title("T5(b) Sesgo por RTT")
    ax.grid(True, which="both", alpha=0.3)
    ax.legend()
    fig.tight_layout()
    fig.savefig(root / "t5_rtt.png", dpi=150)
    plt.close(fig)

    return "\n".join(lines) + "\n"


def analyze_inter(root: Path) -> str:
    runs = load_series_runs(root, "inter")
    if not runs:
        return "## 3. Serie (c) Equidad Inter-protocolo\n\n_Sin datos disponibles._\n"

    rows = []
    for run_dir, meta in runs:
        j1 = json.loads((run_dir / "iperf_f1.json").read_text(encoding="utf-8"))
        j2 = json.loads((run_dir / "iperf_f2.json").read_text(encoding="utf-8"))
        m1 = extract_iperf_tcp(j1)
        m2 = extract_iperf_tcp(j2)
        p = meta["params"]
        x1, x2 = m1["goodput_mbit"], m2["goodput_mbit"]
        tot = x1 + x2
        if math.isnan(tot) or tot <= 0:
            continue
        rows.append(
            {
                "par": f"{p['alg1']} vs {p['alg2']}",
                "alg1": p["alg1"],
                "alg2": p["alg2"],
                "b": float(p["b_ratio"]),
                "x1_mbit": x1,
                "x2_mbit": x2,
                "share1_pct": 100.0 * x1 / tot,
                "jain": jain_index(np.array([x1, x2])),
                "rep": p["rep"],
            }
        )

    df = pd.DataFrame(rows)
    lines = [
        "## 3. Serie (c) Equidad Inter-protocolo (`RTT = 20 ms`, `b ∈ {0.25, 1, 4}`)",
        "",
        "| Par (flujo 1 vs flujo 2) | b = B/BDP | n | x₁ (Mbit/s) | x₂ (Mbit/s) | Reparto flujo 1 (%) | IC 95% (±%) | Jain |",
        "| :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
    ]
    summary = []
    for (par, b), grp in df.groupby(["par", "b"], sort=True):
        s_mean, s_half, _ = t_ci_95(grp["share1_pct"].to_numpy())
        s_half_s = f"{s_half:.2f}" if not math.isnan(s_half) else "—"
        lines.append(
            f"| {par} | {b:g} | {len(grp)} | {grp['x1_mbit'].mean():.2f} | {grp['x2_mbit'].mean():.2f} | "
            f"{s_mean:.1f}% | {s_half_s} | {grp['jain'].mean():.3f} |"
        )
        summary.append(
            {"par": par, "b": b, "s_mean": s_mean, "s_half": 0.0 if math.isnan(s_half) else s_half}
        )

    sdf = pd.DataFrame(summary)
    fig, ax = plt.subplots(figsize=(8.0, 4.8))
    ax.axhline(50.0, color="k", linestyle="--", alpha=0.6, label="Reparto 50 / 50")
    for par, grp in sdf.groupby("par"):
        grp = grp.sort_values("b")
        ax.errorbar(grp["b"], grp["s_mean"], yerr=grp["s_half"], marker="o", capsize=4, label=f"{par} (% del 1º)")
    ax.set_xscale("log")
    ax.set_xticks(sorted(sdf["b"].unique()))
    ax.get_xaxis().set_major_formatter(matplotlib.ticker.ScalarFormatter())
    ax.set_ylim(0, 100)
    ax.set_xlabel("Tamaño de buffer b = B / BDP")
    ax.set_ylabel("Porcentaje del enlace capturado por el 1er algoritmo (%)")
    ax.set_title("T5(c) Competencia inter-protocolo vs tamaño de buffer")
    ax.grid(True, alpha=0.3)
    ax.legend()
    fig.tight_layout()
    fig.savefig(root / "t5_inter.png", dpi=150)
    plt.close(fig)

    return "\n".join(lines) + "\n"


def analyze(root: Path) -> None:
    sec_a = analyze_intra(root)
    sec_b = analyze_rtt(root)
    sec_c = analyze_inter(root)
    md = "\n".join(
        [
            f"# Resultados — T5 Equidad (`{root}`)",
            "",
            sec_a,
            sec_b,
            sec_c,
        ]
    )
    out_md = root / "resumen.md"
    out_md.write_text(md, encoding="utf-8")
    print(f"Resumen escrito en: {out_md}")


def add_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--dir", default="results/t5-equidad", help="Directorio de resultados")


def main() -> int:
    parser = argparse.ArgumentParser(description="Análisis T5: Equidad")
    add_arguments(parser)
    args = parser.parse_args()
    analyze(Path(args.dir))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
