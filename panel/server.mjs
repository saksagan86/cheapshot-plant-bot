// Local-only GeoShim map controller and autopilot server, Node.js 20+.
// Copied from GeoShim's controller (AGPLv3, see LICENSE) and extended with a bot manager:
// the Cheapshot bots (farm.py) are started/stopped here and walk through this server's
// route API, so every location change goes through one place and shows on the map.
import http from 'node:http';
import { readFile } from 'node:fs/promises';
import { existsSync, readFileSync, readdirSync, writeFileSync } from 'node:fs';
import { spawn } from 'node:child_process';
import { fileURLToPath } from 'node:url';

const HOST = '127.0.0.1';
const PORT = Number(process.env.GEOSHIM_PORT || '8765');
const TARGET = process.env.GEOSHIM_SSH_TARGET || '';
const BIN = process.env.GEOSHIM_BIN || 'geoshim';
const SSH_PORT = Number(process.env.GEOSHIM_SSH_PORT || '22');
const DRY_RUN = process.env.GEOSHIM_DRY_RUN === '1';
const PAGE = fileURLToPath(new URL('./index.html', import.meta.url));
const EARTH_M = 6371000;
const MAX_SPEED_KMH = 300;
const MAX_ROUTE_POINTS = 100;
const GAME_PROCESS = 'Cheapshot';
const KILLALL_BIN = process.env.GEOSHIM_KILLALL_BIN || '/usr/bin/killall';
const BOT_ROUTE_POINTS = 3000;   // bot routes follow every bend of the road
// One shared SSH connection instead of a new one per GPS step (~1/s): far lighter on Wi-Fi.
const SSH_SHARED = ['-o', 'ControlMaster=auto', '-o', 'ControlPath=~/.ssh/cm-panel-%p', '-o', 'ControlPersist=120',
                    '-o', 'ServerAliveInterval=5', '-o', 'ServerAliveCountMax=2'];
const FARM_DIR = fileURLToPath(new URL('..', import.meta.url));
const BOT_PYTHON = process.env.PLANTBOT_PYTHON ||
  [FARM_DIR + '.venv/bin/python', FARM_DIR + '../bot/.venv/bin/python'].find(p => existsSync(p)) || 'python3';
const BOT_MODES = { 'farm-auto': 'auto', 'farm-empty': 'empty', 'farm-upgrade': 'upgrade' };
const HOLD_STEAL = 'steal-hold';   // steal.py: keeps Steal pressed on the building you selected
const GO_HOME = 'go-home';         // farm.py --go-home: travel to the saved home point and stand there
const SCAN = 'scan';               // scan.py: open csx:// links, list places with faded high-level buildings
const SCAN_LINKS = fileURLToPath(new URL('./scan-links.txt', import.meta.url));   // local only (.gitignore)
const SCAN_DIR = fileURLToPath(new URL('../logs/scan/', import.meta.url));
const HOME_FILE = new URL('./home.json', import.meta.url);   // local only, never committed (.gitignore)
function readHome() {
  try { return JSON.parse(readFileSync(HOME_FILE, 'utf8')); } catch { return null; }
}
// GeoShim's "real GPS" wander while standing (JitterMetres, sigma per axis): read/written in its
// prefs file on the phone, then the tweak is told to reload them (what the geoshim CLI does).
const JITTER_PY = [
  'import ctypes, os, plistlib, sys',
  "p = '/var/jb/var/mobile/Library/Preferences/xyz.regulad.geoshim.plist'",
  "d = plistlib.load(open(p, 'rb'))",
  'if len(sys.argv) > 1:',
  "    d['JitterMetres'] = float(sys.argv[1])",
  "    open(p + '.tmp', 'wb').write(plistlib.dumps(d)); os.replace(p + '.tmp', p)",
  "    ctypes.CDLL(None).notify_post(b'xyz.regulad.geoshim/prefsChanged')",
  "print(d.get('JitterMetres', 0.6))"
].join('\n');
// The chosen jitter is remembered here (local only) and passed on every Start: `geoshim start`
// otherwise resets it to its default (0.6 m).
const SETTINGS_FILE = new URL('./settings.json', import.meta.url);
function readSettings() {
  try { return JSON.parse(readFileSync(SETTINGS_FILE, 'utf8')); } catch { return {}; }
}
function geoshimJitter(metres) {
  if (metres !== undefined) writeFileSync(SETTINGS_FILE, JSON.stringify({ ...readSettings(), jitter: metres }));
  const argv = ['/usr/bin/python3', '-c', JITTER_PY];
  if (metres !== undefined) argv.push(numeric(metres, 0, 5, 'jitter'));
  return enqueueTask(async () => {
    const r = await rawSSH(argv);
    if (r.code !== 0) throw Error('jitter: ' + (r.stderr || r.code));
    return Number(r.stdout.trim());
  });
}
let lastDryFix = null;

