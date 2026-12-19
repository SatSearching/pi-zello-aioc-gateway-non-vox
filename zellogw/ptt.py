import logging
import threading

try:
    import serial
except ImportError:  # pragma: no cover
    serial = None

log = logging.getLogger("zellogw.ptt")


class Ptt:
    """Keys the AIOC by asserting DTR (RTS stays low) on its CDC serial port."""

    def __init__(self, cfg):
        self.cfg = cfg
        self._lock = threading.Lock()
        self._ser = None

    @property
    def keyed(self):
        return self._ser is not None

    def key(self):
        if serial is None:
            raise RuntimeError("pyserial is not installed")
        with self._lock:
            if self._ser is not None:
                return
            ser = serial.Serial()
            ser.port = self.cfg.get("serial_port")
            ser.dtr = False
            ser.rts = False
            ser.open()
            try:
                ser.rts = False
                ser.dtr = True
            except Exception:
                ser.close()
                raise
            self._ser = ser

    def release(self):
        with self._lock:
            ser, self._ser = self._ser, None
            if ser is None:
                return
            try:
                ser.dtr = False
                ser.rts = False
            except Exception as e:
                log.error("Error dropping DTR: %s", e)
            finally:
                try:
                    ser.close()
                except Exception:
                    pass
