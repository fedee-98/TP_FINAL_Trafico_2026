#!/usr/bin/env python3
"""Análisis estadístico y gráficos del experimento T2: Ventana y BDP."""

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

RATE_MBIT = 100.0


def extract_iperf_tcp(iperf: dict[str, Any]) -> dict[str, float]:
    """Extrae goodput (descartando 1er intervalo tras -O), srtt y ventana efectiva.

    En modo reverse (-R), el emisor es el servidor, por lo que `rtt`/`mean_rtt` y
    `snd_wnd` del emisor se leen prioritariamente desde `server_output_json`
    (habilitado con `iperf3 -s -J` + `--get-server-output`), convirtiendo µs a ms.
    """
    valid_ivs = [
        iv
        for iv in iperf.get("intervals", [])
        if not iv.get("sum", {}).get("omitted", False)
    ]
    if len(valid_ivs) <= 1:
        return {
            "goodput_mbit": float("nan"),
            "srtt_ms": float("nan"),
            "snd_wnd_bytes": float("nan"),
            "sock_bufsize": float("nan"),
        }

    trimmed = valid_ivs[1:]
    goodputs = [iv["sum"]["bits_per_second"] / 1e6 for iv in trimmed]
    goodput_mbit = float(np.mean(goodputs))

    # Fuente del emisor: server_output_json (en -R) o raíz (en modo normal)
    srv_json = iperf.get("server_output_json") or {}
    sources = [srv_json, iperf] if srv_json else [iperf]

    # 1. srtt en ms (iperf3 reporta en microsegundos)
    srtt_ms = float("nan")
    for src in sources:
        # Priorizar intervalos del emisor (descartando -O y el 1er intervalo tras -O)
        src_valid = [
            iv
            for iv in src.get("intervals", [])
            if not iv.get("sum", {}).get("omitted", False)
        ]
        src_trimmed = src_valid[1:] if len(src_valid) > 1 else src_valid
        rtts = []
        for iv in src_trimmed:
            for st in iv.get("streams", []):
                if st.get("rtt", 0) > 0:
                    rtts.append(float(st["rtt"]) / 1000.0)
        if rtts:
            srtt_ms = float(np.mean(rtts))
            break
        # Respaldo: end.streams[].sender.mean_rtt (o rtt)
        end_streams = src.get("end", {}).get("streams", [])
        if end_streams:
            sender = end_streams[0].get("sender", {})
            val = sender.get("mean_rtt") or sender.get("rtt") or 0
            if val > 0:
                srtt_ms = float(val) / 1000.0
                break

    # 2. Ventana efectiva (snd_wnd del emisor en bytes)
    snd_wnd_bytes = float("nan")
    for src in sources:
        src_valid = [
            iv
            for iv in src.get("intervals", [])
            if not iv.get("sum", {}).get("omitted", False)
        ]
        src_trimmed = src_valid[1:] if len(src_valid) > 1 else src_valid
        snd_wnds = []
        for iv in src_trimmed:
            for st in iv.get("streams", []):
                if st.get("snd_wnd", 0) > 0:
                    snd_wnds.append(float(st["snd_wnd"]))
        if snd_wnds:
            snd_wnd_bytes = float(np.mean(snd_wnds))
            break
        end_streams = src.get("end", {}).get("streams", [])
        if end_streams:
            sender = end_streams[0].get("sender", {})
            if sender.get("max_snd_wnd", 0) > 0:
                snd_wnd_bytes = float(sender["max_snd_wnd"])
                break

    # 3. Buffer de socket asignado por Linux en el receptor/cliente
    start = iperf.get("start", {})
    sock_bufsize = float(
        start.get("rcvbuf_actual", 0)
        or start.get("sock_bufsize", 0)
        or start.get("test_start", {}).get("window", 0)
        or 0
    )
    if sock_bufsize <= 0:
        sock_bufsize = float("nan")

    return {
        "goodput_mbit": goodput_mbit,
        "srtt_ms": srtt_ms,
        "snd_wnd_bytes": snd_wnd_bytes,
        "sock_bufsize": sock_bufsize,
    }


