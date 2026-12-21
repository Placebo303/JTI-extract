"""Build the raw-aligned JTI matrix and its summary diagnostics."""

from __future__ import annotations

from typing import Any

import numpy as np


def build_jti(
    t_a: np.ndarray,
    t_b: np.ndarray,
    tau_align_ps: int,
    *,
    bw: int,
    dim: int,
    origin_ps: int,
    guard_bins: int,
    delay_min_ps: int,
    delay_max_ps: int,
    chunk_size: int = 50_000,
) -> tuple[np.ndarray, dict[str, Any]]:
    """Accumulate raw counts of same-frame A-B pairs in the residual-delay window.

    ``t_a`` and ``t_b`` are sorted raw timestamps in ps.  The applied correction
    is ``t_b_corr = t_b - tau_align_ps``.  For every A event, B events are found
    by binary search in the global residual window; cross-frame pairs and pairs
    touching the guarded frame edges are counted in diagnostics, not in ``H``.
    """
    if int(bw) <= 0 or int(dim) <= 0:
        raise ValueError("bw and dim must be positive")
    if int(guard_bins) < 0:
        raise ValueError("guard_bins must be >= 0")
    if int(chunk_size) <= 0:
        raise ValueError("chunk_size must be positive")
    if int(delay_min_ps) > int(delay_max_ps):
        raise ValueError("delay_min_ps must be <= delay_max_ps")

    t_a = np.asarray(t_a, dtype=np.int64)
    t_b = np.asarray(t_b, dtype=np.int64)
    tau_align = np.int64(int(tau_align_ps))
    t_b_corr = t_b - tau_align

    origin = np.int64(origin_ps)
    bw_i = np.int64(bw)
    dim_i = np.int64(dim)
    frame_period = dim_i * bw_i
    guard_ps = np.int64(guard_bins) * bw_i
    dmin = np.int64(delay_min_ps)
    dmax = np.int64(delay_max_ps)
    chunk_size = int(chunk_size)

    # Residual-tau histogram bins: same bin width as H, covering [dmin, dmax].
    # When the span is not a multiple of bw, the final bin extends past dmax;
    # its label is still its centre and only counts <= dmax enter it.
    n_tau_bins = int((dmax - dmin) // bw_i) + 1
    tau_bin_edges = np.linspace(
        float(dmin), float(dmin + n_tau_bins * bw_i), n_tau_bins + 1
    )
    tau_hist = np.zeros(n_tau_bins, dtype=np.int64)
    H = np.zeros((dim, dim), dtype=np.float64)

    accepted = 0
    cross_frame = 0
    edge = 0
    invalid_bin = 0

    for start in range(0, t_a.size, chunk_size):
        a_chunk = t_a[start:start + chunk_size]

        # All B events with delay_min <= (t_B - tau) - t_A <= delay_max.
        left = np.searchsorted(t_b_corr, a_chunk + dmin, side="left")
        right = np.searchsorted(t_b_corr, a_chunk + dmax, side="right")
        pair_counts = right - left
        accepted += int(pair_counts.sum())

        for k in range(a_chunk.size):
            lo, hi = int(left[k]), int(right[k])
            if lo >= hi:
                continue

            a_val = np.int64(a_chunk[k])
            b_vals = t_b_corr[lo:hi]

            # Residual-delay histogram is filled before frame filtering.
            residual = b_vals - a_val
            hist_idx = ((residual - dmin) // bw_i).astype(np.int64)
            valid_hist = (hist_idx >= 0) & (hist_idx < n_tau_bins)
            if np.any(valid_hist):
                np.add.at(tau_hist, hist_idx[valid_hist], 1)

            ua = a_val - origin
            ub = b_vals - origin
            frame_a = ua // frame_period
            frame_b = ub // frame_period
            same = frame_a == frame_b
            cross_frame += int(np.count_nonzero(~same))
            if not np.any(same):
                continue

            ub_s = ub[same]
            xb = ub_s - frame_a * frame_period
            xa = ua - frame_a * frame_period
            in_guard = (
                (xa >= guard_ps)
                & (xa < frame_period - guard_ps)
                & (xb >= guard_ps)
                & (xb < frame_period - guard_ps)
            )
            edge += int(xb.size - np.count_nonzero(in_guard))
            if not np.any(in_guard):
                continue

            xb_g = xb[in_guard]
            j = xb_g // bw_i
            valid_bins = (j >= 0) & (j < dim_i)
            invalid_bin += int(j.size - np.count_nonzero(valid_bins))
            if np.any(valid_bins):
                i_scalar = int(xa // bw_i)
                if 0 <= i_scalar < dim:
                    np.add.at(H, (i_scalar, j[valid_bins]), 1.0)

    retained = int(np.sum(H))
    balance = accepted - retained - cross_frame - edge - invalid_bin
    meta: dict[str, Any] = {
        "accepted_pairs_input": accepted,
        "cross_frame_rejected": cross_frame,
        "edge_rejected": edge,
        "invalid_bin": invalid_bin,
        "retained_in_jti": retained,
        "retained_fraction": retained / accepted if accepted > 0 else 0.0,
        "count_balance_error": int(balance),
        "tau_hist_bin_edges": tau_bin_edges,
        "tau_hist_counts": tau_hist,
    }
    return H, meta


# Backward-friendly name used in the old single-file implementation.
build_raw_aligned_jti = build_jti


def diagonal_diagnostics(H: np.ndarray, bw: int) -> dict[str, Any]:
    """Count-weighted diagnostics of the offset ``j - i`` in bins / ps."""
    dim = H.shape[0]
    total = float(np.sum(H))
    if total <= 0:
        return {
            "weighted_mean_diag_offset_bins": 0.0,
            "weighted_std_diag_offset_bins": 0.0,
            "weighted_mean_diag_offset_ps": 0.0,
            "weighted_std_diag_offset_ps": 0.0,
            "max_diag_offset_bins": 0,
            "max_diag_offset_ps": 0,
        }
    i_idx, j_idx = np.meshgrid(np.arange(dim), np.arange(dim), indexing="ij")
    delta = j_idx - i_idx
    mean_bins = float(np.sum(H * delta) / total)
    std_bins = float(np.sqrt(np.sum(H * (delta - mean_bins) ** 2) / total))
    max_abs = int(np.max(np.abs(delta[H > 0]))) if np.any(H > 0) else 0
    return {
        "weighted_mean_diag_offset_bins": round(mean_bins, 4),
        "weighted_std_diag_offset_bins": round(std_bins, 4),
        "weighted_mean_diag_offset_ps": round(mean_bins * bw, 2),
        "weighted_std_diag_offset_ps": round(std_bins * bw, 2),
        "max_diag_offset_bins": max_abs,
        "max_diag_offset_ps": max_abs * int(bw),
    }


def schmidt_metrics(H: np.ndarray) -> dict[str, Any]:
    """Schmidt-like effective mode number from ``sqrt(H / sum(H))``.

    Returns ``None`` metrics for an all-zero matrix (undefined spectrum rather
    than non-finite values that cannot be represented in strict JSON).
    """
    total = float(np.sum(H))
    empty = {
        "K_raw_aligned": None,
        "purity": None,
        "n_singular_values": 0,
        "singular_values": [],
        "lambda_weights": [],
    }
    if total <= 0:
        return empty
    probability = np.asarray(H, dtype=np.float64) / total
    s = np.linalg.svd(np.sqrt(probability), compute_uv=False)
    s = s[s > 1e-12]
    if s.size == 0:
        return empty
    weights = s**2
    weights = weights / np.sum(weights)
    purity = float(np.sum(weights**2))
    return {
        "K_raw_aligned": float(1.0 / purity),
        "purity": purity,
        "n_singular_values": int(s.size),
        "singular_values": s.tolist(),
        "lambda_weights": weights.tolist(),
    }


# Backward-friendly alias for callers of the previous private helper.
_compute_svd_k = schmidt_metrics
_compute_diagonal_diagnostics = diagonal_diagnostics
