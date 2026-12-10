#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.10"
# dependencies = ["numpy", "pillow"]
# ///
"""Generate aggregate registration metric visualizations for single runs and method comparisons.

Produces publication-style, anti-aliased multi-panel PNG dashboards (and paired comparison TSVs)
comparing `antsRegistrationSyN.sh` vs `antsRegistration_affine_SyN.sh` across:
  - Foreground similarity distributions (NMI, 5x5x5 Local NCC, 3D NGF, 3D Gradient-CC) vs Identity
  - Ground-truth overlap (Dice, sparse Dice, template Dice, mask Dice) and landmark TRE (mm)
  - Per-pair log-log runtime scatter with 1x / 2x / 5x / 10x speedup contours
  - Per-species paired metric deltas and speedup distributions
  - Diffeomorphic Jacobian determinant regularity (min det(J) and folding fraction)

Usage:
  benchmark/tools/plot_benchmark.py --baseline smoke-synscript-tune --candidate smoke-wrapper-tune
  benchmark/tools/plot_benchmark.py --single smoke-wrapper-tune
"""
import argparse
import csv
import math
import os
import statistics
from collections import defaultdict
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageFont

SPECIES_ORDER = ["human", "macaque", "marmoset", "mouse", "rat"]
SPECIES_COLORS = {
    "human": (0, 114, 178),      # Okabe-Ito blue
    "macaque": (230, 159, 0),    # Okabe-Ito orange
    "marmoset": (0, 158, 115),   # Okabe-Ito bluish green
    "mouse": (204, 121, 167),    # Okabe-Ito purple
    "rat": (213, 94, 0),         # Okabe-Ito vermilion
}
DEFAULT_COLOR = (86, 180, 233)

BG_CANVAS = (244, 247, 251)
BG_CARD = (255, 255, 255)
BORDER_CARD = (206, 216, 228)
GRID_LINE = (228, 234, 242)
INK_DARK = (18, 26, 38)
INK_MED = (72, 85, 102)
INK_LIGHT = (120, 134, 152)
GREEN_GOOD = (16, 138, 78)
AMBER_WARN = (196, 120, 12)
RED_BAD = (204, 45, 45)
BLUE_ACCENT = (22, 104, 178)

FONT_CANDIDATES = {
    (False, False): [
        "/usr/share/fonts/opentype/cantarell/Cantarell-Regular.otf",
        "/usr/share/fonts/opentype/urw-base35/NimbusSans-Regular.otf",
        "/usr/share/fonts/opentype/linux-libertine/LinBiolinum_R.otf",
    ],
    (True, False): [
        "/usr/share/fonts/opentype/cantarell/Cantarell-Bold.otf",
        "/usr/share/fonts/opentype/urw-base35/NimbusSans-Bold.otf",
        "/usr/share/fonts/opentype/linux-libertine/LinBiolinum_RB.otf",
    ],
    (False, True): [
        "/usr/share/fonts/opentype/linux-libertine/LinLibertine_M.otf",
        "/usr/share/fonts/opentype/cantarell/Cantarell-Regular.otf",
    ],
    (True, True): [
        "/usr/share/fonts/opentype/linux-libertine/LinLibertine_M.otf",
        "/usr/share/fonts/opentype/cantarell/Cantarell-Bold.otf",
    ],
}
_FONT_CACHE = {}


def _font(size, bold=False, mono=False):
    key = (int(size), bool(bold), bool(mono))
    if key in _FONT_CACHE:
        return _FONT_CACHE[key]
    for p in FONT_CANDIDATES[(bool(bold), bool(mono))]:
        if os.path.exists(p):
            try:
                f = ImageFont.truetype(p, int(size))
                _FONT_CACHE[key] = f
                return f
            except OSError:
                continue
    try:
        f = ImageFont.load_default(size=int(size))
    except TypeError:
        f = ImageFont.load_default()
    _FONT_CACHE[key] = f
    return f


def _fval(v):
    if v in ("", None, "nan", "NaN"):
        return None
    try:
        x = float(v)
        return None if math.isnan(x) or math.isinf(x) else x
    except (TypeError, ValueError):
        return None


def _med(xs):
    vals = [x for x in xs if x is not None and not math.isnan(x)]
    return float(statistics.median(vals)) if vals else None


def _iqr(xs):
    vals = [x for x in xs if x is not None and not math.isnan(x)]
    if len(vals) < 2:
        return (vals[0], vals[0]) if vals else (None, None)
    q25, q75 = np.percentile(vals, [25, 75])
    return float(q25), float(q75)


def _fmt(v, nd=3, signed=False):
    if v is None or (isinstance(v, float) and math.isnan(v)):
        return "n/a"
    return f"{v:+.{nd}f}" if signed else f"{v:.{nd}f}"


def _sp_color(sp):
    return SPECIES_COLORS.get(sp, DEFAULT_COLOR)


def _jitter(seed_str, half_width):
    h = 2166136261
    for ch in seed_str.encode():
        h = ((h ^ ch) * 16777619) & 0xFFFFFFFF
    u = (h % 10000) / 10000.0
    return (2.0 * u - 1.0) * half_width


def _draw_card(draw, box, title=None, subtitle=None, S=2):
    x0, y0, x1, y1 = [int(c * S) for c in box]
    draw.rounded_rectangle([x0, y0, x1, y1], radius=8 * S, fill=BG_CARD, outline=BORDER_CARD, width=S)
    if title:
        draw.text((x0 + 14 * S, y0 + 9 * S), title, fill=INK_DARK, font=_font(14 * S, bold=True))
    if subtitle:
        tw = draw.textlength(title or "", font=_font(14 * S, bold=True))
        draw.text((x0 + 20 * S + int(tw), y0 + 11 * S), subtitle, fill=INK_MED, font=_font(11 * S))


def _draw_dashed_line(draw, p0, p1, fill, width=2, dash=8, gap=6):
    x0, y0 = p0
    x1, y1 = p1
    dx, dy = x1 - x0, y1 - y0
    dist = math.hypot(dx, dy)
    if dist < 1e-3:
        return
    ux, uy = dx / dist, dy / dist
    pos = 0.0
    while pos < dist:
        end = min(pos + dash, dist)
        draw.line([(x0 + ux * pos, y0 + uy * pos), (x0 + ux * end, y0 + uy * end)], fill=fill, width=width)
        pos += dash + gap


def _draw_boxplot(draw, cx, ys, y_to_px, half_w, S=2, color=(50, 65, 85)):
    vals = sorted(v for v in ys if v is not None)
    if not vals:
        return
    p5, q25, med, q75, p95 = np.percentile(vals, [5, 25, 50, 75, 95])
    y_p5, y_q25, y_med, y_q75, y_p95 = [y_to_px(v) for v in (p5, q25, med, q75, p95)]
    top_box, bot_box = min(y_q25, y_q75), max(y_q25, y_q75)
    if bot_box - top_box < 2 * S:
        bot_box = top_box + 2 * S
    # Whiskers
    draw.line([(cx, y_p95), (cx, top_box)], fill=color, width=int(1.5 * S))
    draw.line([(cx, bot_box), (cx, y_p5)], fill=color, width=int(1.5 * S))
    cap = int(half_w * 0.45)
    draw.line([(cx - cap, y_p95), (cx + cap, y_p95)], fill=color, width=int(1.5 * S))
    draw.line([(cx - cap, y_p5), (cx + cap, y_p5)], fill=color, width=int(1.5 * S))
    # IQR box + median
    fill_rgba = tuple(int(0.88 * 255 + 0.12 * c) for c in color)
    draw.rectangle([cx - half_w, top_box, cx + half_w, bot_box], fill=fill_rgba, outline=color, width=int(1.5 * S))
    draw.line([(cx - half_w, y_med), (cx + half_w, y_med)], fill=INK_DARK, width=int(2.6 * S))


def _nice_ticks(vmin, vmax, n=5):
    if vmax <= vmin:
        return [vmin]
    span = vmax - vmin
    raw = span / max(n - 1, 1)
    mag = 10 ** math.floor(math.log10(raw))
    for mult in (1, 2, 2.5, 5, 10):
        step = mult * mag
        if span / step <= n + 1:
            break
    lo = math.floor(vmin / step) * step
    hi = math.ceil(vmax / step) * step
    ticks = []
    t = lo
    while t <= hi + 0.5 * step:
        if vmin - 0.15 * span <= t <= vmax + 0.15 * span:
            ticks.append(round(t, 6))
        t += step
    return ticks or [vmin, vmax]


def _load_rows(run_dir: Path):
    res_path = run_dir / "results.tsv"
    if not res_path.exists():
        raise FileNotFoundError(f"Missing {res_path}")
    with open(res_path) as f:
        rows = list(csv.DictReader(f, delimiter="\t"))
    tmpl = []
    tg = run_dir / "tmpl_groups.tsv"
    if tg.exists():
        with open(tg) as f:
            tmpl = list(csv.DictReader(f, delimiter="\t"))
    return rows, tmpl


