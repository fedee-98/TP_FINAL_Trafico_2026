#!/usr/bin/env python3
"""Análisis estadístico, Erlang C, P-K, simuladores de despacho y distfit de H5: HAProxy."""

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
    little_law_metrics,
    load_pedidos,
    load_series_runs,
    mmk_et,
    pk_et,
    rho_from_cgroup,
    sim_multiserver,
    t_ci_95,
)

POLICY_ORDER = ["central", "leastconn", "random2", "roundrobin", "random"]


def analyze(root: Path) -> None:
    runs = load_series_runs(root, "k2")
    if not runs:
        out_md = root / "resumen.md"
        out_md.parent.mkdir(parents=True, exist_ok=True)
        out_md.write_text("# Resultados — H5 Balanceo con HAProxy\n\n_Sin datos disponibles._\n", encoding="utf-8")
        return

    rows = []
    distfit_pools: dict[tuple[str, float], list[np.ndarray]] = {}

    for run_dir, meta in runs:
        df, counts = load_pedidos(run_dir, drop_warmup=True)
        if len(df) < 10:
            continue
        p = meta["params"]
        k = int(p["k_servers"])
        policy = p["policy"]
        rho_cfg = float(p["rho_cfg"])

        arr = df["t_send"].to_numpy(dtype=float)
        svc = df["handler_time"].to_numpy(dtype=float)
        resp = df["resp_time"].to_numpy(dtype=float)
        sids = df["server_id"].astype(str).tolist() if "server_id" in df.columns else [""] * len(df)

        mean_s = float(np.mean(svc))
        var_s = float(np.var(svc, ddof=1))
        c2_s = var_s / (mean_s ** 2) if mean_s > 0 else 1.0
        little = little_law_metrics(df)
        lam = little["lam"]
        rho_med = lam * mean_s / k

        # Utilización real promediada en los cgroups de api1..apiK + E[S_eff] = K*ρ_cg/λ + c0 = 2.2 ms
        c0_base_s = 0.0022
        cg_vals = [rho_from_cgroup(meta, f"api{j}") for j in range(1, k + 1)]
        cg_valid = [v for v in cg_vals if not math.isnan(v) and v > 0]
        rho_cg = float(np.mean(cg_valid)) if cg_valid else float("nan")
        rho_eff = rho_cg if (not math.isnan(rho_cg) and rho_cg > 0) else rho_med
        mean_s_eff = (k * rho_eff / lam) if (lam > 0 and rho_eff > 0) else mean_s
        c2_s_eff = var_s / (mean_s_eff ** 2) if mean_s_eff > 0 else c2_s

        et_pk_rand = pk_et(mean_s_eff, c2_s_eff, rho_eff) + c0_base_s
        et_erlang_c = mmk_et(k, mean_s_eff, rho_eff) + c0_base_s
        et_sim_pol = float(np.mean(sim_multiserver(arr, svc, k=k, policy=policy, seed=int(meta["semilla"])))) + c0_base_s
        et_sim_rep = float(np.mean(sim_multiserver(arr, svc, k=k, policy="replay", server_ids=sids))) + c0_base_s

        # Balance de reparto entre api1 y api2
        cnt_api1 = sum(1 for s in sids if s == "api1")
        share_api1 = 100.0 * cnt_api1 / len(sids) if sids else float("nan")

        bm_mean, bm_half = batch_means_ci(resp * 1000.0, n_batches=20)
        rows.append(
            {
                "k": k,
                "policy": policy,
                "rho_cfg": rho_cfg,
                "rep": p["rep"],
                "rho_med": rho_med,
                "et_med_ms": bm_mean,
                "et_bm_ci_ms": bm_half,
                "et_pk_ms": et_pk_rand * 1000.0,
                "et_erlang_ms": et_erlang_c * 1000.0,
                "et_sim_pol_ms": et_sim_pol * 1000.0,
                "et_sim_rep_ms": et_sim_rep * 1000.0,
                "share_api1_pct": share_api1,
                "errors": counts["errors"],
            }
        )
        distfit_pools.setdefault((policy, rho_cfg), []).append(resp * 1000.0)

    df_all = pd.DataFrame(rows)
    lines = [
        f"# Resultados — H5 Balanceo con HAProxy (`{root}`, $K = 2$)",
        "",
        "Orden teórico esperado: `central ≤ leastconn ≲ random2 < roundrobin < random`.",
        "",
        "## 1. Comparación de políticas: Medido vs P-K (`random`), Erlang C (`central`) y Simuladores de traza",
        "",
        "| $\\rho_{\\text{cfg}}$ | Política | $\\rho_{\\text{med}}$ | Medido (ms) | IC 95% (±ms) | Sim. política (ms) | Sim. replay HAProxy (ms) | Erlang C (ms) | P-K random (ms) | Reparto api1 (%) |",
        "| ---: | :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
    ]

    summary = []
    for rho_cfg in sorted(df_all["rho_cfg"].unique()):
        sub_r = df_all[df_all["rho_cfg"] == rho_cfg]
        for policy in POLICY_ORDER:
            grp = sub_r[sub_r["policy"] == policy]
            if grp.empty:
                continue
            if len(grp) >= 2:
                m_et, ci_et, _ = t_ci_95(grp["et_med_ms"].to_numpy())
            else:
                m_et = float(grp["et_med_ms"].iloc[0])
                ci_et = float(grp["et_bm_ci_ms"].iloc[0])
            ci_s = f"{ci_et:.2f}" if not math.isnan(ci_et) else "—"
            lines.append(
                f"| {rho_cfg:.1f} | `{policy}` | {grp['rho_med'].mean():.3f} | {m_et:.2f} | {ci_s} | "
                f"{grp['et_sim_pol_ms'].mean():.2f} | {grp['et_sim_rep_ms'].mean():.2f} | "
                f"{grp['et_erlang_ms'].mean():.2f} | {grp['et_pk_ms'].mean():.2f} | {grp['share_api1_pct'].mean():.1f}% |"
            )
            summary.append(
                {
                    "rho_cfg": rho_cfg,
                    "policy": policy,
                    "med": m_et,
                    "ci": 0.0 if math.isnan(ci_et) else ci_et,
                    "sim_pol": grp["et_sim_pol_ms"].mean(),
                    "erlang": grp["et_erlang_ms"].mean(),
                    "pk": grp["et_pk_ms"].mean(),
                }
            )

    # Gráfico H5: Barras comparativas por rho
    sdf = pd.DataFrame(summary)
    rhos = sorted(sdf["rho_cfg"].unique())
    fig, axes = plt.subplots(1, len(rhos), figsize=(6.2 * len(rhos), 5.0), squeeze=False)
    for ax, rho_cfg in zip(axes[0], rhos):
        sub = sdf[sdf["rho_cfg"] == rho_cfg].set_index("policy").reindex([p for p in POLICY_ORDER if p in sdf["policy"].values]).dropna()
        x = np.arange(len(sub))
        w = 0.35
        ax.bar(x - w / 2, sub["med"], w, yerr=sub["ci"], capsize=4, label="Medido (HAProxy)")
        ax.bar(x + w / 2, sub["sim_pol"], w, alpha=0.8, label="Sim. traza política")
        ax.axhline(float(sub["erlang"].mean()), color="green", linestyle="--", label="Erlang C (central)")
        ax.axhline(float(sub["pk"].mean()), color="red", linestyle=":", label="P-K (random)")
        ax.set_xticks(x)
        ax.set_xticklabels(sub.index, rotation=15)
        ax.set_ylabel("Tiempo de respuesta medio E[T] (ms)")
        ax.set_title(f"H5 Balanceo K=2 (ρ = {rho_cfg:.1f})")
        ax.grid(True, axis="y", alpha=0.3)
        ax.legend(fontsize=8)

    fig.tight_layout()
    fig.savefig(root / "h5_balanceo.png", dpi=150)
    plt.close(fig)

    # distfit comparando random vs central al mayor rho disponible
    lines.extend(["", "## 2. Ajuste de distribuciones de *sojourn time* (`distfit`)", ""])
    target_rho = max(rhos)
    for policy in ("central", "random"):
        key = (policy, target_rho)
        if key not in distfit_pools:
            continue
        rank = fit_sojourn_distfit(
            np.concatenate(distfit_pools[key]),
            f"H5 {policy} (K=2, ρ={target_rho})",
            out_png=root / f"h5_distfit_{policy}.png",
        )
        if not rank.empty:
            lines.append(f"### Política `{policy}` ($\\rho = {target_rho}$)")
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
    parser.add_argument("--dir", default="results/h5-balanceo", help="Directorio de resultados")


def main() -> int:
    parser = argparse.ArgumentParser(description="Análisis H5: Balanceo con HAProxy")
    add_arguments(parser)
    args = parser.parse_args()
    analyze(Path(args.dir))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