def extract_queue_stats(cola_path: Path, omit_s: float) -> dict[str, float]:
    """Calcula cola media y p95 (en bytes) del tbf desde cola.jsonl tras omit_s + 1 s."""
    if not cola_path.is_file():
        return {"q_mean_bytes": float("nan"), "q_p95_bytes": float("nan"), "q_samples": 0}
    records = []
    for line in cola_path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        try:
            rec = json.loads(line)
        except json.JSONDecodeError:
            continue
        t = rec.get("t", 0.0)
        backlog = None
        for qd in rec.get("qdiscs", []):
            if qd.get("kind") == "tbf":
                backlog = float(qd.get("bytes", qd.get("backlog", 0)))
                # tc -s -j qdisc show usa el campo "backlog" para ocupación instantánea en bytes
                if "backlog" in qd:
                    backlog = float(qd["backlog"])
                break
        if backlog is not None:
            records.append((t, backlog))

    if not records:
        return {"q_mean_bytes": float("nan"), "q_p95_bytes": float("nan"), "q_samples": 0}
    t0 = records[0][0]
    vals = np.array([b for t, b in records if (t - t0) >= (omit_s + 1.0)], dtype=float)
    if len(vals) == 0:
        vals = np.array([b for _, b in records], dtype=float)
    return {
        "q_mean_bytes": float(np.mean(vals)),
        "q_p95_bytes": float(np.percentile(vals, 95)),
        "q_samples": int(len(vals)),
    }


