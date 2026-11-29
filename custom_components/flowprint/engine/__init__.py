"""Flowprint's engine: plain Python, no Home Assistant. Readings in; uses, fixtures and leaks out."""

from .samples import Reading
from .splitter import Run, Splitter, Use, split

GPM = 3.785411784  # liters per US gallon (so L/min per gal/min)

__all__ = ["GPM", "Reading", "Run", "Splitter", "Use", "split"]
