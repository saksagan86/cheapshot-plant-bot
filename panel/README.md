# GeoShim Motion Controller (experimental)

A small local map + WASD interface for a jailbroken iPhone running the **live-motion beta** of GeoShim. Works on Windows, macOS and Linux with Node.js 20+ and SSH. The map uses Leaflet / OpenStreetMap tiles; the backend binds to **127.0.0.1** only.

**Important:** the tested `trace2probe4` .deb remains unchanged. This branch adds a faster motion mode and a background route autopilot. The earlier live-controller version has been tested by the owner; this new route/exit sequence is not yet tested on their phone. Back up the working .deb and device before installing this beta. Apps and game servers can detect or reject simulated movement; account penalties are possible.

## 1. Try the UI without an iPhone

Install Node.js 20+ and run from the `controller` directory:

macOS/Linux:

```sh
GEOSHIM_DRY_RUN=1 npm start
```

Windows PowerShell:

```powershell
$env:GEOSHIM_DRY_RUN = "1"
npm.cmd start
```

Open http://127.0.0.1:8765 in a browser. Select a coordinate by clicking the map, press **Start**, then hold **W/A/S/D**. Presets: walk, run, cycle, drive, fast and express; slider supports up to 300 km/h. **Pause** freezes coordinates. **Stop** first force-closes the `Cheapshot` process, verifies that it is gone, and only then disables GPS spoofing. In dry-run mode, nothing is sent to any device.

## 2. Connect a jailbroken iPhone (beta)

1. Install the live-motion beta package from this branch's macOS Actions build on a test phone. Preserve the previous working `.deb` so you can roll back.
2. Install and enable OpenSSH on the iPhone through your package manager, using your existing jailbroken SSH setup. Configure **SSH public-key authentication** from the computer; never put the phone password in a browser or repository.
3. Verify passwordless SSH and the CLI: `ssh -o BatchMode=yes mobile@PHONE_IP '/usr/local/bin/geoshim status --json'`. The phone must also have `/usr/bin/killall`; if it is located elsewhere, configure `GEOSHIM_KILLALL_BIN`. For a RootHide install, `geoshim` may require its absolute `jbroot`-prefixed path. Set `GEOSHIM_BIN` to that path.
4. Stop the dry-run server and start the real backend:

macOS/Linux:

```sh
GEOSHIM_SSH_TARGET=mobile@PHONE_IP npm start
```

Windows PowerShell:

```powershell
Remove-Item Env:GEOSHIM_DRY_RUN -ErrorAction SilentlyContinue
$env:GEOSHIM_SSH_TARGET = "mobile@PHONE_IP"
$env:GEOSHIM_BIN = "/usr/local/bin/geoshim"
npm.cmd start
```

Set `GEOSHIM_SSH_PORT` if SSH does not listen on port 22, and `GEOSHIM_BIN` for non-standard binary path. Reopen http://127.0.0.1:8765. Start the session **once**, then move by holding WASD. Hold **Shift** and click the map to add ordered waypoint pins. Click **Follow pins** for an unattended route; the Node server continues advancing the route if the browser loses focus. Pause/Resume and Cancel route are supported.

To avoid a GPS return jump while the game remains open, normal Stop and completed-route auto-stop **terminate Cheapshot first** using the exact process name `Cheapshot` and verify it has exited. If termination or verification fails, spoofing remains enabled and an error is displayed. Check `GEOSHIM_KILLALL_BIN` and the exact process name on the device if needed. If the connection drops, close the game manually and then use `geoshim stop` on the phone. The browser does not manage iPhone SSH keys or passwords.

## 3. What changed

- New `geoshim move -x LAT -y LON --speed MPS --course DEGREES` command requires a running spoof session. Updates `ContinuousMode`, coordinates, speed and heading, then posts existing Darwin preferences-change notification.
- In **continuous mode**, `locationd` config reloads without the previous intentional `SIGKILL` for each coordinate; **start/stop** retain existing behavior. The in-process location factory reads speed and course (up to 100 m/s for movement; the UI caps selected speed at 300 km/h).
- Local Node backend sends commands via SSH. Browser animation computes east/north WASD movement and sends at most one fix every ~950 ms. A separate Node background task advances routes between pins and serializes GPS writes, game exit and spoof stop. Releasing keys sends a zero-speed update.
- A successful route finish with automatic stop terminates Cheapshot via SSH, checks that the process is no longer alive, then disables the spoof. The browser Stop button follows the same sequence. Turning off the checkbox leaves GPS spoofing enabled at the final pin and does not terminate Cheapshot.
- There are no server-side game changes, no anti-cheat guarantees, and no credentials stored in these files.

## 4. Limitations

- Each update still writes a preferences plist and posts a Darwin notification. A sustained one-fix-per-second run is **experimental** and may need later optimization.
- The browser animation is not a physical GPS sensor, and the map point is an approximation. Very high speeds can be rejected or flagged by apps. GPS updates observed by apps depend on their own callback/update behavior.
- The map needs an internet connection for Leaflet and OpenStreetMap tiles.
- Cross-platform computers use **SSH over Wi-Fi/network**, not USB. USB support would be a separate future feature.
- This repository retains upstream AGPL-3.0 licensing; redistribute derivatives in compliance with that license.
