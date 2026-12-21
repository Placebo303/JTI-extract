"""Write JTI matrices, diagnostic plots and metadata to one output directory."""

from __future__ import annotations

import csv
import json
from pathlib import Path
from typing import Any

import numpy as np


def _json_default(obj: Any) -> Any:
    if isinstance(obj, Path):
        return str(obj)
    if isinstance(obj, np.ndarray):
        return obj.tolist()
    if isinstance(obj, (np.integer,)):
        return int(obj)
    if isinstance(obj, (np.floating,)):
        return float(obj)
    if isinstance(obj, (np.bool_,)):
        return bool(obj)
    return str(obj)


def _write_csv_rows(path: Path, fieldnames: list[str], rows: list[dict[str, Any]]) -> None:
    with path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=fieldnames)
        writer.writeheader()
        for row in rows:
            writer.writerow({key: row.get(key, "") for key in fieldnames})


def write_matrix_csv(path: Path, matrix: np.ndarray) -> None:
    with path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.writer(handle)
        writer.writerow([""] + list(range(int(matrix.shape[1]))))
        for i in range(int(matrix.shape[0])):
            writer.writerow([i] + [float(value) for value in matrix[i, :].tolist()])


def _pyplot():
    try:
        import matplotlib
        matplotlib.use("Agg")
        import matplotlib.pyplot as plt
    except Exception as exc:  # missing optional extra
        raise RuntimeError(
            f"matplotlib is required for PNG output: {exc}. "
            "Install the plotting extra: pip install -e '.[plotting]'."
        ) from exc
    return plt


def plot_heatmap(path: Path, matrix: np.ndarray) -> None:
    plt = _pyplot()
    n = int(matrix.shape[0])
    fig, ax = plt.subplots(figsize=(6.0, 5.0), dpi=160)
    image = ax.imshow(
        matrix,
        origin="lower",
        cmap="viridis",
        extent=[-0.5, n - 0.5, -0.5, n - 0.5],
        aspect="equal",
    )
    ax.set_title("Raw-aligned JTI")
    # imshow draws columns on x and rows on y: H[i, j] has i=A(row), j=B(column).
    ax.set_xlabel("B-channel time-bin index (j)")
    ax.set_ylabel("A-channel time-bin index (i)")
    fig.colorbar(image, ax=ax, label="Counts")
    fig.tight_layout()
    fig.savefig(str(path))
    plt.close(fig)


def plot_residual_histogram(
    path: Path,
    bin_centers: np.ndarray,
    counts: np.ndarray,
    *,
    tau_align_ps: float,
) -> None:
    plt = _pyplot()
    fig, ax = plt.subplots(figsize=(7.0, 4.0), dpi=150)
    ax.plot(bin_centers, counts, linewidth=0.8, color="steelblue")
    ax.fill_between(bin_centers, counts, alpha=0.15, color="steelblue")
    ax.axvline(0, color="red", linestyle="--", linewidth=0.8, alpha=0.7, label="residual_tau = 0 ps")
    ax.legend(loc="upper right", fontsize=8)
    ax.set_xlabel("Residual delay (ps)")
    ax.set_ylabel("Counts")
    ax.set_title(f"Residual delay histogram (tau_align_ps = {tau_align_ps:.0f} ps)", fontsize=10)
    ax.ticklabel_format(style="sci", axis="y", scilimits=(0, 0))
    fig.tight_layout()
    fig.savefig(str(path))
    plt.close(fig)


def write_artifacts(
    out_dir: Path,
    *,
    matrix: np.ndarray,
    tau_bin_edges: np.ndarray,
    tau_hist: np.ndarray,
    metadata: dict[str, Any],
    summary_row: dict[str, Any] | None,
) -> None:
    """Write all result files and remove a stale summary when SVD was not requested."""
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    write_matrix_csv(out_dir / "H_raw_aligned.csv", matrix)

    np.savez_compressed(
        str(out_dir / "H_raw_aligned.npz"),
        jti_counts=matrix,
        dimension=int(metadata["dimension"]),
        bin_width_ps=int(metadata["binwidth_ps"]),
        frame_origin_ps=int(metadata["frame_origin_ps"]),
        tau_align_ps=int(metadata["tau_align_ps"]),
        delay_min_ps=int(metadata["delay_min_ps"]),
        delay_max_ps=int(metadata["delay_max_ps"]),
        guard_bins=int(metadata["guard_bins"]),
    )

    plot_heatmap(out_dir / "H_raw_aligned.png", matrix)

    bin_centers = (np.asarray(tau_bin_edges[:-1]) + np.asarray(tau_bin_edges[1:])) / 2.0
    _write_csv_rows(
        out_dir / "residual_tau_histogram.csv",
        ["residual_tau_ps", "counts"],
        [
            {"residual_tau_ps": float(center), "counts": int(count)}
            for center, count in zip(bin_centers, tau_hist)
        ],
    )
    plot_residual_histogram(
        out_dir / "residual_tau_histogram.png",
        bin_centers,
        np.asarray(tau_hist),
        tau_align_ps=float(metadata["tau_align_ps"]),
    )

    summary_path = out_dir / "summary.csv"
    if summary_row is not None:
        _write_csv_rows(summary_path, list(summary_row.keys()), [summary_row])
    else:
        # A rerun without --compute-svd must not leave an SVD summary from an
        # earlier invocation in the same output directory.
        summary_path.unlink(missing_ok=True)

    (out_dir / "raw_aligned_meta.json").write_text(
        json.dumps(
            metadata,
            ensure_ascii=False,
            indent=2,
            default=_json_default,
            allow_nan=False,
        ),
        encoding="utf-8",
    )


_write_csv_matrix = write_matrix_csv
_plot_png = plot_heatmap
