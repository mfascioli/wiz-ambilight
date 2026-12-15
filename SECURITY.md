# Security

What runs on your machine, what the code touches, what the panel guarantees,
and what none of it can promise. This is the user-facing summary; keep it in
step with the code. The [architecture diagram](docs/architecture.svg) shows
the same model visually, including the trust boundaries.

## Trust model

Four pieces run as you, none of them as root:

| Piece | Runs as | Reaches |
| --- | --- | --- |
| `mpv_ambilight.py` | a normal process | UDP `38899` to bulb IPs, LAN broadcast, loopback HTTP for the panel |
| `lua/wiz_ambilight.lua` | inside mpv | reads frames, writes one JSON state file |
| the web panel (`webui.py`) | a normal process | `127.0.0.1` only; spawns the sync as a child |
| the `contrib/` sidecars (`screen-analyzer.py`, `portal-helper.py`, `audio-analyzer.py`) | only when you launch them | capture the local screen/system audio and write small JSON level/zone files in the runtime dir; no network |

The only persistent install is `--install-script`, which **copies** the Lua
file into mpv's scripts folder (`~/.config/mpv/scripts/`, or
`%APPDATA%\mpv\scripts` on Windows), so it loads on every mpv start. Nothing
downloads code, and no installer fetches anything at all.

## What the code touches

- **Network.** UDP `38899` to the bulbs, broadcast on the LAN for discovery,
  an optional `/24` sweep when you press **Scan network**, and loopback HTTP
  for the panel. There is no HTTP client, no DNS lookup, no account, no
  telemetry and no update check — the Python standard library imports no
  outbound HTTP module. **The sync process never listens**: it creates an
  unbound UDP socket, which the kernel assigns an ephemeral local port, and
  only sends on it (discovery and direct control read replies with short
  timeouts). It does not call `bind`, `listen` or `accept`.
- **Optional lux bridge.** `contrib/lux-bridge.py` is separate from the sync
  and the panel: nothing imports it, starts it or enables it by default. When
  you run it, it is the only process here that listens beyond loopback, on
  `0.0.0.0:8766`, with a 512-byte body cap, no outbound requests, and one
  write: `lux.json` replaced atomically at `0600` (a protected DACL on
  Windows, see below). A reading can only change
  Auto Lux's brightness. The `contrib/esp32-lux/` sketch runs on the sensor
  board, not on the host, and only posts to the bridge. Set `WIZ_LUX_TOKEN` /
  `--token` to require the `X-Lux-Token` header, or `--host 127.0.0.1` to keep
  it local; there is no TLS.
- **Processes.** The panel starts the sync with `subprocess.Popen(argv, ...)`,
  no shell and no string interpolation, in its own session. Stopping it sends
  `SIGTERM` to the process group when `os.killpg` exists and falls back to
  `terminate()`/`kill()` where it does not, waiting 4 s before the hard stop.
  After a panel restart, a PID file is adopted only if `/proc/<pid>/cmdline`
  (Linux), `ps -p <pid> -o command=` (macOS/BSD) or, on Windows, the target's
  own process parameters read through the Win32 API (no shell) contain both
  this script and `mpv_ambilight`; when the command line cannot be read, the
  panel refuses to adopt. The file picker uses `osascript` (macOS), `zenity`
  and `kdialog` with an argument list and a 120 s timeout, or the native
  Windows common dialog (`GetOpenFileNameW`, no subprocess) on Windows; when
  none is available it returns an empty path and the manual **Video file**
  field stays the way to choose a file.
- **Audio.** `beat` and `vu` analyse the audio mpv is already decoding. The
  Lua script appends three labelled `lavfi` stages to mpv's audio filter chain
  only while one of those modes is selected: `astats` for the overall levels,
  a per-band filter bank for the configured EQ, and `anull` as a removable
  tail. The bank filters a copy of the mix with each band's shape (bell, band
  pass, low/high pass, notch or flat), merges the untouched stereo pair back as
  the last two channels and reads every band with `astats`; `pan` then selects
  only the original pair. The audio mpv plays is therefore unchanged. Configs
  without an EQ keep the older `acrossover`/`amerge` graph, which recombines the
  slices and adds an all-pass phase shift. It reads the levels from
  `af-metadata` and removes all three labels on exit. It never opens a
  microphone, a capture device or a file and never adds a dependency. With any
  other reaction the audio chain is untouched. System-audio capture exists
  only as the separate `contrib/audio-analyzer.py` process below, never
  inside mpv or the Lua script.
