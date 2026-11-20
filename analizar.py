#!/usr/bin/env python3
"""Análisis estadístico y gráficos Parte 1: TCP (Etapa 1: t1-calibracion)."""

from __future__ import annotations

import argparse
import json
import math
import re
from pathlib import Path
from typing import Any

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np
import pandas as pd
from scipy import stats
import statsmodels.api as sm
from statsmodels.formula.api import ols

ETA = 1448.0 / 1514.0  # MSS TCP con timestamps (1448 B) / trama Ethernet (1514 B)

PING_SAMPLE_RE = re.compile(r"time=([\d.]+)\s*ms")
PING_SUMMARY_RE = re.compile(
    r"rtt min/avg/max/mdev\s*=\s*([\d.]+)/([\d.]+)/([\d.]+)/([\d.]+)\s*ms"
)


def t_ci_95(values: np.ndarray) -> tuple[float, float, float]:
    """Devuelve (media, semi_ancho_IC95, desvío_estándar) con t de Student."""
    n = len(values)
    mean = float(np.mean(values))
    if n < 2:
        return mean, float("nan"), float("nan")
    sd = float(np.std(values, ddof=1))
    tcrit = float(stats.t.ppf(0.975, df=n - 1))
    half = tcrit * sd / math.sqrt(n)
    return mean, half, sd


def clopper_pearson_ci(k: int, n: int, alpha: float = 0.05) -> tuple[float, float]:
    """Intervalo de confianza exacto de Clopper-Pearson para una proporción k/n."""
    if n <= 0:
        return float("nan"), float("nan")
    lo = 0.0 if k == 0 else float(stats.beta.ppf(alpha / 2.0, k, n - k + 1))
    hi = 1.0 if k == n else float(stats.beta.ppf(1.0 - alpha / 2.0, k + 1, n - k))
    return lo, hi


def lag1_autocorr(series: np.ndarray) -> float:
    if len(series) < 3 or np.std(series) == 0:
        return float("nan")
    return float(np.corrcoef(series[:-1], series[1:])[0, 1])


def load_series_runs(root: Path, serie: str) -> list[tuple[Path, dict[str, Any]]]:
    serie_dir = root / serie
    if not serie_dir.is_dir():
        return []
    runs = []
    for meta_path in sorted(serie_dir.glob("*/meta.json")):
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
        runs.append((meta_path.parent, meta))
    return runs