if (!Number.isInteger(PORT) || PORT < 1024 || PORT > 65535) throw Error('Invalid GEOSHIM_PORT');
if (!Number.isInteger(SSH_PORT) || SSH_PORT < 1 || SSH_PORT > 65535) throw Error('Invalid GEOSHIM_SSH_PORT');
if (!/^[a-zA-Z0-9_./-]+$/.test(BIN)) throw Error('Invalid GEOSHIM_BIN');
if (!/^[a-zA-Z0-9_./-]+$/.test(KILLALL_BIN)) throw Error('Invalid GEOSHIM_KILLALL_BIN');
if (TARGET && !/^[a-zA-Z0-9_.-]+@[a-zA-Z0-9_.-]+$/.test(TARGET)) throw Error('Invalid GEOSHIM_SSH_TARGET');

function quote(value) {
  return "'" + String(value).replaceAll("'", "'\\''") + "'";
}

function execute(command, args = []) {
  if (DRY_RUN) {
    if (command === 'start' || command === 'move') {
      lastDryFix = {
        latitude: Number(args[1]), longitude: Number(args[3]),
        enabled: true, continuous_mode: command === 'move'
      };
    }
    if (command === 'stop') lastDryFix = null;
    return Promise.resolve(command === 'status'
      ? JSON.stringify(lastDryFix || { enabled: false, has_coordinate: false })
      : 'DRY RUN geoshim ' + command);
  }
  if (!TARGET) return Promise.reject(Error('Set GEOSHIM_SSH_TARGET first'));
  const remoteCommand = [BIN, command, ...args].map(quote).join(' ');
  const sshArgs = ['-p', String(SSH_PORT), '-o', 'BatchMode=yes', '-o', 'ConnectTimeout=5', ...SSH_SHARED, TARGET, remoteCommand];
  return new Promise((resolve, reject) => {
    const child = spawn('ssh', sshArgs, { shell: false, windowsHide: true });
    let output = '', errors = '', timedOut = false;
    const timer = setTimeout(() => { timedOut = true; child.kill(); }, 9000);
    child.stdout.on('data', d => { output = (output + d.toString()).slice(-3000); });
    child.stderr.on('data', d => { errors = (errors + d.toString()).slice(-3000); });
    child.on('error', e => { clearTimeout(timer); reject(e); });
    child.on('close', code => {
      clearTimeout(timer);
      if (code === 0) resolve(output.trim());
      else {
        const detail = command === 'move'
          ? ' [sent speed=' + Number(args[5]).toFixed(2) +
            ' m/s (' + (Number(args[5]) * 3.6).toFixed(0) +
            ' km/h), course=' + args[7] + '°; lat/lon in local server log]'
          : '';
        if (command === 'move') {
          console.error('Rejected GeoShim move:', args.join(' '));
        }
        reject(Error(timedOut ? 'SSH timed out' :
          'geoshim/SSH failed: ' + (errors || output || code) + detail));
      }
    });
  });
}

// Serialize GPS writes: a late move must never overwrite a successful stop.
let commandQueue = Promise.resolve();
function enqueueTask(task) {
  const operation = commandQueue.catch(() => {}).then(task);
  commandQueue = operation;
  return operation;
}
function enqueue(command, args = []) {
  return enqueueTask(() => execute(command, args));
}

