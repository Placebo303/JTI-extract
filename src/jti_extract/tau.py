"""Global A/B delay calibration and residual-window helpers.

The automatic estimator is a windowed cross-correlation of the two raw
time-tag streams.  Its coarse peak is the trust gate; refinement only improves
the peak position and cannot turn an insignificant coarse peak into a
trustworthy calibration.
"""

from __future__ import annotations

import csv
from dataclasses import dataclass
import math
from pathlib import Path
from typing import Any

import numpy as np


DEFAULT_TAU_SEARCH_WINDOW_PS = 25_000
DEFAULT_TAU_COARSE_BIN_PS = 20
DEFAULT_TAU_SMOOTH_PS = 300
DEFAULT_TAU_REFINE_WINDOW_PS = 300
DEFAULT_TAU_REFINE_BIN_PS = 2
DEFAULT_TAU_REFINE_MARGIN_PS = 300

# The trust gate for an automatically estimated delay.  ``n_pairs`` is the
# number of all A-B pairs in the search window and is a sample-size guard;
# the significance and edge checks below describe the coarse correlation peak.
MIN_TRUSTED_PAIRS = 5_000
MIN_SIGNIFICANCE = 5.0


@dataclass(frozen=True)
class TauAlignment:
    """Resolved delay: the integer used for correction plus source diagnostics."""

    applied_ps: int
    exact_ps: float
    source: str
    auto: dict[str, Any] | None = None


class TauCalibrationError(RuntimeError):
    """Raised when an automatically estimated delay is not trustworthy."""

    def __init__(self, message: str, info: dict[str, Any]):
        super().__init__(message)
        self.info = info


# ---------------------------------------------------------------------------
# Residual-delay histograms
# ---------------------------------------------------------------------------

