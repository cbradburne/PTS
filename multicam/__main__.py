"""
PTS multicam tracker — WATCH ONLY: it finds people, it moves nothing.

From the repository folder:

    python3 multicam --demo              try the page with demo pictures
    python3 multicam --device 0          the multiview from capture device 0
    python3 multicam --file mv.mov       a recording of the multiview, looped
    python3 multicam --list-devices      which capture devices answer

then open the address it prints, in any browser on the network.

Settings made on the page are kept in ~/Documents/PTS/multicam.json.
"""
from __future__ import annotations

import argparse
import logging
import socket
import sys
from pathlib import Path

_HERE = Path(__file__).resolve().parent
_REPO = _HERE.parent
# `python3 multicam` puts this folder first on the import path, where its
# modules (layout, source, server…) would shadow any library's of that name.
sys.path[:] = [p for p in sys.path if Path(p or ".").resolve() != _HERE]
for _p in (str(_REPO), str(_REPO / "pc_app")):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from multicam.engine import Engine                       # noqa: E402
from multicam.layout import Config, default_config_path   # noqa: E402
from multicam import source as sources                     # noqa: E402
from multicam.server import serve                          # noqa: E402

log = logging.getLogger("multicam")

DEFAULT_PORT = 8770


def pick_device(arg: str) -> str | None:
    """'auto': a Mac's graphics chip if there is one, else ultralytics'
    own choice (an NVIDIA card, else the processor)."""
    if arg != "auto":
        return None if arg in ("", "default") else arg
    try:
        import torch
        if torch.backends.mps.is_available():
            return "mps"
    except Exception:
        pass
    return None


def addresses(port: int) -> list[str]:
    """Where other machines can open the page."""
    out = []
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("192.0.2.1", 9))          # a documentation address: nothing is sent
        out.append(f"http://{s.getsockname()[0]}:{port}")
        s.close()
    except OSError:
        pass
    name = socket.gethostname()
    if name:
        out.append(f"http://{name if '.' in name else name + '.local'}:{port}")
    return out


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="multicam",
                                 description="PTS multicam tracker — watch only")
    src = ap.add_mutually_exclusive_group()
    src.add_argument("--device", type=int, help="capture device index (see --list-devices)")
    src.add_argument("--file", help="a recording of the multiview, played round and round")
    src.add_argument("--demo", action="store_true", help="demo pictures, no capture device")
    src.add_argument("--list-devices", action="store_true", help="list capture devices and stop")
    ap.add_argument("--port", type=int, default=DEFAULT_PORT)
    ap.add_argument("--host", default="0.0.0.0",
                    help="address to listen on (127.0.0.1: this machine only)")
    ap.add_argument("--config", type=Path,
                    help="settings file (default ~/Documents/PTS/multicam.json; "
                         "multicam-demo.json for the demo)")
    ap.add_argument("--compute", default="auto",
                    help="where the network runs: auto, mps, cpu, cuda:0 (default auto)")
    args = ap.parse_args(argv)

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s",
                        datefmt="%H:%M:%S")

    if args.list_devices:
        from cv.capture import CaptureSource
        found = CaptureSource.list_devices(max_test=8)
        print("Capture devices that opened:", ", ".join(map(str, found)) or "none")
        return 0

    demo = args.device is None and not args.file
    if args.config is None:
        args.config = default_config_path(demo)
    cfg = Config.load(args.config)
    log.info("Settings: %s", args.config)
    if args.device is not None:
        source = sources.DeviceSource(args.device)
    elif args.file:
        source = sources.FileSource(args.file)
    else:
        if not args.demo:
            log.info("No --device or --file given: showing the demo pictures")
        source = sources.DemoSource()

    from cv.tracker import PersonDetector
    device = pick_device(args.compute)
    log.info("Loading the person detector (%s)…", device or "ultralytics' default device")
    detector = PersonDetector(imgsz=480, device=device)
    if not detector.available:
        log.error("The person detector did not load — see the lines above.  The page "
                  "will show the picture but find nobody.")

    engine = Engine(cfg, source, detector, cfg_path=args.config)
    try:
        srv = serve(engine, args.host, args.port)
    except OSError as exc:
        log.error("Can't listen on port %d (%s).  Is the tracker already running?  "
                  "Or choose another with --port.", args.port, exc)
        return 1
    source.start()
    engine.start()
    log.info("WATCH ONLY — no mount is moved.  Open the page at:")
    for a in [f"http://localhost:{args.port}"] + (addresses(args.port)
                                                   if args.host != "127.0.0.1" else []):
        log.info("    %s", a)
    try:
        srv.serve_forever(poll_interval=0.5)
    except KeyboardInterrupt:
        pass
    finally:
        log.info("Stopping")
        srv.server_close()
        engine.stop()
        source.stop()
    return 0


if __name__ == "__main__":
    sys.exit(main())
