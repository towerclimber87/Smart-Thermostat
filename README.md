# Smart Thermostat Native

This package removes Chromium from the touchscreen UI and replaces it with a native PyQt5 appliance client. The local Python backend is still used for thermostat safety logic, relay control, Home Assistant proxy calls, config import/export, hardware info, history, reboot, and update handling.

The package intentionally does not include the old `public/` web UI or the old Tkinter native file.

## Important security note

`data/panel-config.json` may contain your Home Assistant URL, long-lived access token, and an OpenAI API key when the direct cinematic voice is enabled. Do not push this repository to a public GitHub repo with real panel data inside `data/`.

## Install or update on the Pi

From the repo folder:

```bash
cd ~/Smart-Thermostat-Development
chmod +x scripts/*.sh scripts/jarvis-console.py
sudo ./scripts/install-native.sh
```

The installer:

- installs the native Qt/X dependencies,
- writes `/etc/X11/Xwrapper.config`,
- disables old Chromium/web kiosk services if present,
- disables `getty@tty1.service` so the native UI owns the touchscreen terminal,
- installs `smart-thermostat-backend.service`,
- installs `smart-thermostat-native.service`,
- starts the backend and native UI.

The native UI service launches X directly with `xinit` on `tty1`. This avoids the earlier issue where `startx` stayed running but the screen remained on the terminal.

## Services

- `smart-thermostat-backend.service` runs `server.py` on `0.0.0.0:8080` so Home Assistant can reach it from the LAN.
- `smart-thermostat-native.service` launches the Qt full-screen UI through X on `tty1`.
- `avahi-daemon.service` advertises `_iha-thermostat._tcp.local` for Home Assistant discovery.
- Discovery IDs now prefer the physical Raspberry Pi serial or a non-loopback MAC address before `/etc/machine-id`, so cloned SD cards do not show up as the same Home Assistant device.

## Camera (17.52)

**Comfort Setup → Features → Camera** enables an optional top navigation tab.
Choose the Home Assistant camera entities (up to 30), assign their numbered
display positions, select **2, 4, 6, 8 or
10 cameras per page**, and press **Save Camera Settings**, pinned at the top of
the Camera editor above its scrolling content. The tab is hidden when disabled.
The same PIN-protected Camera configuration opens from the adjustment-sliders
icon on the Camera tab, including a small overlay icon in manual fullscreen
views. Automatic triggered fullscreen views remain free of overlay controls. The editor reads the saved backend configuration when opened
and verifies the persisted settings before reporting success. The grid fits the available touchscreen area without cropping
camera images, and the previous/next arrows only appear when the corresponding
page exists. If only one camera is assigned, Camera opens directly in
fullscreen with no navigation bar or return button; tap the image to go back
to the previous tab. With multiple cameras, tap any tile to expand it, then
tap the fullscreen image again to restore the same grid page. Only the
visible camera refreshes in fullscreen.

With the existing Audio Settings Auto-Navigate option enabled, manual Camera
views use three times the normal two-minute inactivity interval (six minutes).
Touching the screen resets inactivity. The existing automatic destination
(Audio when music is playing, Thermostat otherwise) is unchanged. Trigger
timeouts and screen sleep settings are independent of this interval.

Like Motorized Screen v1.0.177, camera playback uses the connected Home
Assistant server's authenticated `/api/camera_proxy/<entity_id>` snapshots
through a local-only panel backend endpoint. Each visible camera is eligible
for a fresh snapshot once per second; slower/failed requests never pile up.
Four concurrent camera transfers at most, bounded image input, off-thread
tile-sized image decoding, and no image cache on disk keep the native UI and
persistent storage lightweight. Off-page cameras stop refreshing, and leaving
Camera releases the image buffers and stops issuing snapshots. Actual update
cadence depends on Home Assistant and camera latency; it is not a video stream.

**Enable camera view trigger** is optional. Pick up to 16 HA entities, then
choose a state for each (e.g. On for a binary sensor or Any change for a doorbell
event). The entries are OR conditions: a new matching state change on any
one opens the same one or two chosen trigger cameras. A single trigger camera
uses the entire screen; tap it to return. Two cameras use the grid and support
the same tap-to-expand/tap-to-restore behavior.
The timeout is 5–300
seconds (default 30). A new matching event restarts the timeout without
forgetting the original tab; after timeout the previous tab/page returns.
Manually navigating away cancels the temporary view. The state monitor reads
only the selected entries in one HA template request on a nominal one-second
interval; initial/reconnected states establish a baseline rather than firing.
Very brief state pulses between polls may be missed, so a persistent binary
sensor or HA event/input_button timestamp is recommended for momentary triggers.