# ---------------------------------------------------------------------------
# Serie 1: Capacidad
# ---------------------------------------------------------------------------
def analyze_capacidad(root: Path) -> tuple[str, pd.DataFrame]:
    runs = load_series_runs(root, "capacidad")
    if not runs:
        return "### Capacidad\n\n_Sin datos disponibles._\n", pd.DataFrame()

    rows = []
    for run_dir, meta in runs:
        iperf = json.loads((run_dir / "iperf.json").read_text(encoding="utf-8"))
        # Filtrar intervalos omitidos (-O) y DESCARTAR SIEMPRE el primer intervalo posterior a -O
        valid_intervals = [
            iv["sum"]["bits_per_second"] / 1e6
            for iv in iperf.get("intervals", [])
            if not iv.get("sum", {}).get("omitted", False)
        ]
        if len(valid_intervals) <= 1:
            continue
        trimmed = np.array(valid_intervals[1:], dtype=float)
        c_mbit = float(meta["params"]["rate_mbit"])
        teo = ETA * c_mbit
        goodput = float(np.mean(trimmed))
        rows.append(
            {
                "corrida": meta["corrida"],
                "C_mbit": c_mbit,
                "alg": meta["params"]["alg"],
                "rep": meta["params"]["rep"],
                "goodput_mbit": goodput,
                "teorico_mbit": teo,
                "ratio_etaC": goodput / teo,
                "err_pct": 100.0 * (goodput - teo) / teo,
                "autocorr_lag1": lag1_autocorr(trimmed),
                "n_intervalos": len(trimmed),
            }
        )

    df = pd.DataFrame(rows)
    if df.empty:
        return "### Capacidad\n\n_Sin corridas válidas._\n", df

    lines = [
        "## 1. Serie Capacidad (`C ∈ {10, 25, 50, 100}` Mbit/s × `{reno, cubic, bbr}`)",
        "",
        f"Referencia teórica: $\\eta \\cdot C$ con $\\eta = 1448 / 1514 \\approx {ETA:.6f}$ "
        "(payload TCP máximo con timestamps de 12 B sobre trama Ethernet de 1514 B). "
        "En todas las corridas de `iperf3 -R` se descartó el primer intervalo posterior a `-O`.",
        "",
        "| C (Mbit/s) | Algoritmo | n | $\\eta C$ (Mbit/s) | Media (Mbit/s) | IC 95% (±) | Error (%) | p-valor (t 1-muestra) | Autocorr. lag-1 (media) |",
        "| ---: | :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
    ]

    summary_rows = []
    for (c_mbit, alg), grp in df.groupby(["C_mbit", "alg"], sort=True):
        vals = grp["goodput_mbit"].to_numpy()
        teo = ETA * c_mbit
        mean, half, _ = t_ci_95(vals)
        err_pct = 100.0 * (mean - teo) / teo
        if len(vals) >= 2 and np.std(vals, ddof=1) > 0:
            _, pval = stats.ttest_1samp(vals, popmean=teo)
            pval_s = f"{pval:.4g}"
        else:
            pval_s = "—"
        ac_mean = float(grp["autocorr_lag1"].mean())
        half_s = f"{half:.3f}" if not math.isnan(half) else "—"
        ac_s = f"{ac_mean:.3f}" if not math.isnan(ac_mean) else "—"
        lines.append(
            f"| {c_mbit:.0f} | {alg} | {len(vals)} | {teo:.3f} | {mean:.3f} | {half_s} | {err_pct:+.2f}% | {pval_s} | {ac_s} |"
        )
        summary_rows.append(
            {
                "C_mbit": c_mbit,
                "alg": alg,
                "teo": teo,
                "mean": mean,
                "half": 0.0 if math.isnan(half) else half,
                "ratio_pct": 100.0 * mean / teo,
                "ratio_half_pct": 0.0 if math.isnan(half) else 100.0 * half / teo,
            }
        )

    # ANOVA de dos factores sobre goodput / (eta * C) + supuestos + Kruskal-Wallis
    lines.append("")
    lines.append("### Pruebas globales (ANOVA de dos factores `C × algoritmo` sobre `goodput / (η·C)`)")
    lines.append("")
    min_group_n = int(df.groupby(["C_mbit", "alg"]).size().min())
    if min_group_n >= 2 and df["C_mbit"].nunique() >= 2 and df["alg"].nunique() >= 2:
        model = ols("ratio_etaC ~ C(C_mbit) * C(alg)", data=df).fit()
        anova_tbl = sm.stats.anova_lm(model, typ=2)
        shapiro_stat, shapiro_p = stats.shapiro(model.resid)
        groups_for_levene = [g["ratio_etaC"].to_numpy() for _, g in df.groupby(["C_mbit", "alg"])]
        levene_stat, levene_p = stats.levene(*groups_for_levene)

        lines.append(f"- **Shapiro-Wilk (residuos):** W = {shapiro_stat:.4f}, p = {shapiro_p:.4g}")
        lines.append(f"- **Levene (homocedasticidad):** F = {levene_stat:.4f}, p = {levene_p:.4g}")
        lines.append("")
        lines.append("| Factor | F | p-valor |")
        lines.append("| :--- | ---: | ---: |")
        for factor in ("C(C_mbit)", "C(alg)", "C(C_mbit):C(alg)"):
            if factor in anova_tbl.index:
                lines.append(
                    f"| `{factor}` | {anova_tbl.loc[factor, 'F']:.3f} | {anova_tbl.loc[factor, 'PR(>F)']:.4g} |"
                )

        alg_groups = [g["ratio_etaC"].to_numpy() for _, g in df.groupby("alg")]
        kw_stat, kw_p = stats.kruskal(*alg_groups)
        lines.append("")
        lines.append(
            f"- **Kruskal-Wallis (respaldo no paramétrico entre algoritmos):** H = {kw_stat:.3f}, p = {kw_p:.4g}"
        )
    else:
        lines.append("_Se requieren al menos 2 repeticiones por celda para ejecutar ANOVA de dos factores._")

    # Gráfico
    sdf = pd.DataFrame(summary_rows)
    fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(12, 4.8))
    c_vals = sorted(sdf["C_mbit"].unique())
    ax1.plot(c_vals, [ETA * c for c in c_vals], "k--", label=r"$\eta \cdot C$ teórico")
    for alg, grp in sdf.groupby("alg"):
        grp = grp.sort_values("C_mbit")
        ax1.errorbar(
            grp["C_mbit"],
            grp["mean"],
            yerr=grp["half"],
            marker="o",
            capsize=4,
            label=alg,
        )
        ax2.errorbar(
            grp["C_mbit"],
            grp["ratio_pct"],
            yerr=grp["ratio_half_pct"],
            marker="o",
            capsize=4,
            label=alg,
        )
    ax1.set_xlabel("Capacidad configurada C (Mbit/s)")
    ax1.set_ylabel("Goodput medido (Mbit/s)")
    ax1.set_title("T1 Capacidad: Goodput vs η·C")
    ax1.grid(True, alpha=0.3)
    ax1.legend()

    ax2.axhline(100.0, color="k", linestyle="--", label="100% de η·C")
    ax2.set_xlabel("Capacidad configurada C (Mbit/s)")
    ax2.set_ylabel("Goodput / (η·C) (%)")
    ax2.set_title("Eficiencia relativa respecto de η·C")
    ax2.grid(True, alpha=0.3)
    ax2.legend()

    fig.tight_layout()
    fig.savefig(root / "t1_capacidad.png", dpi=150)
    plt.close(fig)

    return "\n".join(lines) + "\n", df


