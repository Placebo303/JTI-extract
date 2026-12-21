"""Tests for global delay calibration and its trust gate."""
from __future__ import annotations

import csv
from pathlib import Path

import numpy as np
import pytest

from jti_extract.tau import (
    DEFAULT_TAU_COARSE_BIN_PS,
    DEFAULT_TAU_SMOOTH_PS,
    MIN_SIGNIFICANCE,
    TauCalibrationError,
    delta_histogram,
    estimate_tau_align_from_tags,
    infer_tau_align_brightest,
    locate_histogram_peak,
    measure_residual_peak_ps,
    resolve_tau_alignment,
)


def _synthetic_tags(
    delay_ps: int = 1150,
    *,
    n_signal: int = 1500,
    n_a_bg: int = 2000,
    n_b_bg: int = 500,
    jitter_ps: float = 8.0,
    span_ps: int = 10_000_000,
    seed: int = 7,
) -> tuple[np.ndarray, np.ndarray]:
    """Two time-tag streams with a known coincidence peak plus flat accidentals."""
    rng = np.random.default_rng(seed)
    t_a = np.sort(rng.integers(0, span_ps, n_a_bg).astype(np.int64))
    t_b = np.sort(rng.integers(0, span_ps, n_b_bg).astype(np.int64))
    source = rng.choice(t_a, n_signal, replace=False)
    jitter = rng.normal(0.0, jitter_ps, n_signal).astype(np.int64)
    t_b = np.sort(np.concatenate([t_b, source + int(delay_ps) + jitter]))
    return t_a, t_b


def _accidental_only(seed: int = 1000) -> tuple[np.ndarray, np.ndarray]:
    """Two independent uniform streams: no physical correlation exists."""
    rng = np.random.default_rng(seed)
    t_a = np.sort(rng.integers(0, 2_000_000_000, 20_000).astype(np.int64))
    t_b = np.sort(rng.integers(0, 2_000_000_000, 20_000).astype(np.int64))
    return t_a, t_b


def _write_peaks_csv(path: Path, rows: list[tuple[float, float]]) -> Path:
    with path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=["delay_ps", "counts"])
        writer.writeheader()
        for delay_ps, counts in rows:
            writer.writerow({"delay_ps": delay_ps, "counts": counts})
    return path


def test_delta_histogram_bins_known_delay() -> None:
    t_a = np.asarray([1000, 2000, 3000], dtype=np.int64)
    t_b = np.asarray([1100, 2100, 3100], dtype=np.int64)

    centers, counts = delta_histogram(t_a, t_b, half_window_ps=500, bin_ps=20)

    assert centers.size == counts.size == 51
    assert int(counts.sum()) == 3
    peak = int(np.argmax(counts))
    assert abs(centers[peak] - 100.0) <= 10.0


def test_delta_histogram_respects_center_offset() -> None:
    t_a = np.asarray([5000], dtype=np.int64)
    t_b = np.asarray([6000], dtype=np.int64)

    centers, counts = delta_histogram(
        t_a, t_b, half_window_ps=100, bin_ps=10, center_ps=1000.0
    )

    assert int(counts.sum()) == 1
    assert abs(centers[int(np.argmax(counts))] - 1000.0) <= 5.0


def test_locate_histogram_peak_sub_bin_interpolation() -> None:
    centers = np.arange(-100.0, 100.0, 2.0) + 1.0
    counts = np.exp(-0.5 * ((centers - 12.7) / 6.0) ** 2) * 500.0

    peak = locate_histogram_peak(centers, counts.astype(np.int64), smooth_bins=5)

    assert peak is not None
    assert abs(peak["peak_ps"] - 12.7) <= 2.0
    assert peak["significance"] > 5.0
    assert peak["at_search_edge"] is False


