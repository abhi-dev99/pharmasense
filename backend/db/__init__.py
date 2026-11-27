"""Database access: one small facade, two interchangeable drivers."""
from .adapter import DB, db  # noqa: F401