def analyze_fija(root: Path) -> str:
    runs = load_series_runs(root, "fija")
    if not runs:
        return "## 1. Serie Ventana Fija\n\n_Sin datos disponibles._\n"

    rows = []
    for run_dir, meta in runs:
        iperf = json.loads((run_dir / "iperf.json").read_text(encoding="utf-8"))
        m = extract_iperf_tcp(iperf)
        if math.isnan(m["goodput_mbit"]):
            continue
        p = meta["params"]
        w_req_bytes = float(p["window_kb"]) * 1024.0
        rtt_cfg_s = float(p["rtt_ms"]) / 1000.0
        srtt_s = m["srtt_ms"] / 1000.0 if not math.isnan(m["srtt_ms"]) else float("nan")
        w_eff = m["snd_wnd_bytes"] if not math.isnan(m["snd_wnd_bytes"]) else w_req_bytes

        pred_cfg = min(ETA * RATE_MBIT, (w_req_bytes * 8.0 / rtt_cfg_s) / 1e6)
        pred_srtt = (
            min(ETA * RATE_MBIT, (w_eff * 8.0 / srtt_s) / 1e6)
            if not math.isnan(srtt_s) and srtt_s > 0
            else float("nan")
        )
        rows.append(
            {
                "corrida": meta["corrida"],
                "W_kb": float(p["window_kb"]),
                "W_req_bytes": w_req_bytes,
                "W_eff_bytes": w_eff,
                "sock_bufsize": m["sock_bufsize"],
                "rtt_cfg_ms": float(p["rtt_ms"]),
                "srtt_ms": m["srtt_ms"],
                "alg": p["alg"],
                "rep": p["rep"],
                "goodput_mbit": m["goodput_mbit"],
                "w_over_rtt_cfg_mbit": (w_req_bytes * 8.0 / rtt_cfg_s) / 1e6,
                "w_over_srtt_mbit": (w_eff * 8.0 / srtt_s) / 1e6 if not math.isnan(srtt_s) and srtt_s > 0 else float("nan"),
                "pred_cfg_mbit": pred_cfg,
                "pred_srtt_mbit": pred_srtt,
            }
        )

    df = pd.DataFrame(rows)
    if df.empty:
        return "## 1. Serie Ventana Fija\n\n_Sin corridas válidas._\n"

    lines = [
        "## 1. Serie Ventana Fija (`iperf3 -w`)",
        "",
        "### Ventana efectiva reportada por Linux (`iperf3 -J`)",
        "",
        "| W pedido (kB) | `sock_bufsize` medio (kB) | `snd_wnd` medio (kB) | Relación `snd_wnd / W_pedido` |",
        "| ---: | ---: | ---: | ---: |",
    ]
    for w_kb, grp in df.groupby("W_kb", sort=True):
        sb = grp["sock_bufsize"].mean() / 1024.0
        sw = grp["W_eff_bytes"].mean() / 1024.0
        ratio = sw / w_kb if w_kb > 0 else float("nan")
        sb_s = f"{sb:.1f}" if not math.isnan(sb) else "—"
        lines.append(f"| {w_kb:.0f} | {sb_s} | {sw:.1f} | {ratio:.2f} |")

    # Regresión log(x) vs log(W/RTT) estrictamente en la región limitada por ventana
    cap_lim = 0.85 * ETA * RATE_MBIT
    lines.extend(
        [
            "",
            "### Regresión log-log en la región limitada por ventana (`W/RTT < 0.85·ηC`)",
            "",
            "| Algoritmo | Base RTT | N puntos | Pendiente | IC 95% pendiente (±) | $R^2$ |",
            "| :--- | :--- | ---: | ---: | ---: | ---: |",
        ]
    )

    for alg in sorted(df["alg"].unique()):
        sub = df[df["alg"] == alg]
        for label, col_x in (("RTT configurado (W_req)", "w_over_rtt_cfg_mbit"), ("srtt medido (W_eff)", "w_over_srtt_mbit")):
            reg_df = sub[(sub[col_x] < cap_lim) & (sub[col_x] > 0) & (sub["goodput_mbit"] > 0)].dropna(subset=[col_x, "goodput_mbit"])
            if len(reg_df) >= 3:
                lx = np.log10(reg_df[col_x].to_numpy())
                ly = np.log10(reg_df["goodput_mbit"].to_numpy())
                lr = stats.linregress(lx, ly)
                tcrit = float(stats.t.ppf(0.975, df=len(reg_df) - 2))
                ci_half = tcrit * lr.stderr
                lines.append(
                    f"| {alg} | {label} | {len(reg_df)} | {lr.slope:.4f} | {ci_half:.4f} | {lr.rvalue**2:.4f} |"
                )
            else:
                lines.append(f"| {alg} | {label} | {len(reg_df)} | — | — | — |")

    # Gráfico T2 ventana fija
    fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(13, 5.2))
    eta_c = ETA * RATE_MBIT
    xs_line = np.logspace(0, 3, 200)
    ys_line = np.minimum(eta_c, xs_line)

    ax1.plot(xs_line, ys_line, "k--", lw=1.8, label=r"$\min(\eta C,\ W/\mathrm{RTT})$")
    ax2.plot(xs_line, ys_line, "k--", lw=1.8, label=r"$\min(\eta C,\ W_{\mathrm{eff}}/\mathrm{srtt})$")

    for alg, grp in df.groupby("alg"):
        g_agg = grp.groupby(["W_kb", "rtt_cfg_ms"], as_index=False).agg(
            x_cfg=("w_over_rtt_cfg_mbit", "mean"),
            x_srtt=("w_over_srtt_mbit", "mean"),
            y=("goodput_mbit", "mean"),
        )
        ax1.scatter(g_agg["x_cfg"], g_agg["y"], s=28, alpha=0.8, label=alg)
        ax2.scatter(g_agg["x_srtt"], g_agg["y"], s=28, alpha=0.8, label=alg)

    for ax, xlabel, title in (
        (ax1, r"$W_{\mathrm{pedido}} / \mathrm{RTT}_{\mathrm{cfg}}$ (Mbit/s)", "T2 Ventana fija: usando RTT configurado"),
        (ax2, r"$W_{\mathrm{eff}} / \mathrm{srtt}$ (Mbit/s)", "T2 Ventana fija: usando srtt y ventana efectiva"),
    ):
        ax.set_xscale("log")
        ax.set_yscale("log")
        ax.set_xlabel(xlabel)
        ax.set_ylabel("Goodput medido (Mbit/s)")
        ax.set_title(title)
        ax.grid(True, which="both", alpha=0.3)
        ax.legend()

    fig.tight_layout()
    fig.savefig(root / "t2_ventana_fija.png", dpi=150)
    plt.close(fig)

    return "\n".join(lines) + "\n"


