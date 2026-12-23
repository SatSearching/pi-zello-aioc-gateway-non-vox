import asyncio
import base64
import json
import logging
import threading
import time

import jwt
import numpy as np

from .audio import ZELLO_FRAME, ZELLO_RATE, RATE, resample

try:
    import opuslib
except Exception:  # pragma: no cover - missing lib/package
    opuslib = None

try:
    from websockets.asyncio.client import connect
    from websockets.exceptions import ConnectionClosed
except ImportError:  # pragma: no cover
    connect = None
    ConnectionClosed = Exception

log = logging.getLogger("zellogw.zello")

VALID_OPUS_RATES = (8000, 12000, 16000, 24000, 48000)
# codec_header: sample rate (u16 LE), frames per packet, frame size in ms
OUT_CODEC_HEADER = base64.b64encode(
    ZELLO_RATE.to_bytes(2, "little") + bytes([1, 20])).decode()


class ZelloClient:
    def __init__(self, cfg, engine):
        self.cfg = cfg
        self.engine = engine
        self.loop = None
        self.q = None
        self.connected = False
        self._stop = False
        self._seq = 0
        self._pending = {}
        self._streams = {}      # incoming stream_id -> (decoder, rate)
        self._out_stream = None
        self._out_packet = 0
        self._encoder = None
        self._thread = threading.Thread(target=self._run, name="zello", daemon=True)

    # ---- thread-safe API used by the audio threads ----
    def start(self):
        self._thread.start()

    def stop(self):
        self._stop = True
        if self.loop:
            self.loop.call_soon_threadsafe(lambda: self.q and self.q.put_nowait(("quit",)))

    def _put(self, item):
        q, loop = self.q, self.loop
        if q is not None and loop is not None and self.connected:
            loop.call_soon_threadsafe(q.put_nowait, item)

    def begin_stream(self):
        self._put(("start",))

    def send_pcm(self, pcm16k):
        """Encode one 20 ms 16 kHz frame (numpy int16) and queue it."""
        if self._encoder is None:
            self._encoder = opuslib.Encoder(ZELLO_RATE, 1, opuslib.APPLICATION_VOIP)
        self._put(("frame", self._encoder.encode(pcm16k.tobytes(), ZELLO_FRAME)))

    def end_stream(self):
        self._put(("stop",))
        self._encoder = None

    # ---- asyncio side ----
    def _run(self):
        asyncio.run(self._main())

    def _next_seq(self):
        self._seq += 1
        return self._seq

    def _make_token(self):
        with open(self.cfg.get("private_key_path"), "r") as f:
            key = f.read()
        return jwt.encode({"iss": self.cfg.get("issuer"), "exp": int(time.time()) + 60},
                          key, algorithm="RS256")

    async def _main(self):
        self.loop = asyncio.get_running_loop()
        backoff = 2
        while not self._stop:
            started = time.monotonic()
            try:
                await self._session()
            except ConnectionClosed as e:
                code = getattr(e, "code", None)
                if code is None and getattr(e, "rcvd", None):
                    code = e.rcvd.code
                reason = getattr(e, "reason", "") or (e.rcvd.reason if getattr(e, "rcvd", None) else "")
                detail = f"code={code}" + (f" ({reason})" if reason else " (no close frame — network/ping timeout)")
                self.engine.set_zello("error", detail)
                self.engine.log("connection", f"Zello disconnected [{detail}]")
            except Exception as e:
                err_name = e.__class__.__name__
                err_msg = str(e)
                detail = f"{err_name}: {err_msg}" if err_msg else err_name
                self.engine.set_zello("error", detail)
                self.engine.log("connection", f"Zello connection failed ({detail})")
            if self.connected or time.monotonic() - started > 30:
                backoff = 2
            self.connected = False
            self.q = None
            self.engine.on_zello_disconnected()
            if self._stop:
                break
            self.engine.set_zello("disconnected", f"retrying in {backoff}s")
            self.engine.log("connection", f"Reconnecting to Zello in {backoff}s...")
            await asyncio.sleep(backoff)
            backoff = min(backoff * 2, 30)

    async def _request(self, ws, payload, timeout=10):
        seq = self._next_seq()
        payload["seq"] = seq
        fut = self.loop.create_future()
        self._pending[seq] = fut
        try:
            await ws.send(json.dumps(payload))
            return await asyncio.wait_for(fut, timeout)
        finally:
            self._pending.pop(seq, None)

    async def _session(self):
        if connect is None or opuslib is None:
            raise RuntimeError("websockets>=13 and opuslib (libopus0) are required")
        for k in ("issuer", "username", "password", "channel"):
            if not self.cfg.get(k):
                raise RuntimeError(f"'{k}' is not set in config.json")
        self.engine.set_zello("connecting", "")
        self.engine.log("connection", "Connecting to Zello...")
        async with connect(
            self.cfg.get("zello_url"),
            max_size=None,
            open_timeout=15,
            ping_interval=25,
            ping_timeout=30,
        ) as ws:
            self._streams.clear()
            self._out_stream = None
            recv = asyncio.create_task(self._recv(ws))
            sender = None
            try:
                logon = self._request(ws, {
                    "command": "logon",
                    "auth_token": self._make_token(),   # fresh JWT every connect
                    "username": self.cfg.get("username"),
                    "password": self.cfg.get("password"),
                    "channel": self.cfg.get("channel"),
                })
                resp = await self._wait_or_close(logon, recv)
                if not resp.get("success"):
                    raise RuntimeError(f"logon refused: {resp.get('error', resp)}")
                self.q = asyncio.Queue()
                self.connected = True
                self.engine.set_zello("connected", self.cfg.get("channel"))
                self.engine.log("connection", f"Connected to Zello channel '{self.cfg.get('channel')}'")
                sender = asyncio.create_task(self._sender(ws))
                done, _ = await asyncio.wait({recv, sender}, return_when=asyncio.FIRST_COMPLETED)
                for t in done:
                    t.result()
            finally:
                self.connected = False
                for t in (recv, sender):
                    if t:
                        t.cancel()
                for fut in self._pending.values():
                    fut.cancel()
                self._pending.clear()
            code = ws.close_code
            reason = ws.close_reason or "clean server close"
            self.engine.log("connection", f"Disconnected from Zello (code={code}: {reason})")


    async def _wait_or_close(self, coro, recv):
        task = asyncio.ensure_future(coro)
        done, _ = await asyncio.wait({task, recv}, return_when=asyncio.FIRST_COMPLETED)
        if task in done:
            return task.result()
        task.cancel()
        recv.result()
        raise RuntimeError("connection closed during logon")

    async def _recv(self, ws):
        async for message in ws:
            if isinstance(message, bytes):
                self._on_binary(message)
            else:
                try:
                    self._on_text(json.loads(message))
                except Exception:
                    log.exception("bad message")

    def _on_text(self, msg):
        seq = msg.get("seq")
        if seq in self._pending and not self._pending[seq].done():
            self._pending[seq].set_result(msg)
            return
        cmd = msg.get("command")
        if cmd == "on_channel_status":
            self.engine.set_zello("connected",
                                  f"{msg.get('channel', '')} {msg.get('status', '')} "
                                  f"({msg.get('users_online', '?')} online)".strip())
        elif cmd == "on_stream_start":
            sid = msg["stream_id"]
            rate = ZELLO_RATE
            try:
                hdr = base64.b64decode(msg.get("codec_header", ""))
                rate = int.from_bytes(hdr[:2], "little")
            except Exception:
                pass
            if rate not in VALID_OPUS_RATES:
                rate = ZELLO_RATE
            self._streams[sid] = (opuslib.Decoder(rate, 1), rate)
            self.engine.on_zello_stream_start(sid, msg.get("from", "unknown"))
        elif cmd == "on_stream_stop":
            sid = msg.get("stream_id")
            self._streams.pop(sid, None)
            self.engine.on_zello_stream_stop(sid)
        elif cmd == "on_error" or msg.get("error"):
            self.engine.log("error", f"Zello error: {msg.get('error', msg)}")

    def _on_binary(self, data):
        if len(data) < 10 or data[0] != 1:
            return
        sid = int.from_bytes(data[1:5], "big")
        entry = self._streams.get(sid)
        if entry is None or not self.engine.wants_audio(sid):
            return
        decoder, rate = entry
        try:
            pcm = np.frombuffer(decoder.decode(data[9:], int(rate * 0.12)), dtype=np.int16)
        except Exception as e:
            log.debug("opus decode error: %s", e)
            return
        self.engine.on_zello_audio(sid, resample(pcm, rate, RATE))

    async def _sender(self, ws):
        while True:
            item = await self.q.get()
            kind = item[0]
            if kind == "quit":
                await ws.close()
                return
            if kind == "start":
                resp = await self._request(ws, {
                    "command": "start_stream",
                    "channel": self.cfg.get("channel"),
                    "type": "audio",
                    "codec": "opus",
                    "codec_header": OUT_CODEC_HEADER,
                    "packet_duration": 20,
                }, timeout=5)
                if resp.get("success"):
                    self._out_stream = resp["stream_id"]
                    self._out_packet = 0
                else:
                    self._out_stream = None
                    self.engine.on_stream_error(str(resp.get("error", resp)))
            elif kind == "frame":
                if self._out_stream is not None:
                    pkt = (b"\x01" + self._out_stream.to_bytes(4, "big")
                           + self._out_packet.to_bytes(4, "big") + item[1])
                    self._out_packet += 1
                    await ws.send(pkt)
            elif kind == "stop":
                if self._out_stream is not None:
                    await ws.send(json.dumps({"command": "stop_stream",
                                              "stream_id": self._out_stream}))
                    self._out_stream = None
