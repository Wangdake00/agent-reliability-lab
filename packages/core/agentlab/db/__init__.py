"""Persistence layer: SQLAlchemy ORM models shared by API and worker."""

from agentlab.db.models import Base  # noqa: F401

__all__ = ["Base"]
