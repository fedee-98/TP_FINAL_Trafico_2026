#!/usr/bin/env python3
"""Análisis estadístico, Red de Jackson y simulador de tándem de H4: CPU -> enlace."""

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
    ETA,
    batch_means_ci,
    little_law_metrics,
    load_pedidos,
    load_series_runs,
    mm1_et,
    rho_from_cgroup,
    sim_tandem_2stage,
    t_ci_95,
)


def analyze(root: Path) -> None:
    runs = load_series_runs(root, "tandem")
    if not runs:
        out_md = root / "resumen.md"
        out_md.parent.mkdir(parents=True, exist_ok=True)
        out_md.write_text("# Resultados — H4 Tándem CPU -> enlace\n\n_Sin datos disponibles._\n", encoding="utf-8")
        return

    rows = []
    for run_dir, meta in runs:
        df, counts = load_pedidos(run_dir, drop_warmup=True)
        if len(df) < 10:
            continue
        p = meta["params"]
        arr = df["t_send"].to_numpy(dtype=float)
        s1 = df["handler_time"].to_numpy(dtype=float)
        eff_link_Bps = ETA * float(p["link_rate_mbit"]) * 1e6 / 8.0
        s2 = df["r_bytes"].to_numpy(dtype=float) / eff_link_Bps
        resp = df["resp_time"].to_numpy(dtype=float)

        little = little_law_metrics(df)
        lam = little["lam"]
        rho1 = lam * float(np.mean(s1))
        rho2 = lam * float(np.mean(s2))
        rho_cg = rho_from_cgroup(meta, "api1")

        # Red de Jackson usando ρ_cgroup real, E[S1_eff] = ρ_cgroup / λ y latencia base c0 = 2.2 ms
        c0_base_s = 0.0022
        rho1_eff = rho_cg if (not math.isnan(rho_cg) and rho_cg > 0) else rho1
        s1_eff = (rho1_eff / lam) if (lam > 0 and rho1_eff > 0) else float(np.mean(s1))

        et_jackson = mm1_et(s1_eff, rho1_eff) + mm1_et(float(np.mean(s2)), rho2) + c0_base_s
        t_sim = sim_tandem_2stage(arr, s1, s2) + c0_base_s

        bm_mean, bm_half = batch_means_ci(resp * 1000.0, n_batches=20)
        rows.append(
            {
                "rho_cpu": float(p["rho_cpu_cfg"]),
                "rho_red": float(p["rho_red_cfg"]),
                "label": f"({p['rho_cpu_cfg']:.1f}, {p['rho_red_cfg']:.1f})",
                "rep": p["rep"],
                "rho1_med": rho1,
                "rho2_med": rho2,
                "rho_cg": rho_cg,
                "et_med_ms": bm_mean,
                "et_bm_ci_ms": bm_half,
                "et_jackson_ms": et_jackson * 1000.0,
                "et_sim_ms": float(np.mean(t_sim) * 1000.0),
                "L_little": little["L_little"],
                "L_emp": little["L_emp"],
                "errors": counts["errors"],
            }
        )

    df_all = pd.DataFrame(rows)
    lines = [
        f"# Resultados — H4 Tándem CPU → Enlace (`{root}`)",
        "",
        "Comparación frente a **Red de Jackson** ($E[T] = \\frac{E[S_1]}{1-\\rho_1} + \\frac{E[S_2]}{1-\\rho_2} + \\text{RTT}_0$) "
        "y **simulación de traza de 2 etapas**.",
        "",
        "| $(\\rho_{\\text{cpu}}, \\rho_{\\text{red}})$ | $\\rho_1$ med. | $\\rho_{\\text{cg}}$ | $\\rho_2$ med. | Medido (ms) | IC 95% (±ms) | Jackson (ms) | Sim. 2 etapas (ms) | Error vs Sim (%) |",
        "| :---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
    ]
    summary = []
    for (rc, rn), grp in df_all.groupby(["rho_cpu", "rho_red"], sort=True):
        if len(grp) >= 2:
            m_et, ci_et, _ = t_ci_95(grp["et_med_ms"].to_numpy())
        else:
            m_et = float(grp["et_med_ms"].iloc[0])
            ci_et = float(grp["et_bm_ci_ms"].iloc[0])
        ci_s = f"{ci_et:.2f}" if not math.isnan(ci_et) else "—"
        et_j = float(grp["et_jackson_ms"].mean())
        et_s = float(grp["et_sim_ms"].mean())
        err_sim = 100.0 * (m_et - et_s) / et_s if et_s > 0 else float("nan")
        rcg = float(grp["rho_cg"].mean())
        rcg_s = f"{rcg:.3f}" if not math.isnan(rcg) else "—"
        lines.append(
            f"| ({rc:.1f}, {rn:.1f}) | {grp['rho1_med'].mean():.3f} | {rcg_s} | {grp['rho2_med'].mean():.3f} | "
            f"{m_et:.2f} | {ci_s} | {et_j:.2f} | {et_s:.2f} | {err_sim:+.1f}% |"
        )
        summary.append(
            {
                "label": f"({rc:.1f}, {rn:.1f})",
                "med": m_et,
                "ci": 0.0 if math.isnan(ci_et) else ci_et,
                "jackson": et_j,
                "sim": et_s,
            }
        )

    sdf = pd.DataFrame(summary)
    fig, ax = plt.subplots(figsize=(8.5, 5.0))
    x = np.arange(len(sdf))
    w = 0.26
    ax.bar(x - w, sdf["med"], w, yerr=sdf["ci"], capsize=4, label="Medido")
    ax.bar(x, sdf["jackson"], w, label="Jackson (M/M/1 × 2)")
    ax.bar(x + w, sdf["sim"], w, label="Sim. traza 2 etapas")
    ax.set_xticks(x)
    ax.set_xticklabels(sdf["label"])
    ax.set_xlabel("Par (ρ_cpu, ρ_red)")
    ax.set_ylabel("Tiempo de respuesta medio E[T] (ms)")
    ax.set_title("H4 Tándem CPU → Enlace: Medido vs Jackson vs Simulación")
    ax.grid(True, axis="y", alpha=0.3)
    ax.legend()
    fig.tight_layout()
    fig.savefig(root / "h4_tandem.png", dpi=150)
    plt.close(fig)

    out_md = root / "resumen.md"
    out_md.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"Resumen escrito en: {out_md}")


def add_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--dir", default="results/h4-tandem", help="Directorio de resultados")


def main() -> int:
    parser = argparse.ArgumentParser(description="Análisis H4: Tándem CPU -> enlace")
    add_arguments(parser)
    args = parser.parse_args()
    analyze(Path(args.dir))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
