# Pi Zello AIOC Gateway

<p align="center">
<img width="344" alt="Pi Zello AIOC Gateway Dashboard" src="https://github.com/user-attachments/assets/864bbea8-dd85-408d-95c8-4b977870656c" />
</p>

Bridges a free Zello channel to a Baofeng UV-5R (or other radio, personally I am using a UV-82) through an AIOC USB interface on a Raspberry Pi 5, with a built-in mobile-friendly dark dashboard on port 5000.

- **Radio → Zello**: VOX/squelch on the AIOC mic input starts a Zello stream; it stops after the hang time.
- **Zello → Radio**: opens `/dev/ttyACM0`, sets `dtr=True, rts=False` (AIOC PTT), plays audio to the AIOC speaker, then drops DTR in a `finally` block.
- **Non-VOX mode (optional)**: tick *Non-VOX Mode (Carrier Squelch)* in the dashboard to detect the radio's open squelch from high-frequency hiss instead of voice level (see below). VOX behaviour is unchanged when it is unticked.
- **Anti-feedback**: VOX is muted while keyed plus a configurable TX tail (default 300 ms).
- **Time-out timer**: 10–300 s (default 180) for both directions; on expiry PTT/stream is stopped, a 3 s cooldown applies and an alert is logged.
- AIOC audio device is found **by name** (`audio_device_name`, default `AIOC`) on every open, so card numbers changing is harmless.
- Audio: 20 ms Opus frames at 16 kHz to Zello; 48 kHz to the AIOC.

