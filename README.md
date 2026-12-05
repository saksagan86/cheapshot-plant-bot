# Cheap Shot plant bot

## Control panel (`panel/`): one place for all location changes

Double-click `panel/run_panel.command` (or `node panel/server.mjs` with the settings in that
file), then open http://127.0.0.1:8766. The page is GeoShim's map controller (WASD, pins,
autopilot) with a **Bots** card: pick a mode, **Start bot** / **Stop bot**, and see its log.

- A bot started there walks through the panel's own route system, so the map shows where it
  goes; while it stands still (upgrading) the map follows the phone's real position.
- While a bot runs, WASD, pins and Start are locked, so nothing else moves the player.
- On opening, the page takes over the phone's current GeoShim position, so Start/WASD carry
  on from there instead of jumping to an old point.

The panel code comes from GeoShim's controller and stays under its license (AGPLv3,
`panel/LICENSE`).

## `farm.py`: plant, upgrade, walk to the next empty spot, repeat

1. Reads the map: finds the player, the build ring (~150 m) and every building on screen.
2. At every stop it does **📍 Build all** (every free place). **🤑 Capture all** (neglected,
   faded buildings of other players, who get a notification) is off unless `--capture` is given. Where there is enough work it then does
   **Up!** (Upgrade all) every ~1.5 s, staying at least 60 s and until no yellow upgrade bar
   has shown up for 25 s, which means everything there is maxed (🗿).
3. Picks the next spot 80-120 m away (scored by real road distance and how crowded it is),
   never one already tried, and only where a walkable road is close.
4. **Walks there on real roads** (OpenStreetMap, A*), the same way GeoShim's route mode does:
   9 km/h (`geo.WALK_KMH`), one small step about every 0.9 s with speed and heading. It never jumps.
5. Repeats. Ctrl+C stops it and the player keeps standing where it is. After 8 spots in a row
   where nothing got built or upgraded (out of money?) it stops by itself.

**Modes** (`--mode`, how the next spot is picked):

| mode | goes to |
|------|---------|
| `auto` (default) | empty rings first; when no really empty ring is near, rings with low-level plants |
| `empty` | the emptiest ring nearby, the most room for Build all |
| `upgrade` | the ring with the most low-level plants (🌵🌻🌹🌺🍄🌳🌲🎄) to push up to 🗿; a circle that is mostly 🗿 (fewer than 6 low-level plants) is passed by when one with at least 5 more is within reach |

Faded plants of other players (neglected, capturable) look like low-level plants but only upgrade
after Capture all, which is off. So after ~35 s of Up! the bot compares the upgrade bars with the
low-level plants in the circle: when fewer than ~30% show a bar, it moves on and doesn't count that
circle's plants again.

🗿 and everything above it (mountains, castles) is gray and left alone; low-level plants are
told apart by colour. More modes can be added in `World.next_spot`.

**When iOS closes the game** (jetsam: Cheapshot grows to its 2200 MB memory limit after a few
hours), the bot opens it again, but only if the phone's jetsam report names Cheapshot and GeoShim
is enabled and holding the same spot (checked twice, 3 s apart): GeoShim substitutes the location
in locationd, so the game starts where it was, never at the phone's real location. A game you
closed yourself leaves no such report and stays closed until you open it. At most 3 reopens an
hour; `--no-reopen` turns it off. The bot never closes the game.

It waits and touches nothing while a menu or popup is open, also an iOS alert such as "20% battery
remaining" (the screen darkens: the white profile bar at the bottom turns gray); that time never
counts as "nothing left to upgrade here". If a press on the chat bubble gets delayed over Wi-Fi and opens
the chat field (keyboard up), it taps the map in the upper half once to close it (at most 3 tries). If the phone drops off (Wi-Fi,
cable) it keeps retrying every 5 s; GeoShim holds the player on its last point meanwhile.

**Drive somewhere once by car** (`--drive-to LAT,LON`, panel: `driveTo`): farms here for
`--drive-after-min` minutes (default 10), then drives there on the fastest roads: 100-120 km/h on
motorways, ~50 in town, around each road's limit, speeding up and braking gently, slowing for
bends. One-way streets are respected. Then it farms on at cycling speed. Car roads:
`python3 make_car_roads.py motorways.json` (town roads from the walking data, plus motorways/trunk
roads downloaded with the query in `data/rotterdam_car.overpassql` limited to those types).

