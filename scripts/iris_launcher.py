"""PyInstaller entry launcher for IRIS.exe (uses absolute imports & safe stdio)."""

from __future__ import annotations

import os
import sys
import traceback
from pathlib import Path


def _ensure_stdio() -> None:
    if sys.stdout is None:
        sys.stdout = open(os.devnull, "w", encoding="utf-8")
    if sys.stderr is None:
        sys.stderr = open(os.devnull, "w", encoding="utf-8")


def _log_fatal(exc: BaseException) -> None:
    try:
        base = Path(os.environ.get("LOCALAPPDATA") or Path.home()) / "IRIS"
        base.mkdir(parents=True, exist_ok=True)
        with (base / "startup.log").open("a", encoding="utf-8") as fh:
            fh.write(f"\n--- Fatal startup error ---\n{''.join(traceback.format_exception(exc))}\n")
    except Exception:
        pass


if __name__ == "__main__":
    _ensure_stdio()
    try:
        from iris.cli import main

        raise SystemExit(main())
    except SystemExit:
        raise
    except Exception as exc:
        _log_fatal(exc)
        raise SystemExit(1)