# ---------------------------------------------------------------------------
# Serie 2: RTT y Jitter
# ---------------------------------------------------------------------------
def parse_ping_file(path: Path) -> tuple[np.ndarray, dict[str, float]]:
    text = path.read_text(encoding="utf-8")
    samples = np.array([float(m.group(1)) for m in PING_SAMPLE_RE.finditer(text)], dtype=float)
    m_sum = PING_SUMMARY_RE.search(text)
    summary = {}
    if m_sum:
        summary = {
            "min": float(m_sum.group(1)),
            "avg": float(m_sum.group(2)),
            "max": float(m_sum.group(3)),
            "mdev": float(m_sum.group(4)),
        }
    return samples, summary


def analyze_rtt(root: Path) -> tuple[str, pd.DataFrame]:
    runs = load_series_runs(root, "rtt")
    if not runs:
        return "### RTT y Jitter\n\n_Sin datos disponibles._\n", pd.DataFrame()

    rows = []
    jitter_samples: dict[float, list[np.ndarray]] = {}
    for run_dir, meta in runs:
        samples, summary = parse_ping_file(run_dir / "ping.txt")
        avg_ms = summary.get("avg", float(np.mean(samples)) if len(samples) else float("nan"))
        sd_ms = float(np.std(samples, ddof=1)) if len(samples) >= 2 else float("nan")
        p = meta["params"]
        rows.append(
            {
                "corrida": meta["corrida"],
                "modo": p["modo"],
                "rtt_cfg_ms": float(p["rtt_ms"]),
                "jitter_cfg_ms": float(p["jitter_ms"]),
                "rep": p["rep"],
                "avg_ms": avg_ms,
                "sd_ms": sd_ms,
                "n_samples": len(samples),
            }
        )
        if p["modo"] == "netem" and float(p["rtt_ms"]) == 50.0:
            j = float(p["jitter_ms"])
            jitter_samples.setdefault(j, []).append(samples)

    df = pd.DataFrame(rows)
    base_df = df[df["modo"] == "base"]
    rtt_base = float(base_df["avg_ms"].mean()) if not base_df.empty else 0.0
    base_mean, base_half, _ = t_ci_95(base_df["avg_ms"].to_numpy()) if not base_df.empty else (0.0, float("nan"), float("nan"))

    lines = [
        "## 2. Serie RTT y Jitter",
        "",
        f"- **RTT base sin `netem`:** {base_mean:.3f} ms"
        + (f" ± {base_half:.3f} ms (IC 95%, n={len(base_df)})" if not math.isnan(base_half) else f" (n={len(base_df)})"),
        "",
        "### Barrido de RTT (jitter = 0 ms)",
        "",
        "| RTT cfg (ms) | n | Esperado (cfg + base, ms) | Medido (ms) | IC 95% (± ms) | Error (ms) |",
        "| ---: | ---: | ---: | ---: | ---: | ---: |",
    ]

    rtt_only = df[(df["modo"] == "netem") & (df["jitter_cfg_ms"] == 0.0)]
    plot_rtt_rows = []
    for rtt_cfg, grp in rtt_only.groupby("rtt_cfg_ms", sort=True):
        mean, half, _ = t_ci_95(grp["avg_ms"].to_numpy())
        exp = rtt_cfg + rtt_base
        err = mean - exp
        half_s = f"{half:.3f}" if not math.isnan(half) else "—"
        lines.append(f"| {rtt_cfg:.0f} | {len(grp)} | {exp:.3f} | {mean:.3f} | {half_s} | {err:+.3f} |")
        plot_rtt_rows.append(
            {"rtt_cfg": rtt_cfg, "exp": exp, "mean": mean, "half": 0.0 if math.isnan(half) else half}
        )

    lines.extend(
        [
            "",
            "### Barrido de Jitter con RTT = 50 ms",
            "",
            "Con `netem delay 25ms Jms distribution normal` en cada sentido, el RTT total es la suma de "
            "dos normales independientes, por lo que $\\mu_{\\text{teo}} = \\text{RTT}_{\\text{base}} + 50\\text{ ms}$ "
            "y $\\sigma_{\\text{teo}} = \\sqrt{2}\\,J$. La prueba de Kolmogorov-Smirnov se evalúa contra esa "
            "distribución teórica fija (sin estimar parámetros sobre la muestra).",
            "",
            "| Jitter J (ms) | N muestras | $\\mu_{\\text{teo}}$ (ms) | Media empírica (ms) | $\\sigma_{\\text{teo}} = \\sqrt{2}J$ (ms) | Desvío empírico (ms) | KS D | KS p-valor |",
            "| ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
        ]
    )

    for j_ms in sorted(jitter_samples.keys()):
        all_s = np.concatenate(jitter_samples[j_ms])
        mu_teo = rtt_base + 50.0
        sigma_teo = math.sqrt(2.0) * j_ms
        emp_mu = float(np.mean(all_s))
        emp_sd = float(np.std(all_s, ddof=1))
        if j_ms > 0:
            ks_stat, ks_p = stats.kstest(all_s, "norm", args=(mu_teo, sigma_teo))
            ks_d_s = f"{ks_stat:.4f}"
            ks_p_s = f"{ks_p:.4g}"
        else:
            ks_d_s, ks_p_s = "—", "—"
        lines.append(
            f"| {j_ms:.0f} | {len(all_s)} | {mu_teo:.3f} | {emp_mu:.3f} | {sigma_teo:.3f} | {emp_sd:.3f} | {ks_d_s} | {ks_p_s} |"
        )

    # Gráfico
    fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(12, 4.8))
    prdf = pd.DataFrame(plot_rtt_rows)
    if not prdf.empty:
        ax1.plot(prdf["rtt_cfg"], prdf["exp"], "k--", label="RTT cfg + base")
        ax1.errorbar(prdf["rtt_cfg"], prdf["mean"], yerr=prdf["half"], fmt="o", capsize=4, label="Medido (ping avg)")
        ax1.set_xlabel("RTT configurado (ms)")
        ax1.set_ylabel("RTT medido (ms)")
        ax1.set_title("T1 RTT: Calibración lineal")
        ax1.grid(True, alpha=0.3)
        ax1.legend()

    for j_ms, color in ((2.0, "tab:blue"), (10.0, "tab:orange")):
        if j_ms not in jitter_samples:
            continue
        all_s = np.concatenate(jitter_samples[j_ms])
        mu_teo = rtt_base + 50.0
        sigma_teo = math.sqrt(2.0) * j_ms
        ax2.hist(all_s, bins=30, density=True, alpha=0.35, color=color, label=f"Empírico J={j_ms:.0f} ms")
        xs = np.linspace(mu_teo - 4 * sigma_teo, mu_teo + 4 * sigma_teo, 200)
        ax2.plot(xs, stats.norm.pdf(xs, mu_teo, sigma_teo), color=color, lw=2, label=f"N({mu_teo:.1f}, √2·{j_ms:.0f})")

    ax2.set_xlabel("RTT por paquete (ms)")
    ax2.set_ylabel("Densidad")
    ax2.set_title("Distribución de RTT con jitter normal (RTT=50 ms)")
    ax2.grid(True, alpha=0.3)
    ax2.legend(fontsize=8)

    fig.tight_layout()
    fig.savefig(root / "t1_rtt_jitter.png", dpi=150)
    plt.close(fig)

    return "\n".join(lines) + "\n", df


