"""``python -m inbox_core.zalo``: run the relay."""

from inbox_core.zalo.app import serve

__all__ = ["serve"]

if __name__ == "__main__":  # pragma: no cover - process entry point
    serve()