Camera is disabled by default. When enabled, manual Camera navigation and
automatic camera triggers remain available in Kid Mode without relaxing any
Kid Mode controls. Web UI maintenance still pauses automatic camera triggers.
Configured camera triggers now take visual priority over JARVIS: the trigger
monitor remains active while the assistant screen is showing. A matching event
dismisses that animation and displays the configured camera(s) for their full
timeout. Assistant status updates cannot obscure the triggered view, and an
overlapping request is not replayed after the camera closes. Assistant backend
commands and spoken audio continue unchanged; new requests after the trigger
operate normally. Manually selected camera views also retain visual priority
over JARVIS notifications. A configured camera trigger can interrupt either
gallery and restores its exact slideshow session when the camera ends.
Images and trigger polling are suspended when screen protection, sleep, alarm,
or a settings modal takes priority; temporary views do not wake an explicitly
sleeping panel.
Manual/HA sleep is always honored. No new service, streaming decoder, or
package is required. Saved camera assignments are device-local panel
configuration and survive the standard safe firmware update/JSON backup.
House Sync copies the complete Camera section, including ordering and triggers,
alongside Blinds, Lights and Room. Older peers without Camera sync leave local
Camera settings untouched. Use 17.41 or later on both panels for Camera sync.
House Sync copies the source's room names, entries, assignments, and order;
Room-entry PINs and per-action protection rules remain local. Matching local
Room controls retain their protection even when the same Home Assistant entity
moves to another position or room. If duplicate controls have conflicting local
PIN policies and no unambiguous match, Sync stops without changing settings.
Version 17.45 verifies the copied layout and the retained local policy together
against the saved primary file. Genuine verification failures restore the
original record without replacing its known-good backup with a rejected copy.

## Thermostat hostname and Kid Mode (17.47)

The installer deploys a small root-owned systemd timer to reconcile each
panel's Linux hostname with its persisted thermostat name. For example,
Bedroom Climate Controller becomes `bedroom-climate-controller`. It runs
at installation and checks about every 30 seconds, writes only on a change,
and does not reboot the panel, restart the thermostat or alter network
settings, machine IDs, Home Assistant unique IDs or SSH keys. The usual
Debian 127.0.1.1 hosts entry is maintained. Use unique thermostat names;
the generic factory name is not applied automatically. Existing hostname-
based SSH bookmarks or local DNS entries may need updating; use the actual
current IP if the old hostname no longer resolves. Kid Mode hides the House
tab and prevents entering it, while peer discovery stays available to
updates, PIN sync and photo sync. Alarm/screen-lock/thermal priorities remain.

## Page controls and Settings PIN synchronization (17.46)

Thermostat retains the software-download and global Settings gear icons.
Other tabs hide software update and use the adjustment-sliders icon for
their existing page-specific configuration. The Camera tab opens its
dedicated editor rather than all Comfort Setup settings.

Changing the four-digit **Settings Access** PIN (not the alarm or Room PIN)
in Security Codes automatically commits the local change and makes one
authenticated request to every compatible screen discovered by House on the
trusted local network. Update all panels to 17.46 or later first. Peers must
have the same previous PIN to authorize the change; an offline, older, or
differently configured peer is not silently overwritten. The result identifies
unconfirmed discovered screens. Reopen settings on an unmatched device and
change its PIN locally if needed. No polling, retries, or rebroadcast of
received changes occur, and stale ordinary saves cannot restore the old PIN.
Explicit changes in the temporary web settings form use the same operation.
Backup restores remain local.

LAN delivery uses a short-lived, single-use ephemeral encrypted exchange and
the existing PIN for authorization, not plaintext PINs in peer HTTP bodies.
The House discovery protocol assumes a trusted private LAN; this is not a
public-network or hostile-LAN pairing protocol. Concurrent conflicting PIN
changes may require manual reconciliation rather than overwriting a peer.

## Fetch Update for multiple panels (17.44)

From the panel's Info screen, **Fetch Update** scans the same local network as
House. If other thermostat screens respond, a rounded, theme-matched
confirmation lists the detected devices and asks whether to update all devices.
**Yes · Update all** starts the existing safe firmware updater on each
discovered, reachable peer before starting it on this panel.
**No · This device only** updates only this panel. **Cancel**, Escape, or closing
the confirmation dismisses the request without starting any updates, and leaves
Fetch Update available for another attempt. Cancellation is for the
confirmation, not an installation already in progress. When no peer is found,
the local update starts without an extra confirmation as before. A discovery
error uses the same modern confirmation with only local-update and cancel
options. Offline or non-discoverable panels are not updated; the status reports
peers whose update start could not be confirmed. A launch
acknowledgement is not a guarantee that installation has finished successfully.
Each panel retains its own update checks, configuration, and rollback safeguards.

## Photo Frame (17.56)

Photo Frame is optional. In **Comfort Setup → Features → Photo Frame**, check
**Enable Frame** and save. The modern Photos button appears to the right of the sleep
moon; the artist-palette Artwork button appears to its right only when artwork exists. **Photo Frame Upload** appears in the temporary Web UI toolbar only
while enabled. Select the Photos or Artwork gallery in the browser upload dialog; each holds up to 60 images. Three original paintings are bundled and imported once on upgrade. Images are
stored as JPEGs, at most 1280 × 800 and 400 KiB each, preserving aspect ratio
and stripping metadata. Each 60-image library uses at most 23.44 MiB of image
storage (plus its manifest).

