"""Read the two time-tag streams used by JTI extraction from a .ttbin file.

The Swabian Python API is only needed on a cache miss.  Parsed tags are cached
as an uncompressed-in-memory npz so parameter scans over the same acquisition
do not have to read the raw file again.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
import json
import os
from pathlib import Path
import sys
from typing import Any

import numpy as np


CACHE_DIRNAME = "_tag_cache"


@dataclass(frozen=True)
class Tags:
    """Sorted raw timestamps (ps) for channels A and B plus read metadata."""

    t_a: np.ndarray
    t_b: np.ndarray
    meta: dict[str, Any]


def _cache_file(cache_dir: Path, ch_a: int, ch_b: int) -> Path:
    return Path(cache_dir) / f"tags_cache_ch{int(ch_a)}_ch{int(ch_b)}.npz"


def _load_cache(path: Path, expected: dict[str, Any]) -> Tags | None:
    if not path.exists():
        return None
    try:
        with np.load(str(path), allow_pickle=False) as data:
            meta = json.loads(str(data["meta_json"].item()))
            if all(meta.get(key) == value for key, value in expected.items()):
                return Tags(
                    np.asarray(data["t_a"], dtype=np.int64),
                    np.asarray(data["t_b"], dtype=np.int64),
                    meta,
                )
    except Exception:
        # A truncated or incompatible cache is simply rebuilt.
        return None
    return None


def _read_with_timetagger(
    ttbin: Path,
    ch_a: int,
    ch_b: int,
    max_events: int | None,
) -> tuple[np.ndarray, np.ndarray, dict[str, Any]]:
    try:
        from TimeTagger import FileReader  # type: ignore
    except Exception as exc:
        raise RuntimeError(
            f"cannot import the Swabian TimeTagger Python API from {sys.executable}: {exc}. "
            "Install Swabian Time Tagger or add its driver/python directory to PYTHONPATH."
        ) from exc

    reader = FileReader(str(ttbin))
    try:
        config: dict[str, Any] = dict(reader.getConfiguration())
    except Exception as exc:  # pragma: no cover - depends on the reader version
        config = {"getConfiguration_error": repr(exc)}

    chunks_a: list[np.ndarray] = []
    chunks_b: list[np.ndarray] = []
    total = 0
    event_types: Counter[int] = Counter()
    channels_seen: Counter[int] = Counter()

    while reader.hasData():
        n = 1_000_000
        if max_events is not None:
            remaining = int(max_events) - total
            if remaining <= 0:
                break
            n = min(n, remaining)
        data = reader.getData(n)
        channels = np.asarray(data.getChannels(), dtype=np.int64)
        timestamps = np.asarray(data.getTimestamps(), dtype=np.int64)
        types = np.asarray(data.getEventTypes(), dtype=np.int64)
        total += int(timestamps.size)

        for value, count in zip(*np.unique(types, return_counts=True)):
            event_types[int(value)] += int(count)
        for value, count in zip(*np.unique(channels, return_counts=True)):
            channels_seen[int(value)] += int(count)

        # Event type 0 is a detected photon event; other types are markers.
        valid = types == 0
        chunks_a.append(timestamps[valid & (channels == int(ch_a))])
        chunks_b.append(timestamps[valid & (channels == int(ch_b))])

    t_a = np.sort(np.concatenate(chunks_a)) if chunks_a else np.empty(0, dtype=np.int64)
    t_b = np.sort(np.concatenate(chunks_b)) if chunks_b else np.empty(0, dtype=np.int64)
    span_ps = 0
    if t_a.size and t_b.size:
        span_ps = int(max(t_a[-1], t_b[-1]) - min(t_a[0], t_b[0]))

    return t_a, t_b, {
        "n_events_read": int(total),
        "n_ch_a": int(t_a.size),
        "n_ch_b": int(t_b.size),
        "span_ps": span_ps,
        "span_s": float(span_ps * 1e-12),
        "event_type_counts": {str(k): int(v) for k, v in sorted(event_types.items())},
        "channel_counts": {str(k): int(v) for k, v in sorted(channels_seen.items())},
        "file_configuration": config,
    }


def load_tags(
    ttbin: Path,
    cache_dir: Path,
    ch_a: int,
    ch_b: int,
    max_events: int | None,
) -> Tags:
    """Load A/B photon timestamps, reusing a matching cache when possible.

    ``max_events`` limits the number of raw file records read (all event types
    and channels), not the number of events in either selected channel.
    Timestamps are returned sorted ascending in both arrays.
    """
    ttbin = Path(ttbin)
    cache_dir = Path(cache_dir)
    cache_dir.mkdir(parents=True, exist_ok=True)
    cache = _cache_file(cache_dir, ch_a, ch_b)
    stat = ttbin.stat()
    expected = {
        "ttbin": str(ttbin.resolve()),
        "ttbin_size": int(stat.st_size),
        "ttbin_mtime_ns": int(stat.st_mtime_ns),
        "ch_a": int(ch_a),
        "ch_b": int(ch_b),
        "max_events": int(max_events) if max_events is not None else None,
    }

    cached = _load_cache(cache, expected)
    if cached is not None:
        return cached

    t_a, t_b, extra = _read_with_timetagger(ttbin, int(ch_a), int(ch_b), max_events)
    meta = {**expected, "cache_path": str(cache), **extra}
    tmp = cache.with_name(cache.name + ".tmp.npz")
    np.savez_compressed(
        str(tmp),
        t_a=t_a,
        t_b=t_b,
        meta_json=np.array(json.dumps(meta, ensure_ascii=False), dtype=str),
    )
    os.replace(tmp, cache)
    return Tags(t_a, t_b, meta)
