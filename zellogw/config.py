import json
import logging
import os
import threading

log = logging.getLogger("zellogw.config")

DEFAULTS = {
    "zello_url": "wss://zello.io/ws",
    "issuer": "",
    "private_key_path": "private.pem",
    "username": "",
    "password": "",
    "channel": "",
    "audio_device_name": "AIOC",
    "serial_port": "/dev/ttyACM0",
    "web_host": "0.0.0.0",
    "web_port": 5000,
    "ptt_lead_ms": 150,
    # Live-tunable (exposed in the dashboard)
    "vox_threshold": 30.0,
    "hang_time": 1.0,
    "tx_tail_ms": 300,
    "max_tx_seconds": 180,
    "rx_gain": 1.0,
    "tx_gain": 1.0,
    "non_vox_enabled": False,
    "non_vox_threshold_db": -52.0,
    "non_vox_hang_ms": 250,
}

# key -> (min, max, type)
TUNABLE = {
    "vox_threshold": (0.0, 100.0, float),
    "hang_time": (0.1, 10.0, float),
    "tx_tail_ms": (0, 3000, int),
    "max_tx_seconds": (10, 300, int),
    "rx_gain": (0.0, 4.0, float),
    "tx_gain": (0.0, 4.0, float),
    "non_vox_enabled": (False, True, bool),
    "non_vox_threshold_db": (-90.0, -10.0, float),
    "non_vox_hang_ms": (50, 2000, int),
}

SAVE_DELAY = 0.5


def _coerce(key, value):
    lo, hi, typ = TUNABLE[key]
    if typ is bool:
        if isinstance(value, str):
            return value.strip().lower() in ("1", "true", "yes", "on")
        return bool(value)
    value = typ(float(value))
    return max(lo, min(hi, value))


class Config:
    def __init__(self, path):
        self.path = path
        self._lock = threading.Lock()
        self._data = dict(DEFAULTS)
        self._timer = None
        self._load()

    def _load(self):
        try:
            with open(self.path) as f:
                loaded = json.load(f)
        except FileNotFoundError:
            log.warning("%s not found - using defaults (copy config.example.json)", self.path)
            return
        self._data.update({k: v for k, v in loaded.items() if k in DEFAULTS})
        for key in TUNABLE:
            try:
                self._data[key] = _coerce(key, self._data[key])
            except (TypeError, ValueError):
                self._data[key] = DEFAULTS[key]

    def get(self, key):
        with self._lock:
            return self._data[key]

    def tunables(self):
        with self._lock:
            return {k: self._data[k] for k in TUNABLE}

    def update(self, changes):
        """Apply validated tunable changes immediately; persist shortly after."""
        applied = {}
        with self._lock:
            for key, value in changes.items():
                if key in TUNABLE:
                    try:
                        self._data[key] = applied[key] = _coerce(key, value)
                    except (TypeError, ValueError):
                        pass
        if applied:
            self._schedule_save()
        return applied

    def _schedule_save(self):
        with self._lock:
            if self._timer:
                self._timer.cancel()
            self._timer = threading.Timer(SAVE_DELAY, self._timed_save)
            self._timer.daemon = True
            self._timer.start()

    def _timed_save(self):
        with self._lock:
            self._timer = None
        self.save()

    def save(self):
        with self._lock:
            data = dict(self._data)
        tmp = self.path + ".tmp"
        try:
            fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, "w") as f:
                json.dump(data, f, indent=2)
                f.write("\n")
            os.replace(tmp, self.path)
        except OSError as e:
            log.error("Could not save config: %s", e)

    def flush(self):
        with self._lock:
            pending = self._timer is not None
            if self._timer:
                self._timer.cancel()
                self._timer = None
        if pending:
            self.save()