Set seconds per photo (5–300, default 15), total minutes (0 = continuous,
maximum 1440) and random order. Random playback shuffles each complete cycle.
During playback the display brightness is capped at 35%; a lower existing
brightness remains lower. The previous brightness or current brightness
automation target is restored on exit. Tap the subtle left/right arrows or the
roughly half-inch transparent edge touch zone to go backward/forward.
Images fill the entire display by center cropping, without stretching or black side gutters. Tap the photo or anywhere outside the navigation strips to
exit. With one photo no navigation strips are shown. Manual navigation resets
only the seconds-per-photo timer, not the total slideshow duration. HVAC continues
running; explicit HA sleep, thermal protection, alarm and panel-lock behavior
take priority. Uploads/deletions can update the active slideshow.
JARVIS presentations and configured camera triggers temporarily pause manual
or automatic photo/artwork playback, including its slide and duration timers.
The same image (if still available), gallery and shuffle history resume as soon
as the higher-priority view ends. Camera takes precedence over simultaneous
JARVIS presentation without stopping speech. Normal screen brightness is
restored during the interruption and the gallery cap is reapplied on return.
Explicit sleep, lock, alarms, thermal protection, or deliberate navigation
away cancel the suspended gallery instead of reopening it later.

**Persistent Photo / Persistent Artwork** is an independent, off-by-default
switch below the gallery selector. With Enable Frame on and a readable selected
gallery, the panel shows that gallery after 30 seconds without touch, even if
ordinary auto sleep is disabled. Tap the center to open Audio when music is
playing, otherwise Thermostat; edge arrows still navigate. Touches and held
controls reset the idle window, and open dialogs and active camera/JARVIS
presentations take priority. The persistent session ignores total duration and
does not exit on motion. Manually selecting Photos or Artwork while Persistent
mode is enabled keeps that gallery visible continuously, without changing the
configured idle gallery. After returning to the controls, 30 seconds without
touch resumes the configured persistent gallery. Manual/HA sleep, safety, lock
and thermal protection still take priority. Empty or unreadable galleries fall back to normal sleep
behavior. Automatic image changes use a short page-peel transition; manual
arrows remain instant. The transition timer and second decoded pixmap are
released immediately when the animation ends or is interrupted.

**Replace Auto Sleep** is an additional optional checkbox,
disabled by default. When both Photo Frame and this option are enabled, the
existing touch-inactivity and no-motion auto-off timeouts start the photo
slideshow instead of turning the display off. Use the compact Photos / Artwork toggle to select which gallery automatic sleep displays. The manual sleep moon and any
Home Assistant entity rule configured to sleep the screen still turn the
display completely off, even when a slideshow is already active. A tap outside
the navigation strips exits the automatic frame without passing the touch to the thermostat controls.
If Motion auto on is enabled, a new motion detection also exits an automatic
frame while the gallery is visible (not while temporarily interrupted). The configured total photo duration applies: 0 runs continuously;
a finite duration ends in actual screen sleep (manual photo playback still
returns to the thermostat). If the photo library is empty or unreadable,
the inactivity timeout falls back to ordinary screen sleep. This option
does not change time-of-day brightness settings or entity-rule ownership.

### Network galleries (optional, 17.50)

Enable **Network Photo Sharing (SMB)** and save. On the thermostat, open the
software/update icon to the left of Settings, then press **Photo Frame Link**.
The popup shows each device's current connection paths, status, username,
Settings PIN reminder, and IP fallback for iPhone/iPad, Android, Windows
and Mac. The address follows the thermostat's configured name. For example:

- iPhone/iPad Files → Connect to Server: `smb://bedroom-photos.local/Photos`
- Android: SMB3-capable file manager, same SMB URL.
- Windows File Explorer / Map Network Drive: `\\bedroom-photos.local\Photos`
- Mac Finder → Connect to Server: same SMB URL.
- Username: `iha-photos`; password: the thermostat's current Settings PIN.
- For artwork use the same hostname and credentials with the `Artwork` share instead of `Photos`. Both addresses are listed in Photo Frame Link.
- Use the displayed IP-address path if the device name does not resolve.
  A PIN change refreshes authentication; reconnect cached client sessions.

The separate Photos and Artwork shares both display their **existing compressed libraries**,
not an empty upload inbox. Copy JPEG, PNG or WebP files (16 MiB maximum per
original) directly into the folder. The importer processes a file at a time,
then replaces the temporary original with a compressed JPEG copy named with
its original stem and unique photo ID. Existing stored photos are exposed as
RAM-only copies; no direct filesystem access to the protected SD library is
given to clients. Delete a displayed managed photo in Files/File Explorer or
the Web UI to delete it from the library. On opted-in synced units the
deletion propagates to the other panels. A rename within the folder does not
delete the photo; the managed filename is reconstructed on service restart.
Keep original photos elsewhere.

The 112 MiB bounded RAM filesystem holds compressed copies (maximum
46.88 MiB combined), pending originals and Samba runtime files, and is cleared when
the service stops or the Pi reboots. Use smaller batches if the inbox fills.
Failed or oversized uploads remain temporary; the persistent library is
unaffected. The library is repopulated automatically at startup, and missing
copies or watcher overflow never infer a persistent deletion.

The normal firmware update installs Samba/Avahi and Apple interoperability
modules, fixes the conflicting systemd runtime mount, isolates the RPC
directory, and sets the correct Samba browsing permissions. It also removes
the exact previous temporary RAM-mount troubleshooting drop-in if present.
There is no need to SSH to apply these changes. The share uses SMB3 encryption,
a private LAN IPv4 address and the Settings PIN; do not expose it to the
Internet. The four-digit PIN is appropriate only on a trusted LAN. No new
background services run when Photo Frame/network sharing are disabled.
An already-running unrelated Samba server is not stopped or reconfigured;
port 445 conflicts are reported in status. The photo-share coordinator retries
failed services and the installer repairs its own sudoers file permissions. Version 17.47 also removes stale masks from the dedicated photo-share unit; it does not enable unrelated Samba services.
If name publication is unavailable, an otherwise healthy share remains usable
by its displayed IP address. Sync is independent of Samba.

