#!/usr/bin/env python3
"""Análisis estadístico, P-K, Kingman, Lindley y distfit de H2: M/G/1 FIFO."""

from __future__ import annotations

import argparse
import math
from pathlib import Path

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np
import pandas as pd

from analizar_http import (
    batch_means_ci,
    fit_sojourn_distfit,
    kingman_et,
    little_law_metrics,
    load_pedidos,
    load_series_runs,
    md1_et,
    mm1_et,
    pk_et,
    rho_from_cgroup,
    sim_lindley_fifo,
    t_ci_95,
)


def analyze(root: Path) -> None:
    runs = load_series_runs(root, "fifo")
    if not runs:
        out_md = root / "resumen.md"
        out_md.parent.mkdir(parents=True, exist_ok=True)
        out_md.write_text("# Resultados — H2 M/G/1 FIFO\n\n_Sin datos disponibles._\n", encoding="utf-8")
        return

    rows = []
    distfit_pools: dict[tuple[str, float], list[np.ndarray]] = {}

    for run_dir, meta in runs:
        df, counts = load_pedidos(run_dir, drop_warmup=True)
        if len(df) < 10:
            continue
        p = meta["params"]
        dist = p["dist"]
        rho_cfg = float(p["rho_cfg"])

        arr = df["t_send"].to_numpy(dtype=float)
        svc = df["handler_time"].to_numpy(dtype=float)
        resp = df["resp_time"].to_numpy(dtype=float)
        c0_mean = float(np.mean(resp - svc))

        mean_s = float(np.mean(svc))
        var_s = float(np.var(svc, ddof=1))
        c2_s = var_s / (mean_s ** 2) if mean_s > 0 else 0.0

        inter_a = np.diff(arr)
        c2_a = float(np.var(inter_a, ddof=1) / (np.mean(inter_a) ** 2)) if len(inter_a) > 2 else 1.0

        little = little_law_metrics(df)
        lam = little["lam"]
        rho_req = lam * mean_s
        rho_cg = rho_from_cgroup(meta, "api1")

        # Modelos analíticos usando ρ_cgroup real, E[S_eff] = ρ_cgroup / λ y latencia base c0 = 2.2 ms
        c0_base_s = 0.0022
        rho_eff = rho_cg if (not math.isnan(rho_cg) and rho_cg > 0) else rho_req
        mean_s_eff = (rho_eff / lam) if (lam > 0 and rho_eff > 0) else mean_s
        c2_s_eff = var_s / (mean_s_eff ** 2) if mean_s_eff > 0 else c2_s

        et_pk = pk_et(mean_s_eff, c2_s_eff, rho_eff) + c0_base_s
        et_king = kingman_et(mean_s_eff, c2_a, c2_s_eff, rho_eff) + c0_base_s
        et_mm1 = mm1_et(mean_s_eff, rho_eff) + c0_base_s
        et_md1 = md1_et(mean_s_eff, rho_eff) + c0_base_s

        # Simulador de traza de Lindley
        t_sim = sim_lindley_fifo(arr, svc) + c0_base_s
        et_sim = float(np.mean(t_sim))

        bm_mean, bm_half = batch_means_ci(resp * 1000.0, n_batches=20)
        rows.append(
            {
                "dist": dist,
                "rho_cfg": rho_cfg,
                "rep": p["rep"],
                "n_req": len(df),
                "errors": counts["errors"],
                "lam": lam,
                "mean_s_ms": mean_s * 1000.0,
                "c2_s": c2_s,
                "c2_a": c2_a,
                "rho_req": rho_req,
                "rho_cg": rho_cg,
                "et_med_ms": bm_mean,
                "et_bm_ci_ms": bm_half,
                "et_pk_ms": et_pk * 1000.0,
                "et_king_ms": et_king * 1000.0,
                "et_mm1_ms": et_mm1 * 1000.0,
                "et_md1_ms": et_md1 * 1000.0,
                "et_sim_ms": et_sim * 1000.0,
                "L_little": little["L_little"],
                "L_emp": little["L_emp"],
                "delay_send_ms": float(df["delay_send"].mean() * 1000.0),
            }
        )
        distfit_pools.setdefault((dist, rho_cfg), []).append(resp * 1000.0)

    df_all = pd.DataFrame(rows)
    lines = [
        f"# Resultados — H2 M/G/1 FIFO (`{root}`)",
        "",
        "## 1. Comparación de $E[T]$: Medición vs Pollaczek-Khinchine, Kingman y Lindley (ms)",
        "",
        "| Dist. | $\\rho_{\\text{cfg}}$ | $\\rho_{\\text{req}}$ | $\\rho_{\\text{cgroup}}$ | $c_s^2$ | Medido (ms) | IC 95% (±ms) | P-K (ms) | Kingman (ms) | Lindley (ms) | Little $L=\\lambda W$ vs $L_{\\text{emp}}$ |",
        "| :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | :---: |",
    ]

    summary = []
    for (dist, rho_cfg), grp in df_all.groupby(["dist", "rho_cfg"], sort=True):
        if len(grp) >= 2:
            m_et, ci_et, _ = t_ci_95(grp["et_med_ms"].to_numpy())
        else:
            m_et = float(grp["et_med_ms"].iloc[0])
            ci_et = float(grp["et_bm_ci_ms"].iloc[0])
        ci_s = f"{ci_et:.2f}" if not math.isnan(ci_et) else "—"
        rcg = float(grp["rho_cg"].mean())
        rcg_s = f"{rcg:.3f}" if not math.isnan(rcg) else "—"
        lines.append(
            f"| {dist} | {rho_cfg:.1f} | {grp['rho_req'].mean():.3f} | {rcg_s} | {grp['c2_s'].mean():.2f} | "
            f"{m_et:.2f} | {ci_s} | {grp['et_pk_ms'].mean():.2f} | {grp['et_king_ms'].mean():.2f} | "
            f"{grp['et_sim_ms'].mean():.2f} | {grp['L_little'].mean():.2f} / {grp['L_emp'].mean():.2f} |"
        )
        summary.append(
            {
                "dist": dist,
                "rho_cfg": rho_cfg,
                "et_med": m_et,
                "ci": 0.0 if math.isnan(ci_et) else ci_et,
                "et_pk": grp["et_pk_ms"].mean(),
                "et_sim": grp["et_sim_ms"].mean(),
            }
        )

    # Gráfico principal H2: E[T] vs rho para det, exp, h2
    sdf = pd.DataFrame(summary)
    fig, ax = plt.subplots(figsize=(8.5, 5.2))
    colors = {"det": "tab:blue", "exp": "tab:orange", "h2": "tab:red"}
    for dist in ("det", "exp", "h2"):
        sub = sdf[sdf["dist"] == dist].sort_values("rho_cfg")
        if sub.empty:
            continue
        c = colors[dist]
        ax.errorbar(sub["rho_cfg"], sub["et_med"], yerr=sub["ci"], marker="o", capsize=4, color=c, label=f"{dist} (medido)")
        ax.plot(sub["rho_cfg"], sub["et_pk"], "--", color=c, alpha=0.75, label=f"{dist} (P-K)")
        ax.plot(sub["rho_cfg"], sub["et_sim"], ":", marker="x", color=c, alpha=0.8, label=f"{dist} (Lindley)")

    ax.set_xlabel("Utilización configurada ρ")
    ax.set_ylabel("Tiempo de respuesta medio E[T] (ms)")
    ax.set_title("H2 M/G/1 FIFO: Efecto de c² (Medido vs P-K vs Simulación Lindley)")
    ax.grid(True, alpha=0.3)
    ax.legend(fontsize=8, ncol=2)
    fig.tight_layout()
    fig.savefig(root / "h2_fifo_pk.png", dpi=150)
    plt.close(fig)

    # Ajuste de distribuciones con distfit (M/M/1 exp vs M/G/1 H2 a rho=0.7 o mayor disponible)
    lines.extend(["", "## 2. Ajuste de distribuciones de *sojourn time* (`distfit`)", ""])
    target_rho = 0.7 if ("exp", 0.7) in distfit_pools else sorted({r for _, r in distfit_pools})[0]
    for dist in ("exp", "h2"):
        key = (dist, target_rho)
        if key not in distfit_pools:
            continue
        samples = np.concatenate(distfit_pools[key])
        png_path = root / f"h2_distfit_{dist}.png"
        rank = fit_sojourn_distfit(samples, f"H2 FIFO {dist} (ρ={target_rho})", out_png=png_path)
        if not rank.empty:
            lines.append(f"### Escenario `{dist}` ($\\rho = {target_rho}$)")
            lines.append("")
            lines.append("| Pos. | Distribución | RSS (`score`) | `loc` | `scale` |")
            lines.append("| ---: | :--- | ---: | ---: | ---: |")
            for pos, (_, r) in enumerate(rank.iterrows(), 1):
                lines.append(
                    f"| {pos} | `{r['name']}` | {float(r['score']):.5g} | {float(r['loc']):.3f} | {float(r['scale']):.3f} |"
                )
            lines.append("")

    out_md = root / "resumen.md"
    out_md.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"Resumen escrito en: {out_md}")


def add_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--dir", default="results/h2-fifo", help="Directorio de resultados")


def main() -> int:
    parser = argparse.ArgumentParser(description="Análisis H2: M/G/1 FIFO")
    add_arguments(parser)
    args = parser.parse_args()
    analyze(Path(args.dir))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