def _block_delta_blocks(
    a_block: np.ndarray,
    t_b: np.ndarray,
    window_ps: np.int64,
    search_center_ps: np.int64,
    max_pairs_per_block: int,
):
    """Yield deltas for one A block, splitting it if it contains too many pairs."""
    low = a_block + search_center_ps - window_ps
    high = a_block + search_center_ps + window_ps
    left = np.searchsorted(t_b, low, side="left")
    right = np.searchsorted(t_b, high, side="right")
    counts = right - left
    total = int(counts.sum())
    if total <= 0:
        return
    if total > int(max_pairs_per_block) and a_block.size > 1:
        half = int(a_block.size // 2)
        yield from _block_delta_blocks(
            a_block[:half], t_b, window_ps, search_center_ps, max_pairs_per_block
        )
        yield from _block_delta_blocks(
            a_block[half:], t_b, window_ps, search_center_ps, max_pairs_per_block
        )
        return

    starts = np.repeat(left, counts)
    first_in_group = np.repeat(np.cumsum(counts) - counts, counts)
    offsets = np.arange(total, dtype=np.int64) - first_in_group
    yield t_b[starts + offsets] - np.repeat(a_block, counts)


def iter_delta_blocks(
    t_a: np.ndarray,
    t_b: np.ndarray,
    *,
    half_window_ps: int,
    center_ps: float = 0.0,
    block_events: int = 200_000,
    max_pairs_per_block: int = 4_000_000,
):
    """Yield ``t_B - t_A`` for all pairs inside ``center +/- half_window_ps``."""
    t_a = np.asarray(t_a, dtype=np.int64)
    t_b = np.asarray(t_b, dtype=np.int64)
    window = np.int64(int(half_window_ps))
    center = np.int64(int(round(float(center_ps))))
    for start in range(0, int(t_a.size), int(block_events)):
        block = t_a[start:start + int(block_events)]
        yield from _block_delta_blocks(block, t_b, window, center, int(max_pairs_per_block))


def delta_histogram(
    t_a: np.ndarray,
    t_b: np.ndarray,
    *,
    half_window_ps: int,
    bin_ps: int,
    center_ps: float = 0.0,
    block_events: int = 200_000,
) -> tuple[np.ndarray, np.ndarray]:
    """Return bin centres and counts of ``t_B - t_A`` inside the window.

    Both input arrays must be sorted ascending.  The right endpoint is
    included; an endpoint falling on a bin edge is counted in the extra
    boundary bin.
    """
    half = int(half_window_ps)
    width = int(bin_ps)
    if half <= 0:
        raise ValueError(f"half_window_ps must be positive, got {half_window_ps}")
    if width <= 0:
        raise ValueError(f"bin_ps must be positive, got {bin_ps}")

    n_bins = (2 * half) // width + 1
    low_edge = float(center_ps) - float(half)
    counts = np.zeros(n_bins, dtype=np.int64)
    for deltas in iter_delta_blocks(
        t_a, t_b, half_window_ps=half, center_ps=center_ps, block_events=block_events
    ):
        idx = np.floor((deltas.astype(np.float64) - low_edge) / float(width)).astype(np.int64)
        valid = (idx >= 0) & (idx < n_bins)
        if np.any(valid):
            counts += np.bincount(idx[valid], minlength=n_bins)
    centers = low_edge + (np.arange(n_bins, dtype=np.float64) + 0.5) * float(width)
    return centers, counts


def _boxcar_smooth(counts: np.ndarray, bins: int) -> np.ndarray:
    k = max(1, int(bins))
    if k == 1:
        return np.asarray(counts, dtype=np.float64)
    return np.convolve(
        np.asarray(counts, dtype=np.float64),
        np.ones(k, dtype=np.float64) / float(k),
        mode="same",
    )


def _parabolic_peak_offset(y_left: float, y_mid: float, y_right: float) -> float:
    denom = float(y_left) - 2.0 * float(y_mid) + float(y_right)
    if denom == 0.0:
        return 0.0
    return float(np.clip(0.5 * (float(y_left) - float(y_right)) / denom, -0.5, 0.5))


def locate_histogram_peak(
    centers: np.ndarray,
    counts: np.ndarray,
    *,
    smooth_bins: int,
) -> dict[str, Any] | None:
    """Locate the brightest boxcar-smoothed peak with sub-bin interpolation."""
    if centers.size != counts.size or centers.size < 3:
        return None
    step = float(centers[1] - centers[0])
    k = max(1, int(smooth_bins))
    smoothed = _boxcar_smooth(counts, k)

    if not np.all(np.isfinite(smoothed)):
        return None
    n_bins = int(smoothed.size)
    # Estimate the background from a central region, away from the zero-padded
    # ends of np.convolve(..., mode="same").  The peak search itself uses the
    # full array: a genuine peak close to the search-window edge must be found
    # and flagged (at_search_edge), not silently replaced by an interior noise bin.
    margin = min(k, max(0, n_bins // 2 - 2))
    background_slice = smoothed[margin:n_bins - margin]
    if background_slice.size == 0:
        background_slice = smoothed
    background = float(np.median(background_slice))
    idx = int(np.argmax(smoothed))
    height = float(smoothed[idx])
    excess = (height - background) * float(k)
    sigma = math.sqrt(max(background, 1e-12) * float(k))

    # A boxcar wider than a peak produces a flat plateau.  Its centre is the
    # unbiased position; only a single-bin maximum needs parabolic refinement.
    # An even-length kernel has a half-bin centring offset in "same" mode,
    # which is removed here so custom even smooth widths stay unbiased.
    even_kernel_shift = 0.5 * step if k % 2 == 0 else 0.0

    def plateau_bounds(pos: int, value: float) -> tuple[int, int]:
        # Use a relative top-of-peak threshold instead of exact equality:
        # background fluctuations make the flat top of a boxcar-smoothed narrow
        # peak differ slightly from bin to bin.  The midpoint of the contiguous
        # top region is then an unbiased estimate of the peak centre.
        level = background + 0.8 * max(value - background, 0.0)
        lo = pos
        while lo > 0 and smoothed[lo - 1] >= level:
            lo -= 1
        hi = pos
        while hi + 1 < n_bins and smoothed[hi + 1] >= level:
            hi += 1
        return lo, hi

    def peak_position(pos: int) -> float:
        lo, hi = plateau_bounds(pos, float(smoothed[pos]))
        if hi > lo:
            raw = float(np.mean(centers[lo:hi + 1]))
        else:
            left = smoothed[pos - 1] if pos > 0 else smoothed[pos]
            right = smoothed[pos + 1] if pos + 1 < smoothed.size else smoothed[pos]
            raw = float(centers[pos]) + _parabolic_peak_offset(left, smoothed[pos], right) * step
        return raw - even_kernel_shift

    peak_ps = peak_position(idx)
    peak_lo, peak_hi = plateau_bounds(idx, height)

    # Report near-equal clusters: with comb/multi-mode data the "brightest"
    # peak is a mode selection, so the positions of the alternatives matter.
    near_equal_floor = 0.98 * height
    candidates: list[dict[str, Any]] = []
    last_pos = -10**9
    for pos in range(1, n_bins - 1):
        value = float(smoothed[pos])
        if value < near_equal_floor:
            continue
        if value < smoothed[pos - 1] or value < smoothed[pos + 1]:
            continue
        if pos - last_pos <= k:
            continue
        lo = max(0, pos - k)
        hi = min(counts.size, pos + k + 1)
        weights = np.clip(
            np.asarray(counts[lo:hi], dtype=np.float64) - background, 0.0, None
        )
        if float(weights.sum()) > 0.0:
            candidate_ps = float((centers[lo:hi] * weights).sum() / weights.sum())
        else:
            candidate_ps = peak_position(pos)
        candidates.append({"peak_ps": candidate_ps, "smoothed_counts": value})
        last_pos = pos
        if len(candidates) >= 10:
            break

    return {
        "peak_ps": peak_ps,
        "peak_bin": idx,
        "peak_smoothed_counts": height,
        "background_smoothed_counts": background,
        "significance": float(excess / sigma) if sigma > 0.0 else 0.0,
        "at_search_edge": bool(
            idx < k + 1
            or idx > n_bins - k - 2
            or peak_lo <= k
            or peak_hi >= n_bins - k - 1
        ),
        "smooth_bins": k,
        "bin_ps": step,
        "near_equal_candidates": candidates,
        "n_near_equal": len(candidates),
    }


def refine_tau_by_local_centroid(
    t_a: np.ndarray,
    t_b: np.ndarray,
    coarse_peak_ps: float,
    *,
    half_window_ps: int = DEFAULT_TAU_REFINE_WINDOW_PS,
    bin_ps: int = DEFAULT_TAU_REFINE_BIN_PS,
    background_margin_ps: int = DEFAULT_TAU_REFINE_MARGIN_PS,
    block_events: int = 200_000,
) -> dict[str, Any] | None:
    """Re-centre the coarse peak on the background-subtracted cluster centroid."""
    half = max(int(bin_ps), int(half_window_ps))
    margin = max(int(bin_ps), int(background_margin_ps))
    bin_width = max(1, int(bin_ps))
    centers, counts = delta_histogram(
        t_a,
        t_b,
        half_window_ps=half + margin,
        bin_ps=bin_width,
        center_ps=coarse_peak_ps,
        block_events=block_events,
    )
    offset = centers - float(coarse_peak_ps)
    inside = np.abs(offset) <= float(half)
    ring = (~inside) & (np.abs(offset) <= float(half + margin))
    if not np.any(inside) or not np.any(ring):
        return None
    background = float(np.median(counts[ring]))
    if background <= 0.0:
        # Sparse acquisitions can have a zero median; the mean is the Poisson MLE.
        background = float(np.mean(counts[ring]))
    inside_bins = int(np.count_nonzero(inside))
    weights = np.clip(counts[inside].astype(np.float64) - background, 0.0, None)
    total_weight = float(weights.sum())
    if total_weight <= 0.0:
        return None
    centroid = float((centers[inside] * weights).sum() / total_weight)
    sigma = math.sqrt(max(background * float(inside_bins), 1.0))
    return {
        "method": "local_centroid",
        "peak_ps": centroid,
        "half_window_ps": half,
        "background_margin_ps": margin,
        "bin_ps": bin_width,
        "n_pairs": int(counts[inside].sum()),
        "background_per_bin": background,
        "excess_counts": total_weight,
        # This is a local contrast diagnostic only.  It is computed after the
        # coarse peak has been selected and is NOT used as a discovery test.
        "significance": float(total_weight / sigma),
    }


def estimate_tau_align_from_tags(
    t_a: np.ndarray,
    t_b: np.ndarray,
    *,
    search_window_ps: int = DEFAULT_TAU_SEARCH_WINDOW_PS,
    coarse_bin_ps: int = DEFAULT_TAU_COARSE_BIN_PS,
    smooth_ps: int = DEFAULT_TAU_SMOOTH_PS,
    refine: bool = True,
    refine_window_ps: int = DEFAULT_TAU_REFINE_WINDOW_PS,
    refine_bin_ps: int = DEFAULT_TAU_REFINE_BIN_PS,
    block_events: int = 200_000,
) -> dict[str, Any]:
    """Estimate the global delay directly from the A/B time-tag correlation.

    Trust is decided before refinement: the coarse peak must have at least
    ``MIN_SIGNIFICANCE`` sigma, at least ``MIN_TRUSTED_PAIRS`` pairs must be in
    the search window, and the peak must not sit on the search-window edge.
    The refinement is only used (for precision) when the coarse result passes
    that gate; otherwise ``trusted`` is False and the result must not be used
    as an automatic calibration.
    """
    t_a = np.asarray(t_a, dtype=np.int64)
    t_b = np.asarray(t_b, dtype=np.int64)
    if t_a.size == 0 or t_b.size == 0:
        raise RuntimeError(
            "cannot calibrate the delay from correlation: one of the selected channels has no events"
        )

    search_window = int(search_window_ps)
    coarse_bin = max(1, int(coarse_bin_ps))
    centers, counts = delta_histogram(
        t_a, t_b, half_window_ps=search_window, bin_ps=coarse_bin, block_events=block_events
    )
    n_pairs = int(counts.sum())
    if n_pairs <= 0:
        raise RuntimeError(
            f"cannot calibrate the delay from correlation: no A-B pairs within "
            f"+/-{search_window} ps. Check --raw-ch-a-id/--raw-ch-b-id and --tau-search-window-ps."
        )
    smooth_bins = max(1, int(round(float(smooth_ps) / float(coarse_bin))))
    coarse = locate_histogram_peak(centers, counts, smooth_bins=smooth_bins)
    if coarse is None:
        raise RuntimeError("cannot calibrate the delay from correlation: empty correlation histogram")

    reasons: list[str] = []
    if n_pairs < MIN_TRUSTED_PAIRS:
        reasons.append(f"only {n_pairs:,} A-B pairs in the search window (<{MIN_TRUSTED_PAIRS:,})")
    if float(coarse["significance"]) < MIN_SIGNIFICANCE:
        reasons.append(
            f"coarse peak is {float(coarse['significance']):.1f} sigma "
            f"(<{MIN_SIGNIFICANCE:g})"
        )
    if coarse["at_search_edge"]:
        reasons.append("coarse peak sits at the search-window edge")

    info: dict[str, Any] = {
        "method": "auto_correlation",
        "search_window_ps": search_window,
        "coarse_bin_ps": coarse_bin,
        "smooth_ps": int(smooth_ps),
        "n_pairs": n_pairs,
        "coarse": coarse,
        "trusted": not reasons,
        "untrusted_reasons": reasons,
        "refine_used": False,
    }

    tau_exact = float(coarse["peak_ps"])
    if refine:
        refined = refine_tau_by_local_centroid(
            t_a,
            t_b,
            tau_exact,
            half_window_ps=refine_window_ps,
            bin_ps=refine_bin_ps,
            block_events=block_events,
        )
        if refined is not None:
            info["refine"] = refined
            # Refinement may only sharpen a coarse peak that already passed the
            # trust gate.  Its local significance is not an independent test.
            if info["trusted"] and float(refined["significance"]) >= MIN_SIGNIFICANCE:
                tau_exact = float(refined["peak_ps"])
                info["refine_used"] = True

    info["tau_align_ps_exact"] = tau_exact
    info["tau_align_ps"] = int(round(tau_exact))
    return info


# ---------------------------------------------------------------------------
# Resolve a delay from explicit value / auto correlation / peaks CSV
# ---------------------------------------------------------------------------

def load_peaks(peaks_csv: Path) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    with Path(peaks_csv).open("r", encoding="utf-8-sig", newline="") as handle:
        for raw in csv.DictReader(handle):
            row = dict(raw)
            for key in ("delay_ps", "counts", "smoothed_counts", "relative_to_main", "bin_index"):
                if row.get(key, "") != "":
                    try:
                        row[key] = float(row[key])
                    except (ValueError, TypeError):
                        pass
            rows.append(row)
    return rows


def infer_tau_align_brightest(peaks_csv: Path) -> float:
    """Return ``delay_ps`` of the row with the largest finite positive count."""
    best_delay: float | None = None
    best_count = 0.0
    for row in load_peaks(peaks_csv):
        try:
            delay = float(row.get("delay_ps", ""))
            count = float(row.get("counts", ""))
        except (TypeError, ValueError):
            continue
        if not (math.isfinite(delay) and math.isfinite(count)):
            continue
        if count > best_count:
            best_delay, best_count = delay, count
    if best_delay is None:
        raise ValueError(
            "Cannot determine tau_align_ps from peaks CSV: need at least one row with "
            "finite delay_ps and finite counts > 0"
        )
    return best_delay


def resolve_tau_alignment(
    *,
    t_a: np.ndarray,
    t_b: np.ndarray,
    explicit_tau_align_ps: float | None,
    peaks_csv: Path | None,
    force_auto: bool,
    auto_kwargs: dict[str, Any],
) -> TauAlignment:
    """Resolve delay: explicit > trustworthy auto correlation > peaks CSV."""
    if explicit_tau_align_ps is not None:
        exact = float(explicit_tau_align_ps)
        if not math.isfinite(exact):
            raise ValueError("--tau-align-ps must be a finite number")
        return TauAlignment(int(round(exact)), exact, "explicit")

    if force_auto or peaks_csv is None:
        info = estimate_tau_align_from_tags(t_a, t_b, **auto_kwargs)
        if not info["trusted"]:
            message = (
                "automatic delay calibration is not trustworthy: "
                + "; ".join(info["untrusted_reasons"])
                + f" [n_pairs={info['n_pairs']:,}, coarse_peak={info['coarse']['peak_ps']:.1f} ps, "
                + f"coarse_significance={info['coarse']['significance']:.1f} sigma, "
                + f"search_window=+/-{info['search_window_ps']} ps]. "
                + "Refusing to use it. Pass --tau-align-ps (or a reliable --peaks-csv), "
                + "or acquire more data / widen --tau-search-window-ps."
            )
            raise TauCalibrationError(message, info)
        return TauAlignment(
            int(info["tau_align_ps"]),
            float(info["tau_align_ps_exact"]),
            "auto_correlation",
            info,
        )

    peaks_path = Path(peaks_csv)
    if not peaks_path.exists():
        raise FileNotFoundError(
            f"peaks CSV not found: {peaks_path}. Drop --peaks-csv to calibrate the "
            "delay from the .ttbin time-tag correlation instead."
        )
    exact = float(infer_tau_align_brightest(peaks_path))
    return TauAlignment(int(round(exact)), exact, "brightest_peak")


def measure_residual_peak_ps(
    t_a: np.ndarray,
    t_b: np.ndarray,
    tau_align_ps: float,
    *,
    tau_auto: dict[str, Any] | None,
    auto_kwargs: dict[str, Any],
) -> tuple[float, bool, dict[str, Any]]:
    """Return residual peak, trust verdict and diagnostic info.

    Used by ``--auto-delay-range``.  For an automatically resolved delay the
    same trust verdict is reused; otherwise a fresh coarse correlation estimate
    supplies the residual peak.  An untrusted peak must never move the window.
    """
    if tau_auto is not None:
        return (
            float(tau_auto["tau_align_ps_exact"]) - float(tau_align_ps),
            bool(tau_auto.get("trusted", False)),
            {
                "n_pairs": int(tau_auto["n_pairs"]),
                "significance": float(tau_auto["coarse"]["significance"]),
                "reasons": list(tau_auto.get("untrusted_reasons", [])),
            },
        )

    probe = estimate_tau_align_from_tags(t_a, t_b, **auto_kwargs)
    peak_info = probe["refine"] if probe.get("refine_used") else probe["coarse"]
    residual = float(peak_info["peak_ps"]) - float(tau_align_ps)
    return (
        residual,
        bool(probe["trusted"]),
        {
            "n_pairs": int(probe["n_pairs"]),
            "significance": float(peak_info["significance"]),
            "reasons": list(probe["untrusted_reasons"]),
        },
    )
