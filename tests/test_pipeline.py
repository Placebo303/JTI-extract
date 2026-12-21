"""End-to-end tests for the extraction pipeline and output contract."""
from __future__ import annotations

import csv
import json
from pathlib import Path

import numpy as np
import pytest

from jti_extract.cli.raw_aligned import build_parser, main
from jti_extract.pipeline import run_extraction
from jti_extract.ttbin import Tags


def _paired_tags(seed: int = 4) -> tuple[np.ndarray, np.ndarray]:
    """Simple same-frame pairs with true delay +5 ps across 20 frames."""
    rng = np.random.default_rng(seed)
    t_a: list[int] = []
    t_b: list[int] = []
    for frame in range(20):
        times = np.arange(frame * 1000 + 100, frame * 1000 + 900, 40, dtype=np.int64)
        t_a.extend(times.tolist())
        t_b.extend((times + 5 + rng.integers(-2, 3, times.size)).tolist())
    return np.sort(np.asarray(t_a, dtype=np.int64)), np.sort(np.asarray(t_b, dtype=np.int64))


def _strong_tags(delay_ps: int = 400) -> tuple[np.ndarray, np.ndarray]:
    """Synthetic tags with a known correlation peak plus accidental background."""
    rng = np.random.default_rng(7)
    span = 10_000_000
    t_a = np.sort(rng.integers(0, span, 3500).astype(np.int64))
    t_b = np.sort(rng.integers(0, span, 500).astype(np.int64))
    source = rng.choice(t_a, 1500, replace=False)
    signal = source + delay_ps + rng.normal(0.0, 8.0, 1500).astype(np.int64)
    return t_a, np.sort(np.concatenate([t_b, signal]))


def _accidental_tags() -> tuple[np.ndarray, np.ndarray]:
    rng = np.random.default_rng(1000)
    t_a = np.sort(rng.integers(0, 2_000_000_000, 20_000).astype(np.int64))
    t_b = np.sort(rng.integers(0, 2_000_000_000, 20_000).astype(np.int64))
    return t_a, t_b


def _use_tags(monkeypatch: pytest.MonkeyPatch, t_a: np.ndarray, t_b: np.ndarray) -> None:
    def fake_load_tags(*args, **kwargs):
        return Tags(t_a, t_b, {"channel_counts": {"1": int(t_a.size), "3": int(t_b.size)}})

    monkeypatch.setattr("jti_extract.pipeline.load_tags", fake_load_tags)


def _args(out_dir: Path, *extra: str) -> list[str]:
    return [
        "--ttbin", "fake.1.ttbin",
        "--out", str(out_dir),
        "--raw-ch-a-id", "1",
        "--raw-ch-b-id", "3",
        "--binwidth-ps", "20",
        "--dimensions", "50",
        "--guard-bins", "2",
        "--delay-window-ps", "200",
        *extra,
    ]


def _run(out_dir: Path, *extra: str) -> dict:
    args = build_parser().parse_args(_args(out_dir, *extra))
    return run_extraction(args)


