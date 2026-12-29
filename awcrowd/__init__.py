"""awcrowd -- Aither World Crowd: one model for votes, answers, posts and ratings,
read from the stores that already hold them, asked questions with citations."""
from __future__ import annotations

__version__ = "0.1.0"

from .model import Response  # noqa: E402

__all__ = ["Response", "__version__"]
