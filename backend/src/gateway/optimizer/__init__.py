"""Moves traffic to a cheaper model, but only where it is shown to be good enough."""

from .engine import Assignment, Optimizer

__all__ = ["Assignment", "Optimizer"]