def write_comparison_tsv(base_rows, cand_rows, out_tsv: Path):
    b_by = {r["pair_id"]: r for r in base_rows}
    c_by = {r["pair_id"]: r for r in cand_rows}
    pids = sorted(b_by.keys() & c_by.keys())
    cols = [
        "pair_id", "direction", "species", "dataset_id", "pair_type", "metric",
        "base_status", "cand_status", "base_runtime_s", "cand_runtime_s", "speedup_x",
        "identity_value", "base_value", "cand_value", "cand_minus_base_signed",
        "base_inv_cons_mm", "cand_inv_cons_mm",
        "nmi_identity", "base_nmi", "cand_nmi", "delta_nmi",
        "ncc_identity", "base_ncc", "cand_ncc", "delta_ncc",
        "ngf_identity", "base_ngf", "cand_ngf", "delta_ngf",
        "grad_cc_identity", "base_grad_cc", "cand_grad_cc", "delta_grad_cc",
        "base_jac_neg_frac", "cand_jac_neg_frac", "base_jac_min", "cand_jac_min",
    ]
    higher = {"dice": 1, "sparse_dice": 1, "mask_dice": 1, "tmpl_dice": 1,
              "tre": -1, "tmpl_tre": -1, "scanner_space": -1}
    with open(out_tsv, "w", newline="") as f:
        w = csv.DictWriter(f, cols, delimiter="\t", lineterminator="\n")
        w.writeheader()
        for pid in pids:
            b, c = b_by[pid], c_by[pid]
            tb, tc = _fval(b.get("runtime_s")), _fval(c.get("runtime_s"))
            sp_x = round(tb / tc, 3) if (tb and tc and tc > 0) else ""
            vb, vc = _fval(b.get("value")), _fval(c.get("value"))
            sgn = higher.get(c.get("metric", ""), 0)
            dv = round(sgn * (vc - vb), 4) if (vb is not None and vc is not None and sgn != 0) else ""
            row = {
                "pair_id": pid,
                "direction": c.get("direction") or ("rev" if pid.endswith("_rev") else "fwd"),
                "species": c.get("species", b.get("species", "")),
                "dataset_id": c.get("dataset_id", b.get("dataset_id", "")),
                "pair_type": c.get("pair_type", b.get("pair_type", "")),
                "metric": c.get("metric", b.get("metric", "")),
                "base_status": b.get("status", ""),
                "cand_status": c.get("status", ""),
                "base_runtime_s": b.get("runtime_s", ""),
                "cand_runtime_s": c.get("runtime_s", ""),
                "speedup_x": sp_x,
                "identity_value": c.get("baseline") or b.get("baseline", ""),
                "base_value": b.get("value", ""),
                "cand_value": c.get("value", ""),
                "cand_minus_base_signed": dv,
                "base_inv_cons_mm": b.get("inv_cons_mm", ""),
                "cand_inv_cons_mm": c.get("inv_cons_mm", ""),
                "base_jac_neg_frac": b.get("jac_neg_frac", ""),
                "cand_jac_neg_frac": c.get("jac_neg_frac", ""),
                "base_jac_min": b.get("jac_min", ""),
                "cand_jac_min": c.get("jac_min", ""),
            }
            for k in ("nmi", "ncc", "ngf", "grad_cc"):
                ib = _fval(c.get(f"{k}_identity"))
                if ib is None:
                    ib = _fval(b.get(f"{k}_identity"))
                xb, xc = _fval(b.get(k)), _fval(c.get(k))
                row[f"{k}_identity"] = round(ib, 4) if ib is not None else ""
                row[f"base_{k}"] = round(xb, 4) if xb is not None else ""
                row[f"cand_{k}"] = round(xc, 4) if xc is not None else ""
                row[f"delta_{k}"] = round(xc - xb, 4) if (xb is not None and xc is not None) else ""
            w.writerow(row)


