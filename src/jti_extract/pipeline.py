"""End-to-end extraction: .ttbin -> delay calibration -> JTI -> output files."""

from __future__ import annotations

import argparse
from pathlib import Path
from typing import Any
import warnings

import numpy as np

from .jti import build_jti, diagonal_diagnostics, schmidt_metrics
from .outputs import write_artifacts
from .tau import (
    TauAlignment,
    measure_residual_peak_ps,
    resolve_tau_alignment,
)
from .ttbin import CACHE_DIRNAME, load_tags


def _auto_kwargs(args: argparse.Namespace) -> dict[str, Any]:
    return {
        "search_window_ps": int(args.tau_search_window_ps),
        "coarse_bin_ps": int(args.tau_coarse_bin_ps),
        "smooth_ps": int(args.tau_smooth_ps),
        "refine": bool(args.tau_refine),
        "refine_window_ps": int(args.tau_refine_window_ps),
        "refine_bin_ps": int(args.tau_refine_bin_ps),
    }


def _print_auto_diagnostics(alignment: TauAlignment) -> None:
    info = alignment.auto
    if info is None:
        return
    coarse = info["coarse"]
    print(
        f"  correlation: {info['n_pairs']:,} A-B pairs within "
        f"+/-{info['search_window_ps']} ps | coarse peak = {coarse['peak_ps']:.1f} ps "
        f"({coarse['bin_ps']:g} ps bins, {coarse['significance']:.1f} sigma)"
    )
    refined = info.get("refine")
    if refined is not None:
        status = "used" if info["refine_used"] else "not used: weak refinement"
        print(
            f"  refined: centre of +/-{refined['half_window_ps']} ps cluster = "
            f"{refined['peak_ps']:.2f} ps ({refined['bin_ps']:g} ps bins, status: {status})"
        )
    if int(coarse.get("n_near_equal", 0)) > 1:
        print(
            f"  note: {coarse['n_near_equal']} near-equal correlation clusters; "
            "the delay is a mode selection. Pin --tau-align-ps when comparing runs."
        )


def _resolve_delay_range(
    args: argparse.Namespace,
    t_a: np.ndarray,
    t_b: np.ndarray,
    alignment: TauAlignment,
    auto_kwargs: dict[str, Any],
    frame_period_ps: int,
) -> tuple[int, int, int, bool, str | None]:
    """Return delay_min, delay_max, centre, auto_centred, span_warning."""
    bw = int(args.binwidth_ps)
    guard_bins = int(args.guard_bins)
    center = 0
    auto_centered = False

    if args.delay_min_ps is not None and args.delay_max_ps is not None:
        delay_min_ps = int(args.delay_min_ps)
        delay_max_ps = int(args.delay_max_ps)
        if delay_min_ps > delay_max_ps:
            raise ValueError("--delay-min-ps must be <= --delay-max-ps")
    else:
        if args.auto_delay_range:
            residual_ps, trusted, info = measure_residual_peak_ps(
                t_a,
                t_b,
                alignment.applied_ps,
                tau_auto=alignment.auto,
                auto_kwargs=auto_kwargs,
            )
            if trusted:
                center = int(round(residual_ps))
                auto_centered = True
                print(
                    f"NOTE: --auto-delay-range centres the residual window on the measured "
                    f"peak at {residual_ps:+.1f} ps."
                )
            else:
                reasons = "; ".join(info.get("reasons", [])) or "not significant"
                print(
                    f"WARNING: --auto-delay-range probe at {residual_ps:+.1f} ps is not "
                    f"trustworthy ({info['n_pairs']:,} pairs, "
                    f"{info['significance']:.1f} sigma; {reasons}). Keeping centre at 0 ps."
                )

        if args.delay_window_ps is not None:
            half_ps = int(args.delay_window_ps)
        else:
            half_ps = frame_period_ps // 2 - guard_bins * bw
            print(
                "NOTE: no delay window specified; using default "
                f"[{center - half_ps}, {center + half_ps}] ps."
            )
        if half_ps <= 0:
            raise ValueError("delay window half-width must be positive (check dimensions/guard-bins)")
        delay_min_ps, delay_max_ps = center - half_ps, center + half_ps

    span = int(delay_max_ps - delay_min_ps)
    warning: str | None = None
    if span >= frame_period_ps:
        warning = (
            f"delay_span_ps ({span}) >= frame_period_ps ({frame_period_ps}), "
            "expect heavy cross-frame rejection"
        )
        warnings.warn(warning, stacklevel=2)
        print(f"WARNING: {warning}")
    return delay_min_ps, delay_max_ps, center, auto_centered, warning


