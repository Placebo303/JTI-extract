"""Command-line interface for raw-aligned JTI extraction."""

from __future__ import annotations

import argparse
import math

from jti_extract.pipeline import run_extraction
from jti_extract.tau import (
    DEFAULT_TAU_COARSE_BIN_PS,
    DEFAULT_TAU_REFINE_BIN_PS,
    DEFAULT_TAU_REFINE_WINDOW_PS,
    DEFAULT_TAU_SEARCH_WINDOW_PS,
    DEFAULT_TAU_SMOOTH_PS,
)


def run_raw_aligned(args: argparse.Namespace) -> dict:
    """Compatibility alias for :func:`jti_extract.pipeline.run_extraction`."""
    return run_extraction(args)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="jti-raw-aligned",
        description=(
            "Extract a raw-aligned JTI matrix from TimeTagger .ttbin time tags. "
            "Global B-channel delay correction and a global residual-delay window only."
        )
    )
    parser.add_argument("--ttbin", required=True, help="Path to the .1.ttbin data shard.")
    parser.add_argument("--out", required=True, help="Output directory.")

    delay = parser.add_argument_group("delay calibration")
    delay.add_argument(
        "--peaks-csv",
        default=None,
        help="Optional CSV with delay_ps/counts columns; its brightest row supplies tau.",
    )
    delay.add_argument(
        "--tau-align-ps",
        type=float,
        default=None,
        help="Explicit B-channel delay in ps (rounded to the applied integer). Overrides auto.",
    )
    delay.add_argument(
        "--tau-auto",
        action="store_true",
        help="Use time-tag correlation even when --peaks-csv is supplied.",
    )
    delay.add_argument(
        "--tau-search-window-ps",
        type=int,
        default=DEFAULT_TAU_SEARCH_WINDOW_PS,
        help="Half-width of the A-B correlation search window in ps.",
    )
    delay.add_argument(
        "--tau-coarse-bin-ps",
        type=int,
        default=DEFAULT_TAU_COARSE_BIN_PS,
        help="Coarse correlation histogram bin width in ps.",
    )
    delay.add_argument(
        "--tau-smooth-ps",
        type=int,
        default=DEFAULT_TAU_SMOOTH_PS,
        help="Boxcar smoothing width applied to the coarse correlation histogram in ps.",
    )
    delay.add_argument(
        "--tau-refine",
        action=argparse.BooleanOptionalAction,
        default=True,
        help="Refine the coarse delay with a local centroid pass (default: on).",
    )
    delay.add_argument(
        "--tau-refine-window-ps",
        type=int,
        default=DEFAULT_TAU_REFINE_WINDOW_PS,
        help="Half-width of the local centroid window in ps.",
    )
    delay.add_argument(
        "--tau-refine-bin-ps",
        type=int,
        default=DEFAULT_TAU_REFINE_BIN_PS,
        help="Fine histogram bin width in ps.",
    )

    frame = parser.add_argument_group("frame geometry")
    frame.add_argument("--frame-origin-ps", type=int, default=0, help="Frame origin in ps.")
    frame.add_argument("--binwidth-ps", type=int, default=20, help="JTI bin width in ps.")
    frame.add_argument("--dimensions", type=int, default=128, help="JTI matrix dimension N.")
    frame.add_argument("--guard-bins", type=int, default=2, help="Guarded bins at each frame edge.")

    window = parser.add_argument_group("residual-delay window")
    window.add_argument("--delay-min-ps", type=int, default=None, help="Lower bound in ps.")
    window.add_argument("--delay-max-ps", type=int, default=None, help="Upper bound in ps.")
    window.add_argument(
        "--delay-window-ps",
        type=int,
        default=None,
        help="Half-width in ps; gives centre +/- this value. Ignored with explicit min/max.",
    )
    window.add_argument(
        "--auto-delay-range",
        action="store_true",
        help="Centre the window on a trustworthy measured residual peak (otherwise keep 0 ps).",
    )

    channels = parser.add_argument_group("channels")
    channels.add_argument("--raw-ch-a-id", type=int, default=2, help="TimeTagger channel A.")
    channels.add_argument("--raw-ch-b-id", type=int, default=3, help="TimeTagger channel B.")

    extra = parser.add_argument_group("performance and optional analysis")
    extra.add_argument("--max-events", type=int, default=None, help="Max raw records to read.")
    extra.add_argument("--chunk-size", type=int, default=50_000, help="A events per pairing chunk.")
    extra.add_argument("--compute-svd", action="store_true", help="Compute Schmidt-like K and write summary.csv.")
    return parser


def validate_args(args: argparse.Namespace) -> list[str]:
    """Return user-facing validation errors for parsed arguments."""
    errors: list[str] = []
    for name, label in (
        ("binwidth_ps", "--binwidth-ps"),
        ("dimensions", "--dimensions"),
        ("chunk_size", "--chunk-size"),
        ("tau_search_window_ps", "--tau-search-window-ps"),
        ("tau_coarse_bin_ps", "--tau-coarse-bin-ps"),
        ("tau_smooth_ps", "--tau-smooth-ps"),
        ("tau_refine_window_ps", "--tau-refine-window-ps"),
        ("tau_refine_bin_ps", "--tau-refine-bin-ps"),
    ):
        if getattr(args, name) <= 0:
            errors.append(f"{label} must be positive")
    if args.guard_bins < 0:
        errors.append("--guard-bins must be >= 0")
    if args.max_events is not None and args.max_events <= 0:
        errors.append("--max-events must be positive when given")
    if args.raw_ch_a_id == args.raw_ch_b_id:
        errors.append("--raw-ch-a-id and --raw-ch-b-id must be different")
    if args.tau_align_ps is not None and not math.isfinite(args.tau_align_ps):
        errors.append("--tau-align-ps must be a finite number")
    if args.delay_window_ps is not None and args.delay_window_ps <= 0:
        errors.append("--delay-window-ps must be positive")
    if (args.delay_min_ps is None) != (args.delay_max_ps is None):
        errors.append("--delay-min-ps and --delay-max-ps must be given together")
    if (
        args.delay_min_ps is not None
        and args.delay_max_ps is not None
        and args.delay_min_ps > args.delay_max_ps
    ):
        errors.append("--delay-min-ps must be <= --delay-max-ps")
    return errors


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    errors = validate_args(args)
    if errors:
        parser.error("; ".join(errors))
    try:
        meta = run_extraction(args)
    except (RuntimeError, ValueError, OSError) as exc:
        parser.exit(2, f"jti-raw-aligned: error: {exc}\n")
    print("\n=== Raw-aligned JTI ===")
    print(f"  tau_align_ps = {meta['tau_align_ps']} ({meta['tau_align_source']})")
    print(f"  delay range  = [{meta['delay_min_ps']}, {meta['delay_max_ps']}] ps")
    print(f"  retained     = {meta['retained_in_jti']:,} / {meta['accepted_pairs_input']:,}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
