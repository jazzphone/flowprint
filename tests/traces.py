"""Made-up flow traces drawn the way a Droplet draws them, for the engine's tests.

uses: (start s, end s, L/min) for each fixture's use; overlapping ones add up. The meter rises fast, drops fast until
it is within FAST_GAP of the true flow, then ramps down by SETTLE each second (as the Droplet does); it reports every
REPORT seconds with PER_REPORT samples stamped together, and Home Assistant keeps only the values that changed.
"""

from __future__ import annotations

import random

from flowprint_engine import Reading

T0 = 946684800.0  # 2000-01-01, so no trace looks like anyone's day
RISE = 1.5  # L/min each second
FAST_GAP = 2.3  # L/min
SETTLE = 0.04  # L/min each second
REPORT = 4
PER_REPORT = 3


def true_flow(uses: list[tuple[float, float, float]], t: float) -> float:
    return sum(f for a, b, f in uses if a <= t < b)


def meter(uses: list[tuple[float, float, float]], noise: float = 0.0, seed: int = 1, tail: float = 120.0) -> list[Reading]:
    """The readings Home Assistant would record, from a zero before the first use to the zero after the last."""
    rng = random.Random(seed)
    end = max(b for _, b, _ in uses) + tail
    m = 0.0
    shown: list[float] = []
    for s in range(int(end) + 1):
        f = true_flow(uses, s)
        if f > m:
            m = min(f, m + RISE)
        elif f < m:
            if m - f > FAST_GAP + 1e-6:
                m = max(f + FAST_GAP, m - (m - f) * 0.4)
            else:
                m = max(f, m - SETTLE)
        v = m + (rng.gauss(0, noise) if noise and f > 0 and abs(m - f) < 0.5 else 0.0)
        shown.append(0.0 if v < 0.005 else round(v, 2))
    out = [Reading(T0 - 30, 0.0)]
    last = 0.0
    for r in range(REPORT, len(shown) + REPORT, REPORT):
        for k in range(PER_REPORT):
            s = min(r - REPORT + (k + 1) * REPORT // PER_REPORT, len(shown) - 1)
            v = shown[s]
            if v != last:
                out.append(Reading(T0 + r + k * 0.001, v))
                last = v
    if last != 0.0:
        out.append(Reading(T0 + len(shown) + REPORT, 0.0))
    return out