def render_comparison(baseline_dir: Path, candidate_dir: Path, out_png: Path, out_tsv: Path | None = None):
    """Render 2200x1480 aggregate comparison dashboard between baseline (SyN.sh) and candidate (wrapper)."""
    base_rows, base_tmpl = _load_rows(baseline_dir)
    cand_rows, cand_tmpl = _load_rows(candidate_dir)
    if out_tsv is not None:
        write_comparison_tsv(base_rows, cand_rows, out_tsv)

    b_by = {r["pair_id"]: r for r in base_rows}
    c_by = {r["pair_id"]: r for r in cand_rows}
    pids = sorted(b_by.keys() & c_by.keys())
    if not pids:
        raise RuntimeError(f"No overlapping pair_ids between {baseline_dir} and {candidate_dir}")

    base_lbl = baseline_dir.name
    cand_lbl = candidate_dir.name

    S = 2
    W, H = 2200, 1480
    img = Image.new("RGB", (W * S, H * S), BG_CANVAS)
    draw = ImageDraw.Draw(img)

    # ---- Header Banner ----
    draw.rectangle([0, 0, W * S, 58 * S], fill=(19, 32, 52))
    title = f"ANTs Registration Benchmark Comparison:  {base_lbl} (SyN.sh)  vs  {cand_lbl} (affine_SyN.sh)"
    draw.text((24 * S, 11 * S), title, fill=(255, 255, 255), font=_font(18 * S, bold=True))
    n_rev_hdr = sum(p.endswith("_rev") for p in pids)
    n_fwd_hdr = len(pids) - n_rev_hdr
    dir_note = f" ({n_fwd_hdr} fwd A->B + {n_rev_hdr} rev B->A)" if (n_fwd_hdr and n_rev_hdr) else ""
    sub = f"{len(pids)} matched registrations{dir_note} across {len({c_by[p]['species'] for p in pids})} species"
    draw.text((24 * S, 35 * S), sub, fill=(182, 202, 226), font=_font(12 * S))

    # Species Legend in Top-Right Header
    lx = W - 580
    draw.text((lx * S, 20 * S), "Species:", fill=(200, 215, 232), font=_font(12 * S, bold=True))
    lx += 66
    for sp in SPECIES_ORDER:
        col = _sp_color(sp)
        draw.ellipse([(lx * S, 21 * S), ((lx + 12) * S, 33 * S)], fill=col, outline=(255, 255, 255), width=S)
        draw.text(((lx + 17) * S, 19 * S), sp.capitalize(), fill=(240, 245, 252), font=_font(12 * S))
        lx += 96

    # ---- KPI Summary Cards (y = 68..174) ----
    b_ok = [p for p in pids if b_by[p]["status"] == "ok"]
    c_ok = [p for p in pids if c_by[p]["status"] == "ok"]
    both_ok = [p for p in pids if b_by[p]["status"] == "ok" and c_by[p]["status"] == "ok"]
    both_ok_set = set(both_ok)
    b_valid_sim = [p for p in b_ok if _fval(b_by[p].get("ngf")) is not None]
    c_valid_sim = [p for p in c_ok if _fval(c_by[p].get("ngf")) is not None]

    # Compute every side-by-side aggregate over strictly paired both_ok subsets so failures on
    # either side never bias total compute time, median speedups, folding counts, or GT medians.
    paired_times = [
        (_fval(b_by[p].get("runtime_s")), _fval(c_by[p].get("runtime_s")))
        for p in both_ok
    ]
    paired_times = [(tb, tc) for tb, tc in paired_times if tb is not None and tc is not None]
    tb_paired = [tb for tb, _ in paired_times]
    tc_paired = [tc for _, tc in paired_times]
    tb_sum = sum(tb_paired)
    tc_sum = sum(tc_paired)
    tot_speedup = (tb_sum / tc_sum) if tc_sum > 0 else float("nan")

    speedups = [tb / tc for tb, tc in paired_times if tb > 0 and tc > 0]
    med_sp = _med(speedups) or 1.0
    pct_faster = 100.0 * sum(s > 1.0 for s in speedups) / max(len(speedups), 1)

    paired_folds = [
        (_fval(b_by[p].get("jac_neg_frac")), _fval(c_by[p].get("jac_neg_frac")))
        for p in both_ok
    ]
    paired_folds = [(fb, fc) for fb, fc in paired_folds if fb is not None and fc is not None]
    b_folds = [fb for fb, _ in paired_folds]
    c_folds = [fc for _, fc in paired_folds]
    b_nfold = sum(x > 0 for x in b_folds)
    c_nfold = sum(x > 0 for x in c_folds)

    dice_kinds = {"dice", "sparse_dice", "tmpl_dice", "mask_dice"}
    paired_dice = [
        (_fval(b_by[p].get("value")), _fval(c_by[p].get("value")),
         _fval(c_by[p].get("baseline") or b_by[p].get("baseline")))
        for p in both_ok if c_by[p].get("metric") in dice_kinds
    ]
    paired_dice = [(vb, vc, vi) for vb, vc, vi in paired_dice if vb is not None and vc is not None]
    b_dice = [vb for vb, _, _ in paired_dice]
    c_dice = [vc for _, vc, _ in paired_dice]
    i_dice = [vi for _, _, vi in paired_dice if vi is not None]

    paired_tre = [
        (_fval(b_by[p].get("value")), _fval(c_by[p].get("value")))
        for p in both_ok if c_by[p].get("metric") in {"tre", "tmpl_tre"}
    ]
    paired_tre = [(vb, vc) for vb, vc in paired_tre if vb is not None and vc is not None]
    b_tre = [vb for vb, _ in paired_tre]
    c_tre = [vc for _, vc in paired_tre]

    paired_gcc = [_fval(c_by[p].get("grad_cc")) - _fval(b_by[p].get("grad_cc"))
                  for p in both_ok if _fval(c_by[p].get("grad_cc")) is not None and _fval(b_by[p].get("grad_cc")) is not None]
    paired_ncc = [_fval(c_by[p].get("ncc")) - _fval(b_by[p].get("ncc"))
                  for p in both_ok if _fval(c_by[p].get("ncc")) is not None and _fval(b_by[p].get("ncc")) is not None]
    paired_ngf = [_fval(c_by[p].get("ngf")) - _fval(b_by[p].get("ngf"))
                  for p in both_ok if _fval(c_by[p].get("ngf")) is not None and _fval(b_by[p].get("ngf")) is not None]
    gcc_w = sum(d > 0.001 for d in paired_gcc)
    gcc_l = sum(d < -0.001 for d in paired_gcc)
    gcc_t = len(paired_gcc) - gcc_w - gcc_l

    kpis = [
        ("Valid Registrations",
         f"{len(c_valid_sim)}/{len(pids)}  vs  {len(b_valid_sim)}/{len(pids)}",
         f"Status ok: {len(c_ok)} Ours vs {len(b_ok)} SyN.sh ({len(both_ok)} paired)",
         GREEN_GOOD if len(c_valid_sim) >= len(b_valid_sim) else RED_BAD),
        ("Total Pair Compute Time",
         f"{tot_speedup:.2f}x faster" if not math.isnan(tot_speedup) else "n/a",
         f"Ours: {tc_sum/60:.1f}m ({tc_sum:.0f}s) | SyN: {tb_sum/60:.1f}m ({tb_sum:.0f}s)",
         GREEN_GOOD if tot_speedup >= 1.05 else INK_DARK),
        ("Per-Pair Speedup",
         f"{med_sp:.2f}x median",
         f"Med: {_fmt(_med(tc_paired),1)}s vs {_fmt(_med(tb_paired),1)}s ({pct_faster:.0f}% faster)",
         GREEN_GOOD if med_sp >= 1.05 else INK_DARK),
        ("Paired Similarity (Ours - SyN)",
         f"gCC {gcc_w}W / {gcc_t}T / {gcc_l}L",
         f"Med Δ: gCC {_fmt(_med(paired_gcc),3,True)} | NCC {_fmt(_med(paired_ncc),3,True)} | NGF {_fmt(_med(paired_ngf),3,True)}",
         GREEN_GOOD if (_med(paired_gcc) or 0.0) >= 0.0 else BLUE_ACCENT),
        ("Ground-Truth Medians",
         f"Dice {_fmt(_med(c_dice),3)} vs {_fmt(_med(b_dice),3)}",
         f"Id Dice {_fmt(_med(i_dice),3)} | TRE {_fmt(_med(c_tre),2)} vs {_fmt(_med(b_tre),2)} mm",
         BLUE_ACCENT),
        ("Jacobian Folding (det J <= 0)",
         f"{c_nfold}/{len(c_folds)} pairs  vs  {b_nfold}/{len(b_folds)}",
         f"Max fold: {max(c_folds, default=0.0):.2e} vs {max(b_folds, default=0.0):.2e}",
         GREEN_GOOD if c_nfold <= b_nfold else AMBER_WARN),
    ]
    kw = (W - 48 - 5 * 12) / 6.0
    for idx, (kt, kv, ks, kcol) in enumerate(kpis):
        x0 = 24 + idx * (kw + 12)
        _draw_card(draw, (x0, 68, x0 + kw, 172), S=S)
        draw.text(((x0 + 12) * S, 76 * S), kt, fill=INK_MED, font=_font(11.5 * S, bold=True))
        draw.text(((x0 + 12) * S, 100 * S), kv, fill=kcol, font=_font(18.5 * S, bold=True))
        draw.text(((x0 + 12) * S, 142 * S), ks[:56], fill=INK_MED, font=_font(9.8 * S))

    # =========================================================================
    # PANEL A: 4 Foreground Similarity Metrics (x = 24..1336, y = 186..804)
    # =========================================================================
    _draw_card(draw, (24, 186, 1336, 804),
               "A. Foreground Multi-Metric Image Similarity (Identity vs SyN.sh vs affine_SyN.sh)",
               "Higher = better; lines connect identical pairs across methods", S=S)

    sim_specs = [
        ("nmi", "NMI (Global Info)", 3),
        ("ncc", "Local NCC 5x5x5 |r|", 3),
        ("ngf", "3D NGF (Edge Normals)", 3),
        ("grad_cc", "3D Grad-Mag CC", 3),
    ]
    sub_w = (1336 - 24 - 28) / 4.0
    for s_idx, (col_k, s_title, nd) in enumerate(sim_specs):
        sx0 = 38 + s_idx * sub_w
        sx1 = sx0 + sub_w - 14
        px0, py0, px1, py1 = (sx0 + 44) * S, 260 * S, (sx1 - 8) * S, 718 * S

        triples = []
        all_vals = []
        deltas = []
        n_b_nan, n_c_nan = 0, 0
        for p in pids:
            vi = _fval(c_by[p].get(f"{col_k}_identity"))
            if vi is None:
                vi = _fval(b_by[p].get(f"{col_k}_identity"))
            vb = _fval(b_by[p].get(col_k))
            vc = _fval(c_by[p].get(col_k))
            if vb is None:
                n_b_nan += 1
            if vc is None:
                n_c_nan += 1
            sp = c_by[p].get("species", b_by[p].get("species", ""))
            triples.append((p, sp, vi, vb, vc))
            for v in (vi, vb, vc):
                if v is not None:
                    all_vals.append(v)
            if vb is not None and vc is not None:
                deltas.append(vc - vb)

        vmin = min(all_vals) if all_vals else 0.0
        vmax = max(all_vals) if all_vals else 1.0
        pad = max(0.06 * (vmax - vmin), 1e-3)
        ylo, yhi = vmin - pad, vmax + pad
        y_to_px = lambda v, lo=ylo, hi=yhi, p0=py0, p1=py1: p1 - (v - lo) / max(hi - lo, 1e-9) * (p1 - p0)

        draw.text((int(sx0 * S + 6 * S), 224 * S), s_title, fill=INK_DARK, font=_font(12.5 * S, bold=True))

        # Horizontal grid + ticks
        for t in _nice_ticks(ylo, yhi, n=5):
            yy = y_to_px(t)
            if py0 <= yy <= py1:
                draw.line([(px0, yy), (px1, yy)], fill=GRID_LINE, width=S)
                lbl = f"{t:.2f}" if (yhi - ylo) > 0.08 else f"{t:.3f}"
                tw = draw.textlength(lbl, font=_font(10 * S))
                draw.text((px0 - tw - 5 * S, yy - 6 * S), lbl, fill=INK_MED, font=_font(10 * S))
        draw.rectangle([px0, py0, px1, py1], outline=BORDER_CARD, width=S)

        xs_col = [px0 + (px1 - px0) * f for f in (0.18, 0.50, 0.82)]
        col_names = ["Identity", "SyN.sh", "Ours"]
        for cx, nm in zip(xs_col, col_names):
            tw = draw.textlength(nm, font=_font(11 * S, bold=(nm == "Ours")))
            draw.text((cx - tw / 2, py1 + 6 * S), nm, fill=INK_DARK, font=_font(11 * S, bold=(nm == "Ours")))

        # Paired trajectories
        for pid, sp, vi, vb, vc in triples:
            jit = _jitter(pid, 7.5 * S)
            pts = []
            for cx, v in zip(xs_col, (vi, vb, vc)):
                if v is not None:
                    pts.append((cx + jit, y_to_px(v)))
                else:
                    pts.append(None)
            for a_pt, b_pt in ((pts[0], pts[1]), (pts[1], pts[2])):
                if a_pt and b_pt:
                    draw.line([a_pt, b_pt], fill=(208, 215, 224), width=S)

        # Boxplots
        _draw_boxplot(draw, xs_col[0], [t[2] for t in triples], y_to_px, 15 * S, S=S, color=(130, 140, 155))
        _draw_boxplot(draw, xs_col[1], [t[3] for t in triples], y_to_px, 15 * S, S=S, color=(70, 95, 130))
        _draw_boxplot(draw, xs_col[2], [t[4] for t in triples], y_to_px, 15 * S, S=S, color=(20, 115, 80))

        # Scatter points
        r_px = 3.8 * S
        for pid, sp, vi, vb, vc in triples:
            jit = _jitter(pid, 7.5 * S)
            col = _sp_color(sp)
            for cx, v in zip(xs_col, (vi, vb, vc)):
                if v is not None:
                    xx, yy = cx + jit, y_to_px(v)
                    draw.ellipse([(xx - r_px, yy - r_px), (xx + r_px, yy + r_px)],
                                 fill=col, outline=(255, 255, 255), width=S)

        # Stats footer inside subplot
        mi = _med([t[2] for t in triples])
        mb = _med([t[3] for t in triples])
        mc = _med([t[4] for t in triples])
        md = _med(deltas)
        tol = 0.001
        wins = sum(d > tol for d in deltas)
        losses = sum(d < -tol for d in deltas)
        ties = len(deltas) - wins - losses
        stat1 = f"Med: id {_fmt(mi,nd)} | SyN {_fmt(mb,nd)} | Ours {_fmt(mc,nd)}"
        stat2 = f"Δ(Ours-SyN): {_fmt(md,nd,signed=True)}  ({wins}W/{ties}T/{losses}L)"
        if n_b_nan or n_c_nan:
            stat2 += f" [NaN: {n_c_nan}v{n_b_nan}]"
        scol = GREEN_GOOD if (md is not None and md >= -0.0005) else AMBER_WARN
        draw.text((int(sx0 * S + 4 * S), 744 * S), stat1, fill=INK_MED, font=_font(10.2 * S))
        draw.text((int(sx0 * S + 4 * S), 762 * S), stat2, fill=scol, font=_font(10.5 * S, bold=True))

    # =========================================================================
    # PANEL B: Ground-Truth Overlap & Landmark TRE / Scanner Drift (x = 1352..2176, y = 186..804)
    # =========================================================================
    _draw_card(draw, (1352, 186, 2176, 804),
               "B. Independent Ground-Truth & Frame-Drift Metrics",
               "Overlap (higher = better) & Distance error in mm (lower = better)", S=S)

    # Subpanel B1: Dice / Sparse Dice / Mask Dice / Template Dice
    bx0, by0, bx1, by1 = 1408 * S, 260 * S, 1742 * S, 700 * S
    draw.text((1368 * S, 224 * S), "Label & Mask Overlap (Dice [0..1])", fill=INK_DARK, font=_font(12.5 * S, bold=True))
    overlap_triples = []
    for p in pids:
        m = c_by[p].get("metric", "")
        if m in dice_kinds:
            vi = _fval(c_by[p].get("baseline") or b_by[p].get("baseline"))
            vb = _fval(b_by[p].get("value"))
            vc = _fval(c_by[p].get("value"))
            if vb is not None or vc is not None:
                overlap_triples.append((p, c_by[p]["species"], m, vi, vb, vc))
    # Also include tmpl_groups.tsv summary points if individual tmpl_dice values were empty
    if not any(t[2] == "tmpl_dice" for t in overlap_triples):
        b_tg = {(g["metric"], g.get("direction", "fwd"), g["template"], g["eval"], g.get("split", "")): g
                for g in base_tmpl if g["metric"] == "tmpl_dice"}
        c_tg = {(g["metric"], g.get("direction", "fwd"), g["template"], g["eval"], g.get("split", "")): g
                for g in cand_tmpl if g["metric"] == "tmpl_dice"}
        tpl_species = {}
        for p in pids:
            r = c_by[p]
            if r.get("metric") == "tmpl_dice":
                tpl_species[r.get("fixed", "")] = r.get("species", "")
                tpl_species[r.get("moving", "")] = r.get("species", "")
        for gk in sorted(b_tg.keys() | c_tg.keys()):
            gb, gc = b_tg.get(gk, {}), c_tg.get(gk, {})
            vi = _fval(gc.get("mean_identity") or gb.get("mean_identity"))
            vb = _fval(gb.get("mean_value"))
            vc = _fval(gc.get("mean_value"))
            sp_g = tpl_species.get(gk[2], "other")
            overlap_triples.append((f"{gk[2]}:{gk[1]}:{gk[4]}", sp_g, "tmpl_dice", vi, vb, vc))

    y_dice_px = lambda v: by1 - np.clip(v, 0.0, 1.02) / 1.02 * (by1 - by0)
    for t in (0.0, 0.2, 0.4, 0.6, 0.8, 1.0):
        yy = y_dice_px(t)
        draw.line([(bx0, yy), (bx1, yy)], fill=GRID_LINE, width=S)
        lbl = f"{t:.1f}"
        tw = draw.textlength(lbl, font=_font(10 * S))
        draw.text((bx0 - tw - 5 * S, yy - 6 * S), lbl, fill=INK_MED, font=_font(10 * S))
    draw.rectangle([bx0, by0, bx1, by1], outline=BORDER_CARD, width=S)
    bxs = [bx0 + (bx1 - bx0) * f for f in (0.18, 0.50, 0.82)]
    for cx, nm in zip(bxs, ("Identity", "SyN.sh", "Ours")):
        tw = draw.textlength(nm, font=_font(11 * S, bold=(nm == "Ours")))
        draw.text((cx - tw / 2, by1 + 6 * S), nm, fill=INK_DARK, font=_font(11 * S, bold=(nm == "Ours")))

    for pid, sp, mkind, vi, vb, vc in overlap_triples:
        jit = _jitter(pid, 8 * S)
        pts = [(cx + jit, y_dice_px(v)) if v is not None else None for cx, v in zip(bxs, (vi, vb, vc))]
        for a_pt, b_pt in ((pts[0], pts[1]), (pts[1], pts[2])):
            if a_pt and b_pt:
                draw.line([a_pt, b_pt], fill=(200, 210, 222), width=int(1.4 * S))
    _draw_boxplot(draw, bxs[0], [t[3] for t in overlap_triples], y_dice_px, 16 * S, S=S, color=(130, 140, 155))
    _draw_boxplot(draw, bxs[1], [t[4] for t in overlap_triples], y_dice_px, 16 * S, S=S, color=(70, 95, 130))
    _draw_boxplot(draw, bxs[2], [t[5] for t in overlap_triples], y_dice_px, 16 * S, S=S, color=(20, 115, 80))
    for pid, sp, mkind, vi, vb, vc in overlap_triples:
        jit = _jitter(pid, 8 * S)
        col = _sp_color(sp)
        for cx, v in zip(bxs, (vi, vb, vc)):
            if v is not None:
                xx, yy = cx + jit, y_dice_px(v)
                if mkind == "mask_dice":
                    draw.rectangle([(xx - 4 * S, yy - 4 * S), (xx + 4 * S, yy + 4 * S)],
                                   fill=col, outline=(255, 255, 255), width=S)
                else:
                    draw.ellipse([(xx - 4.2 * S, yy - 4.2 * S), (xx + 4.2 * S, yy + 4.2 * S)],
                                 fill=col, outline=(255, 255, 255), width=S)

    if overlap_triples:
        draw.text((1368 * S, 732 * S),
                  f"n={len(overlap_triples)} | Med: id {_fmt(_med([t[3] for t in overlap_triples]),3)} -> "
                  f"SyN {_fmt(_med([t[4] for t in overlap_triples]),3)} | Ours {_fmt(_med([t[5] for t in overlap_triples]),3)}",
                  fill=INK_DARK, font=_font(10.5 * S, bold=True))
        draw.text((1368 * S, 750 * S), "Circles = anatomical label Dice; Squares = brain mask Dice",
                  fill=INK_MED, font=_font(10 * S))
    else:
        draw.text((1425 * S, 470 * S), "No label/mask pairs in split", fill=INK_LIGHT, font=_font(12 * S))

    # Subpanel B2: Landmark TRE & Scanner-Space Drift (mm, log10 scale, lower = better)
    tx0, ty0, tx1, ty1 = 1818 * S, 260 * S, 2156 * S, 700 * S
    draw.text((1774 * S, 224 * S), "TRE & Scanner Drift (mm, log scale)", fill=INK_DARK, font=_font(12.5 * S, bold=True))
    dist_triples = []
    for p in pids:
        m = c_by[p].get("metric", "")
        if m in {"tre", "tmpl_tre", "scanner_space"}:
            vi = _fval(c_by[p].get("baseline") or b_by[p].get("baseline"))
            if m == "scanner_space":
                vi = None  # identity is 0.0 by definition
            vb = _fval(b_by[p].get("value"))
            vc = _fval(c_by[p].get("value"))
            if vb is not None or vc is not None:
                dist_triples.append((p, c_by[p]["species"], m, vi, vb, vc))

    d_vals = [max(v, 0.02) for t in dist_triples for v in t[3:] if v is not None]
    d_lo = math.log10(min(d_vals)) - 0.15 if d_vals else -1.5
    d_hi = math.log10(max(d_vals)) + 0.15 if d_vals else 2.0
    y_dist_px = lambda v: ty1 - (math.log10(max(v, 10 ** d_lo)) - d_lo) / max(d_hi - d_lo, 1e-6) * (ty1 - ty0)

    for tick_mm in (0.02, 0.05, 0.1, 0.2, 0.5, 1.0, 2.0, 5.0, 10.0, 20.0, 50.0, 100.0):
        lt = math.log10(tick_mm)
        if d_lo <= lt <= d_hi:
            yy = y_dist_px(tick_mm)
            draw.line([(tx0, yy), (tx1, yy)], fill=GRID_LINE, width=S)
            lbl = f"{tick_mm:g}"
            tw = draw.textlength(lbl, font=_font(10 * S))
            draw.text((tx0 - tw - 5 * S, yy - 6 * S), lbl, fill=INK_MED, font=_font(10 * S))
    draw.rectangle([tx0, ty0, tx1, ty1], outline=BORDER_CARD, width=S)
    txs = [tx0 + (tx1 - tx0) * f for f in (0.18, 0.50, 0.82)]
    for cx, nm in zip(txs, ("Identity", "SyN.sh", "Ours")):
        tw = draw.textlength(nm, font=_font(11 * S, bold=(nm == "Ours")))
        draw.text((cx - tw / 2, ty1 + 6 * S), nm, fill=INK_DARK, font=_font(11 * S, bold=(nm == "Ours")))

    for pid, sp, mkind, vi, vb, vc in dist_triples:
        jit = _jitter(pid, 8 * S)
        pts = [(cx + jit, y_dist_px(v)) if v is not None else None for cx, v in zip(txs, (vi, vb, vc))]
        for a_pt, b_pt in ((pts[0], pts[1]), (pts[1], pts[2])):
            if a_pt and b_pt:
                draw.line([a_pt, b_pt], fill=(200, 210, 222), width=int(1.4 * S))
        col = _sp_color(sp)
        for cx, v in zip(txs, (vi, vb, vc)):
            if v is not None:
                xx, yy = cx + jit, y_dist_px(v)
                if mkind in ("tre", "tmpl_tre"):
                    draw.ellipse([(xx - 4.4 * S, yy - 4.4 * S), (xx + 4.4 * S, yy + 4.4 * S)],
                                 fill=col, outline=(20, 20, 20), width=int(1.3 * S))
                else:
                    # Triangle for scanner_space
                    rr = 4.6 * S
                    draw.polygon([(xx, yy - rr), (xx - rr, yy + rr), (xx + rr, yy + rr)],
                                 fill=col, outline=(255, 255, 255))

    tre_only = [t for t in dist_triples if t[2] in ("tre", "tmpl_tre")]
    sc_only = [t for t in dist_triples if t[2] == "scanner_space"]
    draw.text((1774 * S, 732 * S),
              f"TRE med: SyN {_fmt(_med([t[4] for t in tre_only]),2)} | Ours {_fmt(_med([t[5] for t in tre_only]),2)} mm "
              f"(id {_fmt(_med([t[3] for t in tre_only]),1)})",
              fill=INK_DARK, font=_font(10.5 * S, bold=True))
    draw.text((1774 * S, 750 * S),
              f"Drift med: SyN {_fmt(_med([t[4] for t in sc_only]),2)} | Ours {_fmt(_med([t[5] for t in sc_only]),2)} mm "
              f"(circles=TRE, triangles=drift)",
              fill=INK_MED, font=_font(9.8 * S))

    # =========================================================================
    # PANEL C: Runtime Scatter Log-Log (x = 24..710, y = 820..1456)
    # =========================================================================
    _draw_card(draw, (24, 820, 710, 1456),
               "C. Per-Pair Runtime (log-log seconds)",
               "Points below diagonal = faster in affine_SyN.sh", S=S)

    rx0, ry0, rx1, ry1 = 92 * S, 882 * S, 682 * S, 1384 * S
    rt_pts = []
    for p in pids:
        tb, tc = _fval(b_by[p].get("runtime_s")), _fval(c_by[p].get("runtime_s"))
        if b_by[p]["status"] == "ok" and c_by[p]["status"] == "ok" and tb and tc and tb > 0 and tc > 0:
            is_syn = c_by[p].get("jac_min", "") not in ("", None)
            rt_pts.append((p, c_by[p]["species"], tb, tc, tb / tc, is_syn))

    t_all = [x for pt in rt_pts for x in (pt[2], pt[3])] or [1.0, 1000.0]
    lmin = math.floor(math.log10(min(t_all)) * 2) / 2.0 - 0.15
    lmax = math.ceil(math.log10(max(t_all)) * 2) / 2.0 + 0.15
    x_rt = lambda v: rx0 + (math.log10(v) - lmin) / (lmax - lmin) * (rx1 - rx0)
    y_rt = lambda v: ry1 - (math.log10(v) - lmin) / (lmax - lmin) * (ry1 - ry0)

    for tick_s in (0.2, 0.5, 1, 2, 5, 10, 20, 50, 100, 200, 500, 1000, 2000, 5000):
        lt = math.log10(tick_s)
        if lmin <= lt <= lmax:
            xx, yy = x_rt(tick_s), y_rt(tick_s)
            draw.line([(xx, ry0), (xx, ry1)], fill=GRID_LINE, width=S)
            draw.line([(rx0, yy), (rx1, yy)], fill=GRID_LINE, width=S)
            lbl = f"{tick_s:g}s"
            tw = draw.textlength(lbl, font=_font(9.5 * S))
            draw.text((xx - tw / 2, ry1 + 6 * S), lbl, fill=INK_MED, font=_font(9.5 * S))
            draw.text((rx0 - tw - 6 * S, yy - 6 * S), lbl, fill=INK_MED, font=_font(9.5 * S))

    # Diagonal 1x, 2x, 5x, 10x speedup contours (tc = tb / factor)
    for factor, fcol, flbl, frac in ((1.0, (110, 120, 136), "1x", 0.90),
                                     (2.0, (115, 180, 142), "2x", 0.90),
                                     (5.0, (85, 165, 120), "5x", 0.90),
                                     (10.0, (55, 148, 98), "10x", 0.88)):
        lf = math.log10(factor)
        la0 = max(lmin, lmin + lf)
        la1 = min(lmax, lmax + lf)
        if la1 > la0:
            p0 = (x_rt(10 ** la0), y_rt(10 ** (la0 - lf)))
            p1 = (x_rt(10 ** la1), y_rt(10 ** (la1 - lf)))
            _draw_dashed_line(draw, p0, p1, fill=fcol, width=int(1.6 * S), dash=7 * S, gap=5 * S)
            mx = frac * p1[0] + (1.0 - frac) * p0[0]
            my = frac * p1[1] + (1.0 - frac) * p0[1]
            ftw = draw.textlength(flbl, font=_font(9.2 * S, bold=True))
            px_lbl = min(max(mx - ftw / 2, rx0 + 4 * S), rx1 - ftw - 4 * S)
            py_lbl = min(max(my - 6 * S, ry0 + 3 * S), ry1 - 14 * S)
            draw.rounded_rectangle([px_lbl - 3 * S, py_lbl - 1 * S, px_lbl + ftw + 3 * S, py_lbl + 12 * S],
                                   radius=3 * S, fill=BG_CARD)
            draw.text((px_lbl, py_lbl), flbl, fill=fcol, font=_font(9.2 * S, bold=True))

    draw.rectangle([rx0, ry0, rx1, ry1], outline=BORDER_CARD, width=S)
    draw.text(((rx0 + rx1) / 2 - 90 * S, 1412 * S), f"Baseline Runtime: {base_lbl} (s)",
              fill=INK_DARK, font=_font(11.5 * S, bold=True))
    draw.text((38 * S, 856 * S), f"Ours ({cand_lbl}, s)  [circles = SyN, triangles = Rigid/Linear]",
              fill=INK_MED, font=_font(10.2 * S))

    for pid, sp, tb, tc, spx, is_syn in rt_pts:
        xx, yy = x_rt(tb), y_rt(tc)
        col = _sp_color(sp)
        if is_syn:
            draw.ellipse([(xx - 4.8 * S, yy - 4.8 * S), (xx + 4.8 * S, yy + 4.8 * S)],
                         fill=col, outline=(255, 255, 255), width=int(1.2 * S))
        else:
            rr = 5.0 * S
            draw.polygon([(xx, yy - rr), (xx - rr, yy + rr), (xx + rr, yy + rr)],
                         fill=col, outline=(255, 255, 255))

    # Annotate top 6 most dramatic runtime differences (with vertical & horizontal boundary clamping)
    extremes = sorted(rt_pts, key=lambda x: abs(math.log10(x[4])) * (1.2 if x[2] > 20 else 0.7), reverse=True)[:6]
    placed_y = []
    f_call = _font(9.5 * S, bold=True)
    for pid, sp, tb, tc, spx, _ in sorted(extremes, key=lambda x: y_rt(x[3])):
        xx, yy = x_rt(tb), y_rt(tc)
        ctext = f"{pid} ({spx:.1f}x)"
        ctw = draw.textlength(ctext, font=f_call)
        ly = yy - 12 * S
        for py_prev in placed_y:
            if abs(ly - py_prev) < 14 * S:
                ly = py_prev + 15 * S
        ly = min(max(ly, ry0 + 4 * S), ry1 - 15 * S)
        placed_y.append(ly)
        lx_lbl = xx - ctw - 6 * S if (xx + 7 * S + ctw > rx1 - 4 * S) else xx + 7 * S
        lx_lbl = min(max(lx_lbl, rx0 + 4 * S), rx1 - ctw - 4 * S)
        draw.rounded_rectangle([lx_lbl - 2 * S, ly - 1 * S, lx_lbl + ctw + 2 * S, ly + 12 * S],
                               radius=3 * S, fill=(255, 255, 255))
        draw.text((lx_lbl, ly), ctext, fill=INK_DARK, font=f_call)

    # =========================================================================
    # PANEL D: Per-Species Paired Deltas & Speedups (x = 726..1444, y = 820..1456)
    # =========================================================================
    _draw_card(draw, (726, 820, 1444, 1456),
               "D. Per-Species Improvement Breakdown",
               "Top: Δ3D-GradCC (Ours - SyN) | Bottom: Speedup Ratio (SyN / Ours)", S=S)

    # D1 (Top): Δgrad_cc by species (y = 885..1125)
    dx0, dy0, dx1, dy1 = 822 * S, 885 * S, 1418 * S, 1125 * S
    d_gcc_by_sp = defaultdict(list)
    for p in pids:
        gb, gc = _fval(b_by[p].get("grad_cc")), _fval(c_by[p].get("grad_cc"))
        if gb is not None and gc is not None:
            d_gcc_by_sp[c_by[p]["species"]].append((p, gc - gb))
    all_dgcc = [d for xs in d_gcc_by_sp.values() for _, d in xs] or [-0.05, 0.05]
    dmax_abs = max(max(abs(min(all_dgcc)), abs(max(all_dgcc))) * 1.18, 0.04)
    x_dgcc = lambda v: dx0 + (v + dmax_abs) / (2 * dmax_abs) * (dx1 - dx0)

    for t in _nice_ticks(-dmax_abs, dmax_abs, n=5):
        xx = x_dgcc(t)
        if dx0 <= xx <= dx1:
            draw.line([(xx, dy0), (xx, dy1)], fill=GRID_LINE, width=S)
            lbl = f"{t:+.2f}"
            tw = draw.textlength(lbl, font=_font(9.5 * S))
            draw.text((xx - tw / 2, dy1 + 4 * S), lbl, fill=INK_MED, font=_font(9.5 * S))
    x_zero = x_dgcc(0.0)
    _draw_dashed_line(draw, (x_zero, dy0), (x_zero, dy1), fill=(110, 120, 135), width=int(1.8 * S))
    draw.rectangle([dx0, dy0, dx1, dy1], outline=BORDER_CARD, width=S)
    draw.text((826 * S, 864 * S), "Δ 3D Gradient-Magnitude CC (Ours − SyN.sh; right of 0 = Ours sharper)",
              fill=INK_DARK, font=_font(11 * S, bold=True))

    sp_present = [s for s in SPECIES_ORDER if any(c_by[p]["species"] == s for p in pids)]
    for idx, sp in enumerate(sp_present):
        yy = dy0 + (idx + 0.5) / max(len(sp_present), 1) * (dy1 - dy0)
        draw.line([(dx0, yy), (dx1, yy)], fill=(242, 245, 250), width=S)
        draw.text((740 * S, yy - 7 * S), sp.capitalize(), fill=_sp_color(sp), font=_font(11 * S, bold=True))
        vals = [d for _, d in d_gcc_by_sp[sp]]
        for pid, d in d_gcc_by_sp[sp]:
            xx = x_dgcc(d)
            jy = _jitter(pid, 6 * S)
            draw.ellipse([(xx - 4 * S, yy + jy - 4 * S), (xx + 4 * S, yy + jy + 4 * S)],
                         fill=_sp_color(sp), outline=(255, 255, 255), width=S)
        if vals:
            mv = _med(vals)
            mx = x_dgcc(mv)
            draw.line([(mx, yy - 11 * S), (mx, yy + 11 * S)], fill=INK_DARK, width=int(2.6 * S))

    # D2 (Bottom): Per-species Speedup Ratio (log10 scale, y = 1185..1415)
    sx0, sy0, sx1, sy1 = 822 * S, 1185 * S, 1418 * S, 1415 * S
    sp_speed = defaultdict(list)
    for pid, sp, tb, tc, spx, _ in rt_pts:
        sp_speed[sp].append((pid, spx))
    s_vals = [v for xs in sp_speed.values() for _, v in xs] or [0.5, 5.0]
    sl_lo = min(-0.4, math.log10(min(s_vals)) - 0.1)
    sl_hi = max(1.1, math.log10(max(s_vals)) + 0.1)
    x_sp = lambda v: sx0 + (math.log10(max(v, 10 ** sl_lo)) - sl_lo) / (sl_hi - sl_lo) * (sx1 - sx0)

    for tick_x in (0.25, 0.5, 1.0, 2.0, 5.0, 10.0, 20.0, 50.0):
        lt = math.log10(tick_x)
        if sl_lo <= lt <= sl_hi:
            xx = x_sp(tick_x)
            draw.line([(xx, sy0), (xx, sy1)], fill=GRID_LINE, width=S)
            lbl = f"{tick_x:g}x"
            tw = draw.textlength(lbl, font=_font(9.5 * S))
            draw.text((xx - tw / 2, sy1 + 4 * S), lbl, fill=INK_MED, font=_font(9.5 * S))
    _draw_dashed_line(draw, (x_sp(1.0), sy0), (x_sp(1.0), sy1), fill=(110, 120, 135), width=int(1.8 * S))
    draw.rectangle([sx0, sy0, sx1, sy1], outline=BORDER_CARD, width=S)
    draw.text((826 * S, 1164 * S), "Speedup Factor = Runtime(SyN.sh) / Runtime(Ours)  [right of 1x = Ours faster]",
              fill=INK_DARK, font=_font(11 * S, bold=True))

    for idx, sp in enumerate(sp_present):
        yy = sy0 + (idx + 0.5) / max(len(sp_present), 1) * (sy1 - sy0)
        draw.line([(sx0, yy), (sx1, yy)], fill=(242, 245, 250), width=S)
        draw.text((740 * S, yy - 7 * S), sp.capitalize(), fill=_sp_color(sp), font=_font(11 * S, bold=True))
        vals = [v for _, v in sp_speed[sp]]
        for pid, v in sp_speed[sp]:
            xx = x_sp(v)
            jy = _jitter(pid, 6 * S)
            draw.ellipse([(xx - 4 * S, yy + jy - 4 * S), (xx + 4 * S, yy + jy + 4 * S)],
                         fill=_sp_color(sp), outline=(255, 255, 255), width=S)
        if vals:
            mv = _med(vals)
            mx = x_sp(mv)
            draw.line([(mx, yy - 11 * S), (mx, yy + 11 * S)], fill=INK_DARK, width=int(2.6 * S))
            draw.text((min(mx + 5 * S, sx1 - 44 * S), yy - 15 * S), f"{mv:.2f}x",
                      fill=INK_DARK, font=_font(9.5 * S, bold=True))

    # =========================================================================
    # PANEL E: Jacobian Regularity, Inverse Consistency & Summary Table (x = 1460..2176, y = 820..1456)
    # =========================================================================
    ic_pairs = []
    for p in pids:
        if p.endswith("_rev"):
            continue
        ib = _fval(b_by[p].get("inv_cons_mm"))
        ic = _fval(c_by[p].get("inv_cons_mm"))
        if ib is not None or ic is not None:
            ic_pairs.append((p, c_by[p]["species"], ib, ic))

    _draw_card(draw, (1460, 820, 2176, 1456),
               "E. Diffeomorphic Regularity & Summary Medians",
               "Min det(J), Bidirectional Consistency & Species Table" if ic_pairs
               else "Top: Min Foreground Jacobian det(J) | Bottom: Species Table", S=S)

    # E1: Min Jacobian Determinant strip (and Bidirectional Inverse Consistency when both directions run)
    jx0, jy0 = 1528 * S, 885 * S
    jx1 = (1815 if ic_pairs else 2150) * S
    jy1 = 1098 * S
    j_pairs = []
    for p in pids:
        jb = _fval(b_by[p].get("jac_min"))
        jc = _fval(c_by[p].get("jac_min"))
        if jb is not None or jc is not None:
            j_pairs.append((p, c_by[p]["species"], jb, jc))
    j_vals = [v for _, _, jb, jc in j_pairs for v in (jb, jc) if v is not None] or [0.0, 0.5]
    j_lo = min(-0.08, min(j_vals) - 0.05)
    j_hi = max(0.55, max(j_vals) + 0.05)
    x_jac = lambda v: jx0 + (v - j_lo) / max(j_hi - j_lo, 1e-6) * (jx1 - jx0)

    for t in _nice_ticks(j_lo, j_hi, n=(4 if ic_pairs else 6)):
        xx = x_jac(t)
        if jx0 <= xx <= jx1:
            draw.line([(xx, jy0), (xx, jy1)], fill=GRID_LINE, width=S)
            lbl = f"{t:.2f}"
            tw = draw.textlength(lbl, font=_font(9.2 * S))
            draw.text((xx - tw / 2, jy1 + 4 * S), lbl, fill=INK_MED, font=_font(9.2 * S))
    if j_lo <= 0.0 <= j_hi:
        xz = x_jac(0.0)
        _draw_dashed_line(draw, (xz, jy0), (xz, jy1), fill=RED_BAD, width=int(2 * S))
        draw.text((xz + 4 * S, jy0 + 4 * S), "fold<=0", fill=RED_BAD, font=_font(9 * S, bold=True))
    draw.rectangle([jx0, jy0, jx1, jy1], outline=BORDER_CARD, width=S)
    draw.text((1528 * S, 864 * S),
              "Min Foreground det(J)" if ic_pairs else "Minimum Foreground Jacobian Determinant (> 0 = diffeomorphic)",
              fill=INK_DARK, font=_font(10.5 * S, bold=True))

    y_jb = jy0 + 0.33 * (jy1 - jy0)
    y_jc = jy0 + 0.70 * (jy1 - jy0)
    draw.text((1472 * S, y_jb - 7 * S), "SyN.sh", fill=INK_DARK, font=_font(10.5 * S))
    draw.text((1472 * S, y_jc - 7 * S), "Ours", fill=INK_DARK, font=_font(10.5 * S, bold=True))
    for pid, sp, jb, jc in j_pairs:
        jy = _jitter(pid, 8 * S)
        if jb is not None and jc is not None:
            draw.line([(x_jac(jb), y_jb + jy), (x_jac(jc), y_jc + jy)], fill=(212, 218, 226), width=S)
        for yy_row, val in ((y_jb, jb), (y_jc, jc)):
            if val is not None:
                xx = x_jac(val)
                draw.ellipse([(xx - 3.8 * S, yy_row + jy - 3.8 * S), (xx + 3.8 * S, yy_row + jy + 3.8 * S)],
                             fill=_sp_color(sp), outline=(255, 255, 255), width=S)

    if ic_pairs:
        ix0, iy0, ix1, iy1 = 1868 * S, 885 * S, 2158 * S, 1098 * S
        iv_all = [max(v, 0.02) for _, _, ib, ic in ic_pairs for v in (ib, ic) if v is not None] or [0.1, 10.0]
        il_lo = math.log10(min(iv_all)) - 0.15
        il_hi = math.log10(max(iv_all)) + 0.15
        x_ic = lambda v: ix0 + (math.log10(max(v, 10 ** il_lo)) - il_lo) / max(il_hi - il_lo, 1e-6) * (ix1 - ix0)
        for tk_mm in (0.02, 0.05, 0.1, 0.2, 0.5, 1, 2, 5, 10, 20, 50):
            lt = math.log10(tk_mm)
            if il_lo <= lt <= il_hi:
                xx = x_ic(tk_mm)
                draw.line([(xx, iy0), (xx, iy1)], fill=GRID_LINE, width=S)
                tl = f"{tk_mm:g}"
                tw = draw.textlength(tl, font=_font(9 * S))
                draw.text((xx - tw / 2, iy1 + 4 * S), tl, fill=INK_MED, font=_font(9 * S))
        draw.rectangle([ix0, iy0, ix1, iy1], outline=BORDER_CARD, width=S)
        med_ib = _med([ib for _, _, ib, _ in ic_pairs])
        med_ic = _med([ic for _, _, _, ic in ic_pairs])
        draw.text((1868 * S, 864 * S),
                  f"Inv. Consistency (mm): {_fmt(med_ib,2)}->{_fmt(med_ic,2)}",
                  fill=INK_DARK, font=_font(10.2 * S, bold=True))
        for pid, sp, ib, ic in ic_pairs:
            jy = _jitter(pid, 8 * S)
            if ib is not None and ic is not None:
                draw.line([(x_ic(ib), y_jb + jy), (x_ic(ic), y_jc + jy)], fill=(212, 218, 226), width=S)
            for yy_row, val in ((y_jb, ib), (y_jc, ic)):
                if val is not None:
                    xx = x_ic(val)
                    draw.ellipse([(xx - 3.8 * S, yy_row + jy - 3.8 * S), (xx + 3.8 * S, yy_row + jy + 3.8 * S)],
                                 fill=_sp_color(sp), outline=(255, 255, 255), width=S)

    # E2: Per-Species (+ Directional) Summary Table (y = 1138..1446)
    ty_top = 1136 * S
    draw.text((1474 * S, ty_top), "Per-Species & Directional Medians (SyN.sh -> Ours)",
              fill=INK_DARK, font=_font(11.2 * S, bold=True))
    headers = ["Group", "N", "Med Time (Speedup)", "NGF", "Grad-CC", "NCC", "NMI"]
    col_x = [1474, 1564, 1602, 1782, 1880, 1978, 2076]
    hy = ty_top + 22 * S
    draw.rectangle([1470 * S, hy - 3 * S, 2164 * S, hy + 18 * S], fill=(234, 240, 248))
    for cx, h_txt in zip(col_x, headers):
        draw.text((cx * S, hy), h_txt, fill=INK_DARK, font=_font(9.8 * S, bold=True))

    has_both_dirs = (n_fwd_hdr > 0 and n_rev_hdr > 0)
    row_groups = [(sp, sp.capitalize(), [p for p in pids if c_by[p]["species"] == sp]) for sp in sp_present]
    row_groups.append(("ALL", "All Runs", pids))
    if has_both_dirs:
        row_groups.append(("FWD", "  Fwd A->B", [p for p in pids if not p.endswith("_rev")]))
        row_groups.append(("REV", "  Rev B->A", [p for p in pids if p.endswith("_rev")]))

    step_ry = (19.5 if has_both_dirs else 23.0) * S
    ry_row = hy + 22 * S
    for g_key, g_lbl, sp_pids in row_groups:
        if not sp_pids:
            continue
        if g_key == "ALL":
            draw.line([(1470 * S, ry_row - 3 * S), (2164 * S, ry_row - 3 * S)], fill=INK_MED, width=S)
        sp_both = [p for p in sp_pids if p in both_ok_set]
        sp_times = [(_fval(b_by[p]["runtime_s"]), _fval(c_by[p]["runtime_s"])) for p in sp_both]
        sp_times = [(tb, tc) for tb, tc in sp_times if tb is not None and tc is not None]
        tb_sp = _med([tb for tb, _ in sp_times])
        tc_sp = _med([tc for _, tc in sp_times])
        spx_sp = _med([tb / tc for tb, tc in sp_times if tb > 0 and tc > 0])
        bold_r = (g_key == "ALL")
        f_r = _font(9.6 * S, bold=bold_r)
        sp_col = _sp_color(g_key) if g_key in SPECIES_COLORS else (INK_DARK if g_key == "ALL" else INK_MED)
        draw.text((col_x[0] * S, ry_row), g_lbl, fill=sp_col, font=_font(9.6 * S, bold=(g_key not in ("FWD", "REV"))))
        draw.text((col_x[1] * S, ry_row), str(len(sp_both)), fill=INK_DARK, font=f_r)
        t_cell = f"{_fmt(tb_sp,1)}->{_fmt(tc_sp,1)}s ({_fmt(spx_sp,2)}x)"
        draw.text((col_x[2] * S, ry_row), t_cell,
                  fill=GREEN_GOOD if (spx_sp and spx_sp >= 1.05) else INK_DARK, font=f_r)
        for ci, mk in ((3, "ngf"), (4, "grad_cc"), (5, "ncc"), (6, "nmi")):
            paired_m = [(_fval(b_by[p].get(mk)), _fval(c_by[p].get(mk))) for p in sp_both]
            paired_m = [(vb, vc) for vb, vc in paired_m if vb is not None and vc is not None]
            mb_s = _med([vb for vb, _ in paired_m])
            mc_s = _med([vc for _, vc in paired_m])
            c_txt = f"{_fmt(mb_s,2)}->{_fmt(mc_s,2)}"
            col_m = GREEN_GOOD if (mb_s is not None and mc_s is not None and mc_s > mb_s + 0.002) else INK_DARK
            draw.text((col_x[ci] * S, ry_row), c_txt, fill=col_m, font=f_r)
        ry_row += step_ry

    out_png.parent.mkdir(parents=True, exist_ok=True)
    img.resize((W, H), Image.Resampling.LANCZOS).save(out_png)
    return out_png