def _lambda_fields(weights: list[float]) -> dict[str, float | None]:
    values = np.asarray(weights, dtype=np.float64)
    cumulative = np.cumsum(values)

    def at(array: np.ndarray, index: int) -> float | None:
        return float(array[index]) if index < array.size else None

    return {
        "lambda1": at(values, 0),
        "lambda2": at(values, 1),
        "lambda3": at(values, 2),
        "lambda5_cumsum": at(cumulative, 4),
        "lambda10_cumsum": at(cumulative, 9),
    }


def run_extraction(args: argparse.Namespace) -> dict[str, Any]:
    """Run the complete extraction described by parsed CLI arguments."""
    ttbin = Path(args.ttbin)
    out_dir = Path(args.out)
    bw = int(args.binwidth_ps)
    dim = int(args.dimensions)
    guard_bins = int(args.guard_bins)
    frame_period_ps = dim * bw

    tags = load_tags(
        ttbin,
        out_dir / CACHE_DIRNAME,
        int(args.raw_ch_a_id),
        int(args.raw_ch_b_id),
        args.max_events,
    )
    if tags.t_a.size == 0 or tags.t_b.size == 0:
        counts = tags.meta.get("channel_counts") or {}
        present = sorted(int(key) for key in counts)
        raise RuntimeError(
            f"No events found for channel A={int(args.raw_ch_a_id)} / "
            f"B={int(args.raw_ch_b_id)} in {ttbin}. "
            f"Channels present in the file: {present if present else 'unknown'}. "
            "Check --raw-ch-a-id / --raw-ch-b-id."
        )
    print(
        f"Loaded {tags.t_a.size:,} A events, {tags.t_b.size:,} B events from {ttbin.name}"
    )

    auto_kwargs = _auto_kwargs(args)
    peaks_csv = Path(args.peaks_csv) if args.peaks_csv else None
    alignment = resolve_tau_alignment(
        t_a=tags.t_a,
        t_b=tags.t_b,
        explicit_tau_align_ps=args.tau_align_ps,
        peaks_csv=peaks_csv,
        force_auto=bool(args.tau_auto),
        auto_kwargs=auto_kwargs,
    )
    print(f"tau_align_ps = {alignment.applied_ps} ps (source: {alignment.source})")
    if (
        alignment.source != "auto_correlation"
        and alignment.exact_ps != float(alignment.applied_ps)
    ):
        print(
            f"  requested tau = {alignment.exact_ps:.3f} ps; "
            f"applied after rounding = {alignment.applied_ps} ps"
        )
    _print_auto_diagnostics(alignment)

    delay_min_ps, delay_max_ps, center, auto_centered, warning = _resolve_delay_range(
        args,
        tags.t_a,
        tags.t_b,
        alignment,
        auto_kwargs,
        frame_period_ps,
    )
    print(f"Delay range: [{delay_min_ps}, {delay_max_ps}] ps  (span = {delay_max_ps - delay_min_ps} ps)")

    H, jti_meta = build_jti(
        tags.t_a,
        tags.t_b,
        alignment.applied_ps,
        bw=bw,
        dim=dim,
        origin_ps=int(args.frame_origin_ps),
        guard_bins=guard_bins,
        delay_min_ps=delay_min_ps,
        delay_max_ps=delay_max_ps,
        chunk_size=int(args.chunk_size),
    )

    print(f"accepted_pairs_input  = {jti_meta['accepted_pairs_input']:,}")
    print(f"cross_frame_rejected  = {jti_meta['cross_frame_rejected']:,}")
    print(f"edge_rejected         = {jti_meta['edge_rejected']:,}")
    print(f"invalid_bin           = {jti_meta['invalid_bin']:,}")
    print(f"retained_in_jti       = {jti_meta['retained_in_jti']:,}")

    diag = diagonal_diagnostics(H, bw)
    metadata: dict[str, Any] = {
        "analysis_mode": "raw_aligned_fpc_jti",
        "pairing_mode": "global_residual_delay_window",
        "tau_align_ps": int(alignment.applied_ps),
        "tau_align_ps_exact": float(alignment.exact_ps),
        "tau_align_source": alignment.source,
        "tau_auto": alignment.auto,
        "delay_window_center_ps": int(center),
        "delay_range_auto_centered": bool(auto_centered),
        "frame_origin_ps": int(args.frame_origin_ps),
        "binwidth_ps": bw,
        "dimension": dim,
        "frame_period_ps": frame_period_ps,
        "guard_bins": guard_bins,
        "delay_min_ps": int(delay_min_ps),
        "delay_max_ps": int(delay_max_ps),
        "delay_span_ps": int(delay_max_ps - delay_min_ps),
        "delay_span_exceeds_frame_period": (delay_max_ps - delay_min_ps) >= frame_period_ps,
        "delay_span_warning": warning,
        "background_subtracted": False,
        "tooth_roi_filtered": False,
        "line_rearranged": False,
        "peak_id_assigned": False,
        "per_tooth_matrix_generated": False,
        "raw_noise_preserved": True,
        **{
            key: value
            for key, value in jti_meta.items()
            if key not in ("tau_hist_bin_edges", "tau_hist_counts")
        },
        **diag,
    }

    summary_row: dict[str, Any] | None = None
    if bool(args.compute_svd):
        svd = schmidt_metrics(H)
        metadata.update(svd)
        lambdas = _lambda_fields(svd["lambda_weights"])
        metadata.update(lambdas)

        summary_row = {
            "tau_align_ps": int(alignment.applied_ps),
            "tau_align_ps_exact": float(alignment.exact_ps),
            "tau_align_source": alignment.source,
            "binwidth_ps": bw,
            "dimension": dim,
            "frame_period_ps": frame_period_ps,
            "guard_bins": guard_bins,
            "guard_ps": guard_bins * bw,
            "delay_min_ps": int(delay_min_ps),
            "delay_max_ps": int(delay_max_ps),
            "accepted_pairs_input": int(jti_meta["accepted_pairs_input"]),
            "retained_in_jti": int(jti_meta["retained_in_jti"]),
            "retained_fraction": round(float(jti_meta["retained_fraction"]), 6),
            "cross_frame_rejected": int(jti_meta["cross_frame_rejected"]),
            "edge_rejected": int(jti_meta["edge_rejected"]),
            "invalid_bin": int(jti_meta["invalid_bin"]),
            "count_balance_error": int(jti_meta["count_balance_error"]),
            "weighted_mean_diag_offset_ps": diag["weighted_mean_diag_offset_ps"],
            "weighted_std_diag_offset_ps": diag["weighted_std_diag_offset_ps"],
            "K_raw_aligned": svd["K_raw_aligned"],
            "purity": svd["purity"],
            "n_singular_values": svd["n_singular_values"],
            **lambdas,
        }
        if svd["K_raw_aligned"] is None:
            print("  K_raw_aligned = undefined (matrix has no counts); recorded as null")
        else:
            print(
                f"  K_raw_aligned = {svd['K_raw_aligned']:.4f}, "
                f"purity = {svd['purity']:.6f}, n_sv = {svd['n_singular_values']}"
            )

    write_artifacts(
        out_dir,
        matrix=H,
        tau_bin_edges=jti_meta["tau_hist_bin_edges"],
        tau_hist=jti_meta["tau_hist_counts"],
        metadata=metadata,
        summary_row=summary_row,
    )
    print(f"Saved outputs to: {out_dir}")
    return metadata


# Old name: a convenient alias for callers that used the single-file CLI module.
run_raw_aligned = run_extraction
