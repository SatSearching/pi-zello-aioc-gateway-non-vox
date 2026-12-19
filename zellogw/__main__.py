import argparse
import logging
import os
import signal
import sys
import threading

from .config import Config
from .engine import Engine
from .web import create_app


def main():
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    ap = argparse.ArgumentParser(description="Zello <-> AIOC gateway")
    ap.add_argument("-c", "--config", default=os.path.join(root, "config.json"))
    args = ap.parse_args()

    logging.basicConfig(level=logging.INFO,
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    os.chdir(os.path.dirname(os.path.abspath(args.config)))  # relative private.pem path
    cfg = Config(os.path.abspath(args.config))
    engine = Engine(cfg)

    def shutdown(*_):
        engine.stop()
        os._exit(0)

    signal.signal(signal.SIGTERM, shutdown)
    signal.signal(signal.SIGINT, shutdown)

    engine.start()
    app = create_app(engine, cfg)
    server = threading.Thread(
        target=lambda: app.run(host=cfg.get("web_host"), port=cfg.get("web_port"),
                               threaded=True, use_reloader=False),
        daemon=True)
    server.start()
    signal.pause() if hasattr(signal, "pause") else server.join()


if __name__ == "__main__":
    sys.exit(main())