# ---------------------------------------------------------------------------
# Serie 3: Pérdida UDP
# ---------------------------------------------------------------------------
def analyze_perdida(root: Path) -> tuple[str, pd.DataFrame]:
    runs = load_series_runs(root, "perdida")
    if not runs:
        return "### Pérdida UDP\n\n_Sin datos disponibles._\n", pd.DataFrame()

    rows = []
    for run_dir, meta in runs:
        iperf = json.loads((run_dir / "iperf.json").read_text(encoding="utf-8"))
        end_sum = iperf.get("end", {}).get("sum_received") or iperf.get("end", {}).get("sum", {})
        total_pkts = int(end_sum.get("packets", 0))
        lost_pkts = int(end_sum.get("lost_packets", 0))

        # Índice de dispersión por intervalo (Var / media de paquetes perdidos por segundo)
        iv_lost = np.array(
            [
                iv["sum"].get("lost_packets", 0)
                for iv in iperf.get("intervals", [])
                if not iv.get("sum", {}).get("omitted", False)
            ],
            dtype=float,
        )
        mean_lost = float(np.mean(iv_lost)) if len(iv_lost) else 0.0
        var_lost = float(np.var(iv_lost, ddof=1)) if len(iv_lost) >= 2 else float("nan")
        disp_idx = (var_lost / mean_lost) if mean_lost > 0 else float("nan")

        p_cfg = float(meta["params"]["loss_pct"])
        rows.append(
            {
                "corrida": meta["corrida"],
                "loss_cfg_pct": p_cfg,
                "rep": meta["params"]["rep"],
                "total_pkts": total_pkts,
                "lost_pkts": lost_pkts,
                "loss_emp_pct": 100.0 * lost_pkts / total_pkts if total_pkts > 0 else float("nan"),
                "disp_index": disp_idx,
                "disp_teo": 1.0 - p_cfg / 100.0,
            }
        )

    df = pd.DataFrame(rows)
    lines = [
        "## 3. Serie Pérdida UDP (`p ∈ {0.1, 1, 5}` %)",
        "",
        "IC exacto de Clopper-Pearson (95 %) sobre el total de paquetes acumulados, "
        "prueba $\\chi^2$ de homogeneidad entre repeticiones e índice de dispersión por intervalo "
        "($\\text{Var}/\\text{media}$, valor teórico $1 - p$ bajo pérdidas independientes).",
        "",
        "| p cfg (%) | Repet. | Paquetes | Perdidos | p medido (%) | IC 95% Clopper-Pearson (%) | $\\chi^2$ homog. p-valor | Índice disp. medio | Teórico (1−p) |",
        "| ---: | ---: | ---: | ---: | ---: | :---: | ---: | ---: | ---: |",
    ]

    plot_rows = []
    for p_cfg, grp in df.groupby("loss_cfg_pct", sort=True):
        tot = int(grp["total_pkts"].sum())
        lost = int(grp["lost_pkts"].sum())
        p_hat = 100.0 * lost / tot if tot > 0 else float("nan")
        lo, hi = clopper_pearson_ci(lost, tot)
        lo_pct, hi_pct = 100.0 * lo, 100.0 * hi

        if len(grp) >= 2 and lost > 0:
            table = np.column_stack(
                [grp["lost_pkts"].to_numpy(), (grp["total_pkts"] - grp["lost_pkts"]).to_numpy()]
            )
            _, chi2_p, _, _ = stats.chi2_contingency(table)
            chi2_s = f"{chi2_p:.4g}"
        else:
            chi2_s = "—"

        disp_mean = float(grp["disp_index"].mean())
        disp_s = f"{disp_mean:.3f}" if not math.isnan(disp_mean) else "—"
        disp_teo = 1.0 - p_cfg / 100.0

        lines.append(
            f"| {p_cfg:g} | {len(grp)} | {tot} | {lost} | {p_hat:.4f} | [{lo_pct:.4f}, {hi_pct:.4f}] | {chi2_s} | {disp_s} | {disp_teo:.4f} |"
        )
        plot_rows.append(
            {
                "p_cfg": p_cfg,
                "p_hat": p_hat,
                "err_lo": p_hat - lo_pct,
                "err_hi": hi_pct - p_hat,
                "disp_mean": disp_mean,
                "disp_teo": disp_teo,
            }
        )

    # Gráfico
    pdf = pd.DataFrame(plot_rows)
    fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(12, 4.8))
    if not pdf.empty:
        ax1.plot(pdf["p_cfg"], pdf["p_cfg"], "k--", label="p configurado")
        ax1.errorbar(
            pdf["p_cfg"],
            pdf["p_hat"],
            yerr=[pdf["err_lo"], pdf["err_hi"]],
            fmt="o",
            capsize=4,
            label="Medido (IC 95% Clopper-Pearson)",
        )
        ax1.set_xscale("log")
        ax1.set_yscale("log")
        ax1.set_xlabel("Pérdida configurada p (%)")
        ax1.set_ylabel("Pérdida medida (%)")
        ax1.set_title("T1 Pérdida UDP: Calibración")
        ax1.grid(True, which="both", alpha=0.3)
        ax1.legend()

        x_pos = np.arange(len(pdf))
        ax2.bar(x_pos, pdf["disp_mean"], width=0.45, alpha=0.75, label="Dispersión empírica (Var/media)")
        ax2.plot(x_pos, pdf["disp_teo"], "ro--", label="Teórico independiente (1 − p)")
        ax2.set_xticks(x_pos)
        ax2.set_xticklabels([f"{p:g}%" for p in pdf["p_cfg"]])
        ax2.set_xlabel("Pérdida configurada p")
        ax2.set_ylabel("Índice de dispersión")
        ax2.set_title("Independencia de pérdidas por intervalo")
        ax2.grid(True, alpha=0.3)
        ax2.legend()

    fig.tight_layout()
    fig.savefig(root / "t1_perdida.png", dpi=150)
    plt.close(fig)

    return "\n".join(lines) + "\n", df