def test_even_boxcar_kernel_has_no_half_bin_bias() -> None:
    centers = np.arange(101, dtype=float)
    counts = np.zeros(101, dtype=np.int64)
    counts[50] = 1000

    odd = locate_histogram_peak(centers, counts, smooth_bins=15)
    even = locate_histogram_peak(centers, counts, smooth_bins=14)

    assert odd is not None and even is not None
    assert odd["peak_ps"] == pytest.approx(50.0, abs=1e-9)
    assert even["peak_ps"] == pytest.approx(50.0, abs=1e-9)


def test_noisy_background_does_not_let_flat_top_argmax_wander() -> None:
    """The flat plateau of a smoothed narrow peak is noisy, not bit-identical."""
    centers = np.arange(-25_000, 25_000, 20, dtype=float) + 10.0
    rng = np.random.default_rng(0)
    counts = rng.poisson(14, size=centers.size).astype(np.int64)
    start = int(np.argmin(np.abs(centers - 400))) - 1
    counts[start:start + 3] += np.asarray([400, 800, 500])

    peak = locate_histogram_peak(centers, counts, smooth_bins=15)

    assert peak is not None
    # Weighted centre of the three signal bins at 370, 390, 410 ps is 390 ps.
    assert peak["peak_ps"] == pytest.approx(390.0, abs=1.0)
    assert peak["at_search_edge"] is False


def test_estimate_tau_align_recovers_known_delay() -> None:
    t_a, t_b = _synthetic_tags(delay_ps=1150)

    info = estimate_tau_align_from_tags(t_a, t_b)

    assert info["method"] == "auto_correlation"
    assert info["trusted"] is True
    assert info["untrusted_reasons"] == []
    assert info["n_pairs"] > 0
    assert abs(info["tau_align_ps"] - 1150) <= 10
    assert abs(info["tau_align_ps_exact"] - 1150.0) <= 10.0
    assert info["coarse"]["significance"] > MIN_SIGNIFICANCE
    assert info["refine"]["significance"] > MIN_SIGNIFICANCE
    assert info["refine_used"] is True


def test_estimate_tau_align_recovers_negative_delay() -> None:
    t_a, t_b = _synthetic_tags(delay_ps=-830, seed=11)

    info = estimate_tau_align_from_tags(t_a, t_b)

    assert info["trusted"] is True
    assert "refine" in info
    assert info["refine_used"] is True
    assert abs(info["tau_align_ps"] - (-830)) <= 10


def test_coarse_only_estimate_stays_within_one_smoothing_width() -> None:
    t_a, t_b = _synthetic_tags(delay_ps=-830, seed=11)

    info = estimate_tau_align_from_tags(t_a, t_b, refine=False)

    assert info["trusted"] is True
    assert "refine" not in info
    assert info["refine_used"] is False
    assert abs(info["tau_align_ps"] - (-830)) <= DEFAULT_TAU_SMOOTH_PS / 2 + DEFAULT_TAU_COARSE_BIN_PS


def test_estimate_tau_align_rejects_empty_pair_window() -> None:
    t_a = np.asarray([10_000], dtype=np.int64)
    t_b = np.asarray([50_000], dtype=np.int64)

    with pytest.raises(RuntimeError, match="no A-B pairs"):
        estimate_tau_align_from_tags(t_a, t_b, search_window_ps=10)


def test_pure_accidental_data_is_not_trusted() -> None:
    """A null acquisition must fail closed, even if a local centroid looks sharp."""
    t_a, t_b = _accidental_only()

    info = estimate_tau_align_from_tags(t_a, t_b)

    assert info["n_pairs"] >= 5_000
    assert info["coarse"]["significance"] < MIN_SIGNIFICANCE
    assert info["trusted"] is False
    assert info["untrusted_reasons"]
    # The local centroid is computed for diagnostics but must not be used or
    # let a weak coarse peak pass the trust gate.
    assert info["refine_used"] is False
    assert info["tau_align_ps_exact"] == info["coarse"]["peak_ps"]

    with pytest.raises(TauCalibrationError, match="not trustworthy") as caught:
        resolve_tau_alignment(
            t_a=t_a,
            t_b=t_b,
            explicit_tau_align_ps=None,
            peaks_csv=None,
            force_auto=False,
            auto_kwargs={},
        )
    assert caught.value.info["trusted"] is False


