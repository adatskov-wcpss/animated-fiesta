# Alpha: Cam & Mic passthrough, and desktop image updates

## Cam & Mic passthrough (alpha)

Turn it on for a desktop and the apps inside it (a browser, Zoom, Discord, OBS…) see a **webcam** and a **microphone**. Whoever is viewing the desktop decides, in the Selkies side panel, whether their own camera and microphone pass through.

**Turning it on**

- Web UI: the **Alpha: Cam & Mic passthrough** switch under *Options* when you forge a desktop, or **Edit** on an existing one (it recreates the desktop; your files in `/config` are kept).
- Terminal: `selkies-cli launch app-chromium --alpha-av`, or `selkies-cli retune NAME --alpha-av on|off`.

**In the desktop**, open the Selkies side panel: the first section is **Alpha - Cam & Mic passthrough**. For the camera and the microphone separately:

| Mode | What happens |
|---|---|
| **Off** (the default) | Apps still see a webcam and a mic, but get a blank picture and silence. Your browser is never asked. |
| **When an app uses it** | Your browser is asked for the device only while an app in the desktop has it open, and lets go a moment after. |
| **Always on** | Sent as soon as the desktop connects, until you switch it off. |

You can pick which camera and microphone to send, see a preview of what the desktop gets, and watch a level meter for the mic. The choices are remembered per browser.

Browsers only share a camera and a mic with **secure pages**: open the desktop through its `https` link (a tunnel, or the desktop's HTTPS port), or on `localhost`. Over plain `http` the section says so instead.

**How it works.** Selkies 2 already carries a viewer's camera and microphone into the desktop: the camera through its V4L2 interposer (apps open `/dev/video0`), the microphone as the `SelkiesVirtualMic` PulseAudio source, which becomes the default input. The forge turns both uplinks on in Selkies' *demand* mode (`SELKIES_WEBCAM_ENABLED`, `SELKIES_MICROPHONE_ENABLED`, `SELKIES_*_ON_START=demand`, plus `FORGE_ALPHA_AV=1`), and the forge layer adds `forge-av.js` to Selkies' page. The script only acts where the desktop's seed wrote `forge-av.json`; it gates Selkies' own `getUserMedia` calls (Off refuses them, a chosen device is put in), drives Selkies' toggles with the same `pipelineControl` messages its buttons send, and hides the alert Selkies would show for a refusal it made itself. Without the switch, Selkies runs exactly as before.

## Desktop image updates

The forge keeps every desktop on the **newest Selkies image of its kind**, with the forge layer (this passthrough, the screen guard, every first-run fix) put back on top.

- Every 6 hours it pulls the images your desktops run on (a pull only fetches what changed). A new forge layer counts too.
- A desktop that is behind is recreated on the new image, exactly as it was: same ports, environment, `/config` volume, alpha features, tunnel. **Stopped** desktops move at once and stay stopped; **running** ones only once nobody has watched them for 30 minutes, so nobody is cut off.
- The old images are removed once nothing runs on them.
- Pulled desktops only: a built recipe updates when you rebuild it, and Kasm desktops are not Selkies.

**Controls.** *This machine → Desktop updates*: the switch, the last check, what is waiting, and **Check now**. A desktop with an update waiting shows **Update: Ready**, and its *⋯* menu has **Update now** (it restarts the desktop). In the terminal: `selkies-cli image-updates [--check] [--auto on|off]`, and `selkies-cli do NAME refresh`.

**Holding a desktop on its version.** If a newer Selkies misbehaves for a desktop, turn on **Hold this Selkies version** in its **Edit** dialog (a **Selkies: Held** badge shows), or `selkies-cli retune NAME --hold-updates on`. The updates pass it by until you turn it off. To go back to an older image still on the machine: `retune NAME --base IMAGE` (a tag or id; the forge layer goes on top, Cam & Mic included, and the desktop is held there).

| Variable | Default | |
|---|---|---|
| `FORGE_IMAGE_AUTO_UPDATE` | `1` | `0` turns it off whatever the web UI says |
| `FORGE_IMAGE_UPDATE_EVERY` | `21600` | seconds between pulls |
| `FORGE_IMAGE_UPDATE_IDLE` | `1800` | seconds a running desktop must go unwatched before it moves |