**Gestures run on the phone.** A small Python helper is started on the phone over SSH (iOS has
`/usr/bin/python3` with the jailbreak); the Mac only sends "Up!"/"Build all", and the press, slide
and release happen there with exact timing. Over a slow link (hotspot) touches sent one by one from
the Mac arrived late and turned a press into a long press, which opens the chat. If the helper can't
start, touches are sent from the Mac as before.

**USB or Wi-Fi.** Over Wi-Fi the Mac and phone must be on the same (home) network, with Wi-Fi
connections switched on once while the cable is plugged in:
`pymobiledevice3 lockdown wifi-connections on`. ZXTouch only accepts local connections, so it is
reached through an SSH tunnel; nothing extra is opened on the network.

```sh
pip install -r requirements.txt
# road data, once: Rotterdam region (51.75-52.10 N, 3.95-4.70 E: Voorne, Spijkenisse, Schiedam,
# Vlaardingen, Capelle, Barendrecht...), private port/terminal roads included:
curl --data-urlencode "data@data/rotterdam_roads.overpassql" https://overpass-api.de/api/interpreter -o data/rotterdam_roads.json
python3 farm.py --dry-run   # reads the screen and plans the first walk, moves/touches nothing
python3 farm.py             # or double-click run_farm.command (mode auto)
python3 farm.py --mode upgrade
```

On the phone: GeoShim (active, `/var/jb/usr/local/bin/geoshim`), ZXTouch, OpenSSH with key login
for `mobile`, Auto-Lock set to Never. Logs go to `logs/farm-<date>.log`.
Road data © OpenStreetMap contributors (ODbL).

## `plant_bot.py`: Build all / Upgrade all only (no walking)

Plants and upgrades for you in the iPhone game Cheap Shot. Stand on an empty spot where you can
plant, start it, and it:

1. presses the chat bubble (…), slides to **📍 Build all** and lets go, once;
2. then every ~2 s presses the bubble, slides to **Up!** (Upgrade all) and lets go, until stopped.

Tested on 2026-11-28 on an iPhone 11 (iOS 15.5, 828x1792): Build all planted a row of 🌵, and
10 Upgrade alls in 20 s turned them into 🌻, 🍄 into 🌳 and 🌹 into 🌺.

It only ever touches the bubble and those two buttons. The other commands in the bubble menu are
never used.

## Requirements

- Jailbroken iPhone with **roothide** (Dopamine roothide / Serotonin) or rootless, iOS 15 to 18.
- **ZXTouch** (rootless/roothide fork) installed on the phone. It runs a touch service on port 6000.
  Direct link for roothide:
  `https://github.com/epic0001/zxtouchrootless/releases/download/v1.0.1/com.zjx.ioscontrol_1.0.1_roothide.deb`
  (use the `_rootless.deb` for rootless Dopamine). Install with Sileo, or in NewTerm:
  `sudo dpkg -i <file>.deb && killall -9 SpringBoard`.
- Python 3 (standard library only). From the Mac, or `python3` from Sileo to run on the phone.
- Portrait screen, game open on the map. The coordinates are for 828x1792 (iPhone 11 / XR) and
  are scaled for other screens with the same shape; other shapes are refused.

Port 6000 lets anything on the same network send touches to the phone, so don't leave ZXTouch
running on school, café or other shared Wi-Fi.

## Run from a Mac over USB

```sh
pip install pymobiledevice3            # once
pymobiledevice3 usbmux forward 6000 6000   # leave running in its own window
python3 plant_bot.py --action build-then-upgrade --count 0
```

## Run on the phone itself (no computer)

Copy `plant_bot.py` to the phone (for example with `scp`, or download it in Safari), then in
NewTerm:

```sh
python3 plant_bot.py --action build-then-upgrade --count 0
```

Ctrl+C stops it. The finger is always lifted, also when it is stopped mid-gesture.

