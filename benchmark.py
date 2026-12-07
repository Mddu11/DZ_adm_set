"""HTTP benchmark helpers. Uses only Python's standard library."""

from __future__ import annotations

import json
import math
import statistics
import time
import urllib.error
import urllib.request
from collections import Counter
from typing import Any


def get_json(url: str, timeout: float = 5.0) -> dict[str, Any]:
    request = urllib.request.Request(url, headers={"User-Agent": "nginx-cache-study/1.0"})
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return json.loads(response.read().decode("utf-8"))


def percentile(values: list[float], percent: float) -> float:
    """Return the nearest-rank percentile for a non-empty list."""
    if not values:
        raise ValueError("values must not be empty")
    if not 0 <= percent <= 100:
        raise ValueError("percent must be between 0 and 100")
    ordered = sorted(values)
    index = max(0, math.ceil(percent / 100 * len(ordered)) - 1)
    return ordered[index]


def measure(url: str, requests_count: int, warmup_count: int) -> dict[str, Any]:
    if requests_count < 1:
        raise ValueError("requests_count must be at least 1")
    if warmup_count < 0:
        raise ValueError("warmup_count cannot be negative")

    # Warm-up requests are not included in timing, but they intentionally
    # populate the cache in the cached test scenario.
    for _ in range(warmup_count):
        get_json(url)

    durations_ms: list[float] = []
    cache_statuses: Counter[str] = Counter()

    for _ in range(requests_count):
        request = urllib.request.Request(
            url,
            headers={"User-Agent": "nginx-cache-study/1.0", "Connection": "close"},
        )
        started = time.perf_counter()
        try:
            with urllib.request.urlopen(request, timeout=10.0) as response:
                response.read()
                status = response.headers.get("X-Cache-Status", "NOT_REPORTED")
        except urllib.error.URLError as error:
            raise RuntimeError(f"Request to {url} failed: {error}") from error
        durations_ms.append((time.perf_counter() - started) * 1000)
        cache_statuses[status] += 1

    return {
        "requests": requests_count,
        "warmup": warmup_count,
        "mean_ms": statistics.mean(durations_ms),
        "median_ms": statistics.median(durations_ms),
        "p95_ms": percentile(durations_ms, 95),
        "min_ms": min(durations_ms),
        "max_ms": max(durations_ms),
        "cache_statuses": dict(cache_statuses),
    }
