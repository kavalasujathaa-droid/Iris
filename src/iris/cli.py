"""IRIS command-line interface."""

from __future__ import annotations

import argparse
import json
import sys

from . import __app_name__, __full_name__, __maintainer__, __version__
from .app import launch_desktop_app
from .server import IrisRuntime


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="iris",
        description=f"{__app_name__} — {__full_name__} (Windows AI Desktop Assistant)",
    )
    sub = parser.add_subparsers(dest="command")

    p_run = sub.add_parser("run", help="Launch IRIS desktop assistant (default)")
    p_run.add_argument("--port", type=int, default=None, help="Preferred loopback port")

    p_serve = sub.add_parser("serve", help="Run IRIS local backend server without desktop window")
    p_serve.add_argument("--port", type=int, default=8787, help="Loopback port (default: 8787)")

    sub.add_parser("doctor", help="Print IRIS diagnostics, capabilities, and security status")
    sub.add_parser("version", help="Print IRIS version and maintainer info")
    sub.add_parser("mcp", help="Launch upstream Freefall MCP server bridge")

    args = parser.parse_args(argv)
    cmd = args.command or "run"

    if cmd == "version":
        print(f"{__app_name__} v{__version__} — {__full_name__}")
        print(f"Maintainer: {__maintainer__}")
        return 0

    if cmd == "doctor":
        rt = IrisRuntime()
        try:
            snap = rt.diagnostics_snapshot()
            print(json.dumps(snap, indent=2))
        finally:
            rt.db.close()
        return 0

    if cmd == "mcp":
        from freefall.cli import main as ff_main

        ff_main(["mcp"])
        return 0

    if cmd == "serve":
        return launch_desktop_app(port=args.port, headless=True)

    return launch_desktop_app(port=getattr(args, "port", None), headless=False)


if __name__ == "__main__":
    raise SystemExit(main())
