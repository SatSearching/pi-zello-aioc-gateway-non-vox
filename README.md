# Pi Zello AIOC Gateway

Bridges a free Zello channel to a Baofeng UV-5R through an AIOC USB interface on a Raspberry Pi 5, with a built-in mobile-friendly dark dashboard on port 5000.

- **Radio → Zello**: VOX/squelch on the AIOC mic input starts a Zello stream; it stops after the hang time.
- **Zello → Radio**: opens `/dev/ttyACM0`, sets `dtr=True, rts=False` (AIOC PTT), plays audio to the AIOC speaker, then drops DTR in a `finally` block.
- **Anti-feedback**: VOX is muted while keyed plus a configurable TX tail (default 300 ms).
- **Time-out timer**: 10–300 s (default 180) for both directions; on expiry PTT/stream is stopped, a 3 s cooldown applies and an alert is logged.
- AIOC audio device is found **by name** (`audio_device_name`, default `AIOC`) on every open, so card numbers changing is harmless.
- Audio: 20 ms Opus frames at 16 kHz to Zello; 48 kHz to the AIOC.

## Install

```bash
git clone https://github.com/SatSearching/pi-zello-aioc-gateway.git
cd pi-zello-aioc-gateway
./setup.sh
```

Then copy your Zello developer `private.pem` into the project directory, edit `config.json` (`issuer`, `username`, `password`, `channel`) and run `sudo systemctl start zello-gateway`. It auto-starts on boot; the gateway and dashboard are one process. Open `http://<pi-ip>:5000`.

Manual run: `.venv/bin/python -m zellogw -c config.json`.

## Dashboard

Status badges (Zello connection, TX keying radio, RX sending to Zello, current speaker, live timers), live level meter with threshold marker, sliders (VOX threshold, hang time, TX tail, time-out, RX/TX gain), **Test PTT**, **Emergency Stop**, and a live activity log. Slider changes apply instantly and are saved to `config.json`.

Notes:
- "RX gain" scales radio → Zello audio; "TX gain" scales Zello → radio audio. The VOX level is measured before RX gain. The meter maps −60…0 dBFS to 0–100 %.
- Tuning: set the threshold just above the noise floor shown on the meter with squelch closed.
- The dashboard has no authentication - keep it on a trusted LAN (or set `web_host` to `127.0.0.1` behind a reverse proxy/VPN). Credentials are never exposed through the API.
- On Raspberry Pi OS Desktop, PipeWire may hold the AIOC sound card; if opening fails, use Lite or exclude the AIOC from PipeWire/WirePlumber.
- Keep `config.json` and `private.pem` private (they are git-ignored).