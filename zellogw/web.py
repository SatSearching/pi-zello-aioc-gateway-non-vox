import logging
import os
import socket

from flask import Flask, jsonify, request, send_from_directory

STATIC = os.path.join(os.path.dirname(__file__), "static")


def lan_ip():
    # UDP connect sends no packets; it only selects the outbound interface
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("10.255.255.255", 1))
            return s.getsockname()[0]
    except OSError:
        return None


def create_app(engine, cfg):
    app = Flask(__name__, static_folder=None)
    logging.getLogger("werkzeug").setLevel(logging.WARNING)

    @app.get("/")
    def index():
        resp = send_from_directory(STATIC, "index.html")
        resp.headers["Cache-Control"] = "no-store"
        return resp

    @app.get("/api/status")
    def status():
        since = request.args.get("since", 0, type=int)
        return jsonify(engine.status(since))

    @app.get("/api/ip")
    def ip():
        return jsonify({"ip": lan_ip(), "port": request.environ.get("SERVER_PORT")})

    @app.get("/api/config")
    def get_config():
        return jsonify(cfg.tunables())

    @app.post("/api/config")
    def set_config():
        applied = cfg.update(request.get_json(silent=True) or {})
        return jsonify(applied)

    @app.post("/api/ptt")
    def ptt():
        on = bool((request.get_json(silent=True) or {}).get("on"))
        ok, err = engine.manual_ptt(on)
        return jsonify({"ok": ok, "error": err}), (200 if ok else 409)

    @app.post("/api/calibrate")
    def calibrate():
        ok, err = engine.start_calibration()
        return jsonify({"ok": ok, "error": err}), (200 if ok else 409)

    @app.post("/api/estop")
    def estop():
        engine.emergency_stop()
        return jsonify({"ok": True})

    return app