def analyze_t1(root: Path) -> None:
    sec_cap, _ = analyze_capacidad(root)
    sec_rtt, _ = analyze_rtt(root)
    sec_loss, _ = analyze_perdida(root)

    md = "\n".join(
        [
            f"# Resultados — T1 Calibración (`{root}`)",
            "",
            sec_cap,
            sec_rtt,
            sec_loss,
        ]
    )
    out_md = root / "resumen.md"
    out_md.write_text(md, encoding="utf-8")
    print(f"Resumen escrito en: {out_md}")


def parse_args() -> argparse.Namespace:
    import analizar_t2
    import analizar_t3
    import analizar_t4
    import analizar_t5

    parser = argparse.ArgumentParser(description="Análisis Parte 1 (TCP: T1–T5)")
    sub = parser.add_subparsers(dest="exp", required=True)

    p_t1 = sub.add_parser("t1-calibracion", help="Analiza los resultados de T1")
    p_t1.add_argument("--dir", default="results/t1-calibracion", help="Directorio de resultados")

    p_t2 = sub.add_parser("t2-ventana", help="Analiza los resultados de T2")
    analizar_t2.add_arguments(p_t2)

    p_t3 = sub.add_parser("t3-buffer", help="Analiza los resultados de T3")
    analizar_t3.add_arguments(p_t3)

    p_t4 = sub.add_parser("t4-perdida", help="Analiza los resultados de T4")
    analizar_t4.add_arguments(p_t4)

    p_t5 = sub.add_parser("t5-equidad", help="Analiza los resultados de T5")
    analizar_t5.add_arguments(p_t5)

    import analizar_h1
    import analizar_h2
    import analizar_h3
    import analizar_h4
    import analizar_h5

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
    if args.exp == "t1-calibracion":
        analyze_t1(Path(args.dir))
        return 0
    if args.exp == "t2-ventana":
        import analizar_t2
        analizar_t2.analyze(Path(args.dir))
        return 0
    if args.exp == "t3-buffer":
        import analizar_t3
        analizar_t3.analyze(Path(args.dir))
        return 0
    if args.exp == "t4-perdida":
        import analizar_t4
        analizar_t4.analyze(Path(args.dir))
        return 0
    if args.exp == "t5-equidad":
        import analizar_t5
        analizar_t5.analyze(Path(args.dir))
        return 0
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