def render_single_run(run_dir: Path, out_png: Path):
    """Render 1850x960 single-run aggregate registration metric dashboard (Identity vs Method)."""
    rows, _ = _load_rows(run_dir)
    if not rows:
        return None
    S = 2
    W, H = 1850, 960
    img = Image.new("RGB", (W * S, H * S), BG_CANVAS)
    draw = ImageDraw.Draw(img)

    lbl = run_dir.name
    ok = [r for r in rows if r["status"] == "ok"]
    ts = [_fval(r["runtime_s"]) for r in ok if _fval(r["runtime_s"]) is not None]
    folds = [_fval(r.get("jac_neg_frac")) for r in ok if _fval(r.get("jac_neg_frac")) is not None]

    draw.rectangle([0, 0, W * S, 54 * S], fill=(19, 32, 52))
    draw.text((22 * S, 10 * S), f"Aggregate Registration Metrics:  {lbl}",
              fill=(255, 255, 255), font=_font(17 * S, bold=True))
    draw.text((22 * S, 32 * S),
              f"ok={len(ok)}/{len(rows)}  |  total={sum(ts)/60:.1f} min ({sum(ts):.0f}s), med={_fmt(_med(ts),1)}s  |  "
              f"jfold>0: {sum(x > 0 for x in folds)}/{len(folds)}",
              fill=(185, 205, 228), font=_font(11.5 * S))

    lx = W - 540
    for sp in SPECIES_ORDER:
        col = _sp_color(sp)
        draw.ellipse([(lx * S, 19 * S), ((lx + 12) * S, 31 * S)], fill=col, outline=(255, 255, 255), width=S)
        draw.text(((lx + 17) * S, 17 * S), sp.capitalize(), fill=(240, 245, 252), font=_font(11.5 * S))
        lx += 96

    _draw_card(draw, (20, 68, 1210, 938),
               "Foreground Multi-Metric Similarity (Identity vs Registered)",
               "Higher = better", S=S)
    sim_specs = [("nmi", "NMI", 3), ("ncc", "Local NCC", 3), ("ngf", "3D NGF", 3), ("grad_cc", "3D Grad-CC", 3)]
    sub_w = (1210 - 20 - 24) / 4.0
    for s_idx, (col_k, s_title, nd) in enumerate(sim_specs):
        sx0 = 32 + s_idx * sub_w
        sx1 = sx0 + sub_w - 12
        px0, py0, px1, py1 = (sx0 + 42) * S, 136 * S, (sx1 - 8) * S, 860 * S
        pairs_d = []
        vals = []
        for r in ok:
            vi, vr = _fval(r.get(f"{col_k}_identity")), _fval(r.get(col_k))
            pairs_d.append((r["pair_id"], r["species"], vi, vr))
            for v in (vi, vr):
                if v is not None:
                    vals.append(v)
        ylo = (min(vals) if vals else 0.0) - 0.04
        yhi = (max(vals) if vals else 1.0) + 0.04
        y_px = lambda v, lo=ylo, hi=yhi, p0=py0, p1=py1: p1 - (v - lo) / max(hi - lo, 1e-6) * (p1 - p0)
        draw.text((int(sx0 * S + 4 * S), 104 * S), s_title, fill=INK_DARK, font=_font(12 * S, bold=True))
        for t in _nice_ticks(ylo, yhi, n=6):
            yy = y_px(t)
            if py0 <= yy <= py1:
                draw.line([(px0, yy), (px1, yy)], fill=GRID_LINE, width=S)
                tl = f"{t:.2f}"
                tw = draw.textlength(tl, font=_font(9.5 * S))
                draw.text((px0 - tw - 4 * S, yy - 6 * S), tl, fill=INK_MED, font=_font(9.5 * S))
        draw.rectangle([px0, py0, px1, py1], outline=BORDER_CARD, width=S)
        xs = [px0 + (px1 - px0) * 0.27, px0 + (px1 - px0) * 0.73]
        for cx, nm in zip(xs, ("Identity", "Registered")):
            tw = draw.textlength(nm, font=_font(10.5 * S, bold=True))
            draw.text((cx - tw / 2, py1 + 6 * S), nm, fill=INK_DARK, font=_font(10.5 * S, bold=True))
        for pid, sp, vi, vr in pairs_d:
            jit = _jitter(pid, 8 * S)
            if vi is not None and vr is not None:
                draw.line([(xs[0] + jit, y_px(vi)), (xs[1] + jit, y_px(vr))], fill=(210, 218, 228), width=S)
        _draw_boxplot(draw, xs[0], [x[2] for x in pairs_d], y_px, 16 * S, S=S, color=(130, 140, 155))
        _draw_boxplot(draw, xs[1], [x[3] for x in pairs_d], y_px, 16 * S, S=S, color=(20, 115, 80))
        for pid, sp, vi, vr in pairs_d:
            jit = _jitter(pid, 8 * S)
            for cx, v in zip(xs, (vi, vr)):
                if v is not None:
                    draw.ellipse([(cx + jit - 4 * S, y_px(v) - 4 * S), (cx + jit + 4 * S, y_px(v) + 4 * S)],
                                 fill=_sp_color(sp), outline=(255, 255, 255), width=S)
        mi, mr = _med([x[2] for x in pairs_d]), _med([x[3] for x in pairs_d])
        draw.text((int(sx0 * S + 4 * S), 892 * S), f"Med: {_fmt(mi,nd)} -> {_fmt(mr,nd)}",
                  fill=GREEN_GOOD, font=_font(10.5 * S, bold=True))

    _draw_card(draw, (1226, 68, 1830, 938),
               "Runtime by Species (log seconds) & Summary Table", "", S=S)
    rx0, ry0, rx1, ry1 = 1316 * S, 136 * S, 1806 * S, 510 * S
    sp_pres = [s for s in SPECIES_ORDER if any(r["species"] == s for r in ok)]
    l_lo, l_hi = -0.5, 3.5
    x_rt = lambda v: rx0 + (math.log10(max(v, 10 ** l_lo)) - l_lo) / (l_hi - l_lo) * (rx1 - rx0)
    for ts_tick in (0.5, 1, 2, 5, 10, 30, 100, 300, 1000, 3000):
        xx = x_rt(ts_tick)
        if rx0 <= xx <= rx1:
            draw.line([(xx, ry0), (xx, ry1)], fill=GRID_LINE, width=S)
            tl = f"{ts_tick:g}s"
            tw = draw.textlength(tl, font=_font(9.5 * S))
            draw.text((xx - tw / 2, ry1 + 5 * S), tl, fill=INK_MED, font=_font(9.5 * S))
    draw.rectangle([rx0, ry0, rx1, ry1], outline=BORDER_CARD, width=S)
    for idx, sp in enumerate(sp_pres):
        yy = ry0 + (idx + 0.5) / max(len(sp_pres), 1) * (ry1 - ry0)
        draw.text((1240 * S, yy - 7 * S), sp.capitalize(), fill=_sp_color(sp), font=_font(11 * S, bold=True))
        sp_r = [r for r in ok if r["species"] == sp and _fval(r["runtime_s"])]
        for r in sp_r:
            xx = x_rt(_fval(r["runtime_s"]))
            jy = _jitter(r["pair_id"], 7 * S)
            draw.ellipse([(xx - 4 * S, yy + jy - 4 * S), (xx + 4 * S, yy + jy + 4 * S)],
                         fill=_sp_color(sp), outline=(255, 255, 255), width=S)
        if sp_r:
            mv = _med([_fval(r["runtime_s"]) for r in sp_r])
            mx = x_rt(mv)
            draw.line([(mx, yy - 12 * S), (mx, yy + 12 * S)], fill=INK_DARK, width=int(2.5 * S))

    hy = 568 * S
    col_x = [1240, 1326, 1372, 1468, 1558, 1648, 1738]
    for cx, h_txt in zip(col_x, ["Species", "N", "Med Time", "NGF", "Grad-CC", "NCC", "NMI"]):
        draw.text((cx * S, hy), h_txt, fill=INK_DARK, font=_font(10.5 * S, bold=True))
    ry_t = hy + 26 * S
    for sp in sp_pres + ["ALL"]:
        rs_s = ok if sp == "ALL" else [r for r in ok if r["species"] == sp]
        draw.text((col_x[0] * S, ry_t), "All" if sp == "ALL" else sp.capitalize(),
                  fill=INK_DARK if sp == "ALL" else _sp_color(sp), font=_font(10.5 * S, bold=True))
        draw.text((col_x[1] * S, ry_t), str(len(rs_s)), fill=INK_DARK, font=_font(10.5 * S))
        draw.text((col_x[2] * S, ry_t), f"{_fmt(_med([_fval(r['runtime_s']) for r in rs_s]),1)}s",
                  fill=INK_DARK, font=_font(10.5 * S))
        for ci, mk in ((3, "ngf"), (4, "grad_cc"), (5, "ncc"), (6, "nmi")):
            draw.text((col_x[ci] * S, ry_t), _fmt(_med([_fval(r.get(mk)) for r in rs_s]), 3),
                      fill=INK_DARK, font=_font(10.5 * S))
        ry_t += 25 * S

    out_png.parent.mkdir(parents=True, exist_ok=True)
    img.resize((W, H), Image.Resampling.LANCZOS).save(out_png)
    return out_png