### Synchronize photos (17.55)

Photo sync is entirely independent of Home Assistant and SMB. Enable Photo
Frame and **Sync galleries** on each participating panel and
save. The existing Settings Access PIN is automatically used to establish
short-lived encrypted peer sessions: no new key, pairing screen, token, or
manual entry is needed. Update all panels to 17.50 for artwork synchronization; older peers continue to synchronize photos only. They must share
the same existing Settings PIN; the separate alarm and Room PINs are never
used. Previous optional photo key files are left untouched for downgrade,
but no longer used. Photos and tombstones remain intact. The protocol assumes
a trusted private LAN, not hostile-network password-authenticated pairing;
PINs and photos are never sent in plaintext peer requests. Kid Mode retains
the enabled Photo Frame shortcut.
The sync process checks peers about every 30 seconds and wakes immediately on
local web uploads or shortly after successful SMB imports (a one-second RAM-only
marker check). On 17.55 and newer peers, the uploading panel sends missing photos
and artwork directly through the existing encrypted peer session, without waiting
for the recipient to poll. Older peers continue to pull normally. It uses both
House discovery and the existing Avahi/mDNS thermostat advertisements; busy or
offline peers are retried. A large initial library may take longer. No additional
persistent sync queue or repeated image writes are required. A viewing-only panel does not need
Network Photo Sharing (SMB) enabled. If its library is empty, tapping Photo Frame
requests another sync instead of instructing you to upload copies on that panel.
Use **Sync Now / Refresh Status** under Features → Photo Frame to request a check
and view the last result; refresh again after a few seconds to see the updated
peer and photo counts. Status identifies peers with rejected Settings PINs, older firmware,
disabled sync, clock issues, or connectivity problems. Compatible peers
correct clock skew in an authenticated transfer exchange without setting the
system clock. No discovered peers means check the LAN. Uploads merge, and deletions propagate
using persistent IDs/tombstones so an offline peer cannot restore a deleted
photo on reconnection. If libraries would exceed the 60-photo cap, sync reports
the conflict rather than silently deleting photos. Other feature preferences
(duration, shuffle, share enablement and name) remain local. A peer with sync
disabled neither sends nor accepts photos.

Photos/settings/deletion history remain in device-local `data/photo-frame/` (personal image files in `photos/`, artwork images and their manifest in `artwork/`)
and are preserved by the safe updater. The standard JSON configuration backup
does not include the photo library. Back up this directory separately if
needed (it may contain a private derived sync key). Disabling the feature
retains the stored photos and stops share/sync activity. Close the temporary
Web UI after managing photos to resume normal HA actions.

## Live Web UI (17.31)

The temporary Web UI now mirrors the actual native touchscreen, rather than
recreating its controls in HTML. Enable **Web UI** in Home Assistant or through
the touchscreen's Info dialog, then open the displayed LAN address on a
computer. Use **Continue to Screen** to dismiss the instructions without
shutting down the portal. If the instructions are still visible in the mirror,
you can dismiss them from the browser.

- The browser shows the six system summary values followed by the live screen.
  Every visible native page, settings dialog, modal, theme and lock state comes
  from the same running Qt application. Click, hold, drag and scroll with the
  mouse; use the panel's on-screen keyboards for text and PINs.
- The physical touchscreen and browser are one shared session, not independent
  screens. Actions on either are immediately reflected on the other, subject
  to the live frame refresh interval. Full Screen enlarges the mirror without
  changing the panel's display settings.
- **Backup & Restore** is beside **Shut Down Web UI**. The original verified
  JSON backup and transactional restore are retained. Restore requires an
  awake, unlocked panel with no open settings dialog or in-flight action;
  the native app temporarily blocks input until the settings reload.
- **Full Screen** sits directly to the left of **Backup & Restore**. The
  fullscreen mirror retains a dedicated **Exit Full Screen** button; the wall
  panel's update/download icon replaces its former Info symbol, with the same
  existing PIN-protected system-information and update dialog.
- On the unlocked **Blinds**, **Lights**, or **Room** main page, **Download Excel**
  and **Upload Excel** appear in the browser toolbar. Each workbook contains
  only that page's rooms, including empty rooms, with indented device entries.
  The Entities sheet provides a Home Assistant dropdown catalog; the
  Instructions sheet explains add, rename and delete operations. Keep the
  existing reference cells, and leave references blank on new rows.
- Upload the edited .xlsx on that same page, enter the Settings PIN, select
  **Validate Excel**, review the add/remove/change summary and select
  **Apply Changes**. Invalid, stale, wrong-panel or wrong-page files cannot be
  applied. New/reassigned entities must be found in live Home Assistant;
  unchanged existing entries can be edited/deleted if HA is offline. Only the
  selected section is saved, never unrelated pages or HA device commands.
  Keep at least one room; the existing 6 blinds / 12 lights / 12 controls per
  room limits apply (up to 50 rooms per workbook).
