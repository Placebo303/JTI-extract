# Changelog

## [0.5.0] - 2026-12-21

### Reliability

- Automatic delay calibration now **fails closed**. The coarse correlation peak must pass all three gates before any result is used: at least 5,000 A–B pairs in the search window, coarse significance >=5 sigma, and not at `search_edge`. Previously a weak coarse peak could be replaced by a seemingly sharper local centroid and accepted.
- Refinement (`--tau-refine`) is now only a precision step after the coarse gate. Its local significance is not an independent discovery test.
- `tau_auto` records `trusted` and `untrusted_reasons`; untrusted automatic calibration raises `TauCalibrationError` (CLI exit code 2) instead of warning and writing a matrix.
- `--auto-delay-range` uses the same trust verdict for both explicit-tau probes and automatic tau; untrusted peaks leave the window centred at 0 ps.
- Boxcar-smoothed coarse peaks use a relative top-region centre, so background noise no longer makes the argmax wander along a flat-topped narrow peak. Even-length smoothing kernels no longer have a half-bin bias.
- Peaks near the search-window edge are now found and flagged instead of being hidden by edge exclusion.

### Contract and robustness

- `tau_align_ps` in metadata/NPZ is the integer actually applied; `tau_align_ps_exact` preserves the requested/refined value. A request such as `-23.6` is consistently recorded and applied as `-24`.
- Re-running in the same output directory without `--compute-svd` removes a stale `summary.csv`.
- Empty JTI matrices report `null` for undefined K/purity fields and write strict JSON (`allow_nan=False`).
- CLI validates geometric parameters, `--max-events`, paired delay bounds, channel ids and finite tau values before running.
- Tag-cache writes are atomic (temporary file + replace) and malformed caches are safely rebuilt.
- Temporary peak CSVs with `NaN`/non-positive counts are ignored when choosing the brightest valid row.

### Architecture and tests

- Replaced the legacy multi-layer `cli/`, `core/`, `io/`, `plotting/` pile with six focused modules: `ttbin`, `tau`, `jti`, `outputs`, `pipeline`, `cli.raw_aligned`. Removed old `extract.py`, `schmidt.py`, `tdc_*` diagnostics, `archived/`, wrapper re-exports, stale docs/scripts/examples.
- Removed the repository-root `jti_extract` import shim; the package is a normal `src` layout installed with `pip install -e ".[plotting]"`.
- Version now comes from `_version.py` through dynamic setuptools metadata.
- Tests were replaced with 45 focused tests covering trust rejection on pure accidental data, noisy flat-top and edge peaks, even kernels, randomized brute-force matrix equivalence, count conservation, explicit fractional tau, auto end-to-end, SVD/JSON edge cases, cache and CLI validation.

### Earlier releases

- 0.4.0: JTI-only scope; optional peaks CSV; automatic delay from time-tag correlation.
- 0.3.0: raw-aligned JTI as primary mode; archived legacy modes.
- 0.1.0–0.2.0: earlier CV/DV/SVD and multi-line exploratory tools.