## Options

```
--action build               one Build all
--action upgrade             Upgrade all (--count times)
--action build-then-upgrade  one Build all, then Upgrade all (--count times; 0 = forever)
--interval 1.5               seconds between upgrades (each gesture itself takes ~0.6 s)
--dry-run                    print the gesture points, touch nothing
--host 127.0.0.1             ZXTouch address (keep it on loopback / USB forward)
```

Tests (no phone needed): `python3 -m unittest test_plant_bot`.

## Reference images

`images/` has the chat bubble, 📍 Build all and Up! buttons cut from an iPhone 11 screenshot.

## Hold Steal (panel mode)

Bot tab → Mode → **Hold Steal**, then Start bot. Tap a building yourself; while its
Attack | Steal sheet is open the bot keeps a finger on **Steal** (each tick steals again). Every
2 s it lifts the finger and presses again: a touch of yours (pinching the map, tapping another
building) makes the game drop the held finger although the sheet stays open, and the re-press
picks it up (the 0.05 s gap costs nothing measurable - the server gives ~5 ticks/s however you
press). Switching buildings is just tapping the other one.

While stealing the bot remembers where the selected building is (the green disc the game draws
under it), relative to the player and scaled with the zoom. When the sheet goes away (you died,
or closed it) it waits for the plain map - popups such as the kill list are left alone until you
close them - and taps that spot again, up to 5 times, then holds Steal as before. To stop, use
Stop bot: closing the sheet with X makes the bot select the building again. It presses nothing
else and does not move the player. Stop bot lifts the finger; the phone helper also lifts it if
the Mac's link drops. Run without the panel: `python steal.py`.

## Treasure scan (panel)

Finds places with **capturable** (faded) castles and up, without going there. Bot tab → Treasure
scan: paste any text with `csx://location?lat=..&lng=..` links (or `lat,lng` pairs) and press
"Scan these links", or "Scan around map centre" for a grid of screens around the panel map's
centre (2-20 km). Set Cheapshot to its **farthest zoom** first: the game keeps it from link to link,
and one screen then shows about 1.4 x 2.5 km.

For each place the game's link is opened on the phone (`uiopen --url`, no Notes, no prompt): only
the map view moves, the player and GeoShim stay put. When the map has settled (~4 s) the known
buildings are found by their pictures (`images/scan/`: castle 120, Japanese castle 130, Acropolis
140, Tokyo tower 150, hospital, bank - add a cut-out `.png` from a far-zoom screenshot to
teach it another one) and their brightness
decides: a capturable building is drawn at ~74 % of full brightness, an active player's at >= 90 %
(measured in Scotland vs. Hamburg/Moscow, also next to the red glow of Statue of Liberty torches).
Places with faded ones are listed in the log (`HIT ...`) and in `logs/scan/<run>/report.html`
("Open last report" in the panel) with a marked screenshot (red = faded, green = active) and the
link to open in the game. It pauses 60 s every 50 places. Nothing is tapped; while the game is
closed or the phone is locked it waits (it never starts the game). Without the panel:
`python scan.py --links-file links.txt` or `python scan.py --area LAT,LNG --radius-km 5`.

**World scan** (no links needed): pick a continent (or the whole world) and the smallest town size,
optionally a few countries (`NL,BE,DE`), and press "Start world scan". Places come from GeoNames
(every town and village with 1,000+ people), biggest first, and it works by **probe and follow**:

- each town gets a quick look: 1 screen at its centre, 5 for a city of 100,000+, 9 for 500,000+;
- a player who quit leaves a big field of faded cheap buildings (stone heads 80-89, pointy
  mountains 90-100, snowy mountains 100-109: `images/scan/hint/`) with the valuable ones somewhere
  in it. A screen with 25+ faded cheap ones (active cities show <= 15, Scotland's abandoned base
  300-600) is followed: its 8 neighbours are scanned, and theirs while the faded field goes on (at
  most 400 screens per town), before the next town;
- listed are faded Japanese mountains (110, 3+ on a screen) and castles and up. Pointy pine and
  lit Christmas trees are told apart by their green middle (they match the mountain pictures).