def _resolve_dir(label_or_path: str, results_root: Path) -> Path:
    p = Path(label_or_path)
    return p if p.exists() else (results_root / label_or_path)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("-d", "--data-dir", default=os.environ.get(
        "ANTSREG_BENCH_DIR", str(Path.home() / "data" / "antsreg-benchmark")))
    ap.add_argument("--baseline", help="baseline run label or directory (e.g. smoke-synscript-tune)")
    ap.add_argument("--candidate", help="candidate run label or directory (e.g. smoke-wrapper-tune)")
    ap.add_argument("--single", help="single run label or directory to summarize")
    ap.add_argument("--out-png", help="explicit output PNG path")
    ap.add_argument("--out-tsv", help="explicit paired comparison TSV path")
    a = ap.parse_args()

    res_root = Path(a.data_dir).expanduser() / "results"
    if a.single:
        rdir = _resolve_dir(a.single, res_root)
        op = Path(a.out_png) if a.out_png else (rdir / "metrics_summary.png")
        render_single_run(rdir, op)
        print(f"[plot] wrote {op}")
        return

    if not a.baseline or not a.candidate:
        ap.error("pass either --single RUN or both --baseline BASE and --candidate CAND")

    bdir = _resolve_dir(a.baseline, res_root)
    cdir = _resolve_dir(a.candidate, res_root)
    op = Path(a.out_png) if a.out_png else (cdir / f"comparison_vs_{bdir.name}.png")
    ot = Path(a.out_tsv) if a.out_tsv else (cdir / f"comparison_vs_{bdir.name}.tsv")
    render_comparison(bdir, cdir, op, ot)
    print(f"[plot] wrote {op} and {ot}")


if __name__ == "__main__":
    main()
