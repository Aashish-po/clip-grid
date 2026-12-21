"""Clip scoring: loudness normalization, boundary checks, signal fusion and ranking.

A leaf package: nothing here imports the rest of ``app``."""

from . import normalize
from .fusion import fuse
from .normalize import loud_zscore, self_contained
from .rank import Candidate, rank, weights

__all__ = [
    "Candidate",
    "fuse",
    "loud_zscore",
    "normalize",
    "rank",
    "self_contained",
    "weights",
]

__version__ = "1.0.0"