Screens snap to one world grid, so nothing is scanned twice; scanned screens and the follow queue
are kept in `logs/scan/world/` (`visited.txt`, `follow.txt`): stop whenever you like, the next
start carries on where it stopped, also when you change the region. All hits pile up there ("Open
world report", sorted by what the faded buildings sell for: Japanese mountain ~1.1 B, castle ~8 B,
stone castle ~130 B; acropolis and Tokyo tower are guesses, `VALUE` in `scan.py`). At ~5 s a screen the quick looks alone take: Europe 20,000+ people
~10,500 screens (~15 h), 5,000+ ~26,000 (~36 h). Use the **dark or inkjet map style** (the scan
waits while the light one is on). Download the town list once:

    cd data && curl -LO https://download.geonames.org/export/dump/cities1000.zip && unzip cities1000.zip && rm cities1000.zip
    curl -L -o data/countryInfo.txt https://download.geonames.org/export/dump/countryInfo.txt

Cities of 100,000+ can be covered instead of probed (panel: "how closely to look", `--cover`):
`quarter` every 4th screen, `half` every 2nd screen in a staggered checkerboard (a faded field
wider than ~1.5 km is always hit), `full` every screen, over a radius that grows with the city
(100,000 ~3 km, 500,000 ~6 km, Milan ~10 km, at most 15 km). Europe 100,000+ without Russia and
Ukraine: ~670 cities, `half` ~13 h, `quarter` ~6 h, `probe` ~3 h.

Without the panel: `python scan.py --world EU --min-pop 100000 --cover half --skip-countries RU,UA`.

**Holiday spots** (region "holiday spots", or "Europe, then the holiday spots"): tourists build
high in their hotel and leave after the summer. Every screen with 3+ hotels or resorts
(OpenStreetMap) is scanned, Turkey, Egypt, Greece, Cyprus, Bulgaria first, then Albania,
Montenegro, Croatia, Malta, Portugal, Spain, Italy: ~5,300 screens, ~12 h plus following. Faded
fields there are followed like in a town. Download the hotel lists once (OpenStreetMap is often
busy; it retries):

    python3 scan.py --fetch-hotels [--countries TR,GR]

Without the panel: `python scan.py --world HOLIDAY [--min-hotels 3] [--countries TR]` or
`--world EU+HOLIDAY`. Hotel data © OpenStreetMap contributors (ODbL).

## Go home (panel)

**Home** tab: save the home point once ("Set home = current position" or "Pick home on
map"; it is kept only on this Mac in `panel/home.json`, never committed). **Go home** travels
there on real roads at the chosen speed (walking, running, cycling, fast cycling, or by car on
car roads at the speed limits) and stands still at the door; a running bot is stopped first.
Ticked "When home: close Cheapshot and turn GeoShim off" makes the phone show its real location
afterwards. Nothing is pressed on the way. Without the panel: `python farm.py --go-home LAT,LON
[--travel car] [--speed-min 17 --speed-max 23]`.

## GPS jitter while standing

GeoShim lets the point wander a little while the player stands, like real GPS (`JitterMetres`,
sigma per axis, slowly drifting over ~8 s). The panel's **GPS jitter** setting changes it on the
phone right away: off, 0.15, 0.3 or 0.6 m (the old value). The panel remembers it and passes it
on every Start (`geoshim start` would reset it to 0.6 m).

Measured 2026-11-30 at street zoom, camera on the player: with the phone's real GPS (GeoShim off)
the player stayed exactly in place for 35 s; with GeoShim on, 0.15 m moved the map up to ~25 px
and 0.6 m up to ~97 px, 0 m not at all. But the game has a `ContinuousSameLocationChecker`
(fields `lastLocation`, `sameLocationsCount`, `isAnalyticsEventSent`; switched by the remote
setting `shouldCheckSameContinuousMoves`) that counts identical fixes in a row and reports
them once. How it compares is not visible (the binary is stripped), so the recommended setting
is **0.07 m**: fixes differ by a few cm every second (so they differ even if the game rounds to
6 decimals, ~10 cm), and the ±15 cm wander is ~0.3 px at the normal zoom (2 px/m).
