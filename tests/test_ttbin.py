"""Tests for the .ttbin tag cache boundary without requiring TimeTagger."""
from __future__ import annotations

import json
from pathlib import Path

import numpy as np

from jti_extract.ttbin import load_tags


def _cache_path(cache_dir: Path, ch_a: int = 1, ch_b: int = 3) -> Path:
    return cache_dir / f"tags_cache_ch{ch_a}_ch{ch_b}.npz"


def test_matching_cache_is_used_without_timetagger(tmp_path: Path) -> None:
    ttbin = tmp_path / "fake.1.ttbin"
    ttbin.write_bytes(b"not a real ttbin; cache must avoid opening it")
    stat = ttbin.stat()
    cache_dir = tmp_path / "_tag_cache"
    cache_dir.mkdir()
    t_a = np.asarray([10, 30, 50], dtype=np.int64)
    t_b = np.asarray([15, 35], dtype=np.int64)
    meta = {
        "ttbin": str(ttbin.resolve()),
        "ttbin_size": int(stat.st_size),
        "ttbin_mtime_ns": int(stat.st_mtime_ns),
        "ch_a": 1,
        "ch_b": 3,
        "max_events": None,
        "channel_counts": {"1": 3, "3": 2},
    }
    np.savez_compressed(
        _cache_path(cache_dir),
        t_a=t_a,
        t_b=t_b,
        meta_json=np.array(json.dumps(meta), dtype=str),
    )

    tags = load_tags(ttbin, cache_dir, 1, 3, None)

    assert np.array_equal(tags.t_a, t_a)
    assert np.array_equal(tags.t_b, t_b)
    assert tags.meta["channel_counts"] == {"1": 3, "3": 2}


def test_cache_miss_reads_once_and_then_reuses(tmp_path: Path, monkeypatch) -> None:
    ttbin = tmp_path / "fake.1.ttbin"
    ttbin.write_bytes(b"abc")
    cache_dir = tmp_path / "_tag_cache"
    calls: list[tuple] = []

    def fake_reader(path, ch_a, ch_b, max_events):
        calls.append((path, ch_a, ch_b, max_events))
        return (
            np.asarray([1, 2, 3], dtype=np.int64),
            np.asarray([4, 5], dtype=np.int64),
            {"channel_counts": {"1": 3, "3": 2}, "n_events_read": 5},
        )

    monkeypatch.setattr("jti_extract.ttbin._read_with_timetagger", fake_reader)
    first = load_tags(ttbin, cache_dir, 1, 3, None)

    assert np.array_equal(first.t_a, [1, 2, 3])
    assert np.array_equal(first.t_b, [4, 5])
    assert first.meta["n_events_read"] == 5
    assert _cache_path(cache_dir).exists()
    assert len(calls) == 1

    def must_not_read(*args, **kwargs):
        raise AssertionError("matching cache should have avoided reading the ttbin")

    monkeypatch.setattr("jti_extract.ttbin._read_with_timetagger", must_not_read)
    second = load_tags(ttbin, cache_dir, 1, 3, None)

    assert np.array_equal(second.t_a, first.t_a)
    assert np.array_equal(second.t_b, first.t_b)
    assert second.meta["n_events_read"] == 5
