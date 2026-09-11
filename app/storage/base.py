"""Declarative base shared by every dylen-pt ORM model.

Kept separate from the engine/bootstrap helpers in ``app/db.py`` so migrations
and models can import metadata without pulling in async engine setup.
"""

from __future__ import annotations

from sqlalchemy.orm import DeclarativeBase


class Base(DeclarativeBase):
    """Declarative base for all application ORM models."""
