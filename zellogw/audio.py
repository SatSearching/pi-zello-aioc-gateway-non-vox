import logging
import math
import time

import numpy as np

try:
    import pyaudio
except ImportError:  # pragma: no cover
    pyaudio = None

log = logging.getLogger("zellogw.audio")

RATE = 48000          # AIOC native rate
FRAME = 960           # 20 ms at 48 kHz
ZELLO_RATE = 16000    # Opus rate sent to Zello
ZELLO_FRAME = 320     # 20 ms at 16 kHz


def level_pct(pcm):
    """Map frame RMS from -60 dBFS..0 dBFS onto 0..100."""
    if pcm.size == 0:
        return 0.0
    rms = math.sqrt(float(np.mean(pcm.astype(np.float64) ** 2)))
    db = 20 * math.log10(max(rms, 1.0) / 32768.0)
    return max(0.0, min(100.0, (db + 60.0) / 60.0 * 100.0))


HF_CUTOFF_HZ = 100.0
HF_FLOOR_DB = -90.0
_HANN = {}


def hf_level_db(pcm):
    """RMS level (dBFS) of the audio above ~3.5 kHz, i.e. FM discriminator hiss.

    A closed UV-5R squelch mutes the amp (digital silence); an open one passes
    broadband hiss even between words, so this tracks carrier, not voice.
    """
    n = pcm.size
    if n == 0:
        return HF_FLOOR_DB
    w = _HANN.get(n)
    if w is None:
        w = _HANN[n] = np.hanning(n)
    spec = np.abs(np.fft.rfft(pcm.astype(np.float64) * w)) ** 2
    k0 = int(HF_CUTOFF_HZ * n / RATE)
    ms = 2.0 * float(spec[k0:].sum()) / (n * float(np.sum(w * w)))
    rms = math.sqrt(ms)
    return max(HF_FLOOR_DB, 20 * math.log10(max(rms, 1.0) / 32768.0))


def apply_gain(pcm, gain):
    if gain == 1.0:
        return pcm
    return np.clip(pcm.astype(np.float32) * gain, -32768, 32767).astype(np.int16)


def to_zello_rate(pcm48):
    n = (pcm48.size // 3) * 3
    return pcm48[:n].reshape(-1, 3).astype(np.int32).mean(axis=1).astype(np.int16)


def resample(pcm, src, dst):
    if src == dst or pcm.size == 0:
        return pcm
    n = int(round(pcm.size * dst / src))
    x = np.linspace(0, pcm.size - 1, n)
    return np.interp(x, np.arange(pcm.size), pcm).astype(np.int16)


class Port:
    """Blocking mono 48 kHz stream; hides a stereo device behind mono I/O."""

    def __init__(self, stream, channels):
        self.stream = stream
        self.channels = channels

    def read(self):
        deadline = time.monotonic() + 1.5
        while self.stream.get_read_available() < FRAME:
            if time.monotonic() > deadline:
                raise TimeoutError("ALSA audio read timed out (no frames from AIOC)")
            time.sleep(0.005)
        data = self.stream.read(FRAME, exception_on_overflow=False)
        pcm = np.frombuffer(data, dtype=np.int16)
        return pcm.reshape(-1, self.channels).mean(axis=1).astype(np.int16) if self.channels > 1 else pcm


    def write(self, pcm_bytes):
        if self.channels > 1:
            mono = np.frombuffer(pcm_bytes, dtype=np.int16)
            pcm_bytes = np.repeat(mono, self.channels).tobytes()
        self.stream.write(pcm_bytes)

    def close(self):
        for op in (self.stream.stop_stream, self.stream.close):
            try:
                op()
            except Exception:
                pass


class AudioIO:
    """Finds the AIOC by name on every (re)open so card index changes are harmless.

    Use one instance per thread.
    """

    def __init__(self, cfg):
        self.cfg = cfg
        self._pa = None

    def reset(self):
        if self._pa is not None:
            try:
                self._pa.terminate()
            except Exception:
                pass
            self._pa = None

    def _get_pa(self):
        if pyaudio is None:
            raise RuntimeError("pyaudio is not installed")
        if self._pa is None:
            self._pa = pyaudio.PyAudio()
        return self._pa

    def find(self, output):
        pa = self._get_pa()
        hint = self.cfg.get("audio_device_name").lower()
        key = "maxOutputChannels" if output else "maxInputChannels"
        for i in range(pa.get_device_count()):
            info = pa.get_device_info_by_index(i)
            if info[key] > 0 and hint in info["name"].lower():
                return i, int(info[key])
        raise RuntimeError(f"No {'output' if output else 'input'} audio device matching '{hint}'")

    def open(self, output):
        """Open the device; rescans (re-initialising PortAudio) if the first attempt fails."""
        last = None
        for _ in range(2):
            try:
                pa = self._get_pa()
                idx, maxch = self.find(output)
                for ch in [c for c in (1, 2) if c <= maxch]:
                    try:
                        kwargs = dict(format=pyaudio.paInt16, channels=ch, rate=RATE,
                                      frames_per_buffer=FRAME)
                        if output:
                            kwargs.update(output=True, output_device_index=idx)
                        else:
                            kwargs.update(input=True, input_device_index=idx)
                        return Port(pa.open(**kwargs), ch)
                    except Exception as e:
                        last = e
            except Exception as e:
                last = e
            self.reset()
        raise RuntimeError(str(last))
