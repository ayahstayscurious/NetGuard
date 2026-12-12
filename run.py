#!/usr/bin/env python3
"""Start the NetGuard web app.

    python run.py                 simulator backend (works on Windows, macOS, Linux)
    sudo python run.py --backend real    real Linux-namespace network (Linux + root)

Then open http://127.0.0.1:8000
"""
import argparse
import threading
import webbrowser

import uvicorn

from netguard.web.server import create_app


def main():
    ap = argparse.ArgumentParser(description="NetGuard web app")
    ap.add_argument("--backend", choices=["sim", "real"], default="sim")
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8000)
    ap.add_argument("--no-browser", action="store_true")
    args = ap.parse_args()
    app = create_app(args.backend)
    if not args.no_browser:
        threading.Timer(1.2, lambda: webbrowser.open(f"http://{args.host}:{args.port}")).start()
    print(f"NetGuard ({args.backend} backend) on http://{args.host}:{args.port}")
    uvicorn.run(app, host=args.host, port=args.port, log_level="warning")


if __name__ == "__main__":
    main()