// The game must be terminated before real GPS is restored. If termination
// cannot be verified, leave spoofing enabled and report an error.
function rawSSH(argv) {
  if (DRY_RUN) return Promise.resolve({ code: argv.includes('-0') ? 1 : 0, stdout: '', stderr: '' });
  if (!TARGET) return Promise.reject(Error('Set GEOSHIM_SSH_TARGET first'));
  const remote = argv.map(quote).join(' ');
  return new Promise((resolve, reject) => {
    const child = spawn('ssh',
      ['-p', String(SSH_PORT), '-o', 'BatchMode=yes', '-o', 'ConnectTimeout=5', ...SSH_SHARED, TARGET, remote],
      { shell: false, windowsHide: true });
    let stdout = '', stderr = '', timedOut = false;
    const timer = setTimeout(() => { timedOut = true; child.kill(); }, 9000);
    child.stdout.on('data', v => { stdout = (stdout + v.toString()).slice(-1000); });
    child.stderr.on('data', v => { stderr = (stderr + v.toString()).slice(-1000); });
    child.on('error', e => { clearTimeout(timer); reject(e); });
    child.on('close', code => {
      clearTimeout(timer);
      if (timedOut) reject(Error('Game close verification timed out; GPS spoofing retained'));
      else resolve({ code, stdout, stderr });
    });
  });
}
async function closeGameBeforeStop() {
  const terminate = await rawSSH([KILLALL_BIN, '-9', GAME_PROCESS]);
  if (terminate.code !== 0 && terminate.code !== 1) {
    throw Error('Could not terminate Cheapshot: ' + (terminate.stderr || terminate.code));
  }
  if (!DRY_RUN) await new Promise(resolve => setTimeout(resolve, 800));
  const verify = await rawSSH([KILLALL_BIN, '-0', GAME_PROCESS]);
  if (verify.code === 0) throw Error('Cheapshot still running; GPS spoofing retained');
  if (verify.code !== 1) throw Error('Could not verify game closure; GPS spoofing retained');
}
function stopAfterGameCloses() {
  return enqueueTask(async () => {
    await closeGameBeforeStop();
    return execute('stop');
  });
}

function numeric(value, min, max, name) {
  if (typeof value !== 'number' || !Number.isFinite(value) || value < min || value > max) {
    throw Error('Invalid ' + name);
  }
  return value.toFixed(7);
}
function coord(lat, lon) {
  numeric(lat, -90, 90, 'latitude');
  numeric(lon, -180, 180, 'longitude');
  return { lat, lon };
}
function fixArgs(lat, lon, speed = 0, course = -1) {
  const latitude = numeric(lat, -90, 90, 'latitude');
  const longitude = numeric(lon, -180, 180, 'longitude');
  const velocity = numeric(speed, 0, 100, 'speed');
  // iPhone CLI accepts -1 (unknown), or a heading in [0, 360).
  // A bearing just below north can round from 359.99999999 to 360.0000000,
  // which the CLI rejects. Normalize *after* rounding too.
  if (course !== -1) numeric(course, 0, 360, 'course');
  const rounded = course === -1 ? -1 : Math.round((course % 360) * 1e7) / 1e7;
  const safeCourse = (rounded >= 360 ? 0 : rounded).toFixed(7);
  return ['-x', latitude, '-y', longitude,
          '--speed', velocity, '--course', safeCourse];
}
async function jsonBody(req) {
  if (!req.headers['content-type']?.startsWith('application/json')) throw Error('Expected JSON body');
  let value = '';
  for await (const part of req) {
    value += part.toString();
    if (value.length > 16000) throw Error('Request too large');
  }
  return JSON.parse(value);
}
function respond(res, status, body) {
  res.writeHead(status, {
    'Content-Type': 'application/json; charset=utf-8',
    'Cache-Control': 'no-store',
    'X-Content-Type-Options': 'nosniff'
  });
  res.end(JSON.stringify(body));
}

const rad = d => d * Math.PI / 180;
const deg = r => r * 180 / Math.PI;
function distanceMeters(a, b) {
  const phi1 = rad(a.lat), phi2 = rad(b.lat);
  const deltaPhi = phi2 - phi1, deltaLon = rad(b.lon - a.lon);
  const x = Math.sin(deltaPhi / 2) ** 2 +
    Math.cos(phi1) * Math.cos(phi2) * Math.sin(deltaLon / 2) ** 2;
  return 2 * EARTH_M * Math.atan2(Math.sqrt(x), Math.sqrt(Math.max(0, 1 - x)));
}
function bearing(a, b) {
  const aLat = rad(a.lat), bLat = rad(b.lat), delta = rad(b.lon - a.lon);
  const y = Math.sin(delta) * Math.cos(bLat);
  const x = Math.cos(aLat) * Math.sin(bLat) -
    Math.sin(aLat) * Math.cos(bLat) * Math.cos(delta);
  return (deg(Math.atan2(y, x)) + 360) % 360;
}
function pointBetween(a, b, f) {
  const d = distanceMeters(a, b) / EARTH_M;
  if (d < 1e-9) return { lat: a.lat + (b.lat - a.lat) * f, lon: a.lon + (b.lon - a.lon) * f };
  const sinD = Math.sin(d);
  if (Math.abs(sinD) < 1e-10) return { lat: b.lat, lon: b.lon };
  const A = Math.sin((1 - f) * d) / sinD, B = Math.sin(f * d) / sinD;
  const p1 = rad(a.lat), p2 = rad(b.lat), l1 = rad(a.lon), l2 = rad(b.lon);
  const x = A * Math.cos(p1) * Math.cos(l1) + B * Math.cos(p2) * Math.cos(l2);
  const y = A * Math.cos(p1) * Math.sin(l1) + B * Math.cos(p2) * Math.sin(l2);
  const z = A * Math.sin(p1) + B * Math.sin(p2);
  return { lat: deg(Math.atan2(z, Math.hypot(x, y))), lon: deg(Math.atan2(y, x)) };
}