### AIOC Hardware Note (Baofeng UV-5R/UV-82 etc)
- Before first use, connect the AIOC to a PC in Chrome/Edge, open [aioc-util.tf3hr.net](https://aioc-util.tf3hr.net/), set **TX Boost** to **On**, click **Apply**, and click **Store** to save it permanently to the AIOC's flash memory (otherwise Zello-to-radio TX audio will be very quiet).

- Ensure the two-prong K1 plug is seated completely flush against the Baofeng UV-5R casing (secure with a small band/strap so the USB cable weight does not pull it loose).

## Install

### Option A: Clone via Git
```bash
git clone https://github.com/SatSearching/pi-zello-aioc-gateway-non-vox.git
cd pi-zello-aioc-gateway-non-vox
./setup.sh
```

### Option B: Clean Install from ZIP (files on Desktop)
```bash
unzip ~/Desktop/pi-zello-aioc-gateway-non-vox-main.zip -d ~
cd ~/pi-zello-aioc-gateway-non-vox-main
chmod +x setup.sh
./setup.sh
```

### Credentials & Startup
1. Copy your Zello developer `private.pem` into the project directory and lock permissions:
   ```bash
   cp ~/Desktop/private.pem .
   chmod 600 private.pem
   ```
2. Edit `config.json` (`issuer`, `username`, `password`, `channel`).

   ```bash
   nano ~/pi-zello-aioc-gateway-non-vox-main/config.json
   ```

3. Start the gateway (it auto-starts on boot; the gateway and dashboard are one process):
   ```bash
   sudo systemctl start zello-gateway
   ```
   *(Manual run: `.venv/bin/python -m zellogw -c config.json`)*
4. Open `http://<pi-ip>:5000` in your browser. Note: You can configure the pi to boot and load browser (localhost) which will show the local IP on the gui.

## Dashboard

Status badges (Zello connection, TX keying radio, RX sending to Zello, current speaker, live timers), live level meter with threshold marker, sliders (VOX/Non-VOX threshold, hang time, TX tail, time-out, RX/TX gain), **Auto-Calibrate**, **Test PTT**, **Emergency Stop**, and a live activity log. Slider changes apply instantly and are saved to `config.json`.

Notes:
- "RX gain" scales radio → Zello audio; "TX gain" scales Zello → radio audio. The VOX/Non-VOX level is measured before RX gain. The meter maps −60…0 dBFS to 0–100 %.
- Tuning: set the threshold just above the noise floor shown on the meter with squelch closed (or use **Auto-Calibrate** in Non-VOX mode).
- The dashboard has no authentication - keep it on a trusted LAN (or set `web_host` to `127.0.0.1` behind a reverse proxy/VPN). Credentials are never exposed through the API.
- On Raspberry Pi OS Desktop, PipeWire may hold the AIOC sound card; if opening fails, use Lite or exclude the AIOC from PipeWire/WirePlumber.
- Keep `config.json` and `private.pem` private (they are git-ignored).

## Sliders explained

Six sliders are shown at a time: the first two depend on the mode (VOX or Non-VOX); the last four always apply. Changes take effect immediately and are saved to `config.json`.

**Radio → Zello (receiving)**

| Slider | Mode | What it does | How to set it |
|---|---|---|---|
| **VOX / Squelch threshold** (0-100 %) | VOX | Audio level (meter, −60…0 dBFS mapped to 0-100 %) the radio audio must reach to start sending to Zello. Measured before RX gain. | Watch the meter with squelch closed and nobody talking, then set the marker a little above the highest idle reading (typically 5-10 points higher). Too low: noise triggers false transmissions. Too high: quiet speech is missed. |
| **Hang time** (0.1-10 s) | VOX | How long the level must stay below the threshold before the Zello stream is closed. | Long enough to bridge pauses between words/sentences (1-2 s is typical). Too short: a single transmission is chopped into many Zello messages. Too long: the channel stays busy after the speaker stops. |
| **Non-VOX threshold (carrier floor)** (−90…−20 dB) | Non-VOX | Broadband (>100 Hz) noise level that means "squelch is open". Opens after one 20 ms frame above it; stays open until the level falls 3.5 dB below it. | Easiest: close the squelch (idle) and press **Auto-Calibrate**; it sets the threshold 6 dB above the idle floor. Manual: set it midway between the idle floor and the level shown while receiving a signal. |
| **Non-VOX hang time** (50-1000 ms) | Non-VOX | How long the level must stay below the release point before the stream is closed. | The default of 250 ms suits most radios. Raise it if transmissions are cut up by brief dropouts; lower it for a quicker release. |

**Zello → radio (transmitting)**

| Slider | What it does | How to set it |
|---|---|---|
| **TX tail delay** (0-3000 ms) | After the radio is un-keyed, RX detection is locked out for this long. Stops the radio's own transmit tail / squelch tail being picked up and sent back to Zello as a new message. | Use **Test PTT**, release it, and watch the log. If a false "Squelch opened" appears right after TX, increase it. Use the smallest value that prevents that (about 300-1000 ms). |
| **Time-out timer (max TX)** (10-300 s) | Safety limit: the longest continuous transmission in either direction. When exceeded, the radio is un-keyed (TX) or the stream is ended (RX) and a time-out is logged. | Set it a little longer than your longest legitimate message, and no longer than your radio's or channel's own time-out. |

**Audio levels (both directions)**

| Slider | What it does | How to set it |
|---|---|---|
| **RX audio gain** (0-4×) | Scales radio → Zello audio after level detection, so it does not affect the squelch threshold. | Start at 1.00×. Adjust so people on Zello hear the radio at a normal volume without clipping/distortion. |
| **TX audio gain** (0-4×) | Scales Zello → radio audio (the modulation level sent to the radio). | Start at 1.00×, use **Test PTT** or a Zello message and have someone listen on another radio. Too high: distorted, over-deviated audio. Too low: weak, quiet audio. |

Suggested setup order: (1) set RX gain to 1.00×, (2) set the threshold (or **Auto-Calibrate**), (3) set the hang time, (4) set TX tail with **Test PTT**, (5) set TX gain by ear, (6) set the time-out.

## Non-VOX mode (carrier squelch)

Designed for a stock Baofeng UV-5R (or UV-82 that I used) and stock AIOC cable (no hardware mods). The UV-5R mutes its audio amp when squelch is closed (digital silence) and outputs broadband FM hiss when squelch opens, even in pauses between words. Non-VOX mode measures the RMS level across the full audio band (above 100 Hz) of each 20 ms frame (before RX gain) rather than voice amplitude. I really don't like using VOX!

- Tick **Non-VOX Mode (Carrier Squelch)** on the dashboard (saved as `non_vox_enabled` in `config.json`; default `false`). The meter then shows the HF level in dBFS and the white marker shows `non_vox_threshold_db`.
- Click **Auto-Calibrate** while the UV-5R squelch is closed (idle) to sample 3 seconds of background noise and set `non_vox_threshold_db` 6 dB above the idle floor.
- Opens after 1 frame (~20 ms) above the threshold; stays open until the level falls 3.5 dB below it for longer than the Non-VOX hang time (`non_vox_hang_ms`, default 250 ms).
- The TX tail lockout, Emergency Stop and time-out timer apply exactly as in VOX mode.

## General notes:
- I personally soldered cables from the AIOC module to jack plugs to the radio (about 0.5m) to distance the AIOC from the radio as I read others had problems with the radio TX interfering with the AIOC module.

- **Stop idle Zello drops (Energy Efficient Ethernet):** Raspberry Pi OS turns on Energy Efficient Ethernet (EEE) by default, which can sleep the port and break idle Zello sessions.
  1. **Pi 5 / Recommended:** Add `dtparam=eee=off` beneath `[all]` in `/boot/firmware/config.txt`, then reboot:
     ```bash
     echo "dtparam=eee=off" | sudo tee -a /boot/firmware/config.txt && sudo reboot
     ```
  2. **Pi 4 / Fallback:** If `dtparam` does not apply, install `ethtool` and turn EEE off at boot via root cron (`sudo crontab -e`, swapping `eth0` for `end0` if needed):
     ```bash
     @reboot /sbin/ethtool --set-eee eth0 eee off
     ```
  3. **Router/Switch:** If drops continue, switch off EEE or Green Ethernet inside your router or switch settings.

- **Power / Charging Dock Warning (24/7 Gateways):** Do not leave the Baofeng sitting continuously in its drop-in charging cradle for 24/7 operation. Over time, constant float charging can trip the battery's internal BMS protection (causing the dock LED to flash red/green) or cause the dock's mains power adapter voltage to sag when PTT keys—resulting in the AIOC's green LED dimming/dropping out and failed transmissions. For permanent 24/7 use, replace the battery and cradle with a **12V Battery Eliminator** powered by a regulated quality mains "hum-free" **12V 3A+ DC power supply** (or put the charger dock on a smart-plug timer).


## Support & Bug Reports: 
Found a bug or need help? Please open an issue on the GitHub Issues page rather than contacting me directly. Note that this is a personal hobby project maintained in my spare time, so I am limited on free time to help.

## License & Legal Notes
- Licensed under the **PolyForm Noncommercial License 1.0.0** (personal, educational, and amateur/hobbyist use only).
- This is an independent open-source project and is not affiliated with or endorsed by Zello, Inc. Users must generate their own developer credentials via the [Zello Developers Portal](https://zello.com) and comply with Zello's Terms of Service.
- Operators are solely responsible for ensuring their radio transmissions comply with local licensing laws and regulations (e.g., Ofcom, FCC).

## No Liability

***As far as the law allows, the software comes as is, without any warranty or condition, and the licensor will not be liable to you for any damages arising out of these terms or the use or nature of the software, under any kind of legal claim.***