def test_residual_probe_does_not_trust_pure_accidental_peak() -> None:
    t_a, t_b = _accidental_only()

    residual_ps, trusted, info = measure_residual_peak_ps(
        t_a, t_b, 0.0, tau_auto=None, auto_kwargs={}
    )

    assert trusted is False
    assert np.isfinite(residual_ps)
    assert info["significance"] < MIN_SIGNIFICANCE
    assert info["reasons"]


def test_auto_path_propagates_untrusted_verdict_to_residual_probe() -> None:
    t_a, t_b = _accidental_only()
    info = estimate_tau_align_from_tags(t_a, t_b)

    residual_ps, trusted, probe = measure_residual_peak_ps(
        t_a, t_b, info["tau_align_ps"], tau_auto=info, auto_kwargs={}
    )

    assert trusted is False
    assert probe["significance"] < MIN_SIGNIFICANCE
    assert abs(residual_ps) <= 0.5


def test_peak_at_search_window_edge_is_not_trusted() -> None:
    rng = np.random.default_rng(19)
    t_a = np.sort(rng.choice(np.arange(0, 10_000_000, dtype=np.int64), 10_000, replace=False))
    t_b = t_a + 24_900

    info = estimate_tau_align_from_tags(t_a, t_b, search_window_ps=25_000)

    assert info["n_pairs"] >= 5_000
    assert abs(info["coarse"]["peak_ps"] - 24_900) <= 30
    assert info["coarse"]["at_search_edge"] is True
    assert info["trusted"] is False
    assert any("edge" in reason for reason in info["untrusted_reasons"])


def test_estimator_reports_near_equal_clusters() -> None:
    rng = np.random.default_rng(23)
    span = 10_000_000
    t_a = np.sort(rng.integers(0, span, 4000).astype(np.int64))
    t_b = np.sort(rng.integers(0, span, 500).astype(np.int64))
    first = rng.choice(t_a, 800, replace=False)
    remaining = np.setdiff1d(t_a, first, assume_unique=True)
    second = rng.choice(remaining, 800, replace=False)
    signal = np.concatenate(
        [
            first + 400 + rng.normal(0.0, 8.0, 800).astype(np.int64),
            second + 2400 + rng.normal(0.0, 8.0, 800).astype(np.int64),
        ]
    )
    t_b = np.sort(np.concatenate([t_b, signal]))

    info = estimate_tau_align_from_tags(t_a, t_b, refine=False)

    assert info["coarse"]["n_near_equal"] >= 2
    candidate_positions = [c["peak_ps"] for c in info["coarse"]["near_equal_candidates"]]
    assert any(abs(pos - 400) <= 60 for pos in candidate_positions)
    assert any(abs(pos - 2400) <= 60 for pos in candidate_positions)


def test_resolve_explicit_value_and_rounding() -> None:
    alignment = resolve_tau_alignment(
        t_a=np.asarray([], dtype=np.int64),
        t_b=np.asarray([], dtype=np.int64),
        explicit_tau_align_ps=-1234.6,
        peaks_csv=None,
        force_auto=True,
        auto_kwargs={},
    )

    assert alignment.source == "explicit"
    assert alignment.applied_ps == -1235
    assert alignment.exact_ps == -1234.6
    assert alignment.auto is None


def test_resolve_explicit_prefers_value_even_with_peaks_csv(tmp_path: Path) -> None:
    peaks = _write_peaks_csv(tmp_path / "peaks.csv", [(830.0, 99.0)])
    alignment = resolve_tau_alignment(
        t_a=np.asarray([], dtype=np.int64),
        t_b=np.asarray([], dtype=np.int64),
        explicit_tau_align_ps=-1234.0,
        peaks_csv=peaks,
        force_auto=False,
        auto_kwargs={},
    )

    assert alignment.source == "explicit"
    assert alignment.applied_ps == -1234
    assert alignment.auto is None