let route = null;
let routeTickBusy = false;
function activeRoute() {
  return route && ['running', 'paused', 'finishing'].includes(route.state);
}
function routeSnapshot() {
  if (!route) return { state: 'idle' };
  return {
    state: route.state, lat: route.lat, lon: route.lon,
    index: route.index, total: route.points.length, points: route.points,
    speedKmh: route.speedKmh, stopOnFinish: route.stopOnFinish,
    spoofEnabled: route.spoofEnabled,
    message: route.message, source: route.source || 'user'
  };
}

// ---- Bot manager: one bot at a time, started and stopped from the page ----------------------
const bot = { child: null, mode: null, startedAt: null, log: [], position: null, enabled: null, speedRange: null };
function botLog(line) {
  for (const l of String(line).split(/\r?\n/)) {
    if (!l.trim() || l.startsWith('objc[')) continue;
    bot.log.push(l);
  }
  if (bot.log.length > 200) bot.log.splice(0, bot.log.length - 200);
}
function botRunning() { return Boolean(bot.child); }
function startBot(mode, speedRange, driveTo, driveAfterMin, stopAfterDrive, travel, homeStop, scan) {
  if (botRunning()) throw Error('A bot is already running; stop it first');
  if (!BOT_MODES[mode] && mode !== HOLD_STEAL && mode !== GO_HOME && mode !== SCAN) throw Error('Unknown bot mode');
  if (activeRoute()) throw Error('Cancel the active route first');
  const args = mode === HOLD_STEAL ? ['-u', 'steal.py']
    : mode === SCAN ? ['-u', 'scan.py']
    : ['-u', 'farm.py', '--controller', 'http://' + HOST + ':' + PORT];
  if (mode === SCAN) {
    if (!scan || typeof scan !== 'object') throw Error('Give links or an area to scan');
    if (scan.world) {
      if (typeof scan.world !== 'string' || !scan.world.split('+').every(r =>
        ['EU', 'NA', 'SA', 'AS', 'AF', 'OC', 'ALL', 'HOLIDAY'].includes(r))) throw Error('Unknown region');
      numeric(scan.minPop, 1000, 10000000, 'smallest town');
      args.push('--world', scan.world, '--min-pop', String(Math.round(scan.minPop)));
      if (scan.countries) {
        if (typeof scan.countries !== 'string' || !/^[A-Za-z]{2}(\s*,\s*[A-Za-z]{2})*$/.test(scan.countries.trim()))
          throw Error('Countries are two-letter codes, e.g. NL,BE,DE');
        args.push('--countries', scan.countries.replace(/\s/g, '').toUpperCase());
      }
      if (scan.cover !== undefined) {
        if (!['probe', 'quarter', 'half', 'full'].includes(scan.cover)) throw Error('Unknown city coverage');
        args.push('--cover', scan.cover);
      }
      if (scan.skipCountries) {
        if (typeof scan.skipCountries !== 'string' || !/^[A-Za-z]{2}(\s*,\s*[A-Za-z]{2})*$/.test(scan.skipCountries.trim()))
          throw Error('Countries to skip are two-letter codes, e.g. RU');
        args.push('--skip-countries', scan.skipCountries.replace(/\s/g, '').toUpperCase());
      }
    } else if (Array.isArray(scan.area)) {
      const [alat, alon] = scan.area;
      coord(alat, alon);
      numeric(scan.radiusKm, 0.5, 50, 'scan radius');
      args.push('--area', alat + ',' + alon, '--radius-km', String(scan.radiusKm));
    } else {
      if (typeof scan.links !== 'string' || !/lat=|\d\.\d+\s*,/.test(scan.links)) throw Error('No csx:// links or lat,lng pairs given');
      if (scan.links.length > 500000) throw Error('Too many links at once');
      writeFileSync(SCAN_LINKS, scan.links);
      args.push('--links-file', SCAN_LINKS);
    }
  }
  if (BOT_MODES[mode]) args.push('--mode', BOT_MODES[mode]);
  if (mode === GO_HOME) {
    const home = readHome();
    if (!home) throw Error('Set your home point first');
    coord(home.lat, home.lon);
    args.push('--go-home', home.lat + ',' + home.lon, '--travel', travel === 'car' ? 'car' : 'road');
    if (homeStop === true) args.push('--home-stop');
  }
  bot.speedRange = null;
  if (mode !== HOLD_STEAL && mode !== SCAN && !(mode === GO_HOME && travel === 'car') && Array.isArray(speedRange)) {
    const [lo, hi] = speedRange;
    numeric(lo, 1, 60, 'bot speed'); numeric(hi, lo, 60, 'bot speed');
    args.push('--speed-min', String(lo), '--speed-max', String(hi));
    bot.speedRange = [lo, hi];
  }
  if (BOT_MODES[mode] && Array.isArray(driveTo)) {   // once: drive there by car after driveAfterMin minutes, then farm
    const [lat, lon] = driveTo;
    numeric(lat, -90, 90, 'drive latitude'); numeric(lon, -180, 180, 'drive longitude');
    args.push('--drive-to', lat + ',' + lon);
    if (driveAfterMin !== undefined) {
      numeric(driveAfterMin, 0, 180, 'minutes before driving');
      args.push('--drive-after-min', String(driveAfterMin));
    }
    if (stopAfterDrive === true) args.push('--stop-after-drive');
  }
  const child = spawn(BOT_PYTHON, args, { cwd: FARM_DIR, shell: false, windowsHide: true });
  bot.child = child; bot.mode = mode; bot.startedAt = Date.now(); bot.log = [];
  botLog('started ' + mode + ' (' + BOT_PYTHON + ' ' + args.join(' ') + ')');
  // keep the Mac awake while the bot runs
  if (process.platform === 'darwin') spawn('caffeinate', ['-i', '-w', String(child.pid)], { stdio: 'ignore' });
  child.stdout.on('data', d => botLog(d.toString()));
  child.stderr.on('data', d => botLog(d.toString()));
  child.on('error', e => { botLog('could not start: ' + e.message); bot.child = null; });
  child.on('close', code => { botLog('bot exited (' + code + ')'); if (bot.child === child) bot.child = null; });
}
function stopBot() {
  const child = bot.child;
  if (!child) return Promise.resolve();
  botLog('stopping…');
  child.kill('SIGINT');   // the bot stops walking and leaves the player standing where it is
  return new Promise(resolve => {
    const hard = setTimeout(() => { child.kill('SIGKILL'); }, 10000);
    child.on('close', () => { clearTimeout(hard); resolve(); });
  });
}
// The real position, for the map while a bot stands still (upgrading) or after it stopped.
async function pollPosition() {
  if (!botRunning() || activeRoute()) return;
  try {
    const st = JSON.parse(await enqueue('status', ['--json']));
    bot.enabled = Boolean(st.enabled);
    if (st.has_coordinate) bot.position = { lat: st.latitude, lon: st.longitude };
  } catch { /* phone unreachable: the bot reports that itself */ }
}
setInterval(() => { void pollPosition(); }, 3000);
function stepPosition(r, metres) {
  let heading = -1;
  while (metres > 0 && r.index < r.points.length) {
    const from = { lat: r.lat, lon: r.lon };
    const target = r.points[r.index];
    const dist = distanceMeters(from, target);
    if (dist < 0.01) {
      r.lat = target.lat;
      r.lon = target.lon;
      r.index++;
      continue;
    }
    heading = bearing(from, target);
    if (dist <= metres) {
      r.lat = target.lat;
      r.lon = target.lon;
      r.index++;
      metres -= dist;
    } else {
      const p = pointBetween(from, target, metres / dist);
      r.lat = p.lat;
      r.lon = p.lon;
      metres = 0;
    }
  }
  return heading;
}
// Pins followed by the user drive like a car: speed up from a stop, hold a speed that drifts a
// little around the chosen one, brake before sharp turns at pins and to a stop at the last pin.
const DRIVE_BRAKE = 2.0;          // m/s^2, gentle braking
const DRIVE_LOOKAHEAD_M = 400;
function turnSpeed(r, i, from, setMs) {
  // speed allowed through pin i (m/s): the sharper the turn there, the slower; 0 at the last pin
  if (i >= r.points.length - 1) return 0;
  const a = bearing(from, r.points[i]), b = bearing(r.points[i], r.points[i + 1]);
  const turn = Math.abs(((b - a + 540) % 360) - 180);
  if (turn < 20) return setMs;
  return Math.max(8 / 3.6, setMs * Math.max(0.2, 1 - turn / 120));
}
function driveSpeed(r, dt) {
  const d = r.drive, setMs = d.set / 3.6;
  d.hold -= dt;
  if (d.hold <= 0) { d.factor = 0.88 + Math.random() * 0.2; d.hold = 15 + Math.random() * 30; }
  let allow = setMs * d.factor;
  let from = { lat: r.lat, lon: r.lon }, along = 0;
  for (let i = r.index; i < r.points.length && along < DRIVE_LOOKAHEAD_M; i++) {
    along += distanceMeters(from, r.points[i]);
    const vt = turnSpeed(r, i, from, setMs);
    allow = Math.min(allow, Math.sqrt(vt * vt + 2 * DRIVE_BRAKE * along));
    from = r.points[i];
  }
  const v = r.speedKmh / 3.6;
  const next = v < allow ? Math.min(allow, v + d.accel * dt) : Math.max(allow, v - 1.5 * DRIVE_BRAKE * dt);
  r.speedKmh = next * 3.6;
  // never stall short of the last pin
  return Math.max((v + next) / 2, 1.5) * dt;
}
async function routeTick() {
  const r = route;
  if (routeTickBusy || !r || r.state !== 'running') return;
  routeTickBusy = true;
  try {
    const now = Date.now();
    const dt = Math.max(0, Math.min((now - r.lastAt) / 1000, 2));
    r.lastAt = now;
    const before = { lat: r.lat, lon: r.lon, index: r.index };
    if (r.cruise) {   // cycling-like: hold a speed 20-60 s, then ease to another in the range
      const c = r.cruise;
      c.hold -= dt;
      if (c.hold <= 0) {
        c.target = c.lo + Math.random() * (c.hi - c.lo);
        c.hold = 20 + Math.random() * 40;
      }
      r.speedKmh += Math.max(-0.5 * dt, Math.min(0.5 * dt, c.target - r.speedKmh));
    }
    const course = stepPosition(r, r.drive ? driveSpeed(r, dt) : (r.speedKmh / 3.6) * dt);
    // State may have changed while waiting for the previous SSH operation.
    if (r.state !== 'running') return;
    try {
      await enqueue('move', fixArgs(r.lat, r.lon, r.speedKmh / 3.6, course));
      r.failures = 0;
    } catch (err) {
      // A bot walk survives short Wi-Fi drops: go back to the last point the phone received and
      // retry on the next tick (a normal-sized step, capped at 2 s of walking); give up after ~20 s.
      if (r.source === 'bot' && (r.failures = (r.failures || 0) + 1) < 20) {
        Object.assign(r, before);
        r.message = 'Phone not answering, retrying (' + r.failures + ')...';
        return;
      }
      throw err;
    }
    if (r.state !== 'running') return;
    if (r.index >= r.points.length) {
      r.state = 'finishing';
      r.message = 'All pins reached. Closing Cheapshot before restoring GPS...';
      await enqueue('move', fixArgs(r.lat, r.lon, 0, -1));
      if (r.stopOnFinish) {
        await stopAfterGameCloses();
        r.spoofEnabled = false;
        r.message = 'Cheapshot closed; GPS spoofing disabled.';
      } else {
        r.message = 'All pins reached; spoofing remains active.';
      }
      r.state = 'completed';
    }
  } catch (err) {
    r.state = 'error';
    r.message = 'Route stopped after a rejected move: ' + String(err.message || err) +
      '. GPS spoofing remains enabled; use Stop to close Cheapshot before restoring GPS.';
  } finally {
    routeTickBusy = false;
  }
}
setInterval(() => { void routeTick(); }, 900);

