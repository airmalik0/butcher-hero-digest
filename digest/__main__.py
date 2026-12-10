"""CLI: python -m digest run | demo | render | record"""

from __future__ import annotations

import argparse
import contextlib
import json
import logging
import os
import shutil
import sys
from datetime import UTC, datetime
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from .config import load_config
from .pipeline import resummarize, run
from .render import render_all


def _now(value: str | None) -> datetime | None:
    return datetime.fromisoformat(value).astimezone(UTC) if value else None


def serve(directory: Path, port: int) -> None:
    handler = partial(SimpleHTTPRequestHandler, directory=str(directory))
    server = ThreadingHTTPServer(("0.0.0.0", port), handler)
    print(f"Digest page: http://localhost:{port}/  (Ctrl+C to stop)", flush=True)
    with contextlib.suppress(KeyboardInterrupt):
        server.serve_forever()


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="digest", description="Butcher Hero third-party publications digest")
    p.add_argument("--config", default=os.environ.get("DIGEST_CONFIG", "config.toml"))
    sub = p.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run", help="collect live data, summarize, build the issue and the site")
    r.add_argument("--only", nargs="*", help="run only these sources")
    r.add_argument("--now", help="pretend the run happens at this ISO time")
    rec = sub.add_parser("record", help="like run, and save every source/AI answer to fixtures/ for the demo")
    rec.add_argument("--only", nargs="*")
    d = sub.add_parser("demo", help="replay saved source answers into a fresh database and serve the page")
    d.add_argument("--port", type=int, default=int(os.environ.get("PORT", 8000)))
    d.add_argument("--no-serve", action="store_true")
    d.add_argument("--dir", default=os.environ.get("DEMO_DIR", "demo"))
    sm = sub.add_parser("summarize", help="only the AI step: summarize cards left pending by an earlier run")
    sm.add_argument("--record", action="store_true", help="save AI answers to fixtures/ for the demo")
    sm.add_argument("--now", help="ISO time of the issue to rebuild (default: now)")
    sub.add_parser("render", help="rebuild the site from data/issues")
    s = sub.add_parser("serve", help="serve the site directory")
    s.add_argument("--port", type=int, default=8000)
    args = p.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")

    if args.cmd == "run":
        cfg = load_config(args.config, fetch_mode="live")
        print(json.dumps(run(cfg, now=_now(args.now), only=args.only), ensure_ascii=False, indent=1))
    elif args.cmd == "record":
        cfg = load_config(args.config, fetch_mode="record")
        started = datetime.now(UTC)  # the demo replays the run "as of" this moment, so time windows match exactly
        result = run(cfg, now=started, only=args.only)
        manifest = cfg.fixtures_dir / "manifest.json"
        manifest.write_text(
            json.dumps(
                {"recorded_at": started.isoformat(timespec="seconds"), "run": result},
                ensure_ascii=False,
                indent=1,
            ),
            "utf-8",
        )
        print(json.dumps(result, ensure_ascii=False, indent=1))
    elif args.cmd == "demo":
        demo = Path(args.dir)
        if demo.exists():
            shutil.rmtree(demo)
        cfg = load_config(args.config, fetch_mode="replay", data_dir=demo / "data", site_dir=demo / "site")
        manifest = json.loads((cfg.fixtures_dir / "manifest.json").read_text("utf-8"))
        result = run(cfg, now=_now(manifest["recorded_at"]))
        print(json.dumps({k: result[k] for k in ("new_items", "new_cards", "issue")}, ensure_ascii=False))
        if not args.no_serve:
            serve(cfg.site_dir, args.port)
    elif args.cmd == "summarize":
        cfg = load_config(args.config, fetch_mode="record" if args.record else "live")
        print(json.dumps(resummarize(cfg, now=_now(args.now)), ensure_ascii=False, indent=1))
    elif args.cmd == "render":
        cfg = load_config(args.config)
        print(render_all(cfg))
    elif args.cmd == "serve":
        cfg = load_config(args.config)
        serve(cfg.site_dir, args.port)
    return 0


if __name__ == "__main__":
    sys.exit(main())
