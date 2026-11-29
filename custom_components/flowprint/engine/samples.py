"""Readings as a sensor reports them, made into one sample a second.

A flow meter's reports are uneven. The Droplet sends one about every 4 seconds, often carrying several samples that Home
Assistant stamps within milliseconds of each other, and Home Assistant records a state only when it changes, so a
steady flow can go many seconds without a report. Here a report's samples are spread evenly over the time since the
report before it, and each value holds until the next.
"""

from __future__ import annotations

from collections.abc import Iterable, Iterator
from dataclasses import dataclass

# Samples closer than this belong to one report.
SAME_REPORT_S = 0.5
# A report's samples never spread over more than this (a report covers about 4 seconds).
REPORT_SPAN_S = 4.0
# No report for this long while water flows: the sensor was lost, and the run ends there.
LOST_S = 600.0


@dataclass(frozen=True, slots=True)
class Reading:
    """One state the sensor reported: when (epoch seconds) and the flow (L/min). None is unavailable."""

    t: float
    flow: float | None


def spread(readings: Iterable[Reading]) -> Iterator[Reading]:
    """Each reading at its own time: a report's samples spread over the time since the report before it."""
    batch: list[Reading] = []
    last_t: float | None = None
    for r in readings:
        if batch and r.t - batch[0].t < SAME_REPORT_S:
            batch.append(r)
            continue
        if batch:
            yield from _spread_one(batch, last_t)
            last_t = batch[0].t
        batch = [r]
    if batch:
        yield from _spread_one(batch, last_t)


def _spread_one(batch: list[Reading], last_t: float | None) -> Iterator[Reading]:
    t = batch[0].t
    if len(batch) == 1:
        yield batch[0]
        return
    span = REPORT_SPAN_S if last_t is None else min(REPORT_SPAN_S, max(t - last_t, 0.0))
    step = span / len(batch)
    for i, r in enumerate(batch):
        yield Reading(t - span + step * (i + 1), r.flow)


def per_second(readings: list[Reading], start: float, end: float) -> list[float]:
    """The flow each whole second from start to end (end excluded), each reading held until the next."""
    n = max(round(end - start), 0)
    out = [0.0] * n
    j, cur = 0, 0.0
    for i in range(n):
        t = start + i
        while j < len(readings) and readings[j].t <= t + 1e-6:
            cur = readings[j].flow or 0.0
            j += 1
        out[i] = cur
    return out