- Room workbooks include **Keep / Set / Clear** code-policy dropdowns, a text
  field for a new four-digit code (including leading zeros), and protected
  action dropdowns (e.g. Lock/Unlock). Existing code values and HA credentials
  are never exported. A workbook containing newly typed codes is sensitive.
- Excel workbooks are created and validated in memory. The regular installer
  and safe self-update install the Debian/Raspberry Pi OS
  `python3-openpyxl` dependency if missing. Only an explicitly confirmed,
  changed configuration is written; the ordinary known-good backup and native
  reload process remain in use.
- The advanced legacy web configuration forms (including web-only JARVIS
  setup) remain accessible from Backup & Restore. Use the live screen for
  ordinary settings. Close the Web UI when finished with legacy forms so
  native configuration-backed selections are reloaded.
- While the temporary Web UI is enabled, the panel enters maintenance mode.
  A persistent notice on the wall panel and in the browser explains that Home
  Assistant device actions are paused. Non-HVAC device commands, audio/volume
  lock, blinds, lights, room controls, alarm actions, device lockout enforcement,
  JARVIS actions and peer thermostat sync are blocked, not queued for replay.
  The panel's normal onboard temperature control, including its configured
  HVAC relays and safety operations, continues. HA status/sensor reads, entity
  assignments, settings, Excel and Backup & Restore remain available. Other
  Home Assistant clients and automations are not suspended by this panel.
  An action already sent before maintenance begins may finish.
- Shut Down Web UI (browser/panel) or Home Assistant's Web UI switch closes
  access for all browsers without stopping the thermostat. The existing
  inactivity timeout also applies; passive frame/status polling does not
  extend it. Normal panel actions resume when the portal shuts down or expires.
  Closing a browser tab alone does not immediately release maintenance mode;
  use Shut Down Web UI when finished. A fresh activation is needed after expiry.
- The mirror is intended only for a trusted LAN, not public internet
  exposure. The enabled portal allows local network users to view and control
  the actual wall display; it retains the panel's native PIN/lock prompts.
  Frames are encoded on demand in memory and the session/pointer state is
  volatile. No screenshots, frame history, or pointer records are written to
  the SD card. The services communicate through the private same-user socket
  in /run/smart-thermostat-native.

**Updating from 17.28:** deploy the changed files at their existing relative
paths, including the new web_ui/ directory and web_mirror.py. Both backend and
native services need to restart. The installer now explicitly checks the
libxtst6 X11 input dependency; normal Fetch Update installs it if missing.
No Home Assistant integration update or device configuration migration is
needed. If manually overlaying the update on a Pi, ensure libxtst6 is installed
first (dpkg-query -W libxtst6), then restart the two services.

## Home Assistant discovery/control

The native app still uses the local backend API, but the backend now listens on the LAN at port `8080`. The installer also writes `/etc/avahi/services/iha-thermostat.service`, so Home Assistant can auto-discover the panel as `_iha-thermostat._tcp.local`.

Expected checks on the Pi:

```bash
curl http://127.0.0.1:8080/api/discovery
systemctl status avahi-daemon.service smart-thermostat-backend.service --no-pager -l
cat /etc/avahi/services/iha-thermostat.service
```

If auto-discovery does not appear in Home Assistant, add the custom `iha` integration manually and enter the thermostat IP address with port `8080`. The integration accepts either `192.168.x.x` plus port `8080`, or a full URL such as `http://192.168.x.x:8080`.

## Useful checks

```bash
systemctl status smart-thermostat-backend.service smart-thermostat-native.service --no-pager -l
pgrep -a -f 'Xorg|xinit|native_app/main.py'
tail -200 /dev/shm/smart-thermostat-native/logs/native-ui.log
tail -200 /dev/shm/smart-thermostat-native/logs/native-ui.previous.log
tail -200 /dev/shm/smart-thermostat-native/logs/native-crash.log
journalctl -u smart-thermostat-native.service -b -n 120 --no-pager
```

## Manual test without installing services

Backend:

```bash
cd ~/Smart-Thermostat-Development
python3 server.py --host 0.0.0.0 --port 8080
```

Native UI from an existing X session:

```bash
cd ~/Smart-Thermostat-Development
python3 native_app/main.py
```

## Raspberry Pi thermal emergency protection

Version 14.00 adds a latched CPU-overheat mode for wall-cavity installations:

- protection enters immediately when the Raspberry Pi CPU reaches **70°C**;
- all normal thermostat comfort calls, schedules, presence handling, door-pause work, manual relay tests, JARVIS processing, page polling, animations, and ordinary touchscreen interaction are suspended;
- the autonomous backend and selected room-temperature source stay active so the configured **Safety Low** and **Safety High** heat/cool protections can still operate;
- the display wakes if necessary and shows a black screen containing only **UNIT OVERHEATING** in red;
- normal operation returns only after the CPU remains at or below **65°C for two minutes**, preventing rapid cycling near the threshold.

The defaults can be overridden through `SMART_THERMOSTAT_THERMAL_TRIGGER_C`, `SMART_THERMOSTAT_THERMAL_CLEAR_C`, and `SMART_THERMOSTAT_THERMAL_CLEAR_HOLD_SECONDS`.

## Typed JARVIS-style Home Assistant console

The native panel displays the AI-core animation and sends typed commands to Home Assistant. The Raspberry Pi does not run an LLM. Home Assistant handles local intents and forwards only broader requests to the configured conversation agent.

