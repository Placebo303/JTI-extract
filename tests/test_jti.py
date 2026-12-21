"""Tests for JTI construction, count conservation and summary metrics."""
from __future__ import annotations

import json

import numpy as np
import pytest

from jti_extract.jti import (
    build_jti,
    diagonal_diagnostics,
    schmidt_metrics,
)


def _brute_force(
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
) -> tuple[np.ndarray, dict[str, int]]:
    period = int(dim) * int(bw)
    guard = int(guard_bins) * int(bw)
    t_b_corrected = t_b.astype(np.int64) - int(tau_align_ps)
    accepted = cross = edge = invalid = 0
    expected = np.zeros((dim, dim), dtype=np.float64)
    for a_raw in t_a:
        for b_raw in t_b_corrected:
            residual = int(b_raw - a_raw)
            if not (delay_min_ps <= residual <= delay_max_ps):
                continue
            accepted += 1
            ua = int(a_raw) - int(origin_ps)
            ub = int(b_raw) - int(origin_ps)
            frame_a, frame_b = ua // period, ub // period
            if frame_a != frame_b:
                cross += 1
                continue
            xa = ua - frame_a * period
            xb = ub - frame_a * period
            if not (guard <= xa < period - guard and guard <= xb < period - guard):
                edge += 1
                continue
            i, j = xa // int(bw), xb // int(bw)
            if not (0 <= i < dim and 0 <= j < dim):
                invalid += 1
                continue
            expected[i, j] += 1.0
    return expected, {
        "accepted_pairs_input": accepted,
        "cross_frame_rejected": cross,
        "edge_rejected": edge,
        "invalid_bin": invalid,
        "retained_in_jti": int(expected.sum()),
    }


def test_build_jti_matches_brute_force_and_conserves_counts() -> None:
    for trial in range(120):
        rng = np.random.default_rng(trial)
        n_a = int(rng.integers(0, 50))
        n_b = int(rng.integers(0, 50))
        t_a = np.sort(rng.integers(-5000, 5000, n_a).astype(np.int64))
        t_b = np.sort(rng.integers(-5000, 5000, n_b).astype(np.int64))
        params = {
            "bw": int(rng.integers(1, 25)),
            "dim": int(rng.integers(1, 14)),
            "origin_ps": int(rng.integers(-1000, 1000)),
            "guard_bins": int(rng.integers(0, 4)),
            "delay_min_ps": int(rng.integers(-120, 0)),
            "delay_max_ps": int(rng.integers(0, 120)),
        }
        tau = int(rng.integers(-80, 80))
        chunk = int(rng.integers(1, 25))

        H, meta = build_jti(t_a, t_b, tau, chunk_size=chunk, **params)
        expected, counts = _brute_force(t_a, t_b, tau, **params)

        assert np.array_equal(H, expected), f"trial {trial}"
        for key, value in counts.items():
            assert meta[key] == value, (trial, key)
        assert meta["count_balance_error"] == 0
        assert int(meta["tau_hist_counts"].sum()) == meta["accepted_pairs_input"]
        assert int(meta["tau_hist_counts"].max(initial=0)) <= meta["accepted_pairs_input"]


def test_build_jti_exact_bin_and_delay_endpoints() -> None:
    # One A at bin 1 of a 4-bin frame, one B at bin 2 after correction.
    t_a = np.asarray([12], dtype=np.int64)
    t_b = np.asarray([20], dtype=np.int64)

    H, meta = build_jti(
        t_a,
        t_b,
        tau_align_ps=-2,
        bw=10,
        dim=4,
        origin_ps=0,
        guard_bins=0,
        delay_min_ps=-20,
        delay_max_ps=10,
    )

    # residual = (20 - (-2)) - 12 = 10, the inclusive upper endpoint.
    assert meta["accepted_pairs_input"] == 1
    assert meta["retained_in_jti"] == 1
    assert H[1, 2] == 1.0


def test_build_jti_rejects_invalid_geometry() -> None:
    empty = np.asarray([], dtype=np.int64)
    kwargs = dict(
        bw=20,
        dim=16,
        origin_ps=0,
        guard_bins=2,
        delay_min_ps=-100,
        delay_max_ps=100,
    )
    with pytest.raises(ValueError):
        build_jti(empty, empty, 0, **{**kwargs, "bw": 0})
    with pytest.raises(ValueError):
        build_jti(empty, empty, 0, **{**kwargs, "dim": 0})
    with pytest.raises(ValueError):
        build_jti(empty, empty, 0, **{**kwargs, "guard_bins": -1})
    with pytest.raises(ValueError):
        build_jti(empty, empty, 0, **{**kwargs, "delay_min_ps": 1, "delay_max_ps": -1})
    with pytest.raises(ValueError):
        build_jti(empty, empty, 0, **kwargs, chunk_size=0)


def test_schmidt_metrics_identity_and_product_states() -> None:
    identity = np.eye(4)
    result = schmidt_metrics(identity)
    assert result["K_raw_aligned"] == pytest.approx(4.0)
    assert result["purity"] == pytest.approx(0.25)
    assert result["n_singular_values"] == 4
    assert sum(result["lambda_weights"]) == pytest.approx(1.0)

    product = np.outer([1.0, 2.0, 3.0], [4.0, 5.0])
    result = schmidt_metrics(product)
    assert result["K_raw_aligned"] == pytest.approx(1.0)
    assert result["n_singular_values"] == 1


def test_schmidt_metrics_empty_matrix_is_strict_json_safe() -> None:
    result = schmidt_metrics(np.zeros((4, 4), dtype=np.float64))

    assert result == {
        "K_raw_aligned": None,
        "purity": None,
        "n_singular_values": 0,
        "singular_values": [],
        "lambda_weights": [],
    }
    assert json.dumps(result, allow_nan=False)


def test_diagonal_diagnostics_weighted_offsets() -> None:
    H = np.zeros((4, 4), dtype=np.float64)
    H[0, 1] = 1.0
    H[1, 2] = 1.0
    H[2, 2] = 2.0

    diag = diagonal_diagnostics(H, bw=20)

    # Offsets j-i are 1, 1, 0, 0: mean 0.5, standard deviation 0.5.
    assert diag["weighted_mean_diag_offset_bins"] == pytest.approx(0.5)
    assert diag["weighted_std_diag_offset_bins"] == pytest.approx(0.5)
    assert diag["weighted_mean_diag_offset_ps"] == pytest.approx(10.0)
    assert diag["max_diag_offset_bins"] == 1


def test_diagonal_diagnostics_empty_matrix() -> None:
    diag = diagonal_diagnostics(np.zeros((4, 4)), bw=20)

    assert diag["weighted_mean_diag_offset_ps"] == 0.0
    assert diag["max_diag_offset_bins"] == 0
