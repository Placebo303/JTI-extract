"""CLI defaults and argument validation tests."""
from __future__ import annotations

import pytest

from jti_extract.cli.raw_aligned import build_parser, main, validate_args
from jti_extract.tau import (
    DEFAULT_TAU_COARSE_BIN_PS,
    DEFAULT_TAU_SEARCH_WINDOW_PS,
    DEFAULT_TAU_SMOOTH_PS,
)


def _parse(*extra: str):
    return build_parser().parse_args(["--ttbin", "data.1.ttbin", "--out", "out", *extra])


def test_parser_defaults_and_optional_peaks_csv() -> None:
    args = _parse()

    assert args.peaks_csv is None
    assert args.tau_auto is False
    assert args.tau_align_ps is None
    assert args.tau_search_window_ps == DEFAULT_TAU_SEARCH_WINDOW_PS
    assert args.tau_coarse_bin_ps == DEFAULT_TAU_COARSE_BIN_PS
    assert args.tau_smooth_ps == DEFAULT_TAU_SMOOTH_PS
    assert args.tau_refine is True
    assert args.auto_delay_range is False
    assert args.compute_svd is False
    assert validate_args(args) == []


def test_parser_no_tau_refine_and_auto() -> None:
    args = _parse("--no-tau-refine", "--tau-auto")

    assert args.tau_refine is False
    assert args.tau_auto is True


def test_parser_frame_origin_is_integer_ps() -> None:
    args = _parse("--frame-origin-ps", "25")

    assert args.frame_origin_ps == 25
    with pytest.raises(SystemExit):
        _parse("--frame-origin-ps", "25.5")


def test_validate_args_reports_geometry_and_delay_window_errors() -> None:
    args = _parse(
        "--binwidth-ps", "0",
        "--dimensions", "0",
        "--guard-bins", "-1",
        "--chunk-size", "0",
        "--max-events", "0",
        "--delay-min-ps", "5",
        "--delay-max-ps", "1",
    )

    errors = validate_args(args)
    joined = "\n".join(errors)
    assert "--binwidth-ps must be positive" in joined
    assert "--dimensions must be positive" in joined
    assert "--guard-bins must be >= 0" in joined
    assert "--chunk-size must be positive" in joined
    assert "--max-events must be positive" in joined
    assert "--delay-min-ps must be <= --delay-max-ps" in joined


def test_validate_args_requires_delay_bounds_together() -> None:
    errors = validate_args(_parse("--delay-min-ps", "-100"))

    assert any("must be given together" in error for error in errors)


def test_main_rejects_invalid_arguments_before_running(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as caught:
        main(["--ttbin", "data.1.ttbin", "--out", "out", "--dimensions", "0"])

    assert caught.value.code == 2
    assert "--dimensions must be positive" in capsys.readouterr().err