The assistant reuses the Home Assistant URL and long-lived token already stored in the thermostat configuration. The stored-token assistant endpoint accepts commands only from the thermostat itself unless the temporary Backup Config portal is open.

### JARVIS Sonos completion synchronization

Version 14.71 includes IHA 10.17.2. Sonos may briefly return to its baseline media state while an announcement is still audible. JARVIS now keeps the configured announcement volume and on-screen speaking state active for at least a conservative duration derived from the spoken text, while real media-player playback can extend that window. Only then does Home Assistant restore the prior volume and tell the panel to clear the JARVIS overlay. The existing 400 millisecond pre-speech volume settling pause is retained.

### Home Assistant-owned speech playback

Version 13.90 removes audio generation and Sonos playback from the thermostat backend. The matching IHA 10.14.0 integration calls Home Assistant's native `tts.speak` action using the TTS entity, voice, language, media player, and announcement volume saved on the panel. The thermostat continues to show the JARVIS icon, command, response text, speaking status, and configured screen hold time. Home Assistant restores the prior media-player volume after playback and reports completion back to the panel. This is the intended path for automations and for a future Home Assistant wireless microphone array.

### Persistent JARVIS automation volume

Version 13.50 exposes each panel's saved JARVIS voice volume through the normal thermostat status poll. The matching IHA 10.14.0 integration publishes a media-player-ready sensor such as `sensor.office_thermostat_jarvis_volume`, whose state is `0.45` for 45 percent. Home Assistant retains the last valid value in `.storage/iha.jarvis_volume`, so existing automations can keep using it while the wall panel is offline or rebooting. The sensor attributes report the percentage and whether the current value is live or cached.

### Local automation execution and controlled OpenAI fallback

Version 13.10 adds the missing Home Assistant automation announcement service:

- `iha.jarvis_announcement` is now registered by the IHA custom integration.
- Automation messages bypass Home Assistant Assist and OpenAI, so the supplied text is spoken exactly as written.
- Announcements use Home Assistant native TTS and Sonos playback while retaining the thermostat's screen animation, saved announcement volume, and optional media-player override.
- Running an announcement does not replace or reset the saved JARVIS conversation.

Version 13.00 fixes JARVIS requests started from Home Assistant automations and adds a reliable local-first path for running household automations:

- explicit requests such as “Run the Welcome Home automation,” “Trigger the bedtime routine,” and “Activate Movie Night scene” first match exact `automation.*`, `script.*`, and `scene.*` entities and call the corresponding Home Assistant service directly;
- if local matching and built-in Assist cannot resolve an explicitly named automation, script, or scene, hybrid mode may send that same request to the configured OpenAI conversation agent;
- unrelated device-control commands remain local-only so OpenAI cannot guess a different target;
- when no OpenAI conversation agent is configured, JARVIS now reports that configuration problem instead of silently sending the request back to Home Assistant's default local agent;
- `iha.ask_jarvis` now continues the saved cloud conversation by default. Set **Start new conversation** only when an automation intentionally needs a clean session.

This preserves the intended order: deterministic local execution first, Home Assistant Assist second, and OpenAI only for an unresolved eligible request.

### Misspelling-resistant weather fallback

Version 12.80 ensures that a weather question always reaches the OpenAI conversation agent when Home Assistant cannot supply a usable local forecast. The router recognizes common speech-to-text variants such as `forecast`, `forcast`, `forcat`, and `forcest`. Because the exact Home Assistant weather handler runs first, a valid local forecast remains free and fast; only an unresolved weather request uses OpenAI and its enabled web-search tool.

A request such as:

```text
What is the weather forcat for tomorrow?
```

now follows this order:

1. try the configured Home Assistant `weather.*` entity;
2. if no usable forecast is returned, send the original request to `conversation.openai_conversation`;
3. speak the final answer through local Piper.

The same cloud fallback is also enforced when Home Assistant returns `no_valid_targets` for a read-only weather request. Device-control commands remain local-only and never use this fallback.

### Direct-title spoken responses

Version 12.70 removes the extra spoken ceremony before answers. When the shared title is enabled, replies begin directly with the configured form of address:

```text
Sir, tomorrow's forecast is partly cloudy...
Sir, the living room light is off.
```

The panel strips leading phrases such as `Done`, `Certainly`, `Of course`, `Right away`, and `As requested`, including cases where Home Assistant or the cloud agent already placed `sir` after the phrase. Errors are also normalized to begin with the title instead of an apology. The answer's factual content is otherwise preserved.

### Cost-aware hybrid routing

Version 12.60 makes hybrid mode conversational without turning every home request into a paid AI call:

- current weather and forecasts are read directly from the configured Home Assistant `weather.*` entity through `weather.get_forecasts`;
- common multi-entity questions such as “Is the garage open?” and “What lights are on?” are summarized locally from exact Home Assistant states;
- a read-only local question can fall through to the OpenAI agent when built-in Assist returns an unresolved or ambiguous-target error;
- device-control commands never fall through to OpenAI, so a vague command cannot be reinterpreted against a different device;
- the test result includes `fallbackReason` when a read-only question uses the cloud fallback.

If the Home Assistant weather entity cannot supply a forecast, hybrid routing sends the question to the OpenAI conversation agent. To permit a real internet lookup, enable **Web search** and **Include home location** in the OpenAI Conversation subentry. Web search is a paid OpenAI tool, so use a small search-context setting when cost matters.