def test_explicit_fractional_tau_rounds_before_applying(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    t_a, t_b = _paired_tags()
    _use_tags(monkeypatch, t_a, t_b)
    out = tmp_path / "run"

    meta = _run(out, "--tau-align-ps", "-23.6", "--compute-svd")

    assert meta["tau_align_ps"] == -24
    assert isinstance(meta["tau_align_ps"], int)
    assert meta["tau_align_ps_exact"] == pytest.approx(-23.6)
    assert meta["tau_align_source"] == "explicit"
    assert meta["tau_auto"] is None
    assert meta["count_balance_error"] == 0
    assert meta["retained_in_jti"] == meta["accepted_pairs_input"] - (
        meta["cross_frame_rejected"] + meta["edge_rejected"] + meta["invalid_bin"]
    )

    names = {path.name for path in out.iterdir()}
    assert {
        "H_raw_aligned.csv",
        "H_raw_aligned.npz",
        "H_raw_aligned.png",
        "residual_tau_histogram.csv",
        "residual_tau_histogram.png",
        "raw_aligned_meta.json",
        "summary.csv",
    } <= names

    with np.load(out / "H_raw_aligned.npz") as data:
        assert int(data["tau_align_ps"]) == -24
        assert int(data["jti_counts"].sum()) == meta["retained_in_jti"]
        assert data["jti_counts"].shape == (50, 50)

    on_disk = json.loads((out / "raw_aligned_meta.json").read_text(encoding="utf-8"))
    assert on_disk == meta
    assert "NaN" not in (out / "raw_aligned_meta.json").read_text(encoding="utf-8")
    assert meta["K_raw_aligned"] is not None and np.isfinite(meta["K_raw_aligned"])

    with (out / "summary.csv").open(encoding="utf-8", newline="") as handle:
        row = next(csv.DictReader(handle))
    assert row["tau_align_ps"] == "-24"
    assert row["tau_align_ps_exact"] == "-23.6"


def test_rerun_without_svd_removes_stale_summary(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    t_a, t_b = _paired_tags()
    _use_tags(monkeypatch, t_a, t_b)
    out = tmp_path / "run"

    _run(out, "--tau-align-ps", "0", "--compute-svd")
    assert (out / "summary.csv").exists()

    meta = _run(out, "--tau-align-ps", "0")

    assert not (out / "summary.csv").exists()
    assert "K_raw_aligned" not in meta


def test_empty_matrix_svd_is_null_and_strict_json(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _use_tags(monkeypatch, np.asarray([0, 10], dtype=np.int64), np.asarray([0, 10], dtype=np.int64))
    out = tmp_path / "empty"

    meta = run_extraction(
        build_parser().parse_args(
            [
                "--ttbin", "fake.1.ttbin", "--out", str(out),
                "--tau-align-ps", "0",
                "--delay-min-ps", "5000", "--delay-max-ps", "6000",
                "--compute-svd",
            ]
        )
    )

    assert meta["accepted_pairs_input"] == 0
    assert meta["retained_in_jti"] == 0
    assert meta["count_balance_error"] == 0
    assert meta["K_raw_aligned"] is None
    assert meta["purity"] is None
    assert meta["lambda1"] is None
    text = (out / "raw_aligned_meta.json").read_text(encoding="utf-8")
    assert "NaN" not in text and "Infinity" not in text
    assert json.loads(text)["K_raw_aligned"] is None
    with (out / "summary.csv").open(encoding="utf-8", newline="") as handle:
        row = next(csv.DictReader(handle))
    assert row["K_raw_aligned"] == ""
    with np.load(out / "H_raw_aligned.npz") as data:
        assert int(data["jti_counts"].sum()) == 0


def test_auto_tau_end_to_end(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    t_a, t_b = _strong_tags(delay_ps=400)
    _use_tags(monkeypatch, t_a, t_b)
    out = tmp_path / "auto"

    meta = _run(out, "--compute-svd")

    assert meta["tau_align_source"] == "auto_correlation"
    assert meta["tau_auto"]["trusted"] is True
    assert meta["tau_auto"]["refine_used"] is True
    assert abs(meta["tau_align_ps"] - 400) <= 10
    assert abs(meta["tau_align_ps_exact"] - 400) <= 10
    assert meta["retained_in_jti"] > 0
    assert meta["count_balance_error"] == 0


def test_untrusted_auto_tau_refuses_to_write_a_matrix(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    t_a, t_b = _accidental_tags()
    _use_tags(monkeypatch, t_a, t_b)
    out = tmp_path / "refused"

    with pytest.raises(SystemExit) as caught:
        main(_args(out, "--compute-svd"))

    assert caught.value.code == 2
    captured = capsys.readouterr()
    assert "automatic delay calibration is not trustworthy" in captured.err
    assert "Refusing to use it" in captured.err
    assert not (out / "raw_aligned_meta.json").exists()
    assert not (out / "H_raw_aligned.npz").exists()


def test_auto_delay_range_does_not_move_window_on_untrusted_probe(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    t_a, t_b = _accidental_tags()
    _use_tags(monkeypatch, t_a, t_b)
    out = tmp_path / "centred"

    meta = _run(
        out,
        "--tau-align-ps", "0",
        "--auto-delay-range",
        "--delay-window-ps", "400",
    )

    assert meta["delay_window_center_ps"] == 0
    assert meta["delay_range_auto_centered"] is False
    assert "is not trustworthy" in capsys.readouterr().out


def test_auto_delay_range_moves_window_to_trusted_residual(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    t_a, t_b = _strong_tags(delay_ps=400)
    _use_tags(monkeypatch, t_a, t_b)
    out = tmp_path / "centred"

    meta = _run(out, "--tau-align-ps", "0", "--auto-delay-range", "--delay-window-ps", "200")

    assert meta["delay_range_auto_centered"] is True
    assert abs(meta["delay_window_center_ps"] - 400) <= 15
    assert meta["delay_min_ps"] == meta["delay_window_center_ps"] - 200
    assert meta["delay_max_ps"] == meta["delay_window_center_ps"] + 200
