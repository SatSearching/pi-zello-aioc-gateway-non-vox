import logging
import os
import queue
import threading
import time
from collections import deque

from .audio import (AudioIO, apply_gain, hf_level_db, level_pct, to_zello_rate)
from .ptt import Ptt
from .zello import ZelloClient

log = logging.getLogger("zellogw.engine")

COOLDOWN = 3.0        # seconds after a timeout / emergency stop
ATTACK_FRAMES = 1     # consecutive loud 20 ms frames needed to open the squelch
PREROLL_FRAMES = 1
NON_VOX_HYST_DB = 3.5      # hold-open threshold sits this far below the trigger
NON_VOX_METER_MIN = -90.0  # meter scale for HF level: -90..-20 dBFS -> 0..100 %
NON_VOX_METER_MAX = -20.0
CALIBRATE_SECONDS = 3.0
CALIBRATE_MARGIN_DB = 6.0
STALL_SECONDS = 2.0   # end playback if Zello audio stops arriving


class Engine:
    """Ties together Zello, the AIOC audio device and the PTT line.

    Terminology: "RX" = audio received from the radio and sent to Zello,
    "TX" = audio from Zello played to the radio while the AIOC PTT is keyed.
    """

    def __init__(self, cfg):
        self.cfg = cfg
        self.lock = threading.RLock()
        self.running = True
        self.ptt = Ptt(cfg)
        self.zello = ZelloClient(cfg, self)
        self.play_q = queue.Queue()

        self._logs = deque(maxlen=300)
        self._log_id = 0
        self._zello = {"status": "disconnected", "detail": ""}
        self._zello_since = None

        self.tx_active = False
        self.tx_kind = None          # "zello" | "manual"
        self.tx_start = 0.0
        self.rx_active = False
        self.rx_start = 0.0
        self.rx_abort = False
        self.level = 0.0
        self.hf_db = -90.0
        self._calibrating_until = 0.0
        self._cal_samples = []
        self.speaker = ""
        self._speaker_sid = None
        self.cur_sid = None
        self.abort_gen = 0
        self.lockout_until = 0.0
        self.tx_blocked_until = 0.0
        self.rx_blocked_until = 0.0
        self.audio_in_ok = None
        self._tx_using_audio = False
        self._last_capture = time.monotonic()

        self.audio_out_ok = None
        self._offline_logged = 0.0
        self._threads = []

    # ---------------- lifecycle ----------------
    def start(self):
        self.zello.start()
        for fn in (self._capture_loop, self._playback_loop, self._watchdog_loop):
            t = threading.Thread(target=fn, name=fn.__name__, daemon=True)
            t.start()
            self._threads.append(t)
        self.log("info", "Gateway started")

    def stop(self):
        self.running = False
        self.zello.stop()
        self.ptt.release()
        for t in self._threads:
            t.join(timeout=2)
        self.ptt.release()
        self.cfg.flush()

    # ---------------- logging / status ----------------
    def log(self, kind, msg):
        with self.lock:
            self._log_id += 1
            self._logs.append({"id": self._log_id, "t": time.time(), "kind": kind, "msg": msg})
        log.info("[%s] %s", kind, msg)

    def set_zello(self, status, detail):
        with self.lock:
            if status == "connected":
                if self._zello_since is None:
                    self._zello_since = time.monotonic()
            else:
                self._zello_since = None
            self._zello = {"status": status, "detail": detail}

    def status(self, since=0):
        now = time.monotonic()
        with self.lock:
            return {
                "zello": dict(self._zello),
                "tx_active": self.tx_active,
                "zello_uptime": int(now - self._zello_since) if self._zello_since is not None else 0,
                "tx_kind": self.tx_kind,
                "tx_elapsed": round(now - self.tx_start, 1) if self.tx_active else 0,
                "rx_active": self.rx_active,
                "rx_elapsed": round(now - self.rx_start, 1) if self.rx_active else 0,
                "speaker": self.speaker,
                "level": round(self.level, 1),
                "hf_db": round(self.hf_db, 1),
                "calibrating": now < self._calibrating_until,
                "vox_muted": self._rx_locked(now),
                "audio_in_ok": self.audio_in_ok,
                "audio_out_ok": self.audio_out_ok,
                "cfg": self.cfg.tunables(),
                "log": [e for e in self._logs if e["id"] > since],
                "log_id": self._log_id,
            }

    def start_calibration(self):
        now = time.monotonic()
        with self.lock:
            if self.rx_active or self._rx_locked(now):
                return False, "Radio busy - calibrate while the squelch is closed and idle"
            if self.audio_in_ok is not True:
                return False, "AIOC audio input not available"
            self._cal_samples = []
            self._calibrating_until = now + CALIBRATE_SECONDS
        self.log("info", f"Calibrating Non-VOX threshold - sampling {CALIBRATE_SECONDS:.0f}s of idle audio")
        return True, ""

    def _finish_calibration(self):
        samples = sorted(self._cal_samples)
        self._cal_samples = []
        self._calibrating_until = 0.0
        if not samples:
            return
        floor = samples[int(len(samples) * 0.95)]
        thr = floor + CALIBRATE_MARGIN_DB
        applied = self.cfg.update({"non_vox_threshold_db": thr})
        thr = applied.get("non_vox_threshold_db", thr)
        self.log("info", f"Calibration done: idle HF floor {floor:.1f} dB -> Non-VOX threshold {thr:.1f} dB")

    # ---------------- TX claim helpers ----------------
    def _rx_locked(self, now):
        return self.tx_active or now < self.lockout_until or now < self.rx_blocked_until

    def _claim_tx(self, kind):
        now = time.monotonic()
        with self.lock:
            if self.tx_active or self.rx_active or now < self.tx_blocked_until:
                return False
            self.tx_active, self.tx_kind, self.tx_start = True, kind, now
            return True

    def _release_tx(self):
        with self.lock:
            if not self.tx_active:
                return
            self.tx_active, self.tx_kind = False, None
            self.lockout_until = time.monotonic() + self.cfg.get("tx_tail_ms") / 1000.0

    def _timeout_alert(self, what):
        self.log("timeout", f"TIME-OUT: {what} exceeded {self.cfg.get('max_tx_seconds')}s - "
                            f"stopped, {COOLDOWN:.0f}s cooldown")

    # ---------------- Zello callbacks ----------------
    def on_zello_stream_start(self, sid, user):
        self.speaker, self._speaker_sid = user, sid
        if self._claim_tx("zello"):
            self.cur_sid = sid
            self.log("tx", f"Zello audio from {user} - keying radio")
            self.play_q.put(("start", sid, user))
        else:
            self.log("info", f"Ignored Zello audio from {user} (busy or cooling down)")

    def on_zello_stream_stop(self, sid):
        if sid == self._speaker_sid:
            self.speaker, self._speaker_sid = "", None
        if sid == self.cur_sid:
            self.play_q.put(("stop", sid))

    def wants_audio(self, sid):
        return sid == self.cur_sid

    def on_zello_audio(self, sid, pcm48):
        if sid == self.cur_sid:
            self.play_q.put(("pcm", sid, apply_gain(pcm48, self.cfg.get("tx_gain")).tobytes()))

    def on_zello_disconnected(self):
        self.speaker, self._speaker_sid = "", None
        if self.rx_active:
            self.log("error", "Active radio -> Zello stream aborted (Zello disconnected)")
        self.rx_abort = self.rx_active
        if self.cur_sid is not None:
            self.log("error", "Active Zello -> radio playback aborted (Zello disconnected)")
            self.play_q.put(("stop", self.cur_sid))

    def on_stream_error(self, msg):
        self.log("error", f"Zello refused stream start: {msg}")
        self.rx_abort = True

    # ---------------- manual controls ----------------
    def manual_ptt(self, on):
        if on:
            if not self._claim_tx("manual"):
                return False, "Radio busy or cooling down"
            try:
                self.ptt.key()
            except Exception as e:
                self._release_tx()
                self.log("error", f"Test PTT failed: {e}")
                return False, str(e)
            self.log("tx", "Manual test PTT ON")
        else:
            with self.lock:
                manual = self.tx_kind == "manual"
            if manual:
                self.ptt.release()
                self._release_tx()
                self.log("tx", "Manual test PTT OFF")
        return True, ""

    def emergency_stop(self):
        now = time.monotonic()
        self.abort_gen += 1
        self.cur_sid = None
        self.ptt.release()
        with self.lock:
            self.tx_blocked_until = self.rx_blocked_until = now + COOLDOWN
            was_manual = self.tx_kind == "manual"
        if was_manual:
            self._release_tx()
        self.rx_abort = self.rx_active
        try:
            while True:
                self.play_q.get_nowait()
        except queue.Empty:
            pass
        self.log("timeout", "EMERGENCY STOP - PTT released, all streams stopped")

    # ---------------- watchdog ----------------
    def _watchdog_loop(self):
        while self.running:
            time.sleep(0.1)
            now = time.monotonic()
            with self.lock:
                manual_over = (self.tx_kind == "manual"
                               and now - self.tx_start > self.cfg.get("max_tx_seconds"))
                stuck = self.ptt.keyed and not self.tx_active
            if manual_over:
                self.ptt.release()
                self._release_tx()
                self.tx_blocked_until = now + COOLDOWN
                self._timeout_alert("manual test PTT")
            elif stuck:
                self.ptt.release()
                self.log("error", "PTT was keyed without an active transmission - released")
            if self.audio_in_ok and not self._tx_using_audio and (now - self._last_capture > 8.0):
                self.ptt.release()
                self.log("error", "AIOC audio capture stalled - restarting gateway")
                os._exit(1)


    # ---------------- Zello -> radio ----------------
    def _playback_loop(self):
        audio = AudioIO(self.cfg)
        while self.running:
            try:
                item = self.play_q.get(timeout=0.2)
            except queue.Empty:
                continue
            if item[0] == "start" and item[1] == self.cur_sid:
                self._play_session(audio, item[1], item[2])

    def _play_session(self, audio, sid, user):
        gen = self.abort_gen
        port = None
        t0 = time.monotonic()
        timed_out = False
        self._tx_using_audio = True
        time.sleep(0.04)
        try:
            try:
                self.ptt.key()
            except Exception as e:
                self.log("error", f"Cannot key PTT on {self.cfg.get('serial_port')}: {e}")
                self.cur_sid = None
                return
            try:
                port = audio.open(True)
                self.audio_out_ok = True
            except Exception as e:
                self.audio_out_ok = False
                self.log("error", f"Cannot open AIOC audio output: {e}")
                self.cur_sid = None
                return

            lead_end = t0 + self.cfg.get("ptt_lead_ms") / 1000.0
            last = time.monotonic()
            while self.running and gen == self.abort_gen:
                now = time.monotonic()
                if now - t0 > self.cfg.get("max_tx_seconds"):
                    timed_out = True
                    break
                try:
                    item = self.play_q.get(timeout=0.05)
                except queue.Empty:
                    if now - last > STALL_SECONDS:
                        break
                    continue
                if item[1] != sid:
                    continue
                if item[0] == "stop":
                    break
                if item[0] == "pcm":
                    wait = lead_end - time.monotonic()
                    if wait > 0:
                        time.sleep(wait)
                    port.write(item[2])
                    last = time.monotonic()
        except Exception as e:
            self.log("error", f"Playback error: {e}")
            audio.reset()
        finally:
            try:
                if port:
                    port.close()
            finally:
                self.ptt.release()      # PTT can never stick on
                self._release_tx()
                self._tx_using_audio = False
            if self.cur_sid == sid:
                self.cur_sid = None
            if timed_out:
                self.tx_blocked_until = time.monotonic() + COOLDOWN
                self._timeout_alert(f"Zello audio from {user}")
            else:
                self.log("tx", f"Radio unkeyed after {time.monotonic() - t0:.1f}s")

    # ---------------- radio -> Zello ----------------
    def _stop_rx(self, reason=None):
        self.zello.end_stream()
        with self.lock:
            dur = time.monotonic() - self.rx_start
            self.rx_active = False
            self.rx_abort = False
        if reason == "timeout":
            self.rx_blocked_until = time.monotonic() + COOLDOWN
            self._timeout_alert("radio transmission to Zello")
        else:
            self.log("rx", f"Radio audio sent to Zello ({dur:.1f}s)")

    def _capture_loop(self):
        audio = AudioIO(self.cfg)
        port = None
        preroll = deque(maxlen=PREROLL_FRAMES)
        above = 0
        last_above = 0.0
        while self.running:
            if self._tx_using_audio:
                if port is not None:
                    port.close()
                    port = None
                self._last_capture = time.monotonic()
                time.sleep(0.02)
                continue
                
            if port is None:
                try:
                    port = audio.open(False)
                    if self.audio_in_ok is not True:
                        self.log("info", "AIOC audio input opened")
                    self.audio_in_ok = True
                except Exception as e:
                    if self.audio_in_ok is not False:
                        self.log("error", f"Cannot open AIOC audio input: {e}")
                    self.audio_in_ok = False
                    audio.reset()
                    time.sleep(3)
                    continue
            try:
                pcm = port.read()
                self._last_capture = time.monotonic()
            except Exception as e:
                self.log("error", f"AIOC audio input lost: {e}")
                self.audio_in_ok = False
                port.close()
                port = None
                audio.reset()
                if self.rx_active:
                    self._stop_rx()
                continue

            now = time.monotonic()
            non_vox = self.cfg.get("non_vox_enabled")
            hf = hf_level_db(pcm)    # measured pre-RX-gain, like the VOX level
            self.hf_db = hf
            if non_vox:
                lvl = max(0.0, min(100.0, (hf - NON_VOX_METER_MIN)
                                   / (NON_VOX_METER_MAX - NON_VOX_METER_MIN) * 100.0))
                thr = self.cfg.get("non_vox_threshold_db")
                hold_thr = thr - NON_VOX_HYST_DB
                hang = self.cfg.get("non_vox_hang_ms") / 1000.0
                unit = " dB"
            else:
                lvl = level_pct(pcm)
                thr = hold_thr = self.cfg.get("vox_threshold")
                hang = self.cfg.get("hang_time")
                unit = "%"
            self.level = lvl
            lvl_cmp = hf if non_vox else lvl

            if self._calibrating_until:
                if self.rx_active or self._rx_locked(now):
                    self._calibrating_until = 0.0
                    self._cal_samples = []
                    self.log("error", "Calibration aborted - radio became busy")
                elif now >= self._calibrating_until:
                    self._finish_calibration()
                else:
                    self._cal_samples.append(hf)
                    continue
            frame16 = to_zello_rate(apply_gain(pcm, self.cfg.get("rx_gain")))

            if self.rx_active:
                if self.rx_abort:
                    self._stop_rx()
                    continue
                if self.tx_active:
                    self._stop_rx()
                    continue
                if now - self.rx_start > self.cfg.get("max_tx_seconds"):
                    self._stop_rx("timeout")
                    continue
                self.zello.send_pcm(frame16)
                if lvl_cmp >= hold_thr:
                    last_above = now
                elif now - last_above > hang:
                    self._stop_rx()
                continue

            # idle: watch for squelch break, muted while keyed / in tail / cooling down
            if self._rx_locked(now):
                above = 0
                preroll.clear()
                continue
            preroll.append(frame16)
            above = above + 1 if lvl_cmp >= thr else 0
            if above >= ATTACK_FRAMES:
                if not self.zello.connected:
                    if now - self._offline_logged > 10:
                        self._offline_logged = now
                        self.log("squelch", "Squelch opened but Zello is offline - audio dropped")
                    above = 0
                    continue
                with self.lock:
                    if self.tx_active:
                        continue
                    self.rx_active, self.rx_abort = True, False
                    self.rx_start = last_above = now
                self.log("squelch", f"Squelch opened ({'Non-VOX HF' if non_vox else 'level'} "
                                    f"{lvl_cmp:.0f}{unit} >= {thr:.0f}{unit})")
                self.zello.begin_stream()
                for f in preroll:
                    self.zello.send_pcm(f)
                preroll.clear()
                above = 0