Version 12.50 fixes local Piper playback from JARVIS test automations and thermostat requests. Local TTS now uses the language and voice already configured on the Home Assistant TTS entity instead of forcing the panel's generic language value. It first requests a Sonos-compatible announcement URL with provider defaults and then falls back to the same minimal `tts.speak` payload verified in Home Assistant Developer Tools.

Version 12.40 adds one shared routing and personality profile to the same Home Assistant-owned record used by JARVIS knowledge:

```text
.storage/iha.jarvis_knowledge
```

Every updated IHA panel reads the same profile. The default behavior is:

- **Conversation routing: Hybrid**
  - saved multi-room temperature questions are answered directly from the shared IHA knowledge store;
  - obvious device, area, climate, media, timer, scene, script, and status requests go directly to `conversation.home_assistant`;
  - explanations, writing, summaries, comparisons, general knowledge, and other broad requests go directly to the configured OpenAI conversation agent;
  - common read-only home summaries and weather forecasts are answered locally from exact Home Assistant data;
  - unresolved read-only questions may fall through to OpenAI for a more natural summary;
  - device-control commands and ambiguous actions stay local errors so the cloud agent cannot guess a different target.
- **Speech cost policy: Piper/local for every answer**
  - Piper speaks both local and OpenAI-generated answers;
  - OpenAI TTS is not called during normal operation;
  - if the policy is `local_only` and Piper is missing, the thermostat reports the missing local TTS configuration rather than silently creating a paid OpenAI speech request.
- **Personality**
  - the default form of address is `sir`;
  - humor defaults to restrained;
  - the old goofy spoken prefixes and screen jokes are removed;
  - spoken replies begin directly with `Sir, ...` without an extra acknowledgement.

The Home Assistant integration decides the destination before making the conversation request and makes exactly one `conversation.process` call. A clear home-control or home-status command goes directly to the local Home Assistant agent; a broad/general-knowledge request goes directly to the configured cloud conversation agent. The thermostat is no longer part of the reasoning path for `iha.ask_jarvis`; it only mirrors JARVIS state/response text and supplies its saved announcement-volume/display preferences.

Recommended shared settings under **Backup Config → JARVIS Voice → Shared Routing & Personality**:

```text
Conversation routing: Hybrid
Local Home Assistant agent: conversation.home_assistant
OpenAI / broad-question agent: conversation.<your OpenAI agent>
Speech cost policy: Piper/local speech for every answer
Local TTS entity: tts.piper
Form of address: sir
Humor level: Restrained
Begin spoken replies with “sir”: enabled
```

The **Run Test** result now shows the selected conversation route and speech path. Useful checks:

```text
Turn on the living room light.
Is the garage open?
What is tomorrow's weather forecast?
Tell me the outside temperature and then all inside temperatures.
Explain how a heat pump works.
```

The light command should show `home_assistant_local`. Garage and light-status summaries should show `home_assistant_status_summary`. A Home Assistant forecast should show `home_assistant_weather`; if no usable local forecast exists, it should show a cloud route. The saved temperature request should show `iha_shared_temperature`, and the general explanation should show `cloud_conversation`. With the lowest-cost speech policy, every answer should still show the local Piper speech path.


### Fast Home Assistant-owned JARVIS path

Starting with bundled IHA integration **10.20.0**, normal `iha.ask_jarvis` calls use this path:

```text
Home Assistant service/automation
  -> one selected conversation agent (local Assist OR OpenAI)
  -> final response text
  -> Home Assistant native TTS / Sonos
  -> thermostat display callbacks only
```

The panel no longer calls Home Assistant's conversation API on behalf of the integration. Display callbacks are scheduled independently so a slow/offline thermostat cannot hold up conversation processing. The panel's saved Sonos target, announcement volume, response-text visibility, and response-hold time remain authoritative; Home Assistant executes the actual volume set/TTS/restore sequence.

The `iha.ask_jarvis` response includes timing diagnostics for the single conversation request, the initial TTS request, and total synchronous service time.

### Install Piper for free local speech

Piper runs inside Home Assistant and does not add a per-request OpenAI charge.

1. In Home Assistant, install the **Piper** app and start it.
2. Open **Settings → Devices & services**.
3. Add the discovered Piper service through the **Wyoming** integration.
4. Choose the desired English language/voice variant in the Piper configuration.
5. Return to the thermostat's **JARVIS Voice** page.
6. Set **Speech cost policy** to **Piper/local speech for every answer**.
7. Enter the discovered Piper TTS entity, normally `tts.piper`, or leave it blank for Piper-first auto-detection.
8. Save **Shared Behavior** and run a test.

Piper's available voice names and quality depend on the voice model installed in Home Assistant. Select a calm British English male voice where one is available. This creates the intended refined household-assistant style without attempting to duplicate an actor's exact voice.

### Refined cloud personality

The thermostat places the shared form of address at the beginning of both local and cloud spoken responses without adding a preliminary acknowledgement. For broad OpenAI answers to stay in character as well, configure the OpenAI conversation agent's prompt in Home Assistant with wording similar to:

```text
You are JARVIS, an original refined household computer assistant. Begin spoken answers directly with “Sir,” and then the useful answer. Do not begin with acknowledgements such as “Of course,” “Certainly,” “Done,” or “Right away.” Be concise, composed, precise, and helpful. Use a polished British manner of speaking, but do not imitate any actor or copyrighted character. Use dry humor only rarely and never become goofy, theatrical, overly chatty, or excessively enthusiastic. For home facts and device state, do not invent values; use only information supplied by Home Assistant and say clearly when information is unavailable. When a read-only request matches several exposed entities, inspect all relevant matches and summarize each state instead of asking the user to choose one. For current external information such as weather, use web search when it is enabled and Home Assistant does not provide the answer.
```

This prompt controls the content and manner of the OpenAI answer. Piper controls how the final text sounds when spoken.

### Optional premium speech fallback

The existing direct OpenAI speech path remains available under **Premium Speech Fallback**. It can use a selected OpenAI voice, delivery instructions, model, and speed. The API key is stored with the panel configuration but is never returned by the JARVIS configuration or status endpoints. Generated MP3 files use random names and are removed after approximately ten minutes.

Set **Speech cost policy** to one of the following only when premium speech is desired:

- **Hybrid speech**: Piper/local for Home Assistant routes and premium speech for broad OpenAI routes.
- **Premium only**: premium speech for every answer.

The Home Assistant premium TTS option is also preserved for an existing `tts.*` provider. Sonos playback uses the announcement path where supported so the previous program and volume can resume afterward.

### Console and endpoint tests

Open the continuous typed loop on the Pi:

```bash
cd ~/Smart-Thermostat-Development
python3 scripts/jarvis-console.py
```

Useful console commands:

- `/new` starts a fresh cloud conversation with the next cloud-routed command.
- `/status` shows the current assistant stage and selected output entities.
- `/quit` closes the loop.

Run one command without opening the loop:

```bash
python3 scripts/jarvis-console.py "What is the living room temperature?"
```

Test the local endpoint directly:

```bash
curl -sS -X POST \
  -H 'Content-Type: application/json' \
  --data '{"text":"Turn on the living room light"}' \
  http://127.0.0.1:8080/api/assistant/process | python3 -m json.tool
```

To configure it from another computer, press **Backup Config** on the thermostat, open the temporary web address shown on the panel, and use the **JARVIS Voice** tab. This page does not display or transmit the saved Home Assistant token to the browser.

### Shared JARVIS home knowledge

Version 12.30 moved learned temperature-source mappings into the IHA Home Assistant integration instead of saving a separate copy on each wall panel. Version 12.40 adds the shared routing and personality profile to that same record. Every IHA thermostat reads the same live data before answering multi-room temperature questions.

Install the matching `Supporting/iha.zip` files into Home Assistant's `/config/custom_components/iha/` directory and restart Home Assistant before testing. The matching integration version is **10.18.0**.

JARVIS can be taught by speech or by **Backup Config → JARVIS Voice → Shared Home Knowledge**:

```text
JARVIS, remember that outside temperature comes from sensor.back_porch_temperature.
JARVIS, use climate.bedroom_thermostat for the bedroom temperature.
JARVIS, forget the office temperature.
JARVIS, what temperature sources do you remember?
```

When a friendly name matches more than one temperature entity, JARVIS does not guess. It lists the possible entities and asks for the exact entity ID. Climate entities automatically use `current_temperature`, weather entities use `temperature`, and normal temperature sensors use their state unless an attribute override is explicitly saved.

Requests such as these are answered from exact stored mappings rather than asking a conversation model to discover entities:

```text
JARVIS, tell me the outside temperature and then all of the inside temperatures.
JARVIS, what are the bedroom, living room, and office temperatures?
```

The IHA integration converts mapped temperature values to Home Assistant's configured temperature unit, reports unavailable sources honestly, and never substitutes a different entity when a requested mapping is missing.

### Apps: Draw Pad and Storage (17.57+)

Open **Apps** from the touchscreen header. Draw Pad provides a white canvas,
thin/thick pencils, color selection, undo, Send and Close. Send announces the
drawing on this panel and on reachable, updated thermostats using the same
main Settings PIN on the trusted local network. Photo Frame and photo sync
do not need to be enabled. A camera trigger interrupts an announcement
immediately; its original 60-second receipt window continues to elapse.
An unsent drawing is discarded by Close.

Storage → Draw Pad lists the last ten drawings held by that panel (including
its own sent drawings), newest first. Tap one to view it and tap the red X
to return. Drawings are intentionally RAM-only and are lost if the backend
restarts. Hold either app icon for two seconds and enter the main Settings PIN
to lock or unlock that app locally. Locks survive restarts; receiving live
drawing announcements is independent of those app locks.

### Family Games (17.63)
Open **Apps → Games**, select Tic-Tac-Toe, Connect Four, Checkers or Chess,
and select another thermostat on the same trusted LAN. Both panels must be
updated and use the same Settings Access PIN. Invitations expire after
60 seconds if not accepted; they are silent and never wake a sleeping
screen. Play by tapping a square or column (chess/checkers: select the
piece, then a highlighted legal destination). The inviting room goes
first. Back closes the board but keeps the match in RAM; reopen Games to
resume. Each panel supports one match at a time. The Apps tile can be
independently PIN-locked by holding it for two seconds. Matches are not
saved to disk and are lost on backend reboot. No new packages, services,
or Home Assistant integration are required.
