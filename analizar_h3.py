#!/usr/bin/env python3
"""Análisis estadístico, insensibilidad, E[T|S], simulador PS y distfit de H3: M/G/1-PS."""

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

from analizar_http import (
    batch_means_ci,
    fit_sojourn_distfit,
    little_law_metrics,
    load_pedidos,
    load_series_runs,
    mm1_et,
    rho_from_cgroup,
    sim_ps,
    t_ci_95,
)


def analyze(root: Path) -> None:
    runs = load_series_runs(root, "ps")
    if not runs:
        out_md = root / "resumen.md"
        out_md.parent.mkdir(parents=True, exist_ok=True)
        out_md.write_text("# Resultados — H3 M/G/1-PS\n\n_Sin datos disponibles._\n", encoding="utf-8")
        return

    rows = []
    cond_pools: dict[float, list[tuple[np.ndarray, np.ndarray]]] = {}
    distfit_pools: dict[tuple[str, float], list[np.ndarray]] = {}

    for run_dir, meta in runs:
        df, counts = load_pedidos(run_dir, drop_warmup=True)
        if len(df) < 10:
            continue
        p = meta["params"]
        dist = p["dist"]
        rho_cfg = float(p["rho_cfg"])

        arr = df["t_send"].to_numpy(dtype=float)
        # En PS el servicio real es cpu_used (ya que handler_time incluye el tiempo compartido)
        svc = df["cpu_used"].to_numpy(dtype=float)
        hdl = df["handler_time"].to_numpy(dtype=float)
        resp = df["resp_time"].to_numpy(dtype=float)

        mean_s = float(np.mean(svc))
        little = little_law_metrics(df)
        lam = little["lam"]
        rho_req = lam * mean_s
        rho_cg = rho_from_cgroup(meta, "api1")

        # Modelo PS usando ρ_cgroup real, E[S_eff] = ρ_cgroup / λ y latencia base c0 = 2.2 ms
        c0_base_s = 0.0022
        rho_eff = rho_cg if (not math.isnan(rho_cg) and rho_cg > 0) else rho_req
        mean_s_eff = (rho_eff / lam) if (lam > 0 and rho_eff > 0) else mean_s

        et_ps_teo = mm1_et(mean_s_eff, rho_eff) + c0_base_s
        t_sim = sim_ps(arr, svc) + c0_base_s

        bm_mean, bm_half = batch_means_ci(resp * 1000.0, n_batches=20)
        rows.append(
            {
                "dist": dist,
                "rho_cfg": rho_cfg,
                "rep": p["rep"],
                "rho_req": rho_req,
                "rho_cg": rho_cg,
                "et_med_ms": bm_mean,
                "et_bm_ci_ms": bm_half,
                "hdl_med_ms": float(np.mean(hdl) * 1000.0),
                "ext_ms": float(np.mean(resp - hdl) * 1000.0),
                "et_teo_ms": et_ps_teo * 1000.0,
                "et_sim_ms": float(np.mean(t_sim) * 1000.0),
                "L_little": little["L_little"],
                "L_emp": little["L_emp"],
                "errors": counts["errors"],
            }
        )
        if dist in ("exp", "h2"):
            cond_pools.setdefault(rho_cfg, []).append((svc * 1000.0, resp * 1000.0))
        distfit_pools.setdefault((dist, rho_cfg), []).append(resp * 1000.0)

    df_all = pd.DataFrame(rows)
    lines = [
        f"# Resultados — H3 M/G/1-PS (`{root}`)",
        "",
        "## 1. Insensibilidad a la distribución de $S$: $E[T] = E[S] / (1 - \\rho)$",
        "",
        "| Dist. | $\\rho_{\\text{cfg}}$ | $\\rho_{\\text{req}}$ | $\\rho_{\\text{cgroup}}$ | Total medido (ms) | IC 95% (±ms) | Handler (ms) | Externo (ms) | Teórico PS (ms) | Sim. PS (ms) |",
        "| :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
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
            f"| {dist} | {rho_cfg:.1f} | {grp['rho_req'].mean():.3f} | {rcg_s} | {m_et:.2f} | {ci_s} | "
            f"{grp['hdl_med_ms'].mean():.2f} | {grp['ext_ms'].mean():.2f} | {grp['et_teo_ms'].mean():.2f} | {grp['et_sim_ms'].mean():.2f} |"
        )
        summary.append(
            {
                "dist": dist,
                "rho_cfg": rho_cfg,
                "et_med": m_et,
                "ci": 0.0 if math.isnan(ci_et) else ci_et,
                "et_teo": grp["et_teo_ms"].mean(),
                "et_sim": grp["et_sim_ms"].mean(),
            }
        )

    # Gráfico 1: Insensibilidad
    sdf = pd.DataFrame(summary)
    fig, ax = plt.subplots(figsize=(8.0, 4.8))
    for dist in ("det", "exp", "h2"):
        sub = sdf[sdf["dist"] == dist].sort_values("rho_cfg")
        if sub.empty:
            continue
        ax.errorbar(sub["rho_cfg"], sub["et_med"], yerr=sub["ci"], marker="o", capsize=4, label=f"{dist} (medido)")
    teo_grp = sdf.groupby("rho_cfg")["et_teo"].mean().reset_index()
    ax.plot(teo_grp["rho_cfg"], teo_grp["et_teo"], "k--", lw=1.8, label="Teórico E[S]/(1−ρ)")
    ax.set_xlabel("Utilización configurada ρ")
    ax.set_ylabel("Tiempo de respuesta medio E[T] (ms)")
    ax.set_title("H3 M/G/1-PS: Insensibilidad a la distribución de servicio")
    ax.grid(True, alpha=0.3)
    ax.legend()
    fig.tight_layout()
    fig.savefig(root / "h3_ps_insensibilidad.png", dpi=150)
    plt.close(fig)

    # Gráfico 2: E[T | S = s] vs s / (1 - rho)
    lines.extend(["", "## 2. Linealidad condicional $E[T \\mid S = s] = s / (1 - \\rho)$", ""])
    lines.append("| $\\rho_{\\text{cfg}}$ | Pendiente empírica | Pendiente teórica $1/(1-\\rho)$ | $R^2$ |")
    lines.append("| ---: | ---: | ---: | ---: |")

    fig, ax = plt.subplots(figsize=(8.0, 4.8))
    for rho_cfg in sorted(cond_pools.keys()):
        s_all = np.concatenate([x[0] for x in cond_pools[rho_cfg]])
        t_all = np.concatenate([x[1] for x in cond_pools[rho_cfg]])
        p95_s = float(np.percentile(s_all, 95))
        bins = np.linspace(0.0, p95_s, 11)
        bx, by = [], []
        for i in range(len(bins) - 1):
            mask = (s_all >= bins[i]) & (s_all < bins[i + 1])
            if np.sum(mask) >= 10:
                bx.append(float(np.mean(s_all[mask])))
                by.append(float(np.mean(t_all[mask])))
        if len(bx) >= 3:
            lr = stats.linregress(bx, by)
            lines.append(f"| {rho_cfg:.1f} | {lr.slope:.3f} | {1.0/(1.0 - rho_cfg):.3f} | {lr.rvalue**2:.4f} |")
            ax.plot(bx, by, "o-", label=f"ρ={rho_cfg:.1f} (pend={lr.slope:.2f}, teo={1/(1-rho_cfg):.2f})")

    ax.set_xlabel("Demanda de CPU S (ms)")
    ax.set_ylabel("Tiempo de respuesta condicional E[T | S] (ms)")
    ax.set_title("H3 M/G/1-PS: Linealidad de E[T | S]")
    ax.grid(True, alpha=0.3)
    ax.legend(fontsize=8)
    fig.tight_layout()
    fig.savefig(root / "h3_ps_condicional.png", dpi=150)
    plt.close(fig)

    # distfit en PS (exp vs h2 a rho=0.7 o el primero disponible)
    lines.extend(["", "## 3. Ajuste de distribuciones de *sojourn time* (`distfit`)", ""])
    target_rho = 0.7 if ("exp", 0.7) in distfit_pools else sorted({r for _, r in distfit_pools})[0]
    for dist in ("exp", "h2"):
        key = (dist, target_rho)
        if key not in distfit_pools:
            continue
        rank = fit_sojourn_distfit(
            np.concatenate(distfit_pools[key]),
            f"H3 PS {dist} (ρ={target_rho})",
            out_png=root / f"h3_distfit_{dist}.png",
        )
        if not rank.empty:
            lines.append(f"### Escenario PS `{dist}` ($\\rho = {target_rho}$)")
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
    parser.add_argument("--dir", default="results/h3-ps", help="Directorio de resultados")


def main() -> int:
    parser = argparse.ArgumentParser(description="Análisis H3: M/G/1-PS")
    add_arguments(parser)
    args = parser.parse_args()
    analyze(Path(args.dir))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