def analyze_libre(root: Path) -> str:
    runs = load_series_runs(root, "libre")
    if not runs:
        return "## 2. Serie Ventana Libre (`B = BDP`)\n\n_Sin datos disponibles._\n"

    rows = []
    for run_dir, meta in runs:
        iperf = json.loads((run_dir / "iperf.json").read_text(encoding="utf-8"))
        m = extract_iperf_tcp(iperf)
        p = meta["params"]
        q = extract_queue_stats(run_dir / "cola.jsonl", omit_s=float(p["omit_s"]))
        eta_c = ETA * float(p["rate_mbit"])
        bdp = float(p["bdp_bytes"])
        rows.append(
            {
                "rtt_ms": float(p["rtt_ms"]),
                "alg": p["alg"],
                "rep": p["rep"],
                "goodput_mbit": m["goodput_mbit"],
                "util_pct": 100.0 * m["goodput_mbit"] / eta_c,
                "srtt_ms": m["srtt_ms"],
                "q_mean_kb": q["q_mean_bytes"] / 1024.0,
                "q_frac_bdp": q["q_mean_bytes"] / bdp if bdp > 0 else float("nan"),
            }
        )

    df = pd.DataFrame(rows)
    lines = [
        "## 2. Serie Ventana Libre (`B = BDP`, `C = 100 Mbit/s`)",
        "",
        "| RTT (ms) | Algoritmo | n | Goodput (Mbit/s) | Utilización (%) | IC 95% util (±%) | Cola media (kB) | Cola / BDP | srtt medio (ms) |",
        "| ---: | :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
    ]
    summary = []
    for (rtt_ms, alg), grp in df.groupby(["rtt_ms", "alg"], sort=True):
        u_mean, u_half, _ = t_ci_95(grp["util_pct"].to_numpy())
        gp_mean = float(grp["goodput_mbit"].mean())
        q_kb = float(grp["q_mean_kb"].mean())
        q_frac = float(grp["q_frac_bdp"].mean())
        srtt = float(grp["srtt_ms"].mean())
        u_half_s = f"{u_half:.2f}" if not math.isnan(u_half) else "—"
        lines.append(
            f"| {rtt_ms:.0f} | {alg} | {len(grp)} | {gp_mean:.2f} | {u_mean:.2f}% | {u_half_s} | {q_kb:.1f} | {q_frac:.2f} | {srtt:.2f} |"
        )
        summary.append(
            {
                "rtt_ms": rtt_ms,
                "alg": alg,
                "u_mean": u_mean,
                "u_half": 0.0 if math.isnan(u_half) else u_half,
                "q_frac": q_frac,
            }
        )

    sdf = pd.DataFrame(summary)
    fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(12, 4.8))
    algs = sorted(sdf["alg"].unique())
    rtts = sorted(sdf["rtt_ms"].unique())
    x = np.arange(len(algs))
    width = 0.35
    for idx, rtt_ms in enumerate(rtts):
        sub = sdf[sdf["rtt_ms"] == rtt_ms].set_index("alg").reindex(algs)
        offset = (idx - (len(rtts) - 1) / 2.0) * width
        ax1.bar(x + offset, sub["u_mean"], width, yerr=sub["u_half"], capsize=4, label=f"RTT={rtt_ms:.0f} ms")
        ax2.bar(x + offset, sub["q_frac"], width, label=f"RTT={rtt_ms:.0f} ms")

    ax1.axhline(100.0, color="k", linestyle="--", alpha=0.6)
    ax1.set_xticks(x)
    ax1.set_xticklabels(algs)
    ax1.set_ylabel("Utilización respecto de η·C (%)")
    ax1.set_title("T2 Ventana libre: Utilización (B = BDP)")
    ax1.grid(True, axis="y", alpha=0.3)
    ax1.legend()

    ax2.set_xticks(x)
    ax2.set_xticklabels(algs)
    ax2.set_ylabel("Cola media / BDP")
    ax2.set_title("T2 Ventana libre: Ocupación media de cola")
    ax2.grid(True, axis="y", alpha=0.3)
    ax2.legend()

    fig.tight_layout()
    fig.savefig(root / "t2_ventana_libre.png", dpi=150)
    plt.close(fig)

    return "\n".join(lines) + "\n"


def analyze(root: Path) -> None:
    sec_fija = analyze_fija(root)
    sec_libre = analyze_libre(root)
    md = "\n".join(
        [
            f"# Resultados — T2 Ventana y BDP (`{root}`)",
            "",
            sec_fija,
            sec_libre,
        ]
    )
    out_md = root / "resumen.md"
    out_md.write_text(md, encoding="utf-8")
    print(f"Resumen escrito en: {out_md}")


def add_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--dir", default="results/t2-ventana", help="Directorio de resultados")


def main() -> int:
    parser = argparse.ArgumentParser(description="Análisis T2: Ventana y BDP")
    add_arguments(parser)
    args = parser.parse_args()
    analyze(Path(args.dir))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