def test_resolve_auto_recovers_known_delay() -> None:
    t_a, t_b = _synthetic_tags(delay_ps=400)
    alignment = resolve_tau_alignment(
        t_a=t_a,
        t_b=t_b,
        explicit_tau_align_ps=None,
        peaks_csv=None,
        force_auto=False,
        auto_kwargs={},
    )

    assert alignment.source == "auto_correlation"
    assert alignment.auto is not None and alignment.auto["trusted"] is True
    assert alignment.applied_ps == alignment.auto["tau_align_ps"]
    assert abs(alignment.applied_ps - 400) <= 10


def test_resolve_uses_brightest_peak_of_peaks_csv(tmp_path: Path) -> None:
    peaks = _write_peaks_csv(
        tmp_path / "pminus_peaks.csv",
        [(-500.0, 10.0), (830.0, 99.0), (1200.0, 30.0)],
    )
    t_a, t_b = _synthetic_tags(delay_ps=400)

    alignment = resolve_tau_alignment(
        t_a=t_a,
        t_b=t_b,
        explicit_tau_align_ps=None,
        peaks_csv=peaks,
        force_auto=False,
        auto_kwargs={},
    )

    assert alignment.source == "brightest_peak"
    assert alignment.applied_ps == 830
    assert alignment.auto is None


def test_resolve_force_auto_ignores_peaks_csv(tmp_path: Path) -> None:
    peaks = _write_peaks_csv(tmp_path / "pminus_peaks.csv", [(830.0, 99.0)])
    t_a, t_b = _synthetic_tags(delay_ps=400)

    alignment = resolve_tau_alignment(
        t_a=t_a,
        t_b=t_b,
        explicit_tau_align_ps=None,
        peaks_csv=peaks,
        force_auto=True,
        auto_kwargs={},
    )

    assert alignment.source == "auto_correlation"
    assert alignment.auto is not None
    assert abs(alignment.applied_ps - 400) <= 10


def test_peaks_csv_ignores_nonfinite_and_nonpositive_counts(tmp_path: Path) -> None:
    peaks = _write_peaks_csv(
        tmp_path / "peaks.csv",
        [(float("nan"), float("nan")), (500.0, 0.0), (-123.0, 5.0), (777.0, 8.0)],
    )

    assert infer_tau_align_brightest(peaks) == 777.0


def test_peaks_csv_without_valid_rows_raises(tmp_path: Path) -> None:
    peaks = _write_peaks_csv(tmp_path / "peaks.csv", [(500.0, 0.0), (float("nan"), 3.0)])

    with pytest.raises(ValueError, match="Cannot determine tau_align_ps"):
        infer_tau_align_brightest(peaks)


def test_residual_probe_untrusted_for_tiny_sample() -> None:
    t_a = np.asarray([1_000_000, 2_000_000, 3_000_000], dtype=np.int64)
    t_b = np.sort(
        np.concatenate([t_a + 500, np.arange(0, 10_000_000, 3_000_000)]).astype(np.int64)
    )

    residual_ps, trusted, info = measure_residual_peak_ps(
        t_a, t_b, -130.0, tau_auto=None, auto_kwargs={"search_window_ps": 25_000}
    )

    assert trusted is False
    assert info["n_pairs"] < 5_000
    assert np.isfinite(residual_ps)


def test_residual_probe_trusted_for_well_populated_sample() -> None:
    t_a, t_b = _synthetic_tags(delay_ps=400)

    residual_ps, trusted, info = measure_residual_peak_ps(
        t_a, t_b, 500.0, tau_auto=None, auto_kwargs={"search_window_ps": 25_000}
    )

    assert trusted is True
    assert info["n_pairs"] >= 5_000
    assert abs(residual_ps - (-100.0)) <= 10.0