- **Screen and system-audio sidecars.** `contrib/screen-analyzer.py` (and
  its `contrib/portal-helper.py` child for generic Wayland) and
  `contrib/audio-analyzer.py` are standalone processes you launch
  yourself; nothing in the sync, the panel or the Lua script starts them.
  When run, they capture the local screen or the machine's own audio
  output and write only JSON zone colours / dB levels to
  `visual-signal.json` / `audio-signal.json` in the runtime directory —
  no frame and no audio samples ever leave the machine, and the sidecars
  open no network connection at all (only local subprocesses such as
  `grim`, `ffmpeg` or `parec`, and local X11/D-Bus/PipeWire sockets where
  applicable). Every subprocess runs with an argv list and no shell. The
  portal restore token lives in a `0600` file in the runtime directory,
  persists between runs by design (so a session resumes without
  re-picking), and is never passed in argv or printed. The sync reads these files
  only when you select the screen/system source; a dead sidecar reads as
  an invalid signal, never as a crash. Pillow is an optional, lazily
  detected import confined to the Windows ImageGrab route of the screen
  sidecar; PyAudioWPatch likewise only on its Windows audio route.
- **Files written.** The state file (`state-<pid>.json` in launch mode,
  `state.json` in attach), `stats-<pid>.json` and `control.json` under
  `$XDG_RUNTIME_DIR/wiz-ambilight/` (`/tmp` fallback on Linux/macOS,
  `%LOCALAPPDATA%/wiz-ambilight` on Windows), the optional `lux.json`
  written by the bridge beside them, `visual-signal.json` /
  `audio-signal.json` written by the sidecars only while they run, the
  portal `portal-token.json` (`0600`, persists between helper runs by
  design), the `gui-daemon.json` PID file,
  `lights.json` and `scenes.json` in the platform config directory
  (`~/.config/wiz-ambilight/` on Linux/macOS, `%APPDATA%/wiz-ambilight/` on
  Windows), and the Lua copy in mpv's scripts folder. On Linux/macOS the
  runtime directory is `0700` and those files are `0600`. Windows has no
  mode bits, so the same guarantee is a protected DACL — see
  [Windows private files](#windows-private-files) below. Nothing else is
  created, renamed or deleted.

## Exposed interfaces

Every surface is listed here; if it is not in this table, it does not exist.

| Surface | When | Why it exists | Mitigation |
| --- | --- | --- | --- |
| `127.0.0.1:8765` TCP | only with `--gui` | serve the local panel | loopback bind, Host/Origin checks, per-run token, strict CSP |
| `0.0.0.0:8766` TCP | only while `contrib/lux-bridge.py` runs | receive a sensor reading from the ESP32 | 512-byte body cap, optional `X-Lux-Token`, writes only `lux.json`; `--host 127.0.0.1` keeps it local |
| ephemeral UDP source port | during sync, discovery and direct control | send `setPilot`/`getPilot`/`getPower` and read replies | not a service, no `listen`/`accept`, short timeouts, no `bind` to a public interface |
| the state file (`state-<pid>.json` launch, `state.json` attach), `control.json` | during sync | hand zone colors, mpv's pid and the optional audio levels from mpv to Python | runtime dir `0700` / protected DACL on Windows |
| `stats-<pid>.json` | during sync, once a second | let the panel graph capture rate and real UDP traffic | runtime dir `0700` / protected DACL, removed on exit, ignored when older than 6 s or owned by another PID |
| `lights.json`, `scenes.json` | panel | names, zones, rooms, saved colors and saved looks | files `0600` / protected DACL; values range-checked |
| `visual-signal.json`, `audio-signal.json` | only while a `contrib/` sidecar runs | hand screen zones / system-audio levels from the sidecar to the sync | runtime dir `0700` / protected DACL; read only when that source is selected; stale (`ttl_s` vs mtime) or invalid reads as absent |
| `portal-token.json` | persists between portal-helper runs by design | resume a ScreenCast session without re-picking | `0600`, atomic replace, never logged and never passed in argv |

There is no inbound TCP service other than the optional panel (loopback
only) and the optional lux bridge (bind it to `127.0.0.1` with `--host`
to keep it loopback; see above), no UDP listener started by design, and
no internet endpoint.

## Windows private files

Windows ignores the POSIX mode bits, so `platform_acl.py` (standard
library `ctypes` only, imported lazily and never used on Linux/macOS)
establishes the equivalent guarantee with real DACLs:

- **Principals.** Exactly three SIDs get FullControl: your user SID
  (read from the process token, never a username), `NT
  AUTHORITY\SYSTEM` and `BUILTIN\Administrators`. Local administrators
  keep access — a DACL cannot protect against them, and this is not
  claimed to. Everyone, Authenticated Users, BUILTIN\Users, INTERACTIVE
  and ANONYMOUS get nothing.
- **Protected DACLs.** The DACL is marked protected, so a broad parent
  (`%APPDATA%`, `%LOCALAPPDATA%`, `%TEMP%`) can never re-add ACEs. Only
  the application leaf directories (`%APPDATA%\wiz-ambilight`,
  `%LOCALAPPDATA%\wiz-ambilight`, or the XDG equivalents) are ever
  secured; parents are never modified, and nothing is recursive.
  Ownership and the SACL are preserved, no privilege or elevation is
  requested, and a directory or file owned by another account is
  refused rather than taken over.
- **Private from the first byte.** Python-written files (`lights.json`,
  `scenes.json`, `mix.json`, `gui-daemon.json`, `control.json`,
  `lux.json`) are created through `CreateFileW` with the restrictive
  descriptor already applied, verified before any data is written, and
  only then installed by `os.replace` — which carries the temporary
  file's DACL onto the destination. The once-a-second stats writer
  relies on the already-verified runtime directory instead of
  re-securing every tick. Existing files are tightened at startup;
  one that is already privately protected (even user-only) is left
  exactly as it is.
- **Lua state files.** Stock Lua cannot set a DACL, so launch/attach
  refuse a state path whose directory is not already private (or inside
  a verified application directory) instead of letting mpv write state
  somewhere readable. There is no bypass flag.
- **Custom paths.** `WIZ_AMBILIGHT_GUI_CONFIG`,
  `WIZ_AMBILIGHT_SCENES_CONFIG` and the lux bridge `--path` get a
  file-level DACL without touching the parent directory; a missing
  parent is created only as a single protected leaf.
- **Fail closed.** Symlinks, junctions and other reparse points,
  network shares and filesystems without ACL support (FAT32/exFAT) are
  refused with an error naming the path, never silently followed or
  downgraded to inherited permissions. What is *not* verified: a
  redirected `%LOCALAPPDATA%` is resolved before use, but a state
  directory the user points at through a junction is refused;
  cross-account read denial is asserted by DACL inspection in tests,
  not by logging in as a second user.

## Panel guarantees

- **Loopback only.** `ThreadingHTTPServer` bound to `127.0.0.1`; it refuses to
  start if the port is taken instead of falling back to a public interface.
- **Host and Origin checked.** Requests whose `Host` is not
  `127.0.0.1`/`localhost`/`[::1]` are rejected, and a browser `Origin` that is
  not the panel itself is refused — both block DNS-rebinding tricks.
- **Per-run token.** `secrets.token_urlsafe(24)`, embedded in the page, sent
  as `X-Wiz-Token` and compared with `secrets.compare_digest`. Another site
  cannot read it, and JSON cross-origin POSTs need a preflight the panel does
  not allow.
- **Strict headers.** CSP `default-src 'none'` plus only its own script, style,
  font and connect sources, `base-uri 'none'`, `form-action 'none'`,
  `frame-ancestors 'none'`, `X-Frame-Options: DENY`, `nosniff`, no referrer,
  `no-store`, and permissions for camera, microphone and geolocation denied.
- **No shell, no option smuggling.** A video path that starts with `-` is
  rejected, so it can never become an mpv option such as `--script=`.
- **Scoped actions.** Identify, power and direct control only accept bulbs the
  panel already knows about. Colors, temperatures, scene ids and speeds are
  range-checked, and saved scenes ignore unknown addresses.

## Provenance

`mpv_ambilight.py`, `webui.py`, `paths.py`, `platform_acl.py` (Windows
DACLs), `director.py`, `lua/wiz_ambilight.lua`, `web/`, `tests/`,
the `contrib/` sidecars and bridges, and
the `assets/` generators are ours. `upstream/` is
[wiz-hack](https://github.com/myselfshravan/wiz-hack) (MIT), kept for reference
and never imported. The white-LED mapping and the `getPower`/`pc` metering
follow [cB-Sigma/wiz](https://github.com/cB-Sigma/wiz) by Abhinav Gautam
(Apache-2.0); no code was copied, only the protocol behaviour. `web/fonts/Merriweather-Bold.ttf` is SIL OFL;
`assets/banner-fonts/` (Fira Sans Condensed, SIL OFL) is used by
`assets/banner.py` only and is never served by the panel. mpv is not bundled.

## How it was written

Most of the code was generated with **DeepSeek V4.1 Flash Free** in OpenCode.
No other model or tool is claimed for this repository.

## Review status (2026-12-09)

A static read of `mpv_ambilight.py`, `webui.py` and the Lua script for this
documentation pass confirmed the behaviour above: no outbound HTTP, no shell
string execution, Host/Origin/token checks present, private file modes
(protected DACLs on Windows), and
`--install-script` copying rather than executing. That is a code read, not an
audit.

Since the 2026-11-18 pass, the Windows surface has been implemented and
tested rather than merely documented: DACL-based private files
(`platform_acl.py`, with tests that inspect real DACLs), PID adoption from
the process command line, the native file picker, the `--diagnose`
transport measurement, and a CI matrix covering Linux, macOS and Windows.
The full suite passes on the maintainer's Windows machine and on the
Ubuntu/Windows/macOS CI legs that have completed; the macOS 3.11 CI leg was
still queued when this was written and is recorded as pending below, not as
passed.

Two weaknesses found in the 1.5.0 read were fixed in 1.6.0:

- **PID adoption without `/proc`.** The panel now verifies the process command
  line through `/proc` or `ps`; when neither exists it refuses to adopt. A
  stale `gui-daemon.json` can no longer make **Stop** signal a foreign PID.
  (Windows gained its own command-line source in Stage 4.5 — see
  [Processes](#what-the-code-touches).)
- **`os.killpg` is POSIX-only.** The stop path uses `os.killpg` only when the
  function exists, then falls back to `terminate()`/`kill()`, so Windows no
  longer raises `AttributeError` instead of stopping the child.

What has **not** been done:

- no completed antivirus scan of a release archive yet (see
  [Release scans](#release-scans) below);
- no fuzzing of the UDP parsers or of the panel's JSON bodies;
- no test against a physical sensor or ESP32: the bridge, the parser and the
  Auto Lux fallback are covered by unit tests, the sketch is not;
- the full suite on the maintainer's CachyOS machine ran green on
  2026-12-09 (505 tests, 29 skipped, Python 3.14.10; `py_compile`, the Lua
  loadfile check and `node --check web/app.js` also pass);
- pending cross-platform validations, recorded as not yet verified: the
  macOS 3.11 CI leg (queued at the time of writing), a real-mpv end-to-end
  run on Windows, the native file picker driven interactively, and a
  `--diagnose` run against physical bulbs.

### Release scans

Every release archive is scanned before the release tag is published, and
the run is recorded here with its date — only what was actually run:

1. Build the candidate archive from the exact tree to be tagged:
   `git archive --format=zip --output wiz-ambilight-<version>.zip <commit>`.
   Releases carry no attached assets today (the GitHub source archive of
   the tag is the release), so the scanned zip stands in for it.
2. Scan it with an active antivirus on a host where the scanner really
   runs, e.g. Microsoft Defender:
   `MpCmdRun.exe -Scan -ScanType 3 -File wiz-ambilight-<version>.zip`.
3. Record the date, archive, tool and outcome in the table below. A scan
   that could not run is recorded as such, never as clean.

| Date | Archive | Tool | Result |
| --- | --- | --- | --- |
| 2026-12-09 | candidate archive of `65984df` (8,273,639 bytes) | Microsoft Defender (`MpCmdRun`) | **Could not run on this host** — `0x800106ba` (RPC server unavailable; no working Defender service here). Rerun required on a host with an active scanner before the next release is tagged. |

## Limits

- **The WiZ local API is unauthenticated.** Anyone on the same LAN can drive
  the bulbs, and a spoofed reply is indistinguishable from a real one. The
  panel's token protects the panel from other origins, not the bulbs from your
  network. Discovery and `getPilot` replies are keyed by source address but not
  restricted to the local subnet, so a host on the LAN can advertise a fake
  bulb entry; the next command to it is still just UDP.
- **Plain UDP, no encryption.** Colors are readable on the LAN by design; a
  VPN or a guest network with client isolation changes what is reachable, not
  what is protected.
- **The panel is a local service.** It trusts everything that can connect to
  `127.0.0.1` with the token; it is not hardened against a compromised local
  account.
- **The lux bridge is optional and unauthenticated by default.** It listens on
  `0.0.0.0:8766` only while you run it, and any LAN host that reaches the port
  can post a reading. That changes only Auto Lux's brightness. Set
  `WIZ_LUX_TOKEN` to require the header; the token itself is sent in clear
  text, so keep the bridge on a trusted network.

## Reporting

Open an issue at
[github.com/mfascioli/wiz-ambilight/issues](https://github.com/mfascioli/wiz-ambilight/issues)
with the version (`./mpv_ambilight.py --version`), the panel's **Activity**
log and the exact steps. There is no bounty.