http.createServer(async (req, res) => {
  try {
    const origin = req.headers.origin;
    if (origin && origin !== 'http://' + HOST + ':' + PORT &&
        origin !== 'http://localhost:' + PORT) {
      return respond(res, 403, { error: 'Origin denied' });
    }
    const path = new URL(req.url || '/', 'http://' + HOST + ':' + PORT).pathname;
    if (req.method === 'GET' && path === '/') {
      res.writeHead(200, { 'Content-Type': 'text/html; charset=utf-8', 'Cache-Control': 'no-store' });
      return res.end(await readFile(PAGE));
    }
    if (req.method === 'GET' && path.startsWith('/scan/world/')) {   // the world scan's report and pictures
      const file = path.slice('/scan/world/'.length);
      const full = SCAN_DIR + 'world/' + file;
      if (!/^[\w-]+\.(html|jpg)$/.test(file) || !existsSync(full)) return respond(res, 404, { error: 'No world scan report yet' });
      res.writeHead(200, { 'Content-Type': file.endsWith('.html') ? 'text/html; charset=utf-8' : 'image/jpeg',
                           'Cache-Control': 'no-store' });
      return res.end(await readFile(full));
    }
    if (req.method === 'GET' && path.startsWith('/scan/latest/')) {   // the newest scan's report and pictures
      const file = path.slice('/scan/latest/'.length);
      const runs = existsSync(SCAN_DIR) ? readdirSync(SCAN_DIR).filter(d => /^\d{8}-\d{6}$/.test(d)).sort() : [];
      if (!runs.length || !/^[\w-]+\.(html|jpg)$/.test(file)) return respond(res, 404, { error: 'No scan report' });
      const full = SCAN_DIR + runs[runs.length - 1] + '/' + file;
      if (!existsSync(full)) return respond(res, 404, { error: 'No scan report yet' });
      res.writeHead(200, { 'Content-Type': file.endsWith('.html') ? 'text/html; charset=utf-8' : 'image/jpeg',
                           'Cache-Control': 'no-store' });
      return res.end(await readFile(full));
    }
    if (req.method === 'GET' && path === '/api/health') {
      return respond(res, 200, { dryRun: DRY_RUN, configured: DRY_RUN || Boolean(TARGET) });
    }
    if (req.method === 'GET' && path === '/api/status') {
      return respond(res, 200, { status: JSON.parse(await enqueue('status', ['--json'])) });
    }
    if (req.method === 'GET' && path === '/api/route/status') {
      return respond(res, 200, { route: routeSnapshot() });
    }
    if (req.method === 'POST' && path === '/api/stop') {
      await stopBot();
      if (activeRoute()) { route.state = 'cancelled'; route.message = 'Session stopped manually.'; }
      const output = await stopAfterGameCloses();
      if (route) route.spoofEnabled = false;
      return respond(res, 200, { ok: true, output });
    }
    const fromBot = req.headers['x-plant-bot'] === '1';
    if (req.method === 'GET' && path === '/api/bot/status') {
      return respond(res, 200, {
        running: botRunning(), mode: bot.mode, startedAt: bot.startedAt,
        position: bot.position, enabled: bot.enabled, log: bot.log.slice(-40), speedRange: bot.speedRange,
        modes: [...Object.keys(BOT_MODES), HOLD_STEAL, GO_HOME, SCAN]
      });
    }
    if (req.method === 'POST' && path === '/api/bot/start') {
      const body = await jsonBody(req);
      startBot(body.mode, body.speedRange, body.driveTo, body.driveAfterMin, body.stopAfterDrive,
               body.travel, body.homeStop, body.scan);
      return respond(res, 200, { ok: true });
    }
    if (req.method === 'GET' && path === '/api/home') {
      return respond(res, 200, { ok: true, home: readHome() });
    }
    if (req.method === 'POST' && path === '/api/home') {
      const body = await jsonBody(req);
      const home = coord(body.lat, body.lon);
      writeFileSync(HOME_FILE, JSON.stringify(home));
      return respond(res, 200, { ok: true, home });
    }
    if (req.method === 'GET' && path === '/api/jitter') {
      return respond(res, 200, { ok: true, metres: await geoshimJitter() });
    }
    if (req.method === 'POST' && path === '/api/jitter') {
      const body = await jsonBody(req);
      return respond(res, 200, { ok: true, metres: await geoshimJitter(body.metres) });
    }
    if (req.method === 'POST' && path === '/api/bot/stop') {
      await stopBot();
      return respond(res, 200, { ok: true });
    }
    if (botRunning() && !fromBot && req.method === 'POST' &&
        ['/api/start', '/api/move', '/api/route/start', '/api/route/pause',
         '/api/route/resume', '/api/route/cancel'].includes(path)) {
      throw Error('A bot is running; stop it in the Bots panel first');
    }
    if (req.method === 'POST' && path === '/api/route/start') {
      if (activeRoute()) throw Error('Cancel the active route first');
      const body = await jsonBody(req);
      const maxPoints = fromBot ? BOT_ROUTE_POINTS : MAX_ROUTE_POINTS;
      if (!Array.isArray(body.points) || body.points.length < 1 || body.points.length > maxPoints) {
        throw Error('Route must contain 1 to ' + maxPoints + ' pins');
      }
      if (typeof body.stopOnFinish !== 'boolean') throw Error('Invalid stopOnFinish');
      const points = body.points.map(p => coord(p.lat, p.lon));
      numeric(body.speedKmh, 1, MAX_SPEED_KMH, 'route speed');
      let cruise = null;
      if (Array.isArray(body.speedRange)) {
        const [lo, hi] = body.speedRange;
        numeric(lo, 1, MAX_SPEED_KMH, 'speed range'); numeric(hi, lo, MAX_SPEED_KMH, 'speed range');
        cruise = { lo, hi, target: 0, hold: 0 };
        body.speedKmh = lo + Math.random() * (hi - lo);
        cruise.target = body.speedKmh; cruise.hold = 20 + Math.random() * 40;
      }
      const start = coord(body.lat, body.lon);
      route = {
        state: 'running', lat: start.lat, lon: start.lon, index: 0,
        points, speedKmh: body.speedKmh, stopOnFinish: body.stopOnFinish,
        spoofEnabled: true, message: fromBot ? 'Bot walking to its next spot...' : 'Following pins...',
        lastAt: Date.now(), source: fromBot ? 'bot' : 'user', cruise,
        // user routes drive like a car (see driveSpeed); bot walks keep their own cruise
        drive: !fromBot && !cruise
          ? { set: body.speedKmh, factor: 1, hold: 15 + Math.random() * 30, accel: 1.2 + Math.random() * 1.0 }
          : null
      };
      if (route.drive) route.speedKmh = 0;
      return respond(res, 200, { ok: true, route: routeSnapshot() });
    }
    if (req.method === 'POST' && (path === '/api/route/pause' || path === '/api/route/resume' || path === '/api/route/cancel')) {
      if (!route || !['running', 'paused'].includes(route.state)) throw Error('No pausable/cancellable route');
      if (path === '/api/route/pause') {
        route.state = 'paused'; route.message = 'Route paused.';
        await enqueue('move', fixArgs(route.lat, route.lon, 0, -1));
      } else if (path === '/api/route/resume') {
        route.state = 'running'; route.lastAt = Date.now(); route.message = 'Following pins...';
      } else {
        route.state = 'cancelled'; route.message = 'Route cancelled; spoofing is still enabled.';
        await enqueue('move', fixArgs(route.lat, route.lon, 0, -1));
      }
      return respond(res, 200, { ok: true, route: routeSnapshot() });
    }
    if (req.method === 'POST' && (path === '/api/start' || path === '/api/move')) {
      if (activeRoute()) throw Error('Autopilot is active; cancel route first');
      const body = await jsonBody(req);
      const xy = coord(body.lat, body.lon);
      const args = path === '/api/start'
        ? ['-x', numeric(xy.lat, -90, 90, 'latitude'), '-y', numeric(xy.lon, -180, 180, 'longitude'),
           ...(readSettings().jitter !== undefined ? ['--jitter', numeric(readSettings().jitter, 0, 5, 'jitter')] : [])]
        : fixArgs(xy.lat, xy.lon, body.speed ?? 0, body.course ?? -1);
      return respond(res, 200, {
        ok: true,
        output: await enqueue(path === '/api/start' ? 'start' : 'move', args)
      });
    }
    return respond(res, 404, { error: 'Not found' });
  } catch (err) {
    return respond(res, 400, { error: String(err.message || err) });
  }
}).listen(PORT, HOST, () => {
  console.log('GeoShim Controller: http://' + HOST + ':' + PORT);
  console.log(DRY_RUN ? 'DRY RUN, no phone commands.' : 'SSH target: ' + (TARGET || 'NOT SET'));
});
