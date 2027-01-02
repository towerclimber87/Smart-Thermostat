#!/usr/bin/env python3
"""Smart Thermostat local development / Raspberry Pi server.

Serves the web UI from ./public and provides a same-origin Home Assistant proxy
so the browser does not get blocked by CORS when loading entities.
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import hmac
import atexit
from difflib import SequenceMatcher
import html
import ipaddress
import json
import mimetypes
import os
import re
import secrets
import signal
import socket
import shutil
import shlex
import subprocess
import threading
import time
import traceback
from datetime import date, datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib import request, error
from urllib.parse import parse_qs, urlparse, urlunparse, unquote
import web_mirror
import excel_config
import photo_frame
import photo_share
import photo_sync
import draw_pad
import family_games
import apps_discovery
from screen_games import ScreenGames
_GAME_CENTER = ScreenGames()

_DRAW_INBOX = draw_pad.Inbox()
_DRAW_RECEIVE_LOCK = threading.BoundedSemaphore(2)
import camera_config
import settings_pin_sync
import camera_backend

ROOT = Path(__file__).resolve().parent
PUBLIC = ROOT / "public"
DATA_DIR = ROOT / "data"
_PHOTO_STORE = photo_frame.PhotoStore(DATA_DIR / "photo-frame")
_PHOTO_UPLOAD_LOCK = threading.Lock()
VERSION_FILE = ROOT / "VERSION"
# High-churn runtime artifacts belong in RAM, not beside the persistent config.
# systemd overrides RUNTIME_DIR to /run; /dev/shm is used for self-update state
# because it must survive a backend service restart while the transient updater
# finishes the deployment.
RUNTIME_DIR = Path(os.environ.get("SMART_THERMOSTAT_RUNTIME_DIR", "/dev/shm/smart-thermostat-runtime")).expanduser()
_PHOTO_SHARE = photo_share.ShareController(RUNTIME_DIR)
_PHOTO_SHARE_WAKE = threading.Event()
_PHOTO_SYNC_WAKE = threading.Event()
_PHOTO_SYNC_STOP = threading.Event()
_PHOTO_SYNC_STATUS = "Photo sync is disabled"
_PHOTO_SYNC_REQUEST_LOCK = threading.Lock()
_CAMERA_CONTEXT_LOCK = threading.Lock()
_CAMERA_CONTEXT_SIGNATURE = None
_CAMERA_CONTEXT_CACHE = None
_DEFAULT_UPDATE_RUNTIME_DIR = Path("/dev/shm/smart-thermostat-self-update") if Path("/dev/shm").is_dir() else (RUNTIME_DIR / "self-update")
UPDATE_RUNTIME_DIR = Path(os.environ.get("SMART_THERMOSTAT_UPDATE_RUNTIME_DIR", str(_DEFAULT_UPDATE_RUNTIME_DIR))).expanduser()
UPDATE_STATUS_FILE = UPDATE_RUNTIME_DIR / "update-status.json"
UPDATE_CHECK_FILE = UPDATE_RUNTIME_DIR / "update-check.json"
UPDATE_BRANCH = os.environ.get("SMART_THERMOSTAT_UPDATE_BRANCH", "Development").strip() or "Development"
UPDATE_CHECK_TTL_SECONDS = max(60.0, float(os.environ.get("SMART_THERMOSTAT_UPDATE_CHECK_TTL_SECONDS", "900") or "900"))
_UPDATE_LAUNCH_LOCK = threading.Lock()
_UPDATE_CHECK_LOCK = threading.Lock()
THERMOSTAT_STATE_FILE = DATA_DIR / "thermostat-state.json"
THERMOSTAT_SCHEDULES_FILE = DATA_DIR / "thermostat-schedules.json"
THERMOSTAT_SCHEDULES_BACKUP_FILE = DATA_DIR / "thermostat-schedules.backup.json"
DEVICE_INTERNET_CONFIG_FILE = DATA_DIR / "device-internet-config.json"
PANEL_CONFIG_FILE = DATA_DIR / "panel-config.json"
PANEL_CONFIG_BACKUP_FILE = DATA_DIR / "panel-config.backup.json"
HVAC_HISTORY_FILE = DATA_DIR / "hvac-history.json"
# Alarm service auditing is diagnostic-only. Keep it RAM-backed so normal arm /
# disarm activity never causes SD-card writes. Set SMART_THERMOSTAT_ALARM_AUDIT_FILE
# explicitly if a deployment intentionally wants a persistent audit file.
ALARM_ACTION_AUDIT_FILE = Path(
    os.environ.get("SMART_THERMOSTAT_ALARM_AUDIT_FILE", str(RUNTIME_DIR / "alarm-actions.log"))
).expanduser()
APP_STARTED_AT = time.time()
HA_STATES_CACHE_TTL_SECONDS = float(os.environ.get("SMART_THERMOSTAT_HA_STATES_CACHE_TTL_SECONDS", "8.0"))
HA_ENTITY_STATE_CACHE_TTL_SECONDS = float(os.environ.get("SMART_THERMOSTAT_HA_ENTITY_STATE_CACHE_TTL_SECONDS", "8.0"))
HA_REQUEST_TIMEOUT_SECONDS = max(0.5, float(os.environ.get("SMART_THERMOSTAT_HA_REQUEST_TIMEOUT_SECONDS", "3.0") or "3.0"))
ASSISTANT_HA_TIMEOUT_SECONDS = max(5.0, float(os.environ.get("SMART_THERMOSTAT_ASSISTANT_HA_TIMEOUT_SECONDS", "45") or "45"))
HA_REQUEST_CONCURRENCY = max(1, int(float(os.environ.get("SMART_THERMOSTAT_HA_REQUEST_CONCURRENCY", "4") or "4")))
EXTERNAL_HA_AIR_VERIFY_INTERVAL_SECONDS = max(5.0, float(os.environ.get("SMART_THERMOSTAT_EXTERNAL_AIR_VERIFY_SECONDS", "30") or "30"))
EXTERNAL_HA_AIR_ACTIVE_VERIFY_INTERVAL_SECONDS = max(2.0, float(os.environ.get("SMART_THERMOSTAT_EXTERNAL_AIR_ACTIVE_VERIFY_SECONDS", "5") or "5"))
ACCESS_LOGS_ENABLED = os.environ.get("SMART_THERMOSTAT_ACCESS_LOGS", "0").strip().lower() in {"1", "true", "yes", "on"}
HISTORY_PERSISTENCE_MODE = os.environ.get("SMART_THERMOSTAT_HISTORY_PERSISTENCE", "daily").strip().lower() or "daily"
HISTORY_SAVE_ON_SHUTDOWN = os.environ.get("SMART_THERMOSTAT_HISTORY_SAVE_ON_SHUTDOWN", "0").strip().lower() in {"1", "true", "yes", "on"}
USB_CONFIG_FILENAME = os.environ.get("SMART_THERMOSTAT_USB_CONFIG_FILENAME", "smart-thermostat-config-backup.json").strip() or "smart-thermostat-config-backup.json"
# Never mount USB drives inside the Git checkout. A previous version used
# data/usb-mounts, which makes git clean fail with "Device or resource busy"
# when a thumb drive is still mounted there. Use a runtime folder outside the
# repo instead.
ASSISTANT_AUDIO_DIR = Path(
    os.environ.get("SMART_THERMOSTAT_ASSISTANT_AUDIO_DIR", str(RUNTIME_DIR / "assistant-audio"))
).expanduser()
ASSISTANT_AUDIO_TTL_SECONDS = max(60.0, float(os.environ.get("SMART_THERMOSTAT_ASSISTANT_AUDIO_TTL_SECONDS", "600") or "600"))
OPENAI_TTS_ENDPOINT = os.environ.get("SMART_THERMOSTAT_OPENAI_TTS_ENDPOINT", "https://api.openai.com/v1/audio/speech").strip() or "https://api.openai.com/v1/audio/speech"
OPENAI_TTS_VOICES = ("onyx", "cedar", "marin", "alloy", "ash", "ballad", "coral", "echo", "fable", "nova", "sage", "shimmer", "verse")
JARVIS_TTS_INSTRUCTIONS = (
    "Speak as an original, highly capable British household computer assistant. "
    "Use a refined British-style accent, calm lower-pitched male delivery, precise diction, "
    "measured confidence, and restrained warmth. Begin directly with the supplied words and do not "
    "insert acknowledgements such as certainly, of course, done, or right away. Be concise, professional, "
    "and composed. Use only very occasional understated dry wit; never sound goofy, theatrical, or overly "
    "enthusiastic. Do not imitate any actor or copyrighted character."
)
DEFAULT_SHARED_JARVIS_PROFILE = {
    "name": "JARVIS",
    "routing_mode": "hybrid",
    "local_agent_id": "conversation.home_assistant",
    "cloud_agent_id": "",
    "tts_policy": "local_only",
    "local_tts_entity_id": "",
    "address": "sir",
    "humor_level": 1,
    "use_title": True,
    "updated_at": "",
}
JARVIS_PROFILE_CACHE_TTL_SECONDS = max(
    5.0, float(os.environ.get("SMART_THERMOSTAT_JARVIS_PROFILE_CACHE_SECONDS", "60") or "60")
)
_SERVER_PORT = int(os.environ.get("PORT", "8080") or "8080")
USB_RUNTIME_MOUNT_ROOT = Path(
    os.environ.get("SMART_THERMOSTAT_USB_RUNTIME_MOUNT_ROOT", str(RUNTIME_DIR / "usb-mounts"))
).expanduser()
USB_LEGACY_MOUNT_ROOT = DATA_DIR / "usb-mounts"
USB_MOUNT_ROOTS = tuple(
    x.strip()
    for x in os.environ.get(
        "SMART_THERMOSTAT_USB_MOUNT_ROOTS",
        f"/media:/run/media:/mnt:{USB_RUNTIME_MOUNT_ROOT}",
    ).split(":")
    if x.strip()
)
MANUAL_CHANGEOVER_LOCKOUT_MINUTES = 10
PANEL_COMMAND_GRACE_MS = int(float(os.environ.get("SMART_THERMOSTAT_PANEL_COMMAND_GRACE_SECONDS", "18") or "18") * 1000)
# Target/setpoint echoes from Home Assistant can arrive much later than mode
# echoes after a reconnect/unavailable cycle. Keep a longer panel-owned window
# for setpoint changes so the wall thermostat does not snap back to an old HA
# value 30-60 seconds after the user tapped the touchscreen.
PANEL_TARGET_COMMAND_GRACE_MS = int(float(os.environ.get("SMART_THERMOSTAT_PANEL_TARGET_GRACE_SECONDS", "300") or "300") * 1000)
BABYSITTER_DURATION_MS = 24 * 60 * 60 * 1000
ARRIVING_AWAY_BYPASS_MS = int(float(os.environ.get("SMART_THERMOSTAT_ARRIVING_BYPASS_MINUTES", "120") or "120") * 60000)
MANUAL_RETURN_HOME_DURATION_MS = 6 * 60 * 60 * 1000
INTIMACY_HOLD_TARGET_F = 66
INTIMACY_HOLD_DURATION_MS = 2 * 60 * 60 * 1000
SYNC_ARM_DURATION_SECONDS = max(5.0, float(os.environ.get("SMART_THERMOSTAT_SYNC_ARM_SECONDS", "30") or "30"))
CONFIG_WEB_PORTAL_TIMEOUT_SECONDS = max(60.0, float(os.environ.get("SMART_THERMOSTAT_CONFIG_PORTAL_TIMEOUT_SECONDS", "900") or "900"))
MANUAL_HARDWARE_TIMEOUT_SECONDS = max(0.0, float(os.environ.get("SMART_THERMOSTAT_MANUAL_HARDWARE_TIMEOUT_SECONDS", "300") or "300"))
_CONFIG_WEB_PORTAL_LOCK = threading.RLock()
_CONFIG_WEB_PORTAL_ENABLED_UNTIL = 0.0
_CONFIG_WEB_PORTAL_STARTED_AT = 0.0
_CONFIG_WEB_PORTAL_LAST_ACTIVITY_AT = 0.0
_CONFIG_WEB_PORTAL_TOKEN = ""
# Monotonic across service restarts on the same boot; rejects out-of-order UI
# status replies without a new persisted state or additional SD-card writes.
_CONFIG_WEB_PORTAL_REVISION = time.monotonic_ns()
WEB_MAINTENANCE_MESSAGE = "Home Assistant actions paused. Shut Down Web UI to resume normal operation."
_WEB_MAINTENANCE_ACTION_PATHS = frozenset({
    "/api/ha/cover/action", "/api/ha/light/action", "/api/ha/room/action",
    "/api/ha/alarm/action", "/api/ha/media/action", "/api/ha/media/group",
    "/api/ha/audio/control/action", "/api/ha/audio/switch/action",
    "/api/ha/device-lockout/action", "/api/sync/arm", "/api/sync/dispatch",
    "/api/sync/apply", "/api/assistant/process",
})
# These POSTs only read information or administer configuration. They neither
# actuate entities nor run a voice command/automation.
_WEB_MAINTENANCE_CONFIG_HA_POSTS = frozenset({
    "/api/template", "/api/services/weather/get_forecasts",
    "/api/services/iha/get_knowledge", "/api/services/iha/get_jarvis_profile",
    "/api/services/iha/set_jarvis_profile", "/api/services/iha/remember_knowledge",
    "/api/services/iha/forget_knowledge",
})
_WEB_MIRROR_FRAME_LOCK = threading.Lock()
_WEB_MIRROR_RESTORE_LOCK = threading.Lock()
_EXCEL_PREVIEW_KEY = secrets.token_bytes(32)
_FAMILY_CENTER_CACHE_LOCK = threading.RLock()
_FAMILY_CENTER_CACHE: tuple[float, tuple[str, str], dict] | None = None
_FAMILY_CENTER_FETCH_LOCK = threading.Lock()
_FAMILY_CENTER_CHORES_FETCH_LOCK = threading.Lock()
_FAMILY_CENTER_CACHE_TTL_SECONDS = max(5.0, float(os.environ.get("SMART_THERMOSTAT_FAMILY_CENTER_CACHE_SECONDS", "10") or "10"))
_FAMILY_CENTER_REQUEST_TIMEOUT_SECONDS = max(1.0, float(os.environ.get("SMART_THERMOSTAT_FAMILY_CENTER_TIMEOUT_SECONDS", "4") or "4"))
_ASSISTANT_LOCK = threading.RLock()
_ASSISTANT_PROCESS_LOCK = threading.Lock()
_ASSISTANT_PROFILE_CACHE_LOCK = threading.Lock()
_ASSISTANT_PROFILE_CACHE: tuple[float, dict] | None = None
_ASSISTANT_REQUEST_SEQ = 0
_ASSISTANT_STATE = {
    "active": False,
    "stage": "idle",
    "requestId": 0,
    "command": "",
    "response": "",
    "spokenResponse": "",
    "statusText": "Standing by.",
    "error": "",
    "startedAt": 0,
    "updatedAt": 0,
    "clearAtMonotonic": 0.0,
    "conversationId": "",
    "mediaPlayerId": "",
    "ttsEntityId": "",
    "speechPlayed": False,
    "speechDelegated": False,
}
_HA_STATES_CACHE_LOCK = threading.Lock()
_HA_STATES_CACHE: dict[tuple[str, str], tuple[float, list[dict]]] = {}
_HA_ENTITY_STATE_CACHE_LOCK = threading.Lock()
_HA_ENTITY_STATE_CACHE: dict[tuple[str, str, str], tuple[float, dict]] = {}
_HA_REQUEST_SEMAPHORE = threading.BoundedSemaphore(HA_REQUEST_CONCURRENCY)
_PANEL_CONFIG_LOCK = threading.RLock()
_ALARM_ACTION_AUDIT_LOCK = threading.RLock()
_THERMOSTAT_RECORD_LOCK = threading.RLock()
_THERMOSTAT_RECORD_CACHE: dict | None = None
_THERMOSTAT_RECORD_LAST_PERSIST_SIGNATURE = ""
_THERMOSTAT_RECORD_DIRTY = False
# Incremented for every explicit thermostat command. Runtime sensor/door polls
# are intentionally calculated outside the record lock because Home Assistant
# can take several seconds to answer. The generation lets those background
# calculations detect that a newer panel/HA command landed while they were in
# flight, discard their stale snapshot, and retry against the new state instead
# of overwriting it when they finally finish.
_THERMOSTAT_CONTROL_GENERATION = 0
_HVAC_HISTORY_LOCK = threading.RLock()
_HVAC_HISTORY_ARCHIVE: dict | None = None
_HVAC_HISTORY_CURRENT: dict | None = None
_SYNC_ARM_LOCK = threading.RLock()
_SYNC_ARMED_UNTIL = 0.0
_SYNC_ARM_SOURCE = ""
_SYNC_LAST_RESULT: dict = {}
_SYNC_LAST_REQUEST_SIGNATURE = ""
_SYNC_LAST_REQUEST_AT = 0.0
_AUTO_AWAY_PENDING_LOCK = threading.RLock()
_AUTO_AWAY_PENDING = {"since": 0.0, "entityIds": (), "states": {}}
_HA_ROOM_TEMP_RETRY_LOCK = threading.RLock()
_HA_ROOM_TEMP_RETRY_AFTER: dict[str, float] = {}
_HA_ROOM_TEMP_LAST_ERROR: dict[str, str] = {}


# Onboard HVAC relay outputs use BCM GPIO numbering. These pins are used when
# airControlMode is Internal; External mode sends heat/cool calls to the
# configured Home Assistant entities instead.
HARDWARE_RELAY_PINS = {
    "fan": {"gpio": 24, "physical": 18, "label": "Fan Relay", "resistor": "R98 470Ω"},
    "cool": {"gpio": 23, "physical": 16, "label": "Cool Relay", "resistor": "R97 470Ω"},
    "heat": {"gpio": 22, "physical": 15, "label": "Heat Relay", "resistor": "R95 470Ω"},
}
HARDWARE_I2C_PINS = {
    "sda": {"gpio": 2, "physical": 3, "label": "SDA"},
    "scl": {"gpio": 3, "physical": 5, "label": "SCL"},
}
# S18-L262B-2 motion sensor wiring from the thermostat schematic. REL is the
# active-high motion output. SENS and ONTIME each pass through a 15k series /
# 10k pull-down divider, so a GPIO HIGH presents about 0.4 x VDD to the sensor.
# That exposes two stable board-level settings without pretending the GPIO is a
# true DAC: 0V and approximately 0.4 x VDD.
HARDWARE_MOTION_PINS = {
    "rel": {"gpio": 27, "physical": 13, "label": "Motion REL"},
    "sens": {"gpio": 25, "physical": 22, "label": "Motion SENS", "seriesOhms": 15000, "pulldownOhms": 10000},
    "ontime": {"gpio": 16, "physical": 36, "label": "Motion ONTIME", "seriesOhms": 15000, "pulldownOhms": 10000},
}
HARDWARE_MOTION_POLL_OPTIONS = (1, 3, 6)
HARDWARE_MOTION_DEFAULT_CONFIG = {"pollSeconds": 3, "sensitivityLevel": 0, "onTimeSeconds": 2}
HARDWARE_RGB_PIN = {"gpio": 26, "physical": 37, "label": "RGB Data / LED"}
HARDWARE_POWER_PINS = {
    "3v3": {"physical": 17, "label": "3.3V"},
    "5v": {"physical": 4, "label": "5V"},
    "gnd": {"physical": 6, "label": "GND"},
}
HARDWARE_RELAY_ACTIVE_LOW = os.environ.get("SMART_THERMOSTAT_RELAY_ACTIVE_LOW", "0").strip().lower() in {"1", "true", "yes", "on"}
HARDWARE_I2C_BUS = int(os.environ.get("SMART_THERMOSTAT_I2C_BUS", "1"))
HARDWARE_I2C_DEVICE = Path(f"/dev/i2c-{HARDWARE_I2C_BUS}")
CONTROL_LOOP_ENABLED = os.environ.get("SMART_THERMOSTAT_CONTROL_LOOP", "1").strip().lower() not in {"0", "false", "no", "off"}
CONTROL_LOOP_INTERVAL_SECONDS = max(1.0, float(os.environ.get("SMART_THERMOSTAT_CONTROL_LOOP_SECONDS", "2") or "2"))
# Presence is inherently less deterministic than a hardwired HVAC input. Do not
# let a single Home Assistant location refresh move an actively conditioning
# thermostat to the Away setpoint. All configured Auto-Away people must report
# a confident away state continuously for this long before Away is committed.
AUTO_AWAY_CONFIRM_SECONDS = max(30.0, float(os.environ.get("SMART_THERMOSTAT_AUTO_AWAY_CONFIRM_SECONDS", "300") or "300"))
# A removed/renamed HA room-temperature entity returns HTTP 404. Re-querying it
# every control-loop pass only floods the RAM journal and adds network traffic.
# Keep the onboard fallback active and periodically retry in case the entity is
# restored or Home Assistant is reconfigured.
HA_ROOM_TEMP_MISSING_RETRY_SECONDS = max(60.0, float(os.environ.get("SMART_THERMOSTAT_HA_TEMP_MISSING_RETRY_SECONDS", "900") or "900"))
HA_ROOM_TEMP_ERROR_RETRY_SECONDS = max(15.0, float(os.environ.get("SMART_THERMOSTAT_HA_TEMP_ERROR_RETRY_SECONDS", "60") or "60"))
THERMAL_PROTECTION_ENABLED = os.environ.get("SMART_THERMOSTAT_THERMAL_PROTECTION", "1").strip().lower() not in {"0", "false", "no", "off"}
THERMAL_PROTECTION_TRIGGER_C = max(50.0, float(os.environ.get("SMART_THERMOSTAT_THERMAL_TRIGGER_C", "70") or "70"))
THERMAL_PROTECTION_CLEAR_C = min(
    THERMAL_PROTECTION_TRIGGER_C - 1.0,
    max(35.0, float(os.environ.get("SMART_THERMOSTAT_THERMAL_CLEAR_C", "65") or "65")),
)
THERMAL_PROTECTION_CLEAR_HOLD_SECONDS = max(
    0.0,
    float(os.environ.get("SMART_THERMOSTAT_THERMAL_CLEAR_HOLD_SECONDS", "120") or "120"),
)
LOCAL_TEMP_SENSOR_ENABLED = os.environ.get("SMART_THERMOSTAT_LOCAL_TEMP_SENSOR", "auto").strip().lower() not in {"0", "false", "no", "off", "disabled"}
# The two onboard HDC2080 sensors are the primary room-temperature source.
# Home Assistant remains available only when neither onboard sensor can provide
# a trustworthy reading. Set SMART_THERMOSTAT_LOCAL_TEMP_MODE=fallback to
# restore the older Home-Assistant-first behavior.
LOCAL_TEMP_SENSOR_MODE = os.environ.get("SMART_THERMOSTAT_LOCAL_TEMP_MODE", "primary").strip().lower() or "primary"
LOCAL_TEMP_SENSOR_POLL_SECONDS = max(2.0, float(os.environ.get("SMART_THERMOSTAT_LOCAL_TEMP_POLL_SECONDS", "5") or "5"))
LOCAL_TEMP_SENSOR_STALE_SECONDS = max(15.0, float(os.environ.get("SMART_THERMOSTAT_LOCAL_TEMP_FALLBACK_AFTER_SECONDS", "60") or "60"))
LOCAL_TEMP_SENSOR_ADDRESS = os.environ.get("SMART_THERMOSTAT_LOCAL_TEMP_I2C_ADDRESS", "").strip()
LOCAL_TEMP_SENSOR_ADDRESSES = os.environ.get(
    "SMART_THERMOSTAT_LOCAL_TEMP_I2C_ADDRESSES",
    LOCAL_TEMP_SENSOR_ADDRESS or "0x40,0x41",
).strip()
LOCAL_TEMP_SENSOR_TYPE = os.environ.get("SMART_THERMOSTAT_LOCAL_TEMP_TYPE", "auto").strip().lower() or "auto"
# Sensor 2 remains the software default for backward compatibility, but the
# touchscreen setting can persist either onboard sensor as the preferred room
# temperature source. The other channel automatically becomes the safety
# comparison/fallback without replacing any unrelated panel configuration.
LOCAL_TEMP_SENSOR_DEFAULT_SENSOR1_OFFSET_F = float(os.environ.get("SMART_THERMOSTAT_SENSOR1_OFFSET_F", "-5.2") or "-5.2")
LOCAL_TEMP_SENSOR_DEFAULT_SENSOR2_OFFSET_F = float(os.environ.get("SMART_THERMOSTAT_SENSOR2_OFFSET_F", "-7.3") or "-7.3")
LOCAL_TEMP_SENSOR_DEFAULT_MAX_PAIR_DELTA_F = max(0.5, float(os.environ.get("SMART_THERMOSTAT_LOCAL_TEMP_MAX_PAIR_DELTA_F", "3") or "3"))
LOCAL_TEMP_SENSOR_DEFAULT_MAX_JUMP_F = max(3.0, float(os.environ.get("SMART_THERMOSTAT_LOCAL_TEMP_MAX_STEP_F", "15") or "15"))
LOCAL_TEMP_SENSOR_DEFAULT_HOLD_LAST_SECONDS = max(15.0, float(os.environ.get("SMART_THERMOSTAT_LOCAL_TEMP_HOLD_LAST_SECONDS", "120") or "120"))
LOCAL_TEMP_SENSOR_RECOVERY_SAMPLES = max(2, int(float(os.environ.get("SMART_THERMOSTAT_LOCAL_TEMP_RECOVERY_SAMPLES", "3") or "3")))
# Backward-compatible aliases used by older status fields and environment
# documentation. Runtime selection uses the persisted sensor configuration.
LOCAL_TEMP_SENSOR_MAX_PAIR_DELTA_F = LOCAL_TEMP_SENSOR_DEFAULT_MAX_PAIR_DELTA_F
LOCAL_TEMP_SENSOR_MAX_STEP_F = LOCAL_TEMP_SENSOR_DEFAULT_MAX_JUMP_F
LOCAL_TEMP_SENSOR_HOLD_LAST_SECONDS = LOCAL_TEMP_SENSOR_DEFAULT_HOLD_LAST_SECONDS
LOCAL_TEMP_SOURCE_NAMES = {"onboard", "local", "i2c", "hardware", "onboard-fallback", "hdc2080", "hdc2080-pair"}

_HARDWARE_LOCK = threading.RLock()
_HARDWARE_RELAY_BACKEND = None
_HARDWARE_RGB_BACKEND = None
_HARDWARE_LAST_RELAYS = {"fan": False, "heat": False, "cool": False}
_HARDWARE_LAST_RELAY_SOURCE = "thermostat"
_HARDWARE_MANUAL = {
    "active": False,
    "relays": {"fan": False, "heat": False, "cool": False},
    "activatedAt": 0.0,
    "expiresAt": 0.0,
}
_HARDWARE_RGB = {"on": False, "color": "#35eaff"}
_HVAC_HISTORY_LAST_RELAYS = {"fan": False, "heat": False, "cool": False}
_HVAC_HISTORY_LAST_SOURCE = "thermostat"
_EXTERNAL_HA_AIR_LOCK = threading.RLock()
_EXTERNAL_HA_AIR_LAST_STATES = {"heat": None, "cool": None, "fan": None}
_EXTERNAL_HA_AIR_LAST_ENTITIES = {"heat": "", "cool": "", "fan": ""}
_EXTERNAL_HA_AIR_RETRY_AFTER = {"heat": 0.0, "cool": 0.0, "fan": 0.0}
_EXTERNAL_HA_AIR_NEXT_VERIFY_AT = {"heat": 0.0, "cool": 0.0, "fan": 0.0}
_EXTERNAL_HA_AIR_LAST_ERROR_AT = {"heat": 0.0, "cool": 0.0, "fan": 0.0}
_THERMOSTAT_ASYNC_OUTPUT_LOCK = threading.Lock()
_THERMOSTAT_ASYNC_OUTPUT_SEQ = 0
_HVAC_OUTPUT_LAST_LOG_SIGNATURE = None
_HARDWARE_LAST_I2C_SCAN = {"at": 0.0, "payload": None}
_HARDWARE_MOTION_LOCK = threading.RLock()
_HARDWARE_MOTION_BACKEND = None
_HARDWARE_MOTION_RUNTIME = {
    "motion": False,
    "lastChangedAt": 0.0,
    "lastReadAt": 0.0,
}
_SCREEN_LOCK_STATUS_LOCK = threading.RLock()
_SCREEN_LOCK_COMMAND = {
    "sequence": 0,
    "requestedLocked": None,
    "updatedAt": 0,
    "acknowledgedSequence": 0,
}
_SCREEN_LOCK_STATUS = {
    "locked": False,
    "securityLocked": False,
    "updatedAt": 0,
    "sequence": 0,
}
_LOCAL_TEMP_SENSOR_LOCK = threading.RLock()
_LOCAL_TEMP_SENSOR_CACHE = {"at": 0.0, "payload": None}
_LOCAL_TEMP_SENSOR_HEALTH = {
    "lastAcceptedF": None,
    "lastAcceptedAt": 0.0,
    "selectedAddress": "",
    "sensorLastF": {},
    "sensorLastAt": {},
    "sensorFaults": {},
}
_LOCAL_TEMP_SENSOR_CONFIG_CACHE = {"mtimeNs": None, "config": None}
_CONTROL_LOOP_THREAD_STARTED = False
_CONTROL_LOOP_STOP = threading.Event()
_THERMAL_PROTECTION_LOCK = threading.RLock()
_THERMAL_PROTECTION_STATE = {
    "active": False,
    "triggeredAt": 0,
    "clearedAt": 0,
    "clearCandidateAt": 0.0,
    "lastReadAt": 0,
    "lastTempC": None,
}


def _json(handler: BaseHTTPRequestHandler, status: int, payload: dict) -> None:
    body = json.dumps(payload).encode("utf-8")
    handler.send_response(status)
    handler.send_header("Content-Type", "application/json; charset=utf-8")
    handler.send_header("Cache-Control", "no-store, no-cache, must-revalidate, max-age=0")
    handler.send_header("Pragma", "no-cache")
    handler.send_header("Expires", "0")
    handler.send_header("Content-Length", str(len(body)))
    handler.send_header("Connection", "close")
    handler.end_headers()
    handler.close_connection = True
    handler.wfile.write(body)


DEFAULT_THERMOSTAT = {
    "name": "IHA Thermostat",
    "currentTemp": 70,
    "currentTempUpdatedAt": 0,
    "currentTempSource": "virtual",
    "currentTempSourceName": "Virtual Temp",
    "virtualTempOverrideUntil": 0,
    "targetTemp": 70,
    "lastComfortTarget": 70,
    # Exact local setpoint captured when this unit enters Away. Unlike
    # lastComfortTarget, this is intentionally insulated from schedules and
    # other activity while Away so Arriving can restore the real pre-Away value.
    "preAwayTargetTemp": None,
    "temperatureDifferential": 0,
    "lastPanelTargetTemp": 0,
    "lastPanelTargetRequestAt": 0,
    "lastScheduleOverrideAt": 0,
    "lastPanelModeRequestMode": "",
    "lastPanelModeRequestAt": 0,
    # Monotonic revisions let the touchscreen and Home Assistant distinguish a
    # delayed status response from a newer accepted command. They are persisted
    # with the setpoint/mode so a reconnect always starts from panel-owned state.
    "targetRevision": 0,
    "modeRevision": 0,
    "lastTargetChangeSource": "startup",
    "lastTargetChangeAt": 0,
    "lastModeChangeSource": "startup",
    "lastModeChangeAt": 0,
    "mode": "cool",
    "fan": "auto",
    "kidMode": False,
    "away": False,
    "awaySource": "",
    "manualAwayPresenceLatch": None,
    "intimacyHoldEnabled": True,
    "intimacyHoldTargetTemp": INTIMACY_HOLD_TARGET_F,
    "intimacyHold": {
        "active": False,
        "startedAt": 0,
        "expiresAt": 0,
        "targetTemp": INTIMACY_HOLD_TARGET_F,
        "previousTargetTemp": None,
        "previousLastComfortTarget": None,
    },
    "presenceHomeOverride": None,
    "awayHeat": 55,
    "awayCool": 85,
    "safetyLow": 55,
    "safetyHigh": 85,
    "humidity": 45,
    "outdoorTemp": 78,
    "outdoorWindSpeed": 0,
    "outdoorWindUnit": "mph",
    "autoCoolOutdoorTarget": 70,
    "autoHeatOutdoorTarget": 65,
    "autoChangeoverLockoutMinutes": 120,
    "manualChangeoverLockoutMinutes": MANUAL_CHANGEOVER_LOCKOUT_MINUTES,
    "heatMinimumRuntimeMinutes": 2,
    "coolMinimumRuntimeMinutes": 2,
    "coolFanRemainOnMinutes": 2,
    # Independent source routing. airControlMode remains as a legacy
    # compatibility value for older panel builds.
    "airControlMode": "internal",
    "roomTempControlMode": "internal",
    "heatControlMode": "internal",
    "coolControlMode": "internal",
    "fanControlMode": "internal",
    "externalHeatEntity": None,
    "externalCoolEntity": None,
    "externalFanEntity": None,
    "heatLocked": False,
    "coolLocked": False,
    "people": [],
    "autoAwayPeople": [],
    "schedules": [],
    "autoActiveMode": "cool",
    "autoPendingMode": "",
    "autoLockoutUntil": 0,
    "manualPendingMode": "",
    "manualLockoutUntil": 0,
    "lastHeatRunAt": 0,
    "lastCoolRunAt": 0,
    "equipmentLastHeatRunAt": 0,
    "equipmentLastCoolRunAt": 0,
    "heatRelayWasOn": False,
    "coolRelayWasOn": False,
    "lastManualChangeoverBypassMode": "",
    "lastManualChangeoverBypassAt": 0,
    "heatCycleStartedAt": 0,
    "coolCycleStartedAt": 0,
    "heatCycleStoppedAt": 0,
    "coolCycleStoppedAt": 0,
    "coolFanHoldUntil": 0,
    "pauseFunction": {
        "durationMinutes": 5,
        "entries": [],
        "active": False,
        "pausedAt": 0,
        "previousTargetTemp": None,
        "previousLastComfortTarget": None,
        "activeEntityIds": [],
        "snoozeUntil": 0,
        "countdownAllowed": False,
        "countdownReason": "",
    },
    "autoSwitchNotice": {"active": False, "source": "", "fromMode": "", "toMode": "", "switchTemp": 0, "outdoorTemp": 0, "coolTarget": 0, "heatTarget": 0, "createdAt": 0},
    "autoSwitchNoticeDismissed": {"active": False, "source": "", "fromMode": "", "toMode": "", "coolTarget": 0, "heatTarget": 0, "dismissedAt": 0},
    "autoSwitchHold": {"active": False, "source": "", "mode": "", "suggestedMode": "", "reason": "", "dismissed": False, "createdAt": 0},
    "limits": {
        "cool": {"min": 65, "max": 80},
        "heat": {"min": 60, "max": 78},
        "auto": {"min": 60, "max": 80},
    },
}


DEFAULT_HOME_ASSISTANT_CONFIG = {
    "url": "",
    "token": "",
    "coverEntities": [],
    "mediaPlayerEntities": [],
    "selectedMediaPlayerId": "",
    "audioControlEntities": {
        "gain": None,
        "bass": None,
        "treble": None,
        "music_surround": None,
        "subwoofer": None,
        "surround": None,
        "projector": None,
    },
    "audioAvailableEntities": {"mediaPlayers": [], "numbers": [], "switches": []},
    "weatherEntity": {"entityId": "weather.home", "name": "Home"},
    "weatherAvailableEntities": [],
    "currentTempEntity": None,
    "currentTempAvailableEntities": [],
    "externalHeatControlEntity": None,
    "externalCoolControlEntity": None,
    "externalFanControlEntity": None,
    "externalAirControlAvailableEntities": [],
    "alarmEntity": None,
    "alarmAvailableEntities": [],
    "doorEntity": None,
    "doorAvailableEntities": [],
    "lightAvailableEntities": [],
    "roomAvailableEntities": [],
    "personAvailableEntities": [],
    "pauseFunctionAvailableEntities": [],
    "syncThermostatEntities": [],
    "syncAvailableThermostatEntities": [],
    "voiceAssistant": {
        "enabled": True,
        "agentId": "",
        "ttsEntityId": "tts.home_assistant_cloud",
        "ttsMode": "home_assistant",
        "localTtsVoice": "",
        "haCloudTtsVoice": "JennyNeural",
        "ttsVoice": "onyx",
        "openAiApiKey": "",
        "openAiModel": "gpt-4o-mini-tts",
        "openAiInstructions": JARVIS_TTS_INSTRUCTIONS,
        "openAiSpeed": 1.08,
        "mediaPlayerId": "",
        "language": "en-US",
        "speak": True,
        "funMode": False,
        "playfulReplies": True,
        "continueConversation": True,
        "showResponseText": True,
        "responseHoldSeconds": 2.0,
        "announcementVolumePercent": 45,
    },
}


def _merge_missing_defaults(defaults: object, saved: object) -> object:
    """Return saved config with newly introduced default keys filled in.

    Saved values always win. This is used as a small migration layer so a
    program update can introduce a new setting without wiping the values that
    are already on the Raspberry Pi. Lists and non-dict values are treated as
    complete values because entity lists and room maps are user controlled.
    """
    if isinstance(defaults, dict) and isinstance(saved, dict):
        merged = _deepcopy_json(defaults)
        for key, value in saved.items():
            if key in merged and isinstance(merged[key], dict) and isinstance(value, dict):
                merged[key] = _merge_missing_defaults(merged[key], value)
            else:
                merged[key] = _deepcopy_json(value)
        return merged
    if saved is not None:
        return _deepcopy_json(saved)
    return _deepcopy_json(defaults)


def _family_center_display_scale_percent(value: object, default: int = 100) -> int:
    try:
        number = int(round(float(value)))
    except (TypeError, ValueError):
        number = int(default)
    return max(75, min(150, number))


def _migrate_panel_config(config: object) -> dict | None:
    """Normalize the saved panel configuration without replacing user choices."""
    if not isinstance(config, dict):
        return None

    migrated = _deepcopy_json(config)
    if "appLocks" in migrated:
        migrated["appLocks"] = draw_pad.locks(migrated)
    if "camera" in migrated:
        migrated["camera"] = camera_config.get(migrated)

    if isinstance(migrated.get("thermostat"), dict):
        thermostat = _merge_thermostat_state(migrated["thermostat"])
        # The panel config is long-term settings, not live thermostat state.
        # Runtime readings, relay states, lockout timers, weather values and
        # auto-switch notices stay in RAM so normal operation and Wi-Fi outages
        # do not rewrite panel-config.json over and over.
        thermostat = _thermostat_persist_payload(thermostat)
        migrated["thermostat"] = thermostat

    if isinstance(migrated.get("alarm"), dict):
        migrated["alarm"] = {
            **migrated["alarm"],
            "disarmCode": str(migrated["alarm"].get("disarmCode") or "")[:8],
        }

    # The settings PIN is independent from the alarm disarm PIN. Older builds
    # sometimes kept only alarm.disarmCode and the native UI then treated that
    # unrelated value as the settings password after a restart. Preserve any
    # valid settings PIN, accept the old alarm.settingsCode location, and use
    # the appliance's historical 3762 value only when neither exists.
    security = migrated.get("security") if isinstance(migrated.get("security"), dict) else {}
    settings_code = str(security.get("settingsCode") or "").strip()
    alarm_settings_code = ""
    if isinstance(migrated.get("alarm"), dict):
        alarm_settings_code = str(migrated["alarm"].get("settingsCode") or "").strip()
    if not re.fullmatch(r"\d{4}", settings_code):
        settings_code = alarm_settings_code if re.fullmatch(r"\d{4}", alarm_settings_code) else "3762"
    security["settingsCode"] = settings_code
    migrated["security"] = security

    integrations = migrated.get("integrations")
    if isinstance(integrations, dict):
        if isinstance(integrations.get("homeAssistant"), dict):
            integrations["homeAssistant"] = _merge_missing_defaults(
                DEFAULT_HOME_ASSISTANT_CONFIG,
                integrations["homeAssistant"],
            )
        family_center = integrations.get("familyCenter")
        if isinstance(family_center, dict):
            # Family Center is optional, so do not create an empty integration for
            # panels that do not use it. Normalize only a section that already
            # exists and never expose or log the API key.
            integrations["familyCenter"] = {
                "url": str(family_center.get("url") or "").strip()[:2048].rstrip("/"),
                "apiKey": str(family_center.get("apiKey") or "").strip()[:512],
                "displayScalePercent": _family_center_display_scale_percent(family_center.get("displayScalePercent", 100)),
            }
        migrated["integrations"] = integrations

    return migrated


def _snapshot_settings_files() -> dict[str, str | None]:
    """Capture settings files before a git reset/update can replace them."""
    snapshots: dict[str, str | None] = {}
    for key, path in (("thermostat", THERMOSTAT_STATE_FILE), ("schedules", THERMOSTAT_SCHEDULES_FILE), ("schedulesBackup", THERMOSTAT_SCHEDULES_BACKUP_FILE), ("panel", PANEL_CONFIG_FILE), ("panelBackup", PANEL_CONFIG_BACKUP_FILE)):
        try:
            snapshots[key] = path.read_text(encoding="utf-8") if path.exists() else None
        except OSError:
            snapshots[key] = None
    return snapshots


def _restore_settings_files(snapshots: dict[str, str | None]) -> None:
    """Restore settings captured before the updater reset the code folder."""
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    for key, path in (("thermostat", THERMOSTAT_STATE_FILE), ("schedules", THERMOSTAT_SCHEDULES_FILE), ("schedulesBackup", THERMOSTAT_SCHEDULES_BACKUP_FILE), ("panel", PANEL_CONFIG_FILE), ("panelBackup", PANEL_CONFIG_BACKUP_FILE)):
        content = snapshots.get(key)
        if content is None:
            continue
        temp_path = path.with_suffix(path.suffix + ".restore.tmp")
        temp_path.write_text(content, encoding="utf-8")
        temp_path.replace(path)


def _number(value, fallback: float, minimum: float | None = None, maximum: float | None = None) -> float:
    try:
        next_value = float(value)
    except (TypeError, ValueError):
        next_value = float(fallback)
    if minimum is not None:
        next_value = max(float(minimum), next_value)
    if maximum is not None:
        next_value = min(float(maximum), next_value)
    return next_value


def _intish(value, fallback: float, minimum: float | None = None, maximum: float | None = None) -> int:
    return int(round(_number(value, fallback, minimum, maximum)))


def _normalize_mode(value: object, fallback: str = "cool") -> str:
    mode = str(value or fallback).strip().lower()
    if mode.startswith("hvacmode."):
        mode = mode.split(".", 1)[1]
    # Auto / heat_cool is intentionally no longer exposed as an HVAC mode.
    # The controller still performs safety and comfort-switch suggestions while
    # in Heat or Cool, so an incoming legacy Auto value is treated as the
    # provided fallback instead of preserving a separate Auto state.
    if mode in {"heat_cool", "auto"}:
        return "" if fallback == "" else (fallback if fallback in {"off", "heat", "cool"} else "cool")
    if mode in {"off", "heat", "cool"}:
        return mode
    if fallback == "":
        return ""
    return fallback if fallback in {"off", "heat", "cool"} else "cool"


def _normalize_fan(value: object, fallback: str = "auto") -> str:
    fan = str(value or fallback).strip().lower()
    return fan if fan in {"off", "on", "auto"} else fallback




def _boolish(value: object) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    text = str(value or "").strip().lower()
    return text in {"1", "true", "yes", "on", "enabled"}


def _normalize_air_control_mode(value: object, fallback: str = "internal") -> str:
    mode = str(value or fallback).strip().lower().replace("_", "-")
    if mode in {"external", "home-assistant", "ha", "remote"}:
        return "external"
    if mode in {"internal", "local", "onboard", "gpio", "hardware"}:
        return "internal"
    return fallback if fallback in {"internal", "external"} else "internal"


def _equipment_control_mode(thermostat: dict, kind: str) -> str:
    """Return the independent Internal/External mode for one HVAC output."""
    kind = str(kind or "").strip().lower()
    key = {
        "heat": "heatControlMode",
        "cool": "coolControlMode",
        "fan": "fanControlMode",
    }.get(kind)
    if not key:
        return "internal"
    explicit = thermostat.get(key)
    if explicit is not None:
        return _normalize_air_control_mode(explicit, "internal")
    # Older state only had one switch for heat/cool and always kept fan local.
    if kind in {"heat", "cool"}:
        return _normalize_air_control_mode(thermostat.get("airControlMode"), "internal")
    return "internal"


def _known_equipment_output_on(thermostat: dict, kind: str) -> bool:
    """Return the best known real/commanded state for one HVAC output.

    Runtime relay markers are normally authoritative, but they are written at
    the end of the output-application pass.  A Home Assistant call or another
    output worker can therefore leave a brief window where the physical/local
    relay (or the last confirmed external command) is on while relayWasOn is
    still false.  Fan overrun and minimum-cycle protection must not drop out in
    that window.
    """
    kind = str(kind or "").strip().lower()
    if kind not in {"heat", "cool", "fan"}:
        return False
    relay_key = {
        "heat": "heatRelayWasOn",
        "cool": "coolRelayWasOn",
    }.get(kind)
    if relay_key and bool(thermostat.get(relay_key)):
        return True

    if _equipment_control_mode(thermostat, kind) == "internal":
        return bool(_HARDWARE_LAST_RELAYS.get(kind))

    entry = _external_air_entity_for_kind(thermostat, kind)
    entity_id = str((entry or {}).get("entityId") or "").strip()
    last_entity = str(_EXTERNAL_HA_AIR_LAST_ENTITIES.get(kind) or "").strip()
    return bool(entity_id and entity_id == last_entity and _EXTERNAL_HA_AIR_LAST_STATES.get(kind) is True)


def _room_temp_control_mode(thermostat: dict) -> str:
    return _normalize_air_control_mode(thermostat.get("roomTempControlMode"), "internal")


def _normalize_external_air_entity(value: object) -> dict | None:
    if isinstance(value, str):
        value = {"entityId": value}
    if not isinstance(value, dict):
        return None
    entity_id = str(value.get("entityId") or value.get("entity_id") or "").strip()
    if not entity_id or "." not in entity_id:
        return None
    domain = str(value.get("domain") or entity_id.split(".", 1)[0]).strip().lower()
    if domain not in {"switch", "input_boolean"}:
        return None
    name = str(value.get("name") or value.get("friendlyName") or value.get("friendly_name") or value.get("haName") or entity_id).strip() or entity_id
    return {
        "entityId": entity_id[:160],
        "name": name[:120],
        "domain": domain[:40],
        "state": str(value.get("state") or "unknown").strip()[:80] or "unknown",
        "lastChanged": str(value.get("lastChanged") or value.get("last_changed") or "").strip()[:80],
        "lastUpdated": str(value.get("lastUpdated") or value.get("last_updated") or "").strip()[:80],
    }


def _external_air_entity_status(thermostat: dict, kind: str) -> dict | None:
    """Return the active external entity with the freshest known runtime state.

    An entity is only active while that specific HVAC output is configured for
    External control. Old saved mappings must not leak through after switching
    the output back to Internal.
    """
    kind = str(kind or "").strip().lower()
    if _equipment_control_mode(thermostat, kind) != "external":
        return None
    key = {
        "heat": "externalHeatEntity",
        "cool": "externalCoolEntity",
        "fan": "externalFanEntity",
    }.get(kind)
    entry = _normalize_external_air_entity(thermostat.get(key)) if key else None
    if not isinstance(entry, dict):
        return None
    entity_id = str(entry.get("entityId") or "").strip()
    last_entity = str(_EXTERNAL_HA_AIR_LAST_ENTITIES.get(kind) or "").strip()
    last_state = _EXTERNAL_HA_AIR_LAST_STATES.get(kind)
    if entity_id and entity_id == last_entity and last_state is not None:
        entry["state"] = "on" if bool(last_state) else "off"
    return entry


def _normalize_person_entries(value: object) -> list[dict]:
    if not isinstance(value, list):
        return []
    people: list[dict] = []
    seen: set[str] = set()
    for item in value:
        if not isinstance(item, dict):
            continue
        entity_id = str(item.get("entityId") or item.get("entity_id") or "").strip()
        if not entity_id or entity_id in seen:
            continue
        seen.add(entity_id)
        domain = entity_id.split(".", 1)[0] if "." in entity_id else "person"
        people.append({
            "entityId": entity_id,
            "domain": domain,
            "name": str(item.get("name") or item.get("friendly_name") or entity_id).strip()[:120] or entity_id,
            "state": str(item.get("state") or "unknown").strip() or "unknown",
            "lastChanged": item.get("lastChanged") or item.get("last_changed") or "",
            "lastUpdated": item.get("lastUpdated") or item.get("last_updated") or "",
        })
    return people

AUTO_AWAY_PEOPLE_KEYS = ("autoAwayPeople", "awayPeople", "autoAwayPersonEntities", "presenceAwayPeople")


def _auto_away_people_from_source(source: dict) -> object:
    for key in AUTO_AWAY_PEOPLE_KEYS:
        if key in source:
            return source.get(key)
    return None


def _source_has_auto_away_people(source: dict) -> bool:
    return any(key in source for key in AUTO_AWAY_PEOPLE_KEYS)


def _normalize_schedule_time(value: object, fallback: str = "20:00") -> str:
    text = str(value or "").strip()
    parts = text.split(":")
    if len(parts) != 2:
        return fallback
    try:
        hour = int(parts[0])
        minute = int(parts[1])
    except (TypeError, ValueError):
        return fallback
    hour = max(0, min(23, hour))
    minute = max(0, min(59, minute))
    return f"{hour:02d}:{minute:02d}"


def _normalize_schedule_person_ids(value: object) -> list[str]:
    if not isinstance(value, list):
        return []
    ids: list[str] = []
    seen: set[str] = set()
    for item in value:
        entity_id = str(item or "").strip()
        if not entity_id or entity_id in seen:
            continue
        seen.add(entity_id)
        ids.append(entity_id)
    return ids


def _normalize_schedule_person_names(value: object, entity_ids: list[str]) -> dict[str, str]:
    """Persist friendly names so the schedule UI can always show selections."""
    allowed = set(entity_ids or [])
    names: dict[str, str] = {}
    if isinstance(value, dict):
        items = value.items()
    elif isinstance(value, list):
        items = []
        for item in value:
            if not isinstance(item, dict):
                continue
            entity_id = str(item.get("entityId") or item.get("entity_id") or "").strip()
            name = str(item.get("name") or item.get("friendly_name") or "").strip()
            items.append((entity_id, name))
    else:
        items = []
    for raw_entity_id, raw_name in items:
        entity_id = str(raw_entity_id or "").strip()
        name = str(raw_name or "").strip()
        if not entity_id or entity_id not in allowed or not name:
            continue
        names[entity_id] = name[:80]
    return names


SCHEDULE_CATCH_UP_SECONDS = 2 * 60 * 60
SCHEDULE_WAITING_STATUSES = {"waiting_presence", "waiting_away", "waiting_hold", "waiting_manual"}
SCHEDULE_TERMINAL_STATUSES = {"applied", "expired", "superseded", "manual_override"}
SCHEDULE_DAY_KEYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
SCHEDULE_DAY_ALIASES = {
    "0": "mon", "1": "mon", "m": "mon", "mon": "mon", "monday": "mon",
    "2": "tue", "tu": "tue", "tue": "tue", "tues": "tue", "tuesday": "tue",
    "3": "wed", "w": "wed", "wed": "wed", "weds": "wed", "wednesday": "wed",
    "4": "thu", "th": "thu", "thur": "thu", "thurs": "thu", "thu": "thu", "thursday": "thu",
    "5": "fri", "f": "fri", "fri": "fri", "friday": "fri",
    "6": "sat", "sa": "sat", "sat": "sat", "saturday": "sat",
    "7": "sun", "su": "sun", "sun": "sun", "sunday": "sun",
}


def _normalize_schedule_days(value: object) -> list[str]:
    """Return selected schedule weekdays, Monday first.

    Older schedules did not have a day selector, so missing/invalid day data
    intentionally means every day. Numeric values accept both Python weekday
    indexes (0=Monday) and common calendar values (1=Monday ... 7=Sunday).
    """
    if value is None:
        return list(SCHEDULE_DAY_KEYS)
    if isinstance(value, str):
        raw_items: list[object] = [x.strip() for x in value.replace(";", ",").split(",")]
    elif isinstance(value, list):
        raw_items = value
    elif isinstance(value, tuple):
        raw_items = list(value)
    else:
        return list(SCHEDULE_DAY_KEYS)

    selected: set[str] = set()
    for raw in raw_items:
        if isinstance(raw, bool):
            continue
        if isinstance(raw, (int, float)):
            try:
                n = int(raw)
            except Exception:
                continue
            if n == 0:
                key = "mon"
            elif 1 <= n <= 7:
                key = SCHEDULE_DAY_KEYS[n - 1]
            else:
                continue
        else:
            text = str(raw or "").strip().lower()
            key = SCHEDULE_DAY_ALIASES.get(text)
        if key in SCHEDULE_DAY_KEYS:
            selected.add(key)

    if not selected:
        return list(SCHEDULE_DAY_KEYS)
    return [key for key in SCHEDULE_DAY_KEYS if key in selected]


def _normalize_schedule_outcome(value: object) -> dict:
    if not isinstance(value, dict):
        return {}
    event = str(value.get("event") or "")
    status = str(value.get("status") or "")
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}", event) or status not in SCHEDULE_WAITING_STATUSES | SCHEDULE_TERMINAL_STATUSES:
        return {}
    return {"event": event, "status": status, "at": int(_number(value.get("at"), 0, 0, 10**15)),
            "reason": str(value.get("reason") or "")[:140]}


def _normalize_schedule_entries(value: object) -> list[dict]:
    if not isinstance(value, list):
        return []
    schedules: list[dict] = []
    seen: set[str] = set()
    for index, item in enumerate(value[:18]):
        if not isinstance(item, dict):
            continue
        schedule_id = str(item.get("id") or f"schedule-{index + 1}").strip()[:80]
        if not schedule_id or schedule_id in seen:
            continue
        seen.add(schedule_id)
        name = str(item.get("name") or f"Schedule {index + 1}").strip()[:40] or f"Schedule {index + 1}"
        person_entity_ids = _normalize_schedule_person_ids(item.get("personEntityIds", item.get("people", item.get("persons", []))))
        schedules.append({
            "id": schedule_id,
            "name": name,
            "enabled": not (item.get("enabled") is False),
            "time": _normalize_schedule_time(item.get("time"), "20:00"),
            "days": _normalize_schedule_days(item.get("days", item.get("weekdays", item.get("daysOfWeek")))),
            "coolSetpoint": _intish(item.get("coolSetpoint", item.get("coolTarget", 68)), 68, 45, 95),
            "heatSetpoint": _intish(item.get("heatSetpoint", item.get("heatTarget", 71)), 71, 45, 95),
            "personEntityIds": person_entity_ids,
            "personNames": _normalize_schedule_person_names(item.get("personNames", item.get("person_names", [])), person_entity_ids),
            "lastTriggeredDate": str(item.get("lastTriggeredDate") or item.get("lastRunDate") or "").strip()[:16],
            "lastOutcome": _normalize_schedule_outcome(item.get("lastOutcome")),
        })
    return schedules




def _pause_function_domain_from_entity_id(entity_id: object) -> str:
    text = str(entity_id or "").strip()
    return text.split(".", 1)[0].lower() if "." in text else ""


def _normalize_pause_function_duration(value: object, fallback: int = 5) -> int:
    try:
        raw = int(round(float(value)))
    except (TypeError, ValueError):
        raw = fallback
    return max(1, min(60, raw))


def _preferred_ha_display_name(entity_id: object, *candidates: object) -> str:
    """Pick the best user-facing Home Assistant label for an entity.

    Door/comfort-pause entries can be saved from older configs with the raw
    entity id as their name.  When a live HA state has attributes.friendly_name,
    prefer that over the saved label so the popup shows the same friendly name
    the user sees in Home Assistant.
    """
    eid = str(entity_id or "").strip()
    fallback = eid or "Entity"
    for candidate in candidates:
        value = str(candidate or "").strip()
        if value and value != eid:
            return value
    for candidate in candidates:
        value = str(candidate or "").strip()
        if value:
            return value
    return fallback


def _normalize_pause_function_entry(entry: object) -> dict | None:
    if isinstance(entry, str):
        entry = {"entityId": entry}
    if not isinstance(entry, dict):
        return None
    entity_id = str(entry.get("entityId") or entry.get("entity_id") or "").strip()
    if not entity_id or "." not in entity_id:
        return None
    domain = str(entry.get("domain") or _pause_function_domain_from_entity_id(entity_id)).strip().lower()
    name = _preferred_ha_display_name(
        entity_id,
        entry.get("friendlyName"),
        entry.get("friendly_name"),
        entry.get("haName"),
        entry.get("name"),
    )
    state = str(entry.get("state") or "unknown").strip().lower()
    device_class = str(entry.get("deviceClass") or entry.get("device_class") or "").strip().lower()
    try:
        opened_at = max(0, int(float(entry.get("openedAt") or 0)))
    except (TypeError, ValueError):
        opened_at = 0
    raw_position = entry.get("currentPosition", entry.get("current_position"))
    current_position = None
    if raw_position not in (None, ""):
        try:
            current_position = max(0, min(100, float(raw_position)))
        except (TypeError, ValueError):
            current_position = None
    raw_is_closed = entry.get("isClosed", entry.get("is_closed"))
    is_closed = raw_is_closed if isinstance(raw_is_closed, bool) else None
    return {
        "entityId": entity_id[:160],
        "name": name[:120],
        "friendlyName": name[:120],
        "domain": domain[:40],
        "deviceClass": device_class[:60],
        "state": state[:80],
        "openedAt": opened_at,
        "lastChanged": str(entry.get("lastChanged") or entry.get("last_changed") or "").strip()[:80],
        "lastUpdated": str(entry.get("lastUpdated") or entry.get("last_updated") or "").strip()[:80],
        "currentPosition": current_position,
        "isClosed": is_closed,
    }


def _normalize_pause_function_entries(value: object) -> list[dict]:
    if not isinstance(value, list):
        return []
    result: list[dict] = []
    seen: set[str] = set()
    for raw in value:
        entry = _normalize_pause_function_entry(raw)
        if not entry or entry["entityId"] in seen:
            continue
        seen.add(entry["entityId"])
        result.append(entry)
    return result


def _normalize_pause_function(value: object) -> dict:
    source = value if isinstance(value, dict) else {}
    previous_target = None
    try:
        if source.get("previousTargetTemp") is not None:
            previous_target = max(45, min(95, float(source.get("previousTargetTemp"))))
    except (TypeError, ValueError):
        previous_target = None
    previous_last = None
    try:
        if source.get("previousLastComfortTarget") is not None:
            previous_last = max(45, min(95, float(source.get("previousLastComfortTarget"))))
    except (TypeError, ValueError):
        previous_last = None
    return {
        "durationMinutes": _normalize_pause_function_duration(source.get("durationMinutes", source.get("minutes", source.get("delayMinutes", 5)))),
        "maxResumesPerHour": int(_number(source.get("maxResumesPerHour"), 0, 0, 100)),
        "resumeHistory": [float(x) for x in (source.get("resumeHistory") or []) if isinstance(x, (int, float))][-100:],
        "resumeLimitReached": bool(source.get("resumeLimitReached")),
        "resumeNextAvailableAt": _number(source.get("resumeNextAvailableAt"), 0, 0),
        "entries": _normalize_pause_function_entries(source.get("entries", source.get("entities", []))),
        "active": bool(source.get("active")),
        "pausedAt": _number(source.get("pausedAt"), 0, 0, None),
        "previousTargetTemp": previous_target,
        "previousLastComfortTarget": previous_last,
        "activeEntityIds": _normalize_presence_entity_list(source.get("activeEntityIds", [])),
        "snoozeUntil": _number(source.get("snoozeUntil", source.get("snoozedUntil", 0)), 0, 0, None),
        "countdownAllowed": bool(source.get("countdownAllowed")),
        "countdownReason": str(source.get("countdownReason") or "").strip()[:80],
    }


def _normalize_away_source(value: object) -> str:
    source = str(value or "").strip().lower()
    return source if source in {"manual", "presence"} else ""


def _normalize_presence_entity_list(value: object) -> list[str]:
    if not isinstance(value, list):
        return []
    result: list[str] = []
    seen: set[str] = set()
    for item in value:
        entity_id = str(item or "").strip()
        if not entity_id or entity_id in seen:
            continue
        seen.add(entity_id)
        result.append(entity_id)
    return result


def _normalize_manual_away_presence_latch(value: object) -> dict | None:
    if not isinstance(value, dict) or value.get("active") is False:
        return None
    return {
        "active": True,
        "startedAt": _number(value.get("startedAt"), int(time.time() * 1000), 0, None),
        "baselineHome": _normalize_presence_entity_list(value.get("baselineHome")),
        "seenAway": _normalize_presence_entity_list(value.get("seenAway")),
    }


def _normalize_presence_home_override(value: object) -> dict | None:
    if not isinstance(value, dict) or value.get("active") is False:
        return None
    now_ms = int(time.time() * 1000)
    started_at = _number(value.get("startedAt"), now_ms, 0, None)
    entity_ids = _normalize_presence_entity_list(value.get("entityIds", value.get("blockedEntityIds", [])))
    reason = str(value.get("reason") or "manual-return-home").strip()[:80] or "manual-return-home"
    duration_ms = int(_number(value.get("durationMs", value.get("durationMilliseconds", 0)), 0, 0, None) or 0)
    expires_at = int(_number(value.get("expiresAt", value.get("until", value.get("expires_at", 0))), 0, 0, None) or 0)
    away_observed_at = int(
        _number(
            value.get("awayObservedAt", value.get("departureObservedAt", value.get("departedAt", 0))),
            0,
            0,
            None,
        )
        or 0
    )
    away_observed_entity_ids = _normalize_presence_entity_list(
        value.get("awayObservedEntityIds", value.get("departureEntityIds", []))
    )
    if reason == "manual-return-home" and expires_at <= 0:
        # Return Home is intentionally temporary. Legacy saved overrides did not
        # carry an expiry, so derive the six-hour limit from their original
        # startedAt timestamp instead of allowing them to block Auto Away forever.
        if duration_ms <= 0:
            duration_ms = MANUAL_RETURN_HOME_DURATION_MS
        expires_at = int(started_at + duration_ms)
    elif reason == "babysitter" and expires_at <= 0:
        duration_ms = BABYSITTER_DURATION_MS
        expires_at = int(started_at + duration_ms)
    elif reason == "arriving" and expires_at <= 0:
        expires_at = int(started_at + (duration_ms if duration_ms > 0 else ARRIVING_AWAY_BYPASS_MS))
    if expires_at > 0 and now_ms >= expires_at:
        return None
    payload = {
        "active": True,
        "startedAt": started_at,
        "entityIds": entity_ids,
        "reason": reason,
    }
    if duration_ms > 0:
        payload["durationMs"] = duration_ms
    if expires_at > 0:
        payload["expiresAt"] = expires_at
    if away_observed_at > 0:
        payload["awayObservedAt"] = away_observed_at
    if away_observed_entity_ids:
        payload["awayObservedEntityIds"] = away_observed_entity_ids
    return payload


def _presence_home_override_payload(
    entity_ids: list[str] | None = None,
    *,
    reason: str = "manual-return-home",
    duration_ms: int | None = None,
    expires_at: int | None = None,
) -> dict:
    started_at = int(time.time() * 1000)
    payload = {
        "active": True,
        "startedAt": started_at,
        "entityIds": _normalize_presence_entity_list(entity_ids or []),
        "reason": reason,
    }
    if reason == "manual-return-home" and (duration_ms is None or duration_ms <= 0):
        duration_ms = MANUAL_RETURN_HOME_DURATION_MS
    if duration_ms is not None and duration_ms > 0:
        payload["durationMs"] = int(duration_ms)
    if expires_at is not None and expires_at > 0:
        payload["expiresAt"] = int(expires_at)
    elif reason in {"arriving", "manual-return-home", "babysitter"}:
        if reason == "babysitter":
            duration = BABYSITTER_DURATION_MS
        elif reason == "arriving":
            duration = int(duration_ms) if duration_ms is not None and duration_ms > 0 else ARRIVING_AWAY_BYPASS_MS
        else:
            duration = int(duration_ms) if duration_ms is not None and duration_ms > 0 else MANUAL_RETURN_HOME_DURATION_MS
        payload["durationMs"] = duration
        payload["expiresAt"] = started_at + duration
    return payload


def _allowed_mode_for_locks(mode: str, thermostat: dict, fallback: str = "cool") -> str:
    # Lockout is an output interlock, not a mode selector. A user may still
    # select Heat/Cool/Auto/Off from the wall panel or Home Assistant, but the
    # locked relay side must never energize, including during safety calls.
    return _normalize_mode(mode, fallback)


def _available_hvac_modes(thermostat: dict) -> list[str]:
    return ["off", "cool", "heat"]

def _deepcopy_json(value: object) -> object:
    return json.loads(json.dumps(value))



def _normalize_pending_mode(value: object) -> str:
    mode = str(value or "").strip().lower()
    return mode if mode in {"heat", "cool"} else ""


def _normalize_auto_switch_notice(value: object) -> dict:
    if not isinstance(value, dict):
        return _deepcopy_json(DEFAULT_THERMOSTAT["autoSwitchNotice"])
    source = str(value.get("source") or "").strip().lower()
    from_mode = _normalize_pending_mode(value.get("fromMode"))
    to_mode = _normalize_pending_mode(value.get("toMode"))
    active = bool(value.get("active")) and source in {"auto", "manual"} and from_mode and to_mode and from_mode != to_mode
    if not active:
        return _deepcopy_json(DEFAULT_THERMOSTAT["autoSwitchNotice"])
    return {
        "active": True,
        "source": source,
        "fromMode": from_mode,
        "toMode": to_mode,
        "switchTemp": _number(value.get("switchTemp", value.get("indoorTemp", value.get("currentTemp", value.get("outdoorTemp")))), 0, -40, 130),
        "outdoorTemp": _number(value.get("switchTemp", value.get("indoorTemp", value.get("currentTemp", value.get("outdoorTemp")))), 0, -40, 130),
        "coolTarget": _number(value.get("coolTarget"), 0, 0, 130),
        "heatTarget": _number(value.get("heatTarget"), 0, 0, 130),
        "createdAt": _number(value.get("createdAt"), 0, 0, None),
    }


def _normalize_auto_switch_notice_dismissed(value: object) -> dict:
    if not isinstance(value, dict):
        return _deepcopy_json(DEFAULT_THERMOSTAT["autoSwitchNoticeDismissed"])
    source = str(value.get("source") or "").strip().lower()
    from_mode = _normalize_pending_mode(value.get("fromMode"))
    to_mode = _normalize_pending_mode(value.get("toMode"))
    active = bool(value.get("active")) and source in {"auto", "manual"} and from_mode and to_mode and from_mode != to_mode
    if not active:
        return _deepcopy_json(DEFAULT_THERMOSTAT["autoSwitchNoticeDismissed"])
    return {
        "active": True,
        "source": source,
        "fromMode": from_mode,
        "toMode": to_mode,
        "coolTarget": _number(value.get("coolTarget"), 0, 0, 130),
        "heatTarget": _number(value.get("heatTarget"), 0, 0, 130),
        "dismissedAt": _number(value.get("dismissedAt"), int(time.time() * 1000), 0, None),
    }


def _normalize_auto_switch_hold(value: object) -> dict:
    if not isinstance(value, dict):
        return _deepcopy_json(DEFAULT_THERMOSTAT["autoSwitchHold"])
    source = str(value.get("source") or "").strip().lower()
    mode = _normalize_pending_mode(value.get("mode"))
    active = bool(value.get("active")) and source in {"auto", "manual"} and mode
    if not active:
        return _deepcopy_json(DEFAULT_THERMOSTAT["autoSwitchHold"])
    suggested = _normalize_pending_mode(value.get("suggestedMode"))
    reason = str(value.get("reason") or "").strip().lower()[:40]
    return {
        "active": True,
        "source": source,
        "mode": mode,
        "suggestedMode": suggested,
        "reason": reason,
        "dismissed": bool(value.get("dismissed")),
        "createdAt": _number(value.get("createdAt"), int(time.time() * 1000), 0, None),
    }


def _normalize_intimacy_hold(value: object) -> dict:
    default = _deepcopy_json(DEFAULT_THERMOSTAT["intimacyHold"])
    if not isinstance(value, dict):
        return default
    active = bool(value.get("active"))
    started_at = int(_number(value.get("startedAt"), 0, 0, None) or 0)
    expires_at = int(_number(value.get("expiresAt"), 0, 0, None) or 0)

    def saved_target(key: str):
        raw = value.get(key)
        if raw is None or raw == "":
            return None
        return _number(raw, 70, 40, 100)

    if not active:
        return default
    if started_at <= 0:
        started_at = int(time.time() * 1000)
    if expires_at <= 0:
        expires_at = started_at + INTIMACY_HOLD_DURATION_MS
    return {
        "active": True,
        "startedAt": started_at,
        "expiresAt": expires_at,
        "targetTemp": _number(value.get("targetTemp"), INTIMACY_HOLD_TARGET_F, 40, 100),
        "previousTargetTemp": saved_target("previousTargetTemp"),
        "previousLastComfortTarget": saved_target("previousLastComfortTarget"),
    }


def _intimacy_hold_target_f(thermostat: dict | None) -> float:
    return _number(
        (thermostat or {}).get("intimacyHoldTargetTemp"),
        INTIMACY_HOLD_TARGET_F,
        40,
        100,
    )


def _intimacy_hold_is_active(thermostat: dict, *, now_ms: int | None = None) -> bool:
    hold = _normalize_intimacy_hold((thermostat or {}).get("intimacyHold"))
    if not _boolish((thermostat or {}).get("intimacyHoldEnabled", True)) or not hold.get("active"):
        return False
    now = int(now_ms if now_ms is not None else time.time() * 1000)
    return int(hold.get("expiresAt") or 0) > now


def _intimacy_restore_target(thermostat: dict) -> float:
    t = thermostat or {}
    pause = _normalize_pause_function(t.get("pauseFunction"))
    if pause.get("active") and pause.get("previousTargetTemp") is not None:
        return _number(pause.get("previousTargetTemp"), t.get("lastComfortTarget", 70), 40, 100)
    if bool(t.get("away")):
        return _number(t.get("lastComfortTarget"), t.get("targetTemp", 70), 40, 100)
    return _number(t.get("targetTemp"), t.get("lastComfortTarget", 70), 40, 100)


def _start_intimacy_hold(thermostat: dict, *, duration_ms: int | None = None) -> dict:
    now_ms = int(time.time() * 1000)
    duration = int(duration_ms or INTIMACY_HOLD_DURATION_MS)
    duration = max(60_000, min(duration, INTIMACY_HOLD_DURATION_MS))
    current = _merge_thermostat_state(thermostat)
    if not current.get("intimacyHoldEnabled", True):
        return current
    existing_hold = _normalize_intimacy_hold(current.get("intimacyHold"))
    if existing_hold.get("active"):
        # Re-arming an already active (or just-expired) hold restarts the two-hour
        # clock without losing the real comfort target saved by the first press.
        previous_target = existing_hold.get("previousTargetTemp")
        if previous_target is None:
            previous_target = existing_hold.get("previousLastComfortTarget")
        if previous_target is None:
            previous_target = _number(current.get("lastComfortTarget"), 70, 40, 100)
        previous_comfort = existing_hold.get("previousLastComfortTarget")
        if previous_comfort is None:
            previous_comfort = previous_target
    else:
        previous_target = _intimacy_restore_target(current)
        previous_comfort = _number(current.get("lastComfortTarget"), previous_target, 40, 100)
    pause = _normalize_pause_function(current.get("pauseFunction"))
    if pause.get("active"):
        pause.update({
            "active": False,
            "pausedAt": 0,
            "previousTargetTemp": None,
            "previousLastComfortTarget": None,
            "activeEntityIds": [],
            "snoozeUntil": now_ms + duration,
            "countdownAllowed": False,
            "countdownReason": "intimacy-hold",
        })
    current["pauseFunction"] = pause
    current["away"] = False
    current["awaySource"] = ""
    current["manualAwayPresenceLatch"] = None
    current["presenceHomeOverride"] = None
    hold_target = _intimacy_hold_target_f(current)
    current["targetTemp"] = hold_target
    current["lastComfortTarget"] = previous_comfort
    current["intimacyHold"] = {
        "active": True,
        "startedAt": now_ms,
        "expiresAt": now_ms + duration,
        "targetTemp": hold_target,
        "previousTargetTemp": previous_target,
        "previousLastComfortTarget": previous_comfort,
    }
    current["targetRevision"] = int(_number(current.get("targetRevision"), 0, 0, None) or 0) + 1
    current["lastTargetChangeAt"] = now_ms
    current["lastTargetChangeSource"] = "intimacy-hold"
    _clear_auto_away_pending("Intimacy hold activated")
    return _merge_thermostat_state(current)


def _stop_intimacy_hold(thermostat: dict, *, reason: str = "manual") -> dict:
    current = _merge_thermostat_state(thermostat)
    hold = _normalize_intimacy_hold(current.get("intimacyHold"))
    if not hold.get("active"):
        current["intimacyHold"] = _deepcopy_json(DEFAULT_THERMOSTAT["intimacyHold"])
        return _merge_thermostat_state(current)
    restore_target = hold.get("previousTargetTemp")
    if restore_target is None:
        restore_target = hold.get("previousLastComfortTarget")
    if restore_target is None:
        restore_target = current.get("lastComfortTarget", 70)
    restore_comfort = hold.get("previousLastComfortTarget")
    if restore_comfort is None:
        restore_comfort = restore_target
    now_ms = int(time.time() * 1000)
    current["targetTemp"] = _number(restore_target, 70, 40, 100)
    current["lastComfortTarget"] = _number(restore_comfort, current["targetTemp"], 40, 100)
    current["intimacyHold"] = _deepcopy_json(DEFAULT_THERMOSTAT["intimacyHold"])
    if reason == "feature-disabled":
        pause = _normalize_pause_function(current.get("pauseFunction"))
        if pause.get("countdownReason") == "intimacy-hold":
            pause["snoozeUntil"] = 0
            pause["countdownReason"] = ""
            current["pauseFunction"] = pause
    current["targetRevision"] = int(_number(current.get("targetRevision"), 0, 0, None) or 0) + 1
    current["lastTargetChangeAt"] = now_ms
    current["lastTargetChangeSource"] = f"intimacy-hold-{str(reason or 'manual').strip().lower()[:24]}"
    return _merge_thermostat_state(current)


def _apply_intimacy_hold_runtime(thermostat: dict) -> tuple[dict, bool, bool]:
    current = _merge_thermostat_state(thermostat)
    hold = _normalize_intimacy_hold(current.get("intimacyHold"))
    if not hold.get("active"):
        return current, False, False
    now_ms = int(time.time() * 1000)
    if not current.get("intimacyHoldEnabled", True):
        return _stop_intimacy_hold(current, reason="feature-disabled"), False, True
    if int(hold.get("expiresAt") or 0) <= now_ms:
        released = _stop_intimacy_hold(current, reason="expired")
        return released, False, True

    changed = False
    if bool(current.get("away")):
        current["away"] = False
        current["awaySource"] = ""
        current["manualAwayPresenceLatch"] = None
        changed = True
    if current.get("presenceHomeOverride") is not None:
        current["presenceHomeOverride"] = None
        changed = True
    hold_target = _intimacy_hold_target_f(current)
    if abs(_number(current.get("targetTemp"), hold_target, 40, 100) - hold_target) >= 0.001:
        current["targetTemp"] = hold_target
        changed = True
    if abs(_number(hold.get("targetTemp"), hold_target, 40, 100) - hold_target) >= 0.001:
        hold["targetTemp"] = hold_target
        changed = True
    current["intimacyHold"] = hold
    _clear_auto_away_pending("Intimacy hold is active")
    return _merge_thermostat_state(current), True, changed


def _merge_thermostat_state(existing: dict | None = None, incoming: dict | None = None) -> dict:
    base = _deepcopy_json(DEFAULT_THERMOSTAT)
    auto_away_people_explicit = False
    for source_index, source in enumerate((existing or {}, incoming or {})):
        if not isinstance(source, dict):
            continue
        if isinstance(source.get("thermostat"), dict):
            source = source["thermostat"]

        if "name" in source:
            name = str(source.get("name") or "").strip()
            if name:
                base["name"] = name[:80]
        if "currentTempSource" in source:
            base["currentTempSource"] = str(source.get("currentTempSource") or "virtual").strip()[:80] or "virtual"
        if "currentTempSourceName" in source:
            base["currentTempSourceName"] = str(source.get("currentTempSourceName") or "Virtual Temp").strip()[:120] or "Virtual Temp"
        if "outdoorTempSource" in source:
            base["outdoorTempSource"] = str(source.get("outdoorTempSource") or "").strip()[:80]
        if "outdoorTempSourceName" in source:
            base["outdoorTempSourceName"] = str(source.get("outdoorTempSourceName") or "").strip()[:120]

        hvac_mode = source.get("hvac_mode", source.get("hvacMode", source.get("mode")))
        if hvac_mode is not None:
            base["mode"] = _normalize_mode(hvac_mode, base["mode"])

        fan_mode = source.get("fan_mode", source.get("fanMode", source.get("fan")))
        if fan_mode is not None:
            base["fan"] = _normalize_fan(fan_mode, base["fan"])
        if "kidMode" in source:
            base["kidMode"] = _boolish(source.get("kidMode"))

        preset = source.get("preset_mode", source.get("presetMode"))
        if "away" in source:
            base["away"] = bool(source.get("away"))
        elif preset is not None:
            base["away"] = str(preset).strip().lower() == "away"
        if "awaySource" in source:
            base["awaySource"] = _normalize_away_source(source.get("awaySource"))
        if "manualAwayPresenceLatch" in source:
            base["manualAwayPresenceLatch"] = _normalize_manual_away_presence_latch(source.get("manualAwayPresenceLatch"))
        if "presenceHomeOverride" in source:
            base["presenceHomeOverride"] = _normalize_presence_home_override(source.get("presenceHomeOverride"))
        if "intimacyHoldEnabled" in source:
            base["intimacyHoldEnabled"] = _boolish(source.get("intimacyHoldEnabled"))
        if "intimacyHoldTargetTemp" in source:
            base["intimacyHoldTargetTemp"] = _number(
                source.get("intimacyHoldTargetTemp"),
                INTIMACY_HOLD_TARGET_F,
                40,
                100,
            )
        if "intimacyHold" in source:
            base["intimacyHold"] = _normalize_intimacy_hold(source.get("intimacyHold"))
        if "preAwayTargetTemp" in source:
            raw_pre_away_target = source.get("preAwayTargetTemp")
            if raw_pre_away_target is None or raw_pre_away_target == "":
                base["preAwayTargetTemp"] = None
            else:
                base["preAwayTargetTemp"] = _number(raw_pre_away_target, base.get("lastComfortTarget", 70), 40, 100)

        if "heatLocked" in source:
            base["heatLocked"] = _boolish(source.get("heatLocked"))
        if "coolLocked" in source:
            base["coolLocked"] = _boolish(source.get("coolLocked"))
        air_mode_value = source.get("airControlMode", source.get("airSwitchMode", source.get("airSourceMode", None)))
        if air_mode_value is not None:
            legacy_mode = _normalize_air_control_mode(air_mode_value, base.get("airControlMode", "internal"))
            base["airControlMode"] = legacy_mode
            # Migration for state written before independent routing existed.
            # Once any independent mode is present, never let the lossy legacy
            # flag overwrite the unchanged side during a partial update.
            has_independent_mode = any(key in source for key in (
                "roomTempControlMode", "roomTempSourceMode", "temperatureSourceMode",
                "heatControlMode", "heatSourceMode",
                "coolControlMode", "coolSourceMode",
                "fanControlMode", "fanSourceMode",
            ))
            if not has_independent_mode:
                base["heatControlMode"] = legacy_mode
                base["coolControlMode"] = legacy_mode
        for dst_key, aliases in (
            ("roomTempControlMode", ("roomTempControlMode", "roomTempSourceMode", "temperatureSourceMode")),
            ("heatControlMode", ("heatControlMode", "heatSourceMode")),
            ("coolControlMode", ("coolControlMode", "coolSourceMode")),
            ("fanControlMode", ("fanControlMode", "fanSourceMode")),
        ):
            for alias in aliases:
                if alias in source:
                    base[dst_key] = _normalize_air_control_mode(source.get(alias), base.get(dst_key, "internal"))
                    break
        for dst_key, aliases in (
            ("externalHeatEntity", ("externalHeatEntity", "externalHeatControlEntity", "externalHeatEntry", "heatControlEntity")),
            ("externalCoolEntity", ("externalCoolEntity", "externalCoolControlEntity", "externalCoolEntry", "coolControlEntity")),
            ("externalFanEntity", ("externalFanEntity", "externalFanControlEntity", "externalFanEntry", "fanControlEntity")),
        ):
            for alias in aliases:
                if alias in source:
                    base[dst_key] = _normalize_external_air_entity(source.get(alias))
                    break
        source_has_auto_away_people = _source_has_auto_away_people(source)
        if "people" in source:
            base["people"] = _normalize_person_entries(source.get("people"))
            # Migration only: older builds used `people` for both the home-screen
            # presence strip and Auto Away/Home. Copy the saved list into the new
            # Auto Away list when reading old state, but do not let future person
            # tracking edits keep changing the Auto Away users.
            if source_index == 0 and not auto_away_people_explicit and not _source_has_auto_away_people(source) and not base.get("autoAwayPeople"):
                base["autoAwayPeople"] = _normalize_person_entries(source.get("people"))
        if source_has_auto_away_people:
            auto_away_people_explicit = True
            base["autoAwayPeople"] = _normalize_person_entries(_auto_away_people_from_source(source))
        if "schedules" in source:
            base["schedules"] = _normalize_schedule_entries(source.get("schedules"))
        if "pauseFunction" in source:
            base["pauseFunction"] = _normalize_pause_function(source.get("pauseFunction"))

        for key, fallback, minimum, maximum in (
            ("currentTemp", base["currentTemp"], -40, 130),
            ("currentTempUpdatedAt", base.get("currentTempUpdatedAt", 0), 0, None),
            ("virtualTempOverrideUntil", base.get("virtualTempOverrideUntil", 0), 0, None),
            ("targetTemp", base["targetTemp"], 40, 100),
            ("lastComfortTarget", base["lastComfortTarget"], 40, 100),
            ("lastPanelTargetTemp", base.get("lastPanelTargetTemp", 0), 0, 130),
            ("lastPanelTargetRequestAt", base.get("lastPanelTargetRequestAt", 0), 0, None),
            ("lastScheduleOverrideAt", base.get("lastScheduleOverrideAt", 0), 0, None),
            ("lastPanelModeRequestAt", base.get("lastPanelModeRequestAt", 0), 0, None),
            ("targetRevision", base.get("targetRevision", 0), 0, None),
            ("modeRevision", base.get("modeRevision", 0), 0, None),
            ("lastTargetChangeAt", base.get("lastTargetChangeAt", 0), 0, None),
            ("lastModeChangeAt", base.get("lastModeChangeAt", 0), 0, None),
            # Match the values the native settings screen actually offers.
            # Otherwise the UI can show “saved” while the backend silently
            # clamps values like Heat Away 40 or Cool Away 100 back to older
            # limits.
            ("awayHeat", base["awayHeat"], 40, 75),
            ("awayCool", base["awayCool"], 75, 100),
            ("safetyLow", base.get("safetyLow", base.get("awayHeat", 55)), 40, 75),
            ("safetyHigh", base.get("safetyHigh", base.get("awayCool", 85)), 75, 100),
            ("humidity", base["humidity"], 0, 100),
            ("outdoorTemp", base["outdoorTemp"], -40, 130),
            ("outdoorWindSpeed", base.get("outdoorWindSpeed", 0), 0, 250),
            ("autoCoolOutdoorTarget", base["autoCoolOutdoorTarget"], 40, 100),
            ("autoHeatOutdoorTarget", base["autoHeatOutdoorTarget"], 40, 100),
            ("autoChangeoverLockoutMinutes", base["autoChangeoverLockoutMinutes"], 0, 720),
            ("manualChangeoverLockoutMinutes", base.get("manualChangeoverLockoutMinutes", MANUAL_CHANGEOVER_LOCKOUT_MINUTES), 0, 60),
            ("temperatureDifferential", base.get("temperatureDifferential", 0), 0, 5),
            ("heatMinimumRuntimeMinutes", base.get("heatMinimumRuntimeMinutes", 2), 1, 30),
            ("coolMinimumRuntimeMinutes", base.get("coolMinimumRuntimeMinutes", 2), 1, 30),
            ("coolFanRemainOnMinutes", base["coolFanRemainOnMinutes"], 0, 15),
            ("autoLockoutUntil", base["autoLockoutUntil"], 0, None),
            ("manualLockoutUntil", base.get("manualLockoutUntil", 0), 0, None),
            ("lastHeatRunAt", base["lastHeatRunAt"], 0, None),
            ("lastCoolRunAt", base["lastCoolRunAt"], 0, None),
            ("equipmentLastHeatRunAt", base.get("equipmentLastHeatRunAt", 0), 0, None),
            ("equipmentLastCoolRunAt", base.get("equipmentLastCoolRunAt", 0), 0, None),
            ("lastManualChangeoverBypassAt", base.get("lastManualChangeoverBypassAt", 0), 0, None),
            ("heatCycleStartedAt", base.get("heatCycleStartedAt", 0), 0, None),
            ("coolCycleStartedAt", base.get("coolCycleStartedAt", 0), 0, None),
            ("heatCycleStoppedAt", base.get("heatCycleStoppedAt", 0), 0, None),
            ("coolCycleStoppedAt", base.get("coolCycleStoppedAt", 0), 0, None),
            ("coolFanHoldUntil", base["coolFanHoldUntil"], 0, None),
        ):
            if key in source:
                base[key] = _number(source.get(key), fallback, minimum, maximum)

        if "outdoorWindUnit" in source:
            wind_unit = str(source.get("outdoorWindUnit") or "").strip()
            base["outdoorWindUnit"] = (wind_unit or "mph")[:16]

        if "temperature" in source:
            base["targetTemp"] = _number(source.get("temperature"), base["targetTemp"], 45, 95)
        if "target_temperature" in source:
            base["targetTemp"] = _number(source.get("target_temperature"), base["targetTemp"], 45, 95)
        if "current_temperature" in source:
            base["currentTemp"] = _number(source.get("current_temperature"), base["currentTemp"], -40, 130)
        if "currentTempUpdatedAt" in source or "current_temp_updated_at" in source:
            base["currentTempUpdatedAt"] = _number(source.get("currentTempUpdatedAt", source.get("current_temp_updated_at")), base.get("currentTempUpdatedAt", 0), 0, None)

        if "autoActiveMode" in source:
            active = str(source.get("autoActiveMode") or base.get("autoActiveMode") or "cool").strip().lower()
            if active in {"heat", "cool"}:
                base["autoActiveMode"] = active
        if "autoPendingMode" in source:
            pending = str(source.get("autoPendingMode") or "").strip().lower()
            base["autoPendingMode"] = pending if pending in {"", "heat", "cool"} else ""
        if "manualPendingMode" in source:
            pending = str(source.get("manualPendingMode") or "").strip().lower()
            base["manualPendingMode"] = pending if pending in {"", "heat", "cool"} else ""
        if "heatRelayWasOn" in source:
            base["heatRelayWasOn"] = bool(source.get("heatRelayWasOn"))
        if "coolRelayWasOn" in source:
            base["coolRelayWasOn"] = bool(source.get("coolRelayWasOn"))
        if "lastManualChangeoverBypassMode" in source:
            bypass_mode = str(source.get("lastManualChangeoverBypassMode") or "").strip().lower()
            base["lastManualChangeoverBypassMode"] = bypass_mode if bypass_mode in {"", "heat", "cool"} else ""
        if "lastPanelModeRequestMode" in source:
            panel_mode = str(source.get("lastPanelModeRequestMode") or "").strip().lower()
            base["lastPanelModeRequestMode"] = panel_mode if panel_mode in {"", "off", "heat", "cool"} else ""
        if "lastTargetChangeSource" in source:
            base["lastTargetChangeSource"] = str(source.get("lastTargetChangeSource") or "unknown").strip().lower()[:80] or "unknown"
        if "lastModeChangeSource" in source:
            base["lastModeChangeSource"] = str(source.get("lastModeChangeSource") or "unknown").strip().lower()[:80] or "unknown"
        if "autoSwitchNotice" in source:
            base["autoSwitchNotice"] = _normalize_auto_switch_notice(source.get("autoSwitchNotice"))
        if "autoSwitchNoticeDismissed" in source:
            base["autoSwitchNoticeDismissed"] = _normalize_auto_switch_notice_dismissed(source.get("autoSwitchNoticeDismissed"))
        if "autoSwitchHold" in source:
            base["autoSwitchHold"] = _normalize_auto_switch_hold(source.get("autoSwitchHold"))

        incoming_limits = source.get("limits") if isinstance(source.get("limits"), dict) else {}
        for mode in ("cool", "heat", "auto"):
            current = base["limits"].get(mode) or DEFAULT_THERMOSTAT["limits"][mode]
            update = incoming_limits.get(mode) if isinstance(incoming_limits.get(mode), dict) else {}
            low = _intish(update.get("min", current.get("min")), current.get("min"), 40, 100)
            high = _intish(update.get("max", current.get("max")), current.get("max"), low + 2, 100)
            base["limits"][mode] = {"min": min(low, high - 2), "max": high}

    base["safetyLow"] = int(max(40, min(75, round(_number(base.get("safetyLow"), base.get("awayHeat", 55), 40, 75)))))
    base["safetyHigh"] = int(max(base["safetyLow"] + 2, min(100, round(_number(base.get("safetyHigh"), base.get("awayCool", 85), 75, 100)))))
    base["autoHeatOutdoorTarget"] = min(base["autoHeatOutdoorTarget"], base["autoCoolOutdoorTarget"] - 1)
    base["mode"] = _allowed_mode_for_locks(base["mode"], base, base["mode"])
    if base.get("autoActiveMode") == "heat" and base.get("heatLocked"):
        base["autoActiveMode"] = "cool" if not base.get("coolLocked") else ""
    if base.get("autoActiveMode") == "cool" and base.get("coolLocked"):
        base["autoActiveMode"] = "heat" if not base.get("heatLocked") else ""
    if base.get("autoPendingMode") == "heat" and base.get("heatLocked"):
        base["autoPendingMode"] = ""
    if base.get("autoPendingMode") == "cool" and base.get("coolLocked"):
        base["autoPendingMode"] = ""
    if base.get("manualPendingMode") == "heat" and base.get("heatLocked"):
        base["manualPendingMode"] = ""
        base["manualLockoutUntil"] = 0
    if base.get("manualPendingMode") == "cool" and base.get("coolLocked"):
        base["manualPendingMode"] = ""
        base["manualLockoutUntil"] = 0
    hold_mode = base.get("autoSwitchHold", {}).get("mode") if isinstance(base.get("autoSwitchHold"), dict) else ""
    if (hold_mode == "heat" and base.get("heatLocked")) or (hold_mode == "cool" and base.get("coolLocked")):
        base["autoSwitchHold"] = _deepcopy_json(DEFAULT_THERMOSTAT["autoSwitchHold"])
    if base.get("heatLocked") and base.get("coolLocked"):
        base["autoActiveMode"] = ""
        base["autoPendingMode"] = ""
        base["autoLockoutUntil"] = 0
        base["manualPendingMode"] = ""
        base["manualLockoutUntil"] = 0
        base["autoSwitchNotice"] = _deepcopy_json(DEFAULT_THERMOSTAT["autoSwitchNotice"])
        base["autoSwitchNoticeDismissed"] = _deepcopy_json(DEFAULT_THERMOSTAT["autoSwitchNoticeDismissed"])
        base["autoSwitchHold"] = _deepcopy_json(DEFAULT_THERMOSTAT["autoSwitchHold"])
        base["coolFanHoldUntil"] = 0
        base["coolRelayWasOn"] = False
    base["awaySource"] = _normalize_away_source(base.get("awaySource"))
    base["manualAwayPresenceLatch"] = _normalize_manual_away_presence_latch(base.get("manualAwayPresenceLatch"))
    base["presenceHomeOverride"] = _normalize_presence_home_override(base.get("presenceHomeOverride"))
    base["pauseFunction"] = _normalize_pause_function(base.get("pauseFunction"))
    if not base["pauseFunction"].get("entries"):
        base["pauseFunction"]["active"] = False
        base["pauseFunction"]["activeEntityIds"] = []
        base["pauseFunction"]["snoozeUntil"] = 0
        base["pauseFunction"]["countdownAllowed"] = False
        base["pauseFunction"]["countdownReason"] = ""
    if not base["pauseFunction"].get("active"):
        base["pauseFunction"]["pausedAt"] = 0
        base["pauseFunction"]["previousTargetTemp"] = None
        base["pauseFunction"]["previousLastComfortTarget"] = None
        base["pauseFunction"]["activeEntityIds"] = []
    if not base["away"]:
        base["awaySource"] = ""
        base["manualAwayPresenceLatch"] = None
    elif base["awaySource"] != "manual":
        base["manualAwayPresenceLatch"] = None
    override_reason = str((base.get("presenceHomeOverride") or {}).get("reason") or "").strip().lower()
    if base["away"] or (not base.get("autoAwayPeople") and override_reason != "arriving"):
        # Indefinite Return Home overrides only matter when Auto Away has people
        # to evaluate. Arriving is an explicit timed panel state and must remain
        # visible/toggleable even on a thermostat that has no Auto Away users.
        base["presenceHomeOverride"] = None
    mode_limits = base["limits"].get(base["mode"], {"min": 45, "max": 95})
    if not base["away"] and not base.get("pauseFunction", {}).get("active"):
        base["targetTemp"] = _number(base["targetTemp"], 70, mode_limits.get("min"), mode_limits.get("max"))
        base["lastComfortTarget"] = _number(base["lastComfortTarget"], base["targetTemp"], mode_limits.get("min"), mode_limits.get("max"))
    if _intimacy_hold_is_active(base):
        # This override intentionally owns the comfort setpoint even when the
        # configured normal-mode range would otherwise clamp the selected hold
        # temperature. Equipment safety limits remain independent.
        hold_target = _intimacy_hold_target_f(base)
        base["targetTemp"] = hold_target
        if isinstance(base.get("intimacyHold"), dict):
            base["intimacyHold"]["targetTemp"] = hold_target
        base["away"] = False
        base["awaySource"] = ""
        base["manualAwayPresenceLatch"] = None
        base["presenceHomeOverride"] = None
    # An Internal output must never retain an old Home Assistant target.  Older
    # builds kept the last selected entity even after the route changed back to
    # local GPIO.  The runtime correctly wanted the external output OFF, but the
    # stale entity made it repeatedly send switch.turn_off to equipment that no
    # longer belonged to this thermostat. Scrub those inactive assignments while
    # normalizing so old state repairs itself on the next read/write.
    for kind, mode_key, entity_key in (
        ("heat", "heatControlMode", "externalHeatEntity"),
        ("cool", "coolControlMode", "externalCoolEntity"),
        ("fan", "fanControlMode", "externalFanEntity"),
    ):
        if _normalize_air_control_mode(base.get(mode_key), "internal") != "external":
            base[entity_key] = None

    # Preserve a meaningful legacy value for older clients. Mixed routing cannot
    # be represented by the old flag, so only report External when both sides are.
    base["airControlMode"] = "external" if (
        _normalize_air_control_mode(base.get("heatControlMode"), "internal") == "external"
        and _normalize_air_control_mode(base.get("coolControlMode"), "internal") == "external"
    ) else "internal"
    return base


THERMOSTAT_PERSIST_KEYS = (
    "name",
    "kidMode",
    "currentTempSource",
    "currentTempSourceName",
    "targetTemp",
    "lastComfortTarget",
    "preAwayTargetTemp",
    "targetRevision",
    "lastTargetChangeSource",
    "lastTargetChangeAt",
    "lastScheduleOverrideAt",
    "mode",
    "modeRevision",
    "lastModeChangeSource",
    "lastModeChangeAt",
    "fan",
    "away",
    "awaySource",
    "manualAwayPresenceLatch",
    "presenceHomeOverride",
    "intimacyHoldEnabled",
    "intimacyHoldTargetTemp",
    "intimacyHold",
    "awayHeat",
    "awayCool",
    "safetyLow",
    "safetyHigh",
    "autoCoolOutdoorTarget",
    "autoHeatOutdoorTarget",
    "autoChangeoverLockoutMinutes",
    "manualChangeoverLockoutMinutes",
    "temperatureDifferential",
    "heatMinimumRuntimeMinutes",
    "coolMinimumRuntimeMinutes",
    "coolFanRemainOnMinutes",
    "airControlMode",
    "roomTempControlMode",
    "heatControlMode",
    "coolControlMode",
    "fanControlMode",
    "externalHeatEntity",
    "externalCoolEntity",
    "externalFanEntity",
    "heatLocked",
    "coolLocked",
    "people",
    "autoAwayPeople",
    "schedules",
    "autoActiveMode",
    "limits",
)

THERMOSTAT_RUNTIME_KEYS = (
    "currentTemp",
    "currentTempUpdatedAt",
    "virtualTempOverrideUntil",
    "humidity",
    "outdoorTemp",
    "outdoorWindSpeed",
    "outdoorWindUnit",
    "outdoorTempSource",
    "outdoorTempSourceName",
    "autoPendingMode",
    "autoLockoutUntil",
    "manualPendingMode",
    "manualLockoutUntil",
    "lastPanelTargetTemp",
    "lastPanelTargetRequestAt",
    "lastPanelModeRequestMode",
    "lastPanelModeRequestAt",
    "lastHeatRunAt",
    "lastCoolRunAt",
    "equipmentLastHeatRunAt",
    "equipmentLastCoolRunAt",
    "lastManualChangeoverBypassMode",
    "lastManualChangeoverBypassAt",
    "heatRelayWasOn",
    "coolRelayWasOn",
    "heatCycleStartedAt",
    "coolCycleStartedAt",
    "heatCycleStoppedAt",
    "coolCycleStoppedAt",
    "coolFanHoldUntil",
    "autoSwitchNotice",
    "autoSwitchNoticeDismissed",
    "autoSwitchHold",
    "relays",
    "relayFan",
    "relayHeat",
    "relayCool",
    "hvacAction",
    "hvac_action",
    "safetyMode",
    "presetMode",
    "preset_mode",
)


def _thermostat_persist_payload(thermostat: dict) -> dict:
    """Return only long-term thermostat settings that are worth SD-card persistence.

    Live runtime fields such as current readings, auto-switch notices, relay
    flags, lockout timers, and the active door/comfort pause state stay in RAM.
    That keeps the controller working like a normal local thermostat during a
    Wi-Fi outage without turning every sensor/update loop into an SD-card write.
    """
    safe = _merge_thermostat_state(thermostat)
    persistent = {key: _deepcopy_json(safe.get(key)) for key in THERMOSTAT_PERSIST_KEYS}
    pause = safe.get("pauseFunction") if isinstance(safe.get("pauseFunction"), dict) else {}
    # Door/entry pause is a runtime state. If a save occurs while comfort is
    # paused, keep the long-term saved target at the original comfort target
    # instead of permanently saving the temporary away setpoint.
    if bool(pause.get("active")) and pause.get("previousTargetTemp") is not None:
        persistent["targetTemp"] = pause.get("previousTargetTemp")
    if bool(pause.get("active")) and pause.get("previousLastComfortTarget") is not None:
        persistent["lastComfortTarget"] = pause.get("previousLastComfortTarget")
    persistent["pauseFunction"] = {
        "durationMinutes": _number(pause.get("durationMinutes"), 5, 1, 60),
        "maxResumesPerHour": int(_number(pause.get("maxResumesPerHour"), 0, 0, 100)),
        "entries": _deepcopy_json(pause.get("entries") if isinstance(pause.get("entries"), list) else []),
        "active": False,
        "pausedAt": 0,
        "previousTargetTemp": None,
        "previousLastComfortTarget": None,
        "activeEntityIds": [],
        "snoozeUntil": 0,
        "countdownAllowed": False,
        "countdownReason": "",
    }
    return persistent


def _thermostat_record_for_disk(record: dict) -> dict:
    return {
        "version": int(record.get("version", 1) or 1),
        "updatedAt": int(record.get("updatedAt", 0) or 0),
        "thermostat": _thermostat_persist_payload(record.get("thermostat") or {}),
    }


_CONFIG_DISK_TRANSACTION_LOCK = threading.RLock()

def _atomic_write_json_unlocked(path: Path, record: dict) -> None:
    """Durably write JSON without leaving a half-written file on SD-card power loss."""
    path.parent.mkdir(parents=True, exist_ok=True)
    temp_path = path.with_name(f".{path.name}.tmp")
    body = json.dumps(record, indent=2, sort_keys=True).encode("utf-8")
    # Do not churn SD-card blocks for identical durable configuration. Keep
    # the existing atomic replace/fsync path whenever bytes actually change.
    try:
        if path.read_bytes() == body:
            return
    except FileNotFoundError:
        pass
    with temp_path.open("wb") as handle:
        handle.write(body)
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(temp_path, path)
    try:
        directory_fd = os.open(str(path.parent), os.O_RDONLY)
        try:
            os.fsync(directory_fd)
        finally:
            os.close(directory_fd)
    except Exception:
        pass



def _atomic_write_json(path: Path, record: dict) -> None:
    with _CONFIG_DISK_TRANSACTION_LOCK:
        _atomic_write_json_unlocked(path, record)



_DEVICE_INTERNET_CONFIG_LOCK = threading.RLock()
def _shared_panel_origin() -> str:
    try:
        return str(_stable_panel_serial() or "").strip()[:120]
    except Exception:
        return ""


def _shared_panel_peer_urls() -> list[str]:
    try:
        record = _read_panel_config_record()
        config = record.get("config") if isinstance(record, dict) else {}
        integrations = config.get("integrations") if isinstance(config, dict) and isinstance(config.get("integrations"), dict) else {}
        ha = integrations.get("homeAssistant") if isinstance(integrations.get("homeAssistant"), dict) else {}
        ha_url = str(ha.get("url") or "").strip()
        token = str(ha.get("token") or "").strip()
        if not ha_url or not token:
            return []
        local_name = str((_read_thermostat_record().get("thermostat") or {}).get("name") or "")
        peers = _fetch_ha_sync_thermostats(ha_url, token, [], local_name)
    except Exception as exc:
        print(f"Panel peer discovery error: {exc}", flush=True)
        return []
    urls: list[str] = []
    seen: set[str] = set()
    for peer in peers:
        panel_url = str((peer or {}).get("panelUrl") or "").strip()
        if not panel_url:
            continue
        try:
            panel_url = _house_sync_safe_panel_url(panel_url)
        except Exception:
            continue
        if panel_url in seen:
            continue
        seen.add(panel_url)
        urls.append(panel_url)
    return urls


# Volume Lock is shared by Home Assistant media-player entity, not thermostat.
# Its own record avoids copying unrelated panel settings between thermostats.
_VOLUME_LOCK_SHARED_FILE = DATA_DIR / "volume-lock-shared.json"
_VOLUME_LOCK_SHARED_LOCK = threading.RLock()
_VOLUME_LOCK_RECONCILE_LOCK = threading.Lock()
_VOLUME_LOCK_LAST_RECONCILE = 0.0
_VOLUME_LOCK_RECONCILING = False


def _volume_lock_shared_record() -> dict:
    try:
        raw = json.loads(_VOLUME_LOCK_SHARED_FILE.read_text(encoding="utf-8"))
        return raw if isinstance(raw, dict) else {}
    except (OSError, ValueError):
        return {}


def _volume_lock_shared_validate(entry: object) -> dict:
    if not isinstance(entry, dict):
        raise ValueError("Invalid Volume Lock record")
    player = str(entry.get("player") or "").strip().lower()
    if not player.startswith("media_player.") or len(player) > 180:
        raise ValueError("Invalid media player")
    settings = entry.get("settings")
    if not isinstance(settings, dict):
        raise ValueError("Invalid Volume Lock settings")
    days = sorted({int(d) for d in settings.get("days", []) if str(d) in map(str, range(7))})
    def valid_time(value, default):
        t = str(value or default)
        if len(t) == 5 and t[2] == ":" and t[:2].isdigit() and t[3:].isdigit() and int(t[:2]) < 24 and int(t[3:]) < 60:
            return t
        return default
    return {
        "player": player,
        "settings": {
            "active": bool(settings.get("active", False)),
            "autoEnabled": bool(settings.get("autoEnabled", False)),
            "days": days,
            "startTime": valid_time(settings.get("startTime"), "08:00"),
            "endTime": valid_time(settings.get("endTime"), "22:00"),
            "maxVolume": max(1, min(100, int(settings.get("maxVolume", 50)))),
            "lastScheduleEventKey": str(settings.get("lastScheduleEventKey") or "")[:80],
        },
        "updatedAt": max(0, int(entry.get("updatedAt") or 0)),
        "origin": str(entry.get("origin") or "")[:120],
    }


def _volume_lock_shared_apply(payload: object, *, incoming: bool) -> dict:
    candidate = _volume_lock_shared_validate(payload)
    with _VOLUME_LOCK_SHARED_LOCK:
        records = _volume_lock_shared_record()
        player = candidate["player"]
        old = records.get(player) or {}
        if incoming:
            new_key = (candidate["updatedAt"], candidate["origin"])
            old_key = (int(old.get("updatedAt") or 0), str(old.get("origin") or ""))
            if new_key <= old_key:
                return {"ok": True, "changed": False, "record": old}
        else:
            candidate["updatedAt"] = max(int(time.time() * 1000), int(old.get("updatedAt") or 0) + 1)
            candidate["origin"] = _shared_panel_origin()
        records[player] = candidate
        _atomic_write_json(_VOLUME_LOCK_SHARED_FILE, records)
    if not incoming:
        threading.Thread(target=_volume_lock_shared_broadcast, args=(candidate,), daemon=True).start()
    return {"ok": True, "changed": True, "record": candidate}


def _volume_lock_shared_peer_request(url: str, *, payload: dict | None = None) -> dict:
    base = _house_sync_safe_panel_url(url)
    target = base + "/api/audio/volume-lock/shared" + ("/sync" if payload is not None else "")
    body = json.dumps(payload).encode("utf-8") if payload is not None else None
    req = request.Request(target, data=body, method="POST" if payload is not None else "GET",
                          headers={"Accept": "application/json", "Content-Type": "application/json", "Connection": "close"})
    with request.urlopen(req, timeout=max(2.0, HA_REQUEST_TIMEOUT_SECONDS)) as resp:
        return json.loads(resp.read().decode("utf-8") or "{}")


def _volume_lock_shared_broadcast(entry: dict) -> None:
    for url in _shared_panel_peer_urls():
        try:
            _volume_lock_shared_peer_request(url, payload=entry)
        except Exception as exc:
            print(f"Volume Lock peer delivery failed {url}: {exc}", flush=True)


def _volume_lock_shared_reconcile() -> None:
    records = _volume_lock_shared_record()
    peers = []
    for url in _shared_panel_peer_urls():
        try:
            remote = _volume_lock_shared_peer_request(url).get("records") or {}
            if isinstance(remote, dict):
                peers.append((url, remote))
                for entry in remote.values():
                    try:
                        validated = _volume_lock_shared_validate(entry)
                        _volume_lock_shared_apply(validated, incoming=True)
                    except (TypeError, ValueError):
                        pass
        except Exception as exc:
            print(f"Volume Lock peer fetch failed {url}: {exc}", flush=True)
    newest = _volume_lock_shared_record()
    for url, remote in peers:
        for player, entry in newest.items():
            other = remote.get(player) or {}
            if (int(entry["updatedAt"]), entry["origin"]) > (int(other.get("updatedAt") or 0), str(other.get("origin") or "")):
                try:
                    _volume_lock_shared_peer_request(url, payload=entry)
                except Exception:
                    pass


def _volume_lock_shared_reconcile_if_due() -> None:
    global _VOLUME_LOCK_LAST_RECONCILE, _VOLUME_LOCK_RECONCILING
    with _VOLUME_LOCK_RECONCILE_LOCK:
        if _VOLUME_LOCK_RECONCILING or time.monotonic() - _VOLUME_LOCK_LAST_RECONCILE < 15:
            return
        _VOLUME_LOCK_RECONCILING = True
        _VOLUME_LOCK_LAST_RECONCILE = time.monotonic()
    def task():
        global _VOLUME_LOCK_RECONCILING
        try:
            _volume_lock_shared_reconcile()
        finally:
            with _VOLUME_LOCK_RECONCILE_LOCK:
                _VOLUME_LOCK_RECONCILING = False
    threading.Thread(target=task, daemon=True).start()


def _schedule_entries_from_object(value: object) -> list[dict] | None:
    """Extract an explicit schedule list from known old/new storage shapes.

    Returns None when no schedule field is present. Returns [] when a schedule
    field is explicitly present but empty, which lets an intentional clear stay
    cleared instead of being restored from older backups.
    """
    candidates: list[object] = []

    def add_candidates(obj: object) -> None:
        if not isinstance(obj, dict):
            return
        candidates.append(obj.get("schedules"))
        for key in ("schedule", "scheduleConfig", "thermostatSchedule", "thermostatSchedules"):
            candidates.append(obj.get(key))

    add_candidates(value)
    if isinstance(value, dict):
        thermostat = value.get("thermostat")
        add_candidates(thermostat)
        config = value.get("config")
        add_candidates(config)
        if isinstance(config, dict):
            add_candidates(config.get("thermostat"))

    for candidate in candidates:
        if isinstance(candidate, list):
            return _normalize_schedule_entries(candidate)
        if isinstance(candidate, dict):
            inner = candidate.get("schedules") or candidate.get("items") or candidate.get("entries")
            if isinstance(inner, list):
                return _normalize_schedule_entries(inner)
    return None


def _read_schedule_entries_from_file(path: Path) -> list[dict] | None:
    if not path.exists():
        return None
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    return _schedule_entries_from_object(raw)


def _schedule_backup_roots() -> list[Path]:
    roots: list[Path] = []
    for candidate in (Path.home(), Path("/home/david"), Path("/home/pi")):
        try:
            if candidate.exists():
                root = candidate / "thermostat-pi-data-backups"
                if root not in roots:
                    roots.append(root)
        except Exception:
            continue
    return roots


def _schedules_from_recent_update_backups() -> list[dict]:
    backup_dirs: list[Path] = []
    for root in _schedule_backup_roots():
        try:
            backup_dirs.extend([p for p in root.iterdir() if p.is_dir()])
        except Exception:
            continue
    backup_dirs.sort(key=lambda p: p.stat().st_mtime if p.exists() else 0, reverse=True)
    for folder in backup_dirs[:30]:
        for filename in (
            "thermostat-schedules.json",
            "thermostat-schedules.backup.json",
            "thermostat-state.json",
            "panel-config.json",
        ):
            schedules = _read_schedule_entries_from_file(folder / filename)
            if schedules:
                return schedules
    return []


def _fallback_saved_schedules() -> list[dict]:
    # A dedicated schedule file is authoritative when present. If it explicitly
    # contains an empty list, the user intentionally deleted all schedules.
    for path in (THERMOSTAT_SCHEDULES_FILE, THERMOSTAT_SCHEDULES_BACKUP_FILE):
        schedules = _read_schedule_entries_from_file(path)
        if schedules is not None:
            return schedules

    legacy_schedules = _legacy_panel_config_schedules()
    if legacy_schedules:
        return legacy_schedules

    return _schedules_from_recent_update_backups()


def _write_schedule_backup(schedules: object) -> None:
    # Hold the transaction lock for read/compare/write of BOTH schedule files.
    with _CONFIG_DISK_TRANSACTION_LOCK:
        _write_schedule_backup_locked(schedules)


def _write_schedule_backup_locked(schedules: object) -> None:
    safe = _normalize_schedule_entries(schedules)
    # Schedule persistence is event-driven. Repeated updates with the same
    # normalized entries must not change updatedAt or rewrite either SD file.
    primary = _backup_read_optional_json(THERMOSTAT_SCHEDULES_FILE)
    recovery = _backup_read_optional_json(THERMOSTAT_SCHEDULES_BACKUP_FILE)
    if (isinstance(primary, dict) and isinstance(recovery, dict)
            and primary.get("schedules") == safe
            and recovery.get("schedules") == safe
            and primary.get("version") == 1
            and recovery.get("version") == 1):
        return
    # Reuse the timestamp and contents of an existing valid copy when only
    # the other copy needs repair, avoiding an unnecessary second rewrite.
    existing = primary if isinstance(primary, dict) and primary.get("schedules") == safe and primary.get("version") == 1 else None
    if existing is None and isinstance(recovery, dict) and recovery.get("schedules") == safe and recovery.get("version") == 1:
        existing = recovery
    record = existing if existing is not None else {"version": 1, "updatedAt": int(time.time()), "schedules": safe}
    _atomic_write_json(THERMOSTAT_SCHEDULES_FILE, record)
    # An explicit empty list is a deliberate deletion. Mirror it into the
    # recovery copy as well so deleted schedules cannot reappear later.
    _atomic_write_json(THERMOSTAT_SCHEDULES_BACKUP_FILE, record)


def _legacy_panel_config_schedules() -> list[dict]:
    """Return schedules saved in old panel config locations, if any."""
    try:
        record = _read_panel_config_record()
        config = record.get("config") if isinstance(record, dict) else {}
        if not isinstance(config, dict):
            return []
        candidates: list[object] = [config.get("schedules")]
        thermo = config.get("thermostat") if isinstance(config.get("thermostat"), dict) else {}
        if isinstance(thermo, dict):
            candidates.append(thermo.get("schedules"))
        for key in ("schedule", "scheduleConfig", "thermostatSchedule", "thermostatSchedules"):
            candidates.append(config.get(key))
            if isinstance(thermo, dict):
                candidates.append(thermo.get(key))
        for candidate in candidates:
            if isinstance(candidate, list):
                schedules = _normalize_schedule_entries(candidate)
                if schedules:
                    return schedules
            if isinstance(candidate, dict):
                inner = candidate.get("schedules") or candidate.get("items") or candidate.get("entries")
                if isinstance(inner, list):
                    schedules = _normalize_schedule_entries(inner)
                    if schedules:
                        return schedules
    except Exception:
        return []
    return []

def _read_thermostat_record_from_disk() -> dict:
    if not THERMOSTAT_STATE_FILE.exists():
        thermostat = _merge_thermostat_state()
        fallback_schedules = _fallback_saved_schedules()
        if fallback_schedules:
            thermostat["schedules"] = fallback_schedules
        return {"version": 1, "updatedAt": int(time.time()), "thermostat": thermostat}
    try:
        raw = json.loads(THERMOSTAT_STATE_FILE.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        raw = {}
    thermostat = _merge_thermostat_state(raw.get("thermostat", raw if isinstance(raw, dict) else {}))
    if not thermostat.get("schedules"):
        fallback_schedules = _fallback_saved_schedules()
        if fallback_schedules:
            thermostat["schedules"] = fallback_schedules
            try:
                _write_schedule_backup(fallback_schedules)
            except Exception:
                pass
    return {
        "version": int(raw.get("version", 1)) if isinstance(raw, dict) else 1,
        "updatedAt": int(raw.get("updatedAt", 0) or 0) if isinstance(raw, dict) else 0,
        "thermostat": thermostat,
    }


def _thermostat_persist_signature(thermostat: dict) -> str:
    return json.dumps(_thermostat_persist_payload(thermostat), sort_keys=True, separators=(",", ":"))


def _read_thermostat_record() -> dict:
    global _THERMOSTAT_RECORD_CACHE, _THERMOSTAT_RECORD_LAST_PERSIST_SIGNATURE
    with _THERMOSTAT_RECORD_LOCK:
        if _THERMOSTAT_RECORD_CACHE is None:
            _THERMOSTAT_RECORD_CACHE = _read_thermostat_record_from_disk()
            _THERMOSTAT_RECORD_LAST_PERSIST_SIGNATURE = _thermostat_persist_signature(_THERMOSTAT_RECORD_CACHE["thermostat"])
        return _deepcopy_json(_THERMOSTAT_RECORD_CACHE)


def _write_thermostat_record(thermostat: dict, *, force: bool = False, persist: bool = True) -> dict:
    """Update thermostat state in RAM and avoid SD writes for live runtime changes.

    Live readings, relay flags and lockout timers can change frequently. Those
    are kept in RAM for the local API and Home Assistant, while long-term
    thermostat choices still persist to the SD card when they actually change.
    Pass persist=False for sensor/control-loop updates that must never touch
    the SD card.
    """
    global _THERMOSTAT_RECORD_CACHE, _THERMOSTAT_RECORD_LAST_PERSIST_SIGNATURE, _THERMOSTAT_RECORD_DIRTY
    with _THERMOSTAT_RECORD_LOCK:
        if _THERMOSTAT_RECORD_CACHE is None:
            _THERMOSTAT_RECORD_CACHE = _read_thermostat_record_from_disk()
            _THERMOSTAT_RECORD_LAST_PERSIST_SIGNATURE = _thermostat_persist_signature(_THERMOSTAT_RECORD_CACHE["thermostat"])
        previous = _merge_thermostat_state(_THERMOSTAT_RECORD_CACHE.get("thermostat") or {})
        merged = _merge_thermostat_state(thermostat)
        now = int(time.time())
        now_ms = int(time.time() * 1000)

        # Every accepted setpoint/mode transition receives a strictly increasing
        # revision. This is deliberately centralized so schedules, presence, Away,
        # touchscreen, Home Assistant, and peer-sync changes all participate.
        # Clients can then ignore an old response that finishes after a newer one.
        previous_target = _number(previous.get("targetTemp"), 70, 40, 100)
        merged_target = _number(merged.get("targetTemp"), previous_target, 40, 100)
        if abs(merged_target - previous_target) >= 0.001:
            previous_revision = int(_number(previous.get("targetRevision"), 0, 0, None) or 0)
            proposed_revision = int(_number(merged.get("targetRevision"), 0, 0, None) or 0)
            merged["targetRevision"] = max(previous_revision + 1, proposed_revision)
            previous_changed_at = int(_number(previous.get("lastTargetChangeAt"), 0, 0, None) or 0)
            proposed_changed_at = int(_number(merged.get("lastTargetChangeAt"), 0, 0, None) or 0)
            if proposed_revision <= previous_revision and proposed_changed_at <= previous_changed_at:
                merged["lastTargetChangeAt"] = now_ms
                merged["lastTargetChangeSource"] = "panel-runtime"

        previous_mode = _normalize_mode(previous.get("mode"), "cool")
        merged_mode = _normalize_mode(merged.get("mode"), previous_mode)
        if merged_mode != previous_mode:
            previous_revision = int(_number(previous.get("modeRevision"), 0, 0, None) or 0)
            proposed_revision = int(_number(merged.get("modeRevision"), 0, 0, None) or 0)
            merged["modeRevision"] = max(previous_revision + 1, proposed_revision)
            previous_changed_at = int(_number(previous.get("lastModeChangeAt"), 0, 0, None) or 0)
            proposed_changed_at = int(_number(merged.get("lastModeChangeAt"), 0, 0, None) or 0)
            if proposed_revision <= previous_revision and proposed_changed_at <= previous_changed_at:
                merged["lastModeChangeAt"] = now_ms
                merged["lastModeChangeSource"] = "panel-runtime"

        record = {
            "version": int(_THERMOSTAT_RECORD_CACHE.get("version", 1) or 1),
            "updatedAt": now,
            "thermostat": merged,
        }
        _THERMOSTAT_RECORD_CACHE = record
        if not persist:
            return _deepcopy_json(record)
        signature = _thermostat_persist_signature(merged)
        should_write = force or signature != _THERMOSTAT_RECORD_LAST_PERSIST_SIGNATURE or not THERMOSTAT_STATE_FILE.exists()
        _THERMOSTAT_RECORD_DIRTY = should_write
        if should_write:
            _atomic_write_json(THERMOSTAT_STATE_FILE, _thermostat_record_for_disk(record))
            _THERMOSTAT_RECORD_LAST_PERSIST_SIGNATURE = signature
            _THERMOSTAT_RECORD_DIRTY = False
        return _deepcopy_json(record)


def _flush_thermostat_state_to_disk() -> None:
    global _THERMOSTAT_RECORD_DIRTY, _THERMOSTAT_RECORD_LAST_PERSIST_SIGNATURE
    with _THERMOSTAT_RECORD_LOCK:
        if not _THERMOSTAT_RECORD_DIRTY or _THERMOSTAT_RECORD_CACHE is None:
            return
        _atomic_write_json(THERMOSTAT_STATE_FILE, _thermostat_record_for_disk(_THERMOSTAT_RECORD_CACHE))
        _THERMOSTAT_RECORD_LAST_PERSIST_SIGNATURE = _thermostat_persist_signature(_THERMOSTAT_RECORD_CACHE["thermostat"])
        _THERMOSTAT_RECORD_DIRTY = False


def _normalize_panel_config(config: object) -> dict | None:
    return _migrate_panel_config(config)


def _panel_config_record_from_path(path: Path) -> dict | None:
    if not path.exists():
        return None
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    if not isinstance(raw, dict):
        return None

    try:
        version = int(raw.get("version", 1) or 1)
        updated_at = int(raw.get("updatedAt", 0) or 0)
    except (TypeError, ValueError):
        return None
    source = raw.get("config")
    if not isinstance(source, dict) and any(key in raw for key in ("thermostat", "alarm", "security", "blinds", "lights", "integrations")):
        source = raw
    # A syntactically valid but empty config is not a known-good backup.
    if not isinstance(source, dict) or not any(isinstance(source.get(key), dict) and source[key] for key in (
        "thermostat", "alarm", "security", "blinds", "lights", "integrations", "audio", "hardware", "display", "roomControl"
    )):
        return None
    config = _normalize_panel_config(source)
    if not isinstance(config, dict):
        return None
    return {"version": version, "updatedAt": updated_at, "config": config}


def _read_panel_config_record() -> dict:
    with _PANEL_CONFIG_LOCK:
        primary = _panel_config_record_from_path(PANEL_CONFIG_FILE)
        if primary is not None:
            return primary
        backup = _panel_config_record_from_path(PANEL_CONFIG_BACKUP_FILE)
        if backup is not None:
            return backup
        return {"version": 1, "updatedAt": 0, "config": None}


ROOM_CODE_POLICY_FIELDS = ("accessCode", "codeRequiredStates", "codePolicyRevision")


def _room_code_policy_revision(control: object) -> int:
    if not isinstance(control, dict):
        return 0
    try:
        return max(0, int(control.get("codePolicyRevision") or 0))
    except (TypeError, ValueError):
        return 0


def _preserve_newer_room_code_policies(candidate: dict, existing_config: dict) -> None:
    """Protect per-entry Room PIN policy from unrelated stale full-config saves.

    Native pages save a complete panel-config snapshot. A request that started
    before a Room PIN edit can therefore finish later with a control object that
    has no PIN fields at all. Preserve the persisted policy when the incoming
    control omits it, or when its explicit policy revision is older. Deliberate
    clears remain possible because the native app sends blank policy fields with
    a newer ``codePolicyRevision``.
    """
    incoming_section = candidate.get("roomControl") if isinstance(candidate.get("roomControl"), dict) else None
    existing_section = existing_config.get("roomControl") if isinstance(existing_config.get("roomControl"), dict) else None
    if incoming_section is None or existing_section is None:
        return
    incoming_rooms = incoming_section.get("rooms") if isinstance(incoming_section.get("rooms"), dict) else {}
    existing_rooms = existing_section.get("rooms") if isinstance(existing_section.get("rooms"), dict) else {}

    for room_key, incoming_room in incoming_rooms.items():
        if not isinstance(incoming_room, dict):
            continue
        existing_room = existing_rooms.get(room_key)
        if not isinstance(existing_room, dict):
            continue
        incoming_controls = incoming_room.get("controls") if isinstance(incoming_room.get("controls"), list) else []
        existing_controls = existing_room.get("controls") if isinstance(existing_room.get("controls"), list) else []
        by_id = {}
        by_entity = {}
        for existing_control in existing_controls:
            if not isinstance(existing_control, dict):
                continue
            control_id = str(existing_control.get("id") or "").strip()
            entity_id = str(existing_control.get("haEntityId") or "").strip()
            if control_id:
                by_id[control_id] = existing_control
            if entity_id:
                by_entity[entity_id] = existing_control

        for incoming_control in incoming_controls:
            if not isinstance(incoming_control, dict):
                continue
            control_id = str(incoming_control.get("id") or "").strip()
            entity_id = str(incoming_control.get("haEntityId") or "").strip()
            existing_control = by_id.get(control_id) if control_id else None
            if existing_control is None and entity_id:
                existing_control = by_entity.get(entity_id)
            if not isinstance(existing_control, dict):
                continue

            existing_explicit = any(field in existing_control for field in ROOM_CODE_POLICY_FIELDS)
            if not existing_explicit:
                continue
            incoming_explicit = any(field in incoming_control for field in ROOM_CODE_POLICY_FIELDS)
            existing_revision = _room_code_policy_revision(existing_control)
            incoming_revision = _room_code_policy_revision(incoming_control)
            preserve = (not incoming_explicit) or (existing_revision > 0 and incoming_revision < existing_revision)
            if not preserve:
                continue
            for field in ROOM_CODE_POLICY_FIELDS:
                if field in existing_control:
                    incoming_control[field] = _deepcopy_json(existing_control[field])
                else:
                    incoming_control.pop(field, None)


def _preserve_panel_settings(candidate: dict, existing: dict, *, alarm_selection=False, alarm_code=False, feature_settings=False, camera_settings=False):
    """Keep omitted sections and explicitly owned alarm fields on ordinary saves."""
    for key, value in existing.items():
        if key not in candidate or (isinstance(value, dict) and not isinstance(candidate.get(key), dict)):
            candidate[key] = _deepcopy_json(value)
    if not camera_settings and "camera" in existing:
        candidate["camera"] = _deepcopy_json(existing["camera"])
    old_display = existing.get("display")
    new_display = candidate.get("display")
    if isinstance(old_display, dict) and isinstance(new_display, dict):
        if "theme" in old_display:
            new_display.setdefault("theme", _deepcopy_json(old_display["theme"]))
        old_rules = old_display.get("brightnessEntityRules")
        new_rules = new_display.get("brightnessEntityRules")
        if isinstance(old_rules, list) and isinstance(new_rules, list):
            old_sleep = {(rule.get("entityId"), rule.get("state", "on")): rule.get("sleepScreen", False)
                         for rule in old_rules if isinstance(rule, dict)}
            for rule in new_rules:
                if isinstance(rule, dict):
                    key = (rule.get("entityId"), rule.get("state", "on"))
                    if key in old_sleep:
                        rule.setdefault("sleepScreen", old_sleep[key])
    old_integrations = existing.get("integrations") or {}
    integrations = candidate.setdefault("integrations", {})
    if isinstance(old_integrations, dict) and isinstance(integrations, dict):
        for key, value in old_integrations.items():
            if key not in integrations or (isinstance(value, dict) and not isinstance(integrations[key], dict)):
                integrations[key] = _deepcopy_json(value)
        old_ha = old_integrations.get("homeAssistant") or {}
        ha = integrations.setdefault("homeAssistant", {})
        if isinstance(old_ha, dict) and isinstance(ha, dict):
            for key, value in old_ha.items():
                if key != "alexaLockoutEntities":  # deliberately removed by the existing migration
                    ha.setdefault(key, _deepcopy_json(value))
            if not feature_settings:
                for key in ("alexaLockoutSwitchEntitiesV2", "alexaLockoutSchemaVersion", "deviceLockoutEntitiesV1",
                            "deviceInternetSwitchEntitiesV1", "deviceInternetSchemaVersion"):
                    if key in old_ha:
                        ha[key] = _deepcopy_json(old_ha[key])
            if not alarm_selection:
                for key in ("alarmEntity", "alarmAvailableEntities"):
                    if key in old_ha:
                        ha[key] = _deepcopy_json(old_ha[key])
    old_audio = existing.get("audio") or {}
    if not feature_settings and isinstance(old_audio, dict) and "volumeLockFeatureEnabled" in old_audio:
        candidate.setdefault("audio", {})["volumeLockFeatureEnabled"] = old_audio["volumeLockFeatureEnabled"]
    old_alarm = existing.get("alarm") or {}
    alarm = candidate.setdefault("alarm", {})
    if not alarm_code and isinstance(old_alarm, dict) and isinstance(alarm, dict) and "disarmCode" in old_alarm:
        alarm["disarmCode"] = old_alarm["disarmCode"]


def _write_panel_config_record(config: dict, *, allow_external_air_source_change: bool = False,
                               allow_alarm_selection: bool = False, allow_alarm_code: bool = False,
                               full_restore: bool = False, allow_feature_settings: bool = False, allow_camera_settings: bool = False,
                               house_sync_room_policies_prepared: bool = False,
                               allow_settings_pin_change: bool = False, allow_app_lock_change: bool = False) -> dict:
    with _PANEL_CONFIG_LOCK:
        primary = _panel_config_record_from_path(PANEL_CONFIG_FILE)
        backup = _panel_config_record_from_path(PANEL_CONFIG_BACKUP_FILE)
        existing = primary or backup or {
            "version": 1, "updatedAt": 0, "config": None
        }

        # A native page can hold an older in-memory config while another page
        # saves a new Settings PIN. Never let a later unrelated full-config save
        # erase that credential merely because its stale payload omitted the
        # security section. Only an intentional PIN change or full restore
        # may replace the saved PIN; stale snapshots cannot undo a peer change.
        candidate = _deepcopy_json(config) if isinstance(config, dict) else {}
        incoming_security = candidate.get("security") if isinstance(candidate.get("security"), dict) else {}
        incoming_code = str(incoming_security.get("settingsCode") or "").strip()
        existing_config = existing.get("config") if isinstance(existing.get("config"), dict) else {}

        if not (full_restore or allow_app_lock_change):
            if "appLocks" in existing_config:
                candidate["appLocks"] = draw_pad.locks(existing_config)
            else:
                candidate.pop("appLocks", None)

        if not full_restore:
            _preserve_panel_settings(candidate, existing_config, alarm_selection=allow_alarm_selection, alarm_code=allow_alarm_code, feature_settings=allow_feature_settings, camera_settings=allow_camera_settings)

        # Kid Mode is owned by the live thermostat record. A Settings dialog or
        # browser page can hold an older panel-config snapshot and save it after
        # Kid Mode was toggled. Never let that stale full-config write roll the
        # persisted mode back. Mirror the current thermostat value into every
        # panel-config write so both long-term stores agree.
        try:
            live_thermostat = _read_thermostat_record().get("thermostat") or {}
            live_kid_mode = bool(live_thermostat.get("kidMode"))
            candidate_thermostat = candidate.get("thermostat") if isinstance(candidate.get("thermostat"), dict) else {}
            candidate_thermostat = dict(candidate_thermostat)
            candidate_thermostat["kidMode"] = live_kid_mode
            candidate["thermostat"] = candidate_thermostat
        except Exception:
            pass

        # Heat/Cool/Fan Home Assistant equipment assignments are shared with
        # thermostat-state.json. Most native pages save a complete panel-config
        # snapshot, and an older page can finish after a newer HVAC-source edit.
        # Unless the caller explicitly owns those source fields, keep the
        # currently persisted assignments instead of allowing a stale full-config
        # write to roll them backward.
        if not allow_external_air_source_change:
            existing_integrations_for_air = existing_config.get("integrations") if isinstance(existing_config.get("integrations"), dict) else {}
            existing_ha_for_air = existing_integrations_for_air.get("homeAssistant") if isinstance(existing_integrations_for_air.get("homeAssistant"), dict) else {}
            candidate_integrations_for_air = candidate.get("integrations") if isinstance(candidate.get("integrations"), dict) else {}
            candidate_ha_for_air = candidate_integrations_for_air.get("homeAssistant") if isinstance(candidate_integrations_for_air.get("homeAssistant"), dict) else {}
            candidate_integrations_for_air = dict(candidate_integrations_for_air)
            candidate_ha_for_air = dict(candidate_ha_for_air)
            for selected_key in ("externalHeatControlEntity", "externalCoolControlEntity", "externalFanControlEntity"):
                if selected_key in existing_ha_for_air:
                    candidate_ha_for_air[selected_key] = _deepcopy_json(existing_ha_for_air.get(selected_key))
            candidate_integrations_for_air["homeAssistant"] = candidate_ha_for_air
            candidate["integrations"] = candidate_integrations_for_air

        existing_security = existing_config.get("security") if isinstance(existing_config.get("security"), dict) else {}
        existing_code = str(existing_security.get("settingsCode") or "").strip()
        if re.fullmatch(r"[0-9]{4}", existing_code) and (
                not (allow_settings_pin_change or full_restore) or not settings_pin_sync.pin_valid(incoming_code)):
            incoming_security = dict(incoming_security)
            incoming_security["settingsCode"] = existing_code
            candidate["security"] = incoming_security

        # The browser backup portal can save Family Center while an already-open
        # native Settings dialog still holds an older config snapshot. Preserve
        # the saved integration only when that stale payload omitted the entire
        # familyCenter section. An explicit section with a blank API key remains
        # an intentional clear operation.
        existing_integrations = existing_config.get("integrations") if isinstance(existing_config.get("integrations"), dict) else {}
        existing_family = existing_integrations.get("familyCenter") if isinstance(existing_integrations.get("familyCenter"), dict) else None
        incoming_integrations = candidate.get("integrations") if isinstance(candidate.get("integrations"), dict) else None
        if existing_family is not None and (incoming_integrations is None or "familyCenter" not in incoming_integrations):
            if incoming_integrations is None:
                incoming_integrations = {}
                candidate["integrations"] = incoming_integrations
            incoming_integrations["familyCenter"] = _deepcopy_json(existing_family)

        # Room entry PIN policy is local security state. Protect it from a stale
        # full-config save that started before a newer code/protection edit.
        # House Sync prepares the destination's policy against the incoming
        # layout under the same lock, matching the assigned entity rather than
        # a potentially reused positional control ID. Do not merge it again
        # using the ordinary stale-snapshot rules.
        if not house_sync_room_policies_prepared:
            _preserve_newer_room_code_policies(candidate, existing_config)

        safe_config = _normalize_panel_config(candidate) or {}
        if existing.get("config") == safe_config and primary is not None:
            return {
                "version": int(existing.get("version", 1) or 1),
                "updatedAt": int(existing.get("updatedAt", 0) or 0),
                "config": safe_config,
            }

        # Keep the previous known-good complete panel configuration. Schedule
        # edits no longer touch this file, but this backup also protects PINs,
        # Home Assistant credentials, and source assignments from an unrelated
        # malformed or interrupted config write.
        if primary is not None:
            _atomic_write_json(PANEL_CONFIG_BACKUP_FILE, primary)

        next_version = int(existing.get("version", 0) or 0) + 1
        record = {"version": next_version, "updatedAt": int(time.time()), "config": safe_config}
        _atomic_write_json(PANEL_CONFIG_FILE, record)
        if primary is None and backup is None:
            _atomic_write_json(PANEL_CONFIG_BACKUP_FILE, record)
        return record



def _mirror_kid_mode_to_panel_config(enabled: bool) -> None:
    """Keep Kid Mode synchronized in both durable thermostat settings stores."""
    try:
        record = _read_panel_config_record()
        config = record.get("config") if isinstance(record, dict) else None
        if not isinstance(config, dict):
            return
        candidate = _deepcopy_json(config)
        thermostat = candidate.get("thermostat") if isinstance(candidate.get("thermostat"), dict) else {}
        thermostat = dict(thermostat)
        if bool(thermostat.get("kidMode")) == bool(enabled):
            return
        thermostat["kidMode"] = bool(enabled)
        candidate["thermostat"] = thermostat
        _write_panel_config_record(candidate)
    except Exception as exc:
        print(f"Could not mirror Kid Mode to panel config: {exc}", flush=True)


def _mirror_external_air_sources_to_panel_config(thermostat: dict) -> None:
    """Keep persisted HA Heat/Cool/Fan selections identical in both stores.

    thermostat-state.json is authoritative for the live equipment assignment.
    Mirror any persisted selection into panel-config.json immediately so backup
    exports, restarts, and unrelated Settings saves cannot resurrect an older
    cached entity.
    """
    try:
        record = _read_panel_config_record()
        config = record.get("config") if isinstance(record, dict) else None
        if not isinstance(config, dict):
            return
        candidate = _deepcopy_json(config)
        integrations = candidate.setdefault("integrations", {})
        if not isinstance(integrations, dict):
            integrations = {}
            candidate["integrations"] = integrations
        ha = integrations.setdefault("homeAssistant", {})
        if not isinstance(ha, dict):
            ha = {}
            integrations["homeAssistant"] = ha

        changed = False
        available = ha.get("externalAirControlAvailableEntities")
        available = _deepcopy_json(available) if isinstance(available, list) else []
        for thermostat_key, selected_key in (
            ("externalHeatEntity", "externalHeatControlEntity"),
            ("externalCoolEntity", "externalCoolControlEntity"),
            ("externalFanEntity", "externalFanControlEntity"),
        ):
            normalized = _normalize_external_air_entity(thermostat.get(thermostat_key))
            if ha.get(selected_key) != normalized:
                ha[selected_key] = _deepcopy_json(normalized)
                changed = True
            entity_id = str((normalized or {}).get("entityId") or "").strip()
            if entity_id:
                filtered = [
                    item for item in available
                    if not isinstance(item, dict)
                    or str(item.get("entityId") or item.get("entity_id") or "").strip() != entity_id
                ]
                available = [_deepcopy_json(normalized)] + filtered

        if ha.get("externalAirControlAvailableEntities") != available:
            ha["externalAirControlAvailableEntities"] = available
            changed = True
        if changed:
            _write_panel_config_record(candidate, allow_external_air_source_change=True)
    except Exception as exc:
        print(f"Could not mirror external HVAC sources to panel config: {exc}", flush=True)


def _normalize_family_center_url(value: object, *, allow_blank: bool = True) -> str:
    text = str(value or "").strip()
    if not text:
        if allow_blank:
            return ""
        raise ValueError("Family Center URL is required")
    if len(text) > 2048:
        raise ValueError("Family Center URL is too long")
    parsed = urlparse(text)
    if parsed.scheme.lower() not in {"http", "https"} or not parsed.hostname:
        raise ValueError("Family Center URL must start with http:// or https:// and include a host")
    if parsed.username or parsed.password:
        raise ValueError("Family Center URL cannot contain a username or password")
    if parsed.query or parsed.fragment:
        raise ValueError("Family Center URL cannot contain a query string or fragment")
    clean_path = (parsed.path or "").rstrip("/")
    return urlunparse((parsed.scheme.lower(), parsed.netloc, clean_path, "", "", "")).rstrip("/")


def _normalize_family_center_api_key(value: object, *, allow_blank: bool = True) -> str:
    text = str(value or "").strip()
    if not text:
        if allow_blank:
            return ""
        raise ValueError("Family Center API key is required")
    if len(text) > 512 or any(ch.isspace() for ch in text):
        raise ValueError("Family Center API key is invalid")
    if not text.startswith("fcapi_"):
        raise ValueError("Family Center API key must start with fcapi_")
    return text


def _family_center_config(config: dict | None = None) -> dict:
    source = config
    if source is None:
        record = _read_panel_config_record()
        source = record.get("config") if isinstance(record, dict) else {}
    source = source if isinstance(source, dict) else {}
    integrations = source.get("integrations") if isinstance(source.get("integrations"), dict) else {}
    raw = integrations.get("familyCenter") if isinstance(integrations.get("familyCenter"), dict) else {}
    return {
        "url": str(raw.get("url") or "").strip().rstrip("/"),
        "apiKey": str(raw.get("apiKey") or "").strip(),
    }


def _family_center_http_json(base_url: str, api_key: str, path: str, *, payload: dict | None = None) -> dict:
    headers = {
        "Accept": "application/json",
        "Authorization": f"Bearer {api_key}",
        "User-Agent": "IHA-Smart-Thermostat-Family-Center/1.0",
    }
    if payload is not None:
        headers["Content-Type"] = "application/json"
    req = request.Request(
        base_url.rstrip("/") + path,
        headers=headers,
        data=json.dumps(payload).encode("utf-8") if payload is not None else None,
        method="POST" if payload is not None else "GET",
    )
    try:
        with request.urlopen(req, timeout=_FAMILY_CENTER_REQUEST_TIMEOUT_SECONDS) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
    except error.HTTPError as exc:
        detail = ""
        try:
            payload = json.loads(exc.read().decode("utf-8", errors="replace") or "{}")
            detail = str(payload.get("error") or payload.get("message") or "").strip() if isinstance(payload, dict) else ""
        except Exception:
            detail = ""
        if exc.code in {401, 403}:
            raise ValueError(detail or "Family Center rejected the API key") from exc
        if exc.code == 429:
            raise ValueError(detail or "Family Center API rate limit reached") from exc
        raise ValueError(detail or f"Family Center returned HTTP {exc.code}") from exc
    except error.URLError as exc:
        reason = getattr(exc, "reason", exc)
        raise ValueError(f"Could not reach Family Center: {reason}") from exc
    except TimeoutError as exc:
        raise ValueError("Family Center request timed out") from exc
    try:
        payload = json.loads(raw or "{}")
    except json.JSONDecodeError as exc:
        raise ValueError("Family Center returned invalid JSON") from exc
    if not isinstance(payload, dict):
        raise ValueError("Family Center returned an invalid response")
    if payload.get("ok") is False:
        raise ValueError(str(payload.get("error") or "Family Center request failed"))
    return payload


def _family_center_chores_payload() -> dict:
    """On-demand, RAM-only projection. Independent of the thermostat status poll."""
    def locked():
        return _draw_locks()["chores"] or _screen_lock_status_payload()["locked"]

    try:
        if locked():
            return {"ok": False, "locked": True, "kids": [], "error": "Chores is locked."}
    except RuntimeError:
        return {"ok": False, "locked": True, "kids": [], "error": "App lock settings unavailable."}
    cfg = _family_center_config()
    url, key = cfg.get("url"), cfg.get("apiKey")
    if not url or not key:
        return {"ok": True, "configured": False, "enabled": False, "kids": []}
    if not _FAMILY_CENTER_CHORES_FETCH_LOCK.acquire(blocking=False):
        return {"ok": False, "kids": [], "error": "Chores refresh already in progress."}
    try:
        try:
            upstream = _family_center_http_json(
                _normalize_family_center_url(url, allow_blank=False),
                _normalize_family_center_api_key(key, allow_blank=False),
                "/api/v1/chores/today",
            )
        except Exception as exc:
            code = getattr(exc.__cause__ or exc, "code", None)
            message = ("Update the Kids server to enable Chores." if code == 404 else
                       "Family Center unavailable. Check the connection and API key.")
            return {"ok": False, "kids": [], "error": message}
        if _family_center_config() != cfg:
            return {"ok": False, "kids": [], "error": "Family Center configuration changed."}
        try:
            if locked():
                return {"ok": False, "locked": True, "kids": [], "error": "Chores is locked."}
        except RuntimeError:
            return {"ok": False, "locked": True, "kids": [], "error": "App lock settings unavailable."}
        if (upstream.get("ok") is not True or type(upstream.get("enabled")) is not bool or
                not isinstance(upstream.get("date"), str) or not isinstance(upstream.get("kids"), list)):
            return {"ok": False, "kids": [], "error": "Invalid chores response from Family Center."}
        # Family Center supplies its own local calendar day (not the panel's
        # clock/timezone). Match the one-day carryover used for chore device
        # gating: after yesterday, an assignment no longer belongs on the
        # thermostat's daily board, even if it still exists in Kids history.
        try:
            board_day = date.fromisoformat(upstream["date"])
            if board_day.isoformat() != upstream["date"]:
                raise ValueError("Noncanonical board date")
        except ValueError:
            return {"ok": False, "kids": [], "error": "Invalid chores date from Family Center."}
        visible_days = {board_day.isoformat()}
        if board_day > date.min:
            visible_days.add((board_day - timedelta(days=1)).isoformat())
        kids = []
        for kid in upstream["kids"]:
            if not isinstance(kid, dict) or not isinstance(kid.get("assignments"), list):
                return {"ok": False, "kids": [], "error": "Invalid chores response from Family Center."}
            assignments = []
            for item in kid["assignments"]:
                if not isinstance(item, dict) or item.get("state") not in ("completed", "pending", "awaiting_approval", "waived"):
                    return {"ok": False, "kids": [], "error": "Invalid chore status from Family Center."}
                scheduled_date = item.get("scheduled_date")
                if not isinstance(scheduled_date, str) or scheduled_date not in visible_days:
                    continue  # Hide expired, future, or undated assignments.
                assignments.append({
                    "id": item.get("id"), "name": str(item.get("name") or "Chore")[:250],
                    "start_time": str(item.get("start_time") or "")[:16],
                    "scheduled_date": str(item.get("scheduled_date") or "")[:16],
                    "state": item["state"], "pending_kind": str(item.get("pending_kind") or "")[:16],
                    "carried_over": item.get("carried_over") is True,
                    "overdue": item.get("overdue") is True,
                })
            kids.append({"id": kid.get("id"), "display_name": str(kid.get("display_name") or "Kid")[:100],
                         "nickname": str(kid.get("nickname") or "")[:100], "assignments": assignments})
        return {"ok": True, "configured": True, "enabled": upstream["enabled"],
                "date": board_day.isoformat(), "kids": kids}
    finally:
        _FAMILY_CENTER_CHORES_FETCH_LOCK.release()


_FAMILY_CENTER_CHORE_DECISION_LOCK = threading.Lock()


def _family_center_chore_decision(body) -> dict:
    """Resolve a parent-owned pending request via the existing Family Center API.

    The daily board has assignment IDs, not request IDs. Resolve the exact
    pending request on demand (no extra traffic during passive polling). Never
    approve an arbitrary request ID supplied by the panel or the browser.
    """
    def failure(message, *, locked=False):
        return {"ok": False, "error": message, "locked": locked}

    if not isinstance(body, dict):
        return failure("Invalid chore decision.")
    aid, kid_id = body.get("assignment_id"), body.get("kid_id")
    kind, decision, scheduled = body.get("pending_kind"), body.get("decision"), body.get("scheduled_date")
    if (type(aid) is not int or aid <= 0 or type(kid_id) is not int or kid_id <= 0 or
            kind not in ("done", "skip") or decision not in ("approve", "reject") or
            not isinstance(scheduled, str)):
        return failure("Invalid chore decision.")
    try:
        due = date.fromisoformat(scheduled)
        if due.isoformat() != scheduled:
            raise ValueError("Invalid date")
    except ValueError:
        return failure("Invalid chore date.")

    def allowed():
        return not (_draw_locks()["chores"] or _screen_lock_status_payload()["locked"]
                    or _thermal_protection_status().get("active"))

    if not _FAMILY_CENTER_CHORE_DECISION_LOCK.acquire(blocking=False):
        return failure("A chore decision is already being saved.")
    try:
        if not allowed():
            return failure("Chores is locked or unavailable.", locked=True)
        if _verify_settings_pin(body).get("valid") is not True:
            return failure("Incorrect Settings PIN.")
        cfg = _family_center_config()
        url = _normalize_family_center_url(cfg.get("url"), allow_blank=False)
        key = _normalize_family_center_api_key(cfg.get("apiKey"), allow_blank=False)
        # Validate against the live daily board before resolving the request.
        # A newer occurrence, feature disable, or another panel decision may
        # have made an old blue row ineligible since it was displayed.
        board = _family_center_http_json(url, key, "/api/v1/chores/today")
        if board.get("ok") is not True or board.get("enabled") is not True:
            return failure("Chores are disabled or unavailable in Family Center.")
        try:
            today = date.fromisoformat(board["date"])
            if today.isoformat() != board["date"] or not 0 <= (today - due).days <= 1:
                return failure("That chore is no longer on the daily board.")
        except (KeyError, TypeError, ValueError):
            return failure("Family Center chore date is unavailable.")
        present = any(isinstance(kid, dict) and kid.get("id") == kid_id and
                      isinstance(kid.get("assignments"), list) and
                      any(isinstance(item, dict) and item.get("id") == aid and
                          item.get("scheduled_date") == scheduled and
                          item.get("state") == "awaiting_approval" and item.get("pending_kind") == kind
                          for item in kid["assignments"])
                      for kid in (board.get("kids") or []))
        if not present:
            return failure("That request changed or is no longer pending. Refreshing chores.")
        upstream = _family_center_http_json(url, key, "/api/v1/home-assistant/state")
        if upstream.get("ok") is not True or not isinstance(upstream.get("kids"), list):
            return failure("Family Center approval status is unavailable.")
        try:
            approval_day = datetime.fromisoformat(upstream["generated_at"]).date()
        except (KeyError, TypeError, ValueError):
            return failure("Family Center approval date is unavailable.")
        if approval_day != today:
            return failure("The Family Center day changed. Refreshing chores.")
        matches = []
        for kid in upstream["kids"]:
            if not isinstance(kid, dict) or kid.get("id") != kid_id:
                continue
            pending = kid.get("pending_chore_approvals")
            if not isinstance(pending, list):
                continue
            for item in pending:
                if (isinstance(item, dict) and item.get("assignment_id") == aid and
                        item.get("kid_id") == kid_id and item.get("scheduled_date") == scheduled and
                        item.get("request_kind") == kind and type(item.get("id")) is int and item["id"] > 0):
                    matches.append(item["id"])
        if len(matches) != 1:
            return failure("That request changed, was already handled, or is delegated to a babysitter. Refreshing chores.")
        # Recheck persisted credentials, PIN and locks immediately before
        # performing a write, after the potentially slow network lookup.
        if _family_center_config() != cfg:
            return failure("Family Center configuration changed. Try again.")
        if not allowed():
            return failure("Chores is locked or unavailable.", locked=True)
        if _verify_settings_pin(body).get("valid") is not True:
            return failure("Settings PIN changed. Try again.")
        result = _family_center_http_json(url, key, f"/api/v1/home-assistant/chores/{matches[0]}",
                                          payload={"decision": decision})
        if result.get("ok") is not True:
            return failure("Family Center could not save the chore decision.")
        if result.get("already_handled"):
            return failure("That request was already handled. Refreshing chores.")
        if (result.get("assignment_id") != aid or result.get("kid_id") != kid_id or
                result.get("request_kind") != kind or result.get("decision") != decision):
            return failure("Could not confirm the result. Refreshing chores.")
        state = "pending" if decision == "reject" else "completed" if kind == "done" else "waived"
        return {"ok": True, "assignment_id": aid, "kid_id": kid_id, "state": state}
    except Exception as exc:
        code = getattr(exc.__cause__ or exc, "code", None)
        if code == 403:
            return failure("Family Center rejected approval. Use a Read/Write API key; delegated requests must be handled by their reviewer.")
        if code == 409:
            return failure("That request changed or is delegated to a babysitter. Refreshing chores.")
        if code == 401:
            return failure("Family Center rejected the API key.")
        return failure("Could not confirm the chore decision. Refreshing chores; check the connection.")
    finally:
        _FAMILY_CENTER_CHORE_DECISION_LOCK.release()


def _family_center_available_privileges(kid: dict, privileges: list[dict]) -> list[dict]:
    active = [item for item in privileges if isinstance(item, dict) and int(item.get("active") or 0) == 1]
    restriction = kid.get("restriction") if isinstance(kid.get("restriction"), dict) else {}
    if restriction.get("grounding"):
        return []
    cooldown = restriction.get("cooldown") if isinstance(restriction.get("cooldown"), dict) else None
    if not cooldown:
        return active
    # A manual/legacy cooldown has no rule_id and means all privileges are
    # unavailable. Rule-based cooldowns revoke only the IDs selected by the rule.
    if not cooldown.get("rule_id"):
        return []
    restricted_ids: set[int] = set()
    for raw_id in cooldown.get("privilege_ids") if isinstance(cooldown.get("privilege_ids"), list) else []:
        try:
            restricted_ids.add(int(raw_id))
        except (TypeError, ValueError):
            continue
    return [item for item in active if int(item.get("id") or 0) not in restricted_ids]


def _family_center_status_payload(*, force: bool = False) -> dict:
    global _FAMILY_CENTER_CACHE
    cfg = _family_center_config()
    url = cfg.get("url") or ""
    api_key = cfg.get("apiKey") or ""
    # Full credentials are used only for equality in RAM, never in logs or responses.
    cache_key = (url, api_key)
    with _FAMILY_CENTER_CACHE_LOCK:
        if not url or not api_key:
            _FAMILY_CENTER_CACHE = None
            return {"ok": True, "configured": False, "kids": []}
        if _FAMILY_CENTER_CACHE is not None:
            cached_at, cached_key, cached_payload = _FAMILY_CENTER_CACHE
            if cached_key != cache_key:
                _FAMILY_CENTER_CACHE = None
            elif not force and time.monotonic() - cached_at < _FAMILY_CENTER_CACHE_TTL_SECONDS:
                return _deepcopy_json(cached_payload)

    # A timed-out client must not cause another pair of upstream requests to
    # pile up while the first is still running. Never cache this transient error.
    if not _FAMILY_CENTER_FETCH_LOCK.acquire(blocking=False):
        return {"ok": False, "configured": True, "kids": [], "error": "Family Center refresh already in progress"}
    try:
        return _family_center_fetch_payload(url, api_key, cache_key)
    finally:
        _FAMILY_CENTER_FETCH_LOCK.release()


def _family_center_fetch_payload(url: str, api_key: str, cache_key: tuple[str, str]) -> dict:
    global _FAMILY_CENTER_CACHE
    started = time.monotonic()
    stage = "configuration"
    try:
        normalized_url = _normalize_family_center_url(url, allow_blank=False)
        _normalize_family_center_api_key(api_key, allow_blank=False)
        stage = "kids"
        kids_payload = _family_center_http_json(normalized_url, api_key, "/api/v1/kids")
        stage = "privileges"
        privileges_payload = _family_center_http_json(normalized_url, api_key, "/api/v1/privileges")
        if not isinstance(kids_payload.get("kids"), list) or not isinstance(privileges_payload.get("privileges"), list):
            raise ValueError("Family Center response missing kids or privileges list")
        stage = "decode"
        privileges = privileges_payload["privileges"]
        kids_out: list[dict] = []
        for kid in kids_payload.get("kids") if isinstance(kids_payload.get("kids"), list) else []:
            if not isinstance(kid, dict):
                continue
            available = _family_center_available_privileges(kid, privileges)
            clean_privileges = []
            for item in available:
                clean_privileges.append({
                    "id": item.get("id"),
                    "name": str(item.get("name") or "")[:80],
                    "emoji": str(item.get("emoji") or "")[:16],
                    "controlKind": str(item.get("control_kind") or "")[:40],
                })
            try:
                score = int(kid.get("score") or 0)
            except (TypeError, ValueError):
                score = 0
            lock_notice = kid.get("device_lock_notice") if isinstance(kid.get("device_lock_notice"), dict) else None
            clean_lock_notice = None
            if lock_notice and bool(lock_notice.get("active")):
                clean_lock_notice = {
                    "active": True,
                    "reason": str(lock_notice.get("reason") or "")[:180],
                    "title": str(lock_notice.get("title") or "Device locked")[:120],
                    "message": str(lock_notice.get("message") or "Your device is currently locked.")[:240],
                }
            kids_out.append({
                "id": kid.get("id"),
                "name": str(kid.get("display_name") or kid.get("nickname") or kid.get("name") or "Kid")[:80],
                "score": score,
                "privileges": clean_privileges,
                "deviceLock": clean_lock_notice,
            })
        payload = {"ok": True, "configured": True, "kids": kids_out}
    except Exception as exc:
        # Log only safe metadata, not URLs, API keys, response bodies or child data.
        cause = exc.__cause__ or exc
        http_status = getattr(cause, "code", None)
        print(f"Family Center refresh failed stage={stage} type={type(cause).__name__} "
              f"http={http_status if isinstance(http_status, int) else '-'} "
              f"elapsed={time.monotonic() - started:.2f}s", flush=True)
        with _FAMILY_CENTER_CACHE_LOCK:
            if _FAMILY_CENTER_CACHE is not None and _FAMILY_CENTER_CACHE[1] == cache_key:
                _FAMILY_CENTER_CACHE = None
        return {"ok": False, "configured": True, "kids": [], "error": "Family Center refresh failed"}

    # Only complete successes are cached, with their completion timestamp.
    # A configuration change during the request must not publish old data.
    with _FAMILY_CENTER_CACHE_LOCK:
        current = _family_center_config()
        if (current.get("url"), current.get("apiKey")) != cache_key:
            return {"ok": False, "configured": True, "kids": [], "error": "Family Center configuration changed"}
        _FAMILY_CENTER_CACHE = (time.monotonic(), cache_key, _deepcopy_json(payload))
    elapsed = time.monotonic() - started
    if elapsed >= 1.5:
        print(f"Family Center refresh succeeded elapsed={elapsed:.2f}s", flush=True)
    return payload


HVAC_HISTORY_RELAYS = ("fan", "heat", "cool")
HVAC_HISTORY_MAX_DAYS = int(os.environ.get("SMART_THERMOSTAT_HISTORY_MAX_DAYS", "370"))


def _date_key_from_ms(ms: int | float | None = None) -> str:
    seconds = (float(ms) / 1000.0) if ms is not None else time.time()
    return time.strftime("%Y-%m-%d", time.localtime(seconds))


def _midnight_after_date_key(date_key: str) -> int:
    try:
        date_value = datetime.strptime(date_key, "%Y-%m-%d") + timedelta(days=1)
    except ValueError:
        date_value = datetime.now().replace(hour=0, minute=0, second=0, microsecond=0) + timedelta(days=1)
    return int(time.mktime(date_value.timetuple()) * 1000)


def _new_hvac_history_day(date_key: str, now_ms: int, relays: dict | None = None, source: str = "thermostat") -> dict:
    relay_state = _normalize_relay_outputs(relays or {})
    day = {
        "date": date_key,
        "startedAtMs": now_ms,
        "updatedAtMs": now_ms,
        "totalsMs": {relay: 0 for relay in HVAC_HISTORY_RELAYS},
        "cycles": {relay: 0 for relay in HVAC_HISTORY_RELAYS},
        "relays": relay_state,
        "relayStartedAtMs": {relay: now_ms if relay_state.get(relay) else None for relay in HVAC_HISTORY_RELAYS},
        "events": [],
    }
    for relay, on in relay_state.items():
        if on:
            day["cycles"][relay] = 1
            day["events"].append({"relay": relay, "action": "on", "atMs": now_ms, "source": source})
    return day


def _normalize_hvac_history_day(value: object, date_key: str, now_ms: int) -> dict:
    if not isinstance(value, dict):
        return _new_hvac_history_day(date_key, now_ms)
    day = _new_hvac_history_day(str(value.get("date") or date_key), now_ms)
    totals = value.get("totalsMs") if isinstance(value.get("totalsMs"), dict) else {}
    cycles = value.get("cycles") if isinstance(value.get("cycles"), dict) else {}
    relays = value.get("relays") if isinstance(value.get("relays"), dict) else {}
    starts = value.get("relayStartedAtMs") if isinstance(value.get("relayStartedAtMs"), dict) else {}
    events = value.get("events") if isinstance(value.get("events"), list) else []
    day["startedAtMs"] = int(value.get("startedAtMs") or now_ms)
    day["updatedAtMs"] = int(value.get("updatedAtMs") or now_ms)
    day["totalsMs"] = {relay: max(0, int(float(totals.get(relay) or 0))) for relay in HVAC_HISTORY_RELAYS}
    day["cycles"] = {relay: max(0, int(float(cycles.get(relay) or 0))) for relay in HVAC_HISTORY_RELAYS}
    day["relays"] = {relay: bool(relays.get(relay)) for relay in HVAC_HISTORY_RELAYS}
    day["relayStartedAtMs"] = {
        relay: int(starts.get(relay)) if starts.get(relay) not in (None, "") else None
        for relay in HVAC_HISTORY_RELAYS
    }
    normalized_events = []
    for event in events[-2000:]:
        if not isinstance(event, dict):
            continue
        relay = str(event.get("relay") or "").lower()
        action = str(event.get("action") or "").lower()
        if relay not in HVAC_HISTORY_RELAYS or action not in {"on", "off"}:
            continue
        try:
            at_ms = int(float(event.get("atMs") or 0))
        except (TypeError, ValueError):
            continue
        if at_ms <= 0:
            continue
        normalized_events.append({"relay": relay, "action": action, "atMs": at_ms, "source": str(event.get("source") or "thermostat")[:40]})
    day["events"] = normalized_events
    return day


def _load_hvac_history_archive_locked() -> dict:
    global _HVAC_HISTORY_ARCHIVE
    if _HVAC_HISTORY_ARCHIVE is not None:
        return _HVAC_HISTORY_ARCHIVE
    raw = {}
    if HVAC_HISTORY_FILE.exists():
        try:
            raw = json.loads(HVAC_HISTORY_FILE.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            raw = {}
    days_raw = raw.get("days") if isinstance(raw, dict) and isinstance(raw.get("days"), dict) else {}
    now_ms = int(time.time() * 1000)
    days = {}
    for date_key, value in days_raw.items():
        key = str(date_key)
        if len(key) == 10:
            days[key] = _normalize_hvac_history_day(value, key, now_ms)
    _HVAC_HISTORY_ARCHIVE = {
        "version": int(raw.get("version", 1) or 1) if isinstance(raw, dict) else 1,
        "updatedAt": int(raw.get("updatedAt", 0) or 0) if isinstance(raw, dict) else 0,
        "days": days,
    }
    return _HVAC_HISTORY_ARCHIVE


def _hvac_history_persistence_enabled() -> bool:
    return HISTORY_PERSISTENCE_MODE not in {"0", "false", "no", "off", "ram", "memory", "none", "disabled"}


def _save_hvac_history_archive_locked(include_current: bool = False) -> None:
    archive = _load_hvac_history_archive_locked()
    days = dict(archive.get("days") or {})
    if include_current and _HVAC_HISTORY_CURRENT is not None:
        days[str(_HVAC_HISTORY_CURRENT.get("date"))] = _deepcopy_json(_HVAC_HISTORY_CURRENT)
    sorted_keys = sorted(days.keys())[-HVAC_HISTORY_MAX_DAYS:]
    record = {
        "version": 1,
        "updatedAt": int(time.time()),
        "days": {key: days[key] for key in sorted_keys},
    }
    archive["version"] = record["version"]
    archive["updatedAt"] = record["updatedAt"]
    archive["days"] = record["days"]
    if _hvac_history_persistence_enabled():
        _atomic_write_json(HVAC_HISTORY_FILE, record)


def _ensure_hvac_history_current_locked(now_ms: int) -> dict:
    global _HVAC_HISTORY_CURRENT
    archive = _load_hvac_history_archive_locked()
    today = _date_key_from_ms(now_ms)
    if _HVAC_HISTORY_CURRENT is None:
        saved_today = archive.get("days", {}).get(today)
        if saved_today:
            _HVAC_HISTORY_CURRENT = _normalize_hvac_history_day(saved_today, today, now_ms)
            # Do not count downtime between process stop and restart. Close any
            # previously open period at the last saved time, then resume with
            # all relays considered off until the next hardware write.
            saved_stop_ms = int(_HVAC_HISTORY_CURRENT.get("updatedAtMs") or now_ms)
            active_from_events = set()
            for event in _HVAC_HISTORY_CURRENT.get("events") or []:
                if not isinstance(event, dict):
                    continue
                relay = str(event.get("relay") or "").lower()
                action = str(event.get("action") or "").lower()
                if relay not in HVAC_HISTORY_RELAYS:
                    continue
                if action == "on":
                    active_from_events.add(relay)
                elif action == "off":
                    active_from_events.discard(relay)
            old_relays = dict(_HVAC_HISTORY_CURRENT.get("relays") or {})
            for relay in HVAC_HISTORY_RELAYS:
                if old_relays.get(relay) or relay in active_from_events:
                    _HVAC_HISTORY_CURRENT.setdefault("events", []).append({"relay": relay, "action": "off", "atMs": saved_stop_ms, "source": "service-restart"})
            _HVAC_HISTORY_CURRENT["updatedAtMs"] = now_ms
            _HVAC_HISTORY_CURRENT["relays"] = {relay: False for relay in HVAC_HISTORY_RELAYS}
            _HVAC_HISTORY_CURRENT["relayStartedAtMs"] = {relay: None for relay in HVAC_HISTORY_RELAYS}
        else:
            _HVAC_HISTORY_CURRENT = _new_hvac_history_day(today, now_ms)
    return _HVAC_HISTORY_CURRENT


def _account_hvac_history_duration_locked(day: dict, until_ms: int) -> None:
    last_ms = int(day.get("updatedAtMs") or until_ms)
    delta = max(0, int(until_ms) - last_ms)
    if delta:
        totals = day.setdefault("totalsMs", {relay: 0 for relay in HVAC_HISTORY_RELAYS})
        relays = day.setdefault("relays", {relay: False for relay in HVAC_HISTORY_RELAYS})
        for relay in HVAC_HISTORY_RELAYS:
            if relays.get(relay):
                totals[relay] = max(0, int(totals.get(relay) or 0)) + delta
    day["updatedAtMs"] = int(until_ms)


def _rollover_hvac_history_locked(now_ms: int) -> None:
    global _HVAC_HISTORY_CURRENT
    current = _ensure_hvac_history_current_locked(now_ms)
    today = _date_key_from_ms(now_ms)
    wrote_archive = False
    while str(current.get("date")) != today:
        midnight_ms = _midnight_after_date_key(str(current.get("date")))
        relay_state = {relay: bool((current.get("relays") or {}).get(relay)) for relay in HVAC_HISTORY_RELAYS}
        _account_hvac_history_duration_locked(current, midnight_ms)
        for relay, on in relay_state.items():
            if on:
                current.setdefault("events", []).append({"relay": relay, "action": "off", "atMs": midnight_ms, "source": "day-rollover"})
        archive = _load_hvac_history_archive_locked()
        archive.setdefault("days", {})[str(current.get("date"))] = _deepcopy_json(current)
        next_day = _date_key_from_ms(midnight_ms + 1000)
        current = _new_hvac_history_day(next_day, midnight_ms, relay_state, "day-rollover")
        _HVAC_HISTORY_CURRENT = current
        wrote_archive = True
    if wrote_archive:
        _save_hvac_history_archive_locked(include_current=False)


def _record_hvac_history(relays: dict, source: str = "thermostat") -> None:
    now_ms = int(time.time() * 1000)
    normalized = _normalize_relay_outputs(relays or {})
    with _HVAC_HISTORY_LOCK:
        _rollover_hvac_history_locked(now_ms)
        day = _ensure_hvac_history_current_locked(now_ms)
        _account_hvac_history_duration_locked(day, now_ms)
        old_relays = day.setdefault("relays", {relay: False for relay in HVAC_HISTORY_RELAYS})
        starts = day.setdefault("relayStartedAtMs", {relay: None for relay in HVAC_HISTORY_RELAYS})
        cycles = day.setdefault("cycles", {relay: 0 for relay in HVAC_HISTORY_RELAYS})
        events = day.setdefault("events", [])
        for relay in HVAC_HISTORY_RELAYS:
            old_on = bool(old_relays.get(relay))
            new_on = bool(normalized.get(relay))
            if old_on == new_on:
                continue
            events.append({"relay": relay, "action": "on" if new_on else "off", "atMs": now_ms, "source": str(source or "thermostat")[:40]})
            if new_on:
                starts[relay] = now_ms
                cycles[relay] = max(0, int(cycles.get(relay) or 0)) + 1
            else:
                starts[relay] = None
            old_relays[relay] = new_on
        day["updatedAtMs"] = now_ms


def _refresh_hvac_history_now() -> None:
    relays = dict(_HVAC_HISTORY_LAST_RELAYS)
    source = str(_HVAC_HISTORY_LAST_SOURCE or "thermostat")
    _record_hvac_history(relays, source)


def _hvac_history_periods(day: dict, now_ms: int) -> list[dict]:
    active: dict[str, dict] = {}
    periods: list[dict] = []
    events = day.get("events") if isinstance(day.get("events"), list) else []
    for event in events:
        if not isinstance(event, dict):
            continue
        relay = str(event.get("relay") or "").lower()
        action = str(event.get("action") or "").lower()
        if relay not in HVAC_HISTORY_RELAYS or action not in {"on", "off"}:
            continue
        at_ms = int(event.get("atMs") or 0)
        if action == "on":
            active[relay] = {"relay": relay, "startMs": at_ms, "source": event.get("source") or "thermostat"}
        elif relay in active:
            start = active.pop(relay)
            periods.append({
                "relay": relay,
                "startMs": int(start.get("startMs") or at_ms),
                "endMs": at_ms,
                "durationMs": max(0, at_ms - int(start.get("startMs") or at_ms)),
                "source": start.get("source") or event.get("source") or "thermostat",
                "ongoing": False,
            })
    for relay, start in active.items():
        start_ms = int(start.get("startMs") or now_ms)
        periods.append({
            "relay": relay,
            "startMs": start_ms,
            "endMs": now_ms,
            "durationMs": max(0, now_ms - start_ms),
            "source": start.get("source") or "thermostat",
            "ongoing": True,
        })
    periods.sort(key=lambda item: (int(item.get("startMs") or 0), item.get("relay") or ""), reverse=True)
    return periods[:200]


def _hvac_history_payload(date_key: str | None = None) -> dict:
    _refresh_hvac_history_now()
    now_ms = int(time.time() * 1000)
    today = _date_key_from_ms(now_ms)
    requested = str(date_key or today).strip()[:10]
    if len(requested) != 10:
        requested = today
    with _HVAC_HISTORY_LOCK:
        archive = _load_hvac_history_archive_locked()
        current = _ensure_hvac_history_current_locked(now_ms)
        if requested == str(current.get("date")):
            day = _deepcopy_json(current)
        else:
            day = _deepcopy_json((archive.get("days") or {}).get(requested) or _new_hvac_history_day(requested, now_ms))
        dates = sorted(set((archive.get("days") or {}).keys()) | {str(current.get("date"))})
    totals = day.get("totalsMs") if isinstance(day.get("totalsMs"), dict) else {}
    cycles = day.get("cycles") if isinstance(day.get("cycles"), dict) else {}
    relays = day.get("relays") if isinstance(day.get("relays"), dict) else {}
    return {
        "ok": True,
        "date": requested,
        "today": today,
        "availableDates": dates,
        "summary": {
            relay: {
                "totalMs": max(0, int(totals.get(relay) or 0)),
                "cycles": max(0, int(cycles.get(relay) or 0)),
                "active": requested == today and bool(relays.get(relay)),
            }
            for relay in HVAC_HISTORY_RELAYS
        },
        "periods": _hvac_history_periods(day, now_ms),
        "updatedAtMs": int(day.get("updatedAtMs") or now_ms),
        "writePolicy": "Active-day history is held in RAM. By default, the SD card is written only when the day rolls over; clean shutdown snapshots are disabled. Set SMART_THERMOSTAT_HISTORY_SAVE_ON_SHUTDOWN=1 to save a final shutdown snapshot, or SMART_THERMOSTAT_HISTORY_PERSISTENCE=ram to keep history RAM-only.",
    }


def _hvac_history_dates_payload() -> dict:
    _refresh_hvac_history_now()
    with _HVAC_HISTORY_LOCK:
        archive = _load_hvac_history_archive_locked()
        current = _ensure_hvac_history_current_locked(int(time.time() * 1000))
        dates = sorted(set((archive.get("days") or {}).keys()) | {str(current.get("date"))})
    return {"ok": True, "dates": dates, "today": _date_key_from_ms()}


def _flush_hvac_history_to_disk() -> None:
    if not HISTORY_SAVE_ON_SHUTDOWN:
        return
    try:
        _refresh_hvac_history_now()
        with _HVAC_HISTORY_LOCK:
            _save_hvac_history_archive_locked(include_current=True)
    except Exception as exc:
        print(f"Unable to flush HVAC history: {exc}")


def _panel_config_payload() -> dict:
    record = _read_panel_config_record()
    return {
        "ok": True,
        "version": record["version"],
        "updatedAt": record["updatedAt"],
        "exists": isinstance(record.get("config"), dict),
        "config": record.get("config"),
    }



def _verify_settings_pin(payload: object) -> dict:
    """Verify against persisted configuration, never against a UI snapshot."""
    entered = payload.get("code") if isinstance(payload, dict) else None
    if not isinstance(entered, str) or not re.fullmatch(r"[0-9]{4}", entered):
        return {"ok": True, "valid": False}
    with _PANEL_CONFIG_LOCK:
        config = _read_panel_config_record().get("config")
        if not isinstance(config, dict):
            # Keep factory setup possible, but never use the factory PIN when
            # existing configuration files are damaged or unreadable.
            if PANEL_CONFIG_FILE.exists() or PANEL_CONFIG_BACKUP_FILE.exists():
                raise RuntimeError("Saved settings configuration is unavailable")
            config = {}
            expected = "3762"
        else:
            security = config.get("security") or {}
            expected = str(security.get("settingsCode") or "")
            if not re.fullmatch(r"[0-9]{4}", expected):
                raise RuntimeError("Saved settings PIN is unavailable")
        valid = secrets.compare_digest(entered, expected)
        result = {"ok": True, "valid": valid}
        if valid:
            result["config"] = config
        return result


_SETTINGS_PIN_CHANGE_LOCK = threading.Lock()


def _saved_settings_pin(record) -> str:
    config = record.get("config") if isinstance(record, dict) else None
    if not isinstance(config, dict):
        raise ValueError("Saved settings configuration is unavailable.")
    security = config.get("security") or {}
    pin = security.get("settingsCode")
    if not settings_pin_sync.pin_valid(pin):
        raise ValueError("Saved settings PIN is unavailable.")
    return pin


def _save_settings_pin_locked(record, new_pin):
    # This caller owns just the Settings PIN, never Alarmo or Room PINs.
    candidate = _deepcopy_json(record["config"])
    candidate.setdefault("security", {})["settingsCode"] = new_pin
    _write_panel_config_record(candidate, allow_settings_pin_change=True)
    saved = _panel_config_record_from_path(PANEL_CONFIG_FILE)
    try:
        verified = _saved_settings_pin(saved) == new_pin
    except ValueError:
        verified = False
    if not verified:
        _atomic_write_json(PANEL_CONFIG_FILE, record)
        raise RuntimeError("Settings PIN save could not be verified.")
    return saved


def _change_settings_pin(payload):
    if not isinstance(payload, dict):
        raise ValueError("Invalid Settings PIN change.")
    previous, new_pin = payload.get("previousPin"), payload.get("newPin")
    if not settings_pin_sync.pin_valid(previous) or not settings_pin_sync.pin_valid(new_pin):
        raise ValueError("Settings PIN must be exactly four digits.")
    if not _SETTINGS_PIN_CHANGE_LOCK.acquire(blocking=False):
        raise ValueError("A Settings PIN change is already in progress.")
    try:
        with _PANEL_CONFIG_LOCK:
            record = _read_panel_config_record()
            if not secrets.compare_digest(previous, _saved_settings_pin(record)):
                raise ValueError("Settings PIN changed on this screen. Close and reopen settings.")
            if previous == new_pin:
                return {"ok": True, "changed": False, "config": record["config"], "peers": []}
            _save_settings_pin_locked(record, new_pin)
        # Discovery and peer requests are outside the panel-config lock.
        # Each receiver only applies once and never invokes this fan-out.
        discovery_failed = False
        try:
            peers = settings_pin_sync.broadcast(_house_discover(), previous, new_pin)
        except Exception:
            peers = []
            discovery_failed = True
        with _PANEL_CONFIG_LOCK:
            latest = _read_panel_config_record()
        return {"ok": True, "changed": True, "config": latest["config"],
                "peers": peers, "discoveryFailed": discovery_failed}
    finally:
        _SETTINGS_PIN_CHANGE_LOCK.release()


def _receive_settings_pin(payload, client):
    with _PANEL_CONFIG_LOCK:
        record = _read_panel_config_record()
        previous = _saved_settings_pin(record)
        def save(new_pin):
            if new_pin != previous:
                _save_settings_pin_locked(record, new_pin)
        return settings_pin_sync.receive_change(payload, client, _HOUSE_ID, previous, save)


HOUSE_SYNC_SECTION_SPECS = {
    "blinds": "blinds",
    "lights": "lights",
    "roomControl": "controls",
}
HOUSE_SYNC_MAX_ROOMS = 64
HOUSE_SYNC_MAX_ITEMS_PER_ROOM = 96
HOUSE_SYNC_MAX_PROFILE_BYTES = 2 * 1024 * 1024


def _validate_house_sync_section(section_name: str, value: object) -> dict:
    """Validate one transferable page configuration without changing its data."""
    item_key = HOUSE_SYNC_SECTION_SPECS.get(str(section_name or ""))
    if not item_key or not isinstance(value, dict):
        raise ValueError(f"Source {section_name} configuration is missing or invalid")

    section = _deepcopy_json(value)
    rooms = section.get("rooms")
    if not isinstance(rooms, dict) or not rooms:
        raise ValueError(f"Source {section_name} configuration has no rooms")
    if len(rooms) > HOUSE_SYNC_MAX_ROOMS:
        raise ValueError(f"Source {section_name} configuration has too many rooms")

    for room_key, room in rooms.items():
        room_key_text = str(room_key or "").strip()
        if not room_key_text or len(room_key_text) > 120 or not isinstance(room, dict):
            raise ValueError(f"Source {section_name} contains an invalid room")
        label = room.get("label")
        if label is not None and (not isinstance(label, str) or len(label) > 200):
            raise ValueError(f"Source {section_name} room {room_key_text} has an invalid label")
        items = room.get(item_key)
        if not isinstance(items, list):
            raise ValueError(f"Source {section_name} room {room_key_text} has an invalid {item_key} list")
        if len(items) > HOUSE_SYNC_MAX_ITEMS_PER_ROOM:
            raise ValueError(f"Source {section_name} room {room_key_text} has too many entries")
        for item in items:
            if not isinstance(item, dict):
                raise ValueError(f"Source {section_name} room {room_key_text} contains an invalid entry")
            for field, limit in (("id", 240), ("name", 240), ("haName", 240), ("haEntityId", 300), ("domain", 80)):
                field_value = item.get(field)
                if field_value is not None and (not isinstance(field_value, str) or len(field_value) > limit):
                    raise ValueError(f"Source {section_name} contains an invalid {field} value")

    # Room-entry PINs and any future secret-like fields remain local to the
    # destination panel. House Sync transfers layout and entity assignments,
    # never credentials.
    secret_keys = {"accesscode", "coderequiredstates", "codepolicyrevision", "pin", "password", "token", "apikey", "secret"}

    def strip_secrets(value: object) -> object:
        if isinstance(value, dict):
            return {
                key: strip_secrets(child)
                for key, child in value.items()
                if str(key).replace("-", "").replace("_", "").lower() not in secret_keys
            }
        if isinstance(value, list):
            return [strip_secrets(child) for child in value]
        return value

    section = strip_secrets(section)
    rooms = section.get("rooms") if isinstance(section, dict) else {}
    active_room = str(section.get("room") or "").strip()
    if active_room not in rooms:
        section["room"] = next(iter(rooms))
    return section


def _house_sync_room_with_local_policies(source_room: dict, destination_room: object) -> dict:
    """Build the expected destination layout without importing any source PINs.

    Room IDs are commonly positional (e.g. living-control-1). Prefer the same
    HA entity even if its position/room changed, so rearranging a synced room
    never moves a local lock PIN to a different device. A legacy unassigned
    entry can only match the same unassigned local slot.
    """
    expected = _deepcopy_json(source_room)
    old_rooms = destination_room.get("rooms") if isinstance(destination_room, dict) else {}
    old_rooms = old_rooms if isinstance(old_rooms, dict) else {}
    by_entity = {}
    by_slot = {}

    def policy(control):
        return {field: _deepcopy_json(control[field])
                for field in ROOM_CODE_POLICY_FIELDS if field in control}

    for room_key, room in old_rooms.items():
        if not isinstance(room, dict) or not isinstance(room.get("controls"), list):
            continue
        for control in room["controls"]:
            if not isinstance(control, dict):
                continue
            entry_id = str(control.get("id") or "").strip()
            entity_id = str(control.get("haEntityId") or "").strip()
            entry = (room_key, entry_id, policy(control))
            if entity_id:
                by_entity.setdefault(entity_id, []).append(entry)
            elif entry_id:
                by_slot.setdefault((room_key, entry_id), []).append(entry)

    for room_key, room in expected["rooms"].items():
        for control in room["controls"]:
            entity_id = str(control.get("haEntityId") or "").strip()
            entry_id = str(control.get("id") or "").strip()
            if entity_id:
                matches = by_entity.get(entity_id, [])
                exact = [entry for entry in matches if entry_id and entry[:2] == (room_key, entry_id)]
                same_room = [entry for entry in matches if entry[0] == room_key]
                matches = exact or same_room or matches
            else:
                matches = by_slot.get((room_key, entry_id), []) if entry_id else []
            if not matches:
                continue
            # A revision is a local stale-write guard, not a protection rule.
            # Equivalent duplicate policies can use the most recent revision.
            def protection_signature(value):
                code = str(value.get("accessCode") or "")
                states = value.get("codeRequiredStates") if code else None
                return code, states

            local_policy = max((entry[2] for entry in matches), key=_room_code_policy_revision)
            if any(protection_signature(entry[2]) != protection_signature(local_policy) for entry in matches):
                # Multiple local copies of the same control can have different
                # protection. Without an unambiguous match, do not guess a PIN
                # or silently drop a restriction. No files have been changed.
                raise ValueError(f"Conflicting local PIN policies for Room control {entity_id or entry_id}. Review its duplicate entries before syncing")
            control.update(_deepcopy_json(local_policy))
    return expected


def _house_sync_profile_payload() -> dict:
    record = _read_panel_config_record()
    config = record.get("config") if isinstance(record, dict) else {}
    if not isinstance(config, dict):
        return {"ok": False, "error": "This thermostat does not have a valid panel configuration."}
    try:
        sections = {
            section_name: _validate_house_sync_section(section_name, config.get(section_name))
            for section_name in HOUSE_SYNC_SECTION_SPECS
        }
        sections["camera"] = camera_config.validate(config.get("camera") or {})
        encoded_size = len(json.dumps(sections, separators=(",", ":")).encode("utf-8"))
        if encoded_size > HOUSE_SYNC_MAX_PROFILE_BYTES:
            raise ValueError("The source House Sync profile is too large")
    except ValueError as exc:
        return {"ok": False, "error": str(exc)}

    thermostat = _read_thermostat_record().get("thermostat") or {}
    return {
        "ok": True,
        "schemaVersion": 1,
        "source": {
            "name": str(thermostat.get("name") or "IHA Thermostat").strip() or "IHA Thermostat",
            "serial": _stable_panel_serial(),
            "version": _read_version_value(),
        },
        "configVersion": int(record.get("version", 1) or 1),
        "configUpdatedAt": int(record.get("updatedAt", 0) or 0),
        "sections": sections,
    }


def _house_sync_safe_panel_url(value: object) -> str:
    """Allow House Sync only from a resolved private/local panel address."""
    base_url = _normalize_sync_panel_url(value)
    if not base_url:
        raise ValueError("The selected thermostat does not expose a valid panel URL")
    parsed = urlparse(base_url)
    host = str(parsed.hostname or "").strip()
    port = int(parsed.port or (443 if parsed.scheme == "https" else 8080))
    try:
        addresses = {
            str(sockaddr[0]).split("%", 1)[0]
            for _family, _socktype, _proto, _canonname, sockaddr in socket.getaddrinfo(
                host, port, type=socket.SOCK_STREAM
            )
            if sockaddr
        }
    except OSError as exc:
        raise ValueError(f"The selected thermostat address could not be resolved: {exc}") from exc
    if not addresses:
        raise ValueError("The selected thermostat address could not be resolved")
    private_v4 = (
        ipaddress.ip_network("10.0.0.0/8"),
        ipaddress.ip_network("172.16.0.0/12"),
        ipaddress.ip_network("192.168.0.0/16"),
    )
    private_v6 = ipaddress.ip_network("fc00::/7")
    for address in addresses:
        try:
            ip = ipaddress.ip_address(address)
        except ValueError as exc:
            raise ValueError("The selected thermostat resolved to an invalid address") from exc
        allowed = ip.is_loopback or ip.is_link_local
        if isinstance(ip, ipaddress.IPv4Address):
            allowed = allowed or any(ip in network for network in private_v4)
        else:
            allowed = allowed or ip in private_v6
        if not allowed:
            raise ValueError("House Sync is limited to thermostats on the local network")
    return base_url


def _fetch_house_sync_profile(panel_url: object) -> tuple[str, dict]:
    base_url = _house_sync_safe_panel_url(panel_url)
    req = request.Request(
        f"{base_url}/api/house-sync/profile",
        headers={
            "Accept": "application/json",
            "User-Agent": "SmartThermostatHouseSync/1.0",
            "Connection": "close",
        },
        method="GET",
    )
    try:
        with request.urlopen(req, timeout=max(4.0, HA_REQUEST_TIMEOUT_SECONDS * 2.0)) as resp:
            content_length = int(resp.headers.get("Content-Length") or 0)
            if content_length > HOUSE_SYNC_MAX_PROFILE_BYTES:
                raise ValueError("The source thermostat returned an oversized House Sync profile")
            raw = resp.read(HOUSE_SYNC_MAX_PROFILE_BYTES + 1)
    except error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")[:500]
        raise RuntimeError(f"Source thermostat returned HTTP {exc.code}: {body}") from exc
    except error.URLError as exc:
        raise RuntimeError(f"Could not reach source thermostat {base_url}: {exc.reason}") from exc
    if len(raw) > HOUSE_SYNC_MAX_PROFILE_BYTES:
        raise ValueError("The source thermostat returned an oversized House Sync profile")
    try:
        profile = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValueError("The source thermostat returned an invalid House Sync profile") from exc
    if not isinstance(profile, dict) or profile.get("ok") is False:
        raise ValueError(str((profile or {}).get("error") if isinstance(profile, dict) else "Invalid House Sync profile"))
    return base_url, profile


def _apply_house_sync_payload(payload: object) -> dict:
    if not isinstance(payload, dict):
        return {"ok": False, "error": "House Sync request must be an object"}
    try:
        base_url, profile = _fetch_house_sync_profile(
            payload.get("sourcePanelUrl") or payload.get("panelUrl") or payload.get("source")
        )
        try:
            schema_version = int(profile.get("schemaVersion", 1) or 1)
        except (TypeError, ValueError):
            schema_version = 0
        if schema_version != 1:
            raise ValueError("The source thermostat uses an unsupported House Sync profile version")
        source = profile.get("source") if isinstance(profile.get("source"), dict) else {}
        source_serial = str(source.get("serial") or "").strip()
        if source_serial and source_serial == _stable_panel_serial():
            raise ValueError("Select a different thermostat as the House Sync source")
        raw_sections = profile.get("sections")
        if not isinstance(raw_sections, dict):
            raise ValueError("The source thermostat did not provide House Sync sections")
        sections = {
            section_name: _validate_house_sync_section(section_name, raw_sections.get(section_name))
            for section_name in HOUSE_SYNC_SECTION_SPECS
        }
        # Older peers do not advertise camera settings; never erase local cameras.
        if "camera" in raw_sections:
            sections["camera"] = camera_config.validate(raw_sections["camera"])
        encoded_size = len(json.dumps(sections, separators=(",", ":")).encode("utf-8"))
        if encoded_size > HOUSE_SYNC_MAX_PROFILE_BYTES:
            raise ValueError("The source House Sync profile is too large")
    except (ValueError, RuntimeError) as exc:
        return {"ok": False, "error": str(exc)}

    with _PANEL_CONFIG_LOCK:
        before_record = _read_panel_config_record()
        before_config = before_record.get("config") if isinstance(before_record, dict) else {}
        if not isinstance(before_config, dict):
            return {"ok": False, "error": "The destination panel configuration is invalid; nothing was changed."}
        # The advertised Room section intentionally excludes entry PINs and
        # their local protection rules. The saved result has to match the
        # transferable source layout *plus* the destination's existing policy
        # for matching controls. Build that exact expectation before saving.
        expected_sections = _deepcopy_json(sections)
        try:
            expected_sections["roomControl"] = _house_sync_room_with_local_policies(
                sections["roomControl"], before_config.get("roomControl"))
            if _validate_house_sync_section("roomControl", expected_sections["roomControl"]) != sections["roomControl"]:
                raise ValueError("The prepared Room layout does not match the source")
        except ValueError as exc:
            return {"ok": False, "error": f"House Sync failed: {exc}. Nothing was changed."}

        candidate = _deepcopy_json(before_config)
        for section_name, section in expected_sections.items():
            candidate[section_name] = _deepcopy_json(section)
        try:
            written = _write_panel_config_record(
                candidate, allow_camera_settings="camera" in sections,
                house_sync_room_policies_prepared=True)
            # Verify the primary file itself, not only the writer's return
            # value or a read that might silently fall back to the backup.
            saved = _panel_config_record_from_path(PANEL_CONFIG_FILE)
            if (not isinstance(written, dict) or not isinstance(saved, dict)
                    or saved["version"] != written.get("version")):
                raise RuntimeError("The updated configuration could not be verified")
            saved_config = saved.get("config")
            for section_name, expected in expected_sections.items():
                if saved_config.get(section_name) != expected:
                    raise RuntimeError(f"The saved {section_name} configuration did not match the expected synced settings")
            written = saved
        except Exception as exc:
            rollback_ok = False
            try:
                # Restore the exact previous record under the same lock.
                # A normal full-config save would back up the rejected
                # candidate and might re-merge its Room-entry PIN policies.
                # Keep the known-good backup and do not rewrite an unchanged
                # primary record.
                if _panel_config_record_from_path(PANEL_CONFIG_FILE) != before_record:
                    _atomic_write_json(PANEL_CONFIG_FILE, before_record)
                rollback_ok = _panel_config_record_from_path(PANEL_CONFIG_FILE) == before_record
            except Exception:
                rollback_ok = False
            detail = "The original configuration was restored." if rollback_ok else "Automatic rollback could not be verified; use panel-config.backup.json."
            return {"ok": False, "error": f"House Sync failed: {exc}. {detail}"}

    source_name = str(source.get("name") or payload.get("sourceName") or "source thermostat").strip() or "source thermostat"
    return {
        "ok": True,
        "message": (f"House Sync copied Blinds, Lights, Room, and Camera from {source_name}." if "camera" in sections
                    else f"House Sync copied Blinds, Lights, and Room from {source_name}. The source does not support Camera sync; local camera settings were retained."),
        "source": {"name": source_name, "serial": source_serial, "panelUrl": base_url},
        "sections": list(sections),
        "version": int(written.get("version", 1) or 1),
        "updatedAt": int(written.get("updatedAt", 0) or 0),
        "config": written.get("config"),
        "backupFile": PANEL_CONFIG_BACKUP_FILE.name,
    }


def _request_client_is_loopback(handler: BaseHTTPRequestHandler) -> bool:
    try:
        address = str((handler.client_address or ("",))[0]).split("%", 1)[0]
        return ipaddress.ip_address(address).is_loopback
    except (ValueError, TypeError):
        return False


def _request_client_is_private_network(handler: BaseHTTPRequestHandler) -> bool:
    try:
        address = str((handler.client_address or ("",))[0]).split("%", 1)[0]
        ip = ipaddress.ip_address(address)
        return bool(ip.is_loopback or ip.is_link_local or ip.is_private)
    except (ValueError, TypeError):
        return False


def _config_backup_filename() -> str:
    thermostat = _read_thermostat_record()["thermostat"]
    raw_name = str(thermostat.get("name") or "smart-thermostat").strip().lower()
    safe_name = "".join(ch if ch.isalnum() else "-" for ch in raw_name).strip("-") or "smart-thermostat"
    while "--" in safe_name:
        safe_name = safe_name.replace("--", "-")
    timestamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    return f"{safe_name}-config-{timestamp}.json"


def _backup_read_optional_json(path: Path) -> dict | None:
    """Snapshot an independent settings file; fail rather than silently omit corruption."""
    if not path.exists():
        return None
    value = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(value, dict):
        raise ValueError(f"Invalid backup source: {path.name}")
    return value


def _config_export_payload_unlocked(server_port: int | str | None = None) -> dict:
    # A download is a read-only snapshot: never flush state or repair panel
    # configuration just because someone requests a backup. Save paths remain
    # responsible for persisting intentional settings changes.
    live_thermostat = _read_thermostat_record().get("thermostat") or {}
    panel_record = _read_panel_config_record()
    thermostat_record = _thermostat_record_for_disk(_read_thermostat_record())
    exported_at = int(time.time())
    return {
        "ok": True,
        "exportType": "smart-thermostat-config-backup",
        "exportVersion": 2,
        "exportedAt": exported_at,
        "exportedAtIso": datetime.now().astimezone().isoformat(timespec="seconds"),
        "appVersion": _read_version_value(),
        "system": _system_info_payload(server_port),
        "records": {
            "panelConfig": panel_record,
            "thermostatState": thermostat_record,
            "thermostatSchedules": _backup_read_optional_json(THERMOSTAT_SCHEDULES_FILE),
            "deviceInternetConfig": _backup_read_optional_json(DEVICE_INTERNET_CONFIG_FILE),
            "volumeLockShared": _backup_read_optional_json(_VOLUME_LOCK_SHARED_FILE),
        },
        # Convenience copies make the file easy to inspect or import by hand.
        "config": panel_record.get("config") or {},
        "thermostat": thermostat_record.get("thermostat") or {},
    }


def _config_export_payload(server_port: int | str | None = None) -> dict:
    """Export against the shared restore/disk-write transaction boundary."""
    with _PANEL_CONFIG_LOCK, _THERMOSTAT_RECORD_LOCK, _DEVICE_INTERNET_CONFIG_LOCK, _VOLUME_LOCK_SHARED_LOCK, _CONFIG_DISK_TRANSACTION_LOCK, _CONFIG_RESTORE_LOCK:
        return _config_export_payload_unlocked(server_port)


def _send_json_download(handler: BaseHTTPRequestHandler, filename: str, payload: dict) -> None:
    body = json.dumps(payload, indent=2, sort_keys=True).encode("utf-8")
    safe_filename = filename.replace('"', "").replace("\r", "").replace("\n", "") or "smart-thermostat-config.json"
    handler.send_response(200)
    handler.send_header("Content-Type", "application/json; charset=utf-8")
    handler.send_header("Content-Disposition", f'attachment; filename="{safe_filename}"')
    handler.send_header("Content-Length", str(len(body)))
    handler.send_header("Cache-Control", "no-store")
    handler.send_header("Connection", "close")
    handler.end_headers()
    handler.close_connection = True
    handler.wfile.write(body)


def _send_html(handler: BaseHTTPRequestHandler, body: str) -> None:
    raw = body.encode("utf-8")
    handler.send_response(200)
    handler.send_header("Content-Type", "text/html; charset=utf-8")
    handler.send_header("X-Frame-Options", "DENY")
    handler.send_header("Content-Security-Policy", "frame-ancestors 'none'; base-uri 'none'")
    handler.send_header("Referrer-Policy", "no-referrer")
    handler.send_header("X-Content-Type-Options", "nosniff")
    handler.send_header("Content-Length", str(len(raw)))
    handler.send_header("Cache-Control", "no-store")
    handler.send_header("Connection", "close")
    handler.end_headers()
    handler.close_connection = True
    handler.wfile.write(raw)


def _config_portal_url(server_port: int | str | None = None) -> str:
    info = _system_info_payload(server_port)
    ip = str(info.get("ipAddress") or "127.0.0.1").strip() or "127.0.0.1"
    try:
        port = int(info.get("port") or server_port or 8080)
    except (TypeError, ValueError):
        port = 8080
    return f"http://{ip}:{port}"


def _config_web_portal_activate() -> dict:
    now = time.monotonic()
    with _CONFIG_WEB_PORTAL_LOCK:
        global _CONFIG_WEB_PORTAL_ENABLED_UNTIL, _CONFIG_WEB_PORTAL_STARTED_AT, _CONFIG_WEB_PORTAL_LAST_ACTIVITY_AT, _CONFIG_WEB_PORTAL_TOKEN, _CONFIG_WEB_PORTAL_REVISION
        global _SYNC_ARMED_UNTIL, _SYNC_ARM_SOURCE, _SYNC_LAST_REQUEST_SIGNATURE, _SYNC_LAST_REQUEST_AT
        if _CONFIG_WEB_PORTAL_ENABLED_UNTIL <= now or not _CONFIG_WEB_PORTAL_TOKEN:
            _CONFIG_WEB_PORTAL_TOKEN = secrets.token_urlsafe(32)
            _CONFIG_WEB_PORTAL_REVISION = time.monotonic_ns()
            # A temperature edit in maintenance mode must not fan out to peers,
            # and a previous armed Sync must not spring back on after shutdown.
            with _SYNC_ARM_LOCK:
                _SYNC_ARMED_UNTIL = 0.0
                _SYNC_ARM_SOURCE = ""
                _SYNC_LAST_REQUEST_SIGNATURE = ""
                _SYNC_LAST_REQUEST_AT = 0.0
        _CONFIG_WEB_PORTAL_STARTED_AT = now
        _CONFIG_WEB_PORTAL_LAST_ACTIVITY_AT = now
        _CONFIG_WEB_PORTAL_ENABLED_UNTIL = now + CONFIG_WEB_PORTAL_TIMEOUT_SECONDS
        return {
            "active": True,
            "haActionsPaused": True,
            "revision": _CONFIG_WEB_PORTAL_REVISION,
            "maintenanceMessage": WEB_MAINTENANCE_MESSAGE,
            "timeoutSeconds": int(CONFIG_WEB_PORTAL_TIMEOUT_SECONDS),
        }


def _config_web_portal_active(touch: bool = False) -> bool:
    now = time.monotonic()
    with _CONFIG_WEB_PORTAL_LOCK:
        global _CONFIG_WEB_PORTAL_ENABLED_UNTIL, _CONFIG_WEB_PORTAL_LAST_ACTIVITY_AT, _CONFIG_WEB_PORTAL_TOKEN, _CONFIG_WEB_PORTAL_REVISION
        if _CONFIG_WEB_PORTAL_ENABLED_UNTIL <= now:
            if _CONFIG_WEB_PORTAL_TOKEN or _CONFIG_WEB_PORTAL_ENABLED_UNTIL:
                _CONFIG_WEB_PORTAL_REVISION = time.monotonic_ns()
            _CONFIG_WEB_PORTAL_ENABLED_UNTIL = 0.0
            _CONFIG_WEB_PORTAL_TOKEN = ""
            return False
        if touch:
            _CONFIG_WEB_PORTAL_LAST_ACTIVITY_AT = now
            _CONFIG_WEB_PORTAL_ENABLED_UNTIL = now + CONFIG_WEB_PORTAL_TIMEOUT_SECONDS
        return True


class WebMaintenanceError(RuntimeError):
    """An attempted device action was rejected, not queued for later."""


def _require_ha_actions_available():
    # Only check the existing memory-only portal lease, never extend it.
    if _config_web_portal_active(touch=False):
        raise WebMaintenanceError(WEB_MAINTENANCE_MESSAGE)


def _web_maintenance_state() -> dict:
    with _CONFIG_WEB_PORTAL_LOCK:
        active = _config_web_portal_active(touch=False)
        return {"active": active, "haActionsPaused": active,
                "revision": _CONFIG_WEB_PORTAL_REVISION,
                "maintenanceMessage": WEB_MAINTENANCE_MESSAGE if active else ""}


def _ha_request_requires_action_permission(method, path):
    method = str(method or "").upper()
    return method not in {"GET", "HEAD"} and not (
        method == "POST" and urlparse(str(path)).path in _WEB_MAINTENANCE_CONFIG_HA_POSTS
    )


def _config_web_portal_stop_payload() -> dict:
    with _CONFIG_WEB_PORTAL_LOCK:
        global _CONFIG_WEB_PORTAL_ENABLED_UNTIL, _CONFIG_WEB_PORTAL_STARTED_AT, _CONFIG_WEB_PORTAL_LAST_ACTIVITY_AT, _CONFIG_WEB_PORTAL_TOKEN, _CONFIG_WEB_PORTAL_REVISION
        was_active = _CONFIG_WEB_PORTAL_ENABLED_UNTIL > time.monotonic()
        if _CONFIG_WEB_PORTAL_TOKEN or _CONFIG_WEB_PORTAL_ENABLED_UNTIL:
            _CONFIG_WEB_PORTAL_REVISION = time.monotonic_ns()
        revision = _CONFIG_WEB_PORTAL_REVISION
        _CONFIG_WEB_PORTAL_ENABLED_UNTIL = 0.0
        _CONFIG_WEB_PORTAL_STARTED_AT = 0.0
        _CONFIG_WEB_PORTAL_LAST_ACTIVITY_AT = 0.0
        _CONFIG_WEB_PORTAL_TOKEN = ""
        if was_active:
            try:
                web_mirror.native_request({"op": "cancel-all"}, timeout=0.35)
            except RuntimeError:
                pass  # Native pointer watchdog also releases on disconnect.
    return {
        "ok": True,
        "active": False,
        "wasActive": was_active,
        "haActionsPaused": False,
        "revision": revision,
        "message": "Web UI stopped. Home Assistant actions resumed.",
    }


def _config_web_portal_status_payload(server_port: int | str | None = None) -> dict:
    """Return the temporary Backup / Settings portal state without extending it."""
    now = time.monotonic()
    with _CONFIG_WEB_PORTAL_LOCK:
        maintenance = _web_maintenance_state()
        active = maintenance["active"]
        enabled_until = float(_CONFIG_WEB_PORTAL_ENABLED_UNTIL or 0.0)
        started_at = float(_CONFIG_WEB_PORTAL_STARTED_AT or 0.0)
        last_activity_at = float(_CONFIG_WEB_PORTAL_LAST_ACTIVITY_AT or 0.0)
    remaining = max(0, int(round(enabled_until - now))) if active else 0
    return {
        **maintenance,
        "url": _config_portal_url(server_port) if active else None,
        "timeoutSeconds": int(CONFIG_WEB_PORTAL_TIMEOUT_SECONDS),
        "remainingSeconds": remaining,
        "started": bool(started_at),
        "recentActivity": bool(last_activity_at),
    }


def _config_transfer_closed_html() -> str:
    return """<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <title>Web UI Closed</title>
  <style>
    :root { color-scheme: dark; font-family: Arial, Helvetica, sans-serif; }
    body { margin:0; min-height:100vh; display:grid; place-items:center; color:#f7fbff; background:linear-gradient(135deg,#071222,#101d35,#050913); }
    .card { width:min(680px, calc(100% - 36px)); border:1px solid rgba(255,255,255,.14); border-radius:28px; padding:28px; background:rgba(255,255,255,.075); box-shadow:0 18px 55px rgba(0,0,0,.28); }
    .eyebrow { color:#46e8ff; font-size:12px; font-weight:900; letter-spacing:4px; text-transform:uppercase; }
    h1 { margin:8px 0 10px; font-size:clamp(32px,5vw,54px); line-height:.95; }
    p { color:#a8b6cf; line-height:1.5; font-size:17px; }
    body { background:radial-gradient(ellipse at 22% 0%,#4c5045,transparent 55%),radial-gradient(ellipse at 70% 55%,#365d5d,transparent 65%),#101b20; }
    .card { background:linear-gradient(145deg,rgba(192,221,215,.15),rgba(21,38,43,.75)); border-color:rgba(211,239,234,.25); box-shadow:inset 0 1px 0 rgba(255,255,255,.16),0 16px 36px rgba(4,15,18,.24); }
    .eyebrow { color:#a9ebd9; letter-spacing:2px; }
    p { color:#c5d4d6; }
  </style>
</head>
<body>
  <main class="card">
    <div class="eyebrow">Smart Thermostat</div>
    <h1>Web UI is closed</h1>
    <p>Enable Web UI in Home Assistant or open Web UI on the thermostat panel to temporarily enable this page.</p>
  </main>
</body>
</html>"""


def _config_web_portal_payload(server_port: int | str | None = None) -> dict:
    info = _system_info_payload(server_port)
    url = _config_portal_url(server_port)
    portal = _config_web_portal_activate()
    return {
        "ok": True,
        "message": "Web UI is ready.",
        "url": url,
        "ipAddress": info.get("ipAddress"),
        "port": info.get("port"),
        "address": info.get("address"),
        "thermostatName": info.get("thermostatName") or info.get("name"),
        "note": "Open this address from a computer on the same network. The portal closes after its inactivity timeout, or when Shut Down Web UI is selected on the panel, in the browser, or through Home Assistant.",
        "resourceMode": "temporary-live-panel-mirror",
        "active": portal.get("active"),
        "haActionsPaused": portal.get("haActionsPaused"),
        "revision": portal.get("revision"),
        "maintenanceMessage": portal.get("maintenanceMessage"),
        "timeoutSeconds": portal.get("timeoutSeconds"),
    }



def _settings_entity_id(value: object) -> str:
    if isinstance(value, dict):
        value = value.get("entityId") or value.get("entity_id")
    return str(value or "").strip()


def _settings_entity_from_item(item: object) -> dict | None:
    if not isinstance(item, dict):
        return None
    entity_id = _settings_entity_id(item)
    if not entity_id or "." not in entity_id:
        return None
    attributes = item.get("attributes") if isinstance(item.get("attributes"), dict) else {}
    domain = str(item.get("domain") or entity_id.split(".", 1)[0]).strip().lower()
    name = str(
        item.get("name")
        or item.get("friendlyName")
        or item.get("friendly_name")
        or attributes.get("friendly_name")
        or entity_id
    ).strip() or entity_id
    unit = str(
        item.get("unitOfMeasurement")
        or item.get("unit_of_measurement")
        or attributes.get("unit_of_measurement")
        or ""
    ).strip()
    payload = {
        "entityId": entity_id,
        "name": name[:160],
        "domain": domain,
        "state": item.get("state"),
        "unitOfMeasurement": unit[:32],
    }
    # Preserve the IHA peer metadata used by the existing Sync path. Generic
    # sensor/door/person fields stay small, while selected thermostat peers keep
    # their direct panel route and capability markers.
    for key in ("serial", "panelUrl", "panel_url", "syncCapable", "ihaPanel", "available", "away", "doorPauseActive"):
        if key in item:
            payload[key] = item.get(key)
    return payload


def _settings_entity_catalog() -> tuple[dict[str, list[dict]], dict[str, dict], list[str]]:
    """Build a token-free entity catalog for the temporary settings portal."""
    record = _read_panel_config_record()
    config = record.get("config") if isinstance(record, dict) else {}
    integrations = config.get("integrations") if isinstance(config, dict) else {}
    ha = integrations.get("homeAssistant") if isinstance(integrations, dict) else {}
    ha = ha if isinstance(ha, dict) else {}
    thermostat = _read_thermostat_record().get("thermostat") or {}
    warnings: list[str] = []
    by_id: dict[str, dict] = {}
    sync_allowed: set[str] = set()

    def add(item: object) -> None:
        clean = _settings_entity_from_item(item)
        if clean:
            by_id[clean["entityId"]] = clean

    # Keep every currently selected or previously discovered option available,
    # even if Home Assistant is temporarily offline while the portal is open.
    for key in (
        "currentTempEntity", "outdoorTempEntity", "weatherEntity",
        "externalHeatControlEntity", "externalCoolControlEntity", "externalFanControlEntity",
        "doorEntity", "alarmEntity",
    ):
        add(ha.get(key))
    add(ha.get("selectedMediaPlayerId"))
    for item in ha.get("mediaPlayerEntities") if isinstance(ha.get("mediaPlayerEntities"), list) else []:
        add(item)
    for key in (
        "currentTempAvailableEntities", "weatherAvailableEntities",
        "externalAirControlAvailableEntities", "doorAvailableEntities",
        "pauseFunctionAvailableEntities", "personAvailableEntities", "alarmAvailableEntities",
    ):
        values = ha.get(key)
        if isinstance(values, list):
            for item in values:
                add(item)
    for key in ("syncThermostatEntities", "syncAvailableThermostatEntities"):
        values = ha.get(key)
        if isinstance(values, list):
            for item in values:
                add(item)
                entity_id = _settings_entity_id(item)
                if entity_id:
                    sync_allowed.add(entity_id)
    for key in ("autoAwayPeople", "people"):
        values = thermostat.get(key) if isinstance(thermostat, dict) else []
        if isinstance(values, list):
            for item in values:
                add(item)
    for key in ("externalHeatEntity", "externalCoolEntity", "externalFanEntity"):
        add(thermostat.get(key) if isinstance(thermostat, dict) else None)
    pause = thermostat.get("pauseFunction") if isinstance(thermostat, dict) else {}
    if isinstance(pause, dict) and isinstance(pause.get("entries"), list):
        for item in pause.get("entries") or []:
            add(item)

    ha_url, token = _ha_credentials_from_panel_config()
    if ha_url and token:
        try:
            for item in _ha_all_states_cached(ha_url, token):
                add(item)
        except Exception as exc:
            warnings.append(f"Home Assistant entities could not be refreshed: {exc}")
        try:
            saved_sync = ha.get("syncThermostatEntities") if isinstance(ha.get("syncThermostatEntities"), list) else []
            local_name = str(thermostat.get("name") or "") if isinstance(thermostat, dict) else ""
            for item in _fetch_ha_sync_thermostats(ha_url, token, saved_sync, local_name):
                add(item)
                entity_id = _settings_entity_id(item)
                if entity_id:
                    sync_allowed.add(entity_id)
        except Exception as exc:
            warnings.append(f"IHA sync thermostats could not be refreshed: {exc}")
    else:
        warnings.append("Home Assistant is not configured; only saved entity selections are available.")

    groups: dict[str, list[dict]] = {
        "temperature": [],
        "outdoor": [],
        "airControls": [],
        "doors": [],
        "people": [],
        "syncThermostats": [],
        "switches": [],
        "brightnessTriggers": [],
        "mediaPlayers": [],
        "alarms": [],
    }
    for item in by_id.values():
        domain = item.get("domain")
        if domain in {"sensor", "climate"}:
            groups["temperature"].append(item)
        if domain in {"sensor", "weather"}:
            groups["outdoor"].append(item)
        if domain in {"switch", "input_boolean"}:
            groups["airControls"].append(item)
        if domain in {"binary_sensor", "cover"}:
            groups["doors"].append(item)
        if domain == "person":
            groups["people"].append(item)
        if domain == "switch":
            groups["switches"].append(item)
        if domain in {"binary_sensor", "input_boolean", "switch"}:
            groups["brightnessTriggers"].append(item)
        if domain == "media_player":
            groups["mediaPlayers"].append(item)
        if domain == "alarm_control_panel":
            groups["alarms"].append(item)
        if domain == "climate" and item.get("entityId") in sync_allowed:
            groups["syncThermostats"].append(item)
    for values in groups.values():
        values.sort(key=lambda item: (str(item.get("name") or "").lower(), item.get("entityId") or ""))
    return groups, by_id, warnings


def _settings_source_mode(value: object) -> str:
    return "external" if str(value or "").strip().lower() in {"external", "home-assistant", "ha", "remote"} else "internal"



def _settings_bool_value(value: object, default: bool = False) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    text = str(value or "").strip().lower()
    if text in {"1", "true", "yes", "on", "enabled"}:
        return True
    if text in {"0", "false", "no", "off", "disabled"}:
        return False
    return bool(default)


def _settings_time_value(value: object, default: str) -> str:
    text = str(value or "").strip()
    match = re.fullmatch(r"(\d{1,2}):(\d{2})", text)
    if match:
        hour = int(match.group(1))
        minute = int(match.group(2))
        if 0 <= hour <= 23 and 0 <= minute <= 59:
            return f"{hour:02d}:{minute:02d}"
    return default


def _normalize_display_theme(value: object) -> str:
    return "original" if str(value or "").strip().lower() == "original" else "glassy"


def _settings_display_current(config: dict) -> dict:
    display = config.get("display") if isinstance(config.get("display"), dict) else {}

    def minutes(key: str, default: int) -> int:
        try:
            return max(1, min(720, int(round(float(display.get(key, default))))))
        except (TypeError, ValueError):
            return default

    def percent(key: str, default: int) -> int:
        try:
            return max(8, min(100, int(round(float(display.get(key, default))))))
        except (TypeError, ValueError):
            return default

    try:
        step = int(round(float(display.get("timeoutAdjustmentStepMinutes", 1))))
    except (TypeError, ValueError):
        step = 1
    if step not in {1, 5}:
        step = 1

    rules: list[dict] = []
    for raw in display.get("brightnessEntityRules") if isinstance(display.get("brightnessEntityRules"), list) else []:
        if not isinstance(raw, dict):
            continue
        entity_id = str(raw.get("entityId") or raw.get("entity_id") or "").strip()
        if not entity_id or "." not in entity_id:
            continue
        domain = str(raw.get("domain") or entity_id.split(".", 1)[0]).strip().lower()
        if domain not in {"binary_sensor", "input_boolean", "switch"}:
            continue
        state = str(raw.get("state") or "on").strip().lower()
        state = state if state in {"on", "off"} else "on"
        try:
            brightness = max(8, min(100, int(round(float(raw.get("brightnessPercent", 40))))))
        except (TypeError, ValueError):
            brightness = 40
        rules.append({
            "entityId": entity_id,
            "name": str(raw.get("name") or raw.get("friendly_name") or entity_id),
            "domain": domain,
            "state": state,
            "brightnessPercent": brightness,
            "sleepScreen": _settings_bool_value(raw.get("sleepScreen"), False),
        })

    return {
        "theme": _normalize_display_theme(display.get("theme")),
        "inactivityAutoOffEnabled": _settings_bool_value(display.get("inactivityAutoOffEnabled"), True),
        "inactivityAutoOffMinutes": minutes("inactivityAutoOffMinutes", 180),
        "motionAutoSleepEnabled": _settings_bool_value(display.get("motionAutoSleepEnabled"), False),
        "motionAutoSleepMinutes": minutes("motionAutoSleepMinutes", 5),
        "motionAutoWakeEnabled": _settings_bool_value(display.get("motionAutoWakeEnabled"), False),
        "timeoutAdjustmentStepMinutes": step,
        "brightnessNormalPercent": percent("brightnessNormalPercent", 100),
        "brightnessTimeEnabled": _settings_bool_value(display.get("brightnessTimeEnabled"), False),
        "brightnessTimeStart": _settings_time_value(display.get("brightnessTimeStart"), "22:00"),
        "brightnessTimeEnd": _settings_time_value(display.get("brightnessTimeEnd"), "07:00"),
        "brightnessTimePercent": percent("brightnessTimePercent", 40),
        "brightnessEntityRules": rules,
    }


_AUDIO_WEB_NUMBER_CONTROLS = ("gain", "bass", "treble", "music_surround")
_AUDIO_WEB_SWITCH_CONTROLS = ("tv_power", "projector", "subwoofer", "surround")
_AUDIO_WEB_CONTROLS = _AUDIO_WEB_NUMBER_CONTROLS + _AUDIO_WEB_SWITCH_CONTROLS


def _settings_audio_default_presets() -> dict:
    return {
        "show": {"label": "Show Mode", "volume": None, "numbers": {"gain": 0, "bass": 8, "treble": 8}, "switches": {"subwoofer": "off", "surround": "on"}},
        "volume40": {"label": "40% Volume", "volume": 40, "numbers": {"gain": "max", "bass": "max", "treble": 8}, "switches": {"subwoofer": "on", "surround": "on"}},
        "max": {"label": "Max", "volume": 100, "numbers": {"gain": "max", "bass": "max", "treble": 8}, "switches": {"subwoofer": "on", "surround": "on"}},
        "movie": {"label": "Movie Mode", "volume": None, "numbers": {}, "switches": {}},
    }


def _settings_audio_current(config: dict) -> dict:
    audio = config.get("audio") if isinstance(config.get("audio"), dict) else {}
    enabled_raw = audio.get("enabledControls") if isinstance(audio.get("enabledControls"), dict) else {}
    enabled = {key: _settings_bool_value(enabled_raw.get(key), True) for key in _AUDIO_WEB_CONTROLS}

    groups: list[dict] = []
    seen: set[str] = set()
    for index, raw in enumerate(audio.get("groups") if isinstance(audio.get("groups"), list) else []):
        if not isinstance(raw, dict):
            continue
        name = str(raw.get("name") or "").strip()
        members: list[str] = []
        for value in raw.get("members") if isinstance(raw.get("members"), list) else []:
            entity_id = str(value or "").strip()
            if entity_id.startswith("media_player.") and entity_id not in members:
                members.append(entity_id)
        if not name or len(members) < 2:
            continue
        coordinator = str(raw.get("coordinatorId") or "").strip()
        if coordinator not in members:
            coordinator = members[0]
        group_id = str(raw.get("id") or "").strip() or f"audio-group-{index + 1}"
        if group_id in seen:
            group_id = f"{group_id}-{index + 1}"
        seen.add(group_id)
        groups.append({"id": group_id, "name": name[:80], "members": members, "coordinatorId": coordinator})

    defaults = _settings_audio_default_presets()
    custom = audio.get("presets") if isinstance(audio.get("presets"), dict) else {}
    presets: dict[str, dict] = {}
    for key, base in defaults.items():
        merged = _deepcopy_json(base)
        saved = custom.get(key) if isinstance(custom.get(key), dict) else {}
        if saved:
            if str(saved.get("label") or "").strip():
                merged["label"] = str(saved.get("label"))[:80]
            if "volume" in saved:
                merged["volume"] = saved.get("volume")
            if isinstance(saved.get("numbers"), dict):
                merged["numbers"] = _deepcopy_json(saved.get("numbers"))
            if isinstance(saved.get("switches"), dict):
                merged["switches"] = _deepcopy_json(saved.get("switches"))
        presets[key] = merged

    return {
        "enabledControls": enabled,
        "autoNavigate": _settings_bool_value(audio.get("autoNavigate"), False),
        "groups": groups,
        "presets": presets,
    }


def _config_settings_current() -> dict:
    thermostat = _read_thermostat_record().get("thermostat") or {}
    thermostat = thermostat if isinstance(thermostat, dict) else {}
    record = _read_panel_config_record()
    config = record.get("config") if isinstance(record, dict) else {}
    config = config if isinstance(config, dict) else {}
    integrations = config.get("integrations") if isinstance(config.get("integrations"), dict) else {}
    ha = integrations.get("homeAssistant") if isinstance(integrations.get("homeAssistant"), dict) else {}
    family_center = integrations.get("familyCenter") if isinstance(integrations.get("familyCenter"), dict) else {}
    display = config.get("display") if isinstance(config.get("display"), dict) else {}
    alarm = config.get("alarm") if isinstance(config.get("alarm"), dict) else {}
    security = config.get("security") if isinstance(config.get("security"), dict) else {}
    limits = thermostat.get("limits") if isinstance(thermostat.get("limits"), dict) else {}
    cool_limits = limits.get("cool") if isinstance(limits.get("cool"), dict) else {}
    heat_limits = limits.get("heat") if isinstance(limits.get("heat"), dict) else {}
    pause = thermostat.get("pauseFunction") if isinstance(thermostat.get("pauseFunction"), dict) else {}
    pause_entries = pause.get("entries") if isinstance(pause.get("entries"), list) else []

    def first_entity(value: object) -> str:
        return _settings_entity_id(value)

    return {
        "name": str(thermostat.get("name") or "IHA Thermostat"),
        "fan": str(thermostat.get("fan") or "auto"),
        "kidMode": bool(thermostat.get("kidMode")),
        "screenOrientation": str(display.get("screenOrientation") or "upright"),
        "awayHeat": thermostat.get("awayHeat", 55),
        "awayCool": thermostat.get("awayCool", 85),
        "autoAwayPersonIds": [first_entity(x) for x in (thermostat.get("autoAwayPeople") or []) if first_entity(x)],
        "coolMin": cool_limits.get("min", 65),
        "coolMax": cool_limits.get("max", 80),
        "heatMin": heat_limits.get("min", 60),
        "heatMax": heat_limits.get("max", 78),
        "safetyLow": thermostat.get("safetyLow", 55),
        "safetyHigh": thermostat.get("safetyHigh", 85),
        "autoCoolOutdoorTarget": thermostat.get("autoCoolOutdoorTarget", 70),
        "autoHeatOutdoorTarget": thermostat.get("autoHeatOutdoorTarget", 65),
        "heatLocked": bool(thermostat.get("heatLocked")),
        "coolLocked": bool(thermostat.get("coolLocked")),
        "autoChangeoverHours": round(float(thermostat.get("autoChangeoverLockoutMinutes", 120) or 0) / 60.0, 2),
        "manualChangeoverMinutes": thermostat.get("manualChangeoverLockoutMinutes", 10),
        "coolFanRemainOnMinutes": thermostat.get("coolFanRemainOnMinutes", 2),
        "temperatureDifferential": thermostat.get("temperatureDifferential", 0),
        "heatMinimumRuntimeMinutes": thermostat.get("heatMinimumRuntimeMinutes", 2),
        "coolMinimumRuntimeMinutes": thermostat.get("coolMinimumRuntimeMinutes", 2),
        "roomTempControlMode": _settings_source_mode(thermostat.get("roomTempControlMode")),
        "heatControlMode": _settings_source_mode(thermostat.get("heatControlMode", thermostat.get("airControlMode"))),
        "coolControlMode": _settings_source_mode(thermostat.get("coolControlMode", thermostat.get("airControlMode"))),
        "fanControlMode": _settings_source_mode(thermostat.get("fanControlMode")),
        "currentTempEntityId": first_entity(ha.get("currentTempEntity")),
        "externalHeatEntityId": first_entity(thermostat.get("externalHeatEntity") or ha.get("externalHeatControlEntity")),
        "externalCoolEntityId": first_entity(thermostat.get("externalCoolEntity") or ha.get("externalCoolControlEntity")),
        "externalFanEntityId": first_entity(thermostat.get("externalFanEntity") or ha.get("externalFanControlEntity")),
        "outdoorTempEntityId": first_entity(ha.get("outdoorTempEntity") or ha.get("weatherEntity")),
        "syncThermostatIds": [first_entity(x) for x in (ha.get("syncThermostatEntities") or []) if first_entity(x)],
        "trackedPersonIds": [first_entity(x) for x in (thermostat.get("people") or []) if first_entity(x)],
        "doorEntityId": first_entity(pause_entries[0] if pause_entries else ha.get("doorEntity")),
        "doorEntityIds": [first_entity(x) for x in pause_entries if first_entity(x)],
        "doorMaxResumesPerHour": pause.get("maxResumesPerHour", 0),
        "doorPauseDurationMinutes": pause.get("durationMinutes", 5),
        "intimacyHoldEnabled": _boolish(thermostat.get("intimacyHoldEnabled", True)),
        "intimacyHoldTargetTemp": thermostat.get("intimacyHoldTargetTemp", INTIMACY_HOLD_TARGET_F),
        "familyCenterUrl": str(family_center.get("url") or ""),
        "familyCenterApiKeyConfigured": bool(str(family_center.get("apiKey") or "").strip()),
        "familyCenterDisplayScalePercent": _family_center_display_scale_percent(family_center.get("displayScalePercent", 100)),
        "displaySettings": _settings_display_current(config),
        "temperatureSensors": _temperature_sensor_config(),
        "audioSettings": {**_settings_audio_current(config),
                          "selectedMediaPlayerId": str(ha.get("selectedMediaPlayerId") or "")},
        "alarmEntityId": _settings_entity_id(ha.get("alarmEntity")),
        "disarmCode": str(alarm.get("disarmCode") or ""),
        "settingsCode": str(security.get("settingsCode") or ""),
    }


def _config_settings_payload() -> dict:
    groups, _lookup, warnings = _settings_entity_catalog()
    return {
        "ok": True,
        "settings": _config_settings_current(),
        "entities": groups,
        "temperatureTelemetry": _temperature_sensor_configuration_payload(force=False),
        "warnings": warnings,
    }


def _settings_number(payload: dict, key: str, default: float, low: float, high: float, *, integer: bool = True) -> int | float:
    raw = payload.get(key, default)
    try:
        value = float(raw)
    except (TypeError, ValueError):
        raise ValueError(f"{key} must be a number")
    value = max(low, min(high, value))
    return int(round(value)) if integer else round(value, 2)


def _settings_code(payload: dict, key: str, current: str) -> str:
    value = str(payload.get(key, current) or "").strip()
    if value and not re.fullmatch(r"\d{4}", value):
        raise ValueError(f"{key} must be blank or exactly four digits")
    return value


def _settings_selected_ids(payload: dict, key: str, domain: str) -> list[str]:
    values = payload.get(key, [])
    if not isinstance(values, list):
        raise ValueError(f"{key} must be a list")
    result: list[str] = []
    seen: set[str] = set()
    for value in values:
        entity_id = str(value or "").strip()
        if not entity_id:
            continue
        if not entity_id.startswith(domain + "."):
            raise ValueError(f"{key} contains an invalid {domain} entity")
        if entity_id not in seen:
            seen.add(entity_id)
            result.append(entity_id)
    return result


def _settings_entity_for_id(entity_id: str, allowed_domains: set[str], lookup: dict[str, dict]) -> dict | None:
    entity_id = str(entity_id or "").strip()
    if not entity_id:
        return None
    domain = entity_id.split(".", 1)[0] if "." in entity_id else ""
    if domain not in allowed_domains:
        raise ValueError(f"{entity_id} is not an allowed {'/'.join(sorted(allowed_domains))} entity")
    existing = lookup.get(entity_id)
    if existing:
        return _deepcopy_json(existing)
    return {"entityId": entity_id, "name": entity_id, "domain": domain, "state": "unknown", "unitOfMeasurement": ""}


def _settings_prepend_entity(existing: object, selected: dict | None) -> list[dict]:
    clean: list[dict] = []
    seen: set[str] = set()
    for item in ([selected] if selected else []) + (existing if isinstance(existing, list) else []):
        normalized = _settings_entity_from_item(item)
        if not normalized:
            continue
        entity_id = normalized["entityId"]
        if entity_id in seen:
            continue
        seen.add(entity_id)
        clean.append(normalized)
    return clean


def _apply_saved_screen_orientation(orientation: str) -> tuple[bool, str]:
    orientation = "upside_down" if str(orientation or "").strip().lower() == "upside_down" else "upright"
    script = ROOT / "scripts" / "apply-screen-orientation.sh"
    if not script.exists():
        return False, "Screen orientation helper is missing; the saved orientation will apply after restart."
    env = os.environ.copy()
    env.setdefault("SMART_THERMOSTAT_DISPLAY_OUTPUT", "DSI-1")
    try:
        result = subprocess.run(
            [str(script), orientation], cwd=str(ROOT), env=env,
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
            timeout=8, check=False,
        )
    except Exception as exc:
        return False, str(exc)
    detail = (result.stdout or "").strip()
    return result.returncode == 0, detail



def _settings_display_from_payload(raw: object, current: dict) -> dict:
    values = raw if isinstance(raw, dict) else {}

    def boolean(key: str) -> bool:
        return _settings_bool_value(values.get(key), bool(current.get(key)))

    def bounded_int(key: str, low: int, high: int) -> int:
        return int(_settings_number(values, key, current.get(key, low), low, high))

    step = bounded_int("timeoutAdjustmentStepMinutes", 1, 5)
    step = 5 if step == 5 else 1
    start = _settings_time_value(values.get("brightnessTimeStart"), str(current.get("brightnessTimeStart") or "22:00"))
    end = _settings_time_value(values.get("brightnessTimeEnd"), str(current.get("brightnessTimeEnd") or "07:00"))
    rules_raw = values.get("brightnessEntityRules", current.get("brightnessEntityRules") or [])
    if not isinstance(rules_raw, list):
        raise ValueError("brightnessEntityRules must be a list")
    rules: list[dict] = []
    seen_pairs: set[tuple[str, str]] = set()
    previous_sleep = {(str(rule.get("entityId") or ""), str(rule.get("state") or "on")):
                      _settings_bool_value(rule.get("sleepScreen"), False)
                      for rule in current.get("brightnessEntityRules", []) if isinstance(rule, dict)}
    for item in rules_raw:
        if not isinstance(item, dict):
            continue
        entity_id = str(item.get("entityId") or "").strip()
        domain = entity_id.split(".", 1)[0] if "." in entity_id else ""
        if domain not in {"binary_sensor", "input_boolean", "switch"}:
            raise ValueError("Brightness rules must use a binary_sensor, input_boolean, or switch entity")
        state = str(item.get("state") or "on").strip().lower()
        if state not in {"on", "off"}:
            raise ValueError("Brightness rule state must be on or off")
        pair = (entity_id, state)
        if pair in seen_pairs:
            continue
        seen_pairs.add(pair)
        try:
            brightness = max(8, min(100, int(round(float(item.get("brightnessPercent", 40))))))
        except (TypeError, ValueError):
            brightness = 40
        rules.append({
            "entityId": entity_id,
            "name": str(item.get("name") or entity_id)[:160],
            "domain": domain,
            "state": state,
            "brightnessPercent": brightness,
            "sleepScreen": _settings_bool_value(item.get("sleepScreen"), previous_sleep.get(pair, False)),
        })
    return {
        "theme": _normalize_display_theme(values.get("theme", current.get("theme"))),
        "inactivityAutoOffEnabled": boolean("inactivityAutoOffEnabled"),
        "inactivityAutoOffMinutes": bounded_int("inactivityAutoOffMinutes", 1, 720),
        "motionAutoSleepEnabled": boolean("motionAutoSleepEnabled"),
        "motionAutoSleepMinutes": bounded_int("motionAutoSleepMinutes", 1, 720),
        "motionAutoWakeEnabled": boolean("motionAutoWakeEnabled"),
        "timeoutAdjustmentStepMinutes": step,
        "brightnessNormalPercent": bounded_int("brightnessNormalPercent", 8, 100),
        "brightnessTimeEnabled": boolean("brightnessTimeEnabled"),
        "brightnessTimeStart": start,
        "brightnessTimeEnd": end,
        "brightnessTimePercent": bounded_int("brightnessTimePercent", 8, 100),
        "brightnessEntityRules": rules,
    }


def _settings_audio_target(value: object) -> object:
    if value is None or value == "":
        return None
    if isinstance(value, str):
        text = value.strip().lower()
        if text in {"max", "min"}:
            return text
        try:
            number = float(text)
        except ValueError:
            raise ValueError("Audio scene values must be numeric, max, min, or blank")
    else:
        try:
            number = float(value)
        except (TypeError, ValueError):
            raise ValueError("Audio scene values must be numeric, max, min, or blank")
    return int(round(number)) if abs(number - round(number)) < 0.001 else round(number, 2)


def _settings_audio_from_payload(raw: object, current: dict) -> dict:
    values = raw if isinstance(raw, dict) else {}
    enabled_raw = values.get("enabledControls") if isinstance(values.get("enabledControls"), dict) else current.get("enabledControls", {})
    enabled = {key: _settings_bool_value(enabled_raw.get(key), True) for key in _AUDIO_WEB_CONTROLS}

    groups_raw = values.get("groups", current.get("groups") or [])
    if not isinstance(groups_raw, list):
        raise ValueError("Audio groups must be a list")
    groups: list[dict] = []
    seen_ids: set[str] = set()
    for index, item in enumerate(groups_raw):
        if not isinstance(item, dict):
            continue
        name = str(item.get("name") or "").strip()[:80]
        members_raw = item.get("members") if isinstance(item.get("members"), list) else []
        members: list[str] = []
        for member in members_raw:
            entity_id = str(member or "").strip()
            if entity_id and not entity_id.startswith("media_player."):
                raise ValueError("Audio groups may only contain media_player entities")
            if entity_id and entity_id not in members:
                members.append(entity_id)
        if not name and not members:
            continue
        if not name or len(members) < 2:
            raise ValueError("Each audio group needs a name and at least two media players")
        coordinator = str(item.get("coordinatorId") or "").strip()
        if coordinator not in members:
            coordinator = members[0]
        group_id = str(item.get("id") or "").strip() or f"audio-group-{int(time.time() * 1000)}-{index}"
        while group_id in seen_ids:
            group_id += "-2"
        seen_ids.add(group_id)
        groups.append({"id": group_id, "name": name, "members": members, "coordinatorId": coordinator})

    presets_raw = values.get("presets") if isinstance(values.get("presets"), dict) else current.get("presets", {})
    defaults = _settings_audio_default_presets()
    presets: dict[str, dict] = {}
    for key, base in defaults.items():
        item = presets_raw.get(key) if isinstance(presets_raw.get(key), dict) else current.get("presets", {}).get(key, {})
        item = item if isinstance(item, dict) else {}
        volume_raw = item.get("volume", base.get("volume"))
        volume = _settings_audio_target(volume_raw)
        if isinstance(volume, (int, float)):
            volume = max(0, min(100, int(round(float(volume)))))
        elif volume in {"max", "min"}:
            raise ValueError("Audio scene volume must be 0-100 or blank")
        numbers_raw = item.get("numbers") if isinstance(item.get("numbers"), dict) else base.get("numbers", {})
        switches_raw = item.get("switches") if isinstance(item.get("switches"), dict) else base.get("switches", {})
        numbers = {control: _settings_audio_target(numbers_raw.get(control)) for control in _AUDIO_WEB_NUMBER_CONTROLS if control in numbers_raw}
        switches = {control: ("on" if _settings_bool_value(switches_raw.get(control), str(switches_raw.get(control) or "off").lower() == "on") else "off") for control in _AUDIO_WEB_SWITCH_CONTROLS if control in switches_raw}
        presets[key] = {
            "label": str(item.get("label") or base.get("label") or key)[:80],
            "volume": volume,
            "numbers": numbers,
            "switches": switches,
        }
    selected_player = str(values.get("selectedMediaPlayerId", current.get("selectedMediaPlayerId", "")) or "").strip()
    if selected_player and (not selected_player.startswith("media_player.") or len(selected_player) > 255):
        raise ValueError("Audio media player must be a media_player.* entity")
    return {
        "selectedMediaPlayerId": selected_player,
        "enabledControls": enabled,
        "autoNavigate": _settings_bool_value(values.get("autoNavigate"), bool(current.get("autoNavigate"))),
        "groups": groups,
        "presets": presets,
    }


def _ha_connection_settings_payload() -> dict:
    """Credential-free status for the temporary local settings portal."""
    config = _read_panel_config_record().get("config") or {}
    ha = ((config.get("integrations") or {}).get("homeAssistant") or {})
    return {"ok": True, "url": str(ha.get("url") or ""),
            "tokenConfigured": bool(str(ha.get("token") or "").strip()),
            "connected": bool(str(ha.get("url") or "").strip() and str(ha.get("token") or "").strip())}


def _alarm_assignment_payload(payload: dict) -> dict:
    eid = str(payload.get("entityId") or "").strip()
    if not re.fullmatch(r"alarm_control_panel\.[a-z0-9_]+", eid):
        raise ValueError("Select a Home Assistant alarm entity")
    url, token = _ha_credentials_from_panel_config()
    if not url or not token:
        raise ValueError("Home Assistant is not configured")
    selected = _fetch_ha_alarm_state(url, token, eid)
    with _PANEL_CONFIG_LOCK:
        if (url, token) != _ha_credentials_from_panel_config():
            raise ValueError("Home Assistant connection changed; reopen the picker")
        config = _deepcopy_json(_read_panel_config_record().get("config") or {})
        ha = config.setdefault("integrations", {}).setdefault("homeAssistant", {})
        ha["alarmEntity"] = selected
        ha["alarmAvailableEntities"] = _settings_prepend_entity(ha.get("alarmAvailableEntities"), selected)
        record = _write_panel_config_record(config, allow_alarm_selection=True)
    return {"ok": True, "alarmEntity": record["config"]["integrations"]["homeAssistant"]["alarmEntity"],
            "alarmAvailableEntities": record["config"]["integrations"]["homeAssistant"]["alarmAvailableEntities"]}


def _ha_connection_settings_save(payload: dict) -> dict:
    """Verify new HA credentials before saving; do not expose them in responses."""
    if not isinstance(payload, dict):
        raise ValueError("Expected connection settings")
    with _PANEL_CONFIG_LOCK:
        record = _read_panel_config_record()
        cfg = record.get("config") or {}
        previous = ((cfg.get("integrations") or {}).get("homeAssistant") or {})
        existing_url = str(previous.get("url") or "").strip()
        existing_token = str(previous.get("token") or "").strip()
    url = _normalize_ha_url(str(payload.get("url") or existing_url))
    provided_token = str(payload.get("token") or "").strip()
    token = provided_token or existing_token
    if not token:
        raise ValueError("Enter a Home Assistant long-lived access token")
    # Explicitly probe the Home Assistant REST API. Only verified credentials save.
    result = _ha_json_request(url, token, "GET", "/api/", timeout=7)
    if not isinstance(result, dict) or result.get("message") != "API running.":
        raise ValueError("Connected endpoint did not identify itself as Home Assistant")
    if payload.get("testOnly"):
        return {"ok": True, "message": "Home Assistant connection verified. Press Save Connection to keep it."}
    with _PANEL_CONFIG_LOCK:
        latest = _read_panel_config_record()
        candidate = _deepcopy_json(latest.get("config") or {})
        integrations = candidate.setdefault("integrations", {})
        ha = integrations.setdefault("homeAssistant", {})
        ha["url"] = url
        ha["token"] = token
        _write_panel_config_record(candidate)
    return {"ok": True, "message": "Home Assistant connected and saved. Entity selections can now refresh.",
            "connection": _ha_connection_settings_payload()}


def _config_settings_save(payload: dict) -> dict:
    if not _config_web_portal_active(touch=True):
        return {"ok": False, "error": "The temporary config portal is closed."}
    values = payload.get("settings", payload) if isinstance(payload, dict) else {}
    if not isinstance(values, dict):
        raise ValueError("settings must be an object")

    current_thermostat = _read_thermostat_record().get("thermostat") or {}
    current_settings = _config_settings_current()
    old_record = _read_panel_config_record()
    old_config = _deepcopy_json(old_record.get("config") or {})
    config = _deepcopy_json(old_config)
    if not isinstance(config, dict):
        config = {}
    pin_change = None
    if values.get("settingsCodeChanged") is True:
        previous = values.get("previousSettingsCode")
        new_pin = values.get("settingsCode")
        if not settings_pin_sync.pin_valid(previous) or not settings_pin_sync.pin_valid(new_pin):
            raise ValueError("Settings PIN must be exactly four digits.")
        if not secrets.compare_digest(previous, _saved_settings_pin(old_record)):
            raise ValueError("Settings PIN changed on this screen. Reload values before saving.")
        if previous != new_pin:
            pin_change = {"previousPin": previous, "newPin": new_pin}
    groups, lookup, warnings = _settings_entity_catalog()
    del groups

    name = str(values.get("name", current_settings.get("name") or "IHA Thermostat") or "").strip()[:80]
    if not name:
        raise ValueError("Thermostat name cannot be blank")
    fan = str(values.get("fan", current_settings.get("fan") or "auto") or "auto").strip().lower()
    if fan not in {"off", "on", "auto"}:
        raise ValueError("fan must be off, on, or auto")
    orientation = str(values.get("screenOrientation", current_settings.get("screenOrientation") or "upright") or "upright").strip().lower()
    if orientation not in {"upright", "upside_down"}:
        raise ValueError("screenOrientation must be upright or upside_down")

    cool_min = _settings_number(values, "coolMin", current_settings["coolMin"], 50, 90)
    cool_max = _settings_number(values, "coolMax", current_settings["coolMax"], 50, 90)
    heat_min = _settings_number(values, "heatMin", current_settings["heatMin"], 40, 80)
    heat_max = _settings_number(values, "heatMax", current_settings["heatMax"], 40, 85)
    if cool_min > cool_max:
        raise ValueError("Cool Low cannot be higher than Cool High")
    if heat_min > heat_max:
        raise ValueError("Heat Low cannot be higher than Heat High")

    room_mode = _settings_source_mode(values.get("roomTempControlMode", current_settings["roomTempControlMode"]))
    heat_mode = _settings_source_mode(values.get("heatControlMode", current_settings["heatControlMode"]))
    cool_mode = _settings_source_mode(values.get("coolControlMode", current_settings["coolControlMode"]))
    fan_mode = _settings_source_mode(values.get("fanControlMode", current_settings["fanControlMode"]))
    current_temp_entity = _settings_entity_for_id(values.get("currentTempEntityId", ""), {"sensor", "climate"}, lookup)
    external_heat = _settings_entity_for_id(values.get("externalHeatEntityId", ""), {"switch", "input_boolean"}, lookup)
    external_cool = _settings_entity_for_id(values.get("externalCoolEntityId", ""), {"switch", "input_boolean"}, lookup)
    external_fan = _settings_entity_for_id(values.get("externalFanEntityId", ""), {"switch", "input_boolean"}, lookup)

    # The entity picker can still contain the previous selection when the user
    # changes a route back to Internal. Internal means there is no external target,
    # so clear it before saving to both thermostat-state and panel-config.
    if heat_mode != "external":
        external_heat = None
    if cool_mode != "external":
        external_cool = None
    if fan_mode != "external":
        external_fan = None

    if room_mode == "external" and not current_temp_entity:
        raise ValueError("Select a room temperature entity before using External room temperature")
    if heat_mode == "external" and not external_heat:
        raise ValueError("Select an external Heat entity before using External heat control")
    if cool_mode == "external" and not external_cool:
        raise ValueError("Select an external Cool entity before using External cool control")
    if fan_mode == "external" and not external_fan:
        raise ValueError("Select an external Fan entity before using External fan control")

    outdoor = _settings_entity_for_id(values.get("outdoorTempEntityId", ""), {"sensor", "weather"}, lookup)
    door_ids = values.get("doorEntityIds")
    if door_ids is None:
        door_ids = [values.get("doorEntityId", "")]
    if not isinstance(door_ids, list):
        raise ValueError("Door entries must be a list")
    door_entries = []
    for eid in dict.fromkeys(str(v or "").strip() for v in door_ids):
        if eid:
            entry = _settings_entity_for_id(eid, {"binary_sensor", "cover"}, lookup)
            if entry:
                door_entries.append(entry)
    door = door_entries[0] if door_entries else None
    auto_away_ids = _settings_selected_ids(values, "autoAwayPersonIds", "person")
    tracked_ids = _settings_selected_ids(values, "trackedPersonIds", "person")
    sync_ids = _settings_selected_ids(values, "syncThermostatIds", "climate")
    auto_away_people = [_settings_entity_for_id(x, {"person"}, lookup) for x in auto_away_ids]
    tracked_people = [_settings_entity_for_id(x, {"person"}, lookup) for x in tracked_ids]
    sync_peers = [_settings_entity_for_id(x, {"climate"}, lookup) for x in sync_ids]
    display_settings = _settings_display_from_payload(values.get("displaySettings"), current_settings.get("displaySettings") or {})
    temperature_sensors = _normalize_temperature_sensor_config(values.get("temperatureSensors", current_settings.get("temperatureSensors") or {}))
    audio_settings = _settings_audio_from_payload(values.get("audioSettings"), current_settings.get("audioSettings") or {})
    selected_audio_player = str(audio_settings.get("selectedMediaPlayerId") or "").strip()
    if selected_audio_player and not selected_audio_player.startswith("media_player."):
        raise ValueError("Select a valid Home Assistant media player")
    family_center_url = _normalize_family_center_url(values.get("familyCenterUrl", current_settings.get("familyCenterUrl") or ""))
    family_center_api_key = str(values.get("familyCenterApiKey") or "").strip()
    family_center_clear_key = _assistant_bool(values.get("familyCenterClearApiKey"), False)
    family_center_display_scale = _family_center_display_scale_percent(
        values.get("familyCenterDisplayScalePercent", current_settings.get("familyCenterDisplayScalePercent", 100))
    )
    if family_center_api_key:
        family_center_api_key = _normalize_family_center_api_key(family_center_api_key, allow_blank=False)

    integrations = config.setdefault("integrations", {})
    if not isinstance(integrations, dict):
        integrations = {}
        config["integrations"] = integrations
    ha = integrations.setdefault("homeAssistant", {})
    if not isinstance(ha, dict):
        ha = {}
        integrations["homeAssistant"] = ha
    family_center = integrations.get("familyCenter")
    if not isinstance(family_center, dict):
        family_center = {}
        integrations["familyCenter"] = family_center
    family_center["url"] = family_center_url
    family_center["displayScalePercent"] = family_center_display_scale
    if family_center_clear_key:
        family_center["apiKey"] = ""
    elif family_center_api_key:
        family_center["apiKey"] = family_center_api_key
    else:
        family_center["apiKey"] = str(family_center.get("apiKey") or "").strip()[:512]
    alarm = config.setdefault("alarm", {})
    if not isinstance(alarm, dict):
        alarm = {}
        config["alarm"] = alarm
    security = config.setdefault("security", {})
    if not isinstance(security, dict):
        security = {}
        config["security"] = security
    display = config.setdefault("display", {})
    if not isinstance(display, dict):
        display = {}
        config["display"] = display
    hardware = config.setdefault("hardware", {})
    if not isinstance(hardware, dict):
        hardware = {}
        config["hardware"] = hardware
    audio = config.setdefault("audio", {})
    if not isinstance(audio, dict):
        audio = {}
        config["audio"] = audio

    old_orientation = str(display.get("screenOrientation") or "upright")
    display["screenOrientation"] = orientation
    display["xrandrRotation"] = "inverted" if orientation == "upside_down" else "normal"
    display.update(_deepcopy_json(display_settings))
    hardware["temperatureSensors"] = _deepcopy_json(temperature_sensors)
    # This is the same primary player used by the wall-panel Audio page.
    ha["selectedMediaPlayerId"] = selected_audio_player
    if selected_audio_player:
        selected_player = lookup.get(selected_audio_player) or {
            "entityId": selected_audio_player, "name": selected_audio_player,
            "domain": "media_player",
        }
        ha["mediaPlayerEntities"] = _settings_prepend_entity(ha.get("mediaPlayerEntities"), selected_player)
    audio["enabledControls"] = _deepcopy_json(audio_settings.get("enabledControls") or {})
    audio["autoNavigate"] = bool(audio_settings.get("autoNavigate"))
    audio["groups"] = _deepcopy_json(audio_settings.get("groups") or [])
    audio["presets"] = _deepcopy_json(audio_settings.get("presets") or {})
    alarm_selection_changed = bool(values.get("alarmEntityChanged"))
    alarm_code_changed = bool(values.get("alarmCodeChanged"))
    if alarm_selection_changed:
        eid = str(values.get("alarmEntityId") or "").strip()
        if not re.fullmatch(r"alarm_control_panel\.[a-z0-9_]+", eid):
            raise ValueError("Select a Home Assistant alarm entity")
        url, token = _ha_credentials_from_panel_config()
        selected = _fetch_ha_alarm_state(url, token, eid)
        ha["alarmEntity"] = selected
        ha["alarmAvailableEntities"] = _settings_prepend_entity(ha.get("alarmAvailableEntities"), selected)
    if alarm_code_changed:
        alarm["disarmCode"] = _settings_code(values, "disarmCode", str(alarm.get("disarmCode") or ""))
    # The Settings PIN is changed only by the explicit authenticated operation
    # after the rest of this web settings save has succeeded.

    if current_temp_entity:
        ha["currentTempEntity"] = current_temp_entity
        ha["currentTempAvailableEntities"] = _settings_prepend_entity(ha.get("currentTempAvailableEntities"), current_temp_entity)
    elif room_mode == "internal":
        ha["currentTempEntity"] = None
    for selected_key, available_key, entity in (
        ("externalHeatControlEntity", "externalAirControlAvailableEntities", external_heat),
        ("externalCoolControlEntity", "externalAirControlAvailableEntities", external_cool),
        ("externalFanControlEntity", "externalAirControlAvailableEntities", external_fan),
    ):
        ha[selected_key] = entity
        ha[available_key] = _settings_prepend_entity(ha.get(available_key), entity)
    ha["outdoorTempEntity"] = outdoor
    if outdoor and outdoor.get("domain") == "weather":
        ha["weatherEntity"] = outdoor
    elif outdoor is None:
        ha["weatherEntity"] = None
    ha["weatherAvailableEntities"] = _settings_prepend_entity(ha.get("weatherAvailableEntities"), outdoor)
    ha["doorEntity"] = door
    ha["doorAvailableEntities"] = _settings_prepend_entity(ha.get("doorAvailableEntities"), door)
    ha["pauseFunctionAvailableEntities"] = _settings_prepend_entity(ha.get("pauseFunctionAvailableEntities"), door)
    ha["syncThermostatEntities"] = sync_peers
    ha["syncAvailableThermostatEntities"] = sync_peers
    # Lockout device assignment is owned by the native panel; web settings
    # saves must never replace those records or retired internet settings.
    person_available = ha.get("personAvailableEntities")
    for person in auto_away_people + tracked_people:
        person_available = _settings_prepend_entity(person_available, person)
    ha["personAvailableEntities"] = person_available if isinstance(person_available, list) else []

    room_source_name = (current_temp_entity or {}).get("name") or "Onboard HDC2080 Sensors"
    pause_existing = current_thermostat.get("pauseFunction") if isinstance(current_thermostat.get("pauseFunction"), dict) else {}
    thermostat_changes = {
        "name": name,
        "fan": fan,
        "kidMode": _assistant_bool(values.get("kidMode"), current_settings.get("kidMode", False)),
        "awayHeat": _settings_number(values, "awayHeat", current_settings["awayHeat"], 40, 75),
        "awayCool": _settings_number(values, "awayCool", current_settings["awayCool"], 75, 100),
        "intimacyHoldEnabled": _assistant_bool(values.get("intimacyHoldEnabled"), current_settings.get("intimacyHoldEnabled", True)),
        "intimacyHoldTargetTemp": _settings_number(values, "intimacyHoldTargetTemp", current_settings["intimacyHoldTargetTemp"], 40, 100),
        "autoAwayPeople": auto_away_people,
        "people": tracked_people,
        "limits": {
            "cool": {"min": cool_min, "max": cool_max},
            "heat": {"min": heat_min, "max": heat_max},
            "auto": {"min": min(cool_min, heat_min), "max": max(cool_max, heat_max)},
        },
        "safetyLow": _settings_number(values, "safetyLow", current_settings["safetyLow"], 40, 75),
        "safetyHigh": _settings_number(values, "safetyHigh", current_settings["safetyHigh"], 75, 100),
        "autoCoolOutdoorTarget": _settings_number(values, "autoCoolOutdoorTarget", current_settings["autoCoolOutdoorTarget"], 40, 100),
        "autoHeatOutdoorTarget": _settings_number(values, "autoHeatOutdoorTarget", current_settings["autoHeatOutdoorTarget"], 40, 100),
        "heatLocked": _assistant_bool(values.get("heatLocked"), current_settings["heatLocked"]),
        "coolLocked": _assistant_bool(values.get("coolLocked"), current_settings["coolLocked"]),
        "autoChangeoverLockoutMinutes": _settings_number(values, "autoChangeoverHours", current_settings["autoChangeoverHours"], 0, 8, integer=False) * 60,
        "manualChangeoverLockoutMinutes": _settings_number(values, "manualChangeoverMinutes", current_settings["manualChangeoverMinutes"], 0, 60),
        "coolFanRemainOnMinutes": _settings_number(values, "coolFanRemainOnMinutes", current_settings["coolFanRemainOnMinutes"], 0, 15),
        "temperatureDifferential": _settings_number(values, "temperatureDifferential", current_settings["temperatureDifferential"], 0, 5),
        "heatMinimumRuntimeMinutes": _settings_number(values, "heatMinimumRuntimeMinutes", current_settings["heatMinimumRuntimeMinutes"], 1, 30),
        "coolMinimumRuntimeMinutes": _settings_number(values, "coolMinimumRuntimeMinutes", current_settings["coolMinimumRuntimeMinutes"], 1, 30),
        "roomTempControlMode": room_mode,
        "heatControlMode": heat_mode,
        "coolControlMode": cool_mode,
        "fanControlMode": fan_mode,
        "airControlMode": "external" if heat_mode == "external" and cool_mode == "external" else "internal",
        "currentTempSource": "home-assistant" if room_mode == "external" else "onboard",
        "currentTempSourceName": room_source_name,
        "runtimeTempSource": "home-assistant" if room_mode == "external" else "onboard",
        "runtimeTempSourceName": room_source_name,
        "externalHeatEntity": external_heat,
        "externalCoolEntity": external_cool,
        "externalFanEntity": external_fan,
        "outdoorTempSource": "home-assistant" if outdoor else "",
        "outdoorTempSourceName": (outdoor or {}).get("name") or "",
        "pauseFunction": {
            "durationMinutes": _settings_number(values, "doorPauseDurationMinutes", current_settings["doorPauseDurationMinutes"], 1, 60),
            "entries": door_entries,
            "maxResumesPerHour": _settings_number(values, "doorMaxResumesPerHour", current_settings.get("doorMaxResumesPerHour", 0), 0, 100),
            "active": False,
            "pausedAt": 0,
            "previousTargetTemp": None,
            "previousLastComfortTarget": None,
            "activeEntityIds": [],
            "snoozeUntil": 0,
        },
    }

    # Validate and commit only after every field has been normalized. If the
    # thermostat write unexpectedly fails, restore the prior config record.
    saved_config = _write_panel_config_record(config, allow_external_air_source_change=True, allow_alarm_selection=alarm_selection_changed, allow_alarm_code=alarm_code_changed)
    try:
        thermostat_result = _handle_thermostat_update(thermostat_changes)
    except Exception:
        _write_panel_config_record(old_config, allow_external_air_source_change=True, allow_alarm_selection=alarm_selection_changed, allow_alarm_code=alarm_code_changed)
        raise

    if pin_change is not None:
        try:
            pin_result = _change_settings_pin(pin_change)
            warnings.append(settings_pin_sync.summary(pin_result))
            saved_config = _read_panel_config_record()
        except (ValueError, RuntimeError, OSError):
            warnings.append("Other settings saved, but the Settings PIN change could not be confirmed. Reload values before retrying.")

    _LOCAL_TEMP_SENSOR_CONFIG_CACHE["mtimeNs"] = None
    _LOCAL_TEMP_SENSOR_CONFIG_CACHE["config"] = None
    _reset_local_temperature_runtime_state()

    if orientation != old_orientation:
        ok, detail = _apply_saved_screen_orientation(orientation)
        if not ok:
            warnings.append(detail or "Screen orientation was saved and will apply after restart.")

    return {
        "ok": True,
        "message": "Thermostat settings saved. Close Web UI when finished so the panel reloads every config-backed selection.",
        "version": saved_config.get("version"),
        "updatedAt": saved_config.get("updatedAt"),
        "settings": _config_settings_current(),
        "thermostat": thermostat_result.get("thermostat") if isinstance(thermostat_result, dict) else thermostat_result,
        "warnings": warnings,
    }



def _web_room_settings_payload() -> dict:
    """Expose only Room manager fields through an active Web UI session."""
    record = _read_panel_config_record()
    config = record.get("config") if isinstance(record.get("config"), dict) else {}
    section = config.get("roomControl") if isinstance(config.get("roomControl"), dict) else {}
    rooms = section.get("rooms") if isinstance(section.get("rooms"), dict) else {}
    safe_rooms = _deepcopy_json(rooms)
    for room in safe_rooms.values():
        if not isinstance(room, dict):
            continue
        for control in room.get("controls") or []:
            if isinstance(control, dict):
                control["hasAccessCode"] = bool(control.get("accessCode"))
                control.pop("accessCode", None)
    return {"ok": True, "version": record.get("version"), "selectedRoom": section.get("room"),
            "rooms": safe_rooms}


def _web_room_settings_update(payload: dict) -> dict:
    """Apply one Room-manager edit to the latest config, preserving unrelated fields."""
    if not isinstance(payload, dict):
        raise ValueError("Invalid Room settings request")
    operation = str(payload.get("action") or "").strip()
    record = _read_panel_config_record()
    if str(payload.get("version")) != str(record.get("version")):
        raise ValueError("Room settings changed on another device. Reload before saving.")
    config = _deepcopy_json(record.get("config") or {})
    section = config.setdefault("roomControl", {})
    rooms = section.setdefault("rooms", {})
    if not isinstance(rooms, dict):
        raise ValueError("Invalid saved Room settings")
    key = str(payload.get("room") or "").strip()
    if operation == "add":
        label = str(payload.get("label") or "").strip()[:60]
        if not label or len(rooms) >= 50:
            raise ValueError("Enter a room name (maximum 50 rooms)")
        key = re.sub(r"[^a-z0-9]+", "-", label.lower()).strip("-") or "room"
        base = key
        counter = 2
        while key in rooms:
            key = f"{base}-{counter}"
            counter += 1
        rooms[key] = {"label": label, "controls": []}
        section["room"] = key
    elif operation == "delete":
        if key not in rooms or len(rooms) <= 1:
            raise ValueError("At least one Room must remain")
        rooms.pop(key)
        section["room"] = next(iter(rooms))
    elif operation == "select":
        if key not in rooms:
            raise ValueError("Room not found")
        section["room"] = key
    elif operation == "count":
        if key not in rooms:
            raise ValueError("Room not found")
        count = int(payload.get("count"))
        if count < 0 or count > 12:
            raise ValueError("Room supports 0–12 controls")
        controls = rooms[key].setdefault("controls", [])
        if not isinstance(controls, list):
            raise ValueError("Invalid control list")
        if count < len(controls):
            del controls[count:]
        while len(controls) < count:
            index = len(controls) + 1
            controls.append({"id": f"{key}-control-{index}", "name": f"Control {index}", "domain": "switch", "on": False})
    elif operation == "code":
        if key not in rooms:
            raise ValueError("Room not found")
        controls = rooms[key].get("controls") or []
        index = int(payload.get("index", -1))
        if not 0 <= index < len(controls) or not isinstance(controls[index], dict):
            raise ValueError("Room control not found")
        control = controls[index]
        code_value = payload.get("code")
        code = str(control.get("accessCode") or "") if code_value is None else str(code_value)
        if code and (len(code) != 4 or not code.isdigit()):
            raise ValueError("Code must be exactly four digits")
        states = payload.get("states")
        if states is None:
            states = control.get("codeRequiredStates") or {}
        if not isinstance(states, dict) or any(k not in ("on", "off", "open", "close", "lock", "unlock", "press", "run", "play_pause", "start", "return_to_base", "stop") for k in states):
            raise ValueError("Invalid protected states")
        control["accessCode"] = code
        control["codeRequiredStates"] = {k: bool(v) for k, v in states.items()} if code else {}
        control["codePolicyRevision"] = max(int(control.get("codePolicyRevision") or 0) + 1, int(time.time() * 1000))
    else:
        raise ValueError("Unsupported Room settings action")
    _write_panel_config_record(config)
    return _web_room_settings_payload()

def _legacy_config_transfer_html(server_port: int | str | None = None) -> str:
    portal_token = html.escape(_CONFIG_WEB_PORTAL_TOKEN, quote=True)
    info = _system_info_payload(server_port)
    config_record = _panel_config_payload()
    config = config_record.get("config") or {}
    portal_theme_media = "not all" if _settings_display_current(config)["theme"] == "original" else "all"
    name = html.escape(str(info.get("thermostatName") or info.get("name") or "Smart Thermostat"))
    version = html.escape(str(info.get("version") or "--"))
    address = html.escape(str(info.get("address") or "--"))
    uptime = html.escape(str(info.get("uptime") or "--"))
    thermal = html.escape(str(info.get("thermal") or "--"))
    host = html.escape(str(info.get("host") or "--"))
    updated = html.escape(str(config_record.get("updatedAt") or "--"))
    cfg_version = html.escape(str(config_record.get("version") or "--"))
    assistant = _assistant_config_payload()
    assistant_agent = html.escape(str(assistant.get("agentId") or ""), quote=True)
    assistant_tts = html.escape(str(assistant.get("ttsEntityId") or ""), quote=True)
    assistant_local_tts_voice = html.escape(
        str(assistant.get("localTtsVoice") or ""), quote=True
    )
    assistant_ha_cloud_tts_voice = html.escape(
        str(assistant.get("haCloudTtsVoice") or "JennyNeural"), quote=True
    )
    assistant_tts_mode = str(assistant.get("ttsMode") or "home_assistant")
    assistant_tts_mode_ha = "selected" if assistant_tts_mode == "home_assistant" else ""
    assistant_tts_mode_openai = "selected" if assistant_tts_mode == "openai_direct" else ""
    assistant_tts_voice = str(assistant.get("ttsVoice") or "onyx").strip().lower() or "onyx"
    assistant_voice_options = "".join(
        f'<option value="{html.escape(voice, quote=True)}" {"selected" if voice == assistant_tts_voice else ""}>{html.escape(voice.title())}</option>'
        for voice in OPENAI_TTS_VOICES
    )
    assistant_openai_model = html.escape(str(assistant.get("openAiModel") or "gpt-4o-mini-tts"), quote=True)
    assistant_openai_instructions = html.escape(str(assistant.get("openAiInstructions") or JARVIS_TTS_INSTRUCTIONS))
    assistant_openai_speed = html.escape(str(assistant.get("openAiSpeed") or 1.08), quote=True)
    assistant_openai_key_status = "An OpenAI API key is saved on this thermostat." if assistant.get("openAiApiKeyConfigured") else "No OpenAI API key is saved yet."
    assistant_media = html.escape(str(assistant.get("mediaPlayerId") or ""), quote=True)
    assistant_effective_media = html.escape(str(assistant.get("effectiveMediaPlayerId") or "not selected"), quote=True)
    assistant_language = html.escape(str(assistant.get("language") or "en-US"), quote=True)
    assistant_hold = html.escape(str(assistant.get("responseHoldSeconds") or 2.0), quote=True)
    assistant_volume = int(assistant.get("announcementVolumePercent") or 45)
    assistant_enabled = "checked" if assistant.get("enabled") else ""
    assistant_speak = "checked" if assistant.get("speak") else ""
    assistant_fun = "checked" if assistant.get("funMode") else ""
    assistant_playful = "checked" if assistant.get("playfulReplies") else ""
    assistant_continue = "checked" if assistant.get("continueConversation") else ""
    assistant_show_text = "checked" if assistant.get("showResponseText") else ""
    return f"""<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <title>{name} Configuration</title>
  <style>
    :root {{ color-scheme:dark; font-family:Arial,Helvetica,sans-serif; }}
    * {{ box-sizing:border-box; }}
    body {{ margin:0; min-height:100vh; color:#f7fbff; background:radial-gradient(circle at 15% 0%,rgba(70,232,255,.24),transparent 28%),linear-gradient(135deg,#071222,#101d35 52%,#050913); }}
    .wrap {{ width:min(1480px,calc(100% - 20px)); margin:0 auto; padding:18px 0 30px; }}
    .hero {{ display:flex; justify-content:space-between; gap:18px; align-items:flex-start; margin-bottom:16px; }}
    .eyebrow {{ color:#46e8ff; font-size:12px; font-weight:900; letter-spacing:4px; text-transform:uppercase; }}
    h1 {{ margin:7px 0 8px; font-size:clamp(32px,5vw,58px); line-height:.95; }}
    h2 {{ margin:6px 0 8px; font-size:28px; }}
    h3 {{ margin:0 0 14px; font-size:19px; }}
    .muted {{ color:#a8b6cf; line-height:1.45; }}
    .pill {{ border:1px solid rgba(255,255,255,.16); border-radius:999px; padding:10px 14px; color:#dce8ff; background:rgba(255,255,255,.07); white-space:nowrap; }}
    .summary-grid {{ display:grid; grid-template-columns:repeat(6,minmax(0,1fr)); gap:10px; margin:16px 0; }}
    .card {{ border:1px solid rgba(255,255,255,.13); border-radius:22px; padding:18px; background:rgba(255,255,255,.075); box-shadow:0 18px 55px rgba(0,0,0,.25); backdrop-filter:blur(14px); }}
    .label {{ color:#8fa1be; font-size:11px; font-weight:900; letter-spacing:2px; text-transform:uppercase; margin-bottom:7px; }}
    .value {{ font-size:17px; font-weight:900; overflow-wrap:anywhere; }}
    .tabs {{ display:flex; gap:8px; flex-wrap:wrap; margin:18px 0; padding:6px; border:1px solid rgba(255,255,255,.12); background:rgba(0,0,0,.18); border-radius:18px; }}
    .tab-button {{ min-height:46px; border-radius:13px; padding:0 20px; background:transparent; border:1px solid transparent; box-shadow:none; color:#b9c8de; }}
    .tab-button.active {{ color:white; background:linear-gradient(135deg,#14b8ff,#7c3aed); box-shadow:0 10px 28px rgba(20,184,255,.20); }}
    .tab-panel {{ display:none; }} .tab-panel.active {{ display:block; }}
    [hidden] {{ display:none !important; }}
    .settings-menu {{ display:grid;grid-template-columns:repeat(auto-fit,minmax(245px,1fr));gap:12px;margin:16px 0; }}
    .settings-menu button {{ justify-content:space-between;min-height:68px;text-align:left;background:linear-gradient(145deg,rgba(44,65,91,.82),rgba(27,40,62,.92));border:1px solid rgba(125,169,209,.22);box-shadow:none;padding:14px 18px;font-size:14px;font-weight:850;line-height:1.35;white-space:normal;overflow-wrap:normal;transition:background .15s,border-color .15s,transform .15s; }}
    .settings-menu button:hover,.settings-menu button:focus-visible {{ border-color:#46e8ff;background:rgba(70,232,255,.13);transform:translateY(-1px); }}
    .portal-controls {{ display:flex;align-items:center;justify-content:flex-end;margin:0 0 12px;gap:10px;flex-wrap:wrap; }}
    .portal-close {{ min-height:43px;padding:0 17px;border-radius:12px;background:rgba(239,68,68,.12);border:1px solid rgba(251,113,133,.48);color:#ffe2e4;box-shadow:none;font-size:13px; }}
    .portal-close:hover {{ background:rgba(239,68,68,.24); }}
    .multi-checklist {{ display:grid;grid-template-columns:repeat(auto-fit,minmax(210px,1fr));gap:8px;max-height:295px;overflow:auto;padding:8px;border:1px solid rgba(255,255,255,.12);background:rgba(5,13,27,.55);border-radius:14px; }}
    .multi-checklist .multi-choice {{ display:flex;align-items:center;gap:10px;min-height:43px;padding:9px 11px;color:#ebf3ff;border:1px solid rgba(255,255,255,.09);background:rgba(255,255,255,.04);border-radius:11px;cursor:pointer;font-size:13px;font-weight:650;line-height:1.35;overflow-wrap:anywhere; }}
    .multi-choice:has(input:checked) {{ border-color:rgba(70,232,255,.42);background:rgba(70,232,255,.10); }}
    .multi-choice input {{ width:18px;height:18px;accent-color:#46e8ff;flex:none; }}
    .multi-checklist .multi-empty {{ color:#9fb2cc;padding:12px; }}
    select[multiple].checklist-source {{ display:none !important; }}
    .settings-back {{ margin-bottom:14px; }}
    .settings-detail[hidden],.settings-menu[hidden] {{ display:none !important; }}
    #tab-thermostat .settings-section {{ display:none; }}
    #tab-thermostat .settings-section.settings-visible {{ display:block;grid-column:1/-1; }}
    #tab-audio .settings-section {{ display:none; }}
    #tab-audio .settings-section.settings-visible {{ display:block; }}
    .room-card {{ display:flex;justify-content:space-between;align-items:center;gap:12px;padding:14px;margin:8px 0;border-radius:14px;border:1px solid rgba(255,255,255,.12);background:rgba(255,255,255,.05); }}
    .room-card button {{ min-height:40px; }}

    .actions {{ display:grid; grid-template-columns:1fr 1fr; gap:16px; }}
    .action-card {{ min-height:230px; display:flex; flex-direction:column; gap:12px; }}
    button,.button {{ border:0; border-radius:16px; min-height:52px; padding:0 20px; display:inline-flex; align-items:center; justify-content:center; text-decoration:none; font-weight:1000; font-size:15px; color:white; cursor:pointer; background:linear-gradient(135deg,#14b8ff,#7c3aed); box-shadow:0 12px 36px rgba(20,184,255,.22); }}
    button.secondary {{ background:rgba(255,255,255,.10); box-shadow:none; border:1px solid rgba(255,255,255,.15); }}
    button:disabled {{ opacity:.55; cursor:wait; }}
    input[type=file] {{ width:100%; padding:14px; border-radius:15px; color:#dce8ff; border:1px dashed rgba(255,255,255,.28); background:rgba(0,0,0,.18); }}
    input[type=text],input[type=number],input[type=password],select,textarea {{ width:100%; min-height:46px; border-radius:13px; border:1px solid rgba(255,255,255,.16); background:#0a1425; color:#f7fbff; padding:0 12px; font-size:14px; }}
    textarea {{ min-height:142px; padding:12px; resize:vertical; font-family:inherit; line-height:1.45; }}
    select[multiple] {{ min-height:170px; padding:8px; }}
    input:focus,select:focus,textarea:focus {{ outline:2px solid rgba(70,232,255,.45); border-color:#46e8ff; }}
    .form-grid {{ display:grid; grid-template-columns:repeat(2,minmax(0,1fr)); gap:13px; }}
    .field label {{ display:block; color:#b8c6da; font-size:12px; font-weight:900; letter-spacing:.5px; margin:0 0 7px; }}
    .hint {{ display:block; margin-top:7px; color:#8294ae; font-size:12px; line-height:1.35; }}
    .section-grid {{ display:grid; grid-template-columns:repeat(2,minmax(0,1fr)); gap:14px; margin-top:14px; }}
    .settings-section {{ border:1px solid rgba(255,255,255,.11); border-radius:18px; padding:16px; background:rgba(0,0,0,.16); }}
    #tab-thermostat .settings-section > h3 {{ display:flex; align-items:center; justify-content:space-between; gap:12px; cursor:pointer; margin:-4px 0 12px; min-height:34px; }}
    #tab-thermostat .settings-section > h3::after {{ content:"⌄"; color:#46e8ff; font-size:24px; line-height:1; }}
    #tab-thermostat .settings-section.collapsed > h3 {{ margin-bottom:-4px; }}
    #tab-thermostat .settings-section.collapsed > h3::after {{ content:"›"; }}
    #tab-thermostat .settings-section.collapsed > :not(h3) {{ display:none !important; }}
    #tab-thermostat .settings-section:focus-within {{ border-color:rgba(70,232,255,.42); }}
    .full {{ grid-column:1/-1; }}
    .checks {{ display:grid; grid-template-columns:repeat(3,minmax(0,1fr)); gap:10px; margin:14px 0; }}
    .check {{ display:flex; gap:9px; align-items:center; min-height:44px; padding:10px 12px; border-radius:13px; border:1px solid rgba(255,255,255,.12); background:rgba(0,0,0,.18); color:#dce8ff; font-weight:800; }}
    .check input {{ width:18px; height:18px; accent-color:#46e8ff; }}
    .slider-row {{ display:grid; grid-template-columns:1fr 76px; gap:12px; align-items:center; }}
    input[type=range] {{ width:100%; accent-color:#46e8ff; }}
    .test-row {{ display:grid; grid-template-columns:1fr auto; gap:10px; margin-top:14px; }}
    .button-row {{ display:flex; gap:10px; flex-wrap:wrap; margin-top:14px; }}
    code {{ color:#8ff4ff; }}
    .status {{ min-height:48px; padding:12px 14px; border-radius:15px; color:#e9f4ff; background:rgba(0,0,0,.20); border:1px solid rgba(255,255,255,.10); white-space:pre-wrap; margin-top:12px; }}
    .ok {{ color:#76ffc4; }} .bad {{ color:#ff8a8a; }}
    .voice-provider {{ margin:14px 0; }}
    .voice-provider h3 {{ margin-bottom:7px; }}
    .voice-provider[hidden] {{ display:none; }}
    .voice-note {{ margin:0 0 13px; padding:11px 13px; border-radius:13px; border:1px solid rgba(70,232,255,.24); background:rgba(70,232,255,.07); color:#cfefff; line-height:1.45; }}
    .knowledge-list {{ display:grid; gap:9px; margin-top:12px; }}
    .knowledge-item {{ display:grid; grid-template-columns:minmax(0,1fr) auto; gap:12px; align-items:center; padding:12px 13px; border-radius:14px; border:1px solid rgba(255,255,255,.11); background:rgba(0,0,0,.20); }}
    .knowledge-title {{ font-weight:900; color:#f4fbff; }}
    .knowledge-source {{ margin-top:4px; color:#91a6c3; font-size:12px; overflow-wrap:anywhere; }}
    .knowledge-value {{ color:#7fffd4; font-weight:900; margin-top:4px; }}
    .knowledge-item button {{ min-height:38px; padding:0 13px; border-radius:11px; background:rgba(255,84,110,.17); border:1px solid rgba(255,84,110,.35); box-shadow:none; }}
    .entity-search {{ margin-bottom:8px; }}
    .entity-choice-list {{ max-height:220px; overflow:auto; display:grid; gap:6px; padding:4px; border-radius:12px; background:rgba(0,0,0,.16); border:1px solid rgba(255,255,255,.08); }}
    .entity-choice {{ display:flex; align-items:flex-start; gap:8px; padding:8px 9px; border-radius:10px; background:rgba(255,255,255,.035); border:1px solid rgba(255,255,255,.08); cursor:pointer; }}
    .entity-choice input {{ width:17px; height:17px; margin-top:1px; accent-color:#46e8ff; }}
    .entity-choice strong {{ display:block; color:#eef8ff; font-size:13px; }}
    .entity-choice span {{ display:block; color:#8294ae; font-size:11px; overflow-wrap:anywhere; margin-top:2px; }}
    .subsection-title {{ color:#46e8ff; font-size:12px; font-weight:1000; letter-spacing:1.2px; text-transform:uppercase; margin:12px 0 8px; }}
    .sensor-live-grid {{ display:grid; grid-template-columns:repeat(2,minmax(0,1fr)); gap:8px; margin-top:8px; }}
    .sensor-live {{ padding:9px; border-radius:11px; border:1px solid rgba(70,232,255,.17); background:rgba(0,0,0,.18); color:#dce8ff; font-size:12px; line-height:1.45; }}
    .rule-list {{ display:grid; gap:7px; margin-top:8px; }}
    .rule-row {{ display:grid; grid-template-columns:minmax(180px,2fr) 100px minmax(140px,1fr) auto; gap:7px; align-items:end; padding:8px; border-radius:11px; border:1px solid rgba(255,255,255,.09); background:rgba(0,0,0,.16); }}
    .rule-row button {{ min-height:42px; padding:0 12px; background:rgba(255,84,110,.16); border:1px solid rgba(255,84,110,.32); box-shadow:none; }}
    .audio-grid {{ display:grid; grid-template-columns:repeat(2,minmax(0,1fr)); gap:12px; }}
    .audio-wide {{ grid-column:1/-1; }}
    .scene-grid {{ display:grid; grid-template-columns:repeat(2,minmax(0,1fr)); gap:10px; }}
    .scene-card {{ border:1px solid rgba(255,255,255,.10); background:rgba(0,0,0,.18); border-radius:15px; padding:12px; }}
    .scene-card h4 {{ margin:0 0 10px; font-size:16px; color:#f7fbff; }}
    .group-list {{ display:grid; gap:9px; margin-top:10px; }}
    .group-row {{ border:1px solid rgba(255,255,255,.10); background:rgba(0,0,0,.17); border-radius:14px; padding:10px; }}
    .group-actions {{ display:flex; justify-content:flex-end; margin-top:8px; }}
    .group-actions button {{ min-height:38px; padding:0 13px; background:rgba(255,84,110,.16); border:1px solid rgba(255,84,110,.32); box-shadow:none; }}

    /* Thermostat settings are intentionally denser than the backup and voice
       tabs. Natural-height cards prevent a short section from being stretched
       to match the tallest card in the same grid row. */
    #tab-thermostat > .card {{ padding:13px 14px; border-radius:16px; }}
    #tab-thermostat .eyebrow {{ font-size:10px; letter-spacing:3px; }}
    #tab-thermostat h2 {{ margin:3px 0 5px; font-size:23px; }}
    #tab-thermostat h3 {{ margin:0 0 8px; font-size:16px; line-height:1.1; }}
    #tab-thermostat .section-grid {{ grid-template-columns:repeat(2,minmax(0,1fr)); gap:9px; margin-top:9px; align-items:start; grid-auto-flow:dense; }}
    #tab-thermostat .settings-section {{ align-self:start; border-radius:13px; padding:10px 11px; }}
    #tab-thermostat .settings-section.full {{ grid-column:1/-1; }}
    #tab-thermostat .form-grid {{ gap:8px 9px; }}
    #tab-thermostat .field label {{ margin-bottom:4px; font-size:11px; letter-spacing:.2px; }}
    #tab-thermostat input[type=text],
    #tab-thermostat input[type=number],
    #tab-thermostat input[type=password],
    #tab-thermostat select {{ min-height:37px; height:37px; border-radius:10px; padding:0 10px; font-size:13px; }}
    #tab-thermostat select[multiple] {{ min-height:96px; height:96px; padding:5px 7px; }}
    #tab-thermostat .hint {{ margin-top:4px; font-size:11px; line-height:1.25; }}
    #tab-thermostat .muted {{ margin:0 0 7px; font-size:12px; line-height:1.3; }}
    #tab-thermostat .checks {{ grid-template-columns:repeat(2,minmax(0,1fr)); gap:6px; margin:8px 0 0; }}
    #tab-thermostat .check {{ min-height:36px; padding:6px 8px; border-radius:10px; gap:7px; font-size:13px; }}
    #tab-thermostat .check input {{ width:16px; height:16px; }}
    #tab-thermostat .button-row {{ margin-top:10px; gap:8px; }}
    #tab-thermostat .button-row button {{ min-height:42px; border-radius:12px; padding:0 16px; font-size:14px; }}
    #tab-thermostat .status {{ min-height:40px; margin-top:8px; padding:9px 11px; border-radius:11px; font-size:12px; }}

    @media(max-width:1200px) {{ #tab-thermostat .section-grid {{ grid-template-columns:repeat(2,minmax(0,1fr)); }} }}
    @media(max-width:900px) {{ .summary-grid {{ grid-template-columns:repeat(3,1fr); }} .section-grid {{ grid-template-columns:1fr; }} .full {{ grid-column:auto; }} #tab-thermostat .settings-section.full {{ grid-column:1/-1; }} }}
    @media(max-width:720px) {{ .hero,.actions {{ display:grid; grid-template-columns:1fr; }} .form-grid {{ grid-template-columns:1fr; }} .checks {{ grid-template-columns:1fr 1fr; }} .pill {{ white-space:normal; }} #tab-thermostat .section-grid {{ grid-template-columns:1fr; }} #tab-thermostat .settings-section.full {{ grid-column:auto; }} #tab-thermostat .form-grid {{ grid-template-columns:repeat(2,minmax(0,1fr)); }} .audio-grid,.scene-grid {{ grid-template-columns:1fr; }} .audio-wide {{ grid-column:auto; }} .rule-row {{ grid-template-columns:1fr 1fr; }} }}
    @media(max-width:480px) {{ .summary-grid {{ grid-template-columns:1fr 1fr; }} .checks {{ grid-template-columns:1fr; }} .test-row {{ grid-template-columns:1fr; }} #tab-thermostat .form-grid {{ grid-template-columns:1fr; }} }}

  </style>
  <style id="glass-portal-theme" media="{portal_theme_media}">
    /* 17.15: coordinated glass appearance, with the existing responsive layout
       and all control/safety selectors left intact. No external assets. */
    :root {{ --glass-accent:#a9ebd9; --glass-rim:rgba(211,239,234,.25); }}
    body {{ background:radial-gradient(ellipse at 7% 0%,#4c5045 0%,transparent 52%),radial-gradient(ellipse at 58% 22%,#365d5d 0%,transparent 61%),#101b20; background-attachment:fixed; }}
    .eyebrow,.subsection-title {{ color:var(--glass-accent); letter-spacing:2px; }}
    h1,h2,h3 {{ letter-spacing:-.025em; }}
    .card {{ background:linear-gradient(145deg,rgba(192,221,215,.15),rgba(21,38,43,.75)); border-color:var(--glass-rim); box-shadow:inset 0 1px 0 rgba(255,255,255,.16),0 16px 36px rgba(4,15,18,.24); backdrop-filter:none; }}
    .label,.hint,.muted {{ color:#c5d4d6; }}
    .pill {{ background:linear-gradient(145deg,rgba(188,225,217,.14),rgba(23,45,50,.55)); border-color:var(--glass-rim); }}
    .tabs {{ gap:6px; padding:6px; border-radius:27px; background:linear-gradient(145deg,rgba(176,210,206,.17),rgba(12,28,33,.86)); border-color:var(--glass-rim); box-shadow:inset 0 1px 1px rgba(255,255,255,.14); }}
    .tab-button {{ border-radius:21px; color:#e1eeed; }}
    .tab-button.active {{ color:#132e2d; border-color:#c3f8e6; background:linear-gradient(180deg,#b4f4e1,#78bdb0); box-shadow:0 3px 15px rgba(144,240,214,.3); }}
    button,.button {{ background:linear-gradient(180deg,#b5f4e1,#75bcae); color:#102e2e; border:1px solid rgba(229,255,246,.75); box-shadow:0 7px 18px rgba(11,29,32,.25),inset 0 1px 0 rgba(255,255,255,.26); }}
    button.secondary {{ color:#e7f1ef; background:linear-gradient(145deg,rgba(183,215,212,.18),rgba(25,44,49,.72)); border-color:var(--glass-rim); }}
    .settings-menu button {{ color:#e8f3f1; background:linear-gradient(145deg,rgba(132,177,174,.20),rgba(24,46,51,.85)); border-color:var(--glass-rim); }}
    .settings-menu button:hover,.settings-menu button:focus-visible {{ border-color:var(--glass-accent); background:rgba(169,235,217,.16); }}
    .portal-close {{ background:rgba(239,68,68,.12); color:#ffe2e4; border-color:rgba(251,113,133,.48); }}
    .settings-section,.check,.status,.scene-card,.group-row,.knowledge-item,.multi-checklist,.entity-choice-list {{ background:rgba(10,24,29,.43); border-color:rgba(211,239,234,.18); }}
    input[type=text],input[type=number],input[type=password],select,textarea {{ background:#182e33; border-color:rgba(211,239,234,.29); color:#f5ffff; }}
    select option {{ background:#182e33; color:#f5ffff; }}
    input:focus,select:focus,textarea:focus {{ outline-color:rgba(169,235,217,.62); border-color:var(--glass-accent); }}
    button:focus-visible,.button:focus-visible {{ outline:2px solid #a9ebd9; outline-offset:3px; }}
    input[type=range],.check input,.multi-choice input,.entity-choice input {{ accent-color:var(--glass-accent); }}
    .knowledge-item button,.rule-row button,.group-actions button {{ color:#ffe2e4; }}
    .tab-button:not(.active) {{ background:transparent; border-color:transparent; box-shadow:none; }}
  </style>
</head>
<body>
<main class="wrap">
  <section class="hero">
    <div><div class="eyebrow">Smart Thermostat Web UI</div><h1>{name}</h1><div class="muted">Legacy configuration forms. Home Assistant actions are paused. Shut Down Web UI to resume normal operation. Local thermostat control remains active.</div></div>
    <div class="pill">{address}</div>
  </section>
  <div class="portal-controls"><a class="button" href="/">Return to Live Screen</a><button id="shutdown-web-ui" class="portal-close" type="button">Shut Down Web UI</button></div>
  <section class="summary-grid">
    <div class="card"><div class="label">Version</div><div class="value">{version}</div></div>
    <div class="card"><div class="label">Host</div><div class="value">{host}</div></div>
    <div class="card"><div class="label">Thermal</div><div class="value">{thermal}</div></div>
    <div class="card"><div class="label">Uptime</div><div class="value">{uptime}</div></div>
    <div class="card"><div class="label">Config Version</div><div class="value">{cfg_version}</div></div>
    <div class="card"><div class="label">Updated</div><div class="value">{updated}</div></div>
  </section>
  <nav class="tabs" aria-label="Configuration tabs">
    <button class="tab-button active" data-tab="backup" type="button">Backup &amp; Restore</button>
    <button class="tab-button" data-tab="home-assistant" type="button">Home Assistant</button>
    <button class="tab-button" data-tab="thermostat" type="button">Thermostat</button>
    <button class="tab-button" data-tab="audio" type="button">Audio</button>
    <button class="tab-button" data-tab="room" type="button">Room</button>
    <button class="tab-button" data-tab="jarvis" type="button">JARVIS Voice</button>
  </nav>

  <section id="tab-backup" class="tab-panel active">
    <div class="actions">
      <div class="card action-card"><div class="label">Download</div><div class="value">Save this panel's full config</div><p class="muted">The backup remains compatible with the existing restore process.</p><a class="button" href="/api/system/config-export">Download Config</a></div>
      <div class="card action-card"><div class="label">Upload</div><div class="value">Restore from a config file</div><input id="file" type="file" accept="application/json,.json" /><button id="upload" type="button">Upload Config</button><div id="status" class="status muted">Choose a Smart Thermostat config backup, then press Upload Config.</div></div>
    </div>
  </section>

  <section id="tab-home-assistant" class="tab-panel">
    <div class="card">
      <div class="eyebrow">Integration</div><h2>Connect Home Assistant</h2>
      <p class="muted">Connect this thermostat to your existing Home Assistant server. This is separate from adding the thermostat as a device inside Home Assistant. Once saved, the thermostat can discover available entities.</p>
      <div class="form-grid">
        <div class="field full"><label for="ha-connection-url">Home Assistant address</label><input id="ha-connection-url" type="text" inputmode="url" autocomplete="off" placeholder="http://homeassistant.local:8123"><span class="hint">Use an address reachable from this thermostat, such as http://192.168.1.135:8123.</span></div>
        <div class="field full"><label for="ha-connection-token">Long-lived access token</label><input id="ha-connection-token" type="password" autocomplete="new-password" placeholder="Paste token to connect or replace saved token"><span id="ha-token-help" class="hint">Home Assistant → Profile → Security → Long-lived access tokens → Create token. Leave this field blank to keep an existing token.</span></div>
      </div>
      <div class="button-row"><button id="ha-test-connection" class="secondary" type="button">Test Connection</button><button id="ha-save-connection" type="button">Save Connection</button></div>
      <div id="ha-connection-status" class="status muted">Checking existing connection settings...</div><h3>Device Lockout</h3><p class="muted">On the thermostat touchscreen, open Comfort Setup → Home Assistant → Device Lockout. Choose Alexa access switches, lights, switches and input booleans, and set the ON or OFF state to enforce while the screen is locked.</p>
      <p class="muted">After connecting, open Thermostat → the entity settings you need. Existing thermostat configuration and assignments are preserved.</p>
    </div>
  </section>

  <section id="tab-thermostat" class="tab-panel">
    <div class="card">
      <div class="eyebrow">Comfort Setup</div><h2>Thermostat Settings</h2>
      <div id="thermostat-menu" class="settings-menu"></div>
      <button id="thermostat-back" type="button" class="secondary settings-back" hidden>← All Thermostat Settings</button>
      <div id="thermostat-features" class="settings-menu" hidden></div>
      <p class="muted">This page mirrors the wall-panel Settings layout. Changes are staged here and applied together with Save Thermostat Settings.</p>
      <div id="thermostat-sections" class="section-grid">
        <div class="settings-section full"><h3>Kid Mode</h3><p class="muted">Limit the main thermostat screen for kid use. Intimacy and Sync are hidden, schedule shortcut buttons are hidden, Arriving is hidden, Off/Cool/Heat/Away remain visible but cannot be changed, and Alarmo cannot be opened.</p><div class="checks"><label class="check"><input id="ts-kid-mode" type="checkbox"> Enable Kid Mode</label></div></div>
        <div class="settings-section"><h3>Volume Lock</h3><p class="muted">On the thermostat touchscreen, open Comfort Setup → Features → Volume Lock to enable or disable the feature and set its schedule and limits.</p></div>
        <div class="settings-section"><h3>Family Center Application</h3><p class="muted">Optional connection to the Family Center kids application. When configured, kid names, points, and available privilege icons appear below Alarmo on the thermostat.</p><div class="form-grid"><div class="field full"><label>Family Center URL</label><input id="ts-family-url" type="text" inputmode="url" placeholder="http://family-center.local:8000"><span class="hint">Enter the base URL only; do not add /api/v1.</span></div><div class="field full"><label>API Key</label><input id="ts-family-key" type="password" autocomplete="new-password" placeholder="fcapi_…"><span id="ts-family-key-status" class="hint">Leave blank to keep the saved key.</span></div><div class="field"><label>Text &amp; Icon Size</label><input id="ts-family-display-scale" type="number" min="75" max="150" step="5"><span class="hint">75–150%. 100% is the current size.</span></div><label class="check full"><input id="ts-family-clear-key" type="checkbox"> Clear saved API key</label></div></div>
        <div class="settings-section"><h3>Auto Away / Home</h3><div class="form-grid"><div class="field"><label>Heat Away</label><input id="ts-away-heat" type="number" min="40" max="75" step="1"></div><div class="field"><label>Cool Away</label><input id="ts-away-cool" type="number" min="75" max="100" step="1"></div><div class="field full"><label>Auto Away users</label><select id="ts-auto-away-people" multiple></select><span class="hint">Select one or more people used for automatic Away/Home logic.</span></div></div></div>
        <div class="settings-section"><h3>Range</h3><div class="form-grid"><div class="field"><label>Cool Low</label><input id="ts-cool-min" type="number" min="50" max="90"></div><div class="field"><label>Cool High</label><input id="ts-cool-max" type="number" min="50" max="90"></div><div class="field"><label>Heat Low</label><input id="ts-heat-min" type="number" min="40" max="80"></div><div class="field"><label>Heat High</label><input id="ts-heat-max" type="number" min="40" max="85"></div></div></div>
        <div class="settings-section"><h3>Safety / Mode Switches</h3><div class="form-grid"><div class="field"><label>Low Safety</label><input id="ts-safety-low" type="number" min="40" max="75"></div><div class="field"><label>High Safety</label><input id="ts-safety-high" type="number" min="75" max="100"></div><div class="field"><label>Cool Mode Switch</label><input id="ts-cool-switch" type="number" min="40" max="100"></div><div class="field"><label>Heat Mode Switch</label><input id="ts-heat-switch" type="number" min="40" max="100"></div></div><div class="checks"><label class="check"><input id="ts-heat-lock" type="checkbox">Heat lockout</label><label class="check"><input id="ts-cool-lock" type="checkbox">Cool lockout</label></div></div>
        <div class="settings-section"><h3>Changeover / Fan</h3><div class="form-grid"><div class="field"><label>Auto delay (hours)</label><input id="ts-auto-delay" type="number" min="0" max="8" step="1"></div><div class="field"><label>Manual delay (minutes)</label><input id="ts-manual-delay" type="number" min="0" max="60"></div><div class="field full"><label>Cool fan remain on (minutes)</label><input id="ts-cool-fan" type="number" min="0" max="15"></div></div></div>
        <div class="settings-section full"><h3>Internal / External Sources</h3><p class="muted">Each source remains independent, matching the wall-panel settings.</p><div class="form-grid">
          <div class="field"><label>Room temperature source</label><select id="ts-room-mode"><option value="internal">Internal</option><option value="external">External</option></select></div><div class="field"><label>Room temperature HA entity</label><input id="ts-room-entity" type="text" list="temperature-entities" placeholder="sensor... or climate..."></div>
          <div class="field"><label>Heat control source</label><select id="ts-heat-mode"><option value="internal">Internal</option><option value="external">External</option></select></div><div class="field"><label>External Heat entity</label><input id="ts-heat-entity" type="text" list="air-control-entities" placeholder="switch... or input_boolean..."></div>
          <div class="field"><label>Cool control source</label><select id="ts-cool-mode"><option value="internal">Internal</option><option value="external">External</option></select></div><div class="field"><label>External Cool entity</label><input id="ts-cool-entity" type="text" list="air-control-entities"></div>
          <div class="field"><label>Fan control source</label><select id="ts-fan-mode"><option value="internal">Internal</option><option value="external">External</option></select></div><div class="field"><label>External Fan entity</label><input id="ts-fan-entity" type="text" list="air-control-entities"></div>
        </div></div>
        <div class="settings-section full"><h3>Onboard Temperature Sensors</h3><p class="muted">These are the same primary sensor, offsets, and health thresholds used on the wall panel.</p><div class="form-grid"><div class="field"><label>Primary onboard sensor</label><select id="ts-sensor-primary"><option value="1">Sensor 1</option><option value="2">Sensor 2</option></select></div><div class="field"><label>Sensor 1 offset °F</label><input id="ts-sensor1-offset" type="number" min="-20" max="20" step="0.1"></div><div class="field"><label>Sensor 2 offset °F</label><input id="ts-sensor2-offset" type="number" min="-20" max="20" step="0.1"></div><div class="field"><label>Maximum difference / warning °F</label><input id="ts-sensor-delta" type="number" min="0.5" max="20" step="0.5"></div><div class="field"><label>Sudden jump / fault °F</label><input id="ts-sensor-jump" type="number" min="3" max="40" step="1"></div></div><div id="ts-sensor-live" class="sensor-live-grid"></div></div>
        <div class="settings-section"><h3>Sync</h3><div class="field"><label>Thermostats to sync</label><select id="ts-sync" multiple></select><span class="hint">Sync remains inactive until the main thermostat Sync button is armed.</span></div><div class="subsection-title">House Sync</div><div class="field"><label>Copy Blinds, Lights, Room, and Camera setup from</label><select id="ts-house-sync-source"><option value="">Select another IHA thermostat</option></select><span class="hint">House Sync is a one-time setup copy. It does not copy thermostat, security, Home Assistant, schedule, or JARVIS settings.</span></div><div class="button-row"><button id="ts-house-sync-run" type="button" class="secondary">Sync House Setup</button></div><div id="ts-house-sync-status" class="status muted">Choose a source thermostat to run House Sync.</div></div>
        <div class="settings-section"><h3>Doors / Comfort Pause</h3><div class="field"><label>Door/contact/cover entries</label><div id="ts-door-rows"></div><button type="button" id="ts-door-add">+ Add</button></div><div class="form-grid"><div class="field"><label>Door delay (minutes)</label><input id="ts-door-delay" type="number" min="1" max="60"></div><div class="field"><label>Allowed resumes per rolling hour (0 = unlimited)</label><input id="ts-door-limit" type="number" min="0" max="100"></div></div></div>
        <div class="settings-section"><h3>Temperature Differential</h3><div class="field"><label>Temperature differential</label><input id="ts-differential" type="number" min="0" max="5"></div></div>
        <div class="settings-section"><h3>Minimum Runtime</h3><div class="form-grid"><div class="field"><label>Heat minimum runtime (minutes)</label><input id="ts-heat-runtime" type="number" min="1" max="30"></div><div class="field"><label>Cool minimum runtime (minutes)</label><input id="ts-cool-runtime" type="number" min="1" max="30"></div></div></div>
        <div class="settings-section"><h3>Intimacy Hold</h3><div class="field"><label><input id="ts-intimacy-enabled" type="checkbox"> Enable Intimacy Hold</label></div><div class="field"><label>Hold Temperature °F</label><input id="ts-intimacy-temp" type="number" min="40" max="100" step="1"></div><span class="hint">While active, schedules, Away/Arriving, and manual setpoint changes are ignored. Disabling ends an active hold and hides the wall-panel button.</span></div>
        <div class="settings-section"><h3>Person Tracking</h3><div class="field"><label>People shown on the main screen</label><select id="ts-tracked-people" multiple></select></div></div>
        <div class="settings-section"><h3>Outside Temperature</h3><div class="field"><label>Home Assistant sensor/weather entity</label><input id="ts-outdoor-entity" type="text" list="outdoor-entities" placeholder="sensor... or weather..."></div></div>
        <div class="settings-section"><h3>Thermostat Unit</h3><div class="form-grid"><div class="field"><label>Thermostat name</label><input id="ts-name" type="text" maxlength="80"></div><div class="field"><label>Fan mode</label><select id="ts-fan"><option value="auto">Auto</option><option value="on">On</option><option value="off">Off</option></select></div></div></div>
        <div class="settings-section"><h3>Security Codes</h3><div class="form-grid"><div class="field full"><label>Alarm system entity</label><select id="ts-alarm-entity"></select><span class="hint">Choose the alarm panel used by the touchscreen.</span></div><div class="field"><label>Alarm disarm code</label><input id="ts-disarm-code" type="password" inputmode="numeric" maxlength="4"></div><div class="field"><label>Settings access code</label><input id="ts-settings-code" type="password" inputmode="numeric" maxlength="4"></div></div></div>
        <div class="settings-section full"><h3>Screen Settings</h3><div class="form-grid"><div class="field"><label for="ts-display-theme">Display theme</label><select id="ts-display-theme"><option value="glassy">Glassy</option><option value="original">Original</option></select></div><div class="field"><label>Screen rotation</label><select id="ts-orientation"><option value="upright">Upright</option><option value="upside_down">Upside Down</option></select></div><div class="field"><label>Timeout adjustment step</label><select id="ts-screen-step"><option value="1">1 minute</option><option value="5">5 minutes</option></select></div><div class="field"><label class="check"><input id="ts-screen-inactivity" type="checkbox">Inactivity auto off</label><input id="ts-screen-inactivity-min" type="number" min="1" max="720" placeholder="Minutes"></div><div class="field"><label class="check"><input id="ts-screen-motion-sleep" type="checkbox">No-motion auto off</label><input id="ts-screen-motion-sleep-min" type="number" min="1" max="720" placeholder="Minutes"></div><div class="field"><label class="check"><input id="ts-screen-motion-wake" type="checkbox">Motion auto on</label></div><div class="field"><label>Normal brightness %</label><input id="ts-brightness-normal" type="number" min="8" max="100" step="1"></div><div class="field"><label class="check"><input id="ts-brightness-time-enabled" type="checkbox">Time-based brightness</label></div><div class="field"><label>Time brightness %</label><input id="ts-brightness-time-percent" type="number" min="8" max="100" step="1"></div><div class="field"><label>From</label><input id="ts-brightness-start" type="time"></div><div class="field"><label>Until</label><input id="ts-brightness-end" type="time"></div></div><div class="subsection-title">Home Assistant Brightness Rules</div><div class="button-row"><button id="ts-brightness-add" type="button" class="secondary">Add Entity Rule</button></div><div id="ts-brightness-rules" class="rule-list"></div><span class="hint">Sleep takes priority over dimming. The screen wakes when all active sleep triggers change back. Touch to wake early; a rule re-arms when its trigger changes. The moon button remains touch-only. For brightness-only rules, the lowest matching brightness wins.</span></div>
      </div>
      <datalist id="temperature-entities"></datalist><datalist id="outdoor-entities"></datalist><datalist id="air-control-entities"></datalist><datalist id="door-entities"></datalist>
      <div class="button-row"><button id="ts-save" type="button">Save Thermostat Settings</button><button id="ts-reload" type="button" class="secondary">Reload Values</button></div>
      <div id="ts-status" class="status muted">Open this tab to load current thermostat values and Home Assistant choices.</div>
    </div>
  </section>

  <section id="tab-audio" class="tab-panel">
    <div class="card">
      <div class="eyebrow">Audio Settings</div><h2>Audio Options, Scenes &amp; Groups</h2>
      <div id="audio-menu" class="settings-menu"></div>
      <button id="audio-back" type="button" class="secondary settings-back" hidden>← All Audio Settings</button>
      <p class="muted">This mirrors the wall-panel Audio Settings dialog. Save here with the main thermostat settings button; unrelated Audio-page entity assignments are preserved.</p>
      <div class="audio-grid">
        <div class="settings-section audio-wide"><h3>Primary Media Player</h3>
          <p class="muted">Choose the Home Assistant media player this thermostat should use for its Audio page. Each thermostat has its own selection.</p>
          <div class="field"><label for="audio-primary-player">Media player</label><select id="audio-primary-player"><option value="">No media player selected</option></select></div>
          <span class="hint">The list is refreshed from Home Assistant. A previously selected player remains available if Home Assistant is temporarily offline.</span>
        </div>
        <div class="settings-section"><h3>Visible Controls</h3><p class="muted">Disabled controls are hidden from Audio and skipped by scene buttons.</p><div class="checks"><label class="check"><input id="audio-enable-gain" type="checkbox">Gain</label><label class="check"><input id="audio-enable-bass" type="checkbox">Bass</label><label class="check"><input id="audio-enable-treble" type="checkbox">Treble</label><label class="check"><input id="audio-enable-music_surround" type="checkbox">Music Surround</label><label class="check"><input id="audio-enable-tv_power" type="checkbox">TV Power</label><label class="check"><input id="audio-enable-projector" type="checkbox">Projector</label><label class="check"><input id="audio-enable-subwoofer" type="checkbox">Sub</label><label class="check"><input id="audio-enable-surround" type="checkbox">Surround Sound</label></div></div>
        <div class="settings-section"><h3>Auto-Navigate</h3><label class="check"><input id="audio-auto-nav" type="checkbox">Enable auto-navigate</label><p class="muted">Real music jumps to Audio. Paused, idle, stopped, or unattended playback returns to Thermostat using the same wall-panel behavior.</p></div>
        <div class="settings-section audio-wide"><h3>Scene Save Points</h3><p class="muted">Blank volume means the scene does not force volume. Gain/Bass/Treble/Music Surround may be a number, <code>max</code>, <code>min</code>, or blank.</p><div id="audio-scenes" class="scene-grid"></div></div>
        <div class="settings-section audio-wide"><h3>Speaker Groups</h3><p class="muted">Create named media-player groups for one-touch group / ungroup control on the Audio page.</p><div class="button-row"><button id="audio-group-add" type="button" class="secondary">+ Add Group</button></div><div id="audio-groups" class="group-list"></div></div>
      </div>
      <div class="button-row"><button id="audio-save" type="button">Save Audio &amp; Thermostat Settings</button><button id="audio-reload" type="button" class="secondary">Reload Values</button></div>
      <div id="audio-status" class="status muted">Open this tab to load Audio Settings.</div>
    </div>
  </section>

  <section id="tab-room" class="tab-panel">
    <div class="card"><div class="eyebrow">Room Page</div><h2>Room Settings</h2>
    <p class="muted">The same Room manager controls as the touchscreen: Rooms and Codes. Room entries are assigned on the Room page itself.</p>
    <div class="button-row"><button type="button" class="secondary" id="room-rooms">Rooms</button><button type="button" class="secondary" id="room-codes">Code</button><button type="button" class="secondary" id="room-reload">Reload</button></div>
    <div id="room-list-panel"><div id="room-list"></div>
       <div class="button-row"><button id="room-add" type="button">Add Room</button></div></div>
    <div id="room-code-panel" hidden><div class="field"><label>Filter room</label><select id="room-code-filter"></select></div><div id="room-code-list"></div></div>
    <div id="room-status" class="status muted">Select Room to load the saved settings.</div>
    </div>
  </section>

  <section id="tab-jarvis" class="tab-panel">
    <div class="card">
      <div class="eyebrow">JARVIS Voice</div><h2>Assistant &amp; Sonos</h2>
      <p class="muted">Home Assistant now owns speech generation and Sonos playback. The thermostat handles command processing, the JARVIS icon, response text, display timing, and the saved announcement volume.</p>
      <div class="checks"><label class="check"><input id="va-enabled" type="checkbox" {assistant_enabled}>Assistant enabled</label><label class="check"><input id="va-speak" type="checkbox" {assistant_speak}>Speak on Sonos</label><label class="check"><input id="va-fun" type="checkbox" {assistant_fun}>Show processing status phrases</label><label class="check"><input id="va-playful" type="checkbox" {assistant_playful}>Use JARVIS form of address</label><label class="check"><input id="va-continue" type="checkbox" {assistant_continue}>Continue cloud conversation</label><label class="check"><input id="va-show-text" type="checkbox" {assistant_show_text}>Show response text</label></div>
      <div class="settings-section voice-provider">
        <h3>Shared Routing &amp; Personality</h3>
        <p class="voice-note">Saved once in Home Assistant and used by every updated IHA panel. Clear home commands go directly to Home Assistant. Read-only questions that local Assist cannot resolve may fall through to OpenAI, but device-control commands never do.</p>
        <div class="form-grid">
          <div class="field"><label>Conversation routing</label><select id="va-routing-mode"><option value="hybrid">Hybrid — Home Assistant first for home commands</option><option value="local_only">Home Assistant only</option><option value="cloud_only">OpenAI agent only</option></select></div>
          <div class="field"><label>Local Home Assistant agent</label><input id="va-local-agent" type="text" placeholder="conversation.home_assistant"><span class="hint">The built-in Home Assistant agent handles devices, areas, timers, and supported local intents.</span></div>
          <div class="field"><label>OpenAI / broad-question agent</label><input id="va-cloud-agent" type="text" placeholder="conversation.openai_conversation"><span class="hint">Leave blank to use the panel cloud-agent fallback below.</span></div>
          <div class="field"><label>Form of address</label><input id="va-address" type="text" maxlength="32" placeholder="sir"></div>
          <div class="field"><label>Humor level</label><select id="va-humor"><option value="0">None</option><option value="1">Restrained — recommended</option><option value="2">Occasional dry wit</option></select></div>
          <div class="field"><label class="check"><input id="va-use-title" type="checkbox" checked>Begin spoken replies with “sir”</label></div>
        </div>
        <div class="button-row"><button id="va-profile-save" type="button">Save Shared Behavior</button></div>
        <div id="va-profile-status" class="status muted">Open this tab to load the shared routing and personality profile.</div>
      </div>
      <div id="va-ha-tts-settings" class="settings-section voice-provider">
        <h3>Home Assistant Speech</h3>
        <p class="voice-note">The IHA integration calls Home Assistant's native <code>tts.speak</code> action. The thermostat never generates or serves an audio file.</p>
        <div class="form-grid"><div class="field full"><label>Home Assistant TTS entity</label><input id="va-tts" type="text" value="{assistant_tts}" placeholder="tts.home_assistant_cloud"><span class="hint">Use <code>tts.home_assistant_cloud</code> for Home Assistant Cloud speech.</span></div><div class="field full"><label>Home Assistant Cloud voice</label><input id="va-ha-cloud-voice" type="text" value="{assistant_ha_cloud_tts_voice}" placeholder="JennyNeural"><span class="hint">The selected Jenny voice is sent as <code>JennyNeural</code>.</span></div></div>
      </div>
      <div class="form-grid"><div class="field"><label>Panel cloud-agent fallback</label><input id="va-agent" type="text" value="{assistant_agent}" placeholder="conversation.openai_conversation or blank"><span class="hint">Used when the shared OpenAI/broad-question agent is blank.</span></div><div class="field"><label>Sonos / media player entity</label><input id="va-media" type="text" value="{assistant_media}" placeholder="Blank follows Audio page selection"><span class="hint">Current effective output: <code>{assistant_effective_media}</code></span></div><div class="field"><label>Language</label><input id="va-language" type="text" value="{assistant_language}" placeholder="en-US"></div><div class="field"><label>Extra screen hold after response (seconds)</label><input id="va-hold" type="number" min="0" max="15" step="0.5" value="{assistant_hold}"></div><div class="field full"><label>Speech volume</label><div class="slider-row"><input id="va-volume" type="range" min="1" max="100" step="1" value="{assistant_volume}"><output id="va-volume-value">{assistant_volume}%</output></div><span class="hint">Home Assistant applies this level before speaking and restores the prior Sonos volume after playback.</span></div></div>
      <div class="settings-section voice-provider">
        <h3>Shared Home Knowledge</h3>
        <p class="voice-note">These mappings are saved once inside Home Assistant and are shared by every IHA thermostat and screen. JARVIS reads the exact entity and attribute instead of asking the conversation model to guess. You can also teach it verbally, for example: <strong>“JARVIS, remember that outside temperature comes from sensor.back_porch_temperature.”</strong></p>
        <div class="form-grid"><div class="field"><label>Knowledge name</label><input id="va-knowledge-name" type="text" placeholder="Outside temperature or Office temperature"></div><div class="field"><label>Home Assistant temperature entity</label><input id="va-knowledge-entity" type="text" list="va-temperature-entities" placeholder="sensor... climate... or weather..."><datalist id="va-temperature-entities"></datalist></div><div class="field"><label>Attribute override</label><input id="va-knowledge-attribute" type="text" placeholder="Blank auto-detects current_temperature or temperature"></div><div class="field"><label>Location group</label><select id="va-knowledge-inside"><option value="true">Inside temperature</option><option value="false">Outside temperature</option></select></div></div>
        <div class="button-row"><button id="va-knowledge-save" type="button">Save Shared Source</button><button id="va-knowledge-reload" type="button" class="secondary">Reload Shared Sources</button></div>
        <div id="va-knowledge-list" class="knowledge-list"></div>
        <div id="va-knowledge-status" class="status muted">Open this tab to load the shared Home Assistant knowledge file.</div>
      </div>
      <div class="button-row"><button id="va-save" type="button">Save JARVIS Settings</button></div>
      <div class="test-row"><input id="va-test-text" type="text" value="Tell me the current thermostat temperature in one short sentence."><button id="va-test" type="button" class="secondary" disabled title="Shut Down Web UI to run JARVIS commands">Run Test</button></div>
      <div id="va-status" class="status muted">Save the settings, then run a typed test.</div>
    </div>
  </section>
</main>
<script>
const qs = (id) => document.getElementById(id);
async function loadHaConnection() {{
  try {{
    const r=await fetch('/api/ha/connection',{{cache:'no-store'}});const d=await r.json();
    if(!r.ok||!d.ok)throw new Error(d.error||'Could not read connection');
    qs('ha-connection-url').value=d.url||'';qs('ha-connection-token').value='';
    setBox(qs('ha-connection-status'),d.connected?'Home Assistant credentials are saved on this thermostat.':'Home Assistant is not configured on this thermostat. Enter its address and an access token.','muted');
  }} catch(e) {{setBox(qs('ha-connection-status'),e.message||String(e),'bad');}}
}}
async function submitHaConnection(testOnly) {{
  const test=qs('ha-test-connection'),save=qs('ha-save-connection');test.disabled=true;save.disabled=true;
  try {{
    setBox(qs('ha-connection-status'),testOnly?'Testing Home Assistant connection...':'Verifying and saving connection...','muted');
    const r=await fetch('/api/ha/connection',{{method:'POST',headers:{{'Content-Type':'application/json'}},body:JSON.stringify({{url:qs('ha-connection-url').value.trim(),token:qs('ha-connection-token').value.trim(),testOnly}})}});
    const d=await r.json().catch(()=>({{}}));if(!r.ok||!d.ok)throw new Error(d.error||'Connection failed');
    setBox(qs('ha-connection-status'),d.message||'Connection verified.','ok');
    if(!testOnly){{qs('ha-connection-token').value='';window.thermostatSettingsLoaded=false;}}
  }}catch(e){{setBox(qs('ha-connection-status'),e.message||String(e),'bad');}}
  finally{{test.disabled=false;save.disabled=false;}}
}}
qs('ha-test-connection').addEventListener('click',()=>submitHaConnection(true));
qs('ha-save-connection').addEventListener('click',()=>submitHaConnection(false));

function setBox(box,text,kind) {{ box.textContent=text; box.className='status '+(kind||'muted'); }}
for (const button of document.querySelectorAll('.tab-button')) {{ button.addEventListener('click',()=>{{ document.querySelectorAll('.tab-button').forEach(x=>x.classList.toggle('active',x===button)); document.querySelectorAll('.tab-panel').forEach(x=>x.classList.toggle('active',x.id==='tab-'+button.dataset.tab)); if((button.dataset.tab==='thermostat'||button.dataset.tab==='audio')&&!window.thermostatSettingsLoaded) loadThermostatSettings(); if(button.dataset.tab==='home-assistant')loadHaConnection(); if(button.dataset.tab==='room')loadRoomSettings(); if(button.dataset.tab==='jarvis'&&!window.jarvisKnowledgeLoaded) loadJarvisKnowledge(); }}); }}
function makeMenuButton(name, callback) {{ const b=document.createElement('button');b.type='button';b.textContent=name+'  ›';b.addEventListener('click',callback);return b; }}
const featureNames=new Set(['Kid Mode','Family Center Application','Intimacy Hold','Volume Lock']);
function initializeSettingsMenus() {{
  const thermostatSections=Array.from(document.querySelectorAll('#tab-thermostat .settings-section'));
  const audioSections=Array.from(document.querySelectorAll('#tab-audio .settings-section'));
  const thermostatMenu=qs('thermostat-menu'),featuresMenu=qs('thermostat-features'),thermostatBack=qs('thermostat-back');
  let activeThermostat='';
  function showThermostat(name) {{
    activeThermostat=name;
    const inFeatures=name==='Features';
    thermostatMenu.hidden=!!name;
    featuresMenu.hidden=!inFeatures;
    thermostatBack.hidden=!name;
    thermostatBack.textContent=inFeatures?'← All Thermostat Settings':(featureNames.has(name)?'← Features':'← All Thermostat Settings');
    for(const section of thermostatSections){{const heading=section.querySelector(':scope > h3');section.classList.toggle('settings-visible',!!heading&&heading.textContent.trim()===name);}}
  }}
  thermostatBack.addEventListener('click',()=>showThermostat(featureNames.has(activeThermostat)?'Features':''));
  thermostatMenu.append(makeMenuButton('Features',()=>showThermostat('Features')));
  for(const section of thermostatSections){{const heading=section.querySelector(':scope > h3');if(!heading)continue;const name=heading.textContent.trim();(featureNames.has(name)?featuresMenu:thermostatMenu).append(makeMenuButton(name,()=>showThermostat(name)));}}
  featuresMenu.append(makeMenuButton('Jarvis',()=>document.querySelector('[data-tab=jarvis]').click()));
  const audioMenu=qs('audio-menu');const audioBack=qs('audio-back');
  function showAudio(name){{audioMenu.hidden=!!name;audioBack.hidden=!name;for(const section of audioSections){{const heading=section.querySelector(':scope > h3');section.classList.toggle('settings-visible',!!heading&&heading.textContent.trim()===name);}}}}
  audioBack.addEventListener('click',()=>showAudio(''));
  for(const section of audioSections){{const heading=section.querySelector(':scope > h3');if(heading)audioMenu.append(makeMenuButton(heading.textContent.trim(),()=>showAudio(heading.textContent.trim())));}}
  showThermostat('');showAudio('');
}}
initializeSettingsMenus();

let roomSettings=null, roomCodeMode=false;
function roomMessage(message,kind){{setBox(qs('room-status'),message,kind||'muted');}}
async function loadRoomSettings(){{try{{roomMessage('Loading Room settings...');const r=await fetch('/api/settings/web/room?fresh='+Date.now(),{{cache:'no-store'}});const d=await r.json();if(!r.ok||!d.ok)throw Error(d.error||'Could not load Room settings');roomSettings=d;renderRooms();roomMessage('Room settings loaded.');}}catch(e){{roomMessage(String(e.message||e),'bad');}}}}
async function roomAction(action,room,extra={{}}){{
  if(!roomSettings)return;
  try{{roomMessage('Saving Room settings...');const r=await fetch('/api/settings/web/room',{{method:'POST',headers:{{'Content-Type':'application/json'}},body:JSON.stringify({{action,room,version:roomSettings.version,...extra}})}});const d=await r.json();if(!r.ok||!d.ok)throw Error(d.error||'Room settings could not be saved');roomSettings=d;renderRooms();roomMessage('Room settings saved.','ok');}}
  catch(e){{roomMessage(String(e.message||e),'bad');await loadRoomSettings();}}
}}
function renderRooms(){{
  if(!roomSettings)return;
  const rooms=roomSettings.rooms||{{}};qs('room-list').replaceChildren();const filter=qs('room-code-filter');const previous=filter.value;filter.replaceChildren();
  for(const [key,room] of Object.entries(rooms)){{
    const option=document.createElement('option');option.value=key;option.textContent=room.label||key;filter.append(option);
    const row=document.createElement('div');row.className='room-card';const info=document.createElement('div');const title=document.createElement('strong');title.textContent=(room.label||key)+(key===roomSettings.selectedRoom?'  ✓':'');const small=document.createElement('div');small.className='muted';small.textContent=(room.controls||[]).length+'/12 controls';info.append(title,small);
    const actions=document.createElement('div');actions.className='button-row';actions.style.margin='0';
    const pick=document.createElement('button');pick.className='secondary';pick.textContent='Select';pick.onclick=()=>roomAction('select',key);
    const minus=document.createElement('button');minus.className='secondary';minus.textContent='−';minus.onclick=()=>{{const count=(room.controls||[]).length;if(count>0&&confirm('Remove the last Room control? Its assignments and code will be deleted.'))roomAction('count',key,{{count:count-1}});}};
    const plus=document.createElement('button');plus.className='secondary';plus.textContent='+';plus.onclick=()=>roomAction('count',key,{{count:(room.controls||[]).length+1}});
    const del=document.createElement('button');del.className='secondary';del.textContent='Delete';del.disabled=Object.keys(rooms).length<=1;del.onclick=()=>{{if(confirm('Delete '+(room.label||key)+' and all of its Room controls?'))roomAction('delete',key);}};
    actions.append(pick,minus,plus,del);row.append(info,actions);qs('room-list').append(row);
  }}
  filter.value=rooms[previous]?previous:(rooms[roomSettings.selectedRoom]?roomSettings.selectedRoom:Object.keys(rooms)[0]||'');renderRoomCodes();
}}
function renderRoomCodes(){{
  const box=qs('room-code-list');box.replaceChildren();if(!roomSettings)return;const key=qs('room-code-filter').value;const controls=((roomSettings.rooms||{{}})[key]||{{}}).controls||[];
  controls.forEach((ctl,index)=>{{
    const row=document.createElement('div');row.className='settings-section';const title=document.createElement('h3');title.textContent=ctl.name||('Control '+(index+1));row.append(title);
    const info=document.createElement('p');info.className='muted';info.textContent=ctl.hasAccessCode?'4-digit code is set':'No code set';row.append(info);
    const field=document.createElement('div');field.className='field';const label=document.createElement('label');label.textContent='4-digit code (blank to clear)';const input=document.createElement('input');input.type='password';input.inputMode='numeric';input.maxLength=4;input.placeholder=ctl.hasAccessCode?'••••':'New code';input.autocomplete='off';field.append(label,input);row.append(field);
    const states=ctl.codeRequiredStates||{{}};const domain=ctl.domain||(ctl.haEntityId||'').split('.')[0];const kinds=domain==='cover'?['open','close']:domain==='lock'?['lock','unlock']:['button','input_button'].includes(domain)?['press']:['scene','script'].includes(domain)?['run']:domain==='media_player'?['on','off','play_pause']:domain==='vacuum'?['start','return_to_base','stop']:['on','off'];const checkboxes={{}};const checks=document.createElement('div');checks.className='checks';for(const state of kinds){{const l=document.createElement('label');l.className='check';const c=document.createElement('input');c.type='checkbox';c.checked=ctl.hasAccessCode?(Object.keys(states).length?!!states[state]:(domain==='lock'?state==='unlock':true)):false;checkboxes[state]=c;l.append(c,document.createTextNode(' Require code for '+state));checks.append(l);}}row.append(checks);
    const save=document.createElement('button');save.type='button';save.textContent='Save Code / Protected States';save.onclick=()=>{{const code=input.value;const currentCode=ctl.hasAccessCode?null:'';const selected={{}};for(const [name,c] of Object.entries(checkboxes))selected[name]=c.checked;if(code&&(!/^[0-9]{{4}}$/.test(code))){{roomMessage('Code must contain exactly 4 digits.','bad');return;}}roomAction('code',key,{{index,code:code||currentCode,states:selected}});}};
    const clear=document.createElement('button');clear.type='button';clear.className='secondary';clear.textContent='Clear Code';clear.onclick=()=>{{if(confirm('Remove this control code and its protected-state rules?'))roomAction('code',key,{{index,code:'',states:{{}}}});}};
    const actions=document.createElement('div');actions.className='button-row';actions.append(save,clear);row.append(actions);box.append(row);
  }});
  if(!controls.length){{const p=document.createElement('p');p.className='muted';p.textContent='No Room controls in this room. Add controls under Rooms first.';box.append(p);}}
}}
qs('room-rooms').onclick=()=>{{roomCodeMode=false;qs('room-list-panel').hidden=false;qs('room-code-panel').hidden=true;}};
qs('room-codes').onclick=()=>{{roomCodeMode=true;qs('room-list-panel').hidden=true;qs('room-code-panel').hidden=false;renderRoomCodes();}};
qs('room-code-filter').addEventListener('change',renderRoomCodes);
qs('room-add').onclick=()=>{{const label=prompt('New room name');if(label&&label.trim())roomAction('add','',{{label:label.trim()}});}};
qs('room-reload').onclick=loadRoomSettings;


qs('shutdown-web-ui').addEventListener('click',async()=>{{
  if(!confirm('Shut down this thermostat Web UI? All browser sessions will be disconnected and unsaved changes will be lost.'))return;
  const button=qs('shutdown-web-ui');button.disabled=true;button.textContent='Shutting down…';
  try{{
    const response=await fetch('/api/system/config-web-portal/close',{{method:'POST',cache:'no-store',headers:{{'Content-Type':'application/json'}},body:'{{}}'}});
    const data=await response.json();if(!response.ok||!data.ok)throw new Error(data.error||'Unable to shut down Web UI');
    document.body.replaceChildren();const main=document.createElement('main');main.className='wrap';
    const card=document.createElement('section');card.className='card';card.style.marginTop='18vh';
    const title=document.createElement('h1');title.textContent='Web UI shut down';
    const note=document.createElement('p');note.className='muted';note.textContent='The portal is disabled. To use it again, enable Web UI on the thermostat or in Home Assistant.';
    card.append(title,note);main.append(card);document.body.append(main);
  }}catch(error){{alert(error.message||String(error));button.disabled=false;button.textContent='Shut Down Web UI';}}
}});

qs('upload').addEventListener('click',async()=>{{ const file=qs('file').files&&qs('file').files[0]; if(!file){{setBox(qs('status'),'Select a config JSON file first.','bad');return;}} try{{setBox(qs('status'),'Uploading config...','muted'); const payload=JSON.parse(await file.text()); const response=await fetch('/api/web-mirror/restore',{{method:'POST',headers:{{'Accept':'application/json','Content-Type':'application/json','X-Thermostat-Portal':'{portal_token}'}},body:JSON.stringify(payload)}}); const data=await response.json().catch(()=>({{}})); if(!response.ok||!data.ok)throw new Error(data.error||data.message||'Upload failed.'); setBox(qs('status'),data.message||'Config uploaded.','ok');}}catch(err){{setBox(qs('status'),err.message||String(err),'bad');}} }});

function value(id) {{ return qs(id).value; }} function numberValue(id) {{ return Number(qs(id).value); }}
function selectedValues(id) {{ return Array.from(qs(id).selectedOptions).map(x=>x.value); }}
function renderDoorRows() {{const box=qs('ts-door-rows');box.replaceChildren();for(const [index,id] of (window.doorIds||[]).entries()){{const row=document.createElement('div');row.style.cssText='display:flex;gap:8px;margin:6px 0';const input=document.createElement('input');input.type='text';input.setAttribute('list','door-entities');input.value=id;input.placeholder='binary_sensor... or cover...';input.addEventListener('input',()=>window.doorIds[index]=input.value);const remove=document.createElement('button');remove.type='button';remove.textContent='Remove';remove.addEventListener('click',()=>{{window.doorIds.splice(index,1);renderDoorRows();}});row.append(input,remove);box.append(row);}}}}
qs('ts-door-add').addEventListener('click',()=>{{window.doorIds=window.doorIds||[];window.doorIds.push('');renderDoorRows();}});
function fillDatalist(id,items) {{ qs(id).replaceChildren(...items.map(item=>{{const option=document.createElement('option');option.value=item.entityId;option.label=(item.name||item.entityId)+' — '+item.entityId;return option;}})); }}
function renderMultiChoices(select) {{
  select.classList.add('checklist-source');let panel=select.nextElementSibling;
  if(!panel||!panel.classList.contains('multi-checklist')){{panel=document.createElement('div');panel.className='multi-checklist';select.insertAdjacentElement('afterend',panel);}}
  const entries=Array.from(select.options);panel.replaceChildren();
  for(const option of entries){{const label=document.createElement('label');label.className='multi-choice';const input=document.createElement('input');input.type='checkbox';input.checked=option.selected;input.value=option.value;input.addEventListener('change',()=>{{option.selected=input.checked;select.dispatchEvent(new Event('change',{{bubbles:true}}));}});const name=document.createElement('span');name.textContent=option.textContent.split(' — ')[0]||option.textContent;name.title=option.textContent;label.append(input,name);panel.append(label);}}
  if(!entries.length){{const empty=document.createElement('span');empty.className='multi-empty';empty.textContent='No options available';panel.append(empty);}}
}}
function fillMulti(id,items,selected) {{ const chosen=new Set(selected||[]); const select=qs(id);select.replaceChildren(...items.map(item=>{{const option=document.createElement('option');option.value=item.entityId;option.textContent=(item.name||item.entityId)+' — '+item.entityId;option.selected=chosen.has(item.entityId);return option;}}));renderMultiChoices(select); }}
function fillHouseSync(items) {{ const select=qs('ts-house-sync-source');const previous=select.value;const options=[document.createElement('option')];options[0].value='';options[0].textContent='Select another IHA thermostat';for(const item of items||[]){{const panel=String(item.panelUrl||item.panel_url||'').trim();if(!panel)continue;const option=document.createElement('option');option.value=panel;option.dataset.name=item.name||item.entityId||'IHA thermostat';option.textContent=(item.name||item.entityId||'IHA thermostat')+' — '+panel;options.push(option);}}select.replaceChildren(...options);if(previous&&options.some(x=>x.value===previous))select.value=previous;}}
function selectedChecklist(containerId) {{ return Array.from(qs(containerId).querySelectorAll('input[type=checkbox]:checked')).map(x=>x.value); }}
function renderSensorTelemetry(payload) {{ const box=qs('ts-sensor-live'); const temp=payload&&payload.temperature||{{}}; const sensors=Array.isArray(temp.sensors)?temp.sensors:[]; const rows=[]; for(const item of sensors){{const div=document.createElement('div');div.className='sensor-live';const n=item.sensorNumber||'?';const corrected=item.temperatureF==null?'--':item.temperatureF+'°F';const raw=item.rawTemperatureF==null?'--':item.rawTemperatureF+'°F';const humidity=item.humidity==null?'--':item.humidity+'%';div.textContent='Sensor '+n+(item.used?' · PRIMARY/ACTIVE':'')+'\\nCorrected: '+corrected+' · Raw: '+raw+' · Humidity: '+humidity+'\\n'+(item.healthy===false?'Warning: '+(item.ignoredReason||item.error||'health check failed'):'Status: healthy');div.style.whiteSpace='pre-line';rows.push(div);}} if(!rows.length){{const div=document.createElement('div');div.className='sensor-live';div.textContent=temp.healthMessage||'Live sensor readings are unavailable from this browser session.';rows.push(div);}} box.replaceChildren(...rows); }}
function renderBrightnessRules() {{ const box=qs('ts-brightness-rules'); const entities=(window.lastThermostatEntities&&window.lastThermostatEntities.brightnessTriggers)||[]; box.replaceChildren(...window.brightnessRules.map((rule,index)=>{{const row=document.createElement('div');row.className='rule-row';const entityWrap=document.createElement('div');entityWrap.className='field';const entityLabel=document.createElement('label');entityLabel.textContent='Entity';const entity=document.createElement('select');const byId=new Map(entities.map(x=>[x.entityId,x]));if(rule.entityId&&!byId.has(rule.entityId))byId.set(rule.entityId,{{entityId:rule.entityId,name:rule.name||rule.entityId}});for(const item of Array.from(byId.values()).sort((a,b)=>String(a.name||a.entityId).localeCompare(String(b.name||b.entityId)))){{const option=document.createElement('option');option.value=item.entityId;option.textContent=(item.name||item.entityId)+' — '+item.entityId;option.selected=item.entityId===rule.entityId;entity.append(option);}}entity.addEventListener('change',()=>{{const item=byId.get(entity.value)||{{}};window.brightnessRules[index].entityId=entity.value;window.brightnessRules[index].name=item.name||entity.value;window.brightnessRules[index].domain=entity.value.split('.')[0];}});entityWrap.append(entityLabel,entity);
    const stateWrap=document.createElement('div');stateWrap.className='field';const stateLabel=document.createElement('label');stateLabel.textContent='When';const state=document.createElement('select');for(const v of ['on','off']){{const option=document.createElement('option');option.value=v;option.textContent=v.toUpperCase();option.selected=v===(rule.state||'on');state.append(option);}}state.addEventListener('change',()=>window.brightnessRules[index].state=state.value);stateWrap.append(stateLabel,state);
    const brightWrap=document.createElement('div');brightWrap.className='field';const brightLabel=document.createElement('label');brightLabel.textContent='Brightness %';const bright=document.createElement('input');bright.type='number';bright.min='8';bright.max='100';bright.value=rule.brightnessPercent||40;bright.addEventListener('change',()=>window.brightnessRules[index].brightnessPercent=Number(bright.value));const sleepLabel=document.createElement('label');sleepLabel.className='check';const sleep=document.createElement('input');sleep.type='checkbox';sleep.checked=!!rule.sleepScreen;bright.disabled=sleep.checked;sleep.addEventListener('change',()=>{{window.brightnessRules[index].sleepScreen=sleep.checked;bright.disabled=sleep.checked;}});sleepLabel.append(sleep,document.createTextNode('Sleep screen'));brightWrap.append(brightLabel,bright,sleepLabel);
    const remove=document.createElement('button');remove.type='button';remove.textContent='Remove';remove.addEventListener('click',()=>{{window.brightnessRules.splice(index,1);renderBrightnessRules();}});row.append(entityWrap,stateWrap,brightWrap,remove);return row;}})); }}
function addBrightnessRule() {{ const entities=(window.lastThermostatEntities&&window.lastThermostatEntities.brightnessTriggers)||[]; if(!entities.length)return; const first=entities[0];const used=new Set(window.brightnessRules.filter(x=>x.entityId===first.entityId).map(x=>x.state));const state=used.has('on')?'off':'on';window.brightnessRules.push({{entityId:first.entityId,name:first.name||first.entityId,domain:first.domain||first.entityId.split('.')[0],state:state,sleepScreen:false,brightnessPercent:state==='on'?40:Number(value('ts-brightness-normal')||100)}});renderBrightnessRules(); }}

const AUDIO_CONTROLS=['gain','bass','treble','music_surround','tv_power','projector','subwoofer','surround'];
const AUDIO_SCENES=[['movie','Movie'],['show','Show'],['volume40','40%'],['max','Max']];
const AUDIO_NUMBERS=['gain','bass','treble','music_surround']; const AUDIO_SWITCHES=['tv_power','projector','subwoofer','surround'];
function audioTargetText(v) {{ return v===null||v===undefined?'':String(v); }}
function renderAudioScenes(presets) {{ window.audioPresets=presets||{{}};const box=qs('audio-scenes');const cards=[];for(const [key,label] of AUDIO_SCENES){{const preset=window.audioPresets[key]||{{}};const card=document.createElement('div');card.className='scene-card';const title=document.createElement('h4');title.textContent=label;card.append(title);const grid=document.createElement('div');grid.className='form-grid';const addField=(name,id,val,type='text')=>{{const wrap=document.createElement('div');wrap.className='field';const lab=document.createElement('label');lab.textContent=name;const input=document.createElement('input');input.id=id;input.type=type;input.value=val;wrap.append(lab,input);grid.append(wrap);}};addField('Volume %','audio-'+key+'-volume',audioTargetText(preset.volume),'number');for(const control of AUDIO_NUMBERS)addField(control.replace('_',' ').replace(/\\b\\w/g,c=>c.toUpperCase()),'audio-'+key+'-'+control,audioTargetText((preset.numbers||{{}})[control]));for(const control of AUDIO_SWITCHES){{const wrap=document.createElement('label');wrap.className='check';const input=document.createElement('input');input.type='checkbox';input.id='audio-'+key+'-'+control;input.checked=String((preset.switches||{{}})[control]||'off').toLowerCase()==='on';wrap.append(input,document.createTextNode(control.replace('_',' ').replace(/\\b\\w/g,c=>c.toUpperCase())));grid.append(wrap);}}card.append(grid);cards.push(card);}}box.replaceChildren(...cards); }}
function groupMembersSelect(players,members) {{ const select=document.createElement('select');select.multiple=true;const chosen=new Set(members||[]);for(const item of players){{const option=document.createElement('option');option.value=item.entityId;option.textContent=(item.name||item.entityId)+' — '+item.entityId;option.selected=chosen.has(item.entityId);select.append(option);}}return select; }}
function renderAudioGroups() {{ const box=qs('audio-groups');const players=(window.lastThermostatEntities&&window.lastThermostatEntities.mediaPlayers)||[];box.replaceChildren(...window.audioGroups.map((group,index)=>{{const row=document.createElement('div');row.className='group-row';row.dataset.index=String(index);const grid=document.createElement('div');grid.className='form-grid';const nameWrap=document.createElement('div');nameWrap.className='field';const nameLabel=document.createElement('label');nameLabel.textContent='Group name';const name=document.createElement('input');name.type='text';name.value=group.name||'';name.addEventListener('input',()=>window.audioGroups[index].name=name.value);nameWrap.append(nameLabel,name);const membersWrap=document.createElement('div');membersWrap.className='field';const membersLabel=document.createElement('label');membersLabel.textContent='Members';const members=groupMembersSelect(players,group.members||[]);members.addEventListener('change',()=>{{window.audioGroups[index].members=selectedValuesFrom(members);renderAudioGroups();}});membersWrap.append(membersLabel,members);renderMultiChoices(members);const coordWrap=document.createElement('div');coordWrap.className='field';const coordLabel=document.createElement('label');coordLabel.textContent='Coordinator';const coord=document.createElement('select');for(const eid of group.members||[]){{const item=players.find(x=>x.entityId===eid)||{{entityId:eid,name:eid}};const option=document.createElement('option');option.value=eid;option.textContent=item.name||eid;option.selected=eid===group.coordinatorId;coord.append(option);}}coord.addEventListener('change',()=>window.audioGroups[index].coordinatorId=coord.value);coordWrap.append(coordLabel,coord);grid.append(nameWrap,membersWrap,coordWrap);const actions=document.createElement('div');actions.className='group-actions';const remove=document.createElement('button');remove.type='button';remove.textContent='Delete Group';remove.addEventListener('click',()=>{{window.audioGroups.splice(index,1);renderAudioGroups();}});actions.append(remove);row.append(grid,actions);return row;}}));if(!window.audioGroups.length){{const empty=document.createElement('div');empty.className='muted';empty.textContent='No speaker groups created yet.';box.append(empty);}} }}
function selectedValuesFrom(select) {{ return Array.from(select.selectedOptions).map(x=>x.value); }}
function addAudioGroup() {{ window.audioGroups.push({{id:'audio-group-'+Date.now(),name:'',members:[],coordinatorId:''}});renderAudioGroups(); }}
function fillAudioPrimaryPlayer(selected) {{
  const selector=qs('audio-primary-player');const players=(window.lastThermostatEntities&&window.lastThermostatEntities.mediaPlayers)||[];
  selector.replaceChildren(new Option('No media player selected',''));
  const added=new Set();
  for(const item of players){{const id=String(item.entityId||'');if(!id.startsWith('media_player.')||added.has(id))continue;added.add(id);selector.add(new Option((item.name||id)+' — '+id,id));}}
  if(selected&&!added.has(selected))selector.add(new Option(selected+' (saved; not currently discovered)',selected));
  selector.value=selected||'';
}}
function setAudioForm(audio) {{ audio=audio||{{}};fillAudioPrimaryPlayer(audio.selectedMediaPlayerId||'');const enabled=audio.enabledControls||{{}};for(const key of AUDIO_CONTROLS)qs('audio-enable-'+key).checked=enabled[key]!==false;qs('audio-auto-nav').checked=!!audio.autoNavigate;window.audioGroups=JSON.parse(JSON.stringify(audio.groups||[]));renderAudioGroups();renderAudioScenes(audio.presets||{{}}); }}
function readAudioSettings() {{ const enabled={{}};for(const key of AUDIO_CONTROLS)enabled[key]=qs('audio-enable-'+key).checked;const presets={{}};for(const [key,label] of AUDIO_SCENES){{const numbers={{}};for(const control of AUDIO_NUMBERS){{const v=value('audio-'+key+'-'+control).trim();if(v!=='')numbers[control]=v;}}const switches={{}};for(const control of AUDIO_SWITCHES)switches[control]=qs('audio-'+key+'-'+control).checked?'on':'off';const vol=value('audio-'+key+'-volume').trim();presets[key]={{label:label,volume:vol===''?null:Number(vol),numbers:numbers,switches:switches}};}}return {{selectedMediaPlayerId:value('audio-primary-player'),enabledControls:enabled,autoNavigate:qs('audio-auto-nav').checked,groups:window.audioGroups,presets:presets}}; }}

function setThermostatForm(s,e,telemetry) {{
  qs('ts-name').value=s.name||''; qs('ts-fan').value=s.fan||'auto'; qs('ts-kid-mode').checked=!!s.kidMode; qs('ts-orientation').value=s.screenOrientation||'upright'; qs('ts-away-heat').value=s.awayHeat; qs('ts-away-cool').value=s.awayCool; qs('ts-intimacy-enabled').checked=s.intimacyHoldEnabled!==false; qs('ts-intimacy-temp').value=s.intimacyHoldTargetTemp;
  qs('ts-cool-min').value=s.coolMin; qs('ts-cool-max').value=s.coolMax; qs('ts-heat-min').value=s.heatMin; qs('ts-heat-max').value=s.heatMax; qs('ts-safety-low').value=s.safetyLow; qs('ts-safety-high').value=s.safetyHigh; qs('ts-cool-switch').value=s.autoCoolOutdoorTarget; qs('ts-heat-switch').value=s.autoHeatOutdoorTarget; qs('ts-heat-lock').checked=!!s.heatLocked; qs('ts-cool-lock').checked=!!s.coolLocked;
  qs('ts-auto-delay').value=s.autoChangeoverHours; qs('ts-manual-delay').value=s.manualChangeoverMinutes; qs('ts-cool-fan').value=s.coolFanRemainOnMinutes; qs('ts-differential').value=s.temperatureDifferential; qs('ts-heat-runtime').value=s.heatMinimumRuntimeMinutes; qs('ts-cool-runtime').value=s.coolMinimumRuntimeMinutes;
  qs('ts-room-mode').value=s.roomTempControlMode||'internal'; qs('ts-heat-mode').value=s.heatControlMode||'internal'; qs('ts-cool-mode').value=s.coolControlMode||'internal'; qs('ts-fan-mode').value=s.fanControlMode||'internal'; qs('ts-room-entity').value=s.currentTempEntityId||''; qs('ts-heat-entity').value=s.externalHeatEntityId||''; qs('ts-cool-entity').value=s.externalCoolEntityId||''; qs('ts-fan-entity').value=s.externalFanEntityId||''; qs('ts-outdoor-entity').value=s.outdoorTempEntityId||''; window.doorIds=[...(s.doorEntityIds|| (s.doorEntityId?[s.doorEntityId]:[]))];renderDoorRows();qs('ts-door-delay').value=s.doorPauseDurationMinutes;qs('ts-door-limit').value=s.doorMaxResumesPerHour??0; qs('ts-disarm-code').value=s.disarmCode||''; window.loadedAlarmCode=qs('ts-disarm-code').value; window.loadedAlarmEntity=s.alarmEntityId||''; const alarmSelect=qs('ts-alarm-entity'); const alarmChoices=[new Option('Select alarm entity','')]; for(const item of (e.alarms||[])){{alarmChoices.push(new Option((item.name||item.entityId)+' — '+item.entityId,item.entityId));}} if(window.loadedAlarmEntity&&!alarmChoices.some(x=>x.value===window.loadedAlarmEntity))alarmChoices.push(new Option(window.loadedAlarmEntity,window.loadedAlarmEntity)); alarmSelect.replaceChildren(...alarmChoices);alarmSelect.value=window.loadedAlarmEntity; qs('ts-settings-code').value=s.settingsCode||''; window.loadedSettingsCode=qs('ts-settings-code').value;
  qs('ts-family-url').value=s.familyCenterUrl||''; qs('ts-family-key').value=''; qs('ts-family-display-scale').value=s.familyCenterDisplayScalePercent||100; qs('ts-family-clear-key').checked=false; qs('ts-family-key-status').textContent=s.familyCenterApiKeyConfigured?'API key is saved. Leave this blank to keep it.':'No API key is saved yet.';
  fillDatalist('temperature-entities',e.temperature||[]); fillDatalist('outdoor-entities',e.outdoor||[]); fillDatalist('air-control-entities',e.airControls||[]); fillDatalist('door-entities',e.doors||[]); fillMulti('ts-auto-away-people',e.people||[],s.autoAwayPersonIds); fillMulti('ts-tracked-people',e.people||[],s.trackedPersonIds); fillMulti('ts-sync',e.syncThermostats||[],s.syncThermostatIds); fillHouseSync(e.syncThermostats||[]);

  const sensor=s.temperatureSensors||{{}};qs('ts-sensor-primary').value=String(sensor.primarySensor||2);qs('ts-sensor1-offset').value=sensor.sensor1OffsetF;qs('ts-sensor2-offset').value=sensor.sensor2OffsetF;qs('ts-sensor-delta').value=sensor.maxDisagreementF;qs('ts-sensor-jump').value=sensor.maxJumpF;renderSensorTelemetry(telemetry||{{}});
  const display=s.displaySettings||{{}};qs('ts-display-theme').value=display.theme==='original'?'original':'glassy';qs('glass-portal-theme').media=display.theme==='original'?'not all':'all';qs('ts-screen-inactivity').checked=!!display.inactivityAutoOffEnabled;qs('ts-screen-inactivity-min').value=display.inactivityAutoOffMinutes;qs('ts-screen-motion-sleep').checked=!!display.motionAutoSleepEnabled;qs('ts-screen-motion-sleep-min').value=display.motionAutoSleepMinutes;qs('ts-screen-motion-wake').checked=!!display.motionAutoWakeEnabled;qs('ts-screen-step').value=String(display.timeoutAdjustmentStepMinutes||1);qs('ts-brightness-normal').value=display.brightnessNormalPercent;qs('ts-brightness-time-enabled').checked=!!display.brightnessTimeEnabled;qs('ts-brightness-start').value=display.brightnessTimeStart||'22:00';qs('ts-brightness-end').value=display.brightnessTimeEnd||'07:00';qs('ts-brightness-time-percent').value=display.brightnessTimePercent;window.brightnessRules=JSON.parse(JSON.stringify(display.brightnessEntityRules||[]));renderBrightnessRules();
  setAudioForm(s.audioSettings||{{}});
}}
async function loadThermostatSettings() {{ try{{setBox(qs('ts-status'),'Loading current thermostat settings...','muted');setBox(qs('audio-status'),'Loading Audio Settings...','muted'); const response=await fetch('/api/settings/web?fresh='+Date.now(),{{cache:'no-store',headers:{{'Accept':'application/json','Cache-Control':'no-cache'}}}}); const data=await response.json().catch(()=>({{}})); if(!response.ok||!data.ok)throw new Error(data.error||'Could not load settings.'); window.lastThermostatEntities=data.entities||{{}}; setThermostatForm(data.settings||{{}},window.lastThermostatEntities,data.temperatureTelemetry||{{}}); window.thermostatSettingsLoaded=true; const warning=(data.warnings||[]).join('\\n'); const msg=warning||'Current values loaded. Changes are not applied until Save is pressed.';setBox(qs('ts-status'),msg,warning?'muted':'ok');setBox(qs('audio-status'),msg,warning?'muted':'ok');}}catch(err){{setBox(qs('ts-status'),err.message||String(err),'bad');setBox(qs('audio-status'),err.message||String(err),'bad');}} }}
function thermostatPayload() {{ return {{settings:{{ name:value('ts-name').trim(),fan:value('ts-fan'),kidMode:qs('ts-kid-mode').checked,screenOrientation:value('ts-orientation'),awayHeat:numberValue('ts-away-heat'),awayCool:numberValue('ts-away-cool'),intimacyHoldEnabled:qs('ts-intimacy-enabled').checked,intimacyHoldTargetTemp:numberValue('ts-intimacy-temp'),autoAwayPersonIds:selectedValues('ts-auto-away-people'),coolMin:numberValue('ts-cool-min'),coolMax:numberValue('ts-cool-max'),heatMin:numberValue('ts-heat-min'),heatMax:numberValue('ts-heat-max'),safetyLow:numberValue('ts-safety-low'),safetyHigh:numberValue('ts-safety-high'),autoCoolOutdoorTarget:numberValue('ts-cool-switch'),autoHeatOutdoorTarget:numberValue('ts-heat-switch'),heatLocked:qs('ts-heat-lock').checked,coolLocked:qs('ts-cool-lock').checked,autoChangeoverHours:numberValue('ts-auto-delay'),manualChangeoverMinutes:numberValue('ts-manual-delay'),coolFanRemainOnMinutes:numberValue('ts-cool-fan'),temperatureDifferential:numberValue('ts-differential'),heatMinimumRuntimeMinutes:numberValue('ts-heat-runtime'),coolMinimumRuntimeMinutes:numberValue('ts-cool-runtime'),roomTempControlMode:value('ts-room-mode'),heatControlMode:value('ts-heat-mode'),coolControlMode:value('ts-cool-mode'),fanControlMode:value('ts-fan-mode'),currentTempEntityId:value('ts-room-entity').trim(),externalHeatEntityId:value('ts-heat-entity').trim(),externalCoolEntityId:value('ts-cool-entity').trim(),externalFanEntityId:value('ts-fan-entity').trim(),outdoorTempEntityId:value('ts-outdoor-entity').trim(),syncThermostatIds:selectedValues('ts-sync'),trackedPersonIds:selectedValues('ts-tracked-people'),doorEntityIds:(window.doorIds||[]).map(x=>x.trim()).filter(Boolean),doorMaxResumesPerHour:numberValue('ts-door-limit'),doorPauseDurationMinutes:numberValue('ts-door-delay'),familyCenterUrl:value('ts-family-url').trim(),familyCenterApiKey:value('ts-family-key').trim(),familyCenterDisplayScalePercent:numberValue('ts-family-display-scale'),familyCenterClearApiKey:qs('ts-family-clear-key').checked,temperatureSensors:{{primarySensor:Number(value('ts-sensor-primary')),sensor1OffsetF:numberValue('ts-sensor1-offset'),sensor2OffsetF:numberValue('ts-sensor2-offset'),maxDisagreementF:numberValue('ts-sensor-delta'),maxJumpF:numberValue('ts-sensor-jump')}},displaySettings:{{theme:value('ts-display-theme'),inactivityAutoOffEnabled:qs('ts-screen-inactivity').checked,inactivityAutoOffMinutes:numberValue('ts-screen-inactivity-min'),motionAutoSleepEnabled:qs('ts-screen-motion-sleep').checked,motionAutoSleepMinutes:numberValue('ts-screen-motion-sleep-min'),motionAutoWakeEnabled:qs('ts-screen-motion-wake').checked,timeoutAdjustmentStepMinutes:Number(value('ts-screen-step')),brightnessNormalPercent:numberValue('ts-brightness-normal'),brightnessTimeEnabled:qs('ts-brightness-time-enabled').checked,brightnessTimeStart:value('ts-brightness-start'),brightnessTimeEnd:value('ts-brightness-end'),brightnessTimePercent:numberValue('ts-brightness-time-percent'),brightnessEntityRules:window.brightnessRules}},audioSettings:readAudioSettings(),alarmEntityId:value('ts-alarm-entity'),alarmEntityChanged:value('ts-alarm-entity')!==window.loadedAlarmEntity,alarmCodeChanged:value('ts-disarm-code').trim()!==window.loadedAlarmCode,disarmCode:value('ts-disarm-code').trim(),settingsCode:value('ts-settings-code').trim(),settingsCodeChanged:value('ts-settings-code').trim()!==window.loadedSettingsCode,previousSettingsCode:window.loadedSettingsCode}} }}; }}
async function saveAllSettings(source) {{ const button=qs(source==='audio'?'audio-save':'ts-save');const other=qs(source==='audio'?'ts-save':'audio-save');try{{button.disabled=true;other.disabled=true;setBox(qs('ts-status'),'Validating and saving thermostat, screen, sensor and audio settings...','muted');setBox(qs('audio-status'),'Validating and saving Audio Settings...','muted');const response=await fetch('/api/settings/web',{{method:'POST',cache:'no-store',headers:{{'Accept':'application/json','Content-Type':'application/json','Cache-Control':'no-cache'}},body:JSON.stringify(thermostatPayload())}});const data=await response.json().catch(()=>({{}}));if(!response.ok||!data.ok)throw new Error(data.error||'Could not save settings.');const verifyResponse=await fetch('/api/settings/web?fresh='+Date.now(),{{cache:'no-store',headers:{{'Accept':'application/json','Cache-Control':'no-cache'}}}});const verify=await verifyResponse.json().catch(()=>({{}}));if(!verifyResponse.ok||!verify.ok)throw new Error(verify.error||'Settings were saved, but the saved values could not be verified.');window.lastThermostatEntities=verify.entities||window.lastThermostatEntities||{{}};setThermostatForm(verify.settings||data.settings||{{}},window.lastThermostatEntities,verify.temperatureTelemetry||data.temperatureTelemetry||{{}});window.thermostatSettingsLoaded=true;const warning=[...(data.warnings||[]),...(verify.warnings||[])].filter((item,index,items)=>item&&items.indexOf(item)===index).join('\\n');const msg=(data.message||'Settings saved.')+(warning?'\\n'+warning:'');setBox(qs('ts-status'),msg,warning?'muted':'ok');setBox(qs('audio-status'),msg,warning?'muted':'ok');}}catch(err){{setBox(qs('ts-status'),err.message||String(err),'bad');setBox(qs('audio-status'),err.message||String(err),'bad');}}finally{{button.disabled=false;other.disabled=false;}} }}
qs('ts-save').addEventListener('click',()=>saveAllSettings('thermostat'));qs('audio-save').addEventListener('click',()=>saveAllSettings('audio'));
qs('ts-reload').addEventListener('click',()=>{{window.thermostatSettingsLoaded=false;loadThermostatSettings();}});qs('audio-reload').addEventListener('click',()=>{{window.thermostatSettingsLoaded=false;loadThermostatSettings();}});

qs('ts-brightness-add').addEventListener('click',addBrightnessRule);qs('audio-group-add').addEventListener('click',addAudioGroup);
qs('ts-house-sync-run').addEventListener('click',async()=>{{const select=qs('ts-house-sync-source');const panelUrl=select.value.trim();if(!panelUrl){{setBox(qs('ts-house-sync-status'),'Choose another IHA thermostat first.','bad');return;}}const option=select.selectedOptions&&select.selectedOptions[0];const sourceName=option&&option.dataset?option.dataset.name:'';try{{qs('ts-house-sync-run').disabled=true;setBox(qs('ts-house-sync-status'),'Copying Blinds, Lights, Room, and Camera setup...','muted');const response=await fetch('/api/settings/house-sync',{{method:'POST',headers:{{'Accept':'application/json','Content-Type':'application/json'}},body:JSON.stringify({{panelUrl:panelUrl,sourceName:sourceName}})}});const data=await response.json().catch(()=>({{}}));if(!response.ok||!data.ok)throw new Error(data.error||'House Sync failed.');setBox(qs('ts-house-sync-status'),data.message||'House Sync complete.','ok');}}catch(err){{setBox(qs('ts-house-sync-status'),err.message||String(err),'bad');}}finally{{qs('ts-house-sync-run').disabled=false;}}}});

qs('va-volume').addEventListener('input',()=>{{qs('va-volume-value').textContent=qs('va-volume').value+'%';}});
function knowledgeValue(item) {{ if(!item.available)return 'Unavailable'; const value=Number(item.value); const shown=Number.isFinite(value)?(Math.abs(value-Math.round(value))<0.05?String(Math.round(value)):value.toFixed(1)):String(item.value); return shown+(item.unit?' '+item.unit:''); }}
function renderJarvisProfile(data) {{
  const profile=data&&data.profile||{{}};
  qs('va-routing-mode').value=profile.routing_mode||'hybrid';
  qs('va-local-agent').value=profile.local_agent_id||'conversation.home_assistant';
  qs('va-cloud-agent').value=profile.cloud_agent_id||'';
  qs('va-address').value=profile.address||'sir';
  qs('va-humor').value=String(Number.isFinite(Number(profile.humor_level))?Number(profile.humor_level):1);
  qs('va-use-title').checked=profile.use_title!==false;
}}
function renderJarvisKnowledge(data) {{
  renderJarvisProfile(data);
  const box=qs('va-knowledge-list'); const knowledge=data&&data.knowledge||{{}}; const items=Array.isArray(knowledge.items)?knowledge.items:[];
  const entities=Array.isArray(data&&data.temperatureEntities)?data.temperatureEntities:[];
  qs('va-temperature-entities').replaceChildren(...entities.map(item=>{{const option=document.createElement('option');option.value=item.entityId;option.label=(item.name||item.entityId)+(item.attribute?' — '+item.attribute:'');return option;}}));
  if(!items.length){{box.innerHTML='<div class="muted">No shared temperature sources are saved yet.</div>';return;}}
  box.replaceChildren(...items.map(item=>{{
    const row=document.createElement('div');row.className='knowledge-item';
    const detail=document.createElement('div');
    const title=document.createElement('div');title.className='knowledge-title';title.textContent=item.display_name||item.key;
    const source=document.createElement('div');source.className='knowledge-source';source.textContent=(item.source_name||item.entity_id)+' — '+item.entity_id+(item.attribute?' / '+item.attribute:' / state');
    const live=document.createElement('div');live.className='knowledge-value';live.textContent=knowledgeValue(item)+(item.inside?' · Inside':' · Outside');
    detail.append(title,source,live);
    const remove=document.createElement('button');remove.type='button';remove.textContent='Forget';remove.addEventListener('click',()=>forgetJarvisKnowledge(item.key,item.display_name||item.key));
    row.append(detail,remove);return row;
  }}));
}}
async function loadJarvisKnowledge() {{ try{{setBox(qs('va-knowledge-status'),'Loading the shared Home Assistant knowledge file...','muted');setBox(qs('va-profile-status'),'Loading shared routing and personality...','muted');const response=await fetch('/api/assistant/knowledge');const data=await response.json().catch(()=>({{}}));if(!response.ok||!data.ok)throw new Error(data.error||'Could not load shared JARVIS settings.');renderJarvisKnowledge(data);window.jarvisKnowledgeLoaded=true;setBox(qs('va-knowledge-status'),'Shared sources loaded from Home Assistant. Every IHA screen uses this same data.','ok');setBox(qs('va-profile-status'),'Shared behavior loaded from Home Assistant.','ok');}}catch(err){{setBox(qs('va-knowledge-status'),err.message||String(err),'bad');setBox(qs('va-profile-status'),err.message||String(err),'bad');}} }}
async function saveJarvisProfile() {{
  try{{
    qs('va-profile-save').disabled=true;setBox(qs('va-profile-status'),'Saving shared routing, speech policy, and personality...','muted');
    const payload={{action:'profile',routingMode:value('va-routing-mode'),localAgentId:value('va-local-agent').trim()||'conversation.home_assistant',cloudAgentId:value('va-cloud-agent').trim(),ttsPolicy:'premium_only',localTtsEntityId:'',address:value('va-address').trim()||'sir',humorLevel:Number(value('va-humor')||1),useTitle:qs('va-use-title').checked}};
    const response=await fetch('/api/assistant/knowledge',{{method:'POST',headers:{{'Accept':'application/json','Content-Type':'application/json'}},body:JSON.stringify(payload)}});const data=await response.json().catch(()=>({{}}));
    if(!response.ok||!data.ok)throw new Error(data.error||'Could not save shared JARVIS behavior.');renderJarvisKnowledge(data);window.jarvisKnowledgeLoaded=true;setBox(qs('va-profile-status'),data.message||'Shared JARVIS behavior saved.','ok');
  }}catch(err){{setBox(qs('va-profile-status'),err.message||String(err),'bad');}}finally{{qs('va-profile-save').disabled=false;}}
}}
async function saveJarvisKnowledge() {{ const displayName=value('va-knowledge-name').trim();const entityId=value('va-knowledge-entity').trim();if(!displayName||!entityId){{setBox(qs('va-knowledge-status'),'Enter a knowledge name and select a Home Assistant entity.','bad');return;}}try{{qs('va-knowledge-save').disabled=true;setBox(qs('va-knowledge-status'),'Saving the shared source in Home Assistant...','muted');const response=await fetch('/api/assistant/knowledge',{{method:'POST',headers:{{'Accept':'application/json','Content-Type':'application/json'}},body:JSON.stringify({{action:'remember',displayName,entityId,attribute:value('va-knowledge-attribute').trim(),inside:value('va-knowledge-inside')==='true'}})}});const data=await response.json().catch(()=>({{}}));if(!response.ok||!data.ok)throw new Error(data.error||'Could not save shared knowledge.');renderJarvisKnowledge(data);window.jarvisKnowledgeLoaded=true;qs('va-knowledge-name').value='';qs('va-knowledge-entity').value='';qs('va-knowledge-attribute').value='';setBox(qs('va-knowledge-status'),data.message||'Shared source saved.','ok');}}catch(err){{setBox(qs('va-knowledge-status'),err.message||String(err),'bad');}}finally{{qs('va-knowledge-save').disabled=false;}} }}
async function forgetJarvisKnowledge(key,label) {{ if(!confirm('Forget the shared source for '+label+' on every IHA screen?'))return;try{{setBox(qs('va-knowledge-status'),'Removing the shared source...','muted');const response=await fetch('/api/assistant/knowledge',{{method:'POST',headers:{{'Accept':'application/json','Content-Type':'application/json'}},body:JSON.stringify({{action:'forget',key}})}});const data=await response.json().catch(()=>({{}}));if(!response.ok||!data.ok)throw new Error(data.error||'Could not remove shared knowledge.');renderJarvisKnowledge(data);setBox(qs('va-knowledge-status'),data.message||'Shared source removed.','ok');}}catch(err){{setBox(qs('va-knowledge-status'),err.message||String(err),'bad');}} }}
qs('va-knowledge-name').addEventListener('input',()=>{{const label=value('va-knowledge-name').toLowerCase();if(/\b(outside|outdoor|exterior)\b/.test(label))qs('va-knowledge-inside').value='false';}});
qs('va-profile-save').addEventListener('click',saveJarvisProfile);qs('va-knowledge-save').addEventListener('click',saveJarvisKnowledge);qs('va-knowledge-reload').addEventListener('click',()=>{{window.jarvisKnowledgeLoaded=false;loadJarvisKnowledge();}});
function assistantPayload() {{ return {{enabled:qs('va-enabled').checked,speak:qs('va-speak').checked,funMode:qs('va-fun').checked,playfulReplies:qs('va-playful').checked,continueConversation:qs('va-continue').checked,showResponseText:qs('va-show-text').checked,agentId:value('va-agent').trim(),ttsEntityId:value('va-tts').trim()||'tts.home_assistant_cloud',ttsMode:'home_assistant',localTtsVoice:'',haCloudTtsVoice:value('va-ha-cloud-voice').trim()||'JennyNeural',mediaPlayerId:value('va-media').trim(),language:value('va-language').trim()||'en-US',responseHoldSeconds:Number(value('va-hold')||2),announcementVolumePercent:Number(value('va-volume')||45)}}; }}
qs('va-save').addEventListener('click',async()=>{{try{{qs('va-save').disabled=true;setBox(qs('va-status'),'Saving JARVIS settings...','muted');const response=await fetch('/api/assistant/config',{{method:'POST',headers:{{'Accept':'application/json','Content-Type':'application/json'}},body:JSON.stringify(assistantPayload())}});const data=await response.json().catch(()=>({{}}));if(!response.ok||!data.ok)throw new Error(data.error||'Could not save JARVIS settings.');setBox(qs('va-status'),data.message||'JARVIS settings saved.','ok');}}catch(err){{setBox(qs('va-status'),err.message||String(err),'bad');}}finally{{qs('va-save').disabled=false;}}}});
qs('va-test').addEventListener('click',async()=>{{const text=value('va-test-text').trim();if(!text){{setBox(qs('va-status'),'Enter a test command first.','bad');return;}}try{{qs('va-test').disabled=true;setBox(qs('va-status'),'Running display-only command test...','muted');const response=await fetch('/api/assistant/process',{{method:'POST',headers:{{'Accept':'application/json','Content-Type':'application/json'}},body:JSON.stringify({{text,speak:false}})}});const data=await response.json().catch(()=>({{}}));if(!response.ok||!data.ok)throw new Error(data.error||'Assistant test failed.');const route='\\nRoute: '+(data.route||'unknown')+'.';const suffix='\\nDisplay-only test complete. Use iha.ask_jarvis or iha.jarvis_announcement to test Home Assistant audio.';setBox(qs('va-status'),'JARVIS: '+data.response+route+suffix,'ok');}}catch(err){{setBox(qs('va-status'),err.message||String(err),'bad');}}finally{{qs('va-test').disabled=false;}}}});
</script>
</body></html>"""



def _web_portal_local_request(handler) -> bool:
    """Limit the browser surface to the panel's local network and actual host.

    Host validation also prevents arbitrary attacker-controlled domains from
    being rebound to the panel. The existing HA switch sends direct LAN API
    calls without a browser Origin and remains supported.
    """
    if not _request_client_is_private_network(handler):
        return False
    host = str(handler.headers.get("Host") or "").strip()
    try:
        parsed = urlparse("http://" + host)
        hostname = (parsed.hostname or "").lower().rstrip(".")
        if not hostname or parsed.username or parsed.password or parsed.path or parsed.query or parsed.fragment:
            return False
        port = parsed.port
        try:
            address = ipaddress.ip_address(hostname)
            if not (address.is_private or address.is_link_local or address.is_loopback):
                return False
        except ValueError:
            local = _local_host_name().lower().rstrip(".")
            if hostname not in {local, local.split(".")[0], local.split(".")[0] + ".local", "localhost"}:
                return False
        origin = handler.headers.get("Origin")
        if origin:
            source = urlparse(origin)
            if (source.scheme != "http" or (source.hostname or "").lower().rstrip(".") != hostname
                    or (source.port or 80) != (port or 80)):
                return False
    except (ValueError, TypeError):
        return False
    if handler.headers.get("Sec-Fetch-Site", "").lower() in {"cross-site", "same-site"}:
        return (getattr(handler, "command", "") == "GET" and handler.headers.get("Sec-Fetch-Mode") == "navigate"
                and handler.headers.get("Sec-Fetch-Dest") == "document" and not origin
                and urlparse(getattr(handler, "path", "/")).path in {"/", "/config", "/config-transfer", "/config-backup", "/config/web-settings"})
    return True


def _mirror_authorized(handler, *, touch=False) -> bool:
    if not _web_portal_local_request(handler):
        return False
    supplied = str(handler.headers.get("X-Thermostat-Portal") or "")
    with _CONFIG_WEB_PORTAL_LOCK:
        if not _config_web_portal_active(touch=False) or not _CONFIG_WEB_PORTAL_TOKEN:
            return False
        if not supplied.isascii() or not secrets.compare_digest(supplied, _CONFIG_WEB_PORTAL_TOKEN):
            return False
        return _config_web_portal_active(touch=touch)


def _mirror_summary(server_port=None) -> dict:
    system = _system_info_payload(server_port)
    record = _panel_config_payload()
    updated = record.get("updatedAt")
    return {
        "name": system.get("thermostatName") or system.get("name"),
        "address": system.get("address"), "version": system.get("version"),
        "host": system.get("host"), "uptime": system.get("uptime"),
        "thermal": system.get("thermal"), "configVersion": record.get("version"),
        "theme": _settings_display_current(record.get("config") or {})["theme"],
        "updatedAt": updated, "portal": _config_web_portal_status_payload(server_port),
        "photoFrameEnabled": _photo_feature_settings()["enabled"],
    }


def _config_transfer_html(server_port=None) -> str:
    with _CONFIG_WEB_PORTAL_LOCK:
        token = _CONFIG_WEB_PORTAL_TOKEN
    initial = {"summary": _mirror_summary(server_port), "token": token,
               "clientId": secrets.token_urlsafe(18)}
    return web_mirror.render(initial, ROOT / "web_ui" / "panel.html")


def _excel_native_context(page):
    if not isinstance(page, str) or page not in excel_config.PROFILES:
        raise excel_config.WorkbookError("Choose Blinds, Lights or Room on the live touchscreen.")
    meta, _ = web_mirror.native_request({"op": "excel-context"})
    if not meta.get("ok") or meta.get("excelSection") != page:
        raise excel_config.WorkbookError("Return the unlocked, awake touchscreen to the matching main page and close any open settings.")


def _excel_credentials(config):
    ha = ((config.get("integrations") or {}).get("homeAssistant") or {})
    return str(ha.get("url") or "").strip(), str(ha.get("token") or "").strip()


def _excel_catalog(config, page):
    url, token = _excel_credentials(config)
    if not url or not token:
        raise excel_config.WorkbookError("Home Assistant is not configured. New entity assignments require a live catalog.")
    try:
        return _fetch_ha_entities(url, token, sorted(excel_config.PROFILES[page][4]))
    except Exception:
        raise excel_config.WorkbookError("Home Assistant is unavailable. New or changed entity assignments cannot be validated right now.") from None


def _excel_saved_config():
    config = _read_panel_config_record().get("config")
    if not isinstance(config, dict):
        raise excel_config.WorkbookError("Saved panel configuration is unavailable. Complete panel setup first.")
    return config


def _excel_preview_token(handler, page, raw):
    identity = json.dumps([page, hashlib.sha256(raw).hexdigest(),
                           handler.headers.get("X-Panel-Client", ""),
                           handler.headers.get("X-Thermostat-Portal", "")], separators=(",", ":"))
    return hmac.new(_EXCEL_PREVIEW_KEY, identity.encode("utf-8"), hashlib.sha256).hexdigest()


def _web_excel_download(handler):
    page = handler.headers.get("X-Panel-Section")
    try:
        _excel_native_context(page)
        config = _excel_saved_config()
        try:
            catalog = _excel_catalog(config, page)
            available = True
        except excel_config.WorkbookError:
            catalog, available = [], False
        data = excel_config.export_workbook(config, page, _stable_panel_serial(), catalog, available)
        _excel_native_context(page)
    except (excel_config.WorkbookError, RuntimeError) as exc:
        return _json(handler, 400, {"ok": False, "error": str(exc)})
    except Exception:
        return _json(handler, 500, {"ok": False, "error": "Unable to create the Excel workbook."})
    if not _mirror_authorized(handler, touch=True):
        return _json(handler, 403, {"ok": False, "error": "Web UI is closed."})
    handler.send_response(200)
    handler.send_header("Content-Type", "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
    handler.send_header("Content-Disposition", f'attachment; filename="smart-thermostat-{page.lower()}.xlsx"')
    handler.send_header("Content-Length", str(len(data)))
    handler.send_header("Cache-Control", "no-store")
    handler.send_header("X-Content-Type-Options", "nosniff")
    handler.send_header("Connection", "close")
    handler.end_headers()
    handler.close_connection = True
    try:
        handler.wfile.write(data)
    except (BrokenPipeError, ConnectionResetError):
        pass


def _web_excel_post(handler, apply):
    result = None
    acquired = started = False
    restore_id = secrets.token_urlsafe(18)
    try:
        length = int(handler.headers.get("Content-Length", "0"))
        limit = ((excel_config.MAX_BYTES + 2) // 3) * 4 + 8192
        if handler.headers.get_content_type() != "application/json" or not 0 < length <= limit:
            raise excel_config.WorkbookError("Invalid request or workbook exceeds 4 MB.")
        handler.connection.settimeout(30)
        body = handler.rfile.read(length)
        if len(body) != length:
            raise excel_config.WorkbookError("Incomplete upload.")
        payload = json.loads(body)
        if not isinstance(payload, dict):
            raise excel_config.WorkbookError("Invalid upload.")
        page = payload.get("section")
        _excel_native_context(page)
        if not re.fullmatch(r"[A-Za-z0-9_-]{12,80}", handler.headers.get("X-Panel-Client", "")):
            raise excel_config.WorkbookError("Invalid browser session.")
        if not _verify_settings_pin(payload).get("valid"):
            raise excel_config.WorkbookError("Incorrect Settings PIN.")
        try:
            raw = base64.b64decode(payload.get("workbook", ""), validate=True)
        except (ValueError, TypeError):
            raise excel_config.WorkbookError("Invalid Excel file encoding.") from None
        base, rows = excel_config.parse_workbook(raw, page, _stable_panel_serial())
        signature = _excel_preview_token(handler, page, raw)
        if apply:
            supplied = payload.get("previewToken")
            if not isinstance(supplied, str) or not re.fullmatch(r"[0-9a-f]{64}", supplied) or not secrets.compare_digest(supplied, signature):
                raise excel_config.WorkbookError("Validate this exact workbook before applying changes.")
        config = _excel_saved_config()
        credentials = _excel_credentials(config)
        catalog = None

        def lookup(eid):
            nonlocal catalog
            if catalog is None:
                catalog = {item["entityId"]: item for item in _excel_catalog(config, page) if item.get("entityId")}
            return catalog.get(eid)

        section, preview = excel_config.plan_import(config, page, base, rows, lookup)
        _excel_native_context(page)
        if not _mirror_authorized(handler, touch=True):
            return _json(handler, 403, {"ok": False, "error": "Web UI is closed."})
        if not apply:
            return _json(handler, 200, {"ok": True, "preview": preview, "previewToken": signature})
        if not preview["changed"]:
            return _json(handler, 200, {"ok": True, "message": "No changes to save."})
        acquired = _WEB_MIRROR_RESTORE_LOCK.acquire(blocking=False)
        if not acquired:
            return _json(handler, 409, {"ok": False, "error": "Another configuration update is in progress."})
        with _CONFIG_WEB_PORTAL_LOCK:
            if not _mirror_authorized(handler, touch=True):
                return _json(handler, 403, {"ok": False, "error": "Web UI is closed."})
            begin, _ = web_mirror.native_request({"op": "restore-begin", "restoreId": restore_id, "section": page})
            if not begin.get("ok"):
                raise excel_config.WorkbookError(begin.get("error", "Touchscreen is busy. Retry shortly."))
            started = True
        with _PANEL_CONFIG_LOCK:
            if not _verify_settings_pin(payload).get("valid"):
                raise excel_config.WorkbookError("Settings PIN changed. Validate the workbook again.")
            latest = _excel_saved_config()
            if _excel_credentials(latest) != credentials:
                raise excel_config.WorkbookError("Home Assistant configuration changed. Validate the workbook again.")
            section, preview = excel_config.plan_import(latest, page, base, rows, lookup)
            if preview["changed"]:
                candidate = dict(latest)
                candidate[excel_config.PROFILES[page][0]] = section
                _write_panel_config_record(candidate)
            result = {"ok": True, "message": f"{page} configuration verified and saved."}
    except excel_config.WorkbookError as exc:
        result = {"ok": False, "error": str(exc)}
    except (ValueError, TypeError, OSError):
        result = {"ok": False, "error": "Invalid or incomplete Excel upload. No Excel changes were applied."}
    except Exception:
        result = {"ok": False, "error": "Excel operation could not be completed. Check the panel before retrying."}
    finally:
        if started:
            try:
                done, _ = web_mirror.native_request({"op": "restore-finish", "restoreId": restore_id})
                requested = bool(done.get("ok"))
            except Exception:
                requested = False
            if result and result.get("ok"):
                result["panelReloadRequested"] = requested
                result["message"] += (" The touchscreen is reloading." if requested else
                                      " The touchscreen could not be notified; restart the native service before editing.")
        if acquired:
            _WEB_MIRROR_RESTORE_LOCK.release()
    return _json(handler, 200 if result.get("ok") else 400, result)


def _camera_context():
    """Read saved assignments/credentials once per atomic config revision.
    Avoid parsing the full panel JSON for every 1 Hz camera request.
    """
    global _CAMERA_CONTEXT_SIGNATURE, _CAMERA_CONTEXT_CACHE
    def signature(path):
        try:
            stat = path.stat()
            return (str(path), stat.st_ino, stat.st_mtime_ns, stat.st_size)
        except OSError:
            return (str(path), None)
    with _CAMERA_CONTEXT_LOCK:
        revision = (signature(PANEL_CONFIG_FILE), signature(PANEL_CONFIG_BACKUP_FILE))
        if revision != _CAMERA_CONTEXT_SIGNATURE or _CAMERA_CONTEXT_CACHE is None:
            config = _read_panel_config_record().get("config") or {}
            ha = (config.get("integrations") or {}).get("homeAssistant") or {}
            _CAMERA_CONTEXT_CACHE = (camera_config.get(config), str(ha.get("url") or "").strip(), str(ha.get("token") or "").strip())
            _CAMERA_CONTEXT_SIGNATURE = revision
        return _CAMERA_CONTEXT_CACHE



def _camera_trigger_states(settings, url, token):
    if not (settings["enabled"] and settings["triggerEnabled"]):
        return {}
    ids = [x["entityId"] for x in settings["triggers"]]
    if not ids:
        return {}
    # A single small read-only HA template request for every configured entry.
    # IDs are validated by camera_config; no user-authored template is executed.
    template = ("{% set ns = namespace(result=[]) %}{% for eid in " + json.dumps(ids)
                + " %}{% set ns.result = ns.result + [[eid, states(eid)]] %}{% endfor %}{{ dict(ns.result) | to_json }}")
    result = _ha_json_request(url, token, "POST", "/api/template", {"template": template}, timeout=3)
    if not isinstance(result, dict) or any(eid not in result for eid in ids):
        raise RuntimeError("Camera trigger states unavailable.")
    return {eid: str(result[eid])[:100] for eid in ids}


def _camera_friendly_names(settings, url, token):
    ids = sorted(camera_config.allowed_ids(settings))
    if not ids:
        return {}
    # Fetch all assigned friendly names in one small read-only HA call.
    template = ("{% set ns = namespace(result=[]) %}{% for eid in " + json.dumps(ids)
                + " %}{% set ns.result = ns.result + [[eid, state_attr(eid, 'friendly_name')]] %}"
                "{% endfor %}{{ dict(ns.result) | to_json }}")
    result = _ha_json_request(url, token, "POST", "/api/template", {"template": template}, timeout=3)
    if not isinstance(result, dict):
        raise RuntimeError("Camera names unavailable.")
    return {eid: name.strip()[:120] for eid, name in result.items()
            if eid in ids and isinstance(name, str) and name.strip()}


def _serve_camera_image(handler, query):
    if not _request_client_is_loopback(handler):
        return _json(handler, 403, {"ok": False})
    eid = (query.get("entity_id") or [""])[0]
    settings, url, token = _camera_context()
    if eid not in camera_config.allowed_ids(settings):
        return _json(handler, 403, {"ok": False, "error": "Camera not assigned or disabled."})
    try:
        raw, kind = camera_backend.snapshot(_normalize_ha_url(url), token, eid)
    except Exception:
        return _json(handler, 502, {"ok": False, "error": "Camera unavailable; retrying."})
    handler.send_response(200)
    handler.send_header("Content-Type", kind)
    handler.send_header("Cache-Control", "no-store")
    handler.send_header("Content-Length", str(len(raw)))
    handler.send_header("Connection", "close")
    handler.end_headers()
    handler.close_connection = True
    try:
        handler.wfile.write(raw)
    except (BrokenPipeError, ConnectionResetError):
        pass


def _photo_feature_settings():
    try:
        return _PHOTO_STORE.snapshot()["settings"]
    except Exception:
        return dict(photo_frame.DEFAULT_SETTINGS)


def _photo_name():
    return str((_read_thermostat_record().get("thermostat") or {}).get("name") or "IHA Thermostat")


def _photo_pin():
    # Read exactly the same saved Settings PIN used by Comfort Setup.
    record = _read_panel_config_record()
    config = record.get("config")
    if not isinstance(config, dict):
        return "3762" if not PANEL_CONFIG_FILE.exists() and not PANEL_CONFIG_BACKUP_FILE.exists() else ""
    code = str((config.get("security") or {}).get("settingsCode") or "")
    return code if re.fullmatch(r"[0-9]{4}", code) else ""


def _photo_share_enabled(settings):
    return bool(settings["enabled"] and settings["networkShareEnabled"])


def _photo_sync_enabled(settings):
    return bool(settings["enabled"] and settings["syncEnabled"])


def _photo_share_loop():
    while not _PHOTO_SYNC_STOP.is_set():
        try:
            enabled = _photo_share_enabled(_photo_feature_settings())
            if enabled:
                _PHOTO_SHARE.reconcile(True, _photo_name(), _local_ip_address(), _photo_pin())
            else:
                _PHOTO_SHARE.reconcile(False)
        except Exception:
            # Fail closed if settings or LAN configuration cannot be read.
            try: _PHOTO_SHARE.reconcile(False)
            except Exception: pass
        _PHOTO_SHARE_WAKE.wait(5)
        _PHOTO_SHARE_WAKE.clear()


def _photo_sync_pin():
    # Use the saved Settings Access PIN silently. This is not the alarm PIN,
    # an extra sync key, or anything from Home Assistant.
    pin = _photo_pin()
    if not photo_sync.valid_pin(pin):
        raise ValueError("No valid saved Settings PIN")
    return pin


def _photo_sync_once():
    """Sync via UDP House discovery and the existing mDNS service, independently of SMB."""
    try:
        pin = _photo_sync_pin()
    except Exception:
        return "Photo sync cannot run: saved Settings PIN unavailable."
    try:
        house = _house_discover()
    except OSError:
        house = []
    peers = photo_sync.merge_peers(house, photo_sync.mdns_peers())[:16]
    if not peers:
        return "No thermostat peers discovered. Check LAN connectivity and panel versions."
    synced = conflicts = 0
    denied, disabled, older, unavailable, clock = [], [], [], [], []
    for peer in peers:
        if _PHOTO_SYNC_STOP.is_set() or not _photo_sync_enabled(_photo_feature_settings()):
            break
        name = str(peer.get("name") or peer.get("host") or "Thermostat")[:64]
        try:
            result = photo_sync.sync_peer_automatic(_PHOTO_STORE, peer, pin)
            if result == "Synced":
                synced += 1
            else:
                conflicts += 1
        except error.HTTPError as exc:
            if exc.code == 403:
                denied.append(name)
            elif exc.code == 409:
                disabled.append(name)
            elif exc.code == 404:
                older.append(name)
            else:
                unavailable.append(name)
            exc.close()
        except photo_sync.PeerClockError:
            clock.append(name)
        except Exception:
            unavailable.append(name)
    count = len(_PHOTO_STORE.snapshot()["photos"])
    art_count = len(_PHOTO_STORE.artwork.snapshot()["photos"])
    result = f"Photo sync: {synced}/{len(peers)} panels synchronized; {count} local photos, {art_count} artworks."
    # Use bounded labels instead of an ambiguous aggregate 'denied'. No
    # credentials, hashes, or private photo information are in diagnostics.
    def names(items):
        return ", ".join(items[:4]) + (f" +{len(items)-4} more" if len(items)>4 else "")
    if conflicts:
        result += " A gallery exceeds 60 images; delete images from that gallery to resolve."
    if denied:
        result += " Settings PIN authentication rejected: " + names(denied) + "."
    if disabled:
        result += " Photo Frame or Sync disabled: " + names(disabled) + "."
    if older:
        result += " Update panel software: " + names(older) + "."
    if clock:
        result += " Clock problem: " + names(clock) + "."
    if unavailable:
        result += " Unavailable/busy; retrying: " + names(unavailable) + "."
    return result


def _photo_share_change_signature():
    """Cheap RAM-file stats; changed only by successful Samba imports."""
    signature = []
    for name in ("status.changed", "artwork.changed"):
        try:
            stat = (_PHOTO_SHARE.status_dir / "import" / name).stat()
            signature.append((stat.st_ino,stat.st_mtime_ns))
        except OSError:
            signature.append(None)
    return tuple(signature)


def _wait_for_photo_sync(enabled, signature):
    deadline = time.monotonic() + (30 if enabled else 5)
    while not _PHOTO_SYNC_STOP.is_set():
        if enabled and _photo_share_change_signature() != signature:
            return
        remaining = deadline - time.monotonic()
        if remaining <= 0 or _PHOTO_SYNC_WAKE.wait(min(1,remaining) if enabled else remaining):
            return


def _photo_sync_loop():
    global _PHOTO_SYNC_STATUS
    while not _PHOTO_SYNC_STOP.is_set():
        _PHOTO_SYNC_WAKE.clear()
        enabled = _photo_sync_enabled(_photo_feature_settings())
        signature = _photo_share_change_signature() if enabled else None
        if not enabled:
            _PHOTO_SYNC_STATUS = "Photo sync is disabled"
        else:
            _PHOTO_SYNC_STATUS = "Checking other thermostats for photos…"
            try:
                _PHOTO_SYNC_STATUS = _photo_sync_once()
            except Exception:
                _PHOTO_SYNC_STATUS = "Photo sync could not finish; retrying. Check local library and network."
        _wait_for_photo_sync(enabled, signature)



def _photo_save_local_settings(payload):
    value = _PHOTO_STORE.save_settings(payload)
    _PHOTO_SHARE_WAKE.set()
    _PHOTO_SYNC_WAKE.set()
    return value


def _photo_frame_payload(value=None):
    value = value if value is not None else _PHOTO_STORE.snapshot()
    # Tombstones are internal; no photo or PIN credentials are exposed in status.
    settings = value["settings"]
    return {"ok": True, "settings": settings, "photos": value["photos"], "revision": value["revision"],
            "artwork": _PHOTO_STORE.artwork.snapshot()["photos"], "maxPhotos": photo_frame.MAX_PHOTOS, "networkShare": _PHOTO_SHARE.status(_photo_share_enabled(settings), _photo_name()),
            "syncStatus": _PHOTO_SYNC_STATUS, "syncAuthentication": "automatic-settings-pin"}


def _photo_sync_session_request(handler):
    client = handler.client_address[0]
    if not photo_sync.lan_ip(client):
        return _json(handler, 403, {"ok": False})
    if not _photo_sync_enabled(_photo_feature_settings()):
        return _json(handler, 409, {"ok": False})
    try:
        length = int(handler.headers.get("Content-Length","0"))
        if handler.headers.get_content_type() != "application/json" or not 0 < length <= 1024:
            raise ValueError("Invalid request")
        handler.connection.settimeout(5)
        raw = handler.rfile.read(length)
        if len(raw) != length:
            raise ValueError("Invalid request")
        result = photo_sync.issue_session(json.loads(raw), client, _HOUSE_ID, _photo_sync_pin())
        return _json(handler, 200, result)
    except photo_sync.PeerSessionBusy:
        return _json(handler, 429, {"ok": False})
    except Exception:
        return _json(handler, 403, {"ok": False})


def _photo_sync_request(handler):
    client = handler.client_address[0]
    if not photo_sync.lan_ip(client):
        return _json(handler, 403, {"ok": False})
    if not _photo_sync_enabled(_photo_feature_settings()):
        return _json(handler, 409, {"ok": False})
    token = handler.headers.get("X-IHA-Photo-Session", "")
    if not _PHOTO_SYNC_REQUEST_LOCK.acquire(blocking=False):
        return _json(handler, 429, {"ok": False})
    try:
        key = photo_sync.session_key(token, client, _photo_sync_pin())
        length = int(handler.headers.get("Content-Length","0"))
        if handler.headers.get_content_type() != "application/octet-stream" or not 0 < length <= photo_sync.MAX_MESSAGE:
            raise ValueError()
        handler.connection.settimeout(6)
        raw = handler.rfile.read(length)
        if len(raw) != length:
            raise ValueError()
        encrypted = photo_sync.handle_request(_PHOTO_STORE,key,raw)
    except Exception:
        # A bad proof must not become an unlimited online PIN guessing oracle.
        photo_sync.invalidate_session(token, client)
        return _json(handler, 403, {"ok": False})
    else:
        try:
            handler.send_response(200)
            handler.send_header("Content-Type","application/octet-stream")
            handler.send_header("Content-Length",str(len(encrypted)))
            handler.send_header("Cache-Control","no-store")
            handler.send_header("Connection","close")
            handler.end_headers()
            handler.close_connection = True
            handler.wfile.write(encrypted)
        except OSError:
            pass
    finally:
        _PHOTO_SYNC_REQUEST_LOCK.release()


def _photo_frame_web_post(handler, path):
    if not _mirror_authorized(handler, touch=True):
        return _json(handler, 403, {"ok": False, "error": "Web UI is closed."})
    if not _photo_feature_settings()["enabled"]:
        return _json(handler, 409, {"ok": False, "error": "Enable Photo Frame in Comfort Setup → Features first."})
    uploading = path.endswith("/upload")
    if uploading and not _PHOTO_UPLOAD_LOCK.acquire(blocking=False):
        return _json(handler, 429, {"ok": False, "error": "Another photo is being processed. Try again."})
    try:
        length = int(handler.headers.get("Content-Length", "0"))
        limit = photo_frame.MAX_UPLOAD if uploading else 4096
        expected_type = "image/jpeg" if uploading else "application/json"
        if handler.headers.get_content_type() != expected_type or not 0 < length <= limit:
            raise ValueError("Invalid request or photo size")
        handler.connection.settimeout(15)
        raw = handler.rfile.read(length)
        if len(raw) != length:
            raise ValueError("Incomplete upload")
        if not _mirror_authorized(handler, touch=True):
            return _json(handler, 403, {"ok": False, "error": "Web UI is closed."})
        if uploading:
            _PHOTO_STORE.gallery(handler.headers.get("X-Photo-Gallery", "photos")).add(unquote(handler.headers.get("X-Photo-Name", "Photo")), raw)
            value = _PHOTO_STORE.snapshot()
        else:
            payload = json.loads(raw)
            if path.endswith("/delete"):
                if not isinstance(payload, dict):
                    raise ValueError("Invalid delete request")
                _PHOTO_STORE.gallery(payload.get("gallery", "photos")).remove(payload.get("id"))
                value = _PHOTO_STORE.snapshot()
            else:
                return _json(handler, 404, {"ok": False})
        if uploading or path.endswith("/delete"):
            _PHOTO_SYNC_WAKE.set()
        return _json(handler, 200, _photo_frame_payload(value))
    except (ValueError, TypeError, OSError, KeyError) as exc:
        return _json(handler, 400, {"ok": False, "error": str(exc)})
    except ImportError:
        return _json(handler, 503, {"ok": False, "error": "Photo processing requires python3-pil. Run the native installer."})
    finally:
        if uploading:
            _PHOTO_UPLOAD_LOCK.release()


def _web_mirror_get(handler, path):
    if not _mirror_authorized(handler):
        return _json(handler, 403, {"ok": False, "error": "Web UI is closed or this session has expired."})
    port = getattr(handler.server, "server_address", (None, None))[1]
    if path == "/api/web-mirror/photo-frame":
        if not _photo_feature_settings()["enabled"]:
            return _json(handler, 409, {"ok": False, "error": "Photo Frame is disabled."})
        try:
            return _json(handler, 200, _photo_frame_payload())
        except (ValueError, OSError, KeyError):
            return _json(handler, 503, {"ok": False, "error": "Photo library is unavailable."})
    if path == "/api/web-mirror/status":
        return _json(handler, 200, {"ok": True, **_mirror_summary(port)})
    if path == "/api/web-mirror/excel/download":
        return _web_excel_download(handler)
    if path == "/api/web-mirror/backup":
        if not _mirror_authorized(handler, touch=True):
            return _json(handler, 403, {"ok": False, "error": "Web UI is closed."})
        try:
            return _send_json_download(handler, _config_backup_filename(), _config_export_payload(port))
        except Exception:
            return _json(handler, 500, {"ok": False, "error": "Unable to create a verified configuration backup."})
    if path != "/api/web-mirror/frame":
        return _json(handler, 404, {"ok": False})
    # A slow browser or extra open tab cannot pile up screenshot work on the Pi.
    if not _WEB_MIRROR_FRAME_LOCK.acquire(blocking=False):
        return _json(handler, 429, {"ok": False, "error": "Waiting for live display"})
    try:
        meta, frame = web_mirror.native_request({"op": "frame"})
    except RuntimeError as exc:
        return _json(handler, 503, {"ok": False, "error": str(exc)})
    finally:
        _WEB_MIRROR_FRAME_LOCK.release()
    if not _mirror_authorized(handler):
        return _json(handler, 403, {"ok": False, "error": "Web UI is closed."})
    if (not meta.get("ok") or not frame or
            any(type(meta.get(key)) is not int or not 1 <= meta[key] <= 8192 for key in ("width", "height"))):
        return _json(handler, 503, {"ok": False, "error": meta.get("error", "Live display unavailable")})
    handler.send_response(200)
    handler.send_header("Content-Type", "image/jpeg")
    handler.send_header("Content-Length", str(len(frame)))
    handler.send_header("Cache-Control", "no-store, no-cache, max-age=0")
    handler.send_header("X-Content-Type-Options", "nosniff")
    handler.send_header("X-Panel-Width", str(meta["width"]))
    handler.send_header("X-Panel-Height", str(meta["height"]))
    handler.send_header("X-Panel-Interactive", "1" if meta.get("interactive") else "0")
    focus = meta.get("textFocus")
    if isinstance(focus, str) and re.fullmatch(r"[0-9a-f]{24}", focus):
        handler.send_header("X-Panel-Text-Focus", focus)
        handler.send_header("X-Panel-Text-Copy", "1" if meta.get("textCopy") else "0")
        handler.send_header("X-Panel-Text-Enter", "1" if meta.get("textEnter") else "0")
    handler.send_header("X-Photo-Frame-Enabled", "1" if _photo_feature_settings()["enabled"] else "0")
    section = meta.get("excelSection")
    if isinstance(section, str) and section in excel_config.PROFILES:
        handler.send_header("X-Panel-Excel-Section", section)
    handler.send_header("Connection", "close")
    handler.end_headers()
    handler.close_connection = True
    try:
        handler.wfile.write(frame)
    except (BrokenPipeError, ConnectionResetError):
        pass


def _web_mirror_restore(handler, payload):
    if not _WEB_MIRROR_RESTORE_LOCK.acquire(blocking=False):
        return _json(handler, 409, {"ok": False, "error": "A configuration restore is already in progress."})
    restore_id = secrets.token_urlsafe(18)
    started = False
    result = None
    try:
        # The native panel refuses restore while a settings dialog, gesture,
        # security lock or thermal/sleep protection is active. It blocks input
        # while the existing transactional restore/reload is running.
        with _CONFIG_WEB_PORTAL_LOCK:
            if not _mirror_authorized(handler, touch=True):
                return _json(handler, 403, {"ok": False, "error": "Web UI is closed."})
            begin, _ = web_mirror.native_request({"op": "restore-begin", "restoreId": restore_id})
            if not begin.get("ok"):
                return _json(handler, 409, {"ok": False, "error": begin.get("error", "Touchscreen is busy.")})
            started = True
        result = _config_import_payload(payload)
    except RuntimeError as exc:
        result = {"ok": False, "error": str(exc)}
    except Exception:
        result = {"ok": False, "error": "Configuration restore could not be completed."}
    finally:
        if started:
            try:
                done, _ = web_mirror.native_request({"op": "restore-finish", "restoreId": restore_id})
                requested = bool(done.get("ok"))
            except RuntimeError:
                requested = False
            if result and result.get("ok"):
                result["panelReloadRequested"] = requested
                result["message"] = ("Config verified and restored. The touchscreen is reloading its settings."
                                     if requested else "Config verified and restored, but the touchscreen could not be notified. Restart the native service before editing settings.")
        _WEB_MIRROR_RESTORE_LOCK.release()
    # Never return restored configuration, HA tokens, etc. in a browser response.
    return _json(handler, 200 if result.get("ok") else 400,
                 {k: result[k] for k in ("ok", "message", "error", "panelReloadRequested", "fullRestore", "version", "updatedAt") if k in result})


def _web_mirror_post(handler, path):
    if not _mirror_authorized(handler):
        return _json(handler, 403, {"ok": False, "error": "Web UI is closed or this session has expired."})
    if path in {"/api/web-mirror/photo-frame/upload", "/api/web-mirror/photo-frame/delete"}:
        return _photo_frame_web_post(handler, path)
    if path in {"/api/web-mirror/excel/preview", "/api/web-mirror/excel/apply"}:
        return _web_excel_post(handler, path.endswith("/apply"))
    if path not in {"/api/web-mirror/pointer", "/api/web-mirror/text", "/api/web-mirror/restore", "/api/web-mirror/close"}:
        return _json(handler, 404, {"ok": False})
    try:
        limit = 16 * 1024 * 1024 if path.endswith("/restore") else 32 * 1024 if path.endswith("/text") else 2048
        length = int(handler.headers.get("Content-Length", "0"))
        if handler.headers.get_content_type() != "application/json" or not 0 < length <= limit:
            raise ValueError("Invalid request or file is too large")
        handler.connection.settimeout(30 if path.endswith("/restore") else 5)
        payload = json.loads(handler.rfile.read(length))
        if not isinstance(payload, dict):
            raise ValueError("Request must be a JSON object")
    except (OSError, ValueError, TypeError) as exc:
        return _json(handler, 400, {"ok": False, "error": str(exc)})
    if path.endswith("/restore"):
        return _web_mirror_restore(handler, payload)
    with _CONFIG_WEB_PORTAL_LOCK:
        if not _mirror_authorized(handler):
            return _json(handler, 403, {"ok": False, "error": "Web UI is closed."})
        if path.endswith("/close"):
            return _json(handler, 200, _config_web_portal_stop_payload())
        owner = str(handler.headers.get("X-Panel-Client") or "")
        if not re.fullmatch(r"[A-Za-z0-9_-]{12,80}", owner):
            return _json(handler, 400, {"ok": False, "error": "Invalid browser session"})
        if path.endswith("/text"):
            focus = payload.get("focus")
            action = payload.get("action")
            value = payload.get("text", "")
            if (not isinstance(focus, str) or not re.fullmatch(r"[0-9a-f]{24}", focus)
                    or action not in ("insert", "copy", "select-all", "backspace", "delete",
                                      "left", "right", "home", "end", "undo", "redo", "enter")
                    or not isinstance(value, str) or len(value) > 4096
                    or any(0xD800 <= ord(c) <= 0xDFFF for c in value)):
                return _json(handler, 400, {"ok": False, "error": "Invalid text input."})
            command = {"op":"text", "focus":focus, "action":action}
            if action == "insert":
                command["text"] = value
            if action in ("left", "right", "home", "end"):
                command["select"] = payload.get("select") is True
            try:
                result, body = web_mirror.native_request(command, timeout=1.5)
            except (RuntimeError, ValueError):
                return _json(handler, 503, {"ok": False, "error": "Text input unavailable."})
            if result.get("ok"):
                _config_web_portal_active(touch=True)
                if action == "copy":
                    result["text"] = body.decode("utf-8", errors="replace")
            return _json(handler, 200 if result.get("ok") else 409, result)
        action = payload.get("action")
        if action not in {"down", "move", "up", "keep", "cancel", "wheel"}:
            return _json(handler, 400, {"ok": False, "error": "Invalid pointer action"})
        # No arbitrary native operations are forwarded from an HTTP body.
        command = {k: payload.get(k) for k in ("action", "gesture", "x", "y", "width", "height", "steps")}
        command.update(op="pointer", owner=owner)
        try:
            result, _ = web_mirror.native_request(command, timeout=1.5)
        except RuntimeError as exc:
            return _json(handler, 503, {"ok": False, "error": str(exc)})
        if result.get("ok") and action != "cancel":
            _config_web_portal_active(touch=True)
        return _json(handler, 200 if result.get("ok") else 409, result)


def _decode_proc_mount_field(value: str) -> str:
    # /proc/mounts escapes spaces and a few control characters as octal values.
    # Keep this local and dependency-free so USB backup works on a minimal Pi OS.
    return (
        str(value or "")
        .replace("\\040", " ")
        .replace("\\011", "\t")
        .replace("\\012", "\n")
        .replace("\\134", "\\")
    )


def _mounted_paths() -> list[dict]:
    mounts: list[dict] = []
    try:
        lines = Path("/proc/mounts").read_text(encoding="utf-8", errors="ignore").splitlines()
    except Exception:
        lines = []
    for line in lines:
        parts = line.split()
        if len(parts) < 3:
            continue
        mounts.append({
            "device": _decode_proc_mount_field(parts[0]),
            "path": _decode_proc_mount_field(parts[1]),
            "fsType": _decode_proc_mount_field(parts[2]).lower(),
        })
    return mounts


def _path_is_relative_to(path: Path, root: Path) -> bool:
    try:
        path.resolve().relative_to(root.resolve())
        return True
    except Exception:
        return False


def _safe_usb_mount_name(device_path: str) -> str:
    name = Path(str(device_path or "usb")).name.strip() or "usb"
    safe = "".join(ch if ch.isalnum() or ch in {"-", "_", "."} else "_" for ch in name)
    return safe or "usb"


def _run_command_quiet(cmd: list[str], timeout: float = 10.0) -> tuple[bool, str]:
    try:
        result = subprocess.run(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            timeout=timeout,
            check=False,
        )
        detail = "\n".join(x for x in (result.stdout.strip(), result.stderr.strip()) if x).strip()
        return result.returncode == 0, detail
    except Exception as exc:
        return False, str(exc)


def _cleanup_legacy_repo_usb_mounts() -> None:
    """Unmount and remove the old repo-local USB mount folder if it exists.

    This keeps future git reset/clean operations from getting stuck on
    data/usb-mounts/sdX entries that are really mounted thumb drives.
    """
    legacy_root = USB_LEGACY_MOUNT_ROOT
    if not legacy_root.exists():
        return
    legacy_mounts: list[Path] = []
    for mount in _mounted_paths():
        mount_path = Path(str(mount.get("path") or ""))
        if mount_path == legacy_root or _path_is_relative_to(mount_path, legacy_root):
            legacy_mounts.append(mount_path)
    legacy_mounts.sort(key=lambda x: len(str(x)), reverse=True)
    for mount_path in legacy_mounts:
        ok, detail = _run_command_quiet(["sudo", "umount", str(mount_path)], timeout=12)
        if not ok:
            print(f"Legacy USB unmount skipped for {mount_path}: {detail}", flush=True)
    try:
        shutil.rmtree(legacy_root, ignore_errors=True)
    except Exception:
        pass


def _is_usb_mount_path(path: Path) -> bool:
    try:
        resolved = path.resolve()
    except Exception:
        resolved = path
    for root in USB_MOUNT_ROOTS:
        try:
            root_path = Path(root).resolve()
        except Exception:
            root_path = Path(root)
        if resolved == root_path:
            # Never write directly to /mnt or /media itself. We only want a
            # mounted USB volume below one of those roots.
            continue
        try:
            resolved.relative_to(root_path)
            return True
        except ValueError:
            continue
    return False


def _mounted_usb_drives(require_writable: bool = False) -> list[dict]:
    ignored_fs = {
        "autofs", "binfmt_misc", "bpf", "cgroup", "cgroup2", "configfs", "debugfs",
        "devpts", "devtmpfs", "efivarfs", "fusectl", "hugetlbfs", "mqueue", "overlay",
        "proc", "pstore", "ramfs", "securityfs", "sysfs", "tmpfs", "tracefs",
    }
    candidates: list[dict] = []
    seen: set[str] = set()

    for mount in _mounted_paths():
        device = str(mount.get("device") or "")
        fs_type = str(mount.get("fsType") or "").lower()
        mount_path = Path(str(mount.get("path") or ""))

        if fs_type in ignored_fs:
            continue
        if not device.startswith("/dev/"):
            continue
        if not _is_usb_mount_path(mount_path):
            continue
        if not mount_path.exists() or not mount_path.is_dir():
            continue
        try:
            resolved = str(mount_path.resolve())
        except Exception:
            resolved = str(mount_path)
        if resolved in seen:
            continue
        if require_writable and not os.access(str(mount_path), os.W_OK):
            continue
        seen.add(resolved)
        candidates.append({
            "path": str(mount_path),
            "device": device,
            "fsType": fs_type,
            "label": mount_path.name or str(mount_path),
        })
    candidates.sort(key=lambda item: (str(item.get("label") or "").lower(), str(item.get("path") or "")))
    return candidates


def _flatten_lsblk_nodes(nodes: list[dict], parent_usb: bool = False) -> list[dict]:
    flattened: list[dict] = []
    for node in nodes or []:
        if not isinstance(node, dict):
            continue
        node_is_usb = parent_usb or str(node.get("tran") or "").lower() == "usb" or bool(node.get("rm"))
        item = dict(node)
        item["_smartThermostatUsb"] = node_is_usb
        flattened.append(item)
        children = node.get("children") if isinstance(node.get("children"), list) else []
        flattened.extend(_flatten_lsblk_nodes(children, node_is_usb))
    return flattened


def _removable_block_devices() -> list[dict]:
    cmd = ["lsblk", "-J", "-o", "NAME,KNAME,PATH,TYPE,TRAN,MOUNTPOINTS,MOUNTPOINT,FSTYPE,LABEL,RM,RO,SIZE"]
    try:
        result = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, timeout=8, check=False)
        if result.returncode != 0:
            print(f"USB lsblk failed: {result.stderr.strip()}", flush=True)
            return []
        raw = json.loads(result.stdout or "{}")
    except Exception as exc:
        print(f"USB lsblk parse failed: {exc}", flush=True)
        return []

    nodes = _flatten_lsblk_nodes(raw.get("blockdevices") if isinstance(raw, dict) else [])
    devices: list[dict] = []
    seen: set[str] = set()
    for node in nodes:
        device_path = str(node.get("path") or "").strip()
        if not device_path.startswith("/dev/"):
            continue
        if not bool(node.get("_smartThermostatUsb")):
            continue
        if str(node.get("ro") or "0") in {"1", "true", "True"}:
            continue
        node_type = str(node.get("type") or "").lower()
        fs_type = str(node.get("fstype") or "").strip().lower()
        # Prefer partitions. Allow a whole disk only if it directly contains a filesystem.
        if node_type not in {"part", "disk"}:
            continue
        if node_type == "disk" and not fs_type:
            continue
        mountpoints = node.get("mountpoints") if isinstance(node.get("mountpoints"), list) else []
        mountpoint = node.get("mountpoint")
        if mountpoint:
            mountpoints.append(mountpoint)
        mounted = [str(x) for x in mountpoints if x]
        if device_path in seen:
            continue
        seen.add(device_path)
        devices.append({
            "path": device_path,
            "fsType": fs_type,
            "label": str(node.get("label") or Path(device_path).name),
            "mounted": mounted,
        })
    return devices


def _mount_usb_device(device: dict) -> tuple[bool, str]:
    device_path = str(device.get("path") or "")
    if not device_path.startswith("/dev/"):
        return False, "Invalid USB device path."
    mount_root = USB_RUNTIME_MOUNT_ROOT
    try:
        mount_root.mkdir(parents=True, exist_ok=True)
    except Exception as exc:
        return False, f"Could not create USB runtime mount folder {mount_root}: {exc}"
    target = mount_root / _safe_usb_mount_name(device_path)
    try:
        target.mkdir(parents=True, exist_ok=True)
    except Exception as exc:
        return False, f"Could not create USB mount folder {target}: {exc}"

    fs_type = str(device.get("fsType") or "").lower()
    opts: list[str] = []
    if fs_type in {"vfat", "exfat", "msdos", "ntfs", "ntfs3"}:
        opts.append(f"uid={os.getuid()}")
        opts.append(f"gid={os.getgid()}")
        opts.append("umask=0002")
    cmd = ["sudo", "mount"]
    if opts:
        cmd += ["-o", ",".join(opts)]
    cmd += [device_path, str(target)]
    ok, detail = _run_command_quiet(cmd, timeout=15)
    if not ok:
        try:
            target.rmdir()
        except Exception:
            pass
        return False, detail or f"Could not mount {device_path}."
    return True, str(target)


def _ensure_usb_drives(require_writable: bool = False) -> list[dict]:
    _cleanup_legacy_repo_usb_mounts()
    drives = _mounted_usb_drives(require_writable=require_writable)
    if drives:
        return drives

    errors: list[str] = []
    for device in _removable_block_devices():
        if device.get("mounted"):
            # It is mounted somewhere outside our allowed USB roots. Do not touch
            # it; a later _mounted_usb_drives pass will pick it up if it is under
            # /media, /run/media, /mnt, or SMART_THERMOSTAT_USB_RUNTIME_MOUNT_ROOT.
            continue
        ok, detail = _mount_usb_device(device)
        if not ok:
            errors.append(f"{device.get('label') or device.get('path')}: {detail}")
    drives = _mounted_usb_drives(require_writable=require_writable)
    if not drives and errors:
        print("USB auto-mount did not produce a usable drive: " + "; ".join(errors[:3]), flush=True)
    return drives

def _write_json_atomic(path: Path, payload: dict) -> int:
    body = json.dumps(payload, indent=2, sort_keys=True).encode("utf-8")
    tmp_path = path.with_name(f".{path.name}.tmp")
    with tmp_path.open("wb") as handle:
        handle.write(body)
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(tmp_path, path)
    try:
        directory_fd = os.open(str(path.parent), os.O_RDONLY)
        try:
            os.fsync(directory_fd)
        finally:
            os.close(directory_fd)
    except Exception:
        pass
    return len(body)


def _config_export_usb_payload(server_port: int | str | None = None) -> dict:
    drives = _ensure_usb_drives(require_writable=True)
    if not drives:
        return {
            "ok": False,
            "error": "No writable USB drive was found. Insert a USB drive directly into the Pi and try Download Config again.",
            "filename": USB_CONFIG_FILENAME,
            "drives": [],
        }

    payload = _config_export_payload(server_port)
    errors: list[str] = []
    for drive in drives:
        target = Path(str(drive.get("path") or "")) / USB_CONFIG_FILENAME
        try:
            size = _write_json_atomic(target, payload)
            return {
                "ok": True,
                "message": f"Config downloaded to USB as {USB_CONFIG_FILENAME}.",
                "filename": USB_CONFIG_FILENAME,
                "path": str(target),
                "drive": drive,
                "bytes": size,
            }
        except Exception as exc:
            errors.append(f"{drive.get('label') or drive.get('path')}: {exc}")

    return {
        "ok": False,
        "error": "A USB drive was found, but the config could not be written. " + "; ".join(errors[:3]),
        "filename": USB_CONFIG_FILENAME,
        "drives": drives,
    }


def _find_usb_config_files() -> list[dict]:
    found: list[dict] = []
    for drive in _ensure_usb_drives(require_writable=False):
        path = Path(str(drive.get("path") or "")) / USB_CONFIG_FILENAME
        try:
            if path.exists() and path.is_file():
                found.append({
                    "path": str(path),
                    "drive": drive,
                    "mtime": path.stat().st_mtime,
                    "bytes": path.stat().st_size,
                })
        except Exception:
            continue
    found.sort(key=lambda item: float(item.get("mtime") or 0), reverse=True)
    return found


def _config_import_usb_payload() -> dict:
    matches = _find_usb_config_files()
    if not matches:
        return {
            "ok": False,
            "error": f"No {USB_CONFIG_FILENAME} file was found on any USB drive.",
            "filename": USB_CONFIG_FILENAME,
            "drives": _ensure_usb_drives(require_writable=False),
        }

    selected = matches[0]
    path = Path(str(selected.get("path") or ""))
    try:
        backup = json.loads(path.read_text(encoding="utf-8"))
    except Exception as exc:
        return {
            "ok": False,
            "error": f"The USB config file could not be read: {exc}",
            "filename": USB_CONFIG_FILENAME,
            "path": str(path),
        }

    result = _config_import_payload(backup)
    if not result.get("ok"):
        result.setdefault("filename", USB_CONFIG_FILENAME)
        result.setdefault("path", str(path))
        return result
    result["message"] = f"Config uploaded from USB file {USB_CONFIG_FILENAME}."
    result["filename"] = USB_CONFIG_FILENAME
    result["path"] = str(path)
    result["drive"] = selected.get("drive")
    return result


def _extract_import_record(payload: object) -> tuple[dict | None, dict | None]:
    if not isinstance(payload, dict):
        return None, None
    source = payload.get("backup", payload)
    if not isinstance(source, dict):
        return None, None

    records = source.get("records") if isinstance(source.get("records"), dict) else {}
    panel_record_source = records.get("panelConfig") or source.get("panelConfig")
    thermostat_record_source = records.get("thermostatState") or source.get("thermostatState")

    config = None
    if isinstance(panel_record_source, dict):
        if isinstance(panel_record_source.get("config"), dict):
            config = panel_record_source.get("config")
        elif any(key in panel_record_source for key in ("thermostat", "alarm", "blinds", "lights", "roomControl", "integrations")):
            config = panel_record_source

    if config is None and isinstance(source.get("config"), dict):
        config = source.get("config")

    # Allow importing a raw data/panel-config.json file or a copied config object.
    if config is None and any(key in source for key in ("thermostat", "alarm", "blinds", "lights", "roomControl", "integrations")):
        config = source

    thermostat = None
    if isinstance(thermostat_record_source, dict):
        if isinstance(thermostat_record_source.get("thermostat"), dict):
            thermostat = thermostat_record_source.get("thermostat")
        elif any(key in thermostat_record_source for key in ("name", "targetTemp", "mode", "fan", "limits")):
            thermostat = thermostat_record_source

    if thermostat is None and isinstance(source.get("thermostat"), dict):
        thermostat = source.get("thermostat")
    if thermostat is None and isinstance(config, dict) and isinstance(config.get("thermostat"), dict):
        thermostat = config.get("thermostat")

    return config if isinstance(config, dict) else None, thermostat if isinstance(thermostat, dict) else None


_CONFIG_RESTORE_LOCK = threading.RLock()
_CONFIG_RESTORE_JOURNAL = DATA_DIR / "config-restore-rollback.json"


def _sync_config_directory() -> None:
    """Persist directory metadata after restore/rollback rename or deletion."""
    fd = os.open(str(DATA_DIR), os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _remove_restore_journal() -> None:
    if _CONFIG_RESTORE_JOURNAL.exists():
        _CONFIG_RESTORE_JOURNAL.unlink()
        _sync_config_directory()


def _restore_original_files(original: dict) -> list[str]:
    import base64
    errors = []
    for filename, encoded in original.items():
        path = DATA_DIR / filename
        try:
            if encoded is None:
                path.unlink(missing_ok=True)
            else:
                content = base64.b64decode(encoded, validate=True)
                temp = path.with_name(f".{path.name}.restore-rollback")
                path.parent.mkdir(parents=True, exist_ok=True)
                with temp.open("wb") as handle:
                    handle.write(content)
                    handle.flush()
                    os.fsync(handle.fileno())
                os.replace(temp, path)
        except Exception as exc:
            errors.append(f"{filename}: {exc}")
    if not errors:
        try:
            _sync_config_directory()
        except OSError as exc:
            errors.append(f"directory sync: {exc}")
    return errors


def _recover_interrupted_config_restore() -> None:
    """Run before any control loop loads configuration after an abrupt shutdown."""
    if not _CONFIG_RESTORE_JOURNAL.exists():
        return
    with _CONFIG_DISK_TRANSACTION_LOCK, _CONFIG_RESTORE_LOCK:
        journal = json.loads(_CONFIG_RESTORE_JOURNAL.read_text(encoding="utf-8"))
        original = journal.get("original")
        if not isinstance(original, dict) or any(name not in {
            PANEL_CONFIG_FILE.name, PANEL_CONFIG_BACKUP_FILE.name, THERMOSTAT_STATE_FILE.name,
            THERMOSTAT_SCHEDULES_FILE.name, THERMOSTAT_SCHEDULES_BACKUP_FILE.name,
            DEVICE_INTERNET_CONFIG_FILE.name, _VOLUME_LOCK_SHARED_FILE.name,
        } for name in original):
            raise RuntimeError("Invalid configuration restore recovery journal")
        failures = _restore_original_files(original)
        if failures:
            raise RuntimeError("Configuration restore recovery failed: " + "; ".join(failures))
        _remove_restore_journal()



def _config_import_payload(payload: object) -> dict:
    """Restore one validated snapshot, reverting every on-disk file on failure.

    Legacy single-config JSON remains supported, but only full version-2
    exports replace the independent settings stores.
    """
    global _THERMOSTAT_RECORD_CACHE, _THERMOSTAT_RECORD_LAST_PERSIST_SIGNATURE, _THERMOSTAT_RECORD_DIRTY
    source = payload.get("backup", payload) if isinstance(payload, dict) else None
    if not isinstance(source, dict):
        return {"ok": False, "error": "The uploaded backup must be a JSON object."}
    config, thermostat = _extract_import_record(source)
    if config is None or not config:
        return {"ok": False, "error": "The uploaded file does not contain a valid Smart Thermostat config."}
    is_full = source.get("exportType") == "smart-thermostat-config-backup"
    version = source.get("exportVersion", 1)
    if is_full and (type(version) is not int or version not in (1, 2)):
        return {"ok": False, "error": "Unsupported configuration backup version."}
    if not is_full and ("exportType" in source or "exportVersion" in source):
        return {"ok": False, "error": "Unrecognized backup format."}
    if is_full and not isinstance(source.get("records"), dict):
        return {"ok": False, "error": "The full backup is missing its records."}
    records = source.get("records", {}) if is_full else {}
    independent = (
        ("thermostatSchedules", THERMOSTAT_SCHEDULES_FILE),
        ("deviceInternetConfig", DEVICE_INTERNET_CONFIG_FILE),
        ("volumeLockShared", _VOLUME_LOCK_SHARED_FILE),
    )
    if is_full and version == 2:
        if not all(key in records for key, _ in independent):
            return {"ok": False, "error": "The full backup is missing one or more settings records."}
        if not isinstance(records.get("panelConfig"), dict) or not isinstance(records.get("thermostatState"), dict):
            return {"ok": False, "error": "The full backup has missing main settings records."}
        for key, path in independent:
            value = records[key]
            if value is not None and not isinstance(value, dict):
                return {"ok": False, "error": f"Invalid backup record: {key}."}
        schedules = records["thermostatSchedules"]
        if schedules is not None and _schedule_entries_from_object(schedules) is None:
            return {"ok": False, "error": "Invalid schedules in backup."}
        device = records["deviceInternetConfig"]
        if device is not None and not isinstance(device.get("popupDevices", []), list):
            return {"ok": False, "error": "Invalid device Internet configuration."}
        volume = records["volumeLockShared"]
        if volume is not None:
            try:
                for key, entry in volume.items():
                    if not isinstance(key, str) or not isinstance(entry, dict):
                        raise ValueError("Invalid volume lock data")
                    if _volume_lock_shared_validate(entry)["player"] != key:
                        raise ValueError("Volume Lock record/player mismatch")
            except (ValueError, TypeError):
                return {"ok": False, "error": "Invalid Volume Lock configuration."}
    # Normalize before changing any file; malformed records must not partially apply.
    try:
        normalized = _normalize_panel_config(config)
        if not isinstance(normalized, dict) or not normalized:
            raise ValueError("Invalid panel configuration")
        if thermostat is not None and not isinstance(thermostat, dict):
            raise ValueError("Invalid thermostat state")
    except (ValueError, TypeError, KeyError) as exc:
        return {"ok": False, "error": f"Invalid backup: {exc}"}

    targets = [PANEL_CONFIG_FILE, PANEL_CONFIG_BACKUP_FILE, THERMOSTAT_STATE_FILE]
    if is_full and version == 2:
        targets += [path for _, path in independent] + [THERMOSTAT_SCHEDULES_BACKUP_FILE]
    with _PANEL_CONFIG_LOCK, _THERMOSTAT_RECORD_LOCK, _DEVICE_INTERNET_CONFIG_LOCK, _VOLUME_LOCK_SHARED_LOCK, _CONFIG_DISK_TRANSACTION_LOCK, _CONFIG_RESTORE_LOCK:
        original = {}
        previous_cache = _deepcopy_json(_THERMOSTAT_RECORD_CACHE) if _THERMOSTAT_RECORD_CACHE is not None else None
        previous_signature = _THERMOSTAT_RECORD_LAST_PERSIST_SIGNATURE
        previous_dirty = _THERMOSTAT_RECORD_DIRTY
        try:
            import base64
            for path in targets:
                raw = path.read_bytes() if path.exists() else None
                original[path.name] = base64.b64encode(raw).decode("ascii") if raw is not None else None
            # The durable journal must exist before touching the first target.
            _atomic_write_json(_CONFIG_RESTORE_JOURNAL, {"version": 1, "original": original})
            # Save the thermostat first: panel save mirrors live Kid Mode from it.
            chosen_thermostat = thermostat if thermostat is not None else normalized.get("thermostat")
            if is_full and version == 2 and isinstance(chosen_thermostat, dict):
                # The dedicated schedule record is authoritative in v2 backups.
                # Keep thermostat state consistent with it, including explicit clears.
                chosen_thermostat = _deepcopy_json(chosen_thermostat)
                if records["thermostatSchedules"] is not None:
                    chosen_thermostat["schedules"] = _normalize_schedule_entries(
                        _schedule_entries_from_object(records["thermostatSchedules"])
                    )
                else:
                    chosen_thermostat["schedules"] = []
            thermostat_record = _write_thermostat_record(chosen_thermostat, force=True) if isinstance(chosen_thermostat, dict) else None
            panel_record = _write_panel_config_record(normalized, allow_external_air_source_change=True, full_restore=True)
            if is_full and version == 2:
                for key, path in independent:
                    value = records[key]
                    if value is None:
                        path.unlink(missing_ok=True)
                    elif key == "thermostatSchedules":
                        _write_schedule_backup(_schedule_entries_from_object(value))
                    else:
                        _atomic_write_json(path, value)
                if records["thermostatSchedules"] is None:
                    THERMOSTAT_SCHEDULES_BACKUP_FILE.unlink(missing_ok=True)
            # Re-read all restored files before reporting success.
            if _panel_config_record_from_path(PANEL_CONFIG_FILE) is None:
                raise ValueError("Restored panel config failed verification")
            if thermostat_record is not None and not isinstance(json.loads(THERMOSTAT_STATE_FILE.read_text(encoding="utf-8")), dict):
                raise ValueError("Restored thermostat state failed verification")
            if is_full and version == 2:
                for key, path in independent:
                    if records[key] is None:
                        if path.exists():
                            raise ValueError(f"Restored {key} deletion failed verification")
                    elif key == "thermostatSchedules":
                        if _read_schedule_entries_from_file(path) != _normalize_schedule_entries(_schedule_entries_from_object(records[key])):
                            raise ValueError("Restored schedule contents differ from expected values")
                    elif _backup_read_optional_json(path) != records[key]:
                        raise ValueError(f"Restored {key} differs from expected values")
            # Persist deletions of optional records before marking restore complete.
            _sync_config_directory()
            _remove_restore_journal()
        except Exception as exc:
            rollback_errors = _restore_original_files(original)
            if not rollback_errors:
                _remove_restore_journal()
            _THERMOSTAT_RECORD_CACHE = previous_cache
            _THERMOSTAT_RECORD_LAST_PERSIST_SIGNATURE = previous_signature
            _THERMOSTAT_RECORD_DIRTY = previous_dirty
            return {"ok": False, "error": f"Restore failed: {exc}", "rollbackErrors": rollback_errors}
    # Cached local sensor settings must not survive a successful restoration.
    _LOCAL_TEMP_SENSOR_CONFIG_CACHE["mtimeNs"] = None
    _LOCAL_TEMP_SENSOR_CONFIG_CACHE["config"] = None
    return {
        "ok": True,
        "message": "Config verified and restored.",
        "version": panel_record["version"],
        "updatedAt": panel_record["updatedAt"],
        "config": panel_record["config"],
        "thermostat": thermostat_record.get("thermostat") if isinstance(thermostat_record, dict) else None,
        "fullRestore": bool(is_full and version == 2),
    }


def _mode_available_for_auto_switch(thermostat: dict, mode: str) -> bool:
    mode = str(mode or "").strip().lower()
    if mode == "heat":
        return not bool(thermostat.get("heatLocked"))
    if mode == "cool":
        return not bool(thermostat.get("coolLocked"))
    return False


def _auto_switch_targets(thermostat: dict) -> tuple[float, float]:
    cool_target = _number(thermostat.get("autoCoolOutdoorTarget"), 70, 41, 100)
    heat_target = _number(thermostat.get("autoHeatOutdoorTarget"), 65, 40, 99)
    heat_target = min(heat_target, cool_target - 1)
    return cool_target, heat_target


def _auto_switch_signal(thermostat: dict) -> str:
    current = _number(thermostat.get("currentTemp"), 70, -40, 130)
    cool_target, heat_target = _auto_switch_targets(thermostat)
    cool_available = _mode_available_for_auto_switch(thermostat, "cool")
    heat_available = _mode_available_for_auto_switch(thermostat, "heat")
    if not cool_available and not heat_available:
        return ""
    if current > cool_target:
        return "cool" if cool_available else ("heat" if heat_available else "")
    if current <= heat_target:
        return "heat" if heat_available else ("cool" if cool_available else "")
    return ""


def _empty_auto_switch_notice() -> dict:
    return _deepcopy_json(DEFAULT_THERMOSTAT["autoSwitchNotice"])


def _empty_auto_switch_notice_dismissed() -> dict:
    return _deepcopy_json(DEFAULT_THERMOSTAT["autoSwitchNoticeDismissed"])


def _empty_auto_switch_hold() -> dict:
    return _deepcopy_json(DEFAULT_THERMOSTAT["autoSwitchHold"])


def _auto_switch_notice_was_dismissed(thermostat: dict, source: str, from_mode: str, to_mode: str, cool_target: float, heat_target: float) -> bool:
    dismissed = _normalize_auto_switch_notice_dismissed(thermostat.get("autoSwitchNoticeDismissed"))
    if not dismissed.get("active"):
        return False
    return (
        str(dismissed.get("source") or "") == source
        and str(dismissed.get("fromMode") or "") == from_mode
        and str(dismissed.get("toMode") or "") == to_mode
        and abs(float(dismissed.get("coolTarget") or 0) - float(cool_target or 0)) < 0.01
        and abs(float(dismissed.get("heatTarget") or 0) - float(heat_target or 0)) < 0.01
    )


def _opposite_hvac_mode(mode: str) -> str:
    mode = str(mode or "").strip().lower()
    if mode == "heat":
        return "cool"
    if mode == "cool":
        return "heat"
    return ""


def _last_opposite_equipment_run_at(thermostat: dict, requested_mode: str, *, now_ms: int | None = None) -> float:
    requested_mode = str(requested_mode or "").strip().lower()
    opposite = _opposite_hvac_mode(requested_mode)
    if opposite not in {"heat", "cool"}:
        return 0
    now = int(now_ms if now_ms is not None else time.time() * 1000)
    relay_key = "heatRelayWasOn" if opposite == "heat" else "coolRelayWasOn"
    equipment_key = "equipmentLastHeatRunAt" if opposite == "heat" else "equipmentLastCoolRunAt"
    legacy_key = "lastHeatRunAt" if opposite == "heat" else "lastCoolRunAt"
    if bool(thermostat.get(relay_key)):
        return now
    return max(
        _number(thermostat.get(equipment_key), 0, 0),
        _number(thermostat.get(legacy_key), 0, 0),
        _last_manual_bypass_run_at(thermostat, requested_mode, now_ms=now),
    )


def _last_manual_bypass_run_at(thermostat: dict, requested_mode: str, *, now_ms: int | None = None) -> float:
    """Return a temporary runtime marker after a user bypasses into a mode.

    The relay/runtime marker is written by the output worker after the API
    response. If the user immediately switches back before that worker or an
    external Home Assistant switch confirms, the next transition used to miss
    the manual delay about one poll out of a few. A bypass means the selected
    side is allowed to energize now, so keep a short-lived software marker for
    that side and use it only while it is still inside the configured manual
    lockout window.
    """
    requested_mode = str(requested_mode or "").strip().lower()
    opposite = _opposite_hvac_mode(requested_mode)
    if opposite not in {"heat", "cool"}:
        return 0
    bypass_mode = str(thermostat.get("lastManualChangeoverBypassMode") or "").strip().lower()
    if bypass_mode != opposite:
        return 0
    bypass_at = _number(thermostat.get("lastManualChangeoverBypassAt"), 0, 0, None)
    if bypass_at <= 0:
        return 0
    now = int(now_ms if now_ms is not None else time.time() * 1000)
    lockout_minutes = _number(thermostat.get("manualChangeoverLockoutMinutes"), MANUAL_CHANGEOVER_LOCKOUT_MINUTES, 0, 60)
    if lockout_minutes <= 0 or bypass_at + lockout_minutes * 60000 <= now:
        return 0
    return bypass_at


def _manual_changeover_lockout_until(thermostat: dict, requested_mode: str, *, now_ms: int | None = None) -> int:
    requested_mode = str(requested_mode or "").strip().lower()
    if requested_mode not in {"heat", "cool"}:
        return 0
    now = int(now_ms if now_ms is not None else time.time() * 1000)
    lockout_minutes = _number(thermostat.get("manualChangeoverLockoutMinutes"), MANUAL_CHANGEOVER_LOCKOUT_MINUTES, 0, 60)
    if lockout_minutes <= 0:
        return 0
    last_opposite_run_at = _last_opposite_equipment_run_at(thermostat, requested_mode, now_ms=now)
    if not last_opposite_run_at:
        return 0
    until = int(last_opposite_run_at + lockout_minutes * 60000)
    return until if until > now else 0


def _manual_changeover_lockout_until_for_transition(existing: dict, requested_mode: str, *, now_ms: int | None = None) -> int:
    """Return the manual Heat/Cool delay for a user-requested transition.

    The normal timestamp path only works after the equipment runtime marker has
    already written `coolRelayWasOn`/`equipmentLastCoolRunAt` or the heat
    equivalents. On the touchscreen, a mode tap can arrive between control-loop
    passes, especially with external Home Assistant outputs. In that race the
    room is visibly/actively cooling or heating, but the persisted relay marker
    can still be false, so the old logic returned no 10-minute countdown and
    comfort auto-switch immediately grabbed the mode back.

    For a manual tap, use the actual current state we are transitioning from:
    if the opposite side is currently requested/running from the existing
    thermostat state, start a full manual lockout right now.
    """
    requested_mode = str(requested_mode or "").strip().lower()
    if requested_mode not in {"heat", "cool"}:
        return 0
    now = int(now_ms if now_ms is not None else time.time() * 1000)
    lockout_minutes = _number(existing.get("manualChangeoverLockoutMinutes"), MANUAL_CHANGEOVER_LOCKOUT_MINUTES, 0, 60)
    if lockout_minutes <= 0:
        return 0

    # First honor the recorded runtime timestamps/relay flags.
    until = _manual_changeover_lockout_until(existing, requested_mode, now_ms=now)
    if until > now:
        return until

    opposite = _opposite_hvac_mode(requested_mode)
    if opposite not in {"heat", "cool"}:
        return 0

    relay_key = "heatRelayWasOn" if opposite == "heat" else "coolRelayWasOn"
    if bool(existing.get(relay_key)):
        return int(now + lockout_minutes * 60000)

    try:
        outputs = _thermostat_outputs(existing)
    except Exception:
        outputs = {}
    if bool(outputs.get(opposite)):
        return int(now + lockout_minutes * 60000)

    mode = _normalize_mode(existing.get("mode"), "")
    active_mode = str(existing.get("autoActiveMode") or "").strip().lower() if mode == "auto" else mode
    if active_mode == opposite:
        current = _number(existing.get("currentTemp"), 70, -40, 130)
        target = _number(existing.get("targetTemp"), 70, 45, 95)
        if (opposite == "cool" and current > target) or (opposite == "heat" and current < target):
            return int(now + lockout_minutes * 60000)

    return 0


def _active_manual_changeover_pending(thermostat: dict, *, now_ms: int | None = None) -> tuple[str, int]:
    pending = _normalize_pending_mode(thermostat.get("manualPendingMode"))
    until = int(_number(thermostat.get("manualLockoutUntil"), 0, 0, None))
    now = int(now_ms if now_ms is not None else time.time() * 1000)
    if pending in {"heat", "cool"} and until > now:
        return pending, until
    return "", 0


def _record_auto_switch_notice(thermostat: dict, source: str, from_mode: str, to_mode: str) -> None:
    from_mode = str(from_mode or "").strip().lower()
    to_mode = str(to_mode or "").strip().lower()
    source = str(source or "manual").strip().lower() if str(source or "").strip().lower() in {"auto", "manual"} else "manual"
    if from_mode not in {"heat", "cool"} or to_mode not in {"heat", "cool"} or from_mode == to_mode:
        return
    cool_target, heat_target = _auto_switch_targets(thermostat)
    current = _number(thermostat.get("currentTemp"), 70, -40, 130)
    if _auto_switch_notice_was_dismissed(thermostat, source, from_mode, to_mode, cool_target, heat_target):
        thermostat["autoSwitchNotice"] = _empty_auto_switch_notice()
        thermostat["autoSwitchHold"] = _empty_auto_switch_hold()
        return
    thermostat["autoSwitchNoticeDismissed"] = _empty_auto_switch_notice_dismissed()
    thermostat["autoSwitchNotice"] = {
        "active": True,
        "source": source,
        "fromMode": from_mode,
        "toMode": to_mode,
        "switchTemp": current,
        "outdoorTemp": current,
        "coolTarget": cool_target,
        "heatTarget": heat_target,
        "createdAt": int(time.time() * 1000),
    }
    thermostat["autoSwitchHold"] = _empty_auto_switch_hold()


def _clamp_comfort_target_to_mode(thermostat: dict) -> None:
    mode = str(thermostat.get("mode") or "auto").strip().lower()
    mode_for_limits = mode if mode in {"heat", "cool"} else "auto"
    limits = thermostat.get("limits") if isinstance(thermostat.get("limits"), dict) else {}
    lim = limits.get(mode_for_limits) or limits.get("auto") or {"min": 45, "max": 95}
    low = _number(lim.get("min"), 45, 45, 95)
    high = _number(lim.get("max"), 95, low + 1, 95)
    thermostat["targetTemp"] = _number(thermostat.get("targetTemp"), thermostat.get("lastComfortTarget", 70), low, high)
    thermostat["lastComfortTarget"] = _number(thermostat.get("lastComfortTarget"), thermostat["targetTemp"], low, high)


def _apply_comfort_auto_switch_logic(thermostat: dict, *, notify: bool = True) -> dict:
    """Apply room-temp mode switching and changeover lockout state.

    The old web UI used autoCoolOutdoorTarget/autoHeatOutdoorTarget as the room
    temperature thresholds for comfort auto-switching. Keep the field names for
    compatibility, but treat them as Cool Mode Switch / Heat Mode Switch here.
    """
    t = _merge_thermostat_state(thermostat)
    now_ms = int(time.time() * 1000)
    mode = _normalize_mode(t.get("mode"), "cool")
    signal = _auto_switch_signal(t)

    manual_pending, manual_until = _active_manual_changeover_pending(t, now_ms=now_ms)
    if manual_pending:
        # A direct Heat/Cool tap during compressor changeover protection must
        # show the manual cooldown/bypass state instead of being immediately
        # undone by comfort auto-switch logic. Keep the user's chosen mode
        # selected while the relay side waits out the lockout.
        if mode != "auto" and manual_pending == mode and _mode_available_for_auto_switch(t, manual_pending):
            t["manualPendingMode"] = manual_pending
            t["manualLockoutUntil"] = manual_until
            return t
        t["manualPendingMode"] = ""
        t["manualLockoutUntil"] = 0
    elif t.get("manualPendingMode") or t.get("manualLockoutUntil"):
        t["manualPendingMode"] = ""
        t["manualLockoutUntil"] = 0

    hold = t.get("autoSwitchHold") if isinstance(t.get("autoSwitchHold"), dict) else {}
    hold_active = bool(hold.get("active"))
    hold_source = str(hold.get("source") or "").lower()
    hold_mode = str(hold.get("mode") or "").lower()
    hold_until = _number(hold.get("until"), 0, 0, None)
    if hold_active and hold_source == "manual" and mode != "auto":
        # A physical mode tap wins over comfort auto-switch. Keep the selected
        # manual mode while the room-temp rule would have recommended the
        # opposite mode. Once the rule no longer conflicts, clear the notice.
        if (
            hold_mode not in {"heat", "cool"}
            or not _mode_available_for_auto_switch(t, hold_mode)
            or not signal
            or signal == hold_mode
        ):
            t["autoSwitchHold"] = _empty_auto_switch_hold()
        else:
            if t.get("mode") != hold_mode:
                t["mode"] = hold_mode
                _clamp_comfort_target_to_mode(t)
            t["manualPendingMode"] = ""
            t["manualLockoutUntil"] = 0
            return t

    if mode == "auto":
        active = str(t.get("autoActiveMode") or "").lower()
        if active not in {"heat", "cool"} or not _mode_available_for_auto_switch(t, active):
            active = "cool" if _mode_available_for_auto_switch(t, "cool") else "heat" if _mode_available_for_auto_switch(t, "heat") else ""
        desired = signal or active
        if desired not in {"heat", "cool"}:
            t["autoActiveMode"] = ""
            t["autoPendingMode"] = ""
            t["autoLockoutUntil"] = 0
            return t

        pending = str(t.get("autoPendingMode") or "").lower()
        until = _number(t.get("autoLockoutUntil"), 0, 0, None)
        if pending in {"heat", "cool"} and until and now_ms >= until:
            previous = active
            t["autoActiveMode"] = pending
            t["autoPendingMode"] = ""
            t["autoLockoutUntil"] = 0
            if notify and previous and pending != previous:
                _record_auto_switch_notice(t, "auto", previous, pending)
            return t

        if desired != active:
            last_key = "equipmentLastCoolRunAt" if desired == "heat" else "equipmentLastHeatRunAt"
            legacy_key = "lastCoolRunAt" if desired == "heat" else "lastHeatRunAt"
            last_opposite = max(_number(t.get(last_key), 0, 0), _number(t.get(legacy_key), 0, 0))
            lockout_minutes = _number(t.get("autoChangeoverLockoutMinutes"), 120, 0, 720)
            lockout_ms = lockout_minutes * 60000
            if lockout_ms > 0 and last_opposite and now_ms - last_opposite < lockout_ms:
                t["autoPendingMode"] = desired
                t["autoLockoutUntil"] = last_opposite + lockout_ms
                return t
            previous = active
            t["autoActiveMode"] = desired
            t["autoPendingMode"] = ""
            t["autoLockoutUntil"] = 0
            if notify and previous and desired != previous:
                _record_auto_switch_notice(t, "auto", previous, desired)
        elif t.get("autoLockoutUntil") and now_ms >= _number(t.get("autoLockoutUntil"), 0, 0):
            t["autoPendingMode"] = ""
            t["autoLockoutUntil"] = 0
        return t

    current_mode = mode if mode in {"heat", "cool"} else ""
    if current_mode:
        if signal and signal != current_mode and _mode_available_for_auto_switch(t, signal):
            hold = t.get("autoSwitchHold") if isinstance(t.get("autoSwitchHold"), dict) else {}
            hold_active = (
                bool(hold.get("active"))
                and str(hold.get("source") or "").lower() == "manual"
                and str(hold.get("mode") or "").lower() == current_mode
                and str(hold.get("suggestedMode") or "").lower() == signal
            )
            if hold_active:
                # Revert/manual override wins.  Keep the selected mode and show
                # the small left-side override notice until the user dismisses
                # it or the room no longer calls for the opposite mode.
                t["mode"] = current_mode
                t["autoSwitchNotice"] = _empty_auto_switch_notice()
                return t

            # With the Auto button removed, Heat and Cool still have the same
            # comfort auto-switch safety behavior.  Once any manual changeover
            # delay is no longer active, flip to the recommended side and leave
            # a persistent notice for the front end.
            previous = current_mode
            t["mode"] = signal
            t["autoActiveMode"] = signal
            t["manualPendingMode"] = ""
            t["manualLockoutUntil"] = 0
            t["autoPendingMode"] = ""
            t["autoLockoutUntil"] = 0
            _clamp_comfort_target_to_mode(t)
            if notify and previous != signal:
                _record_auto_switch_notice(t, "manual", previous, signal)
            return t
        if isinstance(t.get("autoSwitchHold"), dict) and str(t["autoSwitchHold"].get("source") or "").lower() == "manual":
            t["autoSwitchHold"] = _empty_auto_switch_hold()
        if isinstance(t.get("autoSwitchNotice"), dict) and str(t["autoSwitchNotice"].get("source") or "").lower() == "manual":
            t["autoSwitchNotice"] = _empty_auto_switch_notice()
    return t



def _ha_credentials_from_panel_config() -> tuple[str, str]:
    try:
        record = _read_panel_config_record()
        config = record.get("config") if isinstance(record, dict) else {}
        ha = (((config or {}).get("integrations") or {}).get("homeAssistant") or {})
        return str(ha.get("url") or "").strip(), str(ha.get("token") or "").strip()
    except Exception:
        return "", ""


def _configured_home_assistant_door_entry() -> dict | None:
    """Return the saved Doors/comfort-pause HA entity from panel config.

    This keeps older configs working when the entity was saved under
    integrations.homeAssistant.doorEntity but pauseFunction.entries is empty.
    """
    try:
        record = _read_panel_config_record()
        config = record.get("config") if isinstance(record, dict) else {}
        ha = (((config or {}).get("integrations") or {}).get("homeAssistant") or {})
        door = ha.get("doorEntity") if isinstance(ha, dict) else None
        return _normalize_pause_function_entry(door) if door else None
    except Exception:
        return None


def _person_states_for_schedule(entity_ids: list[str], thermostat: dict, *, require_live: bool = False) -> dict[str, str]:
    wanted = {str(entity_id or "").strip() for entity_id in entity_ids if str(entity_id or "").strip()}
    if not wanted:
        return {}
    states: dict[str, str] = {}
    for group_key in (() if require_live else ("people", "autoAwayPeople")):
        for person in thermostat.get(group_key) or []:
            if not isinstance(person, dict):
                continue
            entity_id = str(person.get("entityId") or person.get("entity_id") or "").strip()
            if entity_id in wanted:
                states[entity_id] = str(person.get("state") or "unknown").strip().lower()

    ha_url, token = _ha_credentials_from_panel_config()
    if ha_url and token:
        try:
            for item in _ha_all_states_cached(ha_url, token):
                entity_id = str(item.get("entity_id") or "").strip()
                if entity_id in wanted:
                    states[entity_id] = str(item.get("state") or "unknown").strip().lower()
        except Exception as exc:
            print(f"Schedule person-state lookup failed: {exc}", flush=True)
    return states



def _refresh_people_entry_states(people: list[dict], states: dict[str, str]) -> list[dict]:
    refreshed: list[dict] = []
    for person in people:
        if not isinstance(person, dict):
            continue
        item = dict(person)
        entity_id = str(item.get("entityId") or item.get("entity_id") or "").strip()
        if entity_id and entity_id in states:
            item["state"] = states.get(entity_id) or item.get("state") or "unknown"
            item["lastUpdated"] = datetime.now(timezone.utc).isoformat()
        refreshed.append(item)
    return _normalize_person_entries(refreshed)


def _refresh_person_tracking_states(thermostat: dict) -> dict:
    """Refresh configured person states from Home Assistant for UI/status payloads.

    `people` controls the main-screen person tracking strip. `autoAwayPeople`
    controls Auto Away/Home. They intentionally share only HA state refreshes;
    edits to either list remain independent.
    """
    tracking_people = thermostat.get("people") if isinstance(thermostat.get("people"), list) else []
    away_people = thermostat.get("autoAwayPeople") if isinstance(thermostat.get("autoAwayPeople"), list) else []
    wanted: list[str] = []
    seen: set[str] = set()
    for group in (tracking_people, away_people):
        for person in group or []:
            if not isinstance(person, dict):
                continue
            entity_id = str(person.get("entityId") or person.get("entity_id") or "").strip()
            if entity_id and entity_id not in seen:
                seen.add(entity_id)
                wanted.append(entity_id)
    if not wanted:
        return thermostat
    states = _person_states_for_schedule(wanted, thermostat)
    if not states:
        return thermostat
    # The HA fetch can finish after the scheduler or a manual command has
    # committed a new setpoint. Merge only presence fields into the latest
    # record, never write the stale full status snapshot back.
    try:
        with _THERMOSTAT_RECORD_LOCK:
            updated = _read_thermostat_record().get("thermostat") or {}
            updated["people"] = _refresh_people_entry_states(updated.get("people") or [], states)
            updated["autoAwayPeople"] = _refresh_people_entry_states(updated.get("autoAwayPeople") or [], states)
            _write_thermostat_record(updated, persist=False)
        return updated
    except Exception as exc:
        print(f"Person tracking refresh could not update runtime state: {exc}", flush=True)
        return _read_thermostat_record().get("thermostat") or thermostat


def _schedule_people_are_home(schedule: dict, thermostat: dict, *, states: dict[str, str] | None = None) -> bool:
    entity_ids = _normalize_schedule_person_ids(schedule.get("personEntityIds") or [])
    if not entity_ids:
        return True
    if states is None:
        states = _person_states_for_schedule(entity_ids, thermostat, require_live=True)
    # Schedule people are an ANY/OR condition: one selected person being home
    # is enough for the schedule to run. Unknown/unavailable people do not
    # satisfy the condition, but they also do not block another person at home.
    return any(states.get(entity_id) == "home" for entity_id in entity_ids)


def _away_target_for_current_mode(thermostat: dict) -> int:
    """Return the correct Away setpoint for the active heat/cool side."""
    mode = str(thermostat.get("mode") or "cool").strip().lower()
    active = str(thermostat.get("autoActiveMode") or "").strip().lower()
    effective = active if mode == "auto" and active in {"heat", "cool"} else mode
    if effective == "heat":
        return _intish(thermostat.get("awayHeat"), DEFAULT_THERMOSTAT.get("awayHeat", 55), 40, 75)
    return _intish(thermostat.get("awayCool"), DEFAULT_THERMOSTAT.get("awayCool", 85), 75, 100)


def _apply_away_setpoint_logic(
    thermostat: dict,
    *,
    was_away: bool | None = None,
    finalize_restore: bool = False,
) -> dict:
    """Use Away setpoints temporarily and restore this unit's exact pre-Away target."""
    t = dict(thermostat or {})
    away = bool(t.get("away"))
    previous_away = bool(was_away) if was_away is not None else away

    if away:
        away_target = _away_target_for_current_mode(t)
        if not previous_away and t.get("preAwayTargetTemp") is None:
            current_target = _number(t.get("targetTemp"), t.get("lastComfortTarget", 70), 45, 95)
            # Preserve a dedicated snapshot. lastComfortTarget can legitimately
            # change while Away (for example, when a schedule becomes due), but
            # Arriving must return to the temperature that was active at the
            # exact moment this individual thermostat entered Away. The null
            # check makes this safe when one control transaction reapplies Away
            # protection more than once.
            t["preAwayTargetTemp"] = current_target
            t["lastComfortTarget"] = current_target
        t["targetTemp"] = away_target
    elif was_away is True:
        restore_target = t.get("preAwayTargetTemp")
        if restore_target is None:
            restore_target = t.get("lastComfortTarget")
        restore_target = _number(restore_target, t.get("targetTemp", 70), 45, 95)
        t["targetTemp"] = restore_target
        t["lastComfortTarget"] = restore_target
        if finalize_restore:
            t["preAwayTargetTemp"] = None
    elif finalize_restore and t.get("preAwayTargetTemp") is not None:
        # Clean up a snapshot left by an interrupted prior Home/Arriving
        # transition without changing the already-restored Home setpoint.
        t["preAwayTargetTemp"] = None

    return _merge_thermostat_state(t)


def _schedule_target_for_current_mode(thermostat: dict, schedule: dict) -> int:
    mode = str(thermostat.get("mode") or "cool").strip().lower()
    active = str(thermostat.get("autoActiveMode") or "").strip().lower()
    effective = active if mode == "auto" and active in {"heat", "cool"} else mode
    if effective == "heat":
        return _intish(schedule.get("heatSetpoint"), thermostat.get("targetTemp", 70), 45, 95)
    return _intish(schedule.get("coolSetpoint"), thermostat.get("targetTemp", 70), 45, 95)


def _latest_schedule_occurrence(schedule: dict, now: datetime) -> datetime | None:
    """Most recent selected weekday/time, using the panel's local clock."""
    hour, minute = map(int, schedule["time"].split(":"))
    days = _normalize_schedule_days(schedule.get("days"))
    for offset in range(8):
        due = (now - timedelta(days=offset)).replace(hour=hour, minute=minute, second=0, microsecond=0)
        if due <= now and SCHEDULE_DAY_KEYS[due.weekday()] in days:
            return due
    return None


def _schedule_set_outcome(schedule: dict, due: datetime, status: str, reason: str, now: datetime) -> None:
    event = due.isoformat(timespec="minutes")
    previous = schedule.get("lastOutcome") or {}
    if (previous.get("event"), previous.get("status"), previous.get("reason")) == (event, status, reason):
        return  # Do not rewrite SD or repeat diagnostics every control tick.
    schedule["lastOutcome"] = {
        "event": event, "status": status, "reason": reason,
        "at": int(now.timestamp() * 1000),
    }


def _apply_thermostat_schedules(thermostat: dict, *, now: datetime | None = None) -> dict:
    """Execute a due schedule once, with a bounded late-arrival window."""
    schedules = _normalize_schedule_entries(thermostat.get("schedules") or [])
    if not schedules:
        return thermostat
    fixed_clock = now is not None
    now = now or datetime.now()
    now_ts = now.timestamp()
    events = []
    for index, sched in enumerate(schedules):
        if not sched["enabled"]:
            continue
        due = _latest_schedule_occurrence(sched, now)
        if due is not None:
            # Do not invent missed history for a newly created schedule whose
            # previous selected weekday is already long past. Pending events
            # observed before midnight still receive their final expiry status.
            previous = sched.get("lastOutcome") or {}
            if (due.date() != now.date() and now_ts - due.timestamp() > SCHEDULE_CATCH_UP_SECONDS
                    and previous.get("event") != due.isoformat(timespec="minutes")
                    and sched.get("lastTriggeredDate") != due.date().isoformat()):
                continue
            events.append((due, index, sched))
    # Latest eligible schedule wins, independent of editor/list order. At the
    # same scheduled minute preserve the existing last-in-list precedence.
    events.sort(key=lambda item: (item[0], item[1]), reverse=True)
    held = _intimacy_hold_is_active(thermostat, now_ms=int(now_ts * 1000))
    away = bool(thermostat.get("away"))
    manual_at = max(_number(thermostat.get("lastScheduleOverrideAt"), 0),
                    _number(thermostat.get("lastPanelTargetRequestAt"), 0))
    # Preserve a relevant last explicit command across upgrade from old builds.
    source = str(thermostat.get("lastTargetChangeSource") or "")
    if _source_is_panel_guard_exempt(source) or source == "home-assistant-schedule":
        manual_at = max(manual_at, _number(thermostat.get("lastTargetChangeAt"), 0))
    states = None
    updated = dict(thermostat)
    winner = False
    for due, index, sched in events:
        event = due.isoformat(timespec="minutes")
        date_key = due.date().isoformat()
        outcome = sched.get("lastOutcome") or {}
        existing_status = outcome.get("status") if outcome.get("event") == event else ""
        # A recorded newer application still supersedes earlier events even
        # when its own person has since left. Honor legacy lastTriggeredDate.
        if sched.get("lastTriggeredDate") == date_key or existing_status == "applied":
            winner = True
            continue
        if existing_status in SCHEDULE_TERMINAL_STATUSES:
            continue
        current = now if fixed_clock else datetime.now()
        age = current.timestamp() - due.timestamp()
        if age < 0:
            continue
        if winner:
            _schedule_set_outcome(sched, due, "superseded", "Newer schedule already applied", current)
        elif age > SCHEDULE_CATCH_UP_SECONDS:
            previous_reason = outcome.get("reason") if existing_status in SCHEDULE_WAITING_STATUSES else ""
            reason = "Two-hour window expired" + (f" ({previous_reason})" if previous_reason else "")
            _schedule_set_outcome(sched, due, "expired", reason, current)
        elif manual_at and manual_at >= int(due.timestamp() * 1000):
            _schedule_set_outcome(sched, due, "manual_override", "Manual setpoint changed after due time", current)
        elif held:
            _schedule_set_outcome(sched, due, "waiting_hold", "Intimacy Hold active", current)
        elif away:
            _schedule_set_outcome(sched, due, "waiting_away", "Away preset active", current)
        elif _panel_target_guard_active(thermostat, now_ms=int(current.timestamp() * 1000)):
            _schedule_set_outcome(sched, due, "waiting_manual", "Recent manual adjustment", current)
        else:
            if sched["personEntityIds"] and states is None:
                # A single HA snapshot per scheduling pass. Unknown or stale
                # stored person states never authorize a conditioned schedule.
                ids = list({entity_id for _, _, item in events for entity_id in item["personEntityIds"]})
                states = _person_states_for_schedule(ids, thermostat, require_live=True)
            current = now if fixed_clock else datetime.now()
            age = current.timestamp() - due.timestamp()
            if age > SCHEDULE_CATCH_UP_SECONDS:
                _schedule_set_outcome(sched, due, "expired", "Two-hour window expired during presence check", current)
                continue
            if not _schedule_people_are_home(sched, thermostat, states=states):
                _schedule_set_outcome(sched, due, "waiting_presence", "No selected person confirmed home", current)
                continue
            target = _schedule_target_for_current_mode(updated, sched)
            pause = _normalize_pause_function(updated.get("pauseFunction"))
            if pause.get("active"):
                # Preserve the door safety pause; replace its saved comfort
                # target so Resume/door-close uses the new scheduled setting.
                pause["previousTargetTemp"] = target
                pause["previousLastComfortTarget"] = target
                updated["lastComfortTarget"] = target
                updated["pauseFunction"] = pause
                reason = f"{target}°F queued until door pause ends"
            else:
                updated["targetTemp"] = target
                updated["lastComfortTarget"] = target
                reason = f"{target}°F applied"
            if age >= 60:
                reason += " (catch-up)"
            sched["lastTriggeredDate"] = date_key
            _schedule_set_outcome(sched, due, "applied", reason, current)
            winner = True
    if schedules != _normalize_schedule_entries(thermostat.get("schedules")):
        updated["schedules"] = schedules
        return _merge_thermostat_state(updated)
    return thermostat


def _reconcile_schedule_edit(existing: object, incoming: object) -> list[dict]:
    """Keep server-owned execution metadata when a stale editor saves settings."""
    previous = {item["id"]: item for item in _normalize_schedule_entries(existing)}
    result = _normalize_schedule_entries(incoming)
    for sched in result:
        old = previous.get(sched["id"])
        sched["lastTriggeredDate"] = ""
        sched["lastOutcome"] = {}
        if old is not None and old["time"] == sched["time"]:
            sched["lastTriggeredDate"] = old["lastTriggeredDate"]
            if all(old.get(k) == sched.get(k) for k in ("enabled", "days", "heatSetpoint", "coolSetpoint", "personEntityIds")):
                sched["lastOutcome"] = old["lastOutcome"]
    return result


def _person_entity_ids_from_entries(entries: object) -> list[str]:
    ids: list[str] = []
    seen: set[str] = set()
    for person in entries or []:
        if not isinstance(person, dict):
            continue
        entity_id = str(person.get("entityId") or person.get("entity_id") or "").strip()
        if entity_id and entity_id not in seen:
            seen.add(entity_id)
            ids.append(entity_id)
    return ids


def _thermostat_person_entity_ids(thermostat: dict) -> list[str]:
    return _person_entity_ids_from_entries(thermostat.get("people") or [])


def _thermostat_auto_away_entity_ids(thermostat: dict) -> list[str]:
    return _person_entity_ids_from_entries(thermostat.get("autoAwayPeople") or [])


def _presence_state_confidently_away(value: object) -> bool:
    state = str(value or "").strip().lower()
    return state not in {"", "home", "unknown", "unavailable", "none", "null"}


def _clear_auto_away_pending(reason: str = "") -> None:
    with _AUTO_AWAY_PENDING_LOCK:
        since = float(_AUTO_AWAY_PENDING.get("since") or 0.0)
        if since and reason:
            print(f"Auto Away confirmation cancelled: {reason}", flush=True)
        _AUTO_AWAY_PENDING["since"] = 0.0
        _AUTO_AWAY_PENDING["entityIds"] = ()
        _AUTO_AWAY_PENDING["states"] = {}


def _auto_away_confirmation_ready(entity_ids: list[str], states: dict[str, str]) -> bool:
    signature = tuple(sorted(str(x or "").strip() for x in entity_ids if str(x or "").strip()))
    if not signature:
        _clear_auto_away_pending()
        return False
    now = time.monotonic()
    state_snapshot = {entity_id: str(states.get(entity_id) or "unknown").strip().lower() for entity_id in signature}
    with _AUTO_AWAY_PENDING_LOCK:
        pending_signature = tuple(_AUTO_AWAY_PENDING.get("entityIds") or ())
        since = float(_AUTO_AWAY_PENDING.get("since") or 0.0)
        if pending_signature != signature or since <= 0.0:
            _AUTO_AWAY_PENDING["since"] = now
            _AUTO_AWAY_PENDING["entityIds"] = signature
            _AUTO_AWAY_PENDING["states"] = state_snapshot
            print(
                f"Auto Away confirmation started: waiting {AUTO_AWAY_CONFIRM_SECONDS:g}s; states={state_snapshot}",
                flush=True,
            )
            return False
        _AUTO_AWAY_PENDING["states"] = state_snapshot
        if now - since < AUTO_AWAY_CONFIRM_SECONDS:
            return False
        _AUTO_AWAY_PENDING["since"] = 0.0
        _AUTO_AWAY_PENDING["entityIds"] = ()
        _AUTO_AWAY_PENDING["states"] = {}
    print(f"Auto Away confirmed after {AUTO_AWAY_CONFIRM_SECONDS:g}s; states={state_snapshot}", flush=True)
    return True


def _apply_presence_away_logic(thermostat: dict) -> dict:
    if _intimacy_hold_is_active(thermostat):
        _clear_auto_away_pending("Intimacy hold is active")
        return thermostat
    entity_ids = _thermostat_auto_away_entity_ids(thermostat)
    if not entity_ids:
        _clear_auto_away_pending("Auto Away has no configured people")
        return thermostat
    states = _person_states_for_schedule(entity_ids, thermostat)
    if not states:
        _clear_auto_away_pending("presence states are unavailable")
        return thermostat
    was_away = bool(thermostat.get("away"))
    home_entity_ids = [entity_id for entity_id in entity_ids if states.get(entity_id) == "home"]
    confidently_away_entity_ids = [
        entity_id for entity_id in entity_ids if _presence_state_confidently_away(states.get(entity_id))
    ]
    any_home = bool(home_entity_ids)
    all_confidently_away = len(confidently_away_entity_ids) == len(entity_ids)
    updated = dict(thermostat)
    away_source = str(updated.get("awaySource") or "").strip().lower()
    home_override = _normalize_presence_home_override(updated.get("presenceHomeOverride"))
    if home_override is None and updated.get("presenceHomeOverride"):
        # Timed Arriving holds expire here. Once expired, normal Auto Away/Home
        # logic below is allowed to put the thermostat back in Away if nobody is home.
        updated["presenceHomeOverride"] = None

    if any_home:
        _clear_auto_away_pending("at least one selected person is Home")
        home_override_reason = str((home_override or {}).get("reason") or "").strip().lower()
        if home_override and home_override_reason == "arriving":
            # Arriving may be armed before leaving, while the selected person is
            # still Home. Do not clear it on that initial Home report. Once a
            # complete away state has been observed during this Arriving window,
            # however, the next Home report is the actual return and must end the
            # temporary state immediately instead of leaving Arriving highlighted
            # for the rest of the two-hour timer.
            started_at = int(_number(home_override.get("startedAt"), 0, 0, None) or 0)
            away_observed_at = int(_number(home_override.get("awayObservedAt"), 0, 0, None) or 0)
            if away_observed_at > 0 and away_observed_at >= started_at:
                updated["presenceHomeOverride"] = None
                home_override = None
        elif home_override:
            # A real Home report releases a manual Return Home hold immediately,
            # even before its six-hour maximum duration has elapsed.
            updated["presenceHomeOverride"] = None
            home_override = None
        # Manual Away is also released by an actual NEW arrival. Do not cancel
        # a manual Away that was selected while somebody was already Home.
        manual_latch = _normalize_manual_away_presence_latch(updated.get("manualAwayPresenceLatch"))
        arrived_after_manual_away = bool(
            manual_latch and set(home_entity_ids).intersection(manual_latch.get("seenAway") or [])
        )
        if bool(updated.get("away")) and (
            away_source in {"presence", "auto", ""}
            or (away_source == "manual" and arrived_after_manual_away)
        ):
            updated["away"] = False
            updated["awaySource"] = "presence"
            updated["manualAwayPresenceLatch"] = None
            if updated.get("lastComfortTarget"):
                updated["targetTemp"] = updated.get("lastComfortTarget")
            print(f"Auto Home: selected arrival detected ({home_entity_ids}); previous source={away_source or 'auto'}", flush=True)
        elif bool(updated.get("away")) and away_source == "manual" and manual_latch:
            # A person who was initially Home may leave and return later.
            # Only that return should override an intentional manual Away.
            seen = set(manual_latch.get("seenAway") or [])
            for entity_id in entity_ids:
                if _presence_state_confidently_away(states.get(entity_id)):
                    seen.add(entity_id)
            manual_latch["seenAway"] = sorted(seen)
            updated["manualAwayPresenceLatch"] = manual_latch
    else:
        if bool(updated.get("away")) and away_source == "manual":
            manual_latch = _normalize_manual_away_presence_latch(updated.get("manualAwayPresenceLatch"))
            if manual_latch:
                seen = set(manual_latch.get("seenAway") or [])
                seen.update(confidently_away_entity_ids)
                manual_latch["seenAway"] = sorted(seen)
                updated["manualAwayPresenceLatch"] = manual_latch
        if home_override:
            _clear_auto_away_pending("timed Home override is active")
            # A Home override blocks Auto Away while all assigned people still
            # report Away/unknown. Manual Return Home lasts for at most six hours
            # (or until a real Home report); Arriving also remembers a confirmed departure so the next
            # Home report can end the trip and return the UI to Home immediately.
            home_override_reason = str(home_override.get("reason") or "").strip().lower()
            if home_override_reason == "arriving" and all_confidently_away:
                home_override = dict(home_override)
                if not int(_number(home_override.get("awayObservedAt"), 0, 0, None) or 0):
                    home_override["awayObservedAt"] = int(time.time() * 1000)
                home_override["awayObservedEntityIds"] = confidently_away_entity_ids
            updated["away"] = False
            updated["awaySource"] = ""
            updated["manualAwayPresenceLatch"] = None
            updated["presenceHomeOverride"] = home_override
        elif bool(updated.get("away")):
            _clear_auto_away_pending()
        elif away_source in {"presence", "auto", ""}:
            # Never interpret unknown/unavailable/missing HA presence as Away.
            # Every selected Auto-Away person must continuously report a
            # confident non-home state for the confirmation window.
            if not all_confidently_away:
                _clear_auto_away_pending("presence is not confidently Away for every selected person")
            elif _auto_away_confirmation_ready(entity_ids, states):
                updated["away"] = True
                updated["awaySource"] = "presence"
                updated["manualAwayPresenceLatch"] = None
    return _apply_away_setpoint_logic(updated, was_away=was_away)


def _pause_entry_open_state(entry: dict) -> bool:
    """Return True when a configured inside-door entry should pause comfort."""
    if not isinstance(entry, dict):
        return False
    state = str(entry.get("state") or "").strip().lower()
    domain = str(entry.get("domain") or _pause_function_domain_from_entity_id(entry.get("entityId"))).strip().lower()
    if state in {"", "unknown", "unavailable", "none", "null"}:
        return False
    if entry.get("isClosed") is True:
        return False
    if entry.get("isClosed") is False:
        return True
    if domain == "cover":
        if state in {"open", "opening"}:
            return True
        if state in {"closed", "closing"}:
            return False
        pos = entry.get("currentPosition")
        try:
            if pos is not None:
                return float(pos) > 0
        except (TypeError, ValueError):
            return False
    if state in {"on", "open", "opened", "opening", "true", "1", "detected", "triggered"}:
        return True
    return False


def _refresh_pause_function_entry_states(entries: list[dict]) -> list[dict]:
    if not entries:
        return []
    ha_url, token = _ha_credentials_from_panel_config()
    if not ha_url or not token:
        return entries
    refreshed: list[dict] = []
    for entry in entries:
        current = dict(entry)
        entity_id = str(current.get("entityId") or "").strip()
        if not entity_id:
            refreshed.append(current)
            continue
        try:
            item = _ha_state_cached(ha_url, token, entity_id, ttl=1.0)
            if isinstance(item, dict) and item.get("entity_id"):
                fresh = _normalize_generic_entity(item)
                # Refresh the live state/device class from HA and use HA's
                # friendly_name for display. Older saved configs sometimes have
                # the raw entity id or picker label in name; the popup should
                # show the actual Home Assistant friendly name when available.
                attrs = item.get("attributes") if isinstance(item.get("attributes"), dict) else {}
                saved_name = current.get("name") or current.get("friendlyName") or current.get("friendly_name")
                ha_name = attrs.get("friendly_name") or fresh.get("name")
                current.update(fresh)
                display_name = _preferred_ha_display_name(entity_id, ha_name, saved_name)
                current["name"] = display_name
                current["friendlyName"] = display_name
        except Exception as exc:
            print(f"Door pause state update failed for {entity_id}: {exc}", flush=True)
        refreshed.append(_normalize_pause_function_entry(current) or current)
    return refreshed


def _door_pause_away_target(thermostat: dict) -> int:
    return _away_target_for_current_mode(thermostat)


def _restore_from_door_pause(thermostat: dict, pause: dict) -> dict:
    restored = dict(thermostat)
    if pause.get("previousTargetTemp") is not None:
        restored["targetTemp"] = _number(pause.get("previousTargetTemp"), restored.get("targetTemp", 70), 45, 95)
    elif restored.get("lastComfortTarget") is not None:
        restored["targetTemp"] = _number(restored.get("lastComfortTarget"), restored.get("targetTemp", 70), 45, 95)
    if pause.get("previousLastComfortTarget") is not None:
        restored["lastComfortTarget"] = _number(pause.get("previousLastComfortTarget"), restored.get("targetTemp", 70), 45, 95)
    return restored


def _door_pause_countdown_allowed(thermostat: dict) -> bool:
    """Only let the comfort-pause countdown run while equipment is active.

    A door can be open all day while the thermostat is idle; that should show
    the open entry, but it should not burn down the timer or switch to away
    setpoints until cooling is actually cooling or heating is actually heating.
    Auto mode follows the currently active heat/cool side.
    """
    try:
        outputs = _thermostat_outputs(thermostat)
    except Exception:
        return False
    mode = _normalize_mode(thermostat.get("mode"), "")
    active_mode = _normalize_mode(thermostat.get("autoActiveMode"), "") if mode == "auto" else mode
    if active_mode == "cool" and bool(outputs.get("cool")):
        return True
    if active_mode == "heat" and bool(outputs.get("heat")):
        return True
    return False


def _apply_door_pause_logic(thermostat: dict) -> dict:
    """Apply the configured door countdown and temporary away setpoint.

    The selected entry and delay are persisted, but the active countdown,
    previous target and snooze state are runtime-only so normal sensor polling
    does not create extra SD-card writes.
    """
    t = _merge_thermostat_state(thermostat)
    pause = _normalize_pause_function(t.get("pauseFunction"))
    entries = pause.get("entries") or []
    if not entries:
        configured_entry = _configured_home_assistant_door_entry()
        if configured_entry:
            entries = [configured_entry]
    entries = _refresh_pause_function_entry_states(entries)
    pause["entries"] = entries
    if not entries:
        pause.update({
            "active": False,
            "pausedAt": 0,
            "previousTargetTemp": None,
            "previousLastComfortTarget": None,
            "activeEntityIds": [],
            "snoozeUntil": 0,
            "countdownAllowed": False,
            "countdownReason": "",
        })
        t["pauseFunction"] = pause
        return _merge_thermostat_state(t)

    now_ms = int(time.time() * 1000)
    duration_ms = _normalize_pause_function_duration(pause.get("durationMinutes"), 5) * 60000
    countdown_allowed = _door_pause_countdown_allowed(t)
    pause["countdownAllowed"] = bool(countdown_allowed)
    pause["countdownReason"] = "" if countdown_allowed else "waiting-for-active-hvac"

    open_entries: list[dict] = []
    for entry in entries:
        if _pause_entry_open_state(entry):
            if countdown_allowed or pause.get("active"):
                if not _number(entry.get("openedAt"), 0, 0):
                    entry["openedAt"] = now_ms
            else:
                # The entry is open, but the thermostat is idle or not actively
                # running the selected heat/cool side. Do not let the countdown
                # start or continue until equipment is actually running.
                entry["openedAt"] = 0
            open_entries.append(entry)
        else:
            entry["openedAt"] = 0

    if not open_entries:
        if pause.get("active"):
            t = _restore_from_door_pause(t, pause)
        pause.update({
            "active": False,
            "pausedAt": 0,
            "previousTargetTemp": None,
            "previousLastComfortTarget": None,
            "activeEntityIds": [],
            "snoozeUntil": 0,
            "countdownAllowed": False,
            "countdownReason": "",
        })
        t["pauseFunction"] = pause
        return _merge_thermostat_state(t)

    open_ids = [str(entry.get("entityId") or "") for entry in open_entries if str(entry.get("entityId") or "")]
    first_opened_at = min(int(_number(entry.get("openedAt"), now_ms, 0)) for entry in open_entries) if countdown_allowed else now_ms
    snooze_until = int(_number(pause.get("snoozeUntil"), 0, 0))

    if snooze_until and now_ms < snooze_until:
        if pause.get("active"):
            t = _restore_from_door_pause(t, pause)
        pause.update({
            "active": False,
            "pausedAt": 0,
            "previousTargetTemp": None,
            "previousLastComfortTarget": None,
            "activeEntityIds": [],
            "countdownAllowed": False,
            "countdownReason": "",
        })
    elif not bool(t.get("away")):
        if pause.get("active"):
            t["targetTemp"] = _door_pause_away_target(t)
            pause["activeEntityIds"] = open_ids
        elif not countdown_allowed:
            pause.update({
                "active": False,
                "pausedAt": 0,
                "previousTargetTemp": None,
                "previousLastComfortTarget": None,
                "activeEntityIds": [],
            })
        elif now_ms - first_opened_at >= duration_ms:
            pause["active"] = True
            pause["pausedAt"] = now_ms
            pause["previousTargetTemp"] = _number(t.get("targetTemp"), 70, 45, 95)
            pause["previousLastComfortTarget"] = _number(t.get("lastComfortTarget"), t.get("targetTemp", 70), 45, 95)
            pause["activeEntityIds"] = open_ids
            pause["snoozeUntil"] = 0
            t["targetTemp"] = _door_pause_away_target(t)
    else:
        # Already away: show the door state/countdown, but do not create a
        # second pause state over away mode.
        if pause.get("active"):
            t = _restore_from_door_pause(t, pause)
        pause.update({
            "active": False,
            "pausedAt": 0,
            "previousTargetTemp": None,
            "previousLastComfortTarget": None,
            "activeEntityIds": [],
            "countdownAllowed": False,
            "countdownReason": "",
        })

    if snooze_until and now_ms >= snooze_until:
        pause["snoozeUntil"] = 0
    t["pauseFunction"] = pause
    return _merge_thermostat_state(t)


def _apply_door_pause_snooze_request(existing: dict, minutes: object = None) -> dict:
    t = _merge_thermostat_state(existing)
    pause = _normalize_pause_function(t.get("pauseFunction"))

    # Some older/current configs keep the selected door only under
    # integrations.homeAssistant.doorEntity.  If pauseFunction.entries is empty,
    # _merge_thermostat_state intentionally clears runtime pause fields, including
    # snoozeUntil.  Hydrate the configured door before saving the snooze so a
    # snooze tap does not appear to work locally and then immediately re-open the
    # comfort-pause alert on the next backend status/control-loop pass.
    if not pause.get("entries"):
        configured_entry = _configured_home_assistant_door_entry()
        if configured_entry:
            pause["entries"] = [configured_entry]

    configured_minutes = _normalize_pause_function_duration(pause.get("durationMinutes"), 5)
    snooze_minutes = (
        configured_minutes
        if minutes in (None, "")
        else _normalize_pause_function_duration(minutes, configured_minutes)
    )
    now_ms = int(time.time() * 1000)
    history = [x for x in pause.get("resumeHistory", []) if now_ms - 3600000 < x <= now_ms]
    limit = int(pause.get("maxResumesPerHour", 0))
    if limit and len(history) >= limit:
        pause["resumeHistory"] = history
        pause["resumeLimitReached"] = True
        pause["resumeNextAvailableAt"] = int(min(history) + 3600000)
        t["pauseFunction"] = pause
        return _merge_thermostat_state(t)
    pause["resumeHistory"] = history + [now_ms]
    pause["resumeLimitReached"] = False
    pause["resumeNextAvailableAt"] = 0
    if pause.get("active"):
        t = _restore_from_door_pause(t, pause)
    for entry in pause.get("entries") or []:
        if _pause_entry_open_state(entry):
            entry["openedAt"] = now_ms
    pause.update({
        "active": False,
        "pausedAt": 0,
        "previousTargetTemp": None,
        "previousLastComfortTarget": None,
        "activeEntityIds": [],
        "snoozeUntil": now_ms + snooze_minutes * 60000,
        "countdownAllowed": False,
        "countdownReason": "resumed",
    })
    t["pauseFunction"] = pause
    return _merge_thermostat_state(t)


def _thermostat_control_generation_snapshot() -> int:
    with _THERMOSTAT_RECORD_LOCK:
        return int(_THERMOSTAT_CONTROL_GENERATION)


def _calculate_runtime_thermostat_logic(record: dict, *, notify: bool = True) -> tuple[dict, bool]:
    """Calculate one runtime pass without committing its final full snapshot.

    Several sensor helpers update their own narrow runtime fields while they
    run. The final door/presence/schedule snapshot is committed separately so
    it can be rejected if an explicit thermostat command arrived during any of
    the slower Home Assistant work.
    """
    thermostat = record.get("thermostat") or {}
    was_away = bool(thermostat.get("away"))
    thermostat = _clear_expired_virtual_temp_override(thermostat)

    if not _virtual_temp_override_active(thermostat):
        room_mode = _room_temp_control_mode(thermostat)
        if room_mode == "external":
            # External means the selected Home Assistant sensor/climate entity is
            # primary. Onboard sensors remain a safety fallback if HA is missing.
            before_ha = thermostat
            thermostat = _apply_selected_ha_temperature_sensor_if_needed(thermostat, commit=False)
            if thermostat is before_ha and LOCAL_TEMP_SENSOR_ENABLED:
                thermostat = _apply_local_temperature_sensor_if_needed(
                    {"thermostat": thermostat}, force_use=True, commit=False
                )
        else:
            # Internal means the onboard HDC2080 pair is primary. Keep HA only as
            # a fallback when neither onboard sensor can provide a trusted value.
            if LOCAL_TEMP_SENSOR_ENABLED:
                sensor = _read_local_temperature_sensor()
                if sensor.get("available") and sensor.get("temperatureF") is not None:
                    thermostat = _apply_local_temperature_sensor_if_needed(
                        {"thermostat": thermostat}, sensor=sensor, force_use=True, commit=False
                    )
                else:
                    thermostat = _apply_selected_ha_temperature_sensor_if_needed(thermostat, commit=False)
            else:
                thermostat = _apply_selected_ha_temperature_sensor_if_needed(thermostat, commit=False)

    thermostat = _apply_selected_ha_outdoor_temperature_sensor_if_needed(thermostat, commit=False)
    thermostat, intimacy_active, intimacy_changed = _apply_intimacy_hold_runtime(thermostat)
    if intimacy_active:
        # Keep temperature sensors and hardware safety alive, but do not let any
        # comfort automation mutate the held setpoint while this override is on.
        held = _apply_thermostat_schedules(thermostat)
        return held, intimacy_changed or held != thermostat

    updated = _apply_presence_away_logic(thermostat)
    # Complete the pre-Away restoration BEFORE scheduling. A second restore
    # after the schedule used to undo a successfully applied setpoint while
    # still marking that schedule as triggered for the day.
    updated = _apply_away_setpoint_logic(updated, was_away=was_away, finalize_restore=True)
    updated = _apply_door_pause_logic(updated)
    updated = _apply_comfort_auto_switch_logic(updated, notify=notify)
    scheduled = _apply_thermostat_schedules(updated)
    scheduled = _apply_away_setpoint_logic(scheduled, finalize_restore=True)
    return scheduled, (intimacy_changed or scheduled != updated
                       or was_away != bool(scheduled.get("away"))
                       or thermostat.get("preAwayTargetTemp") != scheduled.get("preAwayTargetTemp"))


def _apply_runtime_thermostat_logic(record: dict | None = None, *, notify: bool = True) -> dict:
    """Apply runtime logic without allowing a stale poll to undo a command.

    The old control-loop flow read a complete thermostat snapshot, waited on
    Home Assistant door/sensor calls, and then wrote that old snapshot back.
    If Resume, a setpoint change, or a mode change happened during that wait,
    the background pass could overwrite it a moment later. That exactly caused
    the comfort-pause popup to disappear and immediately return.

    Always begin from a fresh record and retry when the explicit-control
    generation changes. The final generation check and write share the record
    lock, closing the last check/write race without holding the lock during HA
    network requests.
    """
    del record  # Callers may still pass the historical argument; a fresh snapshot is required.
    for _attempt in range(3):
        with _THERMOSTAT_RECORD_LOCK:
            generation = int(_THERMOSTAT_CONTROL_GENERATION)
            working_record = _read_thermostat_record()

        original = working_record.get("thermostat") or {}
        updated, persist = _calculate_runtime_thermostat_logic(working_record, notify=notify)

        with _THERMOSTAT_RECORD_LOCK:
            if generation != _THERMOSTAT_CONTROL_GENERATION:
                continue
            current = _read_thermostat_record().get("thermostat") or {}
            # Another runtime caller can commit a schedule without changing the
            # explicit-control generation. Retry rather than replay or erase it.
            if any(current.get(key) != original.get(key) for key in (
                "schedules", "targetRevision", "modeRevision", "away", "preAwayTargetTemp"
            )):
                continue
            if updated != original:
                saved = _write_thermostat_record(updated, persist=persist)
                updated = saved.get("thermostat") or updated
                previous_outcomes = {item["id"]: item.get("lastOutcome") for item in _normalize_schedule_entries(original.get("schedules"))}
                for item in _normalize_schedule_entries(updated.get("schedules")):
                    outcome = item.get("lastOutcome")
                    if outcome and outcome != previous_outcomes.get(item["id"]):
                        print(f"Schedule {item['name']!r} [{outcome['event']}]: {outcome['status']} — {outcome['reason']}", flush=True)
            return updated

    # Rapid consecutive commands are more important than this background pass.
    # Return the newest authoritative state and let the next loop retry instead
    # of committing any calculation that was repeatedly made stale.
    return _read_thermostat_record().get("thermostat") or {}


def _apply_thermal_safety_runtime_logic(record: dict) -> dict:
    """Refresh only the room-temperature source needed by HVAC safety limits.

    During CPU overheat protection we deliberately skip outdoor weather,
    presence, schedules, door-pause processing, comfort switching, and other
    normal runtime work. The selected room sensor remains alive because the
    safety-low and safety-high protections still require a trustworthy room
    temperature.
    """
    thermostat = record.get("thermostat") or {}
    thermostat = _clear_expired_virtual_temp_override(thermostat)
    if _virtual_temp_override_active(thermostat):
        return thermostat

    room_mode = _room_temp_control_mode(thermostat)
    if room_mode == "external":
        before_ha = thermostat
        thermostat = _apply_selected_ha_temperature_sensor_if_needed(thermostat)
        if thermostat is before_ha and LOCAL_TEMP_SENSOR_ENABLED:
            thermostat = _apply_local_temperature_sensor_if_needed(
                {"thermostat": thermostat}, force_use=True
            )
        return thermostat

    if LOCAL_TEMP_SENSOR_ENABLED:
        sensor = _read_local_temperature_sensor()
        if sensor.get("available") and sensor.get("temperatureF") is not None:
            return _apply_local_temperature_sensor_if_needed(
                {"thermostat": thermostat}, sensor=sensor, force_use=True
            )
    return _apply_selected_ha_temperature_sensor_if_needed(thermostat)


def _mark_thermostat_equipment_run(outputs: dict) -> None:
    now_ms = int(time.time() * 1000)
    try:
        # Keep the read/modify/write transaction atomic. Multiple output workers
        # can otherwise write stale relay markers over a newer thermostat state.
        with _THERMOSTAT_RECORD_LOCK:
            current = _read_thermostat_record()["thermostat"]
            changes: dict[str, float | bool] = {}
            was_heating = bool(current.get("heatRelayWasOn"))
            is_heating = bool(outputs.get("heat"))
            was_cooling = bool(current.get("coolRelayWasOn"))
            is_cooling = bool(outputs.get("cool"))

            if is_heating:
                changes["equipmentLastHeatRunAt"] = now_ms
                changes["lastHeatRunAt"] = now_ms
                changes["heatRelayWasOn"] = True
                if (not was_heating) or not _number(current.get("heatCycleStartedAt"), 0, 0):
                    changes["heatCycleStartedAt"] = now_ms
                    changes["heatCycleStoppedAt"] = 0
            elif was_heating:
                changes["heatRelayWasOn"] = False
                changes["heatCycleStartedAt"] = 0
                changes["heatCycleStoppedAt"] = now_ms

            if is_cooling:
                changes["equipmentLastCoolRunAt"] = now_ms
                changes["lastCoolRunAt"] = now_ms
                changes["coolRelayWasOn"] = True
                changes["coolFanHoldUntil"] = 0
                if (not was_cooling) or not _number(current.get("coolCycleStartedAt"), 0, 0):
                    changes["coolCycleStartedAt"] = now_ms
                    changes["coolCycleStoppedAt"] = 0
            elif was_cooling:
                remain_minutes = _number(current.get("coolFanRemainOnMinutes"), 2, 0, 15)
                changes["coolRelayWasOn"] = False
                changes["coolCycleStartedAt"] = 0
                changes["coolCycleStoppedAt"] = now_ms
                changes["coolFanHoldUntil"] = int(now_ms + remain_minutes * 60000) if remain_minutes > 0 else 0
            elif _number(current.get("coolFanHoldUntil"), 0, 0) and _number(current.get("coolFanHoldUntil"), 0, 0) <= now_ms:
                changes["coolFanHoldUntil"] = 0

            if not changes:
                return
            updated = {**current, **changes}
            _write_thermostat_record(updated, persist=False)
    except Exception as exc:
        print(f"Unable to mark HVAC equipment runtime: {exc}", flush=True)


def _minimum_cycle_runtime_ms(thermostat: dict, kind: str) -> int:
    key = "heatMinimumRuntimeMinutes" if kind == "heat" else "coolMinimumRuntimeMinutes"
    minutes = _number(thermostat.get(key), 2, 1, 30)
    return int(minutes * 60000)


def _apply_minimum_cycle_protection(
    thermostat: dict,
    *,
    kind: str,
    requested_on: bool,
    active_mode: str,
    safety_mode: str,
    now_ms: int,
    was_on: bool | None = None,
) -> tuple[bool, int, str]:
    """Apply minimum-on and minimum-off protection for one HVAC side.

    The configured value is intentionally used for both directions: once the
    side starts, it stays on for that many minutes during normal thermostat
    control; once it stops, it must remain off that many minutes before a
    normal restart. Manual Off, lockout buttons, opposite-mode changeover
    lockouts, and safety calls are allowed to shut equipment down.
    """
    kind = "heat" if kind == "heat" else "cool"
    locked = bool(thermostat.get("heatLocked" if kind == "heat" else "coolLocked"))
    relay_key = "heatRelayWasOn" if kind == "heat" else "coolRelayWasOn"
    started_key = "heatCycleStartedAt" if kind == "heat" else "coolCycleStartedAt"
    stopped_key = "heatCycleStoppedAt" if kind == "heat" else "coolCycleStoppedAt"
    was_on = bool(thermostat.get(relay_key)) if was_on is None else bool(was_on)
    min_ms = _minimum_cycle_runtime_ms(thermostat, kind)

    if locked or active_mode == "off":
        return False, 0, ""

    # Do not keep running a side just because it had been running if the user
    # changed modes, a changeover lockout is active, or safety needs the other
    # side. Minimum runtime only extends normal operation for the current side.
    may_extend_current_run = active_mode == kind and (not safety_mode or safety_mode == kind)
    if was_on and not requested_on and may_extend_current_run:
        # Older runtime records, external-output races, or a service restart can
        # leave relayWasOn=true without a cycle start marker. Still protect the
        # compressor and show the countdown immediately instead of silently
        # dropping the minimum-runtime hold. The async/control-loop marker will
        # write the synthesized start on its next pass.
        started_at = _number(thermostat.get(started_key), 0, 0)
        if started_at <= 0:
            started_at = now_ms
        until = int(started_at + min_ms)
        if until > now_ms:
            return True, until, "minimum-runtime"

    # Safety heat/cool must still be able to start immediately. Normal comfort
    # calls wait until the side has been off for the same configured duration.
    if (not was_on) and requested_on and not safety_mode:
        stopped_at = _number(thermostat.get(stopped_key), 0, 0)
        if stopped_at > 0:
            until = int(stopped_at + min_ms)
            if until > now_ms:
                return False, until, "minimum-off"

    return requested_on, 0, ""




def _normalize_fan_for_active_cooling(thermostat: dict) -> dict:
    """Cooling must always keep fan mode at Auto or On; Off is not valid."""
    if not isinstance(thermostat, dict):
        return thermostat
    if str(thermostat.get("fan") or "auto").strip().lower() != "off":
        return thermostat
    probe = dict(thermostat)
    probe["fan"] = "auto"
    try:
        outputs = _thermostat_outputs(probe)
    except Exception:
        outputs = {}
    if bool(outputs.get("cool")) or str(outputs.get("hvacAction") or "").lower() == "cooling":
        thermostat = dict(thermostat)
        thermostat["fan"] = "auto"
    return thermostat

def _thermostat_outputs(thermostat: dict, *, ignore_thermal_protection: bool = False) -> dict:
    thermal_protection = _thermal_protection_status() if not ignore_thermal_protection else {"active": False}
    if thermal_protection.get("active"):
        # Preserve the configured safety low/high protection while suppressing
        # every normal comfort call, fan request, fan hold, schedule, and manual
        # changeover request. Setting mode to Off still allows the established
        # safetyMode block below to energize emergency heat/cool when the room is
        # outside its configured safe range.
        safety_only = dict(thermostat or {})
        safety_only.update({
            "mode": "off",
            "fan": "off",
            "coolFanHoldUntil": 0,
            "manualPendingMode": "",
            "manualLockoutUntil": 0,
            "autoPendingMode": "",
            "autoLockoutUntil": 0,
        })
        outputs = _thermostat_outputs(safety_only, ignore_thermal_protection=True)
        outputs.update({
            "thermalProtection": True,
            "normalOperationsSuspended": True,
            "thermalProtectionMode": "safety-only",
        })
        return outputs

    mode = _allowed_mode_for_locks(_normalize_mode(thermostat.get("mode"), "cool"), thermostat, "cool")
    active_mode = thermostat.get("autoActiveMode") if mode == "auto" else mode
    active_mode = _normalize_mode(active_mode, "cool")
    current = _number(thermostat.get("currentTemp"), 70)
    target = _number(thermostat.get("targetTemp"), 70)
    safety_low = _number(thermostat.get("safetyLow"), thermostat.get("awayHeat", 55), 45, 93)
    safety_high = _number(thermostat.get("safetyHigh"), thermostat.get("awayCool", 85), safety_low + 2, 95)
    safety_mode = ""
    if current < safety_low and not thermostat.get("heatLocked"):
        safety_mode = "heat"
    elif current > safety_high and not thermostat.get("coolLocked"):
        safety_mode = "cool"
    if safety_mode:
        active_mode = safety_mode
        target = safety_low if safety_mode == "heat" else safety_high
    differential = 0 if safety_mode else _number(thermostat.get("temperatureDifferential"), 0, 0, 5)
    heat_was_on = _known_equipment_output_on(thermostat, "heat")
    cool_was_on = _known_equipment_output_on(thermostat, "cool")

    # Temperature differential remains the START threshold.  Once equipment is
    # running, use a small built-in run-through hysteresis so sensor rounding or
    # a one-tenth-degree bounce at the setpoint cannot immediately stop the
    # compressor and then strand the room behind the minimum-off timer.
    #
    # Example with a 74F cooling target and differential 0:
    # - start cooling when the room rises above 74F
    # - once running, continue through 74F until the room reaches 73.5F
    #
    # Heating is symmetric: with a 70F target it continues to 70.5F.
    # Safety heat/cool intentionally keeps exact safety thresholds.
    run_hysteresis_f = 0.0 if safety_mode else 0.5
    heat_start_threshold = target - differential
    cool_start_threshold = target + differential
    heat_stop_threshold = target + run_hysteresis_f
    cool_stop_threshold = target - run_hysteresis_f
    starting_heat_call = current <= heat_start_threshold if differential > 0 else current < target
    starting_cool_call = current >= cool_start_threshold if differential > 0 else current > target
    heat = (
        (not thermostat.get("heatLocked"))
        and active_mode == "heat"
        and (current < heat_stop_threshold if heat_was_on else starting_heat_call)
    )
    cool = (
        (not thermostat.get("coolLocked"))
        and active_mode == "cool"
        and (current > cool_stop_threshold if cool_was_on else starting_cool_call)
    )
    pending_mode = ""
    manual_lockout_until = 0
    now_ms = int(time.time() * 1000)
    state_pending, state_until = _active_manual_changeover_pending(thermostat, now_ms=now_ms)
    if not safety_mode and mode != "auto" and state_pending in {"heat", "cool"}:
        pending_mode = state_pending
        manual_lockout_until = state_until
        heat = False
        cool = False
        active_mode = "lockout"
    # Do not infer a new manual changeover delay from old opposite-run timestamps
    # during every normal output calculation. The control handler arms
    # manualPendingMode/manualLockoutUntil only when the selected mode actually
    # changes. Recomputing it here made an already-selected Cool mode suddenly
    # enter "Cool Delay" after a repeated HA/status command or a late runtime
    # marker, even though no Heat -> Cool transition had occurred.
    heat_cycle_until = 0
    cool_cycle_until = 0
    heat_cycle_reason = ""
    cool_cycle_reason = ""
    heat, heat_cycle_until, heat_cycle_reason = _apply_minimum_cycle_protection(
        thermostat,
        kind="heat",
        requested_on=heat,
        active_mode=active_mode,
        safety_mode=safety_mode,
        now_ms=now_ms,
        was_on=heat_was_on,
    )
    cool, cool_cycle_until, cool_cycle_reason = _apply_minimum_cycle_protection(
        thermostat,
        kind="cool",
        requested_on=cool,
        active_mode=active_mode,
        safety_mode=safety_mode,
        now_ms=now_ms,
        was_on=cool_was_on,
    )
    if heat and cool:
        # Heat and cool must never be energized together. Favor the current
        # active/safety mode, otherwise fail safe by dropping cooling.
        if active_mode == "cool" or safety_mode == "cool":
            heat = False
        else:
            cool = False
    cycle_until = max(heat_cycle_until, cool_cycle_until)
    cycle_mode = "heat" if heat_cycle_until >= cool_cycle_until and heat_cycle_until else "cool" if cool_cycle_until else ""
    cycle_reason = heat_cycle_reason if cycle_mode == "heat" else cool_cycle_reason if cycle_mode == "cool" else ""

    active_hold_until = _number(thermostat.get("coolFanHoldUntil"), 0, 0)
    remain_minutes = _number(thermostat.get("coolFanRemainOnMinutes"), 2, 0, 15)
    # If cooling was on in the last control pass and this pass turns cooling
    # off, keep the fan output high immediately. _mark_thermostat_equipment_run
    # will then write coolFanHoldUntil, but the relay never sees a false/true
    # blip in between.
    starting_cool_fan_hold = cool_was_on and (not cool) and remain_minutes > 0
    cooling_fan_hold = (not cool) and (active_hold_until > now_ms or starting_cool_fan_hold)
    fan = bool(cool or cooling_fan_hold or thermostat.get("fan") == "on")
    action = "heating" if heat else "cooling" if cool else "fan" if fan else "idle"
    return {
        "fan": fan,
        "heat": heat,
        "cool": cool,
        "coolingFanHold": cooling_fan_hold,
        "hvacAction": action,
        "controlMode": active_mode,
        "safetyMode": safety_mode,
        "pendingMode": pending_mode,
        "manualLockoutUntil": manual_lockout_until,
        "minimumCycleUntil": cycle_until,
        "minimumCycleMode": cycle_mode,
        "minimumCycleReason": cycle_reason,
        "thermalProtection": False,
        "normalOperationsSuspended": False,
        "thermalProtectionMode": "normal",
    }

def _thermostat_status_payload(*, refresh_runtime: bool = False, apply_hardware: bool = False) -> dict:
    serial = _stable_panel_serial()
    sw_version = _read_version_value()
    record = _read_thermostat_record()
    thermal_protection = _thermal_protection_status()
    if refresh_runtime:
        thermostat = (
            _apply_thermal_safety_runtime_logic(record)
            if thermal_protection.get("active")
            else _apply_runtime_thermostat_logic(record)
        )
        record = _read_thermostat_record()
        record["thermostat"] = thermostat
    else:
        thermostat = record["thermostat"]
    if not thermal_protection.get("active"):
        try:
            thermostat = _refresh_person_tracking_states(thermostat)
        except Exception as exc:
            # Person state refresh is helpful for the UI, but it must never make the
            # thermostat status endpoint fail or make the native app boot with blank
            # information. Keep the last saved thermostat record if HA/person refresh
            # has a bad value or an unexpected schema issue.
            print(f"Person tracking refresh skipped: {exc}", flush=True)
    outputs = _thermostat_outputs(thermostat)
    thermal_protection = _thermal_protection_status(refresh=False)
    if (bool(outputs.get("cool")) or str(outputs.get("hvacAction") or "").lower() == "cooling") and str(thermostat.get("fan") or "auto").lower() == "off":
        thermostat = dict(thermostat)
        thermostat["fan"] = "auto"
    if apply_hardware:
        _apply_thermostat_outputs_to_hardware(outputs, thermostat)
    hvac_mode = thermostat["mode"] if thermostat["mode"] in {"off", "heat", "cool"} else str(thermostat.get("autoActiveMode") or "cool")
    presence_override = _normalize_presence_home_override(thermostat.get("presenceHomeOverride"))
    preset_mode = (
        "away"
        if thermostat.get("away")
        else str(presence_override.get("reason") or "home").strip().lower()
        if presence_override and str(presence_override.get("reason") or "").strip().lower() in {"arriving", "babysitter"}
        else "home"
    )
    sync_status = _sync_status_payload()
    config_web_portal = _config_web_portal_status_payload()
    assistant_config = _assistant_config_payload()
    jarvis_volume_percent = int(assistant_config.get("announcementVolumePercent") or 45)
    jarvis_volume_level = round(jarvis_volume_percent / 100.0, 2)
    thermostat_detail = {
        **thermostat,
        "current_temperature": thermostat["currentTemp"],
        "currentTempUpdatedAt": thermostat.get("currentTempUpdatedAt", 0),
        "current_temp_updated_at": thermostat.get("currentTempUpdatedAt", 0),
        "target_temperature": thermostat["targetTemp"],
        "temperature": thermostat["targetTemp"],
        "hvac_mode": hvac_mode,
        "hvacMode": hvac_mode,
        "hvac_action": outputs["hvacAction"],
        "hvacAction": outputs["hvacAction"],
        "fan_mode": thermostat["fan"],
        "fanMode": thermostat["fan"],
        "preset_mode": preset_mode,
        "presetMode": preset_mode,
        "heatLocked": bool(thermostat.get("heatLocked")),
        "coolLocked": bool(thermostat.get("coolLocked")),
        "people": thermostat.get("people") or [],
        "autoAwayPeople": thermostat.get("autoAwayPeople") or [],
        "hvac_modes": _available_hvac_modes(thermostat),
        "hvacModes": _available_hvac_modes(thermostat),
        "outdoor_temperature": thermostat["outdoorTemp"],
        "outdoorWindSpeed": thermostat.get("outdoorWindSpeed", 0),
        "outdoor_wind_speed": thermostat.get("outdoorWindSpeed", 0),
        "outdoorWindUnit": thermostat.get("outdoorWindUnit", "mph"),
        "outdoor_wind_unit": thermostat.get("outdoorWindUnit", "mph"),
        "safetyMode": outputs.get("safetyMode", ""),
        "minimumCycleUntil": outputs.get("minimumCycleUntil", 0),
        "minimumCycleMode": outputs.get("minimumCycleMode", ""),
        "minimumCycleReason": outputs.get("minimumCycleReason", ""),
        "coolingFanHold": outputs.get("coolingFanHold", False),
        "coolFanHoldUntil": thermostat.get("coolFanHoldUntil", 0),
        "schedules": thermostat.get("schedules") or [],
        "airControlMode": _normalize_air_control_mode(thermostat.get("airControlMode")),
        "roomTempControlMode": _room_temp_control_mode(thermostat),
        "heatControlMode": _equipment_control_mode(thermostat, "heat"),
        "coolControlMode": _equipment_control_mode(thermostat, "cool"),
        "fanControlMode": _equipment_control_mode(thermostat, "fan"),
        "externalHeatEntity": _external_air_entity_status(thermostat, "heat"),
        "externalCoolEntity": _external_air_entity_status(thermostat, "cool"),
        "externalFanEntity": _external_air_entity_status(thermostat, "fan"),
        "relays": {"fan": outputs["fan"], "heat": outputs["heat"], "cool": outputs["cool"]},
        "outputs": outputs,
        "serial": serial,
        "unique_id": serial,
        "id": serial,
        "hardware_id": serial,
        "mac_address": _primary_mac_address(),
        "manufacturer": "IHA",
        "model": "Smart Thermostat Wall Panel",
        "sw_version": sw_version,
        "swVersion": sw_version,
        "sync": sync_status,
        "syncArmed": bool(sync_status.get("active")),
        "syncRemainingSeconds": int(sync_status.get("remainingSeconds") or 0),
        "configWebPortal": config_web_portal,
        "config_web_portal": config_web_portal,
        "jarvisVolumePercent": jarvis_volume_percent,
        "jarvis_volume_percent": jarvis_volume_percent,
        "jarvisVolumeLevel": jarvis_volume_level,
        "jarvis_volume_level": jarvis_volume_level,
        "jarvis": {
            "enabled": bool(assistant_config.get("enabled", True)),
            "agentId": str(assistant_config.get("agentId") or ""),
            "ttsEntityId": str(assistant_config.get("ttsEntityId") or ""),
            "mediaPlayerId": str(assistant_config.get("mediaPlayerId") or ""),
            "effectiveMediaPlayerId": str(assistant_config.get("effectiveMediaPlayerId") or ""),
            "language": str(assistant_config.get("language") or "en-US"),
            "speak": bool(assistant_config.get("speak", True)),
            "showResponseText": bool(assistant_config.get("showResponseText", True)),
            "responseHoldSeconds": float(assistant_config.get("responseHoldSeconds") or 0.0),
            "announcementVolumePercent": jarvis_volume_percent,
            "haCloudTtsVoice": str(assistant_config.get("haCloudTtsVoice") or "JennyNeural"),
        },
        "thermalProtection": thermal_protection,
        "thermal_protection": thermal_protection,
        "screenLock": _screen_lock_status_payload(),
        "screen_lock": _screen_lock_status_payload(),
    }
    payload = {
        "ok": True,
        "version": record["version"],
        "updatedAt": record["updatedAt"],
        "name": thermostat.get("name") or "IHA Thermostat",
        "serial": serial,
        "unique_id": serial,
        "id": serial,
        "hardware_id": serial,
        "mac_address": _primary_mac_address(),
        "manufacturer": "IHA",
        "model": "Smart Thermostat Wall Panel",
        "sw_version": sw_version,
        "swVersion": sw_version,
        "thermostat": thermostat_detail,
        # Home Assistant integration payload. Older panel builds returned the
        # thermostat details under `thermostat`; the HA custom integration reads
        # `climate`. Keep both so the wall UI and HA stay in sync.
        "climate": thermostat_detail,
        "outputs": outputs,
        "currentTemp": thermostat["currentTemp"],
        "targetTemp": thermostat["targetTemp"],
        "current_temperature": thermostat["currentTemp"],
        "currentTempUpdatedAt": thermostat.get("currentTempUpdatedAt", 0),
        "current_temp_updated_at": thermostat.get("currentTempUpdatedAt", 0),
        "target_temperature": thermostat["targetTemp"],
        "temperature": thermostat["targetTemp"],
        "mode": thermostat["mode"],
        "hvac_mode": hvac_mode,
        "hvacMode": hvac_mode,
        "hvac_action": outputs["hvacAction"],
        "hvacAction": outputs["hvacAction"],
        "fan": thermostat["fan"],
        "fan_mode": thermostat["fan"],
        "fanMode": thermostat["fan"],
        "preset_mode": preset_mode,
        "presetMode": preset_mode,
        "away": thermostat.get("away"),
        "heatLocked": bool(thermostat.get("heatLocked")),
        "coolLocked": bool(thermostat.get("coolLocked")),
        "people": thermostat.get("people") or [],
        "autoAwayPeople": thermostat.get("autoAwayPeople") or [],
        "hvac_modes": _available_hvac_modes(thermostat),
        "hvacModes": _available_hvac_modes(thermostat),
        "humidity": thermostat["humidity"],
        "outdoorTemp": thermostat["outdoorTemp"],
        "outdoor_temperature": thermostat["outdoorTemp"],
        "outdoorWindSpeed": thermostat.get("outdoorWindSpeed", 0),
        "outdoor_wind_speed": thermostat.get("outdoorWindSpeed", 0),
        "outdoorWindUnit": thermostat.get("outdoorWindUnit", "mph"),
        "outdoor_wind_unit": thermostat.get("outdoorWindUnit", "mph"),
        "safetyMode": outputs.get("safetyMode", ""),
        "minimumCycleUntil": outputs.get("minimumCycleUntil", 0),
        "minimumCycleMode": outputs.get("minimumCycleMode", ""),
        "minimumCycleReason": outputs.get("minimumCycleReason", ""),
        "coolingFanHold": outputs.get("coolingFanHold", False),
        "coolFanHoldUntil": thermostat.get("coolFanHoldUntil", 0),
        "schedules": thermostat.get("schedules") or [],
        "airControlMode": _normalize_air_control_mode(thermostat.get("airControlMode")),
        "roomTempControlMode": _room_temp_control_mode(thermostat),
        "heatControlMode": _equipment_control_mode(thermostat, "heat"),
        "coolControlMode": _equipment_control_mode(thermostat, "cool"),
        "fanControlMode": _equipment_control_mode(thermostat, "fan"),
        "externalHeatEntity": _external_air_entity_status(thermostat, "heat"),
        "externalCoolEntity": _external_air_entity_status(thermostat, "cool"),
        "externalFanEntity": _external_air_entity_status(thermostat, "fan"),
        "relays": {"fan": outputs["fan"], "heat": outputs["heat"], "cool": outputs["cool"]},
        "relayFan": outputs["fan"],
        "relayHeat": outputs["heat"],
        "relayCool": outputs["cool"],
        "sync": sync_status,
        "syncArmed": bool(sync_status.get("active")),
        "syncRemainingSeconds": int(sync_status.get("remainingSeconds") or 0),
        "configWebPortal": config_web_portal,
        "config_web_portal": config_web_portal,
        "jarvisVolumePercent": jarvis_volume_percent,
        "jarvis_volume_percent": jarvis_volume_percent,
        "jarvisVolumeLevel": jarvis_volume_level,
        "jarvis_volume_level": jarvis_volume_level,
        "jarvis": {
            "enabled": bool(assistant_config.get("enabled", True)),
            "agentId": str(assistant_config.get("agentId") or ""),
            "ttsEntityId": str(assistant_config.get("ttsEntityId") or ""),
            "mediaPlayerId": str(assistant_config.get("mediaPlayerId") or ""),
            "effectiveMediaPlayerId": str(assistant_config.get("effectiveMediaPlayerId") or ""),
            "language": str(assistant_config.get("language") or "en-US"),
            "speak": bool(assistant_config.get("speak", True)),
            "showResponseText": bool(assistant_config.get("showResponseText", True)),
            "responseHoldSeconds": float(assistant_config.get("responseHoldSeconds") or 0.0),
            "announcementVolumePercent": jarvis_volume_percent,
            "haCloudTtsVoice": str(assistant_config.get("haCloudTtsVoice") or "JennyNeural"),
        },
        "thermalProtection": thermal_protection,
        "thermal_protection": thermal_protection,
        "screenLock": _screen_lock_status_payload(),
        "screen_lock": _screen_lock_status_payload(),
    }
    return payload


def _schedule_thermostat_outputs_apply(thermostat: dict, *, reason: str = "control") -> None:
    """Apply relay/external HA outputs after the API response path returns.

    A touchscreen setpoint change should update and acknowledge quickly. External
    Home Assistant switch/input_boolean calls can take several seconds or time
    out on Wi-Fi, so do that work in a coalesced background pass instead of
    making /api/thermostat/control wait for it. The autonomous 2-second control
    loop still provides the normal safety net; this is just an immediate kick.
    """
    global _THERMOSTAT_ASYNC_OUTPUT_SEQ
    snapshot = _merge_thermostat_state(thermostat or {})
    with _THERMOSTAT_ASYNC_OUTPUT_LOCK:
        _THERMOSTAT_ASYNC_OUTPUT_SEQ += 1
        seq = _THERMOSTAT_ASYNC_OUTPUT_SEQ

    def _worker() -> None:
        try:
            # Coalesce rapid repeated taps/slider changes so only the newest
            # desired setpoint/mode drives the external HA equipment call.
            time.sleep(0.05)
            with _THERMOSTAT_ASYNC_OUTPUT_LOCK:
                if seq != _THERMOSTAT_ASYNC_OUTPUT_SEQ:
                    return
            latest = _read_thermostat_record().get("thermostat") or snapshot
            latest = _merge_thermostat_state(latest)
            outputs = _thermostat_outputs(latest)
            _apply_thermostat_outputs_to_hardware(outputs, latest)
        except Exception as exc:  # noqa: BLE001 - never let async apply kill the server
            print(f"Thermostat async output apply failed ({reason}): {exc}", flush=True)

    threading.Thread(target=_worker, name=f"thermostat-output-{reason}", daemon=True).start()


THERMOSTAT_COMFORT_TARGET_KEYS = ("targetTemp", "target_temperature", "temperature", "lastComfortTarget")


def _incoming_source(incoming: dict | None, *keys: str) -> str:
    if not isinstance(incoming, dict):
        return ""
    candidates = list(keys) or ["source"]
    candidates.extend(["source", "commandSource", "command_source", "clientSource", "client_source"])
    for key in candidates:
        value = str(incoming.get(key) or "").strip().lower()
        if value:
            return value
    return ""


def _source_is_panel(source: str) -> bool:
    return str(source or "").strip().lower() in {"panel", "wall-panel", "wall_panel", "touchscreen", "native", "local"}


def _source_is_explicit_home_assistant_command(source: str) -> bool:
    """Return True when a /control write is a real HA user/service command.

    Recent touchscreen commands are protected from stale Home Assistant echoes,
    but HA climate-card, automation, and voice-assistant service calls still need
    to be accepted immediately. The custom HA integration now tags writes with
    these source values so the panel can tell an intentional command apart from
    an untagged stale status echo.
    """
    normalized = str(source or "").strip().lower().replace("_", "-")
    return normalized in {
        "home-assistant",
        "home-assistant-command",
        "ha-command",
        "hass-command",
        "voice-assistant",
        "voice-command",
        "automation",
        "external-command",
        # Direct peer-to-peer Sync commands are intentional writes, not stale HA
        # echoes. They must bypass the recent-touch protection on the destination.
        "peer-sync",
        "sync-receiver",
        "thermostat-sync",
    }


def _source_is_panel_guard_exempt(source: str) -> bool:
    return _source_is_panel(source) or _source_is_explicit_home_assistant_command(source)


def _target_value_from_incoming(incoming: dict) -> float | None:
    for key in THERMOSTAT_COMFORT_TARGET_KEYS:
        if key in incoming:
            return _number(incoming.get(key), 0, 0, 130)
    return None


def _strip_mode_changes(incoming: dict) -> dict:
    return {k: v for k, v in incoming.items() if k not in {"mode", "hvac_mode", "hvacMode"}}


def _panel_command_guard_active(existing: dict, at_key: str, *, now_ms: int | None = None, grace_ms: int | None = None) -> bool:
    now = int(now_ms if now_ms is not None else time.time() * 1000)
    at = _number(existing.get(at_key), 0, 0, None)
    window = PANEL_COMMAND_GRACE_MS if grace_ms is None else max(0, int(grace_ms))
    return at > 0 and now - at <= window


def _panel_target_guard_active(thermostat: dict, *, now_ms: int | None = None) -> bool:
    return _panel_command_guard_active(
        thermostat,
        "lastPanelTargetRequestAt",
        now_ms=now_ms,
        grace_ms=PANEL_TARGET_COMMAND_GRACE_MS,
    )


def _incoming_explicitly_leaves_away(incoming: dict | None) -> bool:
    if not isinstance(incoming, dict):
        return False
    if "away" in incoming and not _boolish(incoming.get("away")):
        return True
    preset = incoming.get("preset_mode", incoming.get("presetMode"))
    return str(preset or "").strip().lower() in {"home", "arriving", "babysitter"}


def _incoming_has_comfort_target_change(incoming: dict | None) -> bool:
    return isinstance(incoming, dict) and any(key in incoming for key in THERMOSTAT_COMFORT_TARGET_KEYS)


def _strip_comfort_target_changes(incoming: dict) -> dict:
    return {k: v for k, v in incoming.items() if k not in THERMOSTAT_COMFORT_TARGET_KEYS}


def _handle_thermostat_update_locked(payload: dict) -> tuple[dict, dict, dict]:
    global _THERMOSTAT_CONTROL_GENERATION
    _THERMOSTAT_CONTROL_GENERATION += 1
    existing = _read_thermostat_record()["thermostat"]
    incoming = payload.get("thermostat", payload) if isinstance(payload, dict) else {}
    if not isinstance(incoming, dict):
        incoming = {}
    incoming = dict(incoming)
    incoming.pop("lastScheduleOverrideAt", None)  # Server-owned command watermark.
    incoming_has_schedules = "schedules" in incoming
    if incoming_has_schedules:
        incoming = dict(incoming)
        incoming["schedules"] = _reconcile_schedule_edit(existing.get("schedules"), incoming.get("schedules"))
    intimacy_action = str(
        incoming.get("intimacyHoldAction", incoming.get("intimacy_hold_action", "")) or ""
    ).strip().lower()
    intimacy_action_applied = ""
    intimacy_blocked_target = False
    intimacy_blocked_preset = False

    # Treat the feature setting as authoritative before processing commands.
    # End an active hold using the normal restoration path, rather than
    # simply hiding its button or discarding the saved comfort temperature.
    enabled = _boolish(incoming.get("intimacyHoldEnabled", existing.get("intimacyHoldEnabled", True)))
    if not enabled:
        if _normalize_intimacy_hold(existing.get("intimacyHold")).get("active"):
            existing = _stop_intimacy_hold(existing, reason="feature-disabled")
        # A stale full-state client must not be able to start a hidden hold.
        incoming = dict(incoming)
        incoming.pop("intimacyHold", None)
    existing = dict(existing)
    existing["intimacyHoldEnabled"] = enabled

    if intimacy_action in {"on", "enable", "start"} and not enabled:
        intimacy_action_applied = "blocked"
    elif intimacy_action in {"on", "enable", "start"}:
        duration_seconds = _number(
            incoming.get("intimacyHoldDurationSeconds", incoming.get("intimacy_hold_duration_seconds")),
            INTIMACY_HOLD_DURATION_MS / 1000,
            60,
            INTIMACY_HOLD_DURATION_MS / 1000,
        )
        existing = _start_intimacy_hold(existing, duration_ms=int(duration_seconds * 1000))
        intimacy_action_applied = "on"
    elif intimacy_action in {"off", "disable", "stop"}:
        existing = _stop_intimacy_hold(existing, reason="manual")
        intimacy_action_applied = "off"

    if intimacy_action:
        incoming = {
            key: value
            for key, value in incoming.items()
            if key not in {
                "intimacyHoldAction",
                "intimacy_hold_action",
                "intimacyHoldDurationSeconds",
                "intimacy_hold_duration_seconds",
            }
        }

    if _intimacy_hold_is_active(existing):
        if _incoming_has_comfort_target_change(incoming):
            incoming = _strip_comfort_target_changes(dict(incoming))
            intimacy_blocked_target = True
        preset_was_explicit = "preset_mode" in incoming or "presetMode" in incoming
        away_was_requested = "away" in incoming and bool(incoming.get("away"))
        if any(key in incoming for key in ("away", "preset_mode", "presetMode", "awaySource", "manualAwayPresenceLatch", "presenceHomeOverride", "preAwayTargetTemp")):
            incoming = dict(incoming)
            for key in ("away", "preset_mode", "presetMode", "awaySource", "manualAwayPresenceLatch", "presenceHomeOverride", "preAwayTargetTemp"):
                incoming.pop(key, None)
            intimacy_blocked_preset = bool(preset_was_explicit or away_was_requested)

    requested_preset = str(incoming.get("preset_mode", incoming.get("presetMode")) or "").strip().lower()
    preset_change_source = _incoming_source(
        incoming,
        "presetChangeSource",
        "preset_change_source",
        "commandSource",
        "command_source",
        "source",
    )

    # Timed presence presets are deliberate, never inferred presence states. Older
    # panel code could send a whole thermostat fragment containing an Arriving
    # presenceHomeOverride without also naming the requested preset.  That made
    # a stale fragment capable of resurrecting a timed mode after explicit Home
    # command. Only an explicit matching preset_mode/presetMode command may
    # create or refresh the timed override.
    incoming_presence_override = _normalize_presence_home_override(incoming.get("presenceHomeOverride"))
    incoming_presence_reason = str((incoming_presence_override or {}).get("reason") or "").strip().lower()
    if incoming_presence_reason in {"arriving", "babysitter"} and requested_preset != incoming_presence_reason:
        incoming = dict(incoming)
        incoming["presenceHomeOverride"] = None
        print(
            "Ignored implicit timed presence override without its matching explicit preset "
            f"(source={preset_change_source or 'unknown'}).",
            flush=True,
        )

    if requested_preset == "babysitter":
        # Never let an HA/panel command manufacture occupancy. Require the real
        # configured Auto Away people to be confidently absent at activation.
        ids = _thermostat_auto_away_entity_ids(existing)
        states = _person_states_for_schedule(ids, existing) if ids else {}
        if not (ids and states and all(_presence_state_confidently_away(states.get(i)) for i in ids)):
            incoming = dict(incoming)
            for field in ("preset_mode", "presetMode", "presenceHomeOverride", "away", "awaySource", "manualAwayPresenceLatch"):
                incoming.pop(field, None)
            requested_preset = ""
            print("Babysitter command ignored: assigned Auto Away people are not all confirmed away", flush=True)

    if requested_preset in {"home", "away", "arriving", "babysitter"}:
        # Treat Home Assistant preset commands exactly like the matching wall-panel
        # actions. Arriving may come from temporary peer Sync; Home and Away may
        # still be commanded directly in Home Assistant. The receiving thermostat
        # remains responsible for its own Away/Arrival and safety logic.
        incoming = dict(incoming)
        incoming["away"] = requested_preset == "away"
        incoming["awaySource"] = "manual" if requested_preset == "away" else ""
        incoming["manualAwayPresenceLatch"] = (
            {"active": True, "startedAt": int(time.time() * 1000), "baselineHome": [], "seenAway": []}
            if requested_preset == "away" and _thermostat_auto_away_entity_ids(existing) else None
        )
        if requested_preset == "away":
            incoming["presenceHomeOverride"] = None
        elif requested_preset in {"arriving", "babysitter"}:
            if requested_preset == "babysitter" or not _normalize_presence_home_override(incoming.get("presenceHomeOverride")):
                incoming["presenceHomeOverride"] = _presence_home_override_payload(
                    _thermostat_auto_away_entity_ids(existing),
                    reason=requested_preset,
                    duration_ms=BABYSITTER_DURATION_MS if requested_preset == "babysitter" else ARRIVING_AWAY_BYPASS_MS,
                )
        else:
            # Explicit Home must always clear a prior timed Arriving hold.  Do
            # not use setdefault() here: a stale incoming Arriving override used
            # to survive the Home command and then repaint the thermostat as
            # Arriving a short time later. If the thermostat was Away, the
            # return-home guard below replaces this with the normal non-Arriving
            # presence hold so Auto Away cannot immediately reassert.
            incoming["presenceHomeOverride"] = None

        print(
            "Thermostat preset command accepted: "
            f"preset={requested_preset} source={preset_change_source or 'unknown'} "
            f"clientCommandId={str(incoming.get('clientCommandId') or incoming.get('client_command_id') or '').strip() or '-'}",
            flush=True,
        )

    if (
        bool(existing.get("away"))
        and _incoming_has_comfort_target_change(incoming)
        and not _incoming_explicitly_leaves_away(incoming)
    ):
        # Away mode owns the active target. HA cards/automations may still
        # report the thermostat and may change fan/mode, but they must not
        # drag the active Away setpoint back to the last Home comfort value.
        incoming = _strip_comfort_target_changes(dict(incoming))

    pause_incoming = incoming.get("pauseFunction") if isinstance(incoming.get("pauseFunction"), dict) else {}
    pause_action = str(pause_incoming.get("action") or "").strip().lower()
    if pause_incoming and pause_action in {"resume", "snooze"}:
        # Resume always restarts the saved door-delay window. Keep the older
        # snooze action compatible with clients that intentionally provide a
        # specific snoozeMinutes value.
        requested_minutes = None if pause_action == "resume" else pause_incoming.get("snoozeMinutes")
        existing = _apply_door_pause_snooze_request(existing, requested_minutes)
        incoming = {k: v for k, v in incoming.items() if k != "pauseFunction"}
    elif pause_incoming and pause_incoming.get("snoozeMinutes") is not None:
        existing = _apply_door_pause_snooze_request(existing, pause_incoming.get("snoozeMinutes"))
        incoming = {k: v for k, v in incoming.items() if k != "pauseFunction"}

    bypass_mode = str(incoming.get("bypassChangeoverLockout") or "").strip().lower()
    if bypass_mode not in {"heat", "cool"} and incoming.get("bypassChangeoverLockout"):
        bypass_mode = str(existing.get("manualPendingMode") or existing.get("autoPendingMode") or "").strip().lower()
    existing_away_source = str(existing.get("awaySource") or "").strip().lower()
    incoming_requests_home = (
        "away" in incoming
        and bool(existing.get("away"))
        and existing_away_source in {"", "manual", "presence", "auto"}
        and not bool(incoming.get("away"))
    )
    if incoming_requests_home and not _normalize_presence_home_override(incoming.get("presenceHomeOverride")):
        incoming = dict(incoming)
        incoming["presenceHomeOverride"] = _presence_home_override_payload(
            _thermostat_auto_away_entity_ids(existing),
            reason="manual-return-home",
        )

    # Other clients can request manual Away with away=true rather than a
    # preset. Arm the same arrival latch without overwriting a supplied latch.
    if (incoming.get("away") is True and
            str(incoming.get("awaySource") or "").strip().lower() == "manual" and
            "manualAwayPresenceLatch" not in incoming and
            _thermostat_auto_away_entity_ids(existing)):
        incoming = dict(incoming)
        incoming["manualAwayPresenceLatch"] = {
            "active": True, "startedAt": int(time.time() * 1000),
            "baselineHome": [], "seenAway": [],
        }

    requested_mode_raw = incoming.get("mode", incoming.get("hvac_mode", incoming.get("hvacMode")))
    requested_mode = _normalize_mode(requested_mode_raw, "") if requested_mode_raw is not None else ""
    mode_change_source = _incoming_source(incoming, "modeChangeSource", "mode_change_source", "hvacModeChangeSource", "hvac_mode_change_source")
    target_change_source = _incoming_source(incoming, "targetChangeSource", "target_change_source", "temperatureChangeSource", "temperature_change_source")
    now_ms = int(time.time() * 1000)
    command_result = {
        "accepted": True,
        "targetAccepted": None,
        "modeAccepted": None,
        "reason": "",
        "clientCommandId": str(incoming.get("clientCommandId") or incoming.get("client_command_id") or "").strip()[:160],
    }
    intimacy_target_text = f"{_intimacy_hold_target_f(existing):g}°F"
    if intimacy_action_applied == "on":
        duration_text = "two hours" if duration_seconds == INTIMACY_HOLD_DURATION_MS / 1000 else f"{duration_seconds / 60:g} minutes"
        command_result["reason"] = f"Intimacy hold enabled at {intimacy_target_text} for {duration_text}."
    elif intimacy_action_applied == "off":
        command_result["reason"] = "Intimacy hold disabled; normal thermostat behavior resumed."
    elif intimacy_action_applied == "blocked":
        command_result.update({"accepted": False, "reason": "Intimacy Hold is disabled in Settings."})
    if intimacy_blocked_target:
        command_result.update({
            "accepted": False,
            "targetAccepted": False,
            "reason": f"Intimacy hold is active at {intimacy_target_text}. Turn it off before changing the setpoint.",
        })
    if intimacy_blocked_preset and not intimacy_blocked_target:
        command_result.update({
            "accepted": False,
            "reason": f"Intimacy hold is active at {intimacy_target_text}. Away and preset changes are ignored until it is off.",
        })

    # Home Assistant sends the revision it most recently read from this panel.
    # If the wall thermostat changed while HA was disconnected—or a delayed HA
    # request arrives after a newer command—the panel state wins and the stale
    # field is ignored. Older integration builds omit these fields and continue
    # to use the existing recent-touch guards.
    if requested_mode in {"off", "heat", "cool", "auto"} and _source_is_explicit_home_assistant_command(mode_change_source):
        expected_mode_revision = incoming.get("expectedModeRevision", incoming.get("expected_mode_revision"))
        if expected_mode_revision is not None:
            expected_mode_revision = int(_number(expected_mode_revision, -1, -1, None) or 0)
            current_mode_revision = int(_number(existing.get("modeRevision"), 0, 0, None) or 0)
            if expected_mode_revision != current_mode_revision:
                incoming = _strip_mode_changes(dict(incoming))
                requested_mode = ""
                command_result.update({
                    "accepted": False,
                    "modeAccepted": False,
                    "reason": "The panel mode changed after Home Assistant last refreshed.",
                })
            else:
                command_result["modeAccepted"] = True

    incoming_target = _target_value_from_incoming(incoming)
    if incoming_target is not None and _source_is_explicit_home_assistant_command(target_change_source):
        expected_target_revision = incoming.get("expectedTargetRevision", incoming.get("expected_target_revision"))
        if expected_target_revision is not None:
            expected_target_revision = int(_number(expected_target_revision, -1, -1, None) or 0)
            current_target_revision = int(_number(existing.get("targetRevision"), 0, 0, None) or 0)
            if expected_target_revision != current_target_revision:
                incoming = _strip_comfort_target_changes(dict(incoming))
                incoming_target = None
                command_result.update({
                    "accepted": False,
                    "targetAccepted": False,
                    "reason": "The panel setpoint changed after Home Assistant last refreshed.",
                })
            else:
                command_result["targetAccepted"] = True

    existing_home_override = _normalize_presence_home_override(existing.get("presenceHomeOverride"))
    existing_home_override_reason = str((existing_home_override or {}).get("reason") or "").strip().lower()
    if (
        requested_mode in {"off", "heat", "cool"}
        and requested_preset not in {"arriving", "babysitter"}
        and _source_is_panel_guard_exempt(mode_change_source)
        and existing_home_override_reason in {"arriving", "babysitter"}
    ):
        # Heat/Cool/Off from the panel or another explicit control source is a
        # direct operating choice. Treat it as leaving the temporary Arriving
        # state as well; otherwise HVAC mode changes correctly while Arriving
        # remains highlighted for up to two hours and masks the selected mode.
        incoming = dict(incoming)
        incoming["presenceHomeOverride"] = None

    # The wall panel is the authority for very recent touches. Home Assistant can
    # echo old mode/setpoint values for a few seconds when it reconnects or when
    # its climate entity briefly goes unavailable. Those stale echoes used to
    # clear bypass countdowns or snap the set temperature backward, then forward.
    if requested_mode in {"off", "heat", "cool"} and not _source_is_panel_guard_exempt(mode_change_source):
        panel_mode = str(existing.get("lastPanelModeRequestMode") or "").strip().lower()
        if panel_mode and requested_mode != panel_mode and _panel_command_guard_active(existing, "lastPanelModeRequestAt", now_ms=now_ms):
            incoming = _strip_mode_changes(dict(incoming))
            requested_mode = ""

    incoming_target = _target_value_from_incoming(incoming)
    if incoming_target is not None and not _source_is_panel_guard_exempt(target_change_source):
        panel_target_at = _number(existing.get("lastPanelTargetRequestAt"), 0, 0, None)
        panel_target = _number(existing.get("lastPanelTargetTemp"), existing.get("targetTemp", 70), 0, 130)
        if panel_target_at > 0 and now_ms - panel_target_at <= PANEL_TARGET_COMMAND_GRACE_MS and abs(incoming_target - panel_target) >= 0.5:
            incoming = _strip_comfort_target_changes(dict(incoming))

    existing_manual_pending, existing_manual_until = _active_manual_changeover_pending(existing, now_ms=now_ms)
    if (
        existing_manual_pending in {"heat", "cool"}
        and requested_mode in {"heat", "cool"}
        and requested_mode != existing_manual_pending
        and not _source_is_panel_guard_exempt(mode_change_source)
        and bypass_mode not in {"heat", "cool"}
    ):
        # A just-tapped panel mode owns the compressor changeover window.
        # Home Assistant can briefly echo the previous HVAC mode while its
        # entity refresh catches up; accepting that stale opposite mode clears
        # the countdown and makes the bypass banner flash for only one cycle.
        incoming = dict(incoming)
        for key in ("mode", "hvac_mode", "hvacMode"):
            incoming.pop(key, None)
        requested_mode = ""

    if (
        requested_mode in {"off", "heat", "cool"}
        and not bool(existing.get("away"))
        and "away" not in incoming
        and "preset_mode" not in incoming
        and "presetMode" not in incoming
    ):
        # Keep normal Home-mode HVAC commands explicit, but do not let a HA
        # HVAC-mode command implicitly clear Away. The panel's Away preset must
        # win until the user or an automation sends preset/home or away=false.
        incoming = dict(incoming)
        incoming["away"] = False
        incoming["awaySource"] = ""

    if bypass_mode in {"heat", "cool"}:
        existing = dict(existing)
        now_ms = int(time.time() * 1000)
        if bypass_mode == "heat":
            existing["equipmentLastCoolRunAt"] = 0
            existing["lastCoolRunAt"] = 0
            existing["coolCycleStartedAt"] = 0
            existing["coolCycleStoppedAt"] = 0
        else:
            existing["equipmentLastHeatRunAt"] = 0
            existing["lastHeatRunAt"] = 0
            existing["heatCycleStartedAt"] = 0
            existing["heatCycleStoppedAt"] = 0
        existing["manualPendingMode"] = ""
        existing["manualLockoutUntil"] = 0
        existing["autoPendingMode"] = ""
        existing["autoLockoutUntil"] = 0

        # Remember the bypassed-into side long enough for a fast reverse tap to
        # still get compressor protection, even if the external relay marker has
        # not been written yet. Only arm this marker when the bypassed side is
        # actually calling based on the current selected mode/temperature.
        try:
            probe = _merge_thermostat_state(existing, {"mode": bypass_mode})
            out = _thermostat_outputs({**probe, "manualPendingMode": "", "manualLockoutUntil": 0})
            if bool(out.get(bypass_mode)):
                existing["lastManualChangeoverBypassMode"] = bypass_mode
                existing["lastManualChangeoverBypassAt"] = now_ms
        except Exception:
            existing["lastManualChangeoverBypassMode"] = bypass_mode
            existing["lastManualChangeoverBypassAt"] = now_ms
        incoming = {k: v for k, v in incoming.items() if k != "bypassChangeoverLockout"}

    was_away = bool(existing.get("away"))
    accepted_target = _target_value_from_incoming(incoming)
    if accepted_target is not None and command_result.get("targetAccepted") is None:
        command_result["targetAccepted"] = True
    if requested_mode in {"off", "heat", "cool", "auto"} and command_result.get("modeAccepted") is None:
        command_result["modeAccepted"] = True

    merged = _merge_thermostat_state(existing, incoming)
    merged = _apply_away_setpoint_logic(merged, was_away=was_away)

    # A Home-mode setpoint is one coherent comfort setting. The native panel
    # already sent both fields, but the HA climate entity historically sent only
    # targetTemp. That left lastComfortTarget stale, so a later Away/Home, door
    # pause, or presence transition could restore an older temperature.
    pause_state = merged.get("pauseFunction") if isinstance(merged.get("pauseFunction"), dict) else {}
    if accepted_target is not None and not was_away and not bool(merged.get("away")) and not bool(pause_state.get("active")):
        merged["lastComfortTarget"] = _number(merged.get("targetTemp"), accepted_target, 40, 100)

    if _source_is_panel(mode_change_source) and requested_mode in {"off", "heat", "cool"}:
        merged["lastPanelModeRequestMode"] = requested_mode
        merged["lastPanelModeRequestAt"] = now_ms
    if accepted_target is not None and (
        _source_is_panel_guard_exempt(target_change_source)
        or target_change_source == "home-assistant-schedule"
        or (not target_change_source and abs(accepted_target - _number(existing.get("targetTemp"), 70)) >= 0.001)
    ):
        merged["lastScheduleOverrideAt"] = now_ms

    if _source_is_panel(target_change_source):
        panel_target = _target_value_from_incoming(incoming)
        if panel_target is not None:
            merged["lastPanelTargetTemp"] = panel_target
            merged["lastPanelTargetRequestAt"] = now_ms

    existing_selected_mode = _normalize_mode(existing.get("mode"), "")
    is_real_manual_mode_transition = (
        requested_mode in {"heat", "cool"}
        and requested_mode != existing_selected_mode
    )

    if is_real_manual_mode_transition:
        # Manual / physical mode changes always win, whether they came from the
        # touchscreen buttons or Home Assistant. If opposite equipment has just
        # run, create the manual changeover cooldown immediately, even when the
        # newly selected side is not calling yet. This is what makes Cool -> Heat
        # and Heat -> Cool taps show the bypassable cooldown popup every time.
        merged["autoSwitchNotice"] = _empty_auto_switch_notice()
        merged["autoSwitchNoticeDismissed"] = _empty_auto_switch_notice_dismissed()
        merged["autoPendingMode"] = ""
        merged["autoLockoutUntil"] = 0
        now_ms = int(time.time() * 1000)
        manual_until = _manual_changeover_lockout_until_for_transition(existing, requested_mode, now_ms=now_ms)
        if manual_until <= now_ms:
            manual_until = _manual_changeover_lockout_until(merged, requested_mode, now_ms=now_ms)
        if manual_until > now_ms:
            merged["manualPendingMode"] = requested_mode
            merged["manualLockoutUntil"] = manual_until
        else:
            merged["manualPendingMode"] = ""
            merged["manualLockoutUntil"] = 0
        signal = _auto_switch_signal(merged)
        if signal and signal != requested_mode and _mode_available_for_auto_switch(merged, signal):
            merged["autoSwitchHold"] = {
                "active": True,
                "source": "manual",
                "mode": requested_mode,
                "suggestedMode": signal,
                "reason": "manual-override",
                "dismissed": False,
                "createdAt": now_ms,
            }
        else:
            merged["autoSwitchHold"] = _empty_auto_switch_hold()
    elif requested_mode == "off" and requested_mode != existing_selected_mode:
        merged["autoSwitchNotice"] = _empty_auto_switch_notice()
        merged["autoSwitchNoticeDismissed"] = _empty_auto_switch_notice_dismissed()
        merged["autoSwitchHold"] = _empty_auto_switch_hold()
        merged["autoPendingMode"] = ""
        merged["autoLockoutUntil"] = 0
        merged["manualPendingMode"] = ""
        merged["manualLockoutUntil"] = 0

    merged = _apply_comfort_auto_switch_logic(merged, notify=True)
    merged = _apply_away_setpoint_logic(merged, was_away=was_away, finalize_restore=True)
    merged = _normalize_fan_for_active_cooling(merged)

    final_target = _number(merged.get("targetTemp"), existing.get("targetTemp", 70), 40, 100)
    existing_target = _number(existing.get("targetTemp"), 70, 40, 100)
    if abs(final_target - existing_target) >= 0.001:
        merged["targetRevision"] = int(_number(existing.get("targetRevision"), 0, 0, None) or 0) + 1
        merged["lastTargetChangeAt"] = now_ms
        merged["lastTargetChangeSource"] = (
            target_change_source
            or _incoming_source(incoming, "presetChangeSource", "preset_change_source")
            or "panel-control"
        )[:80]

    final_mode = _normalize_mode(merged.get("mode"), "cool")
    existing_mode = _normalize_mode(existing.get("mode"), "cool")
    if final_mode != existing_mode:
        merged["modeRevision"] = int(_number(existing.get("modeRevision"), 0, 0, None) or 0) + 1
        merged["lastModeChangeAt"] = now_ms
        merged["lastModeChangeSource"] = (
            mode_change_source
            or _incoming_source(incoming, "presetChangeSource", "preset_change_source")
            or "panel-control"
        )[:80]

    saved_record = _write_thermostat_record(merged)
    merged = saved_record.get("thermostat") or merged

    # A saved selection is authoritative: removed people must disappear from
    # the runtime decision list and the persisted state on the same request.
    if _source_has_auto_away_people(incoming):
        requested_people = _normalize_person_entries(_auto_away_people_from_source(incoming))
        requested_ids = _person_entity_ids_from_entries(requested_people)
        actual_ids = _thermostat_auto_away_entity_ids(merged)
        if requested_ids != actual_ids:
            raise RuntimeError(
                "Auto Away selection was not saved: "
                f"requested={requested_ids}, actual={actual_ids}"
            )
        if _thermostat_auto_away_entity_ids(existing) != actual_ids:
            _clear_auto_away_pending("Auto Away user selection changed")
            print(f"Auto Away selection saved: {actual_ids}", flush=True)

    # Retire removed external HVAC targets from the authoritative before/after
    # snapshots. This prevents a previously ON HA switch from being stranded ON
    # when Heat/Cool/Fan is changed back to Internal or moved to another entity.
    if any(
        key in incoming
        for key in (
            "heatControlMode", "coolControlMode", "fanControlMode",
            "externalHeatEntity", "externalCoolEntity", "externalFanEntity",
        )
    ):
        _schedule_retired_external_air_release(existing, merged)

    if any(key in incoming for key in ("externalHeatEntity", "externalCoolEntity", "externalFanEntity")):
        _mirror_external_air_sources_to_panel_config(merged)
    if "kidMode" in incoming:
        _mirror_kid_mode_to_panel_config(bool(merged.get("kidMode")))
    command_result["targetRevision"] = int(_number(merged.get("targetRevision"), 0, 0, None) or 0)
    command_result["modeRevision"] = int(_number(merged.get("modeRevision"), 0, 0, None) or 0)
    if incoming_has_schedules:
        saved_schedules = _normalize_schedule_entries(merged.get("schedules"))
        # Schedules have their own authoritative file and independent backup.
        # Never rewrite panel-config.json from a schedule action because that
        # file also contains security PINs, HA credentials, and hardware setup.
        _write_schedule_backup(saved_schedules)

    # Keep the control endpoint fast. The native UI has already made the local
    # setpoint change visible, and it only needs confirmation that the setting
    # persisted. Hardware/external HA output application is kicked to a
    # background worker so a slow HA switch command cannot surface as
    # "Set temp failed: timed out" on the touchscreen.
    _schedule_thermostat_outputs_apply(merged, reason="control")
    return merged, command_result, {"thermostat": dict(incoming)}


def _handle_thermostat_update(payload: dict) -> dict:
    """Apply one thermostat command without racing the autonomous control loop.

    The control endpoint previously read a full thermostat snapshot, calculated
    the requested change, and then wrote that entire snapshot back. During that
    window the two-second runtime loop could record that cooling/heating was on.
    The older control snapshot would then overwrite those relay/cycle markers,
    making the next output pass briefly believe the equipment was off. On an
    external HA-controlled system that could produce a visible off/on command;
    on local GPIO it could unnecessarily rewrite the active relay.

    The thermostat record lock is re-entrant, so the existing read/write helpers
    remain safe while this command owns one consistent state transaction.
    """
    if _thermal_protection_status().get("active"):
        # Preserve the user's normal thermostat settings exactly as they were
        # before the event. Safety-only outputs are calculated separately, so
        # incoming panel/HA comfort commands are intentionally ignored until the
        # Pi has recovered below the clear threshold.
        return _thermostat_status_payload(refresh_runtime=False, apply_hardware=False)

    with _THERMOSTAT_RECORD_LOCK:
        accepted, command_result, accepted_payload = _handle_thermostat_update_locked(payload)
    sync_changes = _sync_changes_from_control_payload(accepted_payload, accepted)
    if sync_changes:
        _schedule_armed_thermostat_sync(sync_changes)
    # Build the response after releasing the state transaction. Status assembly
    # may refresh Home Assistant person tracking and should never delay the
    # autonomous HVAC loop while holding the thermostat record lock.
    response = _thermostat_status_payload(refresh_runtime=False, apply_hardware=False)
    response["commandResult"] = command_result
    return response



def _run_thermostat_schedule_payload(payload: object) -> dict:
    """Run one saved thermostat schedule by stable id or exact name."""
    incoming = payload if isinstance(payload, dict) else {}
    schedule_id = str(
        incoming.get("scheduleId")
        or incoming.get("schedule_id")
        or incoming.get("id")
        or ""
    ).strip()
    schedule_name = str(
        incoming.get("scheduleName")
        or incoming.get("schedule_name")
        or incoming.get("name")
        or ""
    ).strip()
    if not schedule_id and not schedule_name:
        return {"ok": False, "error": "A schedule id or schedule name is required."}

    thermostat = _read_thermostat_record().get("thermostat") or {}
    schedules = _normalize_schedule_entries(thermostat.get("schedules"))
    selected = None
    if schedule_id:
        selected = next((item for item in schedules if str(item.get("id") or "") == schedule_id), None)
    if selected is None and schedule_name:
        wanted = schedule_name.casefold()
        selected = next(
            (item for item in schedules if str(item.get("name") or "").strip().casefold() == wanted),
            None,
        )
    if selected is None:
        return {"ok": False, "error": "The requested thermostat schedule was not found."}
    if _intimacy_hold_is_active(thermostat):
        result = _thermostat_status_payload(refresh_runtime=False, apply_hardware=False)
        result["scheduleRun"] = {
            "id": str(selected.get("id") or ""),
            "name": str(selected.get("name") or "Schedule"),
            "skipped": True,
            "reason": f"Intimacy hold is active at {_intimacy_hold_target_f(thermostat):g}°F.",
        }
        return result

    mode = str(thermostat.get("mode") or "cool").strip().lower()
    active_mode = str(thermostat.get("autoActiveMode") or "").strip().lower()
    effective_mode = active_mode if mode == "auto" and active_mode in {"heat", "cool"} else mode
    target_key = "heatSetpoint" if effective_mode == "heat" else "coolSetpoint"
    target = _intish(selected.get(target_key), 71 if effective_mode == "heat" else 68, 45, 95)

    result = _handle_thermostat_update({
        "targetTemp": target,
        "lastComfortTarget": target,
        "targetChangeSource": "home-assistant-schedule",
    })
    result["scheduleRun"] = {
        "id": str(selected.get("id") or ""),
        "name": str(selected.get("name") or "Schedule"),
        "effectiveMode": effective_mode,
        "targetTemp": target,
    }
    return result

def _local_host_name() -> str:
    try:
        return socket.gethostname()
    except Exception:
        return "iha-thermostat"


def _local_ip_address() -> str:
    candidates: list[str] = []

    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
            probe.connect(("8.8.8.8", 80))
            candidates.append(probe.getsockname()[0])
    except Exception:
        pass

    try:
        for info in socket.getaddrinfo(_local_host_name(), None, socket.AF_INET, socket.SOCK_STREAM):
            candidates.append(info[4][0])
    except Exception:
        pass

    for ip_address in candidates:
        if ip_address and not ip_address.startswith("127."):
            return ip_address
    return candidates[0] if candidates else "127.0.0.1"


def _read_version_value() -> str:
    try:
        version = VERSION_FILE.read_text(encoding="utf-8").strip()
    except OSError:
        version = "0.3.0"
    return version or "0.3.0"


def _format_duration(seconds: float | int | None) -> str:
    try:
        total = max(0, int(float(seconds or 0)))
    except (TypeError, ValueError):
        total = 0
    days, rem = divmod(total, 86400)
    hours, rem = divmod(rem, 3600)
    minutes, _ = divmod(rem, 60)
    parts: list[str] = []
    if days:
        parts.append(f"{days}d")
    if hours or days:
        parts.append(f"{hours}h")
    parts.append(f"{minutes}m")
    return " ".join(parts)


def _system_uptime_seconds() -> float:
    try:
        raw = Path("/proc/uptime").read_text(encoding="utf-8").split()[0]
        return float(raw)
    except (OSError, IndexError, ValueError):
        return 0.0


def _cpu_temperature_c() -> float | None:
    for path in (Path("/sys/class/thermal/thermal_zone0/temp"),):
        try:
            raw = path.read_text(encoding="utf-8").strip()
            value = float(raw)
            return value / 1000.0 if value > 200 else value
        except (OSError, ValueError):
            continue
    return None


def _thermal_protection_status(*, cpu_temp_c: float | None = None, refresh: bool = True) -> dict:
    """Return and update the latched Raspberry Pi overheat protection state.

    Protection starts immediately at the configured trigger. It clears only
    after the CPU remains at or below the lower recovery threshold for the full
    hold period. If the thermal sensor becomes unreadable while protection is
    active, the latch intentionally stays active rather than guessing that the
    unit recovered.
    """
    now = time.time()
    if cpu_temp_c is None and refresh:
        cpu_temp_c = _cpu_temperature_c()

    transition = ""
    with _THERMAL_PROTECTION_LOCK:
        state = _THERMAL_PROTECTION_STATE
        if cpu_temp_c is not None:
            try:
                cpu_temp_c = float(cpu_temp_c)
            except (TypeError, ValueError):
                cpu_temp_c = None
        if cpu_temp_c is not None:
            state["lastTempC"] = cpu_temp_c
            state["lastReadAt"] = int(now * 1000)

        active = bool(state.get("active"))
        if not THERMAL_PROTECTION_ENABLED:
            if active:
                transition = "disabled"
            state["active"] = False
            state["clearCandidateAt"] = 0.0
        elif cpu_temp_c is not None and not active and cpu_temp_c >= THERMAL_PROTECTION_TRIGGER_C:
            state["active"] = True
            state["triggeredAt"] = int(now * 1000)
            state["clearedAt"] = 0
            state["clearCandidateAt"] = 0.0
            transition = "entered"
        elif active:
            if cpu_temp_c is not None and cpu_temp_c <= THERMAL_PROTECTION_CLEAR_C:
                candidate = float(state.get("clearCandidateAt") or 0.0)
                if candidate <= 0.0:
                    state["clearCandidateAt"] = now
                elif now - candidate >= THERMAL_PROTECTION_CLEAR_HOLD_SECONDS:
                    state["active"] = False
                    state["clearedAt"] = int(now * 1000)
                    state["clearCandidateAt"] = 0.0
                    transition = "cleared"
            else:
                state["clearCandidateAt"] = 0.0

        active = bool(state.get("active"))
        last_temp_c = state.get("lastTempC")
        clear_candidate = float(state.get("clearCandidateAt") or 0.0)
        clear_remaining = 0
        if active and clear_candidate > 0.0:
            clear_remaining = max(0, int(round(THERMAL_PROTECTION_CLEAR_HOLD_SECONDS - (now - clear_candidate))))
        payload = {
            "enabled": bool(THERMAL_PROTECTION_ENABLED),
            "active": active,
            "message": "UNIT IS TOO HOT" if active else "",
            "mode": "safety-only" if active else "normal",
            "normalOperationsSuspended": active,
            "safetyClimateEnabled": active,
            "cpuTempC": round(float(last_temp_c), 1) if last_temp_c is not None else None,
            "cpuTempF": round(float(last_temp_c) * 9.0 / 5.0 + 32.0, 1) if last_temp_c is not None else None,
            "triggerC": round(THERMAL_PROTECTION_TRIGGER_C, 1),
            "clearC": round(THERMAL_PROTECTION_CLEAR_C, 1),
            "clearHoldSeconds": int(round(THERMAL_PROTECTION_CLEAR_HOLD_SECONDS)),
            "clearRemainingSeconds": clear_remaining,
            "triggeredAt": int(state.get("triggeredAt") or 0),
            "clearedAt": int(state.get("clearedAt") or 0),
            "lastReadAt": int(state.get("lastReadAt") or 0),
            "sensorAvailable": last_temp_c is not None,
        }

    if transition == "entered":
        print(
            f"THERMAL PROTECTION ENTERED: CPU {payload.get('cpuTempC')}C >= {THERMAL_PROTECTION_TRIGGER_C:g}C; "
            "normal operation suspended, safety climate only.",
            flush=True,
        )
    elif transition in {"cleared", "disabled"}:
        print(
            f"THERMAL PROTECTION {transition.upper()}: CPU {payload.get('cpuTempC')}C; normal operation restored.",
            flush=True,
        )
    return payload


def _throttled_status() -> str:
    vcgencmd = "/usr/bin/vcgencmd" if Path("/usr/bin/vcgencmd").exists() else "vcgencmd"
    try:
        result = subprocess.run(
            [vcgencmd, "get_throttled"],
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            timeout=2,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return "Unavailable"
    raw = result.stdout.strip()
    if not raw:
        return "Unavailable"
    if raw.endswith("0x0"):
        return "OK"
    return raw.replace("throttled=", "")


def _system_info_payload(server_port: int | str | None = None) -> dict:
    thermostat = _read_thermostat_record()["thermostat"]
    thermostat_name = str(thermostat.get("name") or "IHA Thermostat").strip() or "IHA Thermostat"
    system_uptime_seconds = _system_uptime_seconds()
    app_uptime_seconds = max(0, time.time() - APP_STARTED_AT)
    system_uptime = _format_duration(system_uptime_seconds)
    app_uptime = _format_duration(app_uptime_seconds)
    cpu_temp_c = _cpu_temperature_c()
    cpu_temp_f = (cpu_temp_c * 9 / 5 + 32) if cpu_temp_c is not None else None
    thermal_protection = _thermal_protection_status(cpu_temp_c=cpu_temp_c)
    throttled = _throttled_status()
    thermal_summary = "Unavailable"
    if cpu_temp_c is not None:
        thermal_summary = f"{cpu_temp_c:.1f}°C / {cpu_temp_f:.1f}°F • {throttled}"
    ip_address = _local_ip_address()
    try:
        port_value = int(server_port) if server_port not in (None, "") else None
    except (TypeError, ValueError):
        port_value = None
    address = f"{ip_address}:{port_value}" if port_value else ip_address
    return {
        "ok": True,
        "ipAddress": ip_address,
        "port": port_value,
        "address": address,
        "host": _local_host_name(),
        "version": _read_version_value(),
        "name": thermostat_name,
        "thermostatName": thermostat_name,
        "uptime": f"System {system_uptime} • App {app_uptime}",
        "systemUptime": system_uptime,
        "appUptime": app_uptime,
        "systemUptimeSeconds": int(system_uptime_seconds),
        "appUptimeSeconds": int(app_uptime_seconds),
        "cpuTempC": round(cpu_temp_c, 1) if cpu_temp_c is not None else None,
        "cpuTempF": round(cpu_temp_f, 1) if cpu_temp_f is not None else None,
        "throttled": throttled,
        "thermal": thermal_summary,
        "thermalProtection": thermal_protection,
        "thermal_protection": thermal_protection,
    }



class _SimulatedRelayBackend:
    name = "simulated"
    available = False
    error = "GPIO library is unavailable or this is not running on Raspberry Pi hardware."

    def write(self, relay: str, on: bool) -> None:
        return None


class _GpioZeroRelayBackend:
    name = "gpiozero"
    available = True
    error = ""

    def __init__(self) -> None:
        from gpiozero import OutputDevice  # type: ignore
        active_high = not HARDWARE_RELAY_ACTIVE_LOW
        self.devices = {
            relay: OutputDevice(meta["gpio"], active_high=active_high, initial_value=False)
            for relay, meta in HARDWARE_RELAY_PINS.items()
        }

    def write(self, relay: str, on: bool) -> None:
        device = self.devices[relay]
        device.on() if on else device.off()


class _RpiGpioRelayBackend:
    name = "RPi.GPIO"
    available = True
    error = ""

    def __init__(self) -> None:
        import RPi.GPIO as GPIO  # type: ignore
        self.GPIO = GPIO
        GPIO.setwarnings(False)
        GPIO.setmode(GPIO.BCM)
        off_level = GPIO.HIGH if HARDWARE_RELAY_ACTIVE_LOW else GPIO.LOW
        for meta in HARDWARE_RELAY_PINS.values():
            GPIO.setup(meta["gpio"], GPIO.OUT, initial=off_level)

    def write(self, relay: str, on: bool) -> None:
        level_on = self.GPIO.LOW if HARDWARE_RELAY_ACTIVE_LOW else self.GPIO.HIGH
        level_off = self.GPIO.HIGH if HARDWARE_RELAY_ACTIVE_LOW else self.GPIO.LOW
        self.GPIO.output(HARDWARE_RELAY_PINS[relay]["gpio"], level_on if on else level_off)


class _NeoPixelRgbBackend:
    name = "neopixel"
    available = True
    error = ""

    def __init__(self) -> None:
        import board  # type: ignore
        import neopixel  # type: ignore
        pin_name = f"D{HARDWARE_RGB_PIN['gpio']}"
        pin = getattr(board, pin_name)
        self.pixels = neopixel.NeoPixel(pin, 1, auto_write=False)

    def write(self, on: bool, color: str) -> None:
        self.pixels[0] = _hex_to_rgb(color) if on else (0, 0, 0)
        self.pixels.show()


class _RpiWs281xRgbBackend:
    name = "rpi_ws281x"
    available = True
    error = ""

    def __init__(self) -> None:
        from rpi_ws281x import PixelStrip, Color  # type: ignore
        self.Color = Color
        self.strip = PixelStrip(1, HARDWARE_RGB_PIN["gpio"], 800000, 10, False, 255, 0)
        self.strip.begin()

    def write(self, on: bool, color: str) -> None:
        red, green, blue = _hex_to_rgb(color) if on else (0, 0, 0)
        self.strip.setPixelColor(0, self.Color(red, green, blue))
        self.strip.show()


class _SimulatedRgbBackend:
    name = "simulated"
    available = False
    error = "RGB library is unavailable. Install a supported addressable LED library if this pin drives a NeoPixel-style RGB LED."

    def write(self, on: bool, color: str) -> None:
        return None


def _hex_to_rgb(value: str) -> tuple[int, int, int]:
    raw = str(value or "").strip().lstrip("#")
    if len(raw) == 3:
        raw = "".join(ch * 2 for ch in raw)
    if len(raw) != 6:
        raw = "35eaff"
    try:
        return int(raw[0:2], 16), int(raw[2:4], 16), int(raw[4:6], 16)
    except ValueError:
        return (53, 234, 255)


def _normalize_hex_color(value: object, fallback: str = "#35eaff") -> str:
    red, green, blue = _hex_to_rgb(str(value or fallback))
    return f"#{red:02x}{green:02x}{blue:02x}"


def _relay_backend():
    global _HARDWARE_RELAY_BACKEND
    if _HARDWARE_RELAY_BACKEND is not None:
        return _HARDWARE_RELAY_BACKEND

    errors: list[str] = []
    for backend_cls in (_GpioZeroRelayBackend, _RpiGpioRelayBackend):
        try:
            _HARDWARE_RELAY_BACKEND = backend_cls()
            return _HARDWARE_RELAY_BACKEND
        except Exception as exc:
            errors.append(f"{backend_cls.name}: {exc}")

    backend = _SimulatedRelayBackend()
    backend.error = "; ".join(errors) or backend.error
    _HARDWARE_RELAY_BACKEND = backend
    return backend


def _rgb_backend():
    global _HARDWARE_RGB_BACKEND
    if _HARDWARE_RGB_BACKEND is not None:
        return _HARDWARE_RGB_BACKEND

    errors: list[str] = []
    for backend_cls in (_NeoPixelRgbBackend, _RpiWs281xRgbBackend):
        try:
            _HARDWARE_RGB_BACKEND = backend_cls()
            return _HARDWARE_RGB_BACKEND
        except Exception as exc:
            errors.append(f"{backend_cls.name}: {exc}")

    backend = _SimulatedRgbBackend()
    backend.error = "; ".join(errors) or backend.error
    _HARDWARE_RGB_BACKEND = backend
    return backend


def _normalize_relay_outputs(relays: dict) -> dict[str, bool]:
    normalized = {name: bool(relays.get(name)) for name in ("fan", "heat", "cool")}
    # Never energize heating and cooling together from the hardware test page or thermostat output layer.
    if normalized["heat"] and normalized["cool"]:
        normalized["cool"] = False
    return normalized


def _remember_hvac_history_source(relays: dict, source: str) -> None:
    global _HVAC_HISTORY_LAST_RELAYS, _HVAC_HISTORY_LAST_SOURCE
    normalized = _normalize_relay_outputs(relays or {})
    _HVAC_HISTORY_LAST_RELAYS = normalized
    _HVAC_HISTORY_LAST_SOURCE = str(source or "thermostat")[:40]
    try:
        _record_hvac_history(normalized, _HVAC_HISTORY_LAST_SOURCE)
    except Exception as exc:
        print(f"Unable to record HVAC history: {exc}")


def _write_relay_outputs_locked(relays: dict, source: str, *, record_history: bool = True) -> None:
    global _HARDWARE_LAST_RELAYS, _HARDWARE_LAST_RELAY_SOURCE
    normalized = _normalize_relay_outputs(relays)
    backend = _relay_backend()
    previous = dict(_HARDWARE_LAST_RELAYS)
    for relay, on in normalized.items():
        # Reasserting an already-active relay on every control/status pass is
        # unnecessary and can create a short dropout on some relay/interface
        # boards. Only touch GPIO when the requested state actually changes.
        if bool(previous.get(relay)) == bool(on):
            continue
        try:
            backend.write(relay, on)
        except Exception as exc:
            backend.available = False
            backend.error = str(exc)
    _HARDWARE_LAST_RELAYS = normalized
    _HARDWARE_LAST_RELAY_SOURCE = source
    if record_history:
        _remember_hvac_history_source(normalized, source)


def _external_air_entity_for_kind(thermostat: dict, kind: str) -> dict | None:
    kind = str(kind or "").strip().lower()
    # Runtime safety barrier: an Internal route can never target Home Assistant,
    # even if a stale entity somehow survives in an imported/legacy config.
    if _equipment_control_mode(thermostat, kind) != "external":
        return None
    key = {
        "heat": "externalHeatEntity",
        "cool": "externalCoolEntity",
        "fan": "externalFanEntity",
    }.get(kind)
    return _normalize_external_air_entity(thermostat.get(key)) if key else None


def _external_ha_state_is_on(item: dict | None) -> bool | None:
    if not isinstance(item, dict):
        return None
    state = str(item.get("state") or "").strip().lower()
    if state in {"on", "true", "1"}:
        return True
    if state in {"off", "false", "0"}:
        return False
    return None


def _apply_external_ha_air_outputs(thermostat: dict, outputs: dict) -> None:
    """Apply configured external HVAC outputs without stale or conflicting HA commands.

    Entity identity is authoritative from the *current* thermostat configuration.
    A previously selected entity is remembered only long enough to release it once;
    it must never remain an active control target after the setting is cleared or
    moved to another Heat/Cool/Fan output.  When more than one HVAC role points at
    the same HA entity, ON wins so one role cannot periodically turn OFF equipment
    that another active role still requires.
    """
    ha_url, token = _ha_credentials_from_panel_config()
    if not ha_url or not token:
        return

    desired = {
        kind: bool(outputs.get(kind)) if _equipment_control_mode(thermostat, kind) == "external" else False
        for kind in ("heat", "cool", "fan")
    }
    if desired["heat"] and desired["cool"]:
        desired["cool"] = False

    # Resolve entity ids strictly from the current configuration.  Do NOT fall
    # back to _EXTERNAL_HA_AIR_LAST_ENTITIES here; that old behavior allowed a
    # cleared/reassigned Fan/Heat/Cool mapping to keep issuing commands forever.
    configured_entities: dict[str, str] = {}
    for kind in ("heat", "cool", "fan"):
        entry = _external_air_entity_for_kind(thermostat, kind)
        configured_entities[kind] = str((entry or {}).get("entityId") or "").strip()

    # Aggregate desired state by physical HA entity.  This prevents contradictory
    # commands when the same switch/helper is accidentally selected for two roles.
    # If any currently configured role needs the entity ON, another inactive role
    # is not allowed to turn it OFF.
    desired_by_entity: dict[str, bool] = {}
    kinds_by_entity: dict[str, list[str]] = {}
    for kind, entity_id in configured_entities.items():
        if not entity_id:
            continue
        desired_by_entity[entity_id] = bool(desired_by_entity.get(entity_id)) or bool(desired[kind])
        kinds_by_entity.setdefault(entity_id, []).append(kind)

    with _EXTERNAL_HA_AIR_LOCK:
        now = time.monotonic()

        # First retire stale per-role mappings.  Release the old entity only when
        # no currently configured role still needs that same entity ON.
        for kind in ("heat", "cool", "fan"):
            current_entity = configured_entities[kind]
            last_entity = str(_EXTERNAL_HA_AIR_LAST_ENTITIES.get(kind) or "").strip()
            last_state = _EXTERNAL_HA_AIR_LAST_STATES.get(kind)
            if last_entity and last_entity != current_entity:
                if last_state is True and not bool(desired_by_entity.get(last_entity, False)):
                    try:
                        _call_room_control_service(ha_url, token, last_entity, "off", authoritative_hvac=True)
                    except Exception as exc:
                        print(f"External {kind} previous entry release failed for {last_entity}: {exc}", flush=True)
                _EXTERNAL_HA_AIR_LAST_ENTITIES[kind] = ""
                _EXTERNAL_HA_AIR_LAST_STATES[kind] = None
                _EXTERNAL_HA_AIR_RETRY_AFTER[kind] = 0.0
                _EXTERNAL_HA_AIR_NEXT_VERIFY_AT[kind] = 0.0
            elif not current_entity and not last_entity:
                _EXTERNAL_HA_AIR_LAST_STATES[kind] = None
                _EXTERNAL_HA_AIR_RETRY_AFTER[kind] = 0.0
                _EXTERNAL_HA_AIR_NEXT_VERIFY_AT[kind] = 0.0

        # Control each HA entity exactly once per pass. Inactive entities are
        # handled first, then active entities, preserving heat/cool safety while
        # eliminating per-role ON/OFF fights against the same physical switch.
        ordered_entities = [eid for eid, on in desired_by_entity.items() if not on] + [
            eid for eid, on in desired_by_entity.items() if on
        ]
        for entity_id in ordered_entities:
            kinds = kinds_by_entity.get(entity_id) or []
            if not kinds:
                continue
            want_on = bool(desired_by_entity[entity_id])
            primary = kinds[0]

            # Any role tracking this entity may have the freshest cache.
            tracking_kind = next(
                (k for k in kinds if str(_EXTERNAL_HA_AIR_LAST_ENTITIES.get(k) or "") == entity_id),
                primary,
            )
            last_entity = str(_EXTERNAL_HA_AIR_LAST_ENTITIES.get(tracking_kind) or "")
            last_state = _EXTERNAL_HA_AIR_LAST_STATES.get(tracking_kind)
            retry_after = max(float(_EXTERNAL_HA_AIR_RETRY_AFTER.get(k) or 0.0) for k in kinds)
            verify_times = [float(_EXTERNAL_HA_AIR_NEXT_VERIFY_AT.get(k) or 0.0) for k in kinds]
            next_verify_at = min(verify_times) if verify_times else 0.0
            needs_call = last_entity != entity_id or last_state is None or bool(last_state) != want_on
            can_try_now = not (retry_after and now < retry_after)

            if (not needs_call) and can_try_now and now >= next_verify_at:
                try:
                    item = _ha_state_cached(ha_url, token, entity_id, ttl=0.0)
                    actual_on = _external_ha_state_is_on(item)
                    if actual_on is not None:
                        last_state = actual_on
                        needs_call = actual_on != want_on
                    interval = (
                        EXTERNAL_HA_AIR_ACTIVE_VERIFY_INTERVAL_SECONDS
                        if want_on else EXTERNAL_HA_AIR_VERIFY_INTERVAL_SECONDS
                    )
                    for kind in kinds:
                        _EXTERNAL_HA_AIR_LAST_ENTITIES[kind] = entity_id
                        _EXTERNAL_HA_AIR_LAST_STATES[kind] = actual_on if actual_on is not None else last_state
                        _EXTERNAL_HA_AIR_NEXT_VERIFY_AT[kind] = now + interval
                except Exception as exc:
                    retry_until = time.monotonic() + 30.0
                    for kind in kinds:
                        _EXTERNAL_HA_AIR_RETRY_AFTER[kind] = retry_until
                        _EXTERNAL_HA_AIR_NEXT_VERIFY_AT[kind] = now + EXTERNAL_HA_AIR_VERIFY_INTERVAL_SECONDS
                    last_error_at = float(_EXTERNAL_HA_AIR_LAST_ERROR_AT.get(primary) or 0.0)
                    if now - last_error_at > 60.0:
                        _EXTERNAL_HA_AIR_LAST_ERROR_AT[primary] = now
                        print(f"External {primary} state verify failed for {entity_id}: {exc}", flush=True)
                    continue

            if not needs_call or not can_try_now:
                continue
            try:
                _call_room_control_service(ha_url, token, entity_id, "on" if want_on else "off", authoritative_hvac=True)
                interval = (
                    EXTERNAL_HA_AIR_ACTIVE_VERIFY_INTERVAL_SECONDS
                    if want_on else EXTERNAL_HA_AIR_VERIFY_INTERVAL_SECONDS
                )
                next_verify = time.monotonic() + interval
                for kind in kinds:
                    _EXTERNAL_HA_AIR_LAST_ENTITIES[kind] = entity_id
                    _EXTERNAL_HA_AIR_LAST_STATES[kind] = want_on
                    _EXTERNAL_HA_AIR_RETRY_AFTER[kind] = 0.0
                    _EXTERNAL_HA_AIR_NEXT_VERIFY_AT[kind] = next_verify
            except Exception as exc:
                retry_until = time.monotonic() + 30.0
                for kind in kinds:
                    _EXTERNAL_HA_AIR_RETRY_AFTER[kind] = retry_until
                last_error_at = float(_EXTERNAL_HA_AIR_LAST_ERROR_AT.get(primary) or 0.0)
                if now - last_error_at > 60.0:
                    _EXTERNAL_HA_AIR_LAST_ERROR_AT[primary] = now
                    print(f"External {primary} control failed for {entity_id}: {exc}", flush=True)


def _release_external_ha_air_outputs(thermostat: dict) -> None:
    # Retained for callers outside this module. Feeding all-false outputs turns
    # off every previously energized HA helper, including the external fan.
    _apply_external_ha_air_outputs(thermostat, {"heat": False, "cool": False, "fan": False})


def _schedule_retired_external_air_release(previous: dict, current: dict) -> None:
    """Explicitly turn off external HVAC entities removed by a settings change.

    The normal external-output driver remembers its last entity in process memory,
    but that cache is intentionally transient. If a panel is restarted while an
    external switch is on, then the user changes that output back to Internal,
    relying only on the cache can strand the old Home Assistant switch ON forever.

    Compare the persisted before/after thermostat snapshots so a removed or moved
    external mapping is retired even when the runtime cache was empty. Current
    external mappings always win; an entity reused by another active HVAC role is
    never forcibly turned off here.
    """
    before = _merge_thermostat_state(previous or {})
    after = _merge_thermostat_state(current or {})

    current_external_entities: set[str] = set()
    for kind in ("heat", "cool", "fan"):
        if _equipment_control_mode(after, kind) != "external":
            continue
        entry = _external_air_entity_for_kind(after, kind)
        entity_id = str((entry or {}).get("entityId") or "").strip()
        if entity_id:
            current_external_entities.add(entity_id)

    retired: list[tuple[str, str]] = []
    for kind in ("heat", "cool", "fan"):
        if _equipment_control_mode(before, kind) != "external":
            continue
        entry = _external_air_entity_for_kind(before, kind)
        entity_id = str((entry or {}).get("entityId") or "").strip()
        if entity_id and entity_id not in current_external_entities:
            retired.append((kind, entity_id))

    if not retired:
        return

    def _worker() -> None:
        ha_url, token = _ha_credentials_from_panel_config()
        if not ha_url or not token:
            return
        released: set[str] = set()
        for kind, entity_id in retired:
            if entity_id in released:
                continue
            try:
                _call_room_control_service(ha_url, token, entity_id, "off", authoritative_hvac=True)
                released.add(entity_id)
                print(f"Retired external {kind} control released: {entity_id}", flush=True)
            except Exception as exc:
                print(f"Retired external {kind} control release failed for {entity_id}: {exc}", flush=True)

        if not released:
            return
        with _EXTERNAL_HA_AIR_LOCK:
            for kind in ("heat", "cool", "fan"):
                if str(_EXTERNAL_HA_AIR_LAST_ENTITIES.get(kind) or "").strip() in released:
                    _EXTERNAL_HA_AIR_LAST_ENTITIES[kind] = ""
                    _EXTERNAL_HA_AIR_LAST_STATES[kind] = None
                    _EXTERNAL_HA_AIR_RETRY_AFTER[kind] = 0.0
                    _EXTERNAL_HA_AIR_NEXT_VERIFY_AT[kind] = 0.0

    threading.Thread(target=_worker, name="thermostat-retired-external-release", daemon=True).start()


def _expire_manual_hardware_locked(now: float | None = None) -> bool:
    """Release hardware-test relay mode if it was left on too long."""
    if not bool(_HARDWARE_MANUAL.get("active")):
        return False
    expires_at = float(_HARDWARE_MANUAL.get("expiresAt") or 0.0)
    if expires_at <= 0:
        return False
    now = time.time() if now is None else float(now)
    if now < expires_at:
        return False
    _HARDWARE_MANUAL["active"] = False
    _HARDWARE_MANUAL["relays"] = {"fan": False, "heat": False, "cool": False}
    _HARDWARE_MANUAL["activatedAt"] = 0.0
    _HARDWARE_MANUAL["expiresAt"] = 0.0
    print("Manual hardware relay override expired; returning to thermostat control.", flush=True)
    return True


def _expire_manual_hardware_if_needed() -> bool:
    with _HARDWARE_LOCK:
        return _expire_manual_hardware_locked()


def _apply_thermostat_outputs_to_hardware(outputs: dict, thermostat: dict | None = None) -> None:
    """Route room outputs independently to onboard GPIO or Home Assistant."""
    global _HVAC_OUTPUT_LAST_LOG_SIGNATURE
    thermostat = _merge_thermostat_state(thermostat or _read_thermostat_record().get("thermostat") or {})
    thermal_protection = _thermal_protection_status()
    if thermal_protection.get("active"):
        # Never trust a stale caller snapshot while the protection latch is on.
        # Recalculate from the current thermostat record so only safety-low/high
        # calls can reach either GPIO or Home Assistant.
        outputs = _thermostat_outputs(thermostat)
    modes = {kind: _equipment_control_mode(thermostat, kind) for kind in ("fan", "heat", "cool")}
    hardware_relays = {
        kind: bool(outputs.get(kind)) if modes[kind] == "internal" else False
        for kind in ("fan", "heat", "cool")
    }
    any_external = any(mode == "external" for mode in modes.values())
    any_internal = any(mode == "internal" for mode in modes.values())
    history_source = "thermostat-mixed" if any_external and any_internal else ("thermostat-external" if any_external else "thermostat")
    log_signature = (
        bool(outputs.get("fan")),
        bool(outputs.get("heat")),
        bool(outputs.get("cool")),
        str(outputs.get("pendingMode") or ""),
        str(outputs.get("minimumCycleMode") or ""),
        str(outputs.get("minimumCycleReason") or ""),
        bool(outputs.get("coolingFanHold")),
        tuple((kind, modes[kind]) for kind in ("fan", "heat", "cool")),
    )
    if log_signature != _HVAC_OUTPUT_LAST_LOG_SIGNATURE:
        _HVAC_OUTPUT_LAST_LOG_SIGNATURE = log_signature
        print(
            "HVAC output transition: "
            f"mode={thermostat.get('mode')} current={_number(thermostat.get('currentTemp'), 70):g} "
            f"target={_number(thermostat.get('targetTemp'), 70):g} "
            f"fan={int(bool(outputs.get('fan')))} heat={int(bool(outputs.get('heat')))} cool={int(bool(outputs.get('cool')))} "
            f"pending={outputs.get('pendingMode') or '-'} minimum={outputs.get('minimumCycleMode') or '-'}:{outputs.get('minimumCycleReason') or '-'} "
            f"fan_hold={int(bool(outputs.get('coolingFanHold')))} "
            f"sources=fan:{modes['fan']},heat:{modes['heat']},cool:{modes['cool']}",
            flush=True,
        )
    with _HARDWARE_LOCK:
        _expire_manual_hardware_locked()
        if thermal_protection.get("active"):
            # A relay left on from the hardware test screen must not override the
            # thermal emergency policy. Clear the test latch and shut off the
            # decorative RGB output to reduce unnecessary load.
            _HARDWARE_MANUAL["active"] = False
            _HARDWARE_MANUAL["relays"] = {"fan": False, "heat": False, "cool": False}
            _HARDWARE_MANUAL["activatedAt"] = 0.0
            _HARDWARE_MANUAL["expiresAt"] = 0.0
            if bool(_HARDWARE_RGB.get("on")):
                _HARDWARE_RGB["on"] = False
                try:
                    _rgb_backend().write(False, str(_HARDWARE_RGB.get("color") or "#35eaff"))
                except Exception:
                    pass
        elif _HARDWARE_MANUAL.get("active"):
            return
        _write_relay_outputs_locked(
            hardware_relays,
            history_source,
            record_history=not any_external,
        )
    _apply_external_ha_air_outputs(thermostat, outputs)
    if any_external:
        _remember_hvac_history_source(
            {"fan": outputs.get("fan"), "heat": outputs.get("heat"), "cool": outputs.get("cool")},
            history_source,
        )
    _mark_thermostat_equipment_run(outputs)


def _set_manual_relay(relay: str, on: bool) -> dict:
    if _thermal_protection_status().get("active"):
        raise ValueError("Manual relay control is disabled while the unit is overheating.")
    relay = str(relay or "").strip().lower()
    if relay not in HARDWARE_RELAY_PINS:
        raise ValueError("Unknown relay")
    with _HARDWARE_LOCK:
        relays = dict(_HARDWARE_MANUAL.get("relays") or {"fan": False, "heat": False, "cool": False})
        relays[relay] = bool(on)
        if relay == "heat" and on:
            relays["cool"] = False
        if relay == "cool" and on:
            relays["heat"] = False
        now = time.time()
        _HARDWARE_MANUAL["active"] = True
        _HARDWARE_MANUAL["relays"] = _normalize_relay_outputs(relays)
        _HARDWARE_MANUAL["activatedAt"] = now
        _HARDWARE_MANUAL["expiresAt"] = now + MANUAL_HARDWARE_TIMEOUT_SECONDS if MANUAL_HARDWARE_TIMEOUT_SECONDS > 0 else 0.0
        _write_relay_outputs_locked(_HARDWARE_MANUAL["relays"], "manual")
    return _hardware_status_payload()


def _release_manual_hardware() -> dict:
    with _HARDWARE_LOCK:
        _HARDWARE_MANUAL["active"] = False
        _HARDWARE_MANUAL["relays"] = {"fan": False, "heat": False, "cool": False}
        _HARDWARE_MANUAL["activatedAt"] = 0.0
        _HARDWARE_MANUAL["expiresAt"] = 0.0
    thermostat = _read_thermostat_record()["thermostat"]
    _apply_thermostat_outputs_to_hardware(_thermostat_outputs(thermostat))
    return _hardware_status_payload()


def _set_rgb_hardware(on: bool, color: object) -> dict:
    if _thermal_protection_status().get("active"):
        on = False
    with _HARDWARE_LOCK:
        _HARDWARE_RGB["on"] = bool(on)
        _HARDWARE_RGB["color"] = _normalize_hex_color(color, _HARDWARE_RGB.get("color") or "#35eaff")
        backend = _rgb_backend()
        try:
            backend.write(bool(_HARDWARE_RGB["on"]), str(_HARDWARE_RGB["color"]))
        except Exception as exc:
            backend.available = False
            backend.error = str(exc)
    return _hardware_status_payload()




def _normalize_motion_config(value: object) -> dict:
    raw = value if isinstance(value, dict) else {}
    try:
        requested_poll = int(raw.get("pollSeconds", HARDWARE_MOTION_DEFAULT_CONFIG["pollSeconds"]))
    except (TypeError, ValueError):
        requested_poll = HARDWARE_MOTION_DEFAULT_CONFIG["pollSeconds"]
    poll_seconds = min(HARDWARE_MOTION_POLL_OPTIONS, key=lambda item: abs(item - requested_poll))

    try:
        requested_sensitivity = int(raw.get("sensitivityLevel", HARDWARE_MOTION_DEFAULT_CONFIG["sensitivityLevel"]))
    except (TypeError, ValueError):
        requested_sensitivity = HARDWARE_MOTION_DEFAULT_CONFIG["sensitivityLevel"]
    # The current resistor-divider hardware provides only two stable DC levels:
    # 0V (datasheet level 0, maximum sensitivity) and about 0.4 x VDD
    # (datasheet level 25, substantially reduced sensitivity).
    sensitivity_level = 25 if requested_sensitivity >= 13 else 0

    try:
        requested_on_time = int(raw.get("onTimeSeconds", HARDWARE_MOTION_DEFAULT_CONFIG["onTimeSeconds"]))
    except (TypeError, ValueError):
        requested_on_time = HARDWARE_MOTION_DEFAULT_CONFIG["onTimeSeconds"]
    # At approximately 0.4 x VDD, the S18-L262B-2 digital ONTIME table selects
    # the 600-second range. LOW selects the 2-second range.
    on_time_seconds = 600 if requested_on_time >= 301 else 2
    return {
        "pollSeconds": poll_seconds,
        "sensitivityLevel": sensitivity_level,
        "onTimeSeconds": on_time_seconds,
    }


def _motion_config_from_panel() -> dict:
    record = _read_panel_config_record()
    config = record.get("config") if isinstance(record, dict) else {}
    hardware = config.get("hardware") if isinstance(config, dict) else {}
    motion = hardware.get("motion") if isinstance(hardware, dict) else {}
    return _normalize_motion_config(motion)


def _write_motion_config(updates: object) -> dict:
    current = _motion_config_from_panel()
    if isinstance(updates, dict):
        current.update({key: updates[key] for key in ("pollSeconds", "sensitivityLevel", "onTimeSeconds") if key in updates})
    normalized = _normalize_motion_config(current)

    record = _read_panel_config_record()
    config = _deepcopy_json(record.get("config") or {})
    hardware = config.get("hardware") if isinstance(config.get("hardware"), dict) else {}
    hardware = _deepcopy_json(hardware)
    hardware["motion"] = normalized
    config["hardware"] = hardware
    _write_panel_config_record(config)
    return normalized


class _UnavailableMotionBackend:
    backend = "unavailable"
    available = False

    def __init__(self, error: str):
        self.error = str(error or "Motion GPIO is unavailable")

    def apply(self, config: dict) -> None:
        return

    def read(self) -> bool:
        return False


class _GpioZeroMotionBackend:
    backend = "gpiozero"
    available = True
    error = ""

    def __init__(self):
        from gpiozero import DigitalInputDevice, OutputDevice  # type: ignore

        self.rel = DigitalInputDevice(
            HARDWARE_MOTION_PINS["rel"]["gpio"],
            pull_up=None,
            active_state=True,
            bounce_time=0.05,
        )
        self.sens = OutputDevice(
            HARDWARE_MOTION_PINS["sens"]["gpio"],
            active_high=True,
            initial_value=False,
        )
        self.ontime = OutputDevice(
            HARDWARE_MOTION_PINS["ontime"]["gpio"],
            active_high=True,
            initial_value=False,
        )

    def apply(self, config: dict) -> None:
        if int(config.get("sensitivityLevel") or 0) >= 25:
            self.sens.on()
        else:
            self.sens.off()
        if int(config.get("onTimeSeconds") or 2) >= 600:
            self.ontime.on()
        else:
            self.ontime.off()

    def read(self) -> bool:
        return bool(self.rel.is_active)


def _motion_backend():
    global _HARDWARE_MOTION_BACKEND
    if _HARDWARE_MOTION_BACKEND is not None:
        return _HARDWARE_MOTION_BACKEND
    try:
        _HARDWARE_MOTION_BACKEND = _GpioZeroMotionBackend()
    except Exception as exc:
        _HARDWARE_MOTION_BACKEND = _UnavailableMotionBackend(str(exc))
    return _HARDWARE_MOTION_BACKEND


def _motion_status_payload(*, apply_config: bool = True) -> dict:
    now = time.time()
    with _HARDWARE_MOTION_LOCK:
        config = _motion_config_from_panel()
        backend = _motion_backend()
        if apply_config:
            try:
                backend.apply(config)
            except Exception as exc:
                backend.available = False
                backend.error = str(exc)
        motion = False
        if backend.available:
            try:
                motion = bool(backend.read())
            except Exception as exc:
                backend.available = False
                backend.error = str(exc)
        previous = bool(_HARDWARE_MOTION_RUNTIME.get("motion"))
        if motion != previous or not float(_HARDWARE_MOTION_RUNTIME.get("lastChangedAt") or 0.0):
            _HARDWARE_MOTION_RUNTIME["lastChangedAt"] = now
        _HARDWARE_MOTION_RUNTIME["motion"] = motion
        _HARDWARE_MOTION_RUNTIME["lastReadAt"] = now

        sensitivity_level = int(config["sensitivityLevel"])
        on_time_seconds = int(config["onTimeSeconds"])
        return {
            "ok": True,
            "available": bool(backend.available),
            "backend": str(getattr(backend, "backend", "unavailable")),
            "error": str(getattr(backend, "error", "") or ""),
            "motion": motion,
            "state": "motion" if motion else "clear",
            "lastChangedAt": int(_HARDWARE_MOTION_RUNTIME.get("lastChangedAt") or now),
            "readAt": int(now),
            "pins": _deepcopy_json(HARDWARE_MOTION_PINS),
            "config": config,
            "choices": {
                "pollSeconds": list(HARDWARE_MOTION_POLL_OPTIONS),
                "sensitivity": [
                    {"value": 0, "label": "Maximum", "detail": "Datasheet level 0 of 31; SENS = 0V"},
                    {"value": 25, "label": "Reduced", "detail": "Approx. datasheet level 25 of 31; SENS ~= 0.4 x VDD"},
                ],
                "onTime": [
                    {"value": 2, "label": "2 seconds", "detail": "ONTIME = 0V"},
                    {"value": 600, "label": "10 minutes", "detail": "ONTIME ~= 0.4 x VDD"},
                ],
            },
            "display": {
                "sensitivity": "Maximum (level 0)" if sensitivity_level == 0 else "Reduced (level 25)",
                "onTime": "2 seconds" if on_time_seconds == 2 else "10 minutes",
            },
            "electrical": {
                "stableBoardLevels": 2,
                "lowRatioVdd": 0.0,
                "highRatioVdd": 0.4,
                "note": "The installed 15k/10k dividers expose two stable DC settings. Continuous analog adjustment requires a DAC or filtered PWM hardware revision.",
            },
        }


def _set_motion_hardware(payload: object) -> dict:
    updates = payload if isinstance(payload, dict) else {}
    _write_motion_config(updates)
    # pollSeconds is a panel refresh preference, not an electrical setting.
    # Re-driving SENS and ONTIME for a poll-only change adds unnecessary GPIO
    # work and previously made the innocent 3s -> 6s selection share the same
    # failure path as a hardware output change.
    changes_hardware_output = any(key in updates for key in ("sensitivityLevel", "onTimeSeconds"))
    return _motion_status_payload(apply_config=changes_hardware_output)


def _initialize_motion_hardware() -> None:
    try:
        _motion_status_payload(apply_config=True)
    except Exception as exc:
        print(f"Motion sensor GPIO initialization failed: {exc}", flush=True)


def _parse_i2cdetect_output(output: str) -> list[dict]:
    devices: list[dict] = []
    for line in output.splitlines():
        line = line.strip()
        if not line or ":" not in line:
            continue
        row_label, _, remainder = line.partition(":")
        try:
            row_base = int(row_label, 16)
        except ValueError:
            continue
        for column, token in enumerate(remainder.split()):
            token = token.strip()
            if token == "--":
                continue
            address = row_base + column
            if token == "UU":
                devices.append({"address": f"0x{address:02X}", "decimal": address, "status": "in-use"})
                continue
            try:
                parsed = int(token, 16)
            except ValueError:
                continue
            devices.append({"address": f"0x{parsed:02X}", "decimal": parsed, "status": "found"})
    devices.sort(key=lambda item: item["decimal"])
    return devices

def _i2c_disabled_payload(now: float, detail: str = "") -> dict:
    # A missing /dev/i2c-1 is a setup/not-installed state, not an application
    # failure. Keep it out of the red error path so the hardware page stays
    # calm until real I2C sensors are added.
    notice = (
        f"I2C bus {HARDWARE_I2C_BUS} is not active yet. "
        "This is OK until I2C sensors are installed."
    )
    action = "Run scripts/install-pi.sh, then reboot once before I2C sensors will appear."
    if detail:
        action = f"{action} ({detail})"
    return {
        "backend": "disabled",
        "bus": HARDWARE_I2C_BUS,
        "devicePath": str(HARDWARE_I2C_DEVICE),
        "enabled": False,
        "available": False,
        "addresses": [],
        "devices": [],
        "scannedAt": int(now),
        "notice": notice,
        "action": action,
        "error": "",
    }


def _friendly_i2c_error(exc: Exception | str) -> str:
    raw = str(exc or "").strip()
    lower = raw.lower()
    if "no such file" in lower or str(HARDWARE_I2C_DEVICE) in raw and not HARDWARE_I2C_DEVICE.exists():
        return _i2c_disabled_payload(time.time(), raw).get("error", raw)
    if "permission denied" in lower or "could not open file" in lower and "permission" in lower:
        return (
            f"I2C permission denied for {HARDWARE_I2C_DEVICE}. "
            "The service user must be in the i2c group; run scripts/install-pi.sh, then log out/in or reboot."
        )
    if isinstance(exc, FileNotFoundError) or "no such file or directory: 'i2cdetect'" in lower or "i2cdetect" in lower and "not found" in lower:
        return "i2cdetect is not installed. Run scripts/install-pi.sh to install i2c-tools."
    return raw or "I2C scan failed"


def _scan_i2c_with_i2cdetect() -> dict:
    result = subprocess.run(
        ["i2cdetect", "-y", str(HARDWARE_I2C_BUS)],
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        timeout=4,
        check=False,
    )
    if result.returncode != 0:
        raise RuntimeError(result.stderr.strip() or result.stdout.strip() or "i2cdetect failed")
    devices = _parse_i2cdetect_output(result.stdout)
    return {
        "backend": "i2cdetect",
        "bus": HARDWARE_I2C_BUS,
        "devicePath": str(HARDWARE_I2C_DEVICE),
        "enabled": True,
        "available": True,
        "addresses": [item["address"] for item in devices],
        "devices": devices,
        "error": "",
    }


def _scan_i2c_with_smbus() -> dict:
    try:
        from smbus2 import SMBus  # type: ignore
    except Exception:
        from smbus import SMBus  # type: ignore
    devices: list[dict] = []
    with SMBus(HARDWARE_I2C_BUS) as bus:
        for address in range(0x03, 0x78):
            try:
                bus.read_byte(address)
            except Exception:
                continue
            devices.append({"address": f"0x{address:02X}", "decimal": address, "status": "found"})
    devices.sort(key=lambda item: item["decimal"])
    return {
        "backend": "smbus",
        "bus": HARDWARE_I2C_BUS,
        "devicePath": str(HARDWARE_I2C_DEVICE),
        "enabled": True,
        "available": True,
        "addresses": [item["address"] for item in devices],
        "devices": devices,
        "error": "",
    }


def _scan_i2c_devices(force: bool = False) -> dict:
    now = time.time()
    cached = _HARDWARE_LAST_I2C_SCAN.get("payload")
    if not force and cached and now - float(_HARDWARE_LAST_I2C_SCAN.get("at") or 0) < 3:
        return cached
    if not force and not cached:
        return {
            "backend": "not-scanned",
            "bus": HARDWARE_I2C_BUS,
            "devicePath": str(HARDWARE_I2C_DEVICE),
            "enabled": HARDWARE_I2C_DEVICE.exists(),
            "available": False,
            "addresses": [],
            "devices": [],
            "scannedAt": 0,
            "notice": "Open Hardware Information or press Refresh Hardware to scan I2C.",
            "error": "",
        }

    if not HARDWARE_I2C_DEVICE.exists():
        payload = _i2c_disabled_payload(now, f"missing {HARDWARE_I2C_DEVICE}")
        _HARDWARE_LAST_I2C_SCAN["at"] = now
        _HARDWARE_LAST_I2C_SCAN["payload"] = payload
        return payload

    errors: list[str] = []
    for scanner in (_scan_i2c_with_i2cdetect, _scan_i2c_with_smbus):
        try:
            payload = scanner()
            payload["bus"] = HARDWARE_I2C_BUS
            payload["scannedAt"] = int(now)
            _HARDWARE_LAST_I2C_SCAN["at"] = now
            _HARDWARE_LAST_I2C_SCAN["payload"] = payload
            return payload
        except Exception as exc:
            friendly = _friendly_i2c_error(exc)
            if friendly and friendly not in errors:
                errors.append(friendly)
    payload = {
        "backend": "unavailable",
        "bus": HARDWARE_I2C_BUS,
        "devicePath": str(HARDWARE_I2C_DEVICE),
        "enabled": HARDWARE_I2C_DEVICE.exists(),
        "available": False,
        "addresses": [],
        "devices": [],
        "scannedAt": int(now),
        "error": "; ".join(error for error in errors if error) or "No I2C scanner available",
    }
    _HARDWARE_LAST_I2C_SCAN["at"] = now
    _HARDWARE_LAST_I2C_SCAN["payload"] = payload
    return payload



def _fahrenheit_from_celsius(value_c: float) -> float:
    return value_c * 9.0 / 5.0 + 32.0


def _parse_i2c_address(value: str) -> int | None:
    raw = str(value or "").strip().lower()
    if not raw:
        return None
    try:
        return int(raw, 16 if raw.startswith("0x") else 10)
    except ValueError:
        return None


def _read_hwmon_temperature_sensor() -> dict | None:
    """Read kernel-exposed I2C/1-Wire ambient temperature sensors.

    This intentionally avoids the Pi CPU thermal zone. It only looks under
    /sys/bus/i2c and /sys/bus/w1 so it can be used as a room sensor fallback
    when Home Assistant or Wi-Fi is down.
    """
    candidates: list[Path] = []
    candidates.extend(Path("/sys/bus/i2c/devices").glob("*/hwmon/hwmon*/temp*_input"))
    candidates.extend(Path("/sys/bus/w1/devices").glob("28-*/w1_slave"))

    for path in candidates:
        try:
            if path.name == "w1_slave":
                raw = path.read_text(encoding="utf-8")
                if "YES" not in raw:
                    continue
                marker = "t="
                if marker not in raw:
                    continue
                temp_c = float(raw.rsplit(marker, 1)[1].strip()) / 1000.0
            else:
                raw = path.read_text(encoding="utf-8").strip()
                temp_c = float(raw) / 1000.0
            if not (-40.0 <= temp_c <= 60.0):
                continue
            name_path = path.parent / "name"
            try:
                label = name_path.read_text(encoding="utf-8").strip() or path.parent.name
            except OSError:
                label = path.parent.parent.name if path.parent.parent.name else path.parent.name
            return {
                "ok": True,
                "available": True,
                "temperatureF": round(_fahrenheit_from_celsius(temp_c), 1),
                "temperatureC": round(temp_c, 2),
                "source": "hwmon",
                "label": label,
                "path": str(path),
                "error": "",
            }
        except (OSError, ValueError):
            continue
    return None


def _smbus_class():
    try:
        from smbus2 import SMBus  # type: ignore
        return SMBus
    except Exception:
        from smbus import SMBus  # type: ignore
        return SMBus


def _read_tmp102_temperature(bus, address: int) -> float:
    data = bus.read_i2c_block_data(address, 0x00, 2)
    raw = ((int(data[0]) << 8) | int(data[1])) >> 4
    if raw & 0x800:
        raw -= 1 << 12
    return raw * 0.0625


def _read_sht3x_temperature(bus, address: int) -> float:
    bus.write_i2c_block_data(address, 0x24, [0x00])
    time.sleep(0.02)
    data = bus.read_i2c_block_data(address, 0x00, 6)
    raw = (int(data[0]) << 8) | int(data[1])
    return -45.0 + 175.0 * (raw / 65535.0)


def _parse_i2c_addresses(value: str, default: tuple[int, ...] = ()) -> list[int]:
    addresses: list[int] = []
    for part in str(value or "").replace(";", ",").split(","):
        address = _parse_i2c_address(part)
        if address is None or not (0x03 <= address <= 0x77) or address in addresses:
            continue
        addresses.append(address)
    return addresses or list(default)



def _temperature_sensor_default_addresses() -> tuple[str, str]:
    addresses = _parse_i2c_addresses(LOCAL_TEMP_SENSOR_ADDRESSES, (0x40, 0x41))
    if not addresses:
        addresses = [0x40, 0x41]
    if len(addresses) == 1:
        fallback = 0x41 if addresses[0] != 0x41 else 0x40
        addresses.append(fallback)
    return f"0x{addresses[0]:02X}", f"0x{addresses[1]:02X}"


def _normalize_temperature_sensor_config(value: object) -> dict:
    source = value if isinstance(value, dict) else {}
    address_1, address_2 = _temperature_sensor_default_addresses()

    def normalized_address(raw: object, fallback: str) -> str:
        parsed = _parse_i2c_address(str(raw or fallback))
        fallback_parsed = _parse_i2c_address(fallback) or 0x40
        return f"0x{(parsed if parsed is not None else fallback_parsed):02X}"

    try:
        primary_sensor = int(source.get("primarySensor", 2))
    except (TypeError, ValueError):
        primary_sensor = 2
    if primary_sensor not in (1, 2):
        primary_sensor = 2
    fallback_sensor = 1 if primary_sensor == 2 else 2

    return {
        "sensor1Address": normalized_address(source.get("sensor1Address"), address_1),
        "sensor2Address": normalized_address(source.get("sensor2Address"), address_2),
        "sensor1OffsetF": round(_number(source.get("sensor1OffsetF"), LOCAL_TEMP_SENSOR_DEFAULT_SENSOR1_OFFSET_F, -20.0, 20.0), 1),
        "sensor2OffsetF": round(_number(source.get("sensor2OffsetF"), LOCAL_TEMP_SENSOR_DEFAULT_SENSOR2_OFFSET_F, -20.0, 20.0), 1),
        "primarySensor": primary_sensor,
        "fallbackSensor": fallback_sensor,
        "maxDisagreementF": round(_number(source.get("maxDisagreementF"), LOCAL_TEMP_SENSOR_DEFAULT_MAX_PAIR_DELTA_F, 0.5, 20.0), 1),
        "maxJumpF": round(_number(source.get("maxJumpF"), LOCAL_TEMP_SENSOR_DEFAULT_MAX_JUMP_F, 3.0, 40.0), 1),
        "holdLastSeconds": int(round(_number(source.get("holdLastSeconds"), LOCAL_TEMP_SENSOR_DEFAULT_HOLD_LAST_SECONDS, 15.0, 600.0))),
    }


def _temperature_sensor_config(force_reload: bool = False) -> dict:
    """Read sensor settings without mutating or rewriting panel-config.json."""
    try:
        mtime_ns = PANEL_CONFIG_FILE.stat().st_mtime_ns if PANEL_CONFIG_FILE.exists() else None
    except OSError:
        mtime_ns = None
    cached = _LOCAL_TEMP_SENSOR_CONFIG_CACHE.get("config")
    if not force_reload and cached is not None and _LOCAL_TEMP_SENSOR_CONFIG_CACHE.get("mtimeNs") == mtime_ns:
        return _deepcopy_json(cached)

    record = _read_panel_config_record()
    panel_config = record.get("config") if isinstance(record, dict) else {}
    hardware = panel_config.get("hardware") if isinstance(panel_config, dict) and isinstance(panel_config.get("hardware"), dict) else {}
    saved = hardware.get("temperatureSensors") if isinstance(hardware.get("temperatureSensors"), dict) else {}
    normalized = _normalize_temperature_sensor_config(saved)
    _LOCAL_TEMP_SENSOR_CONFIG_CACHE["mtimeNs"] = mtime_ns
    _LOCAL_TEMP_SENSOR_CONFIG_CACHE["config"] = _deepcopy_json(normalized)
    return normalized


def _reset_local_temperature_runtime_state() -> None:
    with _LOCAL_TEMP_SENSOR_LOCK:
        _LOCAL_TEMP_SENSOR_CACHE["at"] = 0.0
        _LOCAL_TEMP_SENSOR_CACHE["payload"] = None
        _LOCAL_TEMP_SENSOR_HEALTH.clear()
        _LOCAL_TEMP_SENSOR_HEALTH.update({
            "lastAcceptedF": None,
            "lastAcceptedAt": 0.0,
            "selectedAddress": "",
            "sensorLastF": {},
            "sensorLastAt": {},
            "sensorFaults": {},
        })


def _save_temperature_sensor_config(value: object) -> dict:
    requested = value.get("config", value) if isinstance(value, dict) else {}
    normalized = _normalize_temperature_sensor_config(requested)

    # Preserve the existing panel configuration byte-for-byte at the data-tree
    # level except for the new hardware.temperatureSensors branch. Using the
    # general config migration writer here could fill unrelated newly introduced
    # defaults, which is harmless but violates this screen's narrow-save promise.
    with _PANEL_CONFIG_LOCK:
        try:
            raw_record = json.loads(PANEL_CONFIG_FILE.read_text(encoding="utf-8")) if PANEL_CONFIG_FILE.exists() else {}
        except (OSError, json.JSONDecodeError):
            raw_record = {}
        if not isinstance(raw_record, dict):
            raw_record = {}

        wrapped = isinstance(raw_record.get("config"), dict)
        if wrapped:
            existing_config = _deepcopy_json(raw_record.get("config") or {})
        else:
            existing_config = _deepcopy_json(raw_record)
        hardware = existing_config.setdefault("hardware", {})
        if not isinstance(hardware, dict):
            hardware = {}
            existing_config["hardware"] = hardware
        hardware["temperatureSensors"] = _deepcopy_json(normalized)

        now = int(time.time())
        if wrapped or not raw_record:
            next_version = int(raw_record.get("version", 0) or 0) + 1
            written = {
                **raw_record,
                "version": next_version,
                "updatedAt": now,
                "config": existing_config,
            }
        else:
            # Retain legacy unwrapped configuration shape. The normal reader
            # still supports it, and no unrelated keys are moved or replaced.
            written = existing_config
            next_version = int(raw_record.get("version", 0) or 0)
        _atomic_write_json(PANEL_CONFIG_FILE, written)

    _LOCAL_TEMP_SENSOR_CONFIG_CACHE["mtimeNs"] = None
    _LOCAL_TEMP_SENSOR_CONFIG_CACHE["config"] = None
    _reset_local_temperature_runtime_state()
    result = _temperature_sensor_configuration_payload(force=True)
    result.update({
        "message": "Temperature sensor configuration saved.",
        "configVersion": written.get("version", next_version) if isinstance(written, dict) else next_version,
        "configUpdatedAt": written.get("updatedAt", now) if isinstance(written, dict) else now,
    })
    return result


def _apply_hdc2080_sensor_adjustment(measurement: dict, sensor_number: int, config: dict) -> dict:
    adjusted = dict(measurement)
    raw_f = float(measurement.get("temperatureF"))
    raw_c = float(measurement.get("temperatureC"))
    offset_f = float(config.get(f"sensor{sensor_number}OffsetF") or 0.0)
    adjusted_f = raw_f + offset_f
    adjusted.update({
        "sensorNumber": sensor_number,
        "rawTemperatureF": round(raw_f, 2),
        "rawTemperatureC": round(raw_c, 2),
        "offsetF": round(offset_f, 1),
        "temperatureF": round(adjusted_f, 2),
        "temperatureC": round((adjusted_f - 32.0) * 5.0 / 9.0, 2),
        "healthy": True,
        "healthStatus": "ok",
        "jumpDeltaF": None,
    })
    return adjusted


def _read_hdc2080_measurement(bus, address: int) -> dict:
    """Trigger and read one HDC2080 temperature/humidity conversion."""
    bus.write_byte_data(address, 0x0F, 0x01)
    # Default 14-bit temperature + humidity conversion is about 1.27 ms. Ten
    # milliseconds leaves comfortable margin without slowing the 5-second poll.
    time.sleep(0.010)
    data = bus.read_i2c_block_data(address, 0x00, 4)
    if len(data) < 4:
        raise OSError(f"short HDC2080 read ({len(data)} bytes)")

    raw_temp = int(data[0]) | (int(data[1]) << 8)
    raw_humidity = int(data[2]) | (int(data[3]) << 8)
    temp_c = (raw_temp / 65536.0) * 165.0 - 40.0
    humidity = (raw_humidity / 65536.0) * 100.0
    # Thermostat control accepts the same practical range used for Home
    # Assistant temperature inputs: -40F through 130F.
    if not (-40.0 <= _fahrenheit_from_celsius(temp_c) <= 130.0):
        raise ValueError(f"unreasonable room temperature {temp_c:.2f}C")
    if not (0.0 <= humidity <= 100.0):
        raise ValueError(f"unreasonable humidity {humidity:.2f}%")
    return {
        "ok": True,
        "available": True,
        "address": f"0x{address:02X}",
        "temperatureF": round(_fahrenheit_from_celsius(temp_c), 2),
        "temperatureC": round(temp_c, 2),
        "humidity": round(humidity, 2),
        "error": "",
    }


def _select_hdc2080_pair_reading(
    readings: list[dict],
    errors: list[dict],
    now: float,
    config: dict | None = None,
) -> dict:
    config = _normalize_temperature_sensor_config(config or _temperature_sensor_config())
    max_disagreement = float(config.get("maxDisagreementF") or LOCAL_TEMP_SENSOR_DEFAULT_MAX_PAIR_DELTA_F)
    max_jump = float(config.get("maxJumpF") or LOCAL_TEMP_SENSOR_DEFAULT_MAX_JUMP_F)
    hold_last_seconds = float(config.get("holdLastSeconds") or LOCAL_TEMP_SENSOR_DEFAULT_HOLD_LAST_SECONDS)
    primary_number = int(config.get("primarySensor") or 2)
    if primary_number not in (1, 2):
        primary_number = 2
    fallback_number = 1 if primary_number == 2 else 2
    valid = sorted(
        [item for item in readings if item.get("available") and item.get("temperatureF") is not None],
        key=lambda item: int(item.get("sensorNumber") or 99),
    )
    sensor_last = _LOCAL_TEMP_SENSOR_HEALTH.setdefault("sensorLastF", {})
    sensor_last_at = _LOCAL_TEMP_SENSOR_HEALTH.setdefault("sensorLastAt", {})
    sensor_faults = _LOCAL_TEMP_SENSOR_HEALTH.setdefault("sensorFaults", {})
    previous_accepted = _LOCAL_TEMP_SENSOR_HEALTH.get("lastAcceptedF")
    previous_accepted_at = float(_LOCAL_TEMP_SENSOR_HEALTH.get("lastAcceptedAt") or 0.0)

    # Detect an actual sudden jump only when the same sensor was read recently.
    # A sensor returning after a long outage is compared with the live partner
    # instead of an hours-old sample.
    recent_window = max(30.0, LOCAL_TEMP_SENSOR_POLL_SECONDS * 4.0)
    for item in valid:
        address = str(item.get("address") or "")
        current_f = float(item["temperatureF"])
        previous_f = sensor_last.get(address)
        previous_at = float(sensor_last_at.get(address) or 0.0)
        jump_delta = None
        if previous_f is not None and previous_at and now - previous_at <= recent_window:
            jump_delta = abs(current_f - float(previous_f))
        item["jumpDeltaF"] = round(jump_delta, 2) if jump_delta is not None else None
        if jump_delta is not None and jump_delta >= max_jump:
            sensor_faults[address] = {
                "reason": f"sudden change of {jump_delta:.1f}F exceeded {max_jump:.1f}F",
                "since": now,
                "goodCount": 0,
            }

    # A jump fault is latched until the sensor agrees with the other channel or
    # the last trusted panel temperature for several consecutive samples. This
    # prevents one bad sample from becoming the new accepted baseline.
    by_number = {int(item.get("sensorNumber") or 0): item for item in valid}
    for item in valid:
        address = str(item.get("address") or "")
        fault = sensor_faults.get(address)
        if not isinstance(fault, dict):
            item["healthy"] = True
            item["healthStatus"] = "ok"
            continue
        other_number = 1 if int(item.get("sensorNumber") or 0) == 2 else 2
        other = by_number.get(other_number)
        close_to_other = bool(
            other
            and str(other.get("address") or "") not in sensor_faults
            and abs(float(item["temperatureF"]) - float(other["temperatureF"])) <= max_disagreement
        )
        close_to_last = bool(
            previous_accepted is not None
            and abs(float(item["temperatureF"]) - float(previous_accepted)) <= max_disagreement
        )
        stable = item.get("jumpDeltaF") is None or float(item.get("jumpDeltaF") or 0.0) < max_jump / 2.0
        if stable and (close_to_other or close_to_last):
            fault["goodCount"] = int(fault.get("goodCount") or 0) + 1
            if int(fault["goodCount"]) >= LOCAL_TEMP_SENSOR_RECOVERY_SAMPLES:
                sensor_faults.pop(address, None)
                item["healthy"] = True
                item["healthStatus"] = "recovered"
                continue
        else:
            fault["goodCount"] = 0
        item["healthy"] = False
        item["healthStatus"] = "fault"
        item["ignoredReason"] = str(fault.get("reason") or "sensor health fault")

    for item in valid:
        address = str(item.get("address") or "")
        sensor_last[address] = float(item["temperatureF"])
        sensor_last_at[address] = now

    healthy_by_number = {
        int(item.get("sensorNumber") or 0): item
        for item in valid
        if bool(item.get("healthy", True))
    }
    primary = healthy_by_number.get(primary_number)
    fallback = healthy_by_number.get(fallback_number)
    pair_delta = None
    if len(valid) >= 2:
        pair_delta = abs(float(valid[0]["temperatureF"]) - float(valid[1]["temperatureF"]))

    selected: dict | None = primary or fallback
    strategy = (
        f"primary-sensor-{primary_number}"
        if primary is not None
        else f"fallback-sensor-{fallback_number}"
        if fallback is not None
        else ""
    )
    health_flag = False
    health_status = "ok"
    health_messages: list[str] = []

    if pair_delta is not None and pair_delta > max_disagreement:
        health_flag = True
        health_status = "warning"
        health_messages.append(f"Sensor readings differ by {pair_delta:.1f}F (limit {max_disagreement:.1f}F).")
    if errors:
        health_flag = True
        health_status = "warning"
        failed = ", ".join(
            f"sensor {item.get('sensorNumber')}" if item.get("sensorNumber") else str(item.get("address") or "sensor")
            for item in errors
        )
        health_messages.append(f"No valid response from {failed}.")
    unhealthy = [item for item in valid if not bool(item.get("healthy", True))]
    if unhealthy:
        health_flag = True
        health_status = "warning"
        for item in unhealthy:
            health_messages.append(
                f"Sensor {item.get('sensorNumber')} fault: {item.get('ignoredReason') or 'failed health check'}."
            )
    if selected is fallback and primary is None:
        health_flag = True
        health_status = "fallback"
        health_messages.append(
            f"Panel temperature is using sensor {fallback_number} because primary sensor {primary_number} is unavailable or failed its health check."
        )

    if selected is not None:
        selected_number = int(selected.get("sensorNumber") or 0)
        for item in valid:
            item["used"] = item is selected
            if item is not selected and not item.get("ignoredReason"):
                item_number = int(item.get("sensorNumber") or 0)
                if item_number == fallback_number and selected_number == primary_number:
                    item["ignoredReason"] = f"comparison/fallback sensor; panel temperature uses sensor {primary_number}"
                else:
                    item["ignoredReason"] = "not selected"
        temp_f = float(selected["temperatureF"])
        temp_c = float(selected["temperatureC"])
        humidity = selected.get("humidity")
        _LOCAL_TEMP_SENSOR_HEALTH["lastAcceptedF"] = round(temp_f, 2)
        _LOCAL_TEMP_SENSOR_HEALTH["lastAcceptedAt"] = now
        _LOCAL_TEMP_SENSOR_HEALTH["selectedAddress"] = str(selected.get("address") or "")
        label = f"HDC2080 sensor {selected_number} ({'primary' if selected_number == primary_number else 'fallback'})"
        if health_flag and not health_messages:
            health_messages.append("Temperature sensor health warning.")
        return {
            "ok": True,
            "available": True,
            "temperatureF": round(temp_f, 1),
            "temperatureC": round(temp_c, 2),
            "humidity": round(float(humidity), 1) if humidity is not None else None,
            "source": "hdc2080-pair",
            "label": label,
            "addresses": [str(selected.get("address") or "")],
            "strategy": strategy,
            "primarySensor": primary_number,
            "fallbackSensor": fallback_number,
            "activeSensor": selected_number,
            "degraded": bool(health_flag),
            "healthFlag": bool(health_flag),
            "healthStatus": health_status,
            "healthMessage": " ".join(dict.fromkeys(health_messages)),
            "temperatureDeltaF": round(pair_delta, 2) if pair_delta is not None else None,
            "maxAllowedDeltaF": round(max_disagreement, 1),
            "maxJumpF": round(max_jump, 1),
            "ignoredAddresses": [str(item.get("address") or "") for item in valid if item is not selected],
            "sensors": sorted(valid + errors, key=lambda item: int(item.get("sensorNumber") or 99)),
            "error": "; ".join(str(item.get("error") or "") for item in errors if item.get("error")),
        }

    # Neither channel is currently trustworthy. Hold the most recent accepted
    # temperature briefly so one I2C glitch cannot stop HVAC control instantly.
    if previous_accepted is not None and now - previous_accepted_at <= hold_last_seconds:
        for item in valid:
            item["used"] = False
            if not item.get("ignoredReason"):
                item["ignoredReason"] = "no healthy sensor available"
        message = "Both temperature sensors are unavailable or failed health checks; holding the last trusted panel temperature."
        return {
            "ok": True,
            "available": True,
            "temperatureF": round(float(previous_accepted), 1),
            "temperatureC": round((float(previous_accepted) - 32.0) * 5.0 / 9.0, 2),
            "humidity": None,
            "source": "hdc2080-pair",
            "label": "HDC2080 sensors (holding last trusted reading)",
            "addresses": [],
            "strategy": "hold-last-good",
            "primarySensor": primary_number,
            "fallbackSensor": fallback_number,
            "activeSensor": None,
            "degraded": True,
            "healthFlag": True,
            "healthStatus": "hold",
            "healthMessage": message,
            "temperatureDeltaF": round(pair_delta, 2) if pair_delta is not None else None,
            "maxAllowedDeltaF": round(max_disagreement, 1),
            "maxJumpF": round(max_jump, 1),
            "ignoredAddresses": [str(item.get("address") or "") for item in valid],
            "sensors": sorted(valid + errors, key=lambda item: int(item.get("sensorNumber") or 99)),
            "error": message,
        }

    message = "No trustworthy onboard temperature sensor is available."
    return {
        "ok": False,
        "available": False,
        "temperatureF": None,
        "temperatureC": None,
        "humidity": None,
        "source": "hdc2080-pair",
        "label": "HDC2080 sensors unavailable",
        "addresses": [],
        "strategy": "unavailable",
        "primarySensor": primary_number,
        "fallbackSensor": fallback_number,
        "activeSensor": None,
        "degraded": True,
        "healthFlag": True,
        "healthStatus": "unavailable",
        "healthMessage": message,
        "temperatureDeltaF": round(pair_delta, 2) if pair_delta is not None else None,
        "maxAllowedDeltaF": round(max_disagreement, 1),
        "maxJumpF": round(max_jump, 1),
        "ignoredAddresses": [str(item.get("address") or "") for item in valid],
        "sensors": sorted(valid + errors, key=lambda item: int(item.get("sensorNumber") or 99)),
        "error": "; ".join(str(item.get("error") or "") for item in errors if item.get("error")) or message,
    }


def _read_hdc2080_pair_sensor() -> dict | None:
    config = _temperature_sensor_config()
    address_values = [config.get("sensor1Address"), config.get("sensor2Address")]
    addresses = [_parse_i2c_address(value) for value in address_values]
    addresses = [address for address in addresses if address is not None]
    if not addresses:
        return None
    try:
        SMBus = _smbus_class()
    except Exception as exc:
        return {
            "ok": False,
            "available": False,
            "temperatureF": None,
            "temperatureC": None,
            "humidity": None,
            "source": "hdc2080-pair",
            "label": "HDC2080 sensors unavailable",
            "error": str(exc),
            "sensors": [],
            "healthFlag": True,
            "healthStatus": "unavailable",
            "healthMessage": str(exc),
        }

    readings: list[dict] = []
    errors: list[dict] = []
    try:
        with SMBus(HARDWARE_I2C_BUS) as bus:
            for sensor_number, address in enumerate(addresses, start=1):
                try:
                    reading = _read_hdc2080_measurement(bus, address)
                    readings.append(_apply_hdc2080_sensor_adjustment(reading, sensor_number, config))
                except Exception as exc:
                    errors.append({
                        "ok": False,
                        "available": False,
                        "sensorNumber": sensor_number,
                        "address": f"0x{address:02X}",
                        "temperatureF": None,
                        "temperatureC": None,
                        "rawTemperatureF": None,
                        "rawTemperatureC": None,
                        "offsetF": config.get(f"sensor{sensor_number}OffsetF"),
                        "humidity": None,
                        "healthy": False,
                        "healthStatus": "unavailable",
                        "used": False,
                        "error": str(exc),
                    })
    except Exception as exc:
        for sensor_number, address in enumerate(addresses, start=1):
            errors.append({
                "ok": False,
                "available": False,
                "sensorNumber": sensor_number,
                "address": f"0x{address:02X}",
                "temperatureF": None,
                "temperatureC": None,
                "rawTemperatureF": None,
                "rawTemperatureC": None,
                "offsetF": config.get(f"sensor{sensor_number}OffsetF"),
                "humidity": None,
                "healthy": False,
                "healthStatus": "unavailable",
                "used": False,
                "error": str(exc),
            })
    return _select_hdc2080_pair_reading(readings, errors, time.time(), config)


def _read_direct_i2c_temperature_sensor() -> dict | None:
    if not HARDWARE_I2C_DEVICE.exists():
        return None
    sensor_type = LOCAL_TEMP_SENSOR_TYPE

    if sensor_type in {"auto", "hdc2080", "hdc20x0", "hdc20xx"}:
        hdc_payload = _read_hdc2080_pair_sensor()
        if hdc_payload and (hdc_payload.get("available") or sensor_type != "auto"):
            return hdc_payload

    address_override = _parse_i2c_address(LOCAL_TEMP_SENSOR_ADDRESS)
    probes: list[tuple[str, int]] = []
    if address_override is not None:
        if sensor_type in {"sht30", "sht31", "sht3x"}:
            probes.append(("sht3x", address_override))
        elif sensor_type in {"tmp102", "tmp112", "tmp10x"}:
            probes.append(("tmp102", address_override))
        elif sensor_type == "auto":
            probes.extend((kind, address_override) for kind in ("sht3x", "tmp102"))
    elif sensor_type in {"auto", "sht30", "sht31", "sht3x"}:
        probes.extend(("sht3x", address) for address in (0x44, 0x45))
    if address_override is None and sensor_type in {"auto", "tmp102", "tmp112", "tmp10x"}:
        probes.extend(("tmp102", address) for address in (0x48, 0x49, 0x4A, 0x4B))

    if not probes:
        return None

    try:
        SMBus = _smbus_class()
    except Exception:
        return None

    errors: list[str] = []
    try:
        with SMBus(HARDWARE_I2C_BUS) as bus:
            for kind, address in probes:
                try:
                    if kind == "sht3x":
                        temp_c = _read_sht3x_temperature(bus, address)
                        label = f"SHT3x 0x{address:02X}"
                    else:
                        temp_c = _read_tmp102_temperature(bus, address)
                        label = f"TMP102 0x{address:02X}"
                    if not (-40.0 <= temp_c <= 60.0):
                        raise ValueError(f"unreasonable reading {temp_c:.2f}C")
                    return {
                        "ok": True,
                        "available": True,
                        "temperatureF": round(_fahrenheit_from_celsius(temp_c), 1),
                        "temperatureC": round(temp_c, 2),
                        "source": "i2c",
                        "label": label,
                        "address": f"0x{address:02X}",
                        "error": "",
                    }
                except Exception as exc:
                    errors.append(f"{kind} 0x{address:02X}: {exc}")
                    continue
    except Exception as exc:
        errors.append(str(exc))
    if address_override is not None and errors:
        return {"ok": False, "available": False, "temperatureF": None, "temperatureC": None, "source": "i2c", "label": "", "error": "; ".join(errors[-3:])}
    return None

def _read_local_temperature_sensor(force: bool = False) -> dict:
    now = time.time()
    with _LOCAL_TEMP_SENSOR_LOCK:
        cached = _LOCAL_TEMP_SENSOR_CACHE.get("payload")
        if not force and cached and now - float(_LOCAL_TEMP_SENSOR_CACHE.get("at") or 0) < LOCAL_TEMP_SENSOR_POLL_SECONDS:
            return _deepcopy_json(cached)

        if not LOCAL_TEMP_SENSOR_ENABLED:
            payload = {"ok": True, "available": False, "temperatureF": None, "temperatureC": None, "source": "disabled", "label": "", "error": "Local temperature sensor disabled"}
        else:
            # Prefer the dedicated room sensors over any unrelated kernel hwmon
            # device that may be present on the Raspberry Pi.
            payload = _read_direct_i2c_temperature_sensor() or _read_hwmon_temperature_sensor()
            if not payload:
                payload = {
                    "ok": True,
                    "available": False,
                    "temperatureF": None,
                    "temperatureC": None,
                    "source": "none",
                    "label": "No onboard room temperature sensor found",
                    "error": "",
                }
        payload["readAt"] = int(now)
        _LOCAL_TEMP_SENSOR_CACHE["at"] = now
        _LOCAL_TEMP_SENSOR_CACHE["payload"] = _deepcopy_json(payload)
        return _deepcopy_json(payload)


def _thermostat_should_use_local_temp_sensor(thermostat: dict, now: float) -> bool:
    if _room_temp_control_mode(thermostat) == "external":
        return False
    mode = LOCAL_TEMP_SENSOR_MODE
    if mode in {"primary", "onboard", "local", "always", "on", "force"}:
        return True
    source = str(thermostat.get("currentTempSource") or "").strip().lower()
    if source in LOCAL_TEMP_SOURCE_NAMES:
        return True
    if mode in {"fallback", "auto", "ha-fallback", "home-assistant-fallback"} and source == "home-assistant":
        last_update = _number(thermostat.get("currentTempUpdatedAt"), 0, 0)
        return not last_update or now - last_update >= LOCAL_TEMP_SENSOR_STALE_SECONDS
    return False



def _selected_ha_temperature_entity() -> dict | None:
    try:
        record = _read_panel_config_record()
        config = record.get("config") if isinstance(record, dict) else {}
        ha = (((config or {}).get("integrations") or {}).get("homeAssistant") or {})
        selected = ha.get("currentTempEntity")
        if isinstance(selected, dict):
            eid = str(selected.get("entityId") or selected.get("entity_id") or "").strip()
            if eid:
                return {"entityId": eid, "name": str(selected.get("name") or selected.get("friendly_name") or eid)}
        if isinstance(selected, str) and selected.strip():
            eid = selected.strip()
            return {"entityId": eid, "name": eid}
    except Exception:
        return None
    return None


def _temperature_from_ha_state_item(item: dict) -> tuple[float | None, str]:
    attrs = item.get("attributes") or {}
    # A sensor stores the temperature in state; a climate entity stores the
    # measured room temperature in current_temperature.
    raw = attrs.get("current_temperature")
    if raw is None:
        raw = item.get("state")
    try:
        value = float(raw)
    except (TypeError, ValueError):
        return None, ""
    unit = str(attrs.get("temperature_unit") or attrs.get("unit_of_measurement") or "").strip()
    if unit.lower() in {"°c", "c", "celsius"}:
        value = value * 9.0 / 5.0 + 32.0
    if not (-40.0 <= value <= 130.0):
        return None, unit
    return round(value, 1), unit



def _virtual_temp_override_active(thermostat: dict) -> bool:
    source = str(thermostat.get("currentTempSource") or "").strip().lower()
    until = _number(thermostat.get("virtualTempOverrideUntil"), 0, 0, None)
    return source == "virtual" and until > int(time.time() * 1000)


def _clear_expired_virtual_temp_override(thermostat: dict) -> dict:
    source = str(thermostat.get("currentTempSource") or "").strip().lower()
    until = _number(thermostat.get("virtualTempOverrideUntil"), 0, 0, None)
    if source == "virtual" and until and until <= int(time.time() * 1000):
        updated = dict(thermostat)
        updated["virtualTempOverrideUntil"] = 0
        # Return to the normal runtime source. The onboard HDC2080 pair is
        # primary; Home Assistant is used only if the pair is unavailable.
        if LOCAL_TEMP_SENSOR_ENABLED and LOCAL_TEMP_SENSOR_MODE in {"primary", "onboard", "local", "always", "on", "force"}:
            updated["currentTempSource"] = "onboard"
            updated["currentTempSourceName"] = "Onboard HDC2080 Sensors"
        elif _selected_ha_temperature_entity():
            updated["currentTempSource"] = "home-assistant"
            updated["currentTempSourceName"] = "Home Assistant Sensor"
        return _merge_thermostat_state(updated)
    return thermostat


def _apply_selected_ha_temperature_sensor_if_needed(thermostat: dict, *, commit: bool = True) -> dict:
    if _virtual_temp_override_active(thermostat):
        return thermostat
    source = _selected_ha_temperature_entity()
    if not source:
        return thermostat
    ha_url, token = _ha_credentials_from_panel_config()
    if not ha_url or not token:
        return thermostat
    entity_id = str(source.get("entityId") or "").strip()
    if not entity_id:
        return thermostat

    now = time.monotonic()
    with _HA_ROOM_TEMP_RETRY_LOCK:
        retry_after = float(_HA_ROOM_TEMP_RETRY_AFTER.get(entity_id) or 0.0)
    if retry_after > now:
        return thermostat

    try:
        item = _ha_state_cached(ha_url, token, entity_id)
        if not isinstance(item, dict):
            return thermostat
        temp_f, _unit = _temperature_from_ha_state_item(item)
        if temp_f is None:
            return thermostat
        attrs = item.get("attributes") or {}
        label = str(source.get("name") or attrs.get("friendly_name") or entity_id).strip() or entity_id
        updated = dict(thermostat)
        updated["currentTemp"] = temp_f
        updated["currentTempUpdatedAt"] = int(time.time())
        updated["currentTempSource"] = "home-assistant"
        updated["currentTempSourceName"] = label
        updated["runtimeTempSource"] = "home-assistant"
        updated["runtimeTempSourceName"] = label
        with _HA_ROOM_TEMP_RETRY_LOCK:
            _HA_ROOM_TEMP_RETRY_AFTER.pop(entity_id, None)
            _HA_ROOM_TEMP_LAST_ERROR.pop(entity_id, None)
        if commit and updated != thermostat:
            _write_thermostat_record(updated, persist=False)
        return updated
    except Exception as exc:
        message = str(exc)
        missing = "HTTP 404" in message or "Entity not found" in message
        retry_seconds = HA_ROOM_TEMP_MISSING_RETRY_SECONDS if missing else HA_ROOM_TEMP_ERROR_RETRY_SECONDS
        error_key = "missing" if missing else message[:160]
        should_log = False
        with _HA_ROOM_TEMP_RETRY_LOCK:
            previous_error = _HA_ROOM_TEMP_LAST_ERROR.get(entity_id)
            previous_retry = float(_HA_ROOM_TEMP_RETRY_AFTER.get(entity_id) or 0.0)
            if previous_error != error_key or previous_retry <= now:
                should_log = True
            _HA_ROOM_TEMP_LAST_ERROR[entity_id] = error_key
            _HA_ROOM_TEMP_RETRY_AFTER[entity_id] = now + retry_seconds
        if should_log:
            if missing:
                print(
                    f"Home Assistant room temperature entity {entity_id} was not found; "
                    f"using onboard fallback and retrying in {retry_seconds:g}s.",
                    flush=True,
                )
            else:
                print(
                    f"Home Assistant room temperature update failed for {entity_id}: {exc}; "
                    f"retrying in {retry_seconds:g}s.",
                    flush=True,
                )
        return thermostat


def _selected_ha_outdoor_temperature_entity() -> dict | None:
    try:
        record = _read_panel_config_record()
        config = record.get("config") if isinstance(record, dict) else {}
        ha = (((config or {}).get("integrations") or {}).get("homeAssistant") or {})
        selected = ha.get("outdoorTempEntity") or ha.get("outsideTempEntity") or ha.get("weatherEntity")
        if isinstance(selected, dict):
            eid = str(selected.get("entityId") or selected.get("entity_id") or "").strip()
            if eid:
                return {"entityId": eid, "name": str(selected.get("name") or selected.get("friendly_name") or eid)}
        if isinstance(selected, str) and selected.strip():
            eid = selected.strip()
            return {"entityId": eid, "name": eid}
    except Exception:
        return None
    return None


def _apply_selected_ha_outdoor_temperature_sensor_if_needed(thermostat: dict, *, commit: bool = True) -> dict:
    source = _selected_ha_outdoor_temperature_entity()
    if not source:
        return thermostat
    ha_url, token = _ha_credentials_from_panel_config()
    if not ha_url or not token:
        return thermostat
    entity_id = str(source.get("entityId") or "").strip()
    if not entity_id:
        return thermostat
    try:
        item = _ha_state_cached(ha_url, token, entity_id)
        if not isinstance(item, dict):
            return thermostat
        attrs = item.get("attributes") or {}
        label = str(source.get("name") or attrs.get("friendly_name") or entity_id).strip() or entity_id
        updated = dict(thermostat)

        if entity_id.startswith("weather."):
            weather = _normalize_weather_item(item)
            if weather.get("temperature") is not None:
                updated["outdoorTemp"] = round(float(weather.get("temperature")), 1)
            if weather.get("windSpeed") is not None:
                updated["outdoorWindSpeed"] = round(float(weather.get("windSpeed")), 1)
            if weather.get("windSpeedUnit"):
                updated["outdoorWindUnit"] = str(weather.get("windSpeedUnit") or "mph")
        else:
            temp_f, _unit = _temperature_from_ha_state_item(item)
            if temp_f is None:
                return thermostat
            updated["outdoorTemp"] = temp_f

        updated["outdoorTempSource"] = "home-assistant"
        updated["outdoorTempSourceName"] = label
        if commit and updated != thermostat:
            _write_thermostat_record(updated, persist=False)
        return updated
    except Exception as exc:
        print(f"Home Assistant outdoor temperature update failed for {entity_id}: {exc}", flush=True)
        return thermostat


def _apply_local_temperature_sensor_if_needed(
    record: dict,
    *,
    sensor: dict | None = None,
    force_use: bool = False,
    commit: bool = True,
) -> dict:
    thermostat = record.get("thermostat") or {}
    if _virtual_temp_override_active(thermostat):
        return thermostat
    now = time.time()
    if not force_use and not _thermostat_should_use_local_temp_sensor(thermostat, now):
        return thermostat
    sensor = sensor if isinstance(sensor, dict) else _read_local_temperature_sensor()
    temp_f = sensor.get("temperatureF")
    if not sensor.get("available") or temp_f is None:
        return thermostat
    try:
        next_temp = round(float(temp_f), 1)
    except (TypeError, ValueError):
        return thermostat
    if not (-40.0 <= next_temp <= 130.0):
        return thermostat
    label = str(sensor.get("label") or "Onboard HDC2080 Sensors").strip() or "Onboard HDC2080 Sensors"
    updated = dict(thermostat)
    updated["currentTemp"] = next_temp
    updated["currentTempUpdatedAt"] = int(now)
    updated["currentTempSource"] = "onboard"
    updated["currentTempSourceName"] = label
    updated["runtimeTempSource"] = "onboard"
    updated["runtimeTempSourceName"] = label
    humidity = sensor.get("humidity")
    if humidity is not None:
        try:
            next_humidity = round(float(humidity), 1)
            if 0.0 <= next_humidity <= 100.0:
                updated["humidity"] = next_humidity
        except (TypeError, ValueError):
            pass
    updated["onboardTempSensorStatus"] = {
        "strategy": str(sensor.get("strategy") or "single"),
        "primarySensor": sensor.get("primarySensor", 2),
        "activeSensor": sensor.get("activeSensor"),
        "degraded": bool(sensor.get("degraded")),
        "healthFlag": bool(sensor.get("healthFlag")),
        "healthStatus": str(sensor.get("healthStatus") or "ok"),
        "healthMessage": str(sensor.get("healthMessage") or ""),
        "temperatureDeltaF": sensor.get("temperatureDeltaF"),
        "maxAllowedDeltaF": sensor.get("maxAllowedDeltaF"),
        "maxJumpF": sensor.get("maxJumpF"),
        "ignoredAddresses": list(sensor.get("ignoredAddresses") or []),
    }
    if commit and updated != thermostat:
        _write_thermostat_record(updated, persist=False)
    return updated


def _thermostat_control_loop() -> None:
    print(
        f"Smart Thermostat autonomous control loop started; interval={CONTROL_LOOP_INTERVAL_SECONDS}s "
        f"local_temp_mode={LOCAL_TEMP_SENSOR_MODE}.",
        flush=True,
    )
    while not _CONTROL_LOOP_STOP.wait(CONTROL_LOOP_INTERVAL_SECONDS):
        try:
            control_generation = _thermostat_control_generation_snapshot()
            record = _read_thermostat_record()
            thermal_protection = _thermal_protection_status()
            thermostat = (
                _apply_thermal_safety_runtime_logic(record)
                if thermal_protection.get("active")
                else _apply_runtime_thermostat_logic(record)
            )
            if control_generation != _thermostat_control_generation_snapshot():
                continue
            outputs = _thermostat_outputs(thermostat)
            # A panel/HA command that arrived after this runtime snapshot owns
            # the outputs. Skip the stale hardware pass; the command's immediate
            # async apply and the next control-loop iteration use the new state.
            if control_generation != _thermostat_control_generation_snapshot():
                continue
            _apply_thermostat_outputs_to_hardware(outputs, thermostat)
            # Device Internet is retired; preserve the old data for backups,
            # but do not run scheduled network changes behind the new UI.
            _volume_lock_shared_reconcile_if_due()
        except Exception as exc:  # noqa: BLE001 - keep local HVAC control alive
            print(f"Thermostat autonomous control loop error: {exc}", flush=True)


def _start_thermostat_control_loop() -> None:
    global _CONTROL_LOOP_THREAD_STARTED
    if not CONTROL_LOOP_ENABLED or _CONTROL_LOOP_THREAD_STARTED:
        return
    _CONTROL_LOOP_THREAD_STARTED = True
    thread = threading.Thread(target=_thermostat_control_loop, name="thermostat-control-loop", daemon=True)
    thread.start()


def _temperature_sensor_configuration_payload(force: bool = False) -> dict:
    config = _temperature_sensor_config()
    temperature = _read_local_temperature_sensor(force=force)
    return {
        "ok": True,
        "config": config,
        "temperature": temperature,
        "panelTemperature": temperature.get("temperatureF") if isinstance(temperature, dict) else None,
        "primarySensor": int(config.get("primarySensor") or 2),
        "fallbackSensor": int(config.get("fallbackSensor") or 1),
        "activeSensor": temperature.get("activeSensor") if isinstance(temperature, dict) else None,
        "healthFlag": bool(temperature.get("healthFlag")) if isinstance(temperature, dict) else True,
        "healthStatus": str(temperature.get("healthStatus") or "unknown") if isinstance(temperature, dict) else "unknown",
        "healthMessage": str(temperature.get("healthMessage") or "") if isinstance(temperature, dict) else "",
    }


def _screen_lock_status_payload() -> dict:
    """Return the touchscreen-owned lock state without changing it."""
    with _SCREEN_LOCK_STATUS_LOCK:
        locked = bool(_SCREEN_LOCK_STATUS.get("locked"))
        security_locked = bool(locked and _SCREEN_LOCK_STATUS.get("securityLocked"))
        updated_at = int(_SCREEN_LOCK_STATUS.get("updatedAt") or 0)
        sequence = int(_SCREEN_LOCK_STATUS.get("sequence") or 0)
    return {
        "locked": locked,
        "securityLocked": security_locked,
        "mode": "security" if security_locked else "guest" if locked else "unlocked",
        "updatedAt": updated_at,
        "sequence": sequence,
    }


def _screen_lock_command_payload() -> dict:
    """Return the latest Home Assistant guest-lock command for the native UI."""
    with _SCREEN_LOCK_STATUS_LOCK:
        sequence = int(_SCREEN_LOCK_COMMAND.get("sequence") or 0)
        acknowledged = int(_SCREEN_LOCK_COMMAND.get("acknowledgedSequence") or 0)
        requested = _SCREEN_LOCK_COMMAND.get("requestedLocked")
        updated_at = int(_SCREEN_LOCK_COMMAND.get("updatedAt") or 0)
    pending = bool(sequence > acknowledged and requested is not None)
    return {
        "sequence": sequence,
        "acknowledgedSequence": acknowledged,
        "pending": pending,
        "requestedLocked": bool(requested) if requested is not None else None,
        "action": "lock" if requested is True else "unlock" if requested is False else "",
        "updatedAt": updated_at,
    }


def _request_screen_lock_control(payload: object) -> dict:
    """Queue the normal guest lock for the native UI; secure lock stays local-only."""
    raw = payload if isinstance(payload, dict) else {}
    action = str(raw.get("action") or "").strip().lower()
    if action in {"lock", "locked", "on"}:
        requested_locked = True
    elif action in {"unlock", "unlocked", "off"}:
        requested_locked = False
    elif "locked" in raw:
        requested_locked = _boolish(raw.get("locked"))
    else:
        return {"ok": False, "error": "Use action lock/unlock or provide locked=true/false."}

    with _SCREEN_LOCK_STATUS_LOCK:
        if not requested_locked and bool(_SCREEN_LOCK_STATUS.get("securityLocked")):
            return {
                "ok": False,
                "error": "Security lock must be unlocked on the thermostat with the Settings code.",
                "screenLock": _screen_lock_status_payload(),
            }
        next_sequence = max(int(_SCREEN_LOCK_COMMAND.get("sequence") or 0) + 1, time.monotonic_ns())
        _SCREEN_LOCK_COMMAND["sequence"] = next_sequence
        _SCREEN_LOCK_COMMAND["requestedLocked"] = bool(requested_locked)
        _SCREEN_LOCK_COMMAND["updatedAt"] = int(time.time())

    # Give the native process a short window to consume the localhost command so
    # Home Assistant usually gets a confirmed state instead of an optimistic one.
    deadline = time.monotonic() + 3.0
    while time.monotonic() < deadline:
        with _SCREEN_LOCK_STATUS_LOCK:
            acknowledged = int(_SCREEN_LOCK_COMMAND.get("acknowledgedSequence") or 0)
            actual_locked = bool(_SCREEN_LOCK_STATUS.get("locked"))
            security_locked = bool(_SCREEN_LOCK_STATUS.get("securityLocked"))
        if acknowledged >= next_sequence:
            return {
                "ok": True,
                "applied": actual_locked == bool(requested_locked) and not (not requested_locked and security_locked),
                "screenLock": _screen_lock_status_payload(),
                "command": _screen_lock_command_payload(),
            }
        time.sleep(0.05)

    return {
        "ok": True,
        "applied": False,
        "pending": True,
        "screenLock": _screen_lock_status_payload(),
        "command": _screen_lock_command_payload(),
    }


def _set_screen_lock_status(payload: object) -> dict:
    """Accept a local mirror of the native screen lock state and acknowledge remote commands."""
    raw = payload if isinstance(payload, dict) else {}
    locked = _boolish(raw.get("locked"))
    security_locked = bool(locked and _boolish(raw.get("securityLocked", raw.get("security_locked", False))))
    try:
        sequence = max(0, int(raw.get("sequence") or 0))
    except (TypeError, ValueError):
        sequence = 0

    with _SCREEN_LOCK_STATUS_LOCK:
        current_sequence = int(_SCREEN_LOCK_STATUS.get("sequence") or 0)
        # Native reporting is asynchronous. Ignore an older request that arrives
        # after a newer lock/unlock state so Home Assistant cannot be rolled back
        # by thread or network timing. Sequence-less local diagnostics advance
        # the current sequence instead of weakening that ordering guarantee.
        if sequence <= 0:
            sequence = current_sequence + 1
        elif current_sequence and sequence < current_sequence:
            return {"ok": True, "stale": True, "screenLock": _screen_lock_status_payload()}
        _SCREEN_LOCK_STATUS["locked"] = locked
        _SCREEN_LOCK_STATUS["securityLocked"] = security_locked
        _SCREEN_LOCK_STATUS["updatedAt"] = int(time.time())
        _SCREEN_LOCK_STATUS["sequence"] = sequence
        try:
            command_sequence = max(0, int(raw.get("commandSequence") or raw.get("command_sequence") or 0))
        except (TypeError, ValueError):
            command_sequence = 0
        if command_sequence:
            latest_command = int(_SCREEN_LOCK_COMMAND.get("sequence") or 0)
            if command_sequence <= latest_command:
                _SCREEN_LOCK_COMMAND["acknowledgedSequence"] = max(
                    int(_SCREEN_LOCK_COMMAND.get("acknowledgedSequence") or 0),
                    command_sequence,
                )

    return {"ok": True, "stale": False, "screenLock": _screen_lock_status_payload(), "command": _screen_lock_command_payload()}


def _hardware_telemetry_payload() -> dict:
    """Return read-only onboard sensor and screen telemetry for Home Assistant.

    This endpoint intentionally avoids the full thermostat status path and any
    Home Assistant proxy lookups. It reads the motion input without reapplying
    configuration and uses the existing HDC2080 cache, so frequent polls cannot
    create climate-command echoes or hammer the I2C bus. The screen lock entry
    is only a mirror reported by the native UI; this endpoint cannot change it.
    """
    temperature = _read_local_temperature_sensor(force=False)
    motion = _motion_status_payload(apply_config=False)
    return {
        "ok": True,
        "readAt": int(time.time()),
        "motion": motion,
        "screenLock": _screen_lock_status_payload(),
        "screenLockCommand": _screen_lock_command_payload(),
        "temperature": temperature,
        # Keep the established hardware-status key as an alias for clients that
        # already understand the local sensor payload.
        "localTempSensor": temperature,
    }


def _hardware_status_payload(force_i2c: bool = False) -> dict:
    if _expire_manual_hardware_if_needed():
        try:
            thermostat = _read_thermostat_record()["thermostat"]
            _apply_thermostat_outputs_to_hardware(_thermostat_outputs(thermostat), thermostat)
        except Exception as exc:
            print(f"Manual hardware expiry reapply failed: {exc}", flush=True)
    with _HARDWARE_LOCK:
        relay_backend = _relay_backend()
        rgb_backend = _rgb_backend()
        relays = {
            name: {
                **meta,
                "on": bool(_HARDWARE_LAST_RELAYS.get(name)),
                "activeLow": HARDWARE_RELAY_ACTIVE_LOW,
            }
            for name, meta in HARDWARE_RELAY_PINS.items()
        }
        rgb = {
            **HARDWARE_RGB_PIN,
            "on": bool(_HARDWARE_RGB.get("on")),
            "color": _normalize_hex_color(_HARDWARE_RGB.get("color")),
            "backend": getattr(rgb_backend, "name", "simulated"),
            "available": bool(getattr(rgb_backend, "available", False)),
            "error": str(getattr(rgb_backend, "error", "") or ""),
        }
        gpio = {
            "backend": getattr(relay_backend, "name", "simulated"),
            "available": bool(getattr(relay_backend, "available", False)),
            "error": str(getattr(relay_backend, "error", "") or ""),
            "source": _HARDWARE_LAST_RELAY_SOURCE,
            "activeLow": HARDWARE_RELAY_ACTIVE_LOW,
        }
        expires_at = float(_HARDWARE_MANUAL.get("expiresAt") or 0.0)
        manual = {
            "active": bool(_HARDWARE_MANUAL.get("active")),
            "relays": dict(_HARDWARE_MANUAL.get("relays") or {}),
            "activatedAt": float(_HARDWARE_MANUAL.get("activatedAt") or 0.0),
            "expiresAt": expires_at,
            "remainingSeconds": max(0, int(round(expires_at - time.time()))) if expires_at else 0,
        }

    return {
        "ok": True,
        "gpio": gpio,
        "manual": manual,
        "relays": relays,
        "rgb": rgb,
        "i2c": _scan_i2c_devices(force=force_i2c),
        "localTempSensor": _read_local_temperature_sensor(force=force_i2c),
        "pinout": {
            "relays": HARDWARE_RELAY_PINS,
            "rgb": HARDWARE_RGB_PIN,
            "i2c": HARDWARE_I2C_PINS,
            "power": HARDWARE_POWER_PINS,
        },
    }


def _read_env_file(path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return values

    for raw_line in lines:
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        if key:
            values[key] = value
    return values


def _git_ssh_command() -> str:
    env_file = Path(os.environ.get("SMART_THERMOSTAT_UPDATE_ENV", "/etc/smart-thermostat/update-agent.env"))
    values = _read_env_file(env_file)
    key_path = (
        os.environ.get("CLIMATE_CONTROLLER_DEPLOY_KEY_PATH")
        or values.get("CLIMATE_CONTROLLER_DEPLOY_KEY_PATH")
        or str(Path.home() / ".ssh" / "climate_controller_deploy_key")
    )
    return (
        f"ssh -i {key_path} -o IdentitiesOnly=yes "
        "-o StrictHostKeyChecking=accept-new -o HostName=ssh.github.com -p 443"
    )


def _update_branch_name() -> str:
    env_file = Path(os.environ.get("SMART_THERMOSTAT_UPDATE_ENV", "/etc/smart-thermostat/update-agent.env"))
    values = _read_env_file(env_file)
    branch = os.environ.get("CLIMATE_CONTROLLER_BRANCH") or values.get("CLIMATE_CONTROLLER_BRANCH") or "Development"
    branch = branch.strip() or "Development"
    # This panel intentionally does not expose branch selection. Keep the endpoint
    # locked to the configured/default Development branch.
    return "Development" if branch.lower() != "development" else branch


def _run_git_command(args: list[str]) -> subprocess.CompletedProcess[str]:
    env = os.environ.copy()
    env["GIT_SSH_COMMAND"] = _git_ssh_command()
    return subprocess.run(
        args,
        cwd=str(ROOT),
        env=env,
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        timeout=90,
        check=False,
    )


def _schedule_service_restart() -> None:
    service_name = os.environ.get("SMART_THERMOSTAT_SERVICE", "smart-thermostat-web.service")

    def _restart() -> None:
        time.sleep(1.5)
        subprocess.run(["sudo", "systemctl", "restart", service_name], check=False)

    threading.Thread(target=_restart, daemon=True).start()


def _schedule_server_reboot() -> None:
    def _run_reboot_command(command: list[str]) -> bool:
        try:
            result = subprocess.run(
                command,
                text=True,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                timeout=8,
                check=False,
            )
        except Exception as exc:
            print(f"Reboot command failed to start: {' '.join(command)}: {exc}", flush=True)
            return False
        if result.returncode == 0:
            return True
        message = (result.stderr or result.stdout or f"exit {result.returncode}").strip()
        print(f"Reboot command failed: {' '.join(command)}: {message}", flush=True)
        return False

    def _reboot() -> None:
        time.sleep(1.5)
        systemctl_candidates = []
        for candidate in (shutil.which("systemctl"), "/usr/bin/systemctl", "/bin/systemctl"):
            if candidate and candidate not in systemctl_candidates:
                systemctl_candidates.append(candidate)
        commands = [["sudo", "-n", "/usr/local/sbin/smart-thermostat-reboot"]]
        commands.extend(["sudo", "-n", candidate, "reboot"] for candidate in systemctl_candidates)
        commands.extend([
            ["sudo", "-n", "/usr/sbin/reboot"],
            ["sudo", "-n", "/sbin/reboot"],
            ["sudo", "-n", "reboot"],
        ])
        seen: set[tuple[str, ...]] = set()
        for command in commands:
            key = tuple(command)
            if key in seen:
                continue
            seen.add(key)
            if _run_reboot_command(command):
                return
        print(
            "Unable to reboot without a sudo password. Run scripts/install-pi.sh once to install the smart-thermostat sudoers rule.",
            flush=True,
        )

    threading.Thread(target=_reboot, daemon=True).start()


def _reboot_payload() -> dict:
    _schedule_server_reboot()
    return {"ok": True, "message": "Restart command sent. The server will reboot now."}



def _read_json_record(path: Path) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError):
        return {}
    return data if isinstance(data, dict) else {}


def _write_json_record(path: Path, record: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(f".{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    temp.write_text(json.dumps(record, indent=2, sort_keys=True), encoding="utf-8")
    os.replace(temp, path)


def _version_key(value: object) -> tuple[int, ...]:
    numbers = [int(item) for item in re.findall(r"\d+", str(value or ""))]
    return tuple(numbers) if numbers else (0,)


def _update_available(installed: object, latest: object) -> bool:
    installed_text = str(installed or "").strip()
    latest_text = str(latest or "").strip()
    return bool(latest_text and latest_text != installed_text and _version_key(latest_text) > _version_key(installed_text))


def _normalized_update_branch() -> str:
    branch = UPDATE_BRANCH
    if re.fullmatch(r"[A-Za-z0-9._/-]+", branch):
        return branch
    return "Development"


def _read_update_check_record() -> dict:
    return _read_json_record(UPDATE_CHECK_FILE)


def _refresh_remote_update_info(force: bool = False) -> dict:
    """Refresh the remote VERSION while avoiding routine writes to the Git checkout.

    A normal ``git fetch`` updates FETCH_HEAD, refs and sometimes object metadata
    even when the branch did not change. On an SD-card appliance that is needless
    wear. First use ``git ls-remote`` (network/read-only) and compare it with the
    existing tracking ref. Only fetch when the remote branch actually changed.
    The small update-check JSON itself lives in RAM.
    """
    installed = _read_version_value()
    cached = _read_update_check_record()
    now = time.time()
    checked_at = float(cached.get("checkedAtEpoch") or 0)
    if not force and checked_at and (now - checked_at) < UPDATE_CHECK_TTL_SECONDS:
        return cached

    with _UPDATE_CHECK_LOCK:
        cached = _read_update_check_record()
        checked_at = float(cached.get("checkedAtEpoch") or 0)
        now = time.time()
        if not force and checked_at and (now - checked_at) < UPDATE_CHECK_TTL_SECONDS:
            return cached

        branch = _normalized_update_branch()
        latest = str(cached.get("latestVersion") or installed).strip() or installed
        error_message = ""
        remote_commit = ""
        tracking_ref = f"refs/remotes/origin/{branch}"
        remote_ref = f"refs/heads/{branch}"
        git_env = dict(os.environ)
        git_env["GIT_TERMINAL_PROMPT"] = "0"

        if not (ROOT / ".git").exists():
            error_message = "This thermostat folder is not connected to Git."
        else:
            try:
                remote = subprocess.run(
                    ["git", "ls-remote", "--heads", "origin", remote_ref],
                    cwd=str(ROOT),
                    capture_output=True,
                    text=True,
                    timeout=8,
                    env=git_env,
                )
                if remote.returncode == 0 and remote.stdout.strip():
                    remote_commit = remote.stdout.strip().split()[0]
                else:
                    error_message = (remote.stderr or remote.stdout or "Could not inspect the remote update branch").strip()
            except Exception as exc:
                error_message = f"Could not inspect the remote update branch: {exc}"

            local_commit = ""
            if remote_commit:
                try:
                    local = subprocess.run(
                        ["git", "rev-parse", "--verify", tracking_ref],
                        cwd=str(ROOT),
                        capture_output=True,
                        text=True,
                        timeout=3,
                        env=git_env,
                    )
                    if local.returncode == 0:
                        local_commit = local.stdout.strip().splitlines()[0].strip()
                except Exception:
                    local_commit = ""

                if local_commit != remote_commit:
                    # A write is justified only when new code really exists.
                    # --no-write-fetch-head avoids an extra FETCH_HEAD write; the
                    # tracking ref/object update is needed so VERSION can be read
                    # and is the same data the eventual updater will consume.
                    try:
                        fetched = subprocess.run(
                            [
                                "git",
                                "fetch",
                                "--quiet",
                                "--no-write-fetch-head",
                                "origin",
                                f"+{branch}:{tracking_ref}",
                            ],
                            cwd=str(ROOT),
                            capture_output=True,
                            text=True,
                            timeout=8,
                            env=git_env,
                        )
                        if fetched.returncode != 0:
                            error_message = (fetched.stderr or fetched.stdout or "Git fetch failed").strip()
                    except Exception as exc:
                        error_message = f"Git fetch failed: {exc}"

                try:
                    shown = subprocess.run(
                        ["git", "show", f"{tracking_ref}:VERSION"],
                        cwd=str(ROOT),
                        capture_output=True,
                        text=True,
                        timeout=3,
                        env=git_env,
                    )
                    if shown.returncode == 0 and shown.stdout.strip():
                        latest = shown.stdout.strip().splitlines()[0].strip()
                    elif not error_message:
                        error_message = (shown.stderr or shown.stdout or "Could not read the remote VERSION file").strip()
                except Exception as exc:
                    if not error_message:
                        error_message = f"Could not read the remote VERSION file: {exc}"

        record = {
            "ok": True,
            "branch": branch,
            "installedVersion": installed,
            "latestVersion": latest,
            "updateAvailable": _update_available(installed, latest),
            "remoteCommit": remote_commit or None,
            "checkedAt": int(now * 1000),
            "checkedAtEpoch": now,
            "checkError": error_message or None,
        }
        try:
            _write_json_record(UPDATE_CHECK_FILE, record)
        except OSError:
            pass
        return record


def _update_unit_state(unit_name: str) -> dict:
    unit = str(unit_name or "").strip()
    if not unit:
        return {"activeState": "unknown", "subState": "unknown", "result": "unknown"}
    systemctl = shutil.which("systemctl") or "/usr/bin/systemctl"
    try:
        result = subprocess.run(
            [
                systemctl,
                "show",
                unit,
                "--property=ActiveState",
                "--property=SubState",
                "--property=Result",
                "--value",
            ],
            capture_output=True,
            text=True,
            timeout=2,
        )
    except Exception:
        return {"activeState": "unknown", "subState": "unknown", "result": "unknown"}
    values = [line.strip() for line in (result.stdout or "").splitlines()]
    while len(values) < 3:
        values.append("")
    return {
        "activeState": values[0] or "unknown",
        "subState": values[1] or "unknown",
        "result": values[2] or "unknown",
    }


def _read_update_log(log_path: object) -> str:
    path = Path(str(log_path or UPDATE_RUNTIME_DIR / "fetch-update.log"))
    try:
        data = path.read_bytes()
    except OSError:
        return ""
    return data[-262144:].decode("utf-8", errors="replace")


def _current_update_job_status() -> dict:
    installed = _read_version_value()
    record = _read_json_record(UPDATE_STATUS_FILE)
    if not record:
        return {
            "inProgress": False,
            "phase": "idle",
            "message": "No update is currently running.",
            "installedVersion": installed,
            "unit": None,
            "log": str(UPDATE_RUNTIME_DIR / "fetch-update.log"),
        }

    record["installedVersion"] = installed
    if not bool(record.get("inProgress")):
        return record

    unit_state = _update_unit_state(str(record.get("unit") or ""))
    record["unitState"] = unit_state
    active_state = unit_state.get("activeState")
    started_at = float(record.get("startedAtEpoch") or 0)
    age = max(0.0, time.time() - started_at) if started_at else 0.0
    log_text = _read_update_log(record.get("log"))

    if "===== Smart Thermostat self-update finished:" in log_text:
        record.update(
            {
                "inProgress": False,
                "phase": "complete",
                "message": "The thermostat update completed successfully.",
                "error": None,
                "finishedAt": int(time.time() * 1000),
                "installedVersion": installed,
            }
        )
    elif active_state in {"active", "activating", "reloading"} or age < 15:
        record["phase"] = "installing"
        record["message"] = "The thermostat is fetching and installing the update."
    else:
        record.update(
            {
                "inProgress": False,
                "phase": "failed",
                "message": "The thermostat update did not finish successfully.",
                "error": f"Update unit state: {active_state or 'unknown'}; result: {unit_state.get('result') or 'unknown'}",
                "finishedAt": int(time.time() * 1000),
                "installedVersion": installed,
            }
        )

    try:
        _write_json_record(UPDATE_STATUS_FILE, record)
    except OSError:
        pass
    return record


def _cached_update_info(installed: str | None = None) -> dict:
    """Return update metadata without performing network or Git operations."""
    installed = str(installed or _read_version_value()).strip()
    cached = _read_update_check_record()
    if cached:
        result = dict(cached)
        result.setdefault("ok", True)
        result.setdefault("branch", _normalized_update_branch())
        result.setdefault("installedVersion", installed)
        result.setdefault("latestVersion", installed)
        result.setdefault("updateAvailable", _update_available(installed, result.get("latestVersion")))
        return result
    return {
        "ok": True,
        "branch": _normalized_update_branch(),
        "installedVersion": installed,
        "latestVersion": installed,
        "updateAvailable": False,
        "checkedAt": None,
        "checkedAtEpoch": 0,
        "checkError": None,
    }


def _update_status_payload(refresh_remote: bool = False) -> dict:
    job = _current_update_job_status()
    installed = _read_version_value()
    if bool(job.get("inProgress")):
        # Never run a second Git operation alongside the transient installer.
        # During installation, report the last completed version check instead.
        check = _cached_update_info(installed)
    elif refresh_remote:
        check = _refresh_remote_update_info(force=True)
    else:
        # Home Assistant first loads this local snapshot so the Software entity
        # is immediately available. Its next update-coordinator pass performs
        # the slower GitHub refresh without holding initial entity setup open.
        check = _cached_update_info(installed)

    latest = str(check.get("latestVersion") or job.get("targetVersion") or installed).strip() or installed
    return {
        "ok": True,
        "title": "Smart Thermostat Software",
        "installedVersion": installed,
        "latestVersion": latest,
        "updateAvailable": _update_available(installed, latest),
        "inProgress": bool(job.get("inProgress")),
        "phase": job.get("phase") or "idle",
        "message": job.get("message") or "",
        "error": job.get("error"),
        "unit": job.get("unit"),
        "unitState": job.get("unitState"),
        "log": job.get("log") or str(UPDATE_RUNTIME_DIR / "fetch-update.log"),
        "startedAt": job.get("startedAt"),
        "finishedAt": job.get("finishedAt"),
        "branch": check.get("branch") or _normalized_update_branch(),
        "checkedAt": check.get("checkedAt"),
        "checkError": check.get("checkError"),
    }


def _fetch_update_payload() -> dict:
    """Start the existing safe updater once and expose its state to Home Assistant."""
    with _UPDATE_LAUNCH_LOCK:
        current = _current_update_job_status()
        if bool(current.get("inProgress")):
            return {
                "ok": True,
                "started": False,
                "alreadyRunning": True,
                "inProgress": True,
                "unit": current.get("unit"),
                "log": current.get("log"),
                "message": "A thermostat update is already in progress.",
            }

        result = _start_update_payload_unlocked()
        now = time.time()
        if result.get("ok"):
            check = _read_update_check_record()
            record = {
                "ok": True,
                "inProgress": True,
                "phase": "queued",
                "message": result.get("message") or "Thermostat update started.",
                "error": None,
                "unit": result.get("unit"),
                "log": result.get("log"),
                "targetVersion": check.get("latestVersion"),
                "startedAt": int(now * 1000),
                "startedAtEpoch": now,
                "finishedAt": None,
            }
        else:
            record = {
                "ok": False,
                "inProgress": False,
                "phase": "failed",
                "message": "The thermostat update could not be started.",
                "error": result.get("error") or "Unknown update startup error",
                "unit": result.get("unit"),
                "log": result.get("log") or str(UPDATE_RUNTIME_DIR / "fetch-update.log"),
                "startedAt": int(now * 1000),
                "startedAtEpoch": now,
                "finishedAt": int(now * 1000),
            }
        try:
            _write_json_record(UPDATE_STATUS_FILE, record)
        except OSError:
            pass
        return {**result, "inProgress": bool(record.get("inProgress")), "phase": record.get("phase")}


def _start_update_payload_unlocked() -> dict:
    """Start the full self-update/deploy command from the panel Info dialog.

    Important: do NOT run the update as a child of the backend service. When the
    command restarts smart-thermostat-backend.service, systemd kills every child
    in that service cgroup. That is what can leave the panel at a black console
    with a blinking cursor. We launch a separate transient systemd unit instead.
    """
    if not (ROOT / ".git").exists():
        return {"ok": False, "error": "This thermostat folder is not connected to Git."}

    # Keep transient self-update scripts/logs out of the Git checkout and out
    # of the backend service RuntimeDirectory. The update restarts this service,
    # so the script must live somewhere that survives that restart.
    runtime = UPDATE_RUNTIME_DIR
    runtime.mkdir(parents=True, exist_ok=True)
    log_path = runtime / "fetch-update.log"
    script_path = runtime / "self-update.sh"
    try:
        log_path.write_text("", encoding="utf-8")
    except OSError:
        pass

    # Use exactly the same update implementation as the terminal path. Copy
    # the running version outside the checkout so git reset cannot replace it
    # halfway through deployment.
    try:
        updater = (ROOT / "scripts" / "safe-native-update.sh").read_text(encoding="utf-8")
    except OSError as exc:
        return {"ok": False, "error": f"Could not read updater: {exc}"}
    script = ("#!/usr/bin/env bash\n"
              f"exec >>{shlex.quote(str(log_path))} 2>&1\n"
              f"export SMART_THERMOSTAT_UPDATE_APP_DIR={shlex.quote(str(ROOT))}\n"
              + updater)
    try:
        script_path.write_text(script, encoding="utf-8")
        script_path.chmod(0o755)
    except Exception as exc:
        return {"ok": False, "error": f"Could not write update script: {exc}"}

    unit_name = f"smart-thermostat-self-update-{int(time.time())}"
    cmd = [
        "sudo",
        "systemd-run",
        "--unit", unit_name,
        "--collect",
        "--no-block",
        "--property", "Type=oneshot",
        "--property", f"WorkingDirectory={str(ROOT)}",
        "/bin/bash",
        str(script_path),
    ]

    try:
        started = subprocess.run(cmd, cwd=str(ROOT), capture_output=True, text=True, timeout=3)
    except Exception as exc:
        return {"ok": False, "error": f"Could not start update unit: {exc}"}

    if started.returncode != 0:
        detail = (started.stderr or started.stdout or "").strip()
        return {
            "ok": False,
            "error": detail or "systemd-run could not start the update unit. Run sudo ./scripts/install-native.sh once to update sudoers.",
        }

    return {
        "ok": True,
        "started": True,
        "unit": unit_name,
        "log": str(log_path),
        "message": "Fetch update started safely. The panel will restart after the transient update service finishes.",
    }


def _safe_identifier_slug(value: object) -> str:
    """Return a lowercase id-safe slug that is stable for HA unique ids."""
    return "".join(ch.lower() if ch.isalnum() else "-" for ch in str(value or "")).strip("-")


def _raspberry_pi_serial() -> str:
    """Read the physical Raspberry Pi board serial when the OS exposes it."""
    candidates = (
        Path("/sys/firmware/devicetree/base/serial-number"),
        Path("/proc/device-tree/serial-number"),
    )
    for candidate in candidates:
        try:
            value = candidate.read_bytes().decode("utf-8", errors="ignore").replace("\x00", "").strip()
        except OSError:
            value = ""
        if value:
            slug = _safe_identifier_slug(value)
            if slug:
                return slug

    try:
        for line in Path("/proc/cpuinfo").read_text(encoding="utf-8", errors="ignore").splitlines():
            if line.lower().startswith("serial") and ":" in line:
                slug = _safe_identifier_slug(line.split(":", 1)[1].strip())
                if slug:
                    return slug
    except OSError:
        pass
    return ""


def _primary_mac_address() -> str:
    """Return a stable non-loopback MAC address, preferring onboard adapters.

    SD-card clones can share /etc/machine-id. The NIC MAC and Pi board serial
    are hardware-specific, so they keep Home Assistant from merging multiple
    wall panels into one discovered device.
    """
    sysfs = Path("/sys/class/net")
    candidates: list[tuple[int, str, str]] = []
    try:
        interfaces = list(sysfs.iterdir())
    except OSError:
        interfaces = []

    for interface in interfaces:
        name = interface.name
        if name == "lo":
            continue
        try:
            raw_mac = (interface / "address").read_text(encoding="utf-8").strip().lower()
        except OSError:
            continue
        compact = "".join(ch for ch in raw_mac if ch in "0123456789abcdef")
        if len(compact) != 12 or compact in {"000000000000", "ffffffffffff"}:
            continue
        # Prefer predictable physical adapters, but keep all usable adapters as
        # fallbacks so Wi-Fi-only panels still get unique discovery ids.
        priority = 50
        if name.startswith("eth"):
            priority = 0
        elif name.startswith("en"):
            priority = 5
        elif name.startswith("wlan"):
            priority = 10
        elif name.startswith("wl"):
            priority = 15
        candidates.append((priority, name, compact))

    if candidates:
        candidates.sort()
        return candidates[0][2]
    return ""


def _stable_panel_serial() -> str:
    """Return a stable Home Assistant unique id for this wall panel."""
    configured = os.environ.get("SMART_THERMOSTAT_SERIAL", "").strip()
    if configured:
        return configured

    board_serial = _raspberry_pi_serial()
    if board_serial:
        return f"iha-smart-thermostat-pi-{board_serial}"

    mac_address = _primary_mac_address()
    if mac_address:
        return f"iha-smart-thermostat-mac-{mac_address}"

    for machine_id_path in (Path("/etc/machine-id"), Path("/var/lib/dbus/machine-id")):
        try:
            machine_id = machine_id_path.read_text(encoding="utf-8").strip()
        except OSError:
            machine_id = ""
        if machine_id:
            return f"iha-smart-thermostat-machine-{machine_id[:12]}"

    hostname = _local_host_name().strip() or socket.gethostname().strip()
    safe_hostname = _safe_identifier_slug(hostname)
    if safe_hostname:
        return f"iha-smart-thermostat-host-{safe_hostname}"

    return "iha-smart-thermostat-local"


def _discovery_payload() -> dict:
    status = _thermostat_status_payload()
    thermostat_name = str(status.get("name") or "IHA Thermostat").strip() or "IHA Thermostat"
    serial = _stable_panel_serial()
    return {
        "ok": True,
        "name": thermostat_name,
        "thermostatName": thermostat_name,
        "friendly_name": thermostat_name,
        "serial": serial,
        "unique_id": serial,
        "id": serial,
        "hardware_id": serial,
        "mac_address": _primary_mac_address(),
        "manufacturer": "IHA",
        "model": "Smart Thermostat Wall Panel",
        "sw_version": _read_version_value(),
        "swVersion": _read_version_value(),
        "host": _local_host_name(),
        "hostname": _local_host_name(),
        "ip": _local_ip_address(),
        "port": 8080,
        "api_path": "/api",
        "mdns_service": "_iha-thermostat._tcp.local.",
        "endpoints": {
            "status": "/api/thermostat/status",
            "control": "/api/thermostat/control",
            "runSchedule": "/api/thermostat/run-schedule",
            "hardwareTelemetry": "/api/hardware/telemetry",
            "motionControl": "/api/hardware/motion",
            "discovery": "/api/discovery",
            "houseSyncProfile": "/api/house-sync/profile",
        },
        "thermostat": status["thermostat"],
        "climate": status["thermostat"],
    }


def _safe_join_public(path: str) -> Path | None:
    if path == "/":
        path = "/index.html"
    candidate = (PUBLIC / path.lstrip("/")).resolve()
    try:
        candidate.relative_to(PUBLIC.resolve())
    except ValueError:
        return None
    return candidate


def _normalize_ha_url(value: str) -> str:
    value = (value or "").strip().rstrip("/")
    parsed = urlparse(value)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        raise ValueError("Home Assistant URL must include http:// or https:// and a host")
    return value


def _fetch_ha_covers(ha_url: str, token: str) -> list[dict]:
    ha_url = _normalize_ha_url(ha_url)
    token = (token or "").strip()
    if not token:
        raise ValueError("Missing Home Assistant token")

    req = request.Request(
        f"{ha_url}/api/states",
        headers={
            "Authorization": f"Bearer {token}",
            "Accept": "application/json",
            "User-Agent": "SmartThermostatPanel/0.1",
            "Connection": "close",
        },
        method="GET",
    )
    acquired = _HA_REQUEST_SEMAPHORE.acquire(timeout=HA_REQUEST_TIMEOUT_SECONDS)
    if not acquired:
        raise RuntimeError("Home Assistant requests are backed up; try again in a moment")
    try:
        with request.urlopen(req, timeout=HA_REQUEST_TIMEOUT_SECONDS) as resp:
            raw = resp.read()
    except error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")[:500]
        raise RuntimeError(f"Home Assistant returned HTTP {exc.code}: {body}") from exc
    except error.URLError as exc:
        raise RuntimeError(f"Could not reach Home Assistant: {exc.reason}") from exc
    finally:
        _HA_REQUEST_SEMAPHORE.release()

    states = json.loads(raw.decode("utf-8"))
    covers = []
    for item in states:
        entity_id = str(item.get("entity_id", ""))
        if not entity_id.startswith("cover."):
            continue
        attrs = item.get("attributes") or {}
        covers.append({
            "entityId": entity_id,
            "name": attrs.get("friendly_name") or entity_id,
            "state": item.get("state") or "unknown",
            "currentPosition": attrs.get("current_position"),
            "currentTiltPosition": attrs.get("current_tilt_position"),
            "supportedFeatures": attrs.get("supported_features"),
        })
    covers.sort(key=lambda item: item["name"].lower())
    return covers


def _fetch_ha_cover_states_for_entities(ha_url: str, token: str, entity_ids: list[str]) -> list[dict]:
    """Fetch current state for selected cover entities with ordered batching."""
    wanted = _ordered_unique_entity_ids(entity_ids, {"cover"})
    items = _fetch_ha_state_items_for_entities(ha_url, token, wanted, {"cover"}, all_states_threshold=2)
    covers = []
    for item in items:
        attrs = item.get("attributes") or {}
        entity_id = str(item.get("entity_id", ""))
        covers.append({
            "entityId": entity_id,
            "name": attrs.get("friendly_name") or entity_id,
            "state": item.get("state") or "unknown",
            "currentPosition": attrs.get("current_position"),
            "currentTiltPosition": attrs.get("current_tilt_position"),
            "supportedFeatures": attrs.get("supported_features"),
        })
    by_id = {item["entityId"]: item for item in covers}
    return [by_id[entity_id] for entity_id in wanted if entity_id in by_id]


def _ha_json_request(ha_url: str, token: str, method: str, path: str, payload: dict | None = None, *, timeout: float | None = None, authoritative_hvac: bool = False) -> object:
    # The only bypass is a trusted internal thermostat-output reconciliation
    # call. HTTP request bodies cannot select this keyword. Never block reads,
    # HVAC output ON/OFF (including thermal/safety shutdown), or setup/catalogs.
    needs_permission = not authoritative_hvac and _ha_request_requires_action_permission(method, path)
    if needs_permission:
        _require_ha_actions_available()
    # Diagnostic trace for the nursery AC switch.  Every Home Assistant service
    # call in this backend passes through this helper, so logging here tells us
    # the exact code path that issued a turn_on/turn_off/toggle command.
    try:
        traced_entity = str((payload or {}).get("entity_id") or "").strip() if isinstance(payload, dict) else ""
        if traced_entity == "switch.nursery_ac_power" and str(method or "").upper() == "POST":
            stack = traceback.extract_stack(limit=12)[:-1]
            callers = " <- ".join(
                f"{frame.name}@{Path(frame.filename).name}:{frame.lineno}"
                for frame in reversed(stack[-8:])
            )
            print(
                f"HA COMMAND TRACE entity={traced_entity} method={method} path={path} callers={callers}",
                flush=True,
            )
    except Exception as exc:
        print(f"HA COMMAND TRACE logging error: {exc}", flush=True)

    ha_url = _normalize_ha_url(ha_url)
    token = (token or "").strip()
    if not token:
        raise ValueError("Missing Home Assistant token")

    data = None
    headers = {
        "Authorization": f"Bearer {token}",
        "Accept": "application/json",
        "User-Agent": "SmartThermostatPanel/0.1",
        "Connection": "close",
    }
    if payload is not None:
        data = json.dumps(payload).encode("utf-8")
        headers["Content-Type"] = "application/json"

    req = request.Request(f"{ha_url}{path}", data=data, headers=headers, method=method)
    request_timeout = max(0.5, float(timeout if timeout is not None else HA_REQUEST_TIMEOUT_SECONDS))
    queue_timeout = max(0.5, min(request_timeout, HA_REQUEST_TIMEOUT_SECONDS))
    acquired = _HA_REQUEST_SEMAPHORE.acquire(timeout=queue_timeout)
    if not acquired:
        raise RuntimeError("Home Assistant requests are backed up; try again in a moment")
    try:
        # A queued action may have waited for an HA connection while the
        # portal was opened. Reject at the final network-dispatch boundary too.
        if needs_permission:
            _require_ha_actions_available()
        with request.urlopen(req, timeout=request_timeout) as resp:
            raw = resp.read()
    except error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")[:500]
        raise RuntimeError(f"Home Assistant returned HTTP {exc.code}: {body}") from exc
    except error.URLError as exc:
        raise RuntimeError(f"Could not reach Home Assistant: {exc.reason}") from exc
    finally:
        _HA_REQUEST_SEMAPHORE.release()

    if not raw:
        return {}
    try:
        return json.loads(raw.decode("utf-8"))
    except json.JSONDecodeError:
        return {"raw": raw.decode("utf-8", errors="replace")}




def _normalized_network_ip(value: object) -> str:
    """Normalize IPv4, IPv6, and IPv4-mapped IPv6 addresses for comparison."""
    ip = str(value or "").strip().lower()
    if ip.startswith("::ffff:"):
        ip = ip[7:]
    if "%" in ip:
        ip = ip.split("%", 1)[0]
    return ip


def _configured_home_assistant_server_ips() -> set[str]:
    """Resolve the configured Home Assistant URL to trusted source addresses.

    The thermostat already stores the Home Assistant server URL. Allowing only
    that host to invoke the assistant endpoint lets Home Assistant automations
    trigger JARVIS while the temporary backup/config portal remains closed.
    """
    record = _read_panel_config_record()
    config = record.get("config") if isinstance(record, dict) else {}
    integrations = config.get("integrations") if isinstance(config, dict) else {}
    ha = integrations.get("homeAssistant") if isinstance(integrations, dict) else {}
    ha = ha if isinstance(ha, dict) else {}
    raw_url = str(ha.get("url") or "").strip()
    if not raw_url:
        return set()

    parsed = urlparse(raw_url if "://" in raw_url else f"http://{raw_url}")
    host = str(parsed.hostname or "").strip().lower()
    if not host:
        return set()

    trusted: set[str] = {_normalized_network_ip(host)}
    try:
        for info in socket.getaddrinfo(host, None, type=socket.SOCK_STREAM):
            address = info[4][0] if info and len(info) > 4 and info[4] else ""
            normalized = _normalized_network_ip(address)
            if normalized:
                trusted.add(normalized)
    except OSError:
        # A literal IP or temporarily unavailable local DNS should not prevent
        # the direct host comparison above from working.
        pass
    return {item for item in trusted if item}


def _assistant_client_access_allowed(client_ip: object) -> bool:
    """Allow local calls, the configured HA server, or the temporary portal."""
    ip = _normalized_network_ip(client_ip)
    if ip in {"127.0.0.1", "::1", "localhost"}:
        return True
    if ip and ip in _configured_home_assistant_server_ips():
        return True
    return _config_web_portal_active(touch=False)


def _assistant_bool(value: object, fallback: bool = False) -> bool:
    if value is None:
        return bool(fallback)
    return _boolish(value)


def _assistant_private_voice_config() -> dict:
    """Return merged voice settings, including secrets, for local backend use."""
    record = _read_panel_config_record()
    config = record.get("config") if isinstance(record, dict) else {}
    integrations = config.get("integrations") if isinstance(config, dict) else {}
    ha = integrations.get("homeAssistant") if isinstance(integrations, dict) else {}
    ha = ha if isinstance(ha, dict) else {}
    defaults = DEFAULT_HOME_ASSISTANT_CONFIG.get("voiceAssistant") or {}
    raw = ha.get("voiceAssistant") if isinstance(ha.get("voiceAssistant"), dict) else {}
    return _merge_missing_defaults(defaults, raw)


def _assistant_config_payload() -> dict:
    """Return normalized, token-free voice-assistant settings."""
    record = _read_panel_config_record()
    config = record.get("config") if isinstance(record, dict) else {}
    integrations = config.get("integrations") if isinstance(config, dict) else {}
    ha = integrations.get("homeAssistant") if isinstance(integrations, dict) else {}
    ha = ha if isinstance(ha, dict) else {}
    defaults = DEFAULT_HOME_ASSISTANT_CONFIG.get("voiceAssistant") or {}
    raw = ha.get("voiceAssistant") if isinstance(ha.get("voiceAssistant"), dict) else {}
    voice = _merge_missing_defaults(defaults, raw)

    def clean_entity(value: object, domain: str = "") -> str:
        entity_id = str(value or "").strip()
        if not entity_id:
            return ""
        if domain and not entity_id.startswith(domain + "."):
            return ""
        return entity_id[:255]

    media_player_id = clean_entity(voice.get("mediaPlayerId"), "media_player")
    legacy_media = ha.get("mediaPlayerEntity") if isinstance(ha.get("mediaPlayerEntity"), dict) else {}
    fallback_media_player_id = clean_entity(
        ha.get("selectedMediaPlayerId") or legacy_media.get("entityId") or legacy_media.get("entity_id"),
        "media_player",
    )
    language = str(voice.get("language") or "en-US").strip().replace("_", "-")[:16] or "en-US"
    if language.lower() == "en":
        language = "en-US"
    try:
        response_hold = max(0.0, min(15.0, float(voice.get("responseHoldSeconds", 2.0) or 0.0)))
    except (TypeError, ValueError):
        response_hold = 2.0
    try:
        announcement_volume = int(max(1, min(100, round(float(voice.get("announcementVolumePercent", 45) or 45)))))
    except (TypeError, ValueError):
        announcement_volume = 45
    tts_mode = str(voice.get("ttsMode") or "home_assistant").strip().lower()
    if tts_mode not in {"home_assistant", "openai_direct"}:
        tts_mode = "home_assistant"
    local_tts_voice = str(voice.get("localTtsVoice") or "").strip()[:160]
    ha_cloud_tts_voice = str(voice.get("haCloudTtsVoice") or "JennyNeural").strip()[:160] or "JennyNeural"
    tts_voice = str(voice.get("ttsVoice") or "onyx").strip().lower()
    if tts_voice not in OPENAI_TTS_VOICES:
        tts_voice = "onyx"
    openai_model = str(voice.get("openAiModel") or "gpt-4o-mini-tts").strip()[:80] or "gpt-4o-mini-tts"
    openai_instructions = str(voice.get("openAiInstructions") or JARVIS_TTS_INSTRUCTIONS).strip()[:4096] or JARVIS_TTS_INSTRUCTIONS
    try:
        openai_speed = max(0.25, min(4.0, float(voice.get("openAiSpeed", 1.08) or 1.08)))
    except (TypeError, ValueError):
        openai_speed = 1.08
    return {
        "enabled": _assistant_bool(voice.get("enabled"), True),
        "agentId": clean_entity(voice.get("agentId"), "conversation"),
        "ttsEntityId": clean_entity(voice.get("ttsEntityId"), "tts"),
        "ttsMode": tts_mode,
        "localTtsVoice": local_tts_voice,
        "haCloudTtsVoice": ha_cloud_tts_voice,
        "ttsVoice": tts_voice,
        "openAiApiKeyConfigured": bool(str(voice.get("openAiApiKey") or "").strip()),
        "openAiModel": openai_model,
        "openAiInstructions": openai_instructions,
        "openAiSpeed": openai_speed,
        "mediaPlayerId": media_player_id,
        "effectiveMediaPlayerId": media_player_id or fallback_media_player_id,
        "language": language,
        "speak": _assistant_bool(voice.get("speak"), True),
        "funMode": _assistant_bool(voice.get("funMode"), False),
        "playfulReplies": _assistant_bool(voice.get("playfulReplies"), True),
        "continueConversation": _assistant_bool(voice.get("continueConversation"), True),
        "showResponseText": _assistant_bool(voice.get("showResponseText"), True),
        "responseHoldSeconds": response_hold,
        "announcementVolumePercent": announcement_volume,
        "homeAssistantConfigured": bool(str(ha.get("url") or "").strip() and str(ha.get("token") or "").strip()),
    }


def _assistant_update_config(payload: dict) -> dict:
    if not _config_web_portal_active(touch=True):
        return {"ok": False, "error": "The temporary config portal is closed."}
    payload = payload if isinstance(payload, dict) else {}
    record = _read_panel_config_record()
    config = _deepcopy_json(record.get("config") if isinstance(record, dict) else {})
    if not isinstance(config, dict):
        config = {}
    integrations = config.setdefault("integrations", {})
    if not isinstance(integrations, dict):
        integrations = {}
        config["integrations"] = integrations
    ha = integrations.setdefault("homeAssistant", {})
    if not isinstance(ha, dict):
        ha = {}
        integrations["homeAssistant"] = ha
    current = ha.get("voiceAssistant") if isinstance(ha.get("voiceAssistant"), dict) else {}
    defaults = DEFAULT_HOME_ASSISTANT_CONFIG.get("voiceAssistant") or {}
    voice = _merge_missing_defaults(defaults, current)

    def entity_value(key: str, domain: str) -> str:
        text = str(payload.get(key, voice.get(key, "")) or "").strip()
        if text and not text.startswith(domain + "."):
            raise ValueError(f"{key} must be a {domain}. entity ID or blank")
        return text[:255]

    voice.update({
        "enabled": _assistant_bool(payload.get("enabled"), voice.get("enabled", True)),
        "agentId": entity_value("agentId", "conversation"),
        "ttsEntityId": entity_value("ttsEntityId", "tts"),
        "mediaPlayerId": entity_value("mediaPlayerId", "media_player"),
        "language": str(payload.get("language", voice.get("language", "en-US")) or "en-US").strip().replace("_", "-")[:16] or "en-US",
        "speak": _assistant_bool(payload.get("speak"), voice.get("speak", True)),
        "funMode": _assistant_bool(payload.get("funMode"), voice.get("funMode", False)),
        "playfulReplies": _assistant_bool(payload.get("playfulReplies"), voice.get("playfulReplies", True)),
        "continueConversation": _assistant_bool(payload.get("continueConversation"), voice.get("continueConversation", True)),
        "showResponseText": _assistant_bool(payload.get("showResponseText"), voice.get("showResponseText", True)),
    })
    if str(voice.get("language") or "").lower() == "en":
        voice["language"] = "en-US"
    tts_mode = str(payload.get("ttsMode", voice.get("ttsMode", "home_assistant")) or "home_assistant").strip().lower()
    if tts_mode not in {"home_assistant", "openai_direct"}:
        raise ValueError("ttsMode must be home_assistant or openai_direct")
    voice["ttsMode"] = tts_mode
    local_tts_voice = str(
        payload.get("localTtsVoice", voice.get("localTtsVoice", ""))
        or ""
    ).strip()
    if len(local_tts_voice) > 160 or any(ch in local_tts_voice for ch in "\r\n\t"):
        raise ValueError("localTtsVoice must be a single Piper model name")
    voice["localTtsVoice"] = local_tts_voice[:160]
    ha_cloud_tts_voice = str(
        payload.get("haCloudTtsVoice", voice.get("haCloudTtsVoice", "JennyNeural"))
        or "JennyNeural"
    ).strip()
    if len(ha_cloud_tts_voice) > 160 or any(ch in ha_cloud_tts_voice for ch in "\r\n\t"):
        raise ValueError("haCloudTtsVoice must be a single Home Assistant Cloud voice name")
    voice["haCloudTtsVoice"] = ha_cloud_tts_voice[:160] or "JennyNeural"
    tts_voice = str(payload.get("ttsVoice", voice.get("ttsVoice", "onyx")) or "onyx").strip().lower()
    if tts_voice not in OPENAI_TTS_VOICES:
        raise ValueError("ttsVoice is not a supported OpenAI voice")
    voice["ttsVoice"] = tts_voice
    voice["openAiModel"] = str(payload.get("openAiModel", voice.get("openAiModel", "gpt-4o-mini-tts")) or "gpt-4o-mini-tts").strip()[:80] or "gpt-4o-mini-tts"
    voice["openAiInstructions"] = str(payload.get("openAiInstructions", voice.get("openAiInstructions", JARVIS_TTS_INSTRUCTIONS)) or JARVIS_TTS_INSTRUCTIONS).strip()[:4096] or JARVIS_TTS_INSTRUCTIONS
    incoming_api_key = str(payload.get("openAiApiKey") or "").strip()
    if incoming_api_key:
        if len(incoming_api_key) < 20 or any(ch.isspace() for ch in incoming_api_key):
            raise ValueError("OpenAI API key does not look valid")
        voice["openAiApiKey"] = incoming_api_key[:512]
    if _assistant_bool(payload.get("clearOpenAiApiKey"), False):
        voice["openAiApiKey"] = ""
    try:
        voice["openAiSpeed"] = max(0.25, min(4.0, float(payload.get("openAiSpeed", voice.get("openAiSpeed", 1.08)) or 1.08)))
    except (TypeError, ValueError):
        voice["openAiSpeed"] = 1.08
    try:
        voice["responseHoldSeconds"] = max(0.0, min(15.0, float(payload.get("responseHoldSeconds", voice.get("responseHoldSeconds", 2.0)) or 0.0)))
    except (TypeError, ValueError):
        voice["responseHoldSeconds"] = 2.0
    try:
        voice["announcementVolumePercent"] = int(max(1, min(100, round(float(payload.get("announcementVolumePercent", voice.get("announcementVolumePercent", 45)) or 45)))))
    except (TypeError, ValueError):
        voice["announcementVolumePercent"] = 45
    ha["voiceAssistant"] = voice
    saved = _write_panel_config_record(config)
    return {
        "ok": True,
        "message": "JARVIS voice settings saved.",
        "version": saved.get("version"),
        "updatedAt": saved.get("updatedAt"),
        "assistant": _assistant_config_payload(),
    }


def _assistant_public_state_locked() -> dict:
    state = _deepcopy_json(_ASSISTANT_STATE)
    state.pop("clearAtMonotonic", None)
    return state


def _assistant_status_payload(include_config: bool = False) -> dict:
    now = time.monotonic()
    with _ASSISTANT_LOCK:
        clear_at = float(_ASSISTANT_STATE.get("clearAtMonotonic") or 0.0)
        if clear_at > 0 and now >= clear_at and str(_ASSISTANT_STATE.get("stage") or "") in {"speaking", "complete", "error"}:
            _ASSISTANT_STATE.update({
                "active": False,
                "stage": "idle",
                "statusText": "Standing by.",
                "error": "",
                "clearAtMonotonic": 0.0,
                "updatedAt": int(time.time() * 1000),
                "speechPlayed": False,
                "speechDelegated": False,
            })
        payload = {"ok": True, "assistant": _assistant_public_state_locked()}
    if include_config:
        payload["config"] = _assistant_config_payload()
    return payload


def _assistant_set_state(stage: str, **changes) -> dict:
    stage = str(stage or "idle").strip().lower() or "idle"
    with _ASSISTANT_LOCK:
        _ASSISTANT_STATE.update(changes)
        _ASSISTANT_STATE["stage"] = stage
        _ASSISTANT_STATE["active"] = stage != "idle"
        _ASSISTANT_STATE["updatedAt"] = int(time.time() * 1000)
        return _assistant_public_state_locked()


def _assistant_external_playback_payload(payload: dict) -> dict:
    """Synchronize the panel overlay with Home Assistant-owned TTS playback."""
    payload = payload if isinstance(payload, dict) else {}
    try:
        request_id = int(payload.get("requestId") or 0)
    except (TypeError, ValueError):
        request_id = 0
    action = str(payload.get("action") or "started").strip().lower()
    with _ASSISTANT_LOCK:
        current_request_id = int(_ASSISTANT_STATE.get("requestId") or 0)
    # A processing event starts a brand-new HA-owned request and is therefore
    # allowed to replace the previous request id. Follow-up response/playback
    # events still reject stale ids so an older task cannot overwrite the UI.
    if action != "processing" and request_id and current_request_id and request_id != current_request_id:
        return {
            "ok": False,
            "stale": True,
            "error": "Playback update does not match the current JARVIS request.",
            "assistant": _assistant_status_payload().get("assistant"),
        }

    media_player_id = str(payload.get("mediaPlayerId") or "").strip()[:255]
    tts_entity_id = str(payload.get("ttsEntityId") or "").strip()[:255]
    error = str(payload.get("error") or "").strip()[:1000]
    try:
        hold_seconds = max(0.0, min(15.0, float(payload.get("responseHoldSeconds") or 0.0)))
    except (TypeError, ValueError):
        hold_seconds = 0.0
    try:
        estimated_seconds = max(2.0, min(120.0, float(payload.get("estimatedSeconds") or 12.0)))
    except (TypeError, ValueError):
        estimated_seconds = 12.0

    if action == "processing":
        command = str(payload.get("command") or "").strip()[:1200]
        state = _assistant_set_state(
            "processing",
            requestId=request_id or int(time.time() * 1000),
            command=command,
            response="",
            spokenResponse="",
            statusText=str(payload.get("statusText") or "Processing your request.").strip()[:255],
            error="",
            mediaPlayerId=media_player_id or str(_ASSISTANT_STATE.get("mediaPlayerId") or ""),
            ttsEntityId=tts_entity_id or str(_ASSISTANT_STATE.get("ttsEntityId") or ""),
            speechPlayed=False,
            speechDelegated=True,
            clearAtMonotonic=time.monotonic() + 120.0,
        )
    elif action == "response":
        response = str(payload.get("response") or "").strip()[:8000]
        spoken_response = str(payload.get("spokenResponse") or response).strip()[:8000]
        show_response = _assistant_bool(payload.get("showResponseText"), True)
        state = _assistant_set_state(
            "speaking",
            response=response if show_response else "",
            spokenResponse=spoken_response,
            statusText=str(payload.get("statusText") or "Response ready.").strip()[:255],
            error="",
            mediaPlayerId=media_player_id or str(_ASSISTANT_STATE.get("mediaPlayerId") or ""),
            ttsEntityId=tts_entity_id or str(_ASSISTANT_STATE.get("ttsEntityId") or ""),
            speechPlayed=False,
            speechDelegated=True,
            clearAtMonotonic=time.monotonic() + estimated_seconds + hold_seconds + 15.0,
        )
    elif action == "started":
        state = _assistant_set_state(
            "speaking",
            statusText="Speaking through Home Assistant.",
            error="",
            mediaPlayerId=media_player_id or str(_ASSISTANT_STATE.get("mediaPlayerId") or ""),
            ttsEntityId=tts_entity_id or str(_ASSISTANT_STATE.get("ttsEntityId") or ""),
            speechPlayed=True,
            speechDelegated=True,
            clearAtMonotonic=time.monotonic() + estimated_seconds + hold_seconds + 8.0,
        )
    elif action == "finished":
        state = _assistant_set_state(
            "complete",
            statusText="Response complete.",
            error="",
            speechPlayed=True,
            speechDelegated=True,
            clearAtMonotonic=time.monotonic() + hold_seconds,
        )
    elif action == "failed":
        state = _assistant_set_state(
            "error",
            statusText="The response is ready, but Home Assistant could not play it.",
            error=error or "Home Assistant TTS playback failed.",
            speechPlayed=False,
            speechDelegated=True,
            clearAtMonotonic=time.monotonic() + max(8.0, hold_seconds),
        )
    else:
        return {"ok": False, "error": "action must be processing, response, started, finished, or failed"}
    return {"ok": True, "assistant": state}


def _assistant_stage_quip(stage: str, request_id: int) -> str:
    """Return restrained status text; never inject jokes into the spoken answer."""
    options = {
        "listening": (
            "Command channel open.",
            "Listening, sir.",
            "Ready for your instruction.",
        ),
        "processing": (
            "One moment, sir.",
            "Processing your request.",
            "Checking the house systems.",
        ),
        "speaking": (
            "Sending the response to the selected speaker.",
            "Response ready for playback.",
            "The requested information is ready.",
        ),
        "error": (
            "I am afraid that request encountered a problem.",
            "The request could not be completed.",
            "A system error interrupted the request.",
        ),
    }
    choices = options.get(stage, ("Standing by.",))
    return choices[max(0, int(request_id)) % len(choices)]

def _assistant_extract_response(data: object) -> tuple[str, str, str, bool, str]:
    obj = data if isinstance(data, dict) else {}
    response = obj.get("response") if isinstance(obj.get("response"), dict) else {}
    speech = response.get("speech") if isinstance(response.get("speech"), dict) else {}
    plain = speech.get("plain") if isinstance(speech.get("plain"), dict) else {}
    ssml = speech.get("ssml") if isinstance(speech.get("ssml"), dict) else {}
    text = str(plain.get("speech") or "").strip()
    if not text and ssml.get("speech"):
        # Home Assistant may return SSML. The configured TTS provider receives
        # normal text here, so remove markup while preserving the spoken words.
        text = html.unescape(re.sub(r"<[^>]+>", " ", str(ssml.get("speech") or "")))
        text = " ".join(text.split())
    if not text:
        text = str(response.get("text") or obj.get("speech") or obj.get("response_text") or "").strip()
    response_type = str(response.get("response_type") or obj.get("response_type") or "").strip()
    response_data = response.get("data") if isinstance(response.get("data"), dict) else {}
    error_code = str(response_data.get("code") or "").strip()
    conversation_id = str(obj.get("conversation_id") or "").strip()
    continue_conversation = _assistant_bool(obj.get("continue_conversation"), False)
    return text, response_type, conversation_id, continue_conversation, error_code


def _assistant_resolve_tts_entity(ha_url: str, token: str, configured: str) -> str:
    configured = str(configured or "").strip()
    if configured:
        return configured
    states = _ha_all_states_cached(ha_url, token)
    available = sorted(
        str(item.get("entity_id") or "").strip()
        for item in states
        if isinstance(item, dict) and str(item.get("entity_id") or "").startswith("tts.")
    )
    for entity_id in available:
        if "openai" in entity_id.lower():
            return entity_id
    for preferred in ("tts.home_assistant_cloud", "tts.piper"):
        if preferred in available:
            return preferred
    return available[0] if available else ""


def _assistant_resolve_local_tts_entity(ha_url: str, token: str, configured: str) -> str:
    """Resolve a non-OpenAI TTS entity, preferring Piper for zero per-call cost."""
    configured = str(configured or "").strip()
    if configured:
        return configured
    states = _ha_all_states_cached(ha_url, token)
    available = sorted(
        str(item.get("entity_id") or "").strip()
        for item in states
        if isinstance(item, dict) and str(item.get("entity_id") or "").startswith("tts.")
    )
    for entity_id in available:
        if "piper" in entity_id.lower():
            return entity_id
    if "tts.home_assistant_cloud" in available:
        return "tts.home_assistant_cloud"
    for entity_id in available:
        if "openai" not in entity_id.lower():
            return entity_id
    return ""


def _assistant_is_weather_query(text: str) -> bool:
    """Recognize weather questions even when "forecast" is misspelled.

    The exact Home Assistant weather handler runs before the hybrid router. If
    that handler cannot produce a usable answer, any remaining weather query
    should go to the configured cloud agent rather than being interpreted as a
    Home Assistant device name.
    """
    normalized = _assistant_normalize_phrase(text)
    if not normalized:
        return False
    padded = f" {normalized} "
    if " weather " in padded:
        return True
    # Covers forecast, forcast, forcat, forcest, forecasting, and similar
    # speech-to-text variants without broadly matching unrelated words.
    return bool(re.search(r"\bfor(?:e)?c(?:a|e)?s?t(?:ing|ed)?\b", normalized))


def _assistant_automation_request(text: str) -> tuple[str, set[str]] | None:
    """Return an explicit automation/script/scene request and permitted domains.

    These phrases are safe to resolve deterministically against exact Home
    Assistant entity names before involving a conversation agent. Generic
    device commands are intentionally excluded from this path.
    """
    normalized = _assistant_normalize_phrase(text)
    normalized = re.sub(r"^(?:hey )?jarvis ", "", normalized).strip()
    normalized = re.sub(r"^(?:please\s+)?(?:can|could|would|will) you\s+", "", normalized).strip()
    normalized = re.sub(r"^please ", "", normalized).strip()
    if not normalized:
        return None

    domain_words = {
        "automation": "automation",
        "automations": "automation",
        "routine": "automation",
        "routines": "automation",
        "script": "script",
        "scripts": "script",
        "scene": "scene",
        "scenes": "scene",
    }
    action_words = r"turn on|run|trigger|activate|execute|launch|start|play"
    words = normalized.split()
    domains: set[str] = set()
    for word in words:
        if word in {"routine", "routines"}:
            domains.update({"automation", "script", "scene"})
        elif word in domain_words:
            domains.add(domain_words[word])

    if domains:
        request_name = re.sub(rf"^(?:{action_words})\s+", "", normalized).strip()
        request_name = re.sub(r"^(?:the|my)\s+", "", request_name).strip()
        request_name = re.sub(
            r"\b(?:automation|automations|routine|routines|script|scripts|scene|scenes)\b",
            " ",
            request_name,
        )
    else:
        # Without an explicit domain word, only strong execution verbs qualify.
        # This keeps phrases such as "play music" out of automation matching.
        match = re.match(r"^(?:run|trigger|activate|execute|launch)\s+(?:the\s+|my\s+)?(.+)$", normalized)
        if not match:
            return None
        request_name = match.group(1)
        domains = {"automation", "script", "scene"}

    request_name = re.sub(r"\b(?:for me|right now|now|please)\b$", "", request_name).strip()
    request_name = " ".join(request_name.split())
    if not request_name or request_name in domain_words:
        return None
    return request_name, domains


def _assistant_is_explicit_automation_action(text: str) -> bool:
    return _assistant_automation_request(text) is not None


def _assistant_automation_match_score(requested: str, candidate: str) -> float:
    requested = _assistant_normalize_phrase(requested)
    candidate = _assistant_normalize_phrase(candidate)
    candidate = re.sub(r"\b(?:automation|script|scene|routine)\b", " ", candidate)
    candidate = " ".join(candidate.split())
    if not requested or not candidate:
        return 0.0
    if requested == candidate:
        return 1.0
    if requested in candidate:
        return 0.94
    if candidate in requested:
        return 0.90
    requested_tokens = set(requested.split())
    candidate_tokens = set(candidate.split())
    overlap = len(requested_tokens & candidate_tokens) / max(len(requested_tokens), len(candidate_tokens), 1)
    sequence = SequenceMatcher(None, requested, candidate).ratio()
    return max(sequence, overlap * 0.92)


def _assistant_local_automation_response(text: str, ha_url: str, token: str) -> tuple[str, str, str] | None:
    """Run an explicitly named HA automation, script, or scene locally."""
    parsed = _assistant_automation_request(text)
    if parsed is None:
        return None
    requested, domains = parsed
    candidates: list[tuple[float, str, str, str]] = []
    try:
        states = _ha_all_states_cached(ha_url, token)
    except Exception:
        return None
    for item in states:
        if not isinstance(item, dict):
            continue
        entity_id = str(item.get("entity_id") or "").strip()
        domain = entity_id.split(".", 1)[0] if "." in entity_id else ""
        if domain not in domains:
            continue
        attrs = item.get("attributes") if isinstance(item.get("attributes"), dict) else {}
        friendly = str(attrs.get("friendly_name") or "").strip()
        object_name = entity_id.split(".", 1)[-1].replace("_", " ")
        score = max(
            _assistant_automation_match_score(requested, friendly),
            _assistant_automation_match_score(requested, object_name),
        )
        if score > 0:
            candidates.append((score, entity_id, domain, friendly or object_name.title()))
    if not candidates:
        return None
    candidates.sort(key=lambda item: (-item[0], item[1]))
    best = candidates[0]
    second_score = candidates[1][0] if len(candidates) > 1 else 0.0
    if best[0] < 0.74 or (second_score >= best[0] - 0.05 and second_score >= 0.74):
        return None

    _, entity_id, domain, display_name = best
    service = "trigger" if domain == "automation" else "turn_on"
    try:
        _ha_json_request(
            ha_url,
            token,
            "POST",
            f"/api/services/{domain}/{service}",
            {"entity_id": entity_id},
            timeout=ASSISTANT_HA_TIMEOUT_SECONDS,
        )
    except Exception:
        # Let built-in Assist and the controlled OpenAI fallback have a chance
        # when the direct service path is unavailable.
        return None
    _invalidate_ha_state_cache(ha_url, token)
    noun = {"automation": "automation", "script": "script", "scene": "scene"}[domain]
    verb = "activated" if domain == "scene" else "ran"
    suffix = "" if _assistant_normalize_phrase(display_name).endswith(noun) else f" {noun}"
    return f"I {verb} the {display_name}{suffix}.", "action_done", "home_assistant_automation"


def _assistant_resolve_cloud_agent_id(ha_url: str, token: str, configured: str) -> str:
    """Resolve the configured OpenAI agent, with a conservative HA discovery fallback."""
    configured = str(configured or "").strip()
    if configured.startswith("conversation.") and configured != "conversation.home_assistant":
        return configured
    matches: list[str] = []
    try:
        states = _ha_all_states_cached(ha_url, token)
    except Exception:
        return ""
    for item in states:
        if not isinstance(item, dict):
            continue
        entity_id = str(item.get("entity_id") or "").strip()
        if not entity_id.startswith("conversation.") or entity_id == "conversation.home_assistant":
            continue
        attrs = item.get("attributes") if isinstance(item.get("attributes"), dict) else {}
        friendly = str(attrs.get("friendly_name") or "")
        searchable = f"{entity_id} {friendly}".lower()
        if any(marker in searchable for marker in ("openai", "chatgpt", "gpt")):
            matches.append(entity_id)
    return sorted(set(matches))[0] if matches else ""


def _assistant_route_command(text: str, profile: dict, *, has_cloud_conversation: bool = False) -> str:
    """Choose the local Home Assistant agent or the configured cloud agent.

    Clear household commands are routed directly, so they do not pay the cost
    or latency of probing OpenAI first. Failed read-only requests and explicitly
    named automation/script/scene actions may use the configured cloud fallback;
    other device-control commands remain local-only.
    """
    settings = _assistant_normalize_shared_profile(profile)
    mode = str(settings.get("routing_mode") or "hybrid")
    if mode == "local_only":
        return "local"
    if mode == "cloud_only":
        return "cloud"

    normalized = _assistant_normalize_phrase(text)
    normalized = re.sub(r"^(?:hey )?jarvis ", "", normalized).strip()
    padded = f" {normalized} "
    if not normalized:
        return "local"

    # Home Assistant weather was already attempted before this router. If it
    # could not answer, route every remaining weather question to OpenAI. This
    # also catches speech-to-text misspellings such as "forcat".
    if _assistant_is_weather_query(text):
        return "cloud"

    cloud_markers = (
        " ask openai ", " use openai ", " search the web ", " look online ",
        " explain ", " summarize ", " write ", " draft ", " brainstorm ",
        " who is ", " who was ", " what year ", " history of ", " tell me about ",
        " compare ", " recommend ", " recipe ", " calculate ", " translate ",
        # Weather is answered from Home Assistant before this router runs. If
        # that local forecast source is unavailable, these phrases should use
        # the cloud agent instead of being mistaken for a device name.
        " forecast ", " forcast ", " weather tomorrow ", " weather tonight ",
        " will it rain ", " will it snow ", " going to rain ", " going to snow ",
    )
    if any(marker in padded for marker in cloud_markers):
        return "cloud"

    local_actions = (
        " turn ", " switch ", " open ", " close ", " lock ", " unlock ",
        " set ", " raise ", " lower ", " increase ", " decrease ", " dim ",
        " brighten ", " start ", " stop ", " pause ", " resume ", " play ",
        " arm ", " disarm ", " activate ", " run ", " trigger ",
        " execute ", " launch ", " cancel ",
    )
    home_terms = (
        " light", " lamp", " thermostat", " temperature", " climate", " fan", " heat",
        " air condition", " ac ", " door", " garage", " blind", " shade", " cover",
        " curtain", " lock", " alarm", " media", " speaker", " sonos", " television",
        " tv ", " projector", " volume", " music", " room", " bedroom", " office", " living room",
        " kitchen", " bathroom", " hallway", " outside", " weather", " scene", " script",
        " automation", " routine", " timer", " shopping list", " todo", " vacuum", " switch",
    )
    if any(action in padded for action in local_actions) and any(term in padded for term in home_terms):
        return "local"

    local_questions = (
        " what is the temperature", " what s the temperature", " how warm", " how cold",
        " is the ", " are the ", " which lights", " status of", " state of",
        " what is on", " what s on", " what is open", " what s open",
        " current temperature", " outside temperature",
        " how much time", " timer", " what time", " date today",
    )
    if any(marker in padded for marker in local_questions) and any(term in padded for term in home_terms):
        return "local"

    # Very short imperative phrases are usually device commands. Keep follow-up
    # questions in an existing cloud conversation on the cloud unless they have
    # explicit household-control language above.
    words = normalized.split()
    if len(words) <= 8 and any(term in padded for term in home_terms):
        return "local"
    if has_cloud_conversation and any(word in words for word in ("it", "that", "those", "they", "more", "else")):
        return "cloud"
    return "cloud"


def _assistant_is_cloud_route(route: str) -> bool:
    value = str(route or "").lower()
    return value.startswith("openai") or value.startswith("cloud_")


def _assistant_playful_spoken_text(
    text: str,
    request_id: int,
    enabled: bool,
    response_type: str = "",
    profile: dict | None = None,
) -> str:
    """Begin spoken replies with the shared title and remove needless ceremony."""
    clean = " ".join(str(text or "").strip().split())
    if not clean:
        return clean

    settings = _assistant_normalize_shared_profile(profile or {})
    use_title = bool(settings.get("use_title")) and enabled
    address = str(settings.get("address") or "sir").strip(" ,.!?") or "sir"
    if not use_title:
        return clean

    # Home Assistant or a cloud agent may already have added a conversational
    # preamble. Remove it so speech begins immediately with the configured title.
    ceremonial = (
        r"done|okay|ok|certainly|of course|right away|very good|as requested|"
        r"absolutely|sure|no problem|all right|alright|i am afraid|"
        r"i(?:'|’)m afraid|sorry|i(?:'|’)m sorry"
    )
    title_pattern = rf"{re.escape(address)}"
    body = clean
    for _ in range(3):
        previous = body
        body = re.sub(
            rf"^(?:(?:{ceremonial})\b[\s,.:;!—-]*)+",
            "",
            body,
            flags=re.IGNORECASE,
        ).strip()
        body = re.sub(
            rf"^(?:{title_pattern})\b[\s,.:;!—-]*",
            "",
            body,
            flags=re.IGNORECASE,
        ).strip()
        if body == previous:
            break

    # Avoid a second title at the end when an upstream agent answered
    # "The garage is closed, sir."
    body = re.sub(
        rf"[\s,;:-]+(?:{title_pattern})([.!?]*)$",
        r"\1",
        body,
        flags=re.IGNORECASE,
    ).strip()

    if not body:
        if response_type == "error":
            body = "I could not complete that request."
        elif response_type == "action_done":
            body = "The request is complete."
        else:
            body = "The response is ready."

    lead_address = address[:1].upper() + address[1:]
    return f"{lead_address}, {body}"


def _assistant_cleanup_audio_files() -> None:
    """Remove expired one-time speech files from the thermostat runtime folder."""
    try:
        ASSISTANT_AUDIO_DIR.mkdir(parents=True, exist_ok=True)
        cutoff = time.time() - ASSISTANT_AUDIO_TTL_SECONDS
        for item in ASSISTANT_AUDIO_DIR.glob("*.mp3"):
            try:
                if item.stat().st_mtime < cutoff:
                    item.unlink(missing_ok=True)
            except OSError:
                pass
    except OSError:
        pass


def _assistant_store_audio(audio: bytes) -> tuple[str, str]:
    if not audio:
        raise ValueError("OpenAI returned an empty speech file")
    if len(audio) > 25 * 1024 * 1024:
        raise ValueError("Generated speech file is unexpectedly large")
    _assistant_cleanup_audio_files()
    ASSISTANT_AUDIO_DIR.mkdir(parents=True, exist_ok=True)
    filename = f"{secrets.token_hex(16)}.mp3"
    final_path = ASSISTANT_AUDIO_DIR / filename
    temp_path = final_path.with_suffix(".tmp")
    temp_path.write_bytes(audio)
    os.replace(temp_path, final_path)
    host = _local_ip_address()
    return filename, f"http://{host}:{_SERVER_PORT}/api/assistant/audio/{filename}"


def _assistant_audio_path_from_request(path: str) -> Path | None:
    prefix = "/api/assistant/audio/"
    if not str(path or "").startswith(prefix):
        return None
    filename = str(path)[len(prefix):]
    if not re.fullmatch(r"[a-f0-9]{32}\.mp3", filename):
        return None
    _assistant_cleanup_audio_files()
    candidate = ASSISTANT_AUDIO_DIR / filename
    try:
        if not candidate.is_file():
            return None
        if time.time() - candidate.stat().st_mtime > ASSISTANT_AUDIO_TTL_SECONDS:
            candidate.unlink(missing_ok=True)
            return None
    except OSError:
        return None
    return candidate


def _send_assistant_audio(handler: BaseHTTPRequestHandler, file_path: Path, head_only: bool = False) -> None:
    total = file_path.stat().st_size
    start = 0
    end = max(0, total - 1)
    status = 200
    range_header = str(handler.headers.get("Range") or "").strip()
    match = re.fullmatch(r"bytes=(\d*)-(\d*)", range_header) if range_header else None
    if match and total:
        first, last = match.groups()
        if first:
            start = min(total - 1, int(first))
            end = min(total - 1, int(last)) if last else total - 1
        elif last:
            length = min(total, int(last))
            start = total - length
            end = total - 1
        if end < start:
            handler.send_error(416, "Requested range not satisfiable")
            return
        status = 206
    length = max(0, end - start + 1)
    handler.send_response(status)
    handler.send_header("Content-Type", "audio/mpeg")
    handler.send_header("Accept-Ranges", "bytes")
    handler.send_header("Content-Length", str(length))
    handler.send_header("Cache-Control", "private, max-age=600")
    if status == 206:
        handler.send_header("Content-Range", f"bytes {start}-{end}/{total}")
    handler.send_header("Connection", "close")
    handler.end_headers()
    handler.close_connection = True
    if head_only or not length:
        return
    with file_path.open("rb") as stream:
        stream.seek(start)
        remaining = length
        while remaining > 0:
            chunk = stream.read(min(65536, remaining))
            if not chunk:
                break
            handler.wfile.write(chunk)
            remaining -= len(chunk)


def _assistant_openai_tts_audio(
    api_key: str,
    message: str,
    voice: str,
    instructions: str,
    speed: float,
    model: str,
) -> bytes:
    api_key = str(api_key or "").strip()
    if not api_key:
        raise ValueError("OpenAI cinematic voice is selected, but no OpenAI API key is saved")
    clean_message = str(message or "").strip()
    if not clean_message:
        raise ValueError("There is no response text to speak")
    voice = str(voice or "onyx").strip().lower()
    if voice not in OPENAI_TTS_VOICES:
        voice = "onyx"
    model = str(model or "gpt-4o-mini-tts").strip()[:80] or "gpt-4o-mini-tts"
    try:
        speed = max(0.25, min(4.0, float(speed or 1.08)))
    except (TypeError, ValueError):
        speed = 1.08
    payload = {
        "model": model,
        "input": clean_message[:4096],
        "voice": voice,
        "instructions": str(instructions or JARVIS_TTS_INSTRUCTIONS).strip()[:4096] or JARVIS_TTS_INSTRUCTIONS,
        "speed": speed,
        "response_format": "mp3",
    }
    req = request.Request(
        OPENAI_TTS_ENDPOINT,
        data=json.dumps(payload).encode("utf-8"),
        headers={
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
            "Accept": "audio/mpeg,application/octet-stream",
            "User-Agent": "SmartThermostat-JARVIS/1.0",
        },
        method="POST",
    )
    try:
        with request.urlopen(req, timeout=max(ASSISTANT_HA_TIMEOUT_SECONDS, 60.0)) as response:
            audio = response.read(25 * 1024 * 1024 + 1)
    except error.HTTPError as exc:
        detail = ""
        try:
            raw = exc.read(4096).decode("utf-8", errors="replace")
            parsed = json.loads(raw)
            detail = str((parsed.get("error") or {}).get("message") or raw).strip()
        except Exception:
            detail = str(exc.reason or exc)
        raise ValueError(f"OpenAI speech request failed: {detail[:500]}") from exc
    except error.URLError as exc:
        raise ValueError(f"Could not reach OpenAI speech service: {exc.reason}") from exc
    if len(audio) > 25 * 1024 * 1024:
        raise ValueError("OpenAI speech response exceeded the safety limit")
    return audio


def _assistant_play_media_url(
    ha_url: str,
    token: str,
    media_player_id: str,
    media_url: str,
    announcement_volume_percent: int,
) -> object:
    volume = int(max(1, min(100, round(float(announcement_volume_percent or 45)))))
    try:
        result = _ha_json_request(
            ha_url,
            token,
            "POST",
            "/api/services/media_player/play_media",
            {
                "entity_id": media_player_id,
                "media_content_id": media_url,
                "media_content_type": "music",
                "announce": True,
                "extra": {"volume": volume},
            },
            timeout=ASSISTANT_HA_TIMEOUT_SECONDS,
        )
        return {"method": "sonos_announcement", "volumeManaged": True, "volumePercent": volume, "result": result}
    except Exception as announcement_error:
        fallback = _ha_json_request(
            ha_url,
            token,
            "POST",
            "/api/services/media_player/play_media",
            {
                "entity_id": media_player_id,
                "media_content_id": media_url,
                "media_content_type": "music",
            },
            timeout=ASSISTANT_HA_TIMEOUT_SECONDS,
        )
        return {
            "method": "media_player_play_media_fallback",
            "volumeManaged": False,
            "volumePercent": volume,
            "announcementError": str(announcement_error),
            "result": fallback,
        }


def _assistant_openai_direct_speak(
    ha_url: str,
    token: str,
    media_player_id: str,
    message: str,
    api_key: str,
    voice: str,
    instructions: str,
    speed: float,
    model: str,
    announcement_volume_percent: int,
) -> object:
    if not media_player_id:
        raise ValueError("No Sonos/media player entity is configured")
    audio = _assistant_openai_tts_audio(api_key, message, voice, instructions, speed, model)
    filename, media_url = _assistant_store_audio(audio)
    result = _assistant_play_media_url(
        ha_url,
        token,
        media_player_id,
        media_url,
        announcement_volume_percent,
    )
    if isinstance(result, dict):
        result["audioFile"] = filename
        result["ttsProvider"] = "openai_direct"
        result["voice"] = voice
        result["model"] = model
    return result


def _assistant_tts_request_options(ha_url: str, token: str, tts_entity_id: str, voice: str) -> dict:
    exact_voice = str(voice or "").strip()
    if not exact_voice:
        return {}
    supported: set[str] = set()
    friendly = ""
    try:
        state = _ha_state_cached(ha_url, token, tts_entity_id, ttl=30.0)
        attrs = state.get("attributes") if isinstance(state, dict) else {}
        attrs = attrs if isinstance(attrs, dict) else {}
        raw_supported = attrs.get("supported_options") or []
        if isinstance(raw_supported, (list, tuple, set)):
            supported = {str(item).strip().lower() for item in raw_supported}
        friendly = str(attrs.get("friendly_name") or "").lower()
    except Exception:
        pass
    entity_key = str(tts_entity_id or "").lower()
    if (
        "voice" in supported
        or "openai" in entity_key
        or "openai" in friendly
        or "piper" in entity_key
        or "piper" in friendly
        or "home_assistant_cloud" in entity_key
        or "home assistant cloud" in friendly
    ):
        return {"voice": exact_voice}
    return {}


def _assistant_reachable_media_url(ha_url: str, media_url: str) -> str:
    media_url = str(media_url or "").strip()
    if not media_url:
        return ""
    base = urlparse(str(ha_url or "").strip())
    parsed = urlparse(media_url)
    if not parsed.scheme:
        path = media_url if media_url.startswith("/") else "/" + media_url
        return urlunparse((base.scheme or "http", base.netloc, path, "", "", ""))
    if parsed.hostname in {"127.0.0.1", "localhost", "::1"} and base.netloc:
        return urlunparse((base.scheme or parsed.scheme, base.netloc, parsed.path, parsed.params, parsed.query, parsed.fragment))
    return media_url


def _assistant_tts_speak(
    ha_url: str,
    token: str,
    tts_entity_id: str,
    media_player_id: str,
    message: str,
    language: str,
    announcement_volume_percent: int = 45,
    tts_voice: str = "",
) -> object:
    if not tts_entity_id:
        raise ValueError("No Home Assistant TTS entity is configured or available")
    if not media_player_id:
        raise ValueError("No Sonos/media player entity is configured")

    volume = int(max(1, min(100, round(float(announcement_volume_percent or 45)))))
    language = str(language or "").strip().replace("_", "-")
    voice = str(tts_voice or "").strip()
    entity_key = str(tts_entity_id or "").strip().lower()
    options = _assistant_tts_request_options(ha_url, token, tts_entity_id, voice) if voice else {}

    # Home Assistant Cloud must receive the same complete tts.speak request that
    # was verified in Developer Tools. Sending a partial request first can
    # succeed while silently using the provider's default voice, which is why
    # the thermostat previously sounded different from the manual Jenny test.
    exact_service_error = ""
    if "home_assistant_cloud" in entity_key:
        exact_cloud_payload: dict[str, object] = {
            "entity_id": tts_entity_id,
            "media_player_entity_id": media_player_id,
            "message": message,
            "cache": False,
        }
        if language:
            exact_cloud_payload["language"] = language
        if options:
            exact_cloud_payload["options"] = options
        try:
            exact_result = _ha_json_request(
                ha_url,
                token,
                "POST",
                "/api/services/tts/speak",
                exact_cloud_payload,
                timeout=ASSISTANT_HA_TIMEOUT_SECONDS,
            )
            return {
                "method": "tts_speak_exact_cloud",
                "volumeManaged": False,
                "volumePercent": volume,
                "ttsProvider": "home_assistant_cloud",
                "ttsOptions": exact_cloud_payload.get("options", {}),
                "ttsLanguage": exact_cloud_payload.get("language", "provider_default"),
                "cache": False,
                "result": exact_result,
            }
        except Exception as exc:
            exact_service_error = str(exc)

    # For URL-based Sonos announcements, always try the complete language +
    # voice request first. Provider-default attempts are last-resort fallbacks.
    base_get_url: dict[str, object] = {
        "engine_id": tts_entity_id,
        "message": message,
        "cache": False,
    }
    get_url_payloads: list[dict[str, object]] = []
    if language or options:
        exact_get_url = dict(base_get_url)
        if language and "piper" not in entity_key:
            exact_get_url["language"] = language
        if options:
            exact_get_url["options"] = options
        get_url_payloads.append(exact_get_url)
    if options:
        voice_payload = dict(base_get_url)
        voice_payload["options"] = options
        if voice_payload not in get_url_payloads:
            get_url_payloads.append(voice_payload)
    if language and "piper" not in entity_key:
        language_payload = dict(base_get_url)
        language_payload["language"] = language
        if language_payload not in get_url_payloads:
            get_url_payloads.append(language_payload)
    get_url_payloads.append(base_get_url)

    generation_errors: list[str] = []
    if exact_service_error:
        generation_errors.append(f"Exact Home Assistant Cloud tts.speak request failed: {exact_service_error}")
    for tts_payload in get_url_payloads:
        try:
            generated = _ha_json_request(
                ha_url,
                token,
                "POST",
                "/api/tts_get_url",
                tts_payload,
                timeout=ASSISTANT_HA_TIMEOUT_SECONDS,
            )
            media_url = _assistant_reachable_media_url(
                ha_url,
                str((generated or {}).get("url") or (generated or {}).get("path") or ""),
            )
            if not media_url:
                raise ValueError("Home Assistant did not return a TTS media URL")
            result = _assistant_play_media_url(
                ha_url,
                token,
                media_player_id,
                media_url,
                volume,
            )
            if isinstance(result, dict):
                result["ttsProvider"] = "home_assistant"
                result["ttsOptions"] = tts_payload.get("options", {})
                result["ttsLanguage"] = tts_payload.get("language", "provider_default")
            return result
        except Exception as exc:
            generation_errors.append(str(exc))

    # Match the action that was verified manually in Developer Tools. The TTS
    # entity is the service target, while the Sonos entity is service data.
    base_service: dict[str, object] = {
        "entity_id": tts_entity_id,
        "media_player_entity_id": media_player_id,
        "message": message,
        "cache": False,
    }
    service_payloads: list[dict[str, object]] = []
    if language or options:
        exact_service = dict(base_service)
        if language and "piper" not in entity_key:
            exact_service["language"] = language
        if options:
            exact_service["options"] = options
        service_payloads.append(exact_service)
    if options:
        voice_service = dict(base_service)
        voice_service["options"] = options
        if voice_service not in service_payloads:
            service_payloads.append(voice_service)
    if language and "piper" not in entity_key:
        language_service = dict(base_service)
        language_service["language"] = language
        if language_service not in service_payloads:
            service_payloads.append(language_service)
    service_payloads.append(base_service)

    service_errors: list[str] = []
    for service_payload in service_payloads:
        try:
            fallback = _ha_json_request(
                ha_url,
                token,
                "POST",
                "/api/services/tts/speak",
                service_payload,
                timeout=ASSISTANT_HA_TIMEOUT_SECONDS,
            )
            return {
                "method": "tts_speak_fallback",
                "volumeManaged": False,
                "volumePercent": volume,
                "generationErrors": generation_errors,
                "ttsProvider": "home_assistant",
                "ttsOptions": service_payload.get("options", {}),
                "ttsLanguage": service_payload.get("language", "provider_default"),
                "result": fallback,
            }
        except Exception as exc:
            service_errors.append(str(exc))

    details = service_errors[-1] if service_errors else (generation_errors[-1] if generation_errors else "Unknown TTS error")
    raise RuntimeError(f"Home Assistant TTS failed after provider-default and fallback attempts: {details}")



def _assistant_estimated_hold_seconds(message: str, extra_seconds: float = 0.0) -> float:
    words = max(1, len(str(message or "").split()))
    # Safety fallback only. Normal spoken responses are now cleared by watching
    # the selected media player and applying the configured delay after playback
    # actually returns to its pre-announcement state.
    return max(4.0, min(28.0, (words / 2.45) + 2.8 + max(0.0, float(extra_seconds or 0.0))))


def _assistant_media_snapshot(ha_url: str, token: str, media_player_id: str) -> dict:
    """Read one media-player state without using the normal eight-second cache."""
    media_player_id = str(media_player_id or "").strip()
    if not media_player_id:
        return {}
    try:
        item = _ha_json_request(
            ha_url,
            token,
            "GET",
            f"/api/states/{media_player_id}",
            timeout=2.0,
        )
        return item if isinstance(item, dict) else {}
    except Exception:
        return {}


def _assistant_media_signature(item: dict) -> tuple[str, tuple[str, ...]]:
    """Return a stable state/signature suitable for Sonos announcement tracking."""
    item = item if isinstance(item, dict) else {}
    state = str(item.get("state") or "unknown").strip().lower()
    attrs = item.get("attributes") if isinstance(item.get("attributes"), dict) else {}
    # Deliberately exclude media_position and timestamps. Those continue changing
    # while music resumes and would prevent us from recognizing the baseline.
    signature = (
        state,
        str(attrs.get("media_content_id") or ""),
        str(attrs.get("media_content_type") or ""),
        str(attrs.get("media_title") or ""),
        str(attrs.get("media_artist") or ""),
        str(attrs.get("media_album_name") or ""),
        str(attrs.get("source") or ""),
        str(attrs.get("app_id") or ""),
        str(attrs.get("app_name") or ""),
    )
    return state, signature


def _assistant_watch_media_playback(
    request_id: int,
    ha_url: str,
    token: str,
    media_player_id: str,
    baseline: dict,
    extra_seconds: float,
    fallback_clear_at: float,
) -> None:
    """Clear the JARVIS overlay after the Sonos announcement truly finishes.

    The configured hold value is applied *after* playback returns to idle or to
    the music/source that was active before the announcement. If Home Assistant
    never exposes a usable transition, the existing speech estimate remains the
    safety fallback and this watcher exits without changing it.
    """
    active_states = {"playing", "buffering"}
    inactive_states = {"idle", "paused", "off", "standby", "unavailable", "unknown"}
    baseline_state, baseline_signature = _assistant_media_signature(baseline)
    baseline_known = bool(baseline) and baseline_state not in {"unknown", "unavailable"}
    baseline_active = baseline_state in active_states
    observed_announcement = False
    poll_interval = 0.25

    # Give Home Assistant/Sonos enough time to publish the transition while never
    # extending the independently calculated fallback deadline.
    while time.monotonic() < fallback_clear_at:
        with _ASSISTANT_LOCK:
            if int(_ASSISTANT_STATE.get("requestId") or 0) != int(request_id):
                return
            if str(_ASSISTANT_STATE.get("stage") or "idle") not in {"speaking", "complete"}:
                return

        current = _assistant_media_snapshot(ha_url, token, media_player_id)
        current_state, current_signature = _assistant_media_signature(current)
        current_active = current_state in active_states

        if not observed_announcement:
            if baseline_known:
                # An idle speaker beginning playback, or an already-playing Sonos
                # temporarily switching media metadata, marks announcement start.
                observed_announcement = (
                    (not baseline_active and current_active)
                    or (current_signature != baseline_signature and current_state not in inactive_states)
                )
            else:
                observed_announcement = current_active
        else:
            if baseline_known and baseline_active:
                finished = current_signature == baseline_signature
            elif baseline_known:
                finished = current_state in inactive_states
            else:
                finished = not current_active

            if finished:
                clear_at = time.monotonic() + max(0.0, float(extra_seconds or 0.0))
                with _ASSISTANT_LOCK:
                    if int(_ASSISTANT_STATE.get("requestId") or 0) != int(request_id):
                        return
                    if str(_ASSISTANT_STATE.get("stage") or "idle") not in {"speaking", "complete"}:
                        return
                    # Never delay an overlay that is already scheduled to clear
                    # sooner; this watcher only removes the estimate's excess tail.
                    existing = float(_ASSISTANT_STATE.get("clearAtMonotonic") or 0.0)
                    _ASSISTANT_STATE["clearAtMonotonic"] = min(existing, clear_at) if existing > 0 else clear_at
                    _ASSISTANT_STATE["updatedAt"] = int(time.time() * 1000)
                return

        time.sleep(poll_interval)



def _assistant_format_temperature(value: object) -> str:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return ""
    if not (-40.0 <= number <= 130.0):
        return ""
    rounded = round(number, 1)
    return str(int(rounded)) if float(rounded).is_integer() else f"{rounded:.1f}"



def _assistant_is_read_only_query(text: str) -> bool:
    """Return True only when a phrase is asking for information, not an action.

    This guard is used before allowing a failed built-in Assist query to fall
    through to the cloud agent. Commands never use this path, which prevents a
    vague device-control request from being reinterpreted by an LLM.
    """
    normalized = _assistant_normalize_phrase(text)
    if not normalized:
        return False
    padded = f" {normalized} "
    action_prefixes = (
        "turn ", "switch ", "open ", "close ", "lock ", "unlock ",
        "set ", "raise ", "lower ", "increase ", "decrease ", "dim ",
        "brighten ", "start ", "stop ", "pause ", "resume ", "play ",
        "arm ", "disarm ", "activate ", "run ", "cancel ", "toggle ",
    )
    polite_action_prefixes = tuple(f"please {prefix}" for prefix in action_prefixes)
    if normalized.startswith(action_prefixes) or normalized.startswith(polite_action_prefixes):
        return False
    if any(marker in padded for marker in (" please turn ", " please open ", " please close ", " please set ")):
        return False
    question_prefixes = (
        "is ", "are ", "was ", "were ", "what ", "which ", "who ",
        "when ", "where ", "why ", "how ", "do i ", "does ", "did ",
        "has ", "have ", "can you tell me ", "tell me ", "check ",
    )
    if normalized.startswith(question_prefixes):
        return True
    return any(
        marker in padded
        for marker in (
            " status ", " currently ", " right now ", " on or off ",
            " open or closed ", " locked or unlocked ", " forecast ",
            " forcast ", " weather ", " temperature ",
        )
    )


def _assistant_natural_join(values: list[str]) -> str:
    cleaned = [" ".join(str(value or "").split()) for value in values if str(value or "").strip()]
    if not cleaned:
        return ""
    if len(cleaned) == 1:
        return cleaned[0]
    if len(cleaned) == 2:
        return f"{cleaned[0]} and {cleaned[1]}"
    return f"{', '.join(cleaned[:-1])}, and {cleaned[-1]}"


def _assistant_spoken_entity_name(item: dict) -> str:
    attrs = item.get("attributes") if isinstance(item.get("attributes"), dict) else {}
    entity_id = str(item.get("entity_id") or "").strip()
    name = str(attrs.get("friendly_name") or entity_id.split(".", 1)[-1].replace("_", " ")).strip()
    # Common integration suffixes make spoken summaries needlessly robotic.
    name = re.sub(r"\s+(?:basic|contact sensor|sensor)$", "", name, flags=re.IGNORECASE).strip()
    return name or entity_id


def _assistant_home_status_response(text: str, ha_url: str, token: str) -> tuple[str, str, str] | None:
    """Summarize common multi-entity home questions locally and deterministically.

    The built-in Home Assistant agent is intentionally strict and can ask the
    user to choose one target. For read-only questions such as "is the garage
    open?", it is more useful and still safe to inspect every matching state and
    summarize the result. No LLM or paid call is involved.
    """
    if not _assistant_is_read_only_query(text):
        return None
    normalized = _assistant_normalize_phrase(text)
    padded = f" {normalized} "
    states = _ha_all_states_cached(ha_url, token)

    asks_lights = "light" in normalized and any(
        marker in padded
        for marker in (" what ", " which ", " are ", " is ", " on ", " status ", " currently ")
    )
    if asks_lights:
        lights_on: list[str] = []
        for item in states:
            if not isinstance(item, dict) or not str(item.get("entity_id") or "").startswith("light."):
                continue
            if str(item.get("state") or "").lower() == "on":
                lights_on.append(_assistant_spoken_entity_name(item))
        lights_on = sorted(set(lights_on), key=str.lower)
        if not lights_on:
            return "All monitored lights are off.", "query_answer", "home_assistant_status_summary"
        if len(lights_on) <= 7:
            return (
                f"{len(lights_on)} {'light is' if len(lights_on) == 1 else 'lights are'} on: "
                f"{_assistant_natural_join(lights_on)}.",
                "query_answer",
                "home_assistant_status_summary",
            )
        shown = lights_on[:6]
        remaining = len(lights_on) - len(shown)
        return (
            f"{len(lights_on)} lights are on. They include {_assistant_natural_join(shown)}, "
            f"plus {remaining} {'other' if remaining == 1 else 'others'}.",
            "query_answer",
            "home_assistant_status_summary",
        )

    asks_access = any(term in normalized for term in ("garage", "door", "gate", "entry")) and any(
        marker in padded
        for marker in (
            " is ", " are ", " what ", " which ", " open ", " closed ",
            " locked ", " unlocked ", " status ", " currently ",
        )
    )
    if not asks_access:
        return None

    wants_garage = "garage" in normalized
    access_items: list[tuple[str, str]] = []
    for item in states:
        if not isinstance(item, dict):
            continue
        entity_id = str(item.get("entity_id") or "").strip()
        domain = entity_id.split(".", 1)[0] if "." in entity_id else ""
        if domain not in {"cover", "binary_sensor", "lock"}:
            continue
        attrs = item.get("attributes") if isinstance(item.get("attributes"), dict) else {}
        device_class = str(attrs.get("device_class") or "").lower().replace("-", "_")
        name = _assistant_spoken_entity_name(item)
        searchable = _assistant_normalize_phrase(f"{name} {entity_id} {device_class}")

        if wants_garage:
            relevant = "garage" in searchable or device_class in {"garage", "garage_door"}
        else:
            relevant = (
                device_class in {"door", "garage", "garage_door", "gate", "opening"}
                or " door " in f" {searchable} "
                or " gate " in f" {searchable} "
                or " entry " in f" {searchable} "
            )
        if not relevant:
            continue

        state = str(item.get("state") or "unknown").strip().lower()
        if domain == "cover":
            if state in {"open", "opening"}:
                spoken_state = "open"
            elif state in {"closed", "closing"}:
                spoken_state = "closed"
            elif state in {"unavailable", "unknown", ""}:
                spoken_state = "unavailable"
            else:
                spoken_state = state.replace("_", " ")
        elif domain == "binary_sensor":
            if state == "on":
                spoken_state = "open"
            elif state == "off":
                spoken_state = "closed"
            elif state in {"unavailable", "unknown", ""}:
                spoken_state = "unavailable"
            else:
                spoken_state = state.replace("_", " ")
        else:
            if state in {"locked", "locking"}:
                spoken_state = "locked"
            elif state in {"unlocked", "unlocking", "jammed", "open"}:
                spoken_state = "unlocked" if state != "open" else "open"
            elif state in {"unavailable", "unknown", ""}:
                spoken_state = "unavailable"
            else:
                spoken_state = state.replace("_", " ")
        access_items.append((name, spoken_state))

    # Deduplicate aliases that point to the same friendly name/state pair.
    unique: list[tuple[str, str]] = []
    seen: set[tuple[str, str]] = set()
    for name, state in sorted(access_items, key=lambda pair: pair[0].lower()):
        key = (name.lower(), state)
        if key not in seen:
            seen.add(key)
            unique.append((name, state))
    access_items = unique
    if not access_items:
        return None

    states_present = {state for _, state in access_items}
    subject = "garage entries" if wants_garage else "doors and entries"
    if len(states_present) == 1:
        only_state = next(iter(states_present))
        names = _assistant_natural_join([name for name, _ in access_items])
        if len(access_items) == 1:
            return f"The {names} is {only_state}.", "query_answer", "home_assistant_status_summary"
        return (
            f"All {len(access_items)} monitored {subject} are {only_state}: {names}.",
            "query_answer",
            "home_assistant_status_summary",
        )

    details = [f"the {name} is {state}" for name, state in access_items]
    return (
        f"{_assistant_natural_join(details).capitalize()}.",
        "query_answer",
        "home_assistant_status_summary",
    )


def _assistant_selected_weather_entity_id(ha_url: str, token: str) -> str:
    record = _read_panel_config_record()
    config = record.get("config") if isinstance(record, dict) else {}
    integrations = config.get("integrations") if isinstance(config, dict) else {}
    ha = integrations.get("homeAssistant") if isinstance(integrations, dict) else {}
    ha = ha if isinstance(ha, dict) else {}
    for key in ("weatherEntity", "outdoorTempEntity", "outsideTempEntity"):
        value = ha.get(key)
        if isinstance(value, dict):
            entity_id = str(value.get("entityId") or value.get("entity_id") or "").strip()
        else:
            entity_id = str(value or "").strip()
        if entity_id.startswith("weather."):
            return entity_id
    states = _ha_all_states_cached(ha_url, token)
    available = [
        str(item.get("entity_id") or "").strip()
        for item in states
        if isinstance(item, dict)
        and str(item.get("entity_id") or "").startswith("weather.")
        and str(item.get("state") or "").lower() not in {"unavailable", "unknown", ""}
    ]
    if "weather.home" in available:
        return "weather.home"
    return sorted(available)[0] if available else ""


def _assistant_weather_condition(value: object) -> str:
    raw = str(value or "").strip().lower().replace("_", " ")
    mapping = {
        "clear night": "clear",
        "partlycloudy": "partly cloudy",
        "rainy": "rainy",
        "pouring": "heavy rain",
        "lightning rainy": "thunderstorms with rain",
        "lightning": "thunderstorms",
        "snowy rainy": "a wintry mix",
        "exceptional": "unusual conditions",
    }
    return mapping.get(raw, raw.replace("partlycloudy", "partly cloudy")) or "unavailable conditions"


def _assistant_forecast_datetime(value: object) -> datetime | None:
    raw = str(value or "").strip()
    if not raw:
        return None
    try:
        return datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        return None


def _assistant_weather_forecast_data(
    ha_url: str,
    token: str,
    entity_id: str,
    forecast_type: str,
) -> list[dict]:
    raw = _ha_json_request(
        ha_url,
        token,
        "POST",
        "/api/services/weather/get_forecasts?return_response",
        {"entity_id": entity_id, "type": forecast_type},
        timeout=ASSISTANT_HA_TIMEOUT_SECONDS,
    )
    if not isinstance(raw, dict):
        return []
    response = raw.get("service_response") if isinstance(raw.get("service_response"), dict) else raw
    entity_data = response.get(entity_id) if isinstance(response, dict) else None
    if not isinstance(entity_data, dict) and isinstance(response, dict):
        # Some wrappers use the only returned weather entity even if Home
        # Assistant normalized or redirected the requested entity ID.
        for value in response.values():
            if isinstance(value, dict) and isinstance(value.get("forecast"), list):
                entity_data = value
                break
    forecast = entity_data.get("forecast") if isinstance(entity_data, dict) else None
    return [item for item in forecast if isinstance(item, dict)] if isinstance(forecast, list) else []


def _assistant_weather_response(text: str, ha_url: str, token: str) -> tuple[str, str, str] | None:
    """Answer current-weather and forecast questions from Home Assistant first.

    This is faster and free compared with a web search. If Home Assistant has no
    usable weather entity or forecast, returning None lets hybrid routing send
    the informational request to the configured cloud agent instead.
    """
    normalized = _assistant_normalize_phrase(text)
    padded = f" {normalized} "
    weather_terms = (
        " weather ", " forecast ", " forcast ", " rain ", " raining ",
        " snow ", " temperature outside ", " outside temperature ",
    )
    if not any(term in padded for term in weather_terms):
        return None
    entity_id = _assistant_selected_weather_entity_id(ha_url, token)
    if not entity_id:
        return None

    asks_forecast = any(
        term in padded
        for term in (
            " forecast ", " forcast ", " tomorrow ", " tonight ", " later ",
            " will it ", " going to rain ", " going to snow ", " this week ",
        )
    )
    if not asks_forecast:
        try:
            item = _ha_json_request(ha_url, token, "GET", f"/api/states/{entity_id}")
        except Exception:
            return None
        if not isinstance(item, dict):
            return None
        attrs = item.get("attributes") if isinstance(item.get("attributes"), dict) else {}
        state = str(item.get("state") or "").strip().lower()
        if state in {"", "unknown", "unavailable"}:
            return None
        condition = _assistant_weather_condition(state)
        temperature = _assistant_format_temperature(attrs.get("temperature"))
        humidity = attrs.get("humidity")
        pieces = []
        if temperature:
            pieces.append(f"It is currently {temperature} degrees outside")
            if condition:
                pieces[-1] += f" with {condition} conditions"
        else:
            pieces.append(f"Current conditions are {condition}")
        try:
            humidity_number = int(round(float(humidity)))
        except (TypeError, ValueError):
            humidity_number = -1
        if 0 <= humidity_number <= 100 and any(term in normalized for term in ("humidity", "weather", "conditions")):
            pieces.append(f"humidity is {humidity_number} percent")
        return f"{'. '.join(pieces)}.", "query_answer", "home_assistant_weather"

    now_local = datetime.now().astimezone()
    if "tomorrow" in normalized:
        target_date = now_local.date() + timedelta(days=1)
        day_label = "Tomorrow"
    else:
        target_date = now_local.date()
        day_label = "Today"

    forecasts: list[dict] = []
    used_type = "daily"
    for forecast_type in ("daily", "twice_daily", "hourly"):
        try:
            forecasts = _assistant_weather_forecast_data(ha_url, token, entity_id, forecast_type)
        except Exception:
            forecasts = []
        if forecasts:
            used_type = forecast_type
            break
    if not forecasts:
        return None

    matching: list[dict] = []
    for item in forecasts:
        when = _assistant_forecast_datetime(item.get("datetime"))
        if when is None:
            continue
        try:
            item_date = when.astimezone(now_local.tzinfo).date() if when.tzinfo else when.date()
        except Exception:
            item_date = when.date()
        if item_date == target_date:
            matching.append(item)
    if not matching:
        # Use the first future period rather than fabricating a date.
        matching = forecasts[:1]
        first_when = _assistant_forecast_datetime(matching[0].get("datetime")) if matching else None
        if first_when is not None:
            try:
                actual_date = first_when.astimezone(now_local.tzinfo).date() if first_when.tzinfo else first_when.date()
                day_label = "Tomorrow" if actual_date == now_local.date() + timedelta(days=1) else actual_date.strftime("%A")
            except Exception:
                pass
    if not matching:
        return None

    def numeric_values(key: str) -> list[float]:
        values: list[float] = []
        for item in matching:
            try:
                values.append(float(item.get(key)))
            except (TypeError, ValueError):
                continue
        return values

    conditions = [_assistant_weather_condition(item.get("condition")) for item in matching if item.get("condition")]
    condition = max(set(conditions), key=conditions.count) if conditions else "unavailable conditions"
    temperatures = numeric_values("temperature")
    lows = numeric_values("templow")
    if used_type in {"hourly", "twice_daily"}:
        high = max(temperatures) if temperatures else None
        low = min(temperatures + lows) if temperatures or lows else None
    else:
        high = temperatures[0] if temperatures else None
        low = lows[0] if lows else None
    precipitation = numeric_values("precipitation_probability")
    rain_chance = max(precipitation) if precipitation else None

    response = f"{day_label}'s forecast is {condition}"
    high_text = _assistant_format_temperature(high)
    low_text = _assistant_format_temperature(low)
    if high_text and low_text and high_text != low_text:
        response += f", with a high of {high_text} and a low of {low_text} degrees"
    elif high_text:
        response += f", near {high_text} degrees"
    if rain_chance is not None:
        response += f". The chance of precipitation is {int(round(rain_chance))} percent"
    return f"{response}.", "query_answer", "home_assistant_weather"


def _assistant_local_query_needs_cloud(response_text: str, response_type: str, error_code: str) -> bool:
    if str(error_code or "").strip().lower() in {
        "no_intent_match", "no_valid_targets", "failed_to_handle", "unknown"
    }:
        return True
    if str(response_type or "").strip().lower() == "error":
        return True
    normalized = _assistant_normalize_phrase(response_text)
    return any(
        phrase in normalized
        for phrase in (
            "more than one", "multiple entries", "multiple devices", "which one",
            "not aware of any device", "could not find", "couldn t find",
            "cannot understand", "can t understand", "did not understand", "didn t understand",
        )
    )

def _assistant_local_fast_response(text: str) -> tuple[str, str, str] | None:
    """Answer a narrow set of read-only thermostat questions without an LLM.

    This deliberately does not interpret control commands. It only handles short,
    unambiguous status questions already available in the thermostat's RAM, so it
    cannot interfere with Home Assistant automations or equipment safety logic.
    """
    normalized = " ".join(re.sub(r"[^a-z0-9.]+", " ", str(text or "").lower()).split())
    words = normalized.split()
    if not normalized or len(words) > 18:
        return None
    blocked = (
        " and ", " then ", " also ", "introduce", "explain", "why ", "forecast",
        "outside", "bedroom", "office", "weather", "change ", "raise ",
        "lower ", "turn ", "switch ", "make ",
    )
    padded = f" {normalized} "
    if any(marker in padded for marker in blocked):
        return None

    thermostat = (_read_thermostat_record().get("thermostat") or {})
    if not isinstance(thermostat, dict):
        return None
    location = str(thermostat.get("name") or "living room").strip() or "living room"
    if location.lower().endswith(" test"):
        location = location[:-5].strip() or "living room"
    if location.lower().replace(" ", "") in {"livingroom", "livingroomclimate"}:
        location = "living room"

    asks_temperature = any(term in normalized for term in ("temperature", "temp", "degrees"))
    asks_current = any(term in normalized for term in ("current", "currently", "right now", "what is", "whats", "how warm", "how cold"))
    if asks_temperature and asks_current:
        current = _assistant_format_temperature(thermostat.get("currentTemp"))
        if current:
            return f"The {location} is currently {current} degrees.", "query_answer", "local_thermostat_temperature"

    asks_target = any(term in normalized for term in ("setpoint", "target", "set to", "thermostat setting"))
    if asks_target and any(term in normalized for term in ("what", "current", "currently")):
        target = _assistant_format_temperature(thermostat.get("targetTemp"))
        if target:
            return f"The thermostat is set to {target} degrees.", "query_answer", "local_thermostat_target"

    asks_mode = "mode" in words or "running" in words
    if asks_mode and any(term in normalized for term in ("what", "current", "currently")):
        mode = str(thermostat.get("mode") or "off").strip().lower() or "off"
        return f"The thermostat is currently in {mode} mode.", "query_answer", "local_thermostat_mode"
    return None

def _assistant_normalize_phrase(value: object) -> str:
    """Normalize spoken entity labels for matching without punctuation noise."""
    text = str(value or "").strip().lower().replace("°", " degrees ")
    return " ".join(re.sub(r"[^a-z0-9]+", " ", text).split())


def _assistant_knowledge_key(label: object, category: str = "temperature") -> tuple[str, str, bool, list[str]]:
    """Return a stable key, display label, inside flag, and aliases."""
    raw = _assistant_normalize_phrase(label)
    raw = re.sub(r"\b(the|a|an|reading|source|sensor|thermostat|current)\b", " ", raw)
    raw = " ".join(raw.split())
    if category == "temperature":
        location = re.sub(r"\b(temperature|temp|degrees)\b", " ", raw)
        location = " ".join(location.split()) or "temperature"
        if location in {"outside", "outdoor", "outdoors", "exterior"}:
            location = "outside"
        display = "Outside temperature" if location == "outside" else f"{location.title()} temperature"
        key_base = location
        key = re.sub(r"[^a-z0-9]+", "_", key_base).strip("_")
        if not key:
            raise ValueError("Tell JARVIS which temperature this source represents.")
        key = f"{key}_temperature" if not key.endswith("temperature") else key
        inside = location != "outside"
        aliases = [display, f"{location} temperature", location]
        return key[:96], display[:120], inside, aliases
    key = re.sub(r"[^a-z0-9]+", "_", raw).strip("_")
    if not key:
        raise ValueError("Knowledge name cannot be blank.")
    return key[:96], raw.title()[:120], True, [raw]


def _assistant_iha_service_response(
    ha_url: str,
    token: str,
    service: str,
    payload: dict | None = None,
) -> dict:
    """Call one response-capable IHA action and unwrap its response data."""
    raw = _ha_json_request(
        ha_url,
        token,
        "POST",
        f"/api/services/iha/{service}?return_response",
        payload or {},
        timeout=ASSISTANT_HA_TIMEOUT_SECONDS,
    )
    if not isinstance(raw, dict):
        raise RuntimeError(f"Home Assistant returned an invalid response for iha.{service}.")
    response = raw.get("service_response")
    if isinstance(response, dict):
        return response
    # Keep compatibility with direct internal callers and older response wrappers.
    if any(key in raw for key in ("items", "key", "removed", "entity_id", "profile")):
        return raw
    raise RuntimeError(
        f"The updated IHA shared-knowledge actions are not available. Install Supporting/iha.zip in Home Assistant and restart Home Assistant."
    )


def _assistant_get_shared_knowledge(
    ha_url: str,
    token: str,
    *,
    category: str = "",
    keys: list[str] | None = None,
    inside: bool | None = None,
) -> dict:
    payload: dict = {}
    if category:
        payload["category"] = category
    if keys:
        payload["keys"] = keys
    if inside is not None:
        payload["inside"] = bool(inside)
    return _assistant_iha_service_response(ha_url, token, "get_knowledge", payload)


def _assistant_normalize_shared_profile(profile: object) -> dict:
    """Return a safe shared profile even while Home Assistant is upgrading."""
    raw = profile if isinstance(profile, dict) else {}
    result = _deepcopy_json(DEFAULT_SHARED_JARVIS_PROFILE)
    result.update({key: value for key, value in raw.items() if key in result})
    routing = str(result.get("routing_mode") or "hybrid").strip().lower()
    result["routing_mode"] = routing if routing in {"hybrid", "local_only", "cloud_only"} else "hybrid"
    tts_policy = str(result.get("tts_policy") or "local_only").strip().lower()
    result["tts_policy"] = tts_policy if tts_policy in {"hybrid", "local_only", "premium_only"} else "local_only"
    local_agent = str(result.get("local_agent_id") or "conversation.home_assistant").strip()
    cloud_agent = str(result.get("cloud_agent_id") or "").strip()
    local_tts = str(result.get("local_tts_entity_id") or "").strip()
    result["local_agent_id"] = local_agent if local_agent.startswith("conversation.") else "conversation.home_assistant"
    result["cloud_agent_id"] = cloud_agent if not cloud_agent or cloud_agent.startswith("conversation.") else ""
    result["local_tts_entity_id"] = local_tts if not local_tts or local_tts.startswith("tts.") else ""
    result["address"] = str(result.get("address") or "sir").strip(" ,.!?")[:32] or "sir"
    try:
        result["humor_level"] = max(0, min(2, int(result.get("humor_level", 1))))
    except (TypeError, ValueError):
        result["humor_level"] = 1
    result["use_title"] = _assistant_bool(result.get("use_title"), True)
    result["name"] = str(result.get("name") or "JARVIS").strip()[:40] or "JARVIS"
    result["updated_at"] = str(result.get("updated_at") or "").strip()[:64]
    return result


def _assistant_get_shared_profile(ha_url: str, token: str, *, force: bool = False) -> dict:
    """Read the one HA-owned routing/personality profile with a short RAM cache."""
    global _ASSISTANT_PROFILE_CACHE
    now = time.monotonic()
    if not force:
        with _ASSISTANT_PROFILE_CACHE_LOCK:
            cached = _ASSISTANT_PROFILE_CACHE
            if cached and now - cached[0] < JARVIS_PROFILE_CACHE_TTL_SECONDS:
                return _deepcopy_json(cached[1])
    try:
        response = _assistant_iha_service_response(ha_url, token, "get_jarvis_profile", {})
        profile = _assistant_normalize_shared_profile(response.get("profile"))
    except Exception:
        profile = _assistant_normalize_shared_profile({})
    with _ASSISTANT_PROFILE_CACHE_LOCK:
        _ASSISTANT_PROFILE_CACHE = (now, _deepcopy_json(profile))
    return profile


def _assistant_set_shared_profile(ha_url: str, token: str, payload: dict) -> dict:
    """Persist and immediately cache the shared profile."""
    global _ASSISTANT_PROFILE_CACHE
    response = _assistant_iha_service_response(ha_url, token, "set_jarvis_profile", payload)
    profile = _assistant_normalize_shared_profile(response.get("profile"))
    with _ASSISTANT_PROFILE_CACHE_LOCK:
        _ASSISTANT_PROFILE_CACHE = (time.monotonic(), _deepcopy_json(profile))
    return profile


def _assistant_remember_shared_knowledge(
    ha_url: str,
    token: str,
    *,
    key: str,
    entity_id: str,
    attribute: str = "",
    display_name: str = "",
    category: str = "temperature",
    inside: bool | None = None,
    aliases: list[str] | None = None,
) -> dict:
    payload: dict = {
        "key": key,
        "entity_id": entity_id,
        "attribute": attribute,
        "display_name": display_name,
        "category": category,
        "aliases": aliases or [],
    }
    if inside is not None:
        payload["inside"] = bool(inside)
    return _assistant_iha_service_response(ha_url, token, "remember_knowledge", payload)


def _assistant_forget_shared_knowledge(ha_url: str, token: str, key: str) -> dict:
    return _assistant_iha_service_response(ha_url, token, "forget_knowledge", {"key": key})


def _assistant_temperature_entity_candidates(ha_url: str, token: str) -> list[dict]:
    """Return only Home Assistant entities that expose a usable temperature."""
    candidates: list[dict] = []
    for item in _ha_all_states_cached(ha_url, token):
        if not isinstance(item, dict):
            continue
        entity_id = str(item.get("entity_id") or "").strip()
        if "." not in entity_id:
            continue
        domain = entity_id.split(".", 1)[0]
        attrs = item.get("attributes") if isinstance(item.get("attributes"), dict) else {}
        attribute = ""
        raw_value: object = item.get("state")
        if domain == "climate" and attrs.get("current_temperature") is not None:
            attribute = "current_temperature"
            raw_value = attrs.get(attribute)
        elif domain == "weather" and attrs.get("temperature") is not None:
            attribute = "temperature"
            raw_value = attrs.get(attribute)
        elif domain == "sensor":
            device_class = str(attrs.get("device_class") or "").lower()
            unit = str(attrs.get("unit_of_measurement") or "").lower()
            if device_class != "temperature" and not any(marker in unit for marker in ("°c", "°f", "celsius", "fahrenheit")):
                continue
        else:
            for possible in ("current_temperature", "temperature"):
                if attrs.get(possible) is not None:
                    attribute = possible
                    raw_value = attrs.get(possible)
                    break
            if not attribute:
                continue
        try:
            float(str(raw_value).strip())
        except (TypeError, ValueError):
            # Keep unavailable temperature entities selectable if their metadata is correct.
            if str(item.get("state") or "").lower() not in {"unknown", "unavailable"}:
                continue
        friendly = str(attrs.get("friendly_name") or entity_id).strip()
        candidates.append(
            {
                "entityId": entity_id,
                "name": friendly,
                "attribute": attribute,
                "domain": domain,
                "state": item.get("state"),
                "unit": attrs.get("temperature_unit") or attrs.get("unit_of_measurement") or "",
            }
        )
    candidates.sort(key=lambda x: (str(x.get("name") or "").casefold(), str(x.get("entityId") or "")))
    return candidates


def _assistant_temperature_candidate_score(source_text: str, candidate: dict) -> float:
    source = _assistant_normalize_phrase(source_text)
    if not source:
        return 0.0
    entity_id = str(candidate.get("entityId") or "")
    friendly = str(candidate.get("name") or entity_id)
    entity_norm = _assistant_normalize_phrase(entity_id.replace(".", " ").replace("_", " "))
    friendly_norm = _assistant_normalize_phrase(friendly)
    source_core = " ".join(
        word for word in source.split()
        if word not in {"the", "temperature", "temp", "sensor", "thermostat", "entity", "reading", "from"}
    ) or source
    explicit = re.search(r"\b(?:sensor|climate|weather)\.[a-z0-9_]+\b", source_text.lower())
    if explicit:
        return 1000.0 if explicit.group(0) == entity_id.lower() else 0.0
    score = 0.0
    if source == friendly_norm or source_core == friendly_norm:
        score += 250.0
    if source == entity_norm or source_core == entity_norm:
        score += 240.0
    if source_core and source_core in friendly_norm:
        score += 120.0 + min(30.0, len(source_core))
    if source_core and source_core in entity_norm:
        score += 110.0 + min(30.0, len(source_core))
    tokens = [word for word in source_core.split() if len(word) > 1]
    if tokens:
        friendly_tokens = set(friendly_norm.split())
        entity_tokens = set(entity_norm.split())
        overlap = sum(1 for word in tokens if word in friendly_tokens or word in entity_tokens)
        score += overlap * 24.0
        if overlap == len(tokens):
            score += 70.0
    return score


def _assistant_resolve_temperature_source(ha_url: str, token: str, source_text: str) -> tuple[dict | None, list[dict]]:
    candidates = _assistant_temperature_entity_candidates(ha_url, token)
    ranked = sorted(
        (( _assistant_temperature_candidate_score(source_text, item), item) for item in candidates),
        key=lambda pair: (-pair[0], str(pair[1].get("name") or "").casefold()),
    )
    ranked = [pair for pair in ranked if pair[0] >= 60.0]
    if not ranked:
        return None, []
    top_score = ranked[0][0]
    close = [item for score, item in ranked[:8] if score >= top_score - 12.0]
    if len(close) > 1 and top_score < 1000.0:
        return None, close[:5]
    return ranked[0][1], []


def _assistant_learning_command(text: str, ha_url: str, token: str) -> tuple[str, str, str] | None:
    """Handle explicit remember/forget/list commands before the conversation LLM."""
    original = " ".join(str(text or "").strip().split())
    lowered = original.lower().strip()
    lowered = re.sub(r"^(?:hey\s+)?jarvis[,:]?\s*", "", lowered).strip()
    if not lowered:
        return None

    if re.search(r"\b(?:what|which|show|list)\b.*\b(?:remember|knowledge|sources?)\b", lowered) and re.search(r"\b(?:temperature|temp)\b", lowered):
        snapshot = _assistant_get_shared_knowledge(ha_url, token, category="temperature")
        items = snapshot.get("items") if isinstance(snapshot.get("items"), list) else []
        if not items:
            return "I do not have any shared temperature sources saved yet.", "query_answer", "iha_shared_knowledge_list"
        descriptions = [
            f"{item.get('display_name') or item.get('key')} uses {item.get('source_name') or item.get('entity_id')}"
            for item in items
        ]
        if len(descriptions) == 1:
            answer = descriptions[0] + "."
        else:
            answer = "; ".join(descriptions[:-1]) + "; and " + descriptions[-1] + "."
        return "I currently remember that " + answer, "query_answer", "iha_shared_knowledge_list"

    forget_match = re.match(r"^(?:forget|remove|delete|stop using)\s+(?:that\s+)?(.+)$", lowered)
    if forget_match and re.search(r"\b(?:temperature|temp)\b", forget_match.group(1)):
        key, display, _, _ = _assistant_knowledge_key(forget_match.group(1), "temperature")
        try:
            _assistant_forget_shared_knowledge(ha_url, token, key)
            return f"Understood. I forgot the shared source for {display.lower()} on every IHA screen.", "action_done", "iha_shared_knowledge_forget"
        except Exception as exc:
            return f"I could not forget {display.lower()}: {exc}", "error", "iha_shared_knowledge_forget"

    target_text = ""
    source_text = ""
    patterns = (
        r"^(?:remember|learn)(?:\s+that)?\s+(.+?)\s+(?:comes from|is from|should use|uses|is provided by|is)\s+(.+)$",
        r"^(?:use|remember|learn)\s+(.+?)\s+(?:for|as)\s+(?:the\s+)?(.+)$",
    )
    first = re.match(patterns[0], lowered)
    if first:
        target_text, source_text = first.group(1), first.group(2)
    else:
        second = re.match(patterns[1], lowered)
        if second:
            source_text, target_text = second.group(1), second.group(2)
    if not target_text or not source_text:
        return None
    if not re.search(r"\b(?:temperature|temp|outside|outdoor|bedroom|office|living room)\b", target_text):
        return None

    key, display, inside, aliases = _assistant_knowledge_key(target_text, "temperature")
    candidate, ambiguous = _assistant_resolve_temperature_source(ha_url, token, source_text)
    if ambiguous:
        choices = ", ".join(f"{item.get('name')} ({item.get('entityId')})" for item in ambiguous)
        return (
            f"I found more than one possible temperature source: {choices}. Please repeat the command using the exact entity ID.",
            "query_answer",
            "iha_shared_knowledge_ambiguous",
        )
    if not candidate:
        return (
            f"I could not find a Home Assistant temperature entity matching {source_text}. Use its exact entity ID, such as sensor.outside_temperature.",
            "query_answer",
            "iha_shared_knowledge_not_found",
        )
    try:
        saved = _assistant_remember_shared_knowledge(
            ha_url,
            token,
            key=key,
            entity_id=str(candidate.get("entityId") or ""),
            attribute=str(candidate.get("attribute") or ""),
            display_name=display,
            category="temperature",
            inside=inside,
            aliases=aliases,
        )
    except Exception as exc:
        return f"I found the source, but Home Assistant could not save it: {exc}", "error", "iha_shared_knowledge_remember"
    source_name = str(saved.get("source_name") or candidate.get("name") or candidate.get("entityId") or "the selected entity")
    entity_id = str(saved.get("entity_id") or candidate.get("entityId") or "")
    return (
        f"Understood. I will use {source_name}, {entity_id}, for {display.lower()} on every IHA screen.",
        "action_done",
        "iha_shared_knowledge_remember",
    )


def _assistant_join_spoken(parts: list[str]) -> str:
    parts = [str(part).strip().rstrip(".") for part in parts if str(part).strip()]
    if not parts:
        return ""
    if len(parts) == 1:
        return parts[0] + "."
    if len(parts) == 2:
        return parts[0] + ", and " + parts[1] + "."
    return ", ".join(parts[:-1]) + ", and " + parts[-1] + "."


def _assistant_temperature_item_location(item: dict) -> str:
    label = str(item.get("display_name") or item.get("key") or "temperature").strip()
    label = re.sub(r"\s+temperature$", "", label, flags=re.IGNORECASE).strip()
    return label or "the room"


def _assistant_shared_temperature_response(text: str, ha_url: str, token: str) -> tuple[str, str, str] | None:
    """Answer multi-room temperature requests from exact shared HA mappings."""
    normalized = _assistant_normalize_phrase(text)
    if not normalized or not re.search(r"\b(?:temperature|temp|degrees|inside ones)\b", normalized):
        return None
    if re.search(r"\b(?:set|raise|lower|change|turn|switch|make)\b", normalized):
        return None
    shared_scope = any(
        phrase in normalized
        for phrase in (
            "outside", "outdoor", "bedroom", "office", "living room", "inside", "all room",
            "all temperature", "temperatures", "inside ones", "other room",
        )
    )
    if not shared_scope:
        return None
    try:
        snapshot = _assistant_get_shared_knowledge(ha_url, token, category="temperature")
    except Exception as exc:
        return (
            f"Shared household knowledge is not available yet. {exc}",
            "error",
            "iha_shared_temperature_unavailable",
        )
    items = snapshot.get("items") if isinstance(snapshot.get("items"), list) else []
    by_key = {str(item.get("key") or ""): item for item in items if isinstance(item, dict)}
    selected: list[dict] = []
    selected_keys: set[str] = set()

    def add(item: dict | None) -> None:
        if not isinstance(item, dict):
            return
        key = str(item.get("key") or "")
        if key and key not in selected_keys:
            selected_keys.add(key)
            selected.append(item)

    wants_all = "all temperature" in normalized or "all room" in normalized
    wants_inside = any(phrase in normalized for phrase in ("inside", "inside ones", "other room", "all room"))
    wants_outside = any(word in normalized.split() for word in ("outside", "outdoor", "outdoors", "exterior"))
    if wants_outside:
        add(by_key.get("outside_temperature"))
    if wants_all:
        for item in items:
            add(item)
    elif wants_inside:
        for item in items:
            if bool(item.get("inside")):
                add(item)

    for item in items:
        phrases = [
            str(item.get("display_name") or ""),
            str(item.get("key") or "").replace("_", " "),
            *[str(alias) for alias in (item.get("aliases") or [])],
        ]
        if any(_assistant_normalize_phrase(phrase) in normalized for phrase in phrases if _assistant_normalize_phrase(phrase)):
            add(item)

    requested_missing: list[str] = []
    common = {
        "outside": "outside_temperature",
        "bedroom": "bedroom_temperature",
        "office": "office_temperature",
        "living room": "living_room_temperature",
    }
    for phrase, key in common.items():
        if phrase in normalized and key not in by_key:
            requested_missing.append(phrase)
    if wants_outside and "outside_temperature" not in by_key and "outside" not in requested_missing:
        requested_missing.append("outside")

    if not selected:
        if requested_missing:
            missing = _assistant_join_spoken([f"I do not have a saved source for the {name}" for name in requested_missing])
            return missing, "query_answer", "iha_shared_temperature_missing"
        if wants_inside:
            return "I do not have any inside temperature sources saved yet.", "query_answer", "iha_shared_temperature_missing"
        return None

    outside_parts: list[str] = []
    inside_parts: list[str] = []
    unavailable_parts: list[str] = []
    for item in selected:
        location = _assistant_temperature_item_location(item)
        is_inside = bool(item.get("inside"))
        if item.get("available") and item.get("value") is not None:
            value = _assistant_format_temperature(item.get("value"))
            if is_inside:
                inside_parts.append(f"the {location.lower()} is {value} degrees")
            else:
                outside_parts.append(f"The {location.lower()} temperature is {value} degrees")
        else:
            unavailable_parts.append(f"the {location.lower()} temperature is currently unavailable")

    sentences: list[str] = []
    if outside_parts:
        sentences.append(_assistant_join_spoken(outside_parts))
    if inside_parts:
        sentences.append("Inside, " + _assistant_join_spoken(inside_parts))
    if unavailable_parts:
        sentences.append(_assistant_join_spoken(unavailable_parts))
    if requested_missing:
        sentences.append(_assistant_join_spoken([f"I do not have a saved source for the {name}" for name in requested_missing]))
    return " ".join(sentence.strip() for sentence in sentences if sentence.strip()), "query_answer", "iha_shared_temperature"


def _assistant_knowledge_admin_payload() -> dict:
    """Return shared mappings and selectable temperature sources for the portal."""
    ha_url, token = _ha_credentials_from_panel_config()
    if not ha_url or not token:
        return {"ok": False, "error": "Home Assistant URL/token are not configured on this thermostat."}
    try:
        knowledge = _assistant_get_shared_knowledge(ha_url, token, category="temperature")
        profile = _assistant_get_shared_profile(ha_url, token, force=True)
        candidates = _assistant_temperature_entity_candidates(ha_url, token)
        return {"ok": True, "knowledge": knowledge, "profile": profile, "temperatureEntities": candidates}
    except Exception as exc:
        return {"ok": False, "error": str(exc)}


def _assistant_knowledge_admin_update(payload: dict) -> dict:
    """Save or remove a central mapping from the temporary config portal."""
    if not _config_web_portal_active(touch=True):
        return {"ok": False, "error": "The temporary config portal is closed."}
    ha_url, token = _ha_credentials_from_panel_config()
    if not ha_url or not token:
        return {"ok": False, "error": "Home Assistant URL/token are not configured on this thermostat."}
    payload = payload if isinstance(payload, dict) else {}
    action = str(payload.get("action") or "remember").strip().lower()
    try:
        if action == "profile":
            profile_payload = {
                "routing_mode": str(payload.get("routingMode") or "hybrid").strip().lower(),
                "local_agent_id": str(payload.get("localAgentId") or "conversation.home_assistant").strip(),
                "cloud_agent_id": str(payload.get("cloudAgentId") or "").strip(),
                "tts_policy": str(payload.get("ttsPolicy") or "local_only").strip().lower(),
                "local_tts_entity_id": str(payload.get("localTtsEntityId") or "").strip(),
                "address": str(payload.get("address") or "sir").strip(),
                "humor_level": int(payload.get("humorLevel", 1) or 0),
                "use_title": _assistant_bool(payload.get("useTitle"), True),
            }
            profile = _assistant_set_shared_profile(ha_url, token, profile_payload)
            return {
                "ok": True,
                "message": "Shared JARVIS routing and personality saved for every IHA screen.",
                "profile": profile,
                **_assistant_knowledge_admin_payload(),
            }
        if action == "forget":
            key = str(payload.get("key") or "").strip()
            if not key:
                raise ValueError("Select a knowledge entry to remove.")
            result = _assistant_forget_shared_knowledge(ha_url, token, key)
            return {"ok": True, "message": "Shared JARVIS knowledge removed.", "result": result, **_assistant_knowledge_admin_payload()}
        label = str(payload.get("displayName") or payload.get("key") or "").strip()
        entity_id = str(payload.get("entityId") or "").strip()
        if not label or not entity_id:
            raise ValueError("Knowledge name and Home Assistant entity are required.")
        key, display, inferred_inside, aliases = _assistant_knowledge_key(label, "temperature")
        attribute = str(payload.get("attribute") or "").strip()
        inside = _assistant_bool(payload.get("inside"), inferred_inside)
        result = _assistant_remember_shared_knowledge(
            ha_url,
            token,
            key=key,
            entity_id=entity_id,
            attribute=attribute,
            display_name=display,
            category="temperature",
            inside=inside,
            aliases=aliases,
        )
        return {"ok": True, "message": "Shared JARVIS knowledge saved for every IHA screen.", "result": result, **_assistant_knowledge_admin_payload()}
    except Exception as exc:
        return {"ok": False, "error": str(exc)}



def _assistant_process_payload(payload: dict) -> dict:
    if _config_web_portal_active(touch=False):
        return {"ok": False, "haActionsPaused": True, "error": WEB_MAINTENANCE_MESSAGE}
    request_started = time.monotonic()
    thermal_protection = _thermal_protection_status()
    if thermal_protection.get("active"):
        return {
            "ok": False,
            "thermalProtection": thermal_protection,
            "error": "Voice assistant processing is suspended while the unit is overheating.",
        }
    payload = payload if isinstance(payload, dict) else {}
    text = str(payload.get("text") or payload.get("command") or "").strip()
    if not text:
        return {"ok": False, "error": "Enter a command in the text field."}
    if len(text) > 1200:
        return {"ok": False, "error": "Command is too long (maximum 1200 characters)."}
    config = _assistant_config_payload()
    if not config.get("enabled") and not _assistant_bool(payload.get("force"), False):
        return {"ok": False, "error": "The thermostat voice assistant is disabled in the config portal."}
    ha_url, token = _ha_credentials_from_panel_config()
    if not ha_url or not token:
        return {"ok": False, "error": "Home Assistant URL/token are not configured on this thermostat."}
    if not _ASSISTANT_PROCESS_LOCK.acquire(blocking=False):
        return {"ok": False, "busy": True, "error": "JARVIS is already handling another command.", "assistant": _assistant_status_payload().get("assistant")}

    global _ASSISTANT_REQUEST_SEQ
    try:
        with _ASSISTANT_LOCK:
            _ASSISTANT_REQUEST_SEQ += 1
            request_id = _ASSISTANT_REQUEST_SEQ
            previous_conversation_id = str(_ASSISTANT_STATE.get("conversationId") or "").strip()
        shared_profile = _assistant_get_shared_profile(ha_url, token)
        announcement_only = _assistant_bool(payload.get("announcementOnly"), False)
        external_speech = _assistant_bool(payload.get("externalSpeech"), False)
        # Audio is never generated or played by the thermostat backend. Home
        # Assistant's IHA integration owns tts.speak and Sonos playback; this
        # endpoint only processes commands and drives the visual JARVIS overlay.
        speak = False
        fun_mode = False if announcement_only else _assistant_bool(payload.get("funMode"), config.get("funMode", False))
        personality_enabled = False if announcement_only else _assistant_bool(payload.get("playfulReplies"), config.get("playfulReplies", True))
        language = str(payload.get("language") or config.get("language") or "en-US").strip().replace("_", "-")[:16] or "en-US"
        if language.lower() == "en":
            language = "en-US"
        panel_cloud_agent_id = str(payload.get("agentId") or config.get("agentId") or "").strip()
        local_agent_id = str(shared_profile.get("local_agent_id") or "conversation.home_assistant").strip()
        cloud_agent_id = _assistant_resolve_cloud_agent_id(
            ha_url,
            token,
            str(shared_profile.get("cloud_agent_id") or panel_cloud_agent_id).strip(),
        )
        media_player_id = str(payload.get("mediaPlayerId") or config.get("effectiveMediaPlayerId") or "").strip()
        media_baseline: dict[str, object] = {}
        media_baseline_ready = threading.Event()
        if speak and media_player_id:
            # Capture the pre-announcement Sonos state in parallel with the
            # conversation request so playback is not delayed by another HA call.
            def capture_media_baseline() -> None:
                try:
                    media_baseline.update(_assistant_media_snapshot(ha_url, token, media_player_id))
                finally:
                    media_baseline_ready.set()

            threading.Thread(
                target=capture_media_baseline,
                name=f"assistant-media-baseline-{request_id}",
                daemon=True,
            ).start()
        else:
            media_baseline_ready.set()
        configured_tts = str(payload.get("ttsEntityId") or config.get("ttsEntityId") or "").strip()
        external_tts_entity = configured_tts or "tts.home_assistant_cloud"
        local_tts_voice = str(
            payload.get("localTtsVoice") or config.get("localTtsVoice") or ""
        ).strip()[:160]
        local_tts_configured = str(shared_profile.get("local_tts_entity_id") or "").strip()
        tts_policy = str(shared_profile.get("tts_policy") or "local_only").strip().lower()
        tts_mode = str(payload.get("ttsMode") or config.get("ttsMode") or "home_assistant").strip().lower()
        if tts_mode not in {"home_assistant", "openai_direct"}:
            tts_mode = "home_assistant"
        ha_cloud_tts_voice = str(
            payload.get("haCloudTtsVoice") or config.get("haCloudTtsVoice") or "JennyNeural"
        ).strip()[:160] or "JennyNeural"
        tts_voice = str(payload.get("ttsVoice") or config.get("ttsVoice") or "onyx").strip().lower()
        if tts_voice not in OPENAI_TTS_VOICES:
            tts_voice = "onyx"
        private_voice = _assistant_private_voice_config()
        openai_api_key = str(private_voice.get("openAiApiKey") or "").strip()
        openai_model = str(config.get("openAiModel") or private_voice.get("openAiModel") or "gpt-4o-mini-tts").strip()[:80] or "gpt-4o-mini-tts"
        openai_instructions = str(config.get("openAiInstructions") or private_voice.get("openAiInstructions") or JARVIS_TTS_INSTRUCTIONS).strip()[:4096] or JARVIS_TTS_INSTRUCTIONS
        try:
            openai_speed = max(0.25, min(4.0, float(config.get("openAiSpeed", private_voice.get("openAiSpeed", 1.08)) or 1.08)))
        except (TypeError, ValueError):
            openai_speed = 1.08
        try:
            announcement_volume = int(max(1, min(100, round(float(payload.get("announcementVolumePercent", config.get("announcementVolumePercent", 45)) or 45)))))
        except (TypeError, ValueError):
            announcement_volume = int(config.get("announcementVolumePercent") or 45)
        new_conversation = _assistant_bool(payload.get("newConversation"), False)
        conversation_id = str(payload.get("conversationId") or "").strip()
        if not conversation_id and config.get("continueConversation") and not new_conversation:
            conversation_id = previous_conversation_id

        _assistant_set_state(
            "processing",
            requestId=request_id,
            command=text,
            response="",
            spokenResponse="",
            statusText=_assistant_stage_quip("processing", request_id) if fun_mode else "Processing...",
            error="",
            startedAt=int(time.time() * 1000),
            clearAtMonotonic=0.0,
            mediaPlayerId=media_player_id,
            ttsEntityId=external_tts_entity if external_speech else (local_tts_configured or configured_tts),
            speechPlayed=False,
            speechDelegated=external_speech,
        )

        conversation_started = time.monotonic()
        route = "jarvis_announcement" if announcement_only else "local_fast_path"
        selected_agent_id = "announcement.direct" if announcement_only else local_agent_id
        returned_conversation_id = ""
        continue_conversation = False
        error_code = ""
        fallback_reason = ""
        if announcement_only:
            # Automation announcements are already complete spoken copy. Do not
            # send them through Home Assistant Assist or OpenAI, and do not add
            # personality text that would change the supplied message.
            response_text = text
            response_type = "announcement"
        else:
            quick = _assistant_learning_command(text, ha_url, token)
            if quick is None:
                quick = _assistant_local_automation_response(text, ha_url, token)
            if quick is None:
                quick = _assistant_shared_temperature_response(text, ha_url, token)
            if quick is None:
                quick = _assistant_weather_response(text, ha_url, token)
            if quick is None:
                quick = _assistant_home_status_response(text, ha_url, token)
            if quick is None:
                quick = _assistant_local_fast_response(text)
            if quick:
                response_text, response_type, route = quick
            else:
                desired_route = _assistant_route_command(
                    text,
                    shared_profile,
                    has_cloud_conversation=bool(conversation_id),
                )
                selected_agent_id = local_agent_id if desired_route == "local" else cloud_agent_id
                if desired_route == "cloud" and not cloud_agent_id:
                    response_text = (
                        "The OpenAI conversation agent is not configured. "
                        "Save it under Shared Routing and Personality, then try again."
                    )
                    response_type = "error"
                    error_code = "cloud_agent_not_configured"
                    route = "cloud_unavailable"
                else:
                    conversation_payload = {"text": text, "language": language, "agent_id": selected_agent_id}
                    if desired_route == "cloud" and conversation_id:
                        conversation_payload["conversation_id"] = conversation_id
                    raw = _ha_json_request(
                        ha_url,
                        token,
                        "POST",
                        "/api/conversation/process",
                        conversation_payload,
                        timeout=ASSISTANT_HA_TIMEOUT_SECONDS,
                    )
                    response_text, response_type, returned_conversation_id, continue_conversation, error_code = _assistant_extract_response(raw)
                    route = "home_assistant_local" if desired_route == "local" else "cloud_conversation"

                    # Read-only questions and explicitly named automation/script/scene
                    # actions may use the configured OpenAI agent after local Assist
                    # fails. Other device-control commands remain local-only so an LLM
                    # cannot guess a different target.
                    fallback_kind = ""
                    if (
                        desired_route == "local"
                        and str(shared_profile.get("routing_mode") or "hybrid") == "hybrid"
                        and _assistant_local_query_needs_cloud(response_text, response_type, error_code)
                    ):
                        if _assistant_is_weather_query(text) or _assistant_is_read_only_query(text):
                            fallback_kind = "read_only"
                        elif _assistant_is_explicit_automation_action(text):
                            fallback_kind = "automation"
                    if fallback_kind:
                        fallback_reason = error_code or f"unresolved_local_{fallback_kind}"
                        if cloud_agent_id and cloud_agent_id != local_agent_id:
                            selected_agent_id = cloud_agent_id
                            cloud_payload = {"text": text, "language": language, "agent_id": cloud_agent_id}
                            if conversation_id:
                                cloud_payload["conversation_id"] = conversation_id
                            raw = _ha_json_request(
                                ha_url,
                                token,
                                "POST",
                                "/api/conversation/process",
                                cloud_payload,
                                timeout=ASSISTANT_HA_TIMEOUT_SECONDS,
                            )
                            response_text, response_type, returned_conversation_id, continue_conversation, error_code = _assistant_extract_response(raw)
                            route = "cloud_fallback_automation" if fallback_kind == "automation" else "cloud_fallback_read_only"
                        else:
                            response_text = (
                                "The local Home Assistant agent could not match that request, and the OpenAI "
                                "conversation agent is not configured for fallback."
                            )
                            response_type = "error"
                            error_code = "cloud_agent_not_configured"
                            route = "cloud_unavailable"
                    if not response_text:
                        response_text = "Home Assistant completed the request but did not return a spoken response."
        conversation_ms = int((time.monotonic() - conversation_started) * 1000)

        if announcement_only:
            saved_conversation_id = previous_conversation_id
        elif config.get("continueConversation") and _assistant_is_cloud_route(route):
            saved_conversation_id = returned_conversation_id
        elif config.get("continueConversation") and not new_conversation:
            saved_conversation_id = previous_conversation_id
        else:
            saved_conversation_id = ""
        spoken_response = response_text if announcement_only else _assistant_playful_spoken_text(
            response_text,
            request_id,
            personality_enabled,
            response_type,
            shared_profile,
        )
        tts_entity_id = external_tts_entity if external_speech else ""
        tts_path = "home_assistant_native" if external_speech else "none"
        speech_played = False
        speech_error = ""
        speech_result: object = {}

        _assistant_set_state(
            "speaking",
            response=response_text if config.get("showResponseText") else "",
            spokenResponse=spoken_response,
            statusText="Waiting for Home Assistant playback." if external_speech else "Response ready.",
            conversationId=saved_conversation_id,
            mediaPlayerId=media_player_id,
            ttsEntityId=external_tts_entity if external_speech else "",
            speechDelegated=external_speech,
        )
        tts_started = time.monotonic()
        if speak:
            try:
                use_local_tts = tts_policy == "local_only" or (
                    tts_policy == "hybrid" and not _assistant_is_cloud_route(route)
                )
                if use_local_tts:
                    tts_entity_id = _assistant_resolve_local_tts_entity(ha_url, token, local_tts_configured)
                    if tts_entity_id:
                        tts_path = "local"
                        _assistant_set_state("speaking", ttsEntityId=tts_entity_id)
                        speech_result = _assistant_tts_speak(
                            ha_url,
                            token,
                            tts_entity_id,
                            media_player_id,
                            spoken_response,
                            language,
                            announcement_volume,
                            local_tts_voice,
                        )
                    else:
                        if tts_policy == "local_only":
                            raise ValueError(
                                "Local speech is required, but no local Home Assistant TTS entity was found. "
                                "Install Piper or save a local tts.* entity in Shared Routing & Personality."
                            )
                        # Hybrid mode may temporarily use the configured premium
                        # fallback while Piper is being installed. The response
                        # reports this path so the cost is visible in the test UI.
                        use_local_tts = False
                        tts_path = "premium_fallback"
                if not use_local_tts:
                    if tts_mode == "openai_direct":
                        tts_entity_id = "openai.direct"
                        tts_path = "premium_openai"
                        _assistant_set_state("speaking", ttsEntityId=tts_entity_id)
                        speech_result = _assistant_openai_direct_speak(
                            ha_url,
                            token,
                            media_player_id,
                            spoken_response,
                            openai_api_key,
                            tts_voice,
                            openai_instructions,
                            openai_speed,
                            openai_model,
                            announcement_volume,
                        )
                    else:
                        tts_entity_id = _assistant_resolve_tts_entity(ha_url, token, configured_tts)
                        tts_path = "premium_home_assistant"
                        _assistant_set_state("speaking", ttsEntityId=tts_entity_id)
                        home_assistant_voice = (
                            ha_cloud_tts_voice
                            if "home_assistant_cloud" in str(tts_entity_id or "").lower()
                            else ""
                        )
                        speech_result = _assistant_tts_speak(
                            ha_url,
                            token,
                            tts_entity_id,
                            media_player_id,
                            spoken_response,
                            language,
                            announcement_volume,
                            home_assistant_voice,
                        )
                speech_played = True
            except Exception as exc:
                speech_error = str(exc)
        tts_ms = int((time.monotonic() - tts_started) * 1000) if speak else 0
        total_ms = int((time.monotonic() - request_started) * 1000)
        timings = {
            "conversationMs": conversation_ms,
            "ttsRequestMs": tts_ms,
            "totalMs": total_ms,
        }

        response_hold_seconds = max(0.0, float(config.get("responseHoldSeconds", 2.0) or 0.0))
        hold_seconds = _assistant_estimated_hold_seconds(
            spoken_response if speech_played else response_text,
            response_hold_seconds,
        )
        fallback_clear_at = time.monotonic() + hold_seconds
        status_text = "Waiting for Home Assistant playback." if external_speech else "Response ready."
        if speak and speech_error:
            status_text = "The answer is ready, but Sonos/TTS needs configuration."
        state = _assistant_set_state(
            "speaking",
            response=response_text if config.get("showResponseText") else "",
            spokenResponse=spoken_response,
            statusText=status_text,
            error=speech_error,
            ttsEntityId=tts_entity_id or local_tts_configured or configured_tts,
            speechPlayed=speech_played,
            speechDelegated=external_speech,
            clearAtMonotonic=fallback_clear_at,
        )
        if speech_played and media_player_id:
            # The baseline request normally completes while Assist/TTS is working.
            # A very short wait here avoids racing an unusually fast local reply
            # without delaying normal speech startup.
            media_baseline_ready.wait(0.05)
            threading.Thread(
                target=_assistant_watch_media_playback,
                args=(
                    request_id,
                    ha_url,
                    token,
                    media_player_id,
                    dict(media_baseline),
                    response_hold_seconds,
                    fallback_clear_at,
                ),
                name=f"assistant-playback-watch-{request_id}",
                daemon=True,
            ).start()
        return {
            "ok": True,
            "requestId": request_id,
            "command": text,
            "response": response_text,
            "spokenResponse": spoken_response,
            "responseType": response_type,
            "responseErrorCode": error_code,
            "fallbackReason": fallback_reason,
            "route": route,
            "routingMode": shared_profile.get("routing_mode"),
            "conversationId": returned_conversation_id,
            "continueConversation": continue_conversation,
            "agentId": selected_agent_id or "home_assistant/default",
            "localAgentId": local_agent_id,
            "cloudAgentId": cloud_agent_id,
            "mediaPlayerId": media_player_id,
            "ttsEntityId": tts_entity_id or local_tts_configured or configured_tts,
            "ttsMode": "home_assistant" if external_speech or tts_path == "local" else tts_mode,
            "ttsPolicy": tts_policy,
            "ttsPath": tts_path,
            "ttsVoice": (
                ha_cloud_tts_voice
                if external_speech and "home_assistant_cloud" in external_tts_entity.lower()
                else (
                    local_tts_voice
                    if tts_path == "local"
                    else (ha_cloud_tts_voice if "home_assistant_cloud" in str(tts_entity_id or "").lower() else tts_voice)
                )
            ),
            "announcementVolumePercent": announcement_volume,
            "speechPlayed": speech_played,
            "speechDelegated": external_speech,
            "speechRequest": {
                "enabled": bool(config.get("speak", True)),
                "message": spoken_response,
                "ttsEntityId": external_tts_entity,
                "mediaPlayerId": media_player_id,
                "language": language,
                "voice": ha_cloud_tts_voice if "home_assistant_cloud" in external_tts_entity.lower() else "",
                "announcementVolumePercent": announcement_volume,
                "responseHoldSeconds": response_hold_seconds,
            },
            "speechResult": speech_result,
            "speechError": speech_error,
            "timings": timings,
            "assistant": state,
        }
    except Exception as exc:
        with _ASSISTANT_LOCK:
            request_id = int(_ASSISTANT_STATE.get("requestId") or 0)
        state = _assistant_set_state(
            "error",
            statusText="Assistant request failed.",
            error=str(exc),
            response="",
            spokenResponse="",
            speechPlayed=False,
            clearAtMonotonic=time.monotonic() + 10.0,
        )
        return {
            "ok": False,
            "error": str(exc),
            "timings": {"totalMs": int((time.monotonic() - request_started) * 1000)},
            "assistant": state,
        }
    finally:
        _ASSISTANT_PROCESS_LOCK.release()


def _ha_state_cached(ha_url: str, token: str, entity_id: str, ttl: float | None = None) -> dict:
    """Cached direct /api/states/<entity_id> lookup.

    This is used by the local thermostat status/runtime path so a slow Home
    Assistant request cannot make the touchscreen feel sticky every few seconds.
    """
    entity_id = str(entity_id or "").strip()
    if not entity_id:
        return {}
    ha_url = _normalize_ha_url(ha_url)
    token = (token or "").strip()
    if not token:
        raise ValueError("Missing Home Assistant token")
    ttl = HA_ENTITY_STATE_CACHE_TTL_SECONDS if ttl is None else max(0.0, float(ttl))
    cache_key = (ha_url, token, entity_id)
    now = time.monotonic()
    with _HA_ENTITY_STATE_CACHE_LOCK:
        cached = _HA_ENTITY_STATE_CACHE.get(cache_key)
        if cached and now - cached[0] <= ttl:
            return _deepcopy_json(cached[1])
    item = _ha_json_request(ha_url, token, "GET", f"/api/states/{entity_id}")
    if not isinstance(item, dict):
        item = {}
    with _HA_ENTITY_STATE_CACHE_LOCK:
        _HA_ENTITY_STATE_CACHE[cache_key] = (time.monotonic(), _deepcopy_json(item))
    return item


def _invalidate_ha_entity_state_cache(ha_url: str, token: str, entity_ids: list[str] | None = None) -> None:
    try:
        norm_url = _normalize_ha_url(ha_url)
        norm_token = (token or "").strip()
    except ValueError:
        return
    wanted = {str(x or "").strip() for x in (entity_ids or []) if str(x or "").strip()}
    with _HA_ENTITY_STATE_CACHE_LOCK:
        for key in list(_HA_ENTITY_STATE_CACHE.keys()):
            if key[0] == norm_url and key[1] == norm_token and (not wanted or key[2] in wanted):
                _HA_ENTITY_STATE_CACHE.pop(key, None)


def _ha_all_states_cached(ha_url: str, token: str) -> list[dict]:
    """Return HA /api/states with a tiny cache shared by all panel pollers.

    The touchscreen polls several HA-backed widgets. When two widgets poll at
    nearly the same time, this keeps the Pi from asking Home Assistant for the
    full state table repeatedly. Service commands still bypass this cache.
    """
    ha_url = _normalize_ha_url(ha_url)
    token = (token or "").strip()
    if not token:
        raise ValueError("Missing Home Assistant token")

    cache_key = (ha_url, token)
    now = time.monotonic()
    with _HA_STATES_CACHE_LOCK:
        cached = _HA_STATES_CACHE.get(cache_key)
        if cached and now - cached[0] <= HA_STATES_CACHE_TTL_SECONDS:
            return cached[1]

    states = _ha_json_request(ha_url, token, "GET", "/api/states")
    if not isinstance(states, list):
        states = []

    with _HA_STATES_CACHE_LOCK:
        _HA_STATES_CACHE[cache_key] = (time.monotonic(), states)
    return states


def _invalidate_ha_state_cache(ha_url: str, token: str) -> None:
    try:
        cache_key = (_normalize_ha_url(ha_url), (token or "").strip())
    except ValueError:
        return
    with _HA_STATES_CACHE_LOCK:
        _HA_STATES_CACHE.pop(cache_key, None)
    _invalidate_ha_entity_state_cache(ha_url, token)


def _ordered_unique_entity_ids(entity_ids: list[str] | None, domains: set[str] | None = None) -> list[str]:
    wanted: list[str] = []
    seen: set[str] = set()
    for raw in entity_ids or []:
        entity_id = str(raw or "").strip()
        if not entity_id or entity_id in seen or "." not in entity_id:
            continue
        domain = entity_id.split(".", 1)[0]
        if domains and domain not in domains:
            continue
        seen.add(entity_id)
        wanted.append(entity_id)
    return wanted


def _fetch_ha_state_items_for_entities(
    ha_url: str,
    token: str,
    entity_ids: list[str] | None,
    domains: set[str] | None = None,
    all_states_threshold: int = 3,
    use_cache: bool = True,
) -> list[dict]:
    """Fetch selected HA entity states in order with fewer REST calls.

    One or two entities are cheaper as direct /api/states/<entity_id> calls.
    Larger batches use one cached /api/states call, which is much lighter than
    making a dozen separate calls from a wall-mounted Pi.
    """
    wanted = _ordered_unique_entity_ids(entity_ids, domains)
    if not wanted:
        return []

    if len(wanted) < max(2, int(all_states_threshold or 3)):
        items: list[dict] = []
        for entity_id in wanted:
            item = _ha_state_cached(ha_url, token, entity_id) if use_cache else _ha_json_request(ha_url, token, "GET", f"/api/states/{entity_id}")
            if isinstance(item, dict) and item:
                items.append(item)
                if not use_cache:
                    try:
                        cache_key = (_normalize_ha_url(ha_url), (token or "").strip(), entity_id)
                        with _HA_ENTITY_STATE_CACHE_LOCK:
                            _HA_ENTITY_STATE_CACHE[cache_key] = (time.monotonic(), _deepcopy_json(item))
                    except Exception:
                        pass
        return items

    if use_cache:
        states = _ha_all_states_cached(ha_url, token)
    else:
        states = _ha_json_request(ha_url, token, "GET", "/api/states")
        if not isinstance(states, list):
            states = []
        try:
            cache_key = (_normalize_ha_url(ha_url), (token or "").strip())
            with _HA_STATES_CACHE_LOCK:
                _HA_STATES_CACHE[cache_key] = (time.monotonic(), states)
        except Exception:
            pass
    by_id = {str(item.get("entity_id", "")): item for item in states if isinstance(item, dict)}
    return [by_id[entity_id] for entity_id in wanted if entity_id in by_id]


def _normalize_media_player_item(ha_url: str, item: dict) -> dict:
    attrs = item.get("attributes") or {}
    entity_id = str(item.get("entity_id", ""))
    picture = attrs.get("entity_picture") or ""
    if picture and picture.startswith("/"):
        picture = f"{_normalize_ha_url(ha_url)}{picture}"

    source_list = attrs.get("source_list") or []
    if isinstance(source_list, str):
        source_list = [source_list] if source_list.strip() else []
    elif not isinstance(source_list, list):
        source_list = []

    return {
        "entityId": entity_id,
        "name": attrs.get("friendly_name") or entity_id,
        "state": item.get("state") or "unknown",
        "volumeLevel": attrs.get("volume_level"),
        "isVolumeMuted": attrs.get("is_volume_muted"),
        "mediaContentId": attrs.get("media_content_id") or "",
        "mediaContentType": attrs.get("media_content_type") or "",
        "mediaTitle": attrs.get("media_title") or "",
        "mediaArtist": attrs.get("media_artist") or "",
        "mediaAlbum": attrs.get("media_album_name") or attrs.get("media_album") or "",
        "mediaPosition": attrs.get("media_position"),
        "mediaDuration": attrs.get("media_duration"),
        "source": attrs.get("source") or "",
        "sourceList": source_list,
        "groupMembers": [str(value) for value in (attrs.get("group_members") or []) if str(value).startswith("media_player.")],
        "pictureUrl": picture,
        "supportedFeatures": attrs.get("supported_features"),
    }


def _fetch_ha_media_players(ha_url: str, token: str) -> list[dict]:
    ha_url = _normalize_ha_url(ha_url)
    token = (token or "").strip()
    if not token:
        raise ValueError("Missing Home Assistant token")

    req = request.Request(
        f"{ha_url}/api/states",
        headers={
            "Authorization": f"Bearer {token}",
            "Accept": "application/json",
            "User-Agent": "SmartThermostatPanel/0.1",
            "Connection": "close",
        },
        method="GET",
    )
    acquired = _HA_REQUEST_SEMAPHORE.acquire(timeout=HA_REQUEST_TIMEOUT_SECONDS)
    if not acquired:
        raise RuntimeError("Home Assistant requests are backed up; try again in a moment")
    try:
        with request.urlopen(req, timeout=HA_REQUEST_TIMEOUT_SECONDS) as resp:
            raw = resp.read()
    except error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")[:500]
        raise RuntimeError(f"Home Assistant returned HTTP {exc.code}: {body}") from exc
    except error.URLError as exc:
        raise RuntimeError(f"Could not reach Home Assistant: {exc.reason}") from exc
    finally:
        _HA_REQUEST_SEMAPHORE.release()

    states = json.loads(raw.decode("utf-8"))
    players = []
    for item in states:
        entity_id = str(item.get("entity_id", ""))
        if not entity_id.startswith("media_player."):
            continue
        players.append(_normalize_media_player_item(ha_url, item))
    players.sort(key=lambda item: item["name"].lower())
    return players


def _fetch_ha_media_states_for_entities(ha_url: str, token: str, entity_ids: list[str]) -> list[dict]:
    """Fetch selected media player states without pulling every HA entity for one player."""
    wanted = _ordered_unique_entity_ids(entity_ids, {"media_player"})
    if len(wanted) == 1:
        return [_fetch_ha_media_state(ha_url, token, wanted[0])]
    items = _fetch_ha_state_items_for_entities(ha_url, token, wanted, {"media_player"}, all_states_threshold=2)
    players = [_normalize_media_player_item(ha_url, item) for item in items]
    by_id = {item["entityId"]: item for item in players}
    return [by_id[entity_id] for entity_id in wanted if entity_id in by_id]


def _fetch_ha_media_state(ha_url: str, token: str, entity_id: str) -> dict:
    entity_id = (entity_id or "").strip()
    if not entity_id.startswith("media_player."):
        raise ValueError("Entity must be a media_player.* entity")
    item = _ha_json_request(ha_url, token, "GET", f"/api/states/{entity_id}")
    return _normalize_media_player_item(ha_url, item)


def _normalize_generic_entity(item: dict) -> dict:
    attrs = item.get("attributes") or {}
    entity_id = str(item.get("entity_id", ""))
    domain = entity_id.split(".", 1)[0] if "." in entity_id else ""
    payload = {
        "entityId": entity_id,
        "domain": domain,
        "name": attrs.get("friendly_name") or entity_id,
        "state": item.get("state") or "unknown",
        "deviceClass": attrs.get("device_class") or "",
        "icon": attrs.get("icon") or "",
        "supportedFeatures": attrs.get("supported_features"),
        "unitOfMeasurement": attrs.get("unit_of_measurement") or "",
        "currentPosition": attrs.get("current_position"),
        "isClosed": attrs.get("is_closed"),
        "lastChanged": item.get("last_changed"),
        "lastUpdated": item.get("last_updated"),
    }
    if domain in {"number", "input_number"}:
        try:
            payload.update(_normalize_number_control(item))
            payload["domain"] = domain
        except Exception:
            pass
    if domain == "alarm_control_panel":
        payload.update(_normalize_alarm_control_item(item))
    if domain == "light":
        payload.update(_normalize_light_item(item))
    if domain == "media_player":
        payload.update({
            "volumeLevel": attrs.get("volume_level"),
            "source": attrs.get("source") or "",
            "sourceList": attrs.get("source_list") or [],
            "mediaTitle": attrs.get("media_title") or "",
            "mediaArtist": attrs.get("media_artist") or "",
            "mediaAlbum": attrs.get("media_album_name") or attrs.get("media_album") or "",
            "groupMembers": [str(value) for value in (attrs.get("group_members") or []) if str(value).startswith("media_player.")],
        })
        payload["domain"] = domain
    return payload



def _normalize_alarm_control_item(item: dict) -> dict:
    attrs = item.get("attributes") or {}
    entity_id = str(item.get("entity_id", ""))
    return {
        "entityId": entity_id,
        "domain": "alarm_control_panel",
        "name": attrs.get("friendly_name") or entity_id,
        "state": item.get("state") or "unknown",
        "codeFormat": attrs.get("code_format"),
        "changedBy": attrs.get("changed_by"),
        "codeArmRequired": attrs.get("code_arm_required"),
        "armMode": attrs.get("arm_mode"),
        "nextState": attrs.get("next_state"),
        "openSensors": attrs.get("open_sensors"),
        "bypassedSensors": attrs.get("bypassed_sensors"),
        "delay": attrs.get("delay"),
        "lastTriggered": attrs.get("last_triggered"),
        "supportedFeatures": attrs.get("supported_features"),
    }


def _normalize_binary_sensor_item(item: dict) -> dict:
    payload = _normalize_generic_entity(item)
    payload["domain"] = "binary_sensor"
    return payload


def _fetch_ha_binary_sensor_state(ha_url: str, token: str, entity_id: str) -> dict:
    entity_id = (entity_id or "").strip()
    if not entity_id.startswith("binary_sensor."):
        raise ValueError("Entity must be a binary_sensor.* entity")
    item = _ha_json_request(ha_url, token, "GET", f"/api/states/{entity_id}")
    return _normalize_binary_sensor_item(item)


def _fetch_ha_binary_sensor_states_for_entities(ha_url: str, token: str, entity_ids: list[str]) -> list[dict]:
    wanted = _ordered_unique_entity_ids(entity_ids, {"binary_sensor"})
    if len(wanted) == 1:
        return [_fetch_ha_binary_sensor_state(ha_url, token, wanted[0])]
    items = _fetch_ha_state_items_for_entities(ha_url, token, wanted, {"binary_sensor"}, all_states_threshold=2)
    sensors = [_normalize_binary_sensor_item(item) for item in items]
    by_id = {item["entityId"]: item for item in sensors}
    return [by_id[entity_id] for entity_id in wanted if entity_id in by_id]


def _fetch_ha_alarm_state(ha_url: str, token: str, entity_id: str) -> dict:
    entity_id = (entity_id or "").strip()
    if not entity_id.startswith("alarm_control_panel."):
        raise ValueError("Entity must be an alarm_control_panel.* entity")
    item = _ha_json_request(ha_url, token, "GET", f"/api/states/{entity_id}")
    if not isinstance(item, dict) or item.get("entity_id") != entity_id or not item.get("state"):
        raise RuntimeError("Home Assistant did not return the requested alarm state")
    return _normalize_alarm_control_item(item)


def _fetch_ha_alarm_states_for_entities(ha_url: str, token: str, entity_ids: list[str]) -> list[dict]:
    wanted = _ordered_unique_entity_ids(entity_ids, {"alarm_control_panel"})
    if len(wanted) == 1:
        return [_fetch_ha_alarm_state(ha_url, token, wanted[0])]
    items = _fetch_ha_state_items_for_entities(ha_url, token, wanted, {"alarm_control_panel"}, all_states_threshold=2)
    alarms = [_normalize_alarm_control_item(item) for item in items]
    by_id = {item["entityId"]: item for item in alarms}
    return [by_id[entity_id] for entity_id in wanted if entity_id in by_id]


def _audit_alarm_action(event: str, **fields) -> None:
    """Append a small local audit trail without ever recording the alarm code."""
    record = {
        "timestamp": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "event": str(event or "alarm_action"),
    }
    for key, value in fields.items():
        if key.lower() in {"code", "token", "password"}:
            continue
        record[str(key)] = value
    try:
        ALARM_ACTION_AUDIT_FILE.parent.mkdir(parents=True, exist_ok=True)
        line = json.dumps(record, separators=(",", ":"), sort_keys=True)
        with _ALARM_ACTION_AUDIT_LOCK:
            # Keep the appliance log bounded. One megabyte is several thousand
            # alarm events and is enough to distinguish a state refresh from an
            # actual service call without allowing indefinite growth.
            try:
                if ALARM_ACTION_AUDIT_FILE.exists() and ALARM_ACTION_AUDIT_FILE.stat().st_size > 1_000_000:
                    rotated = ALARM_ACTION_AUDIT_FILE.with_suffix(".log.1")
                    try:
                        rotated.unlink(missing_ok=True)
                    except TypeError:
                        if rotated.exists():
                            rotated.unlink()
                    ALARM_ACTION_AUDIT_FILE.replace(rotated)
            except OSError:
                pass
            with ALARM_ACTION_AUDIT_FILE.open("a", encoding="utf-8") as handle:
                handle.write(line + "\n")
    except Exception as exc:
        print(f"Alarm audit write failed: {exc}", flush=True)


def _call_alarm_service(
    ha_url: str,
    token: str,
    entity_id: str,
    action: str,
    code: str | None = None,
    confirmation: dict | None = None,
    source: str = "",
) -> dict:
    _require_ha_actions_available()
    entity_id = (entity_id or "").strip()
    source = str(source or "unknown").strip() or "unknown"
    if not entity_id.startswith("alarm_control_panel."):
        _audit_alarm_action("rejected", entityId=entity_id, action=action, source=source, reason="invalid_entity")
        raise ValueError("Entity must be an alarm_control_panel.* entity")

    service_by_action = {
        "disarm": "alarm_disarm",
        "arm_home": "alarm_arm_home",
        "arm_away": "alarm_arm_away",
        "arm_night": "alarm_arm_night",
    }
    # Never default an absent/malformed request to Disarm. An explicit action is
    # required for every alarm service call.
    action = str(action or "").strip().lower()
    service = service_by_action.get(action)
    if not service:
        _audit_alarm_action("rejected", entityId=entity_id, action=action, source=source, reason="unsupported_action")
        raise ValueError("Unsupported alarm action")

    payload = {"entity_id": entity_id}
    code_value = str(code or "").strip()
    if action == "disarm":
        panel_record = _read_panel_config_record()
        panel_config = panel_record.get("config") if isinstance(panel_record, dict) else {}
        alarm_config = (panel_config or {}).get("alarm") if isinstance(panel_config, dict) else {}
        configured_code = str((alarm_config or {}).get("disarmCode") or "").strip()
        if not configured_code:
            _audit_alarm_action("rejected", entityId=entity_id, action=action, source=source, reason="code_not_configured")
            raise ValueError("Alarm disarm code is not configured")
        if not code_value:
            _audit_alarm_action("rejected", entityId=entity_id, action=action, source=source, reason="code_missing")
            raise ValueError("Alarm disarm code is required")
        if code_value != configured_code:
            _audit_alarm_action("rejected", entityId=entity_id, action=action, source=source, reason="invalid_code")
            raise ValueError("Invalid alarm disarm code")

        confirm = confirmation if isinstance(confirmation, dict) else {}
        method = str(confirm.get("method") or "").strip().lower()
        try:
            confirmed_at = int(confirm.get("confirmedAt") or 0)
        except (TypeError, ValueError):
            confirmed_at = 0
        try:
            digits = int(confirm.get("digits") or 0)
        except (TypeError, ValueError):
            digits = 0
        age_ms = abs(int(time.time() * 1000) - confirmed_at) if confirmed_at else 999_999_999
        if method != "keypad" or confirm.get("explicitSubmit") is not True or digits != 4 or len(code_value) != 4 or age_ms > 15_000:
            _audit_alarm_action(
                "rejected",
                entityId=entity_id,
                action=action,
                source=source,
                reason="fresh_keypad_confirmation_required",
                confirmationMethod=method,
                explicitSubmit=confirm.get("explicitSubmit") is True,
                confirmationAgeMs=age_ms,
                digits=digits,
            )
            raise ValueError("Fresh keypad entry and explicit Disarm confirmation are required")

        # Never issue a disarm based on a stale or unavailable panel state.
        try:
            before = _fetch_ha_alarm_state(ha_url, token, entity_id)
        except Exception:
            _audit_alarm_action("rejected", entityId=entity_id, action=action, source=source, reason="state_verification_failed")
            raise ValueError("Unable to verify live alarm state; no disarm command sent")
        before_state = str(before.get("state") or "unknown").lower()
        if before_state == "disarmed":
            _audit_alarm_action("service_skipped", entityId=entity_id, action=action, source=source, state=before_state, reason="already_disarmed")
            return dict(before, actionVerified=True)
        if not (before_state.startswith("armed_") or before_state in {"armed", "arming", "pending", "triggered"}):
            _audit_alarm_action("rejected", entityId=entity_id, action=action, source=source, reason="state_not_controllable", state=before_state)
            raise ValueError("Alarm state is not controllable; no disarm command sent")
        if abs(int(time.time() * 1000) - confirmed_at) > 15_000:
            _audit_alarm_action("rejected", entityId=entity_id, action=action, source=source, reason="confirmation_expired")
            raise ValueError("Disarm confirmation expired; no disarm command sent")

    if code_value:
        payload["code"] = code_value

    _audit_alarm_action(
        "service_call",
        entityId=entity_id,
        action=action,
        source=source,
        hasCode=bool(code_value),
    )
    try:
        _ha_json_request(ha_url, token, "POST", f"/api/services/alarm_control_panel/{service}", payload)
    except Exception:
        _audit_alarm_action("service_error", entityId=entity_id, action=action, source=source, reason="ha_request_failed_or_timed_out")
        raise
    _invalidate_ha_state_cache(ha_url, token)
    try:
        result = _fetch_ha_alarm_state(ha_url, token, entity_id)
    except Exception:
        result = {"entityId": entity_id, "name": entity_id, "domain": "alarm_control_panel", "state": "unknown"}
    state = str(result.get("state") or "unknown").lower()
    expected = "disarmed" if action == "disarm" else action.replace("arm_", "armed_")
    # Arm may enter an HA-managed exit delay. Never count an unconfirmed
    # disarm or an unknown state as success.
    verified = state == expected or (action != "disarm" and state in {"arming", "pending"})
    result["actionVerified"] = verified
    _audit_alarm_action(
        "service_result",
        entityId=entity_id,
        action=action,
        source=source,
        state=state,
        verified=verified,
    )
    return result


def _fetch_ha_entities(ha_url: str, token: str, domains: list[str] | None = None) -> list[dict]:
    wanted = {str(domain).strip().lower() for domain in (domains or []) if str(domain).strip()}
    states = _ha_json_request(ha_url, token, "GET", "/api/states")
    if not isinstance(states, list):
        return []
    entities = []
    for item in states:
        entity_id = str(item.get("entity_id", ""))
        domain = entity_id.split(".", 1)[0] if "." in entity_id else ""
        if wanted and domain not in wanted:
            continue
        entities.append(_normalize_generic_entity(item))
    entities.sort(key=lambda item: (item.get("domain", ""), str(item.get("name") or item.get("entityId") or "").lower()))
    return entities


def _fetch_ha_entity_state(ha_url: str, token: str, entity_id: str) -> dict:
    """Fetch one Home Assistant entity directly, bypassing panel state caches."""
    entity_id = str(entity_id or "").strip()
    if not entity_id or "." not in entity_id:
        raise ValueError("Entity ID must include a Home Assistant domain")
    item = _ha_json_request(ha_url, token, "GET", f"/api/states/{entity_id}")
    if not isinstance(item, dict) or not item:
        raise RuntimeError("Home Assistant did not return the requested entity state")
    return _normalize_generic_entity(item)



def _fetch_ha_alexa_lockout_devices(ha_url: str, token: str) -> dict:
    """Return physical Alexa devices plus UniFi clients and access controls.

    The panel UI deals only in actual Alexa devices.  UniFi client/device data is
    returned separately so the panel can resolve the matching network-access
    switch automatically and can explain when that control still needs to be
    enabled in Home Assistant.
    """
    template = r"""
{% set ns = namespace(alexa=[], clients=[], controls=[]) %}
{% for entity in integration_entities('alexa_devices') | select('match', '^event[.]') | list %}
  {% set dev = device_id(entity) %}
  {% if dev %}
    {% set identifiers = device_attr(dev, 'identifiers') %}
    {% set serial = (identifiers | default([], true) | list | first | default([]) | last) | default('', true) %}
    {% set dev_name = device_name(dev) | default('', true) %}
    {% set friendly = state_attr(entity, 'friendly_name') | default('', true) %}
    {% set ns.alexa = ns.alexa + [dict(deviceId=dev, eventEntity=entity, serialNumber=serial, name=(dev_name or friendly or entity))] %}
  {% endif %}
{% endfor %}
{% for entity in integration_entities('unifi') | select('match', '^device_tracker[.]') | list %}
  {% set dev = device_id(entity) %}
  {% if dev %}
    {% set dev_name = device_name(dev) | default('', true) %}
    {% set friendly = state_attr(entity, 'friendly_name') | default('', true) %}
    {% set ns.clients = ns.clients + [dict(deviceId=dev, trackerEntity=entity, name=(dev_name or friendly or entity), state=states(entity))] %}
  {% endif %}
{% endfor %}
{% for entity in integration_entities('unifi') | select('match', '^switch[.]') | list %}
  {% set dev = device_id(entity) %}
  {% if dev %}
    {% set dev_entities = device_entities(dev) | list %}
    {% set trackers = dev_entities | select('match', '^device_tracker[.]') | list %}
    {% if trackers | count > 0 %}
      {% set dev_name = device_name(dev) | default('', true) %}
      {% set friendly = state_attr(entity, 'friendly_name') | default('', true) %}
      {% set ns.controls = ns.controls + [dict(entityId=entity, deviceId=dev, name=(dev_name or friendly or entity), state=states(entity))] %}
    {% endif %}
  {% endif %}
{% endfor %}
{{ dict(alexaDevices=ns.alexa, unifiClients=ns.clients, networkControls=ns.controls) | to_json }}
"""
    result = _ha_json_request(
        ha_url,
        token,
        "POST",
        "/api/template",
        {"template": template},
        timeout=max(HA_REQUEST_TIMEOUT_SECONDS, 8.0),
    )
    if isinstance(result, dict) and "alexaDevices" in result:
        payload = result
    elif isinstance(result, dict) and isinstance(result.get("raw"), str):
        try:
            payload = json.loads(result["raw"])
        except json.JSONDecodeError as exc:
            raise RuntimeError("Home Assistant returned an invalid Alexa device list") from exc
    else:
        payload = {}

    alexa_devices = payload.get("alexaDevices") if isinstance(payload, dict) else []
    unifi_clients = payload.get("unifiClients") if isinstance(payload, dict) else []
    network_controls = payload.get("networkControls") if isinstance(payload, dict) else []
    if not isinstance(alexa_devices, list):
        alexa_devices = []
    if not isinstance(unifi_clients, list):
        unifi_clients = []
    if not isinstance(network_controls, list):
        network_controls = []

    # De-duplicate while keeping the Home Assistant device names users recognize.
    clean_alexa: list[dict] = []
    seen_alexa: set[str] = set()
    for item in alexa_devices:
        if not isinstance(item, dict):
            continue
        device_id = str(item.get("deviceId") or "").strip()
        event_entity = str(item.get("eventEntity") or "").strip()
        key = device_id or event_entity
        if not key or key in seen_alexa:
            continue
        seen_alexa.add(key)
        clean_alexa.append({
            "deviceId": device_id,
            "eventEntity": event_entity,
            "serialNumber": str(item.get("serialNumber") or "").strip(),
            "name": str(item.get("name") or event_entity or device_id).strip(),
        })

    clean_clients: list[dict] = []
    seen_clients: set[str] = set()
    for item in unifi_clients:
        if not isinstance(item, dict):
            continue
        device_id = str(item.get("deviceId") or "").strip()
        tracker_entity = str(item.get("trackerEntity") or "").strip()
        key = device_id or tracker_entity
        if not key or key in seen_clients:
            continue
        seen_clients.add(key)
        clean_clients.append({
            "deviceId": device_id,
            "trackerEntity": tracker_entity,
            "name": str(item.get("name") or tracker_entity or device_id).strip(),
            "state": str(item.get("state") or "unknown").strip().lower(),
        })

    clean_controls: list[dict] = []
    seen_controls: set[str] = set()
    for item in network_controls:
        if not isinstance(item, dict):
            continue
        entity_id = str(item.get("entityId") or "").strip()
        if not entity_id.startswith("switch.") or entity_id in seen_controls:
            continue
        seen_controls.add(entity_id)
        clean_controls.append({
            "entityId": entity_id,
            "deviceId": str(item.get("deviceId") or "").strip(),
            "name": str(item.get("name") or entity_id).strip(),
            "state": str(item.get("state") or "unknown").strip().lower(),
        })

    clean_alexa.sort(key=lambda item: str(item.get("name") or "").lower())
    clean_clients.sort(key=lambda item: str(item.get("name") or item.get("trackerEntity") or "").lower())
    clean_controls.sort(key=lambda item: str(item.get("name") or item.get("entityId") or "").lower())
    return {
        "alexaDevices": clean_alexa,
        "unifiClients": clean_clients,
        "networkControls": clean_controls,
    }




IHA_CLIMATE_DISCOVERY_ATTRS = {
    "iha_panel",
    "iha_sync_capable",
    "iha_api_poll_seconds",
    "iha_api_status_source",
    "iha_api_stale_status_seconds",
    "iha_entity_available_from_cache",
    "iha_panel_url",
}


def _sync_peer_entity_id(entry: object) -> str:
    if not isinstance(entry, dict):
        return ""
    entity_id = str(entry.get("entityId") or entry.get("entity_id") or "").strip()
    return entity_id if entity_id.startswith("climate.") else ""


def _normalize_sync_peer_entry(entry: object) -> dict | None:
    if not isinstance(entry, dict):
        return None
    entity_id = _sync_peer_entity_id(entry)
    if not entity_id:
        return None
    name = _preferred_ha_display_name(
        entity_id,
        entry.get("friendlyName"),
        entry.get("friendly_name"),
        entry.get("name"),
    )
    state = str(entry.get("state") or "unknown").strip().lower() or "unknown"
    result = {
        "entityId": entity_id,
        "name": name[:120],
        "friendlyName": name[:120],
        "domain": "climate",
        "state": state[:80],
    }
    for key in (
        "currentTemp",
        "targetTemp",
        "hvacAction",
        "away",
        "doorPauseActive",
        "ihaPanel",
        "syncCapable",
        "serial",
        "panelUrl",
        "arrivingButtonEntityId",
    ):
        if key in entry:
            result[key] = entry.get(key)
    return result


def _normalize_sync_peer_entries(value: object) -> list[dict]:
    if not isinstance(value, list):
        return []
    peers: list[dict] = []
    seen: set[str] = set()
    for raw in value:
        peer = _normalize_sync_peer_entry(raw)
        if not peer:
            continue
        entity_id = peer["entityId"]
        if entity_id in seen:
            continue
        seen.add(entity_id)
        peers.append(peer)
    return peers


def _ha_climate_item_is_iha(item: dict) -> bool:
    attrs = item.get("attributes") if isinstance(item.get("attributes"), dict) else {}
    if any(key in attrs for key in IHA_CLIMATE_DISCOVERY_ATTRS):
        return True
    manufacturer = str(attrs.get("manufacturer") or "").strip().lower()
    model = str(attrs.get("model") or "").strip().lower()
    friendly = str(attrs.get("friendly_name") or "").strip().lower()
    return manufacturer == "iha" or "iha" in model or friendly.startswith("iha ")


def _normalize_sync_climate_item(item: dict, arriving_buttons_by_serial: dict[str, str] | None = None) -> dict | None:
    if not isinstance(item, dict):
        return None
    entity_id = str(item.get("entity_id") or "").strip()
    if not entity_id.startswith("climate."):
        return None
    attrs = item.get("attributes") if isinstance(item.get("attributes"), dict) else {}
    name = _preferred_ha_display_name(entity_id, attrs.get("friendly_name"))
    state = str(item.get("state") or "unknown").strip().lower() or "unknown"
    preset = str(attrs.get("preset_mode") or "").strip().lower()
    away = preset == "away" or bool(attrs.get("target_temperature_locked_by_preset"))
    door_pause_active = bool(attrs.get("door_pause_active"))
    serial = str(attrs.get("iha_serial") or attrs.get("serial") or "").strip()
    result = {
        "entityId": entity_id,
        "name": name[:120],
        "friendlyName": name[:120],
        "domain": "climate",
        "state": state[:80],
        "currentTemp": attrs.get("current_temperature"),
        "targetTemp": attrs.get("temperature"),
        "hvacAction": attrs.get("hvac_action"),
        "away": away,
        "doorPauseActive": door_pause_active,
        "ihaPanel": _ha_climate_item_is_iha(item),
        "syncCapable": _ha_climate_item_is_iha(item),
        "serial": serial,
        "panelUrl": str(
            attrs.get("iha_panel_url")
            or attrs.get("iha_api_base_url")
            or attrs.get("panel_url")
            or ""
        ).strip(),
    }
    if serial and isinstance(arriving_buttons_by_serial, dict):
        button_id = str(arriving_buttons_by_serial.get(serial) or "").strip()
        if button_id.startswith("button."):
            result["arrivingButtonEntityId"] = button_id
    return result


def _ha_iha_action_buttons_by_serial(states: list[dict], action: str) -> dict[str, str]:
    wanted_action = str(action or "").strip().lower()
    result: dict[str, str] = {}
    for item in states if isinstance(states, list) else []:
        if not isinstance(item, dict):
            continue
        entity_id = str(item.get("entity_id") or "").strip()
        if not entity_id.startswith("button."):
            continue
        attrs = item.get("attributes") if isinstance(item.get("attributes"), dict) else {}
        item_action = str(attrs.get("iha_action") or "").strip().lower()
        serial = str(attrs.get("iha_serial") or attrs.get("serial") or "").strip()
        if item_action == wanted_action and serial:
            result[serial] = entity_id
    return result


def _fetch_ha_sync_thermostats(ha_url: str, token: str, saved: list[dict] | None = None, local_name: str = "") -> list[dict]:
    """Return IHA thermostat climate entities visible to Home Assistant.

    Discovery intentionally uses Home Assistant as the bus.  That avoids opening
    LAN scanning/mDNS behavior on the Raspberry Pi and lets Home Assistant keep
    owning IP changes, authentication and stale/unavailable handling.
    """
    saved_by_id = {peer["entityId"]: peer for peer in _normalize_sync_peer_entries(saved or [])}
    states = _ha_json_request(ha_url, token, "GET", "/api/states")
    if not isinstance(states, list):
        states = []
    arriving_buttons_by_serial = _ha_iha_action_buttons_by_serial(states, "arriving-sync-receiver")

    local_key = str(local_name or "").strip().casefold()
    by_id: dict[str, dict] = {}
    for item in states:
        if not isinstance(item, dict):
            continue
        entity_id = str(item.get("entity_id") or "")
        if not entity_id.startswith("climate."):
            continue
        is_saved = entity_id in saved_by_id
        if not is_saved and not _ha_climate_item_is_iha(item):
            continue
        peer = _normalize_sync_climate_item(item, arriving_buttons_by_serial)
        if not peer:
            continue
        # Hide the current wall panel when HA exposes it with the same friendly
        # name.  If names do not match, keep it visible rather than accidentally
        # hiding a different thermostat.
        if local_key and str(peer.get("name") or "").strip().casefold() == local_key and entity_id not in saved_by_id:
            continue
        peer["selected"] = entity_id in saved_by_id
        by_id[entity_id] = peer

    # Keep previously selected peers visible even if HA is briefly unavailable or
    # the peer has not yet been updated to expose the newer IHA sync markers.
    for entity_id, saved_peer in saved_by_id.items():
        by_id.setdefault(entity_id, saved_peer | {"selected": True})

    peers = list(by_id.values())
    peers.sort(key=lambda item: (not bool(item.get("selected")), str(item.get("name") or item.get("entityId") or "").lower()))
    return peers


def _sync_hvac_mode_for_ha(mode: object) -> str:
    value = str(mode or "").strip().lower()
    if value.startswith("hvacmode."):
        value = value.split(".", 1)[1]
    if value in {"auto", "heat_cool"}:
        return "heat_cool"
    return value if value in {"off", "heat", "cool"} else ""


def _sync_target_temperature(value: object) -> int | None:
    try:
        return int(max(45, min(95, round(float(value)))))
    except (TypeError, ValueError):
        return None


def _sync_preset_mode_for_ha(value: object) -> str:
    # Away and Return Home are deliberately local to each thermostat. Arriving
    # is the only preset that the temporary Sync button may propagate.
    preset = str(value or "").strip().lower()
    return "arriving" if preset == "arriving" else ""


def _normalize_sync_panel_url(value: object) -> str:
    """Return a safe panel API base URL discovered through Home Assistant."""
    raw = str(value or "").strip().rstrip("/")
    if not raw:
        return ""
    try:
        parsed = urlparse(raw if "://" in raw else f"http://{raw}")
        scheme = str(parsed.scheme or "http").lower()
        if scheme not in {"http", "https"} or not parsed.hostname:
            return ""
        host = parsed.hostname
        if ":" in host and not host.startswith("["):
            host = f"[{host}]"
        port = parsed.port
        if port is None:
            port = 443 if scheme == "https" else 8080
        return f"{scheme}://{host}:{int(port)}"
    except (TypeError, ValueError):
        return ""


def _call_direct_iha_peer(
    panel_url: str,
    *,
    mode: object = None,
    target_temp: object = None,
    preset_mode: object = None,
) -> dict:
    """Deliver one Sync command directly to the destination IHA panel.

    Home Assistant supplies the destination's current address through the IHA
    climate attributes, but the actual command goes to the panel API. This avoids
    entity-id rename problems and HA service calls that return successfully while
    the destination never receives an Arriving or temperature command.
    """
    _require_ha_actions_available()
    base_url = _normalize_sync_panel_url(panel_url)
    if not base_url:
        raise ValueError("Destination thermostat does not expose a valid panel URL")

    hvac_mode = _sync_hvac_mode_for_ha(mode)
    target = _sync_target_temperature(target_temp)
    preset = _sync_preset_mode_for_ha(preset_mode)
    command: dict[str, object] = {
        "commandSource": "peer-sync",
        "source": "peer-sync",
    }
    if preset == "arriving":
        command.update({
            "preset_mode": "arriving",
            "away": False,
            "presetChangeSource": "peer-sync",
        })
    if hvac_mode:
        command.update({"mode": hvac_mode, "modeChangeSource": "peer-sync"})
    if target is not None:
        command.update({
            "targetTemp": target,
            "lastComfortTarget": target,
            "targetChangeSource": "peer-sync",
        })
    if len(command) <= 2:
        raise ValueError("Nothing to sync")

    data = json.dumps(command).encode("utf-8")
    req = request.Request(
        f"{base_url}/api/thermostat/control",
        data=data,
        headers={
            "Accept": "application/json",
            "Content-Type": "application/json",
            "User-Agent": "SmartThermostatPeerSync/1.0",
            "Connection": "close",
        },
        method="POST",
    )
    try:
        _require_ha_actions_available()
        with request.urlopen(req, timeout=max(2.0, HA_REQUEST_TIMEOUT_SECONDS)) as resp:
            raw = resp.read()
    except error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")[:500]
        raise RuntimeError(f"Destination panel returned HTTP {exc.code}: {body}") from exc
    except error.URLError as exc:
        raise RuntimeError(f"Could not reach destination panel {base_url}: {exc.reason}") from exc

    if not raw:
        return {"ok": True}
    try:
        result = json.loads(raw.decode("utf-8"))
    except json.JSONDecodeError as exc:
        raise RuntimeError("Destination panel returned invalid JSON") from exc
    if not isinstance(result, dict):
        raise RuntimeError("Destination panel returned a non-object response")
    if result.get("ok", True) is False:
        raise RuntimeError(str(result.get("error") or "Destination panel rejected the Sync command"))
    return result


def _call_ha_sync_thermostat_services(
    ha_url: str,
    token: str,
    entity_ids: list[str],
    *,
    mode: object = None,
    target_temp: object = None,
    preset_mode: object = None,
    peer_metadata: list[dict] | None = None,
) -> dict:
    """Synchronize selected thermostats, preferring direct IHA panel delivery.

    HA remains the discovery directory and compatibility fallback. Updated IHA
    climate entities expose ``iha_panel_url`` so the source panel can address the
    destination directly and receive a real HTTP success/failure response.
    """
    if _config_web_portal_active(touch=False):
        return {"ok": False, "error": WEB_MAINTENANCE_MESSAGE,
                "haActionsPaused": True, "synced": [], "skipped": [], "errors": [], "count": 0}
    # Recheck at delivery in case Kid Mode began after Sync was armed.
    if _read_thermostat_record()["thermostat"].get("kidMode"):
        return {"ok": False, "error": "Kid Mode blocks outgoing Sync",
                "synced": [], "skipped": [], "errors": [], "count": 0}
    wanted = _ordered_unique_entity_ids(entity_ids, {"climate"})
    if not wanted:
        return {"ok": True, "synced": [], "skipped": [], "errors": [], "count": 0}

    hvac_mode = _sync_hvac_mode_for_ha(mode)
    target = _sync_target_temperature(target_temp)
    preset = _sync_preset_mode_for_ha(preset_mode)
    if not hvac_mode and target is None and not preset:
        return {"ok": False, "error": "Nothing to sync", "synced": [], "skipped": [], "errors": []}

    saved_by_id = {
        peer["entityId"]: peer
        for peer in _normalize_sync_peer_entries(peer_metadata or [])
        if peer.get("entityId") in wanted
    }

    all_states: list[dict] = []
    ha_state_error = ""
    try:
        state_result = _ha_json_request(ha_url, token, "GET", "/api/states")
        if isinstance(state_result, list):
            all_states = [item for item in state_result if isinstance(item, dict)]
        else:
            ha_state_error = "Home Assistant returned an invalid state list"
    except Exception as exc:  # Direct delivery can still work from saved panel URLs.
        ha_state_error = str(exc)

    state_by_id = {
        str(item.get("entity_id") or ""): item
        for item in all_states
        if str(item.get("entity_id") or "") in wanted
    }
    arriving_buttons_by_serial = _ha_iha_action_buttons_by_serial(all_states, "arriving-sync-receiver")

    errors: list[dict] = []
    skipped: list[dict] = []
    successful: set[str] = set()
    direct_transports: list[str] = []
    fallback_transports: list[str] = []
    direct_failures: dict[str, str] = {}

    arriving_button_by_climate: dict[str, str] = {}
    arriving_preset_fallback_targets: list[str] = []
    mode_targets: list[str] = []
    temp_targets: list[str] = []

    for entity_id in wanted:
        item = state_by_id.get(entity_id)
        saved = saved_by_id.get(entity_id, {})
        attrs = item.get("attributes") if isinstance(item, dict) and isinstance(item.get("attributes"), dict) else {}
        friendly = attrs.get("friendly_name") or saved.get("name") or saved.get("friendlyName") or entity_id
        serial = str(attrs.get("iha_serial") or attrs.get("serial") or saved.get("serial") or "").strip()
        panel_url = _normalize_sync_panel_url(
            attrs.get("iha_panel_url")
            or attrs.get("iha_api_base_url")
            or attrs.get("panel_url")
            or saved.get("panelUrl")
            or saved.get("panel_url")
        )
        is_iha = bool(panel_url) or bool(saved.get("syncCapable") or saved.get("ihaPanel"))
        if isinstance(item, dict):
            is_iha = is_iha or _ha_climate_item_is_iha(item)

        current_preset = str(attrs.get("preset_mode") or "").strip().lower()
        is_away = current_preset == "away" or bool(attrs.get("target_temperature_locked_by_preset")) or bool(saved.get("away"))
        door_pause_active = bool(attrs.get("door_pause_active")) or bool(saved.get("doorPauseActive"))

        entity_target = target
        if target is not None:
            if is_away and preset != "arriving":
                skipped.append({"entityId": entity_id, "name": friendly, "reason": "away-target"})
                entity_target = None
            elif door_pause_active:
                skipped.append({"entityId": entity_id, "name": friendly, "reason": "door-pause-target"})
                entity_target = None

        has_entity_action = bool(preset or hvac_mode or entity_target is not None)
        if not has_entity_action:
            continue

        # New IHA entities use a real panel-to-panel request. A saved URL also lets
        # Sync continue during a transient HA outage after discovery has succeeded.
        if is_iha and panel_url:
            try:
                _call_direct_iha_peer(
                    panel_url,
                    mode=hvac_mode,
                    target_temp=entity_target,
                    preset_mode=preset,
                )
                successful.add(entity_id)
                direct_transports.append(entity_id)
                continue
            except Exception as exc:
                direct_failures[entity_id] = str(exc)

        # HA fallback requires the selected climate entity to exist in the current
        # state table. Do not report a stale/missing entity as successfully synced.
        if not isinstance(item, dict):
            detail = direct_failures.get(entity_id)
            if not detail:
                detail = "Selected climate entity was not found in Home Assistant"
                if ha_state_error:
                    detail += f" ({ha_state_error})"
            errors.append({"entityId": entity_id, "name": friendly, "action": "resolve", "error": detail})
            continue

        if preset:
            receiver_button = str(arriving_buttons_by_serial.get(serial) or "").strip() if serial else ""
            if preset == "arriving" and receiver_button.startswith("button."):
                arriving_button_by_climate[entity_id] = receiver_button
            else:
                arriving_preset_fallback_targets.append(entity_id)
        if hvac_mode:
            mode_targets.append(entity_id)
        if entity_target is not None:
            temp_targets.append(entity_id)

    def service_error(entity_list: list[str], action: str, exc: Exception) -> None:
        for entity_id in entity_list:
            direct_detail = direct_failures.get(entity_id)
            detail = str(exc)
            if direct_detail:
                detail = f"Direct delivery failed: {direct_detail}; Home Assistant fallback failed: {detail}"
            errors.append({"entityId": entity_id, "action": action, "error": detail})

    if preset == "arriving" and arriving_button_by_climate:
        climate_ids = sorted(arriving_button_by_climate)
        try:
            _ha_json_request(
                ha_url,
                token,
                "POST",
                "/api/services/button/press",
                {"entity_id": sorted(set(arriving_button_by_climate.values()))},
            )
            successful.update(climate_ids)
            fallback_transports.extend(climate_ids)
        except Exception as exc:
            service_error(climate_ids, "arriving", exc)

    if preset and arriving_preset_fallback_targets:
        try:
            _ha_json_request(
                ha_url,
                token,
                "POST",
                "/api/services/climate/set_preset_mode",
                {"entity_id": arriving_preset_fallback_targets, "preset_mode": preset},
            )
            successful.update(arriving_preset_fallback_targets)
            fallback_transports.extend(arriving_preset_fallback_targets)
        except Exception as exc:
            service_error(arriving_preset_fallback_targets, "preset", exc)

    if hvac_mode and mode_targets:
        try:
            _ha_json_request(
                ha_url,
                token,
                "POST",
                "/api/services/climate/set_hvac_mode",
                {"entity_id": mode_targets, "hvac_mode": hvac_mode},
            )
            successful.update(mode_targets)
            fallback_transports.extend(mode_targets)
        except Exception as exc:
            service_error(mode_targets, "mode", exc)

    if target is not None and temp_targets:
        try:
            _ha_json_request(
                ha_url,
                token,
                "POST",
                "/api/services/climate/set_temperature",
                {"entity_id": temp_targets, "temperature": target},
            )
            successful.update(temp_targets)
            fallback_transports.extend(temp_targets)
        except Exception as exc:
            service_error(temp_targets, "temperature", exc)

    if arriving_button_by_climate or arriving_preset_fallback_targets or mode_targets or temp_targets:
        _invalidate_ha_state_cache(ha_url, token)

    synced_ids = sorted(successful)
    return {
        "ok": not bool(errors),
        "synced": synced_ids,
        "skipped": skipped,
        "errors": errors,
        "count": len(synced_ids),
        "mode": hvac_mode,
        "targetTemp": target,
        "presetMode": preset,
        "direct": sorted(set(direct_transports)),
        "homeAssistantFallback": sorted(set(fallback_transports)),
    }


def _sync_panel_context() -> dict:
    record = _read_panel_config_record()
    config = record.get("config") if isinstance(record, dict) else {}
    config = config if isinstance(config, dict) else {}
    integrations = config.get("integrations") if isinstance(config.get("integrations"), dict) else {}
    ha = integrations.get("homeAssistant") if isinstance(integrations.get("homeAssistant"), dict) else {}
    peers = _normalize_sync_peer_entries(ha.get("syncThermostatEntities") or [])
    return {
        "url": str(ha.get("url") or "").strip(),
        "token": str(ha.get("token") or "").strip(),
        "peers": peers,
        "entityIds": [peer.get("entityId") for peer in peers if peer.get("entityId")],
    }


def _sync_status_payload() -> dict:
    global _SYNC_ARMED_UNTIL, _SYNC_ARM_SOURCE
    context = _sync_panel_context()
    now = time.monotonic()
    with _SYNC_ARM_LOCK:
        active = bool(context.get("entityIds")) and now < float(_SYNC_ARMED_UNTIL or 0.0)
        if not active:
            _SYNC_ARMED_UNTIL = 0.0
            _SYNC_ARM_SOURCE = ""
        remaining = max(0, int(round(_SYNC_ARMED_UNTIL - now))) if active else 0
        source = _SYNC_ARM_SOURCE if active else ""
        last_result = _deepcopy_json(_SYNC_LAST_RESULT) if isinstance(_SYNC_LAST_RESULT, dict) else {}
    return {
        "ok": True,
        "active": active,
        "armed": active,
        "remainingSeconds": remaining,
        "durationSeconds": int(round(SYNC_ARM_DURATION_SECONDS)),
        "source": source,
        "configuredCount": len(context.get("entityIds") or []),
        "lastResult": last_result,
    }


def _set_sync_arm(payload: dict | None = None) -> dict:
    global _SYNC_ARMED_UNTIL, _SYNC_ARM_SOURCE, _SYNC_LAST_REQUEST_SIGNATURE, _SYNC_LAST_REQUEST_AT
    request_payload = payload if isinstance(payload, dict) else {}
    context = _sync_panel_context()
    if not context.get("entityIds"):
        result = _sync_status_payload()
        result.update({"ok": False, "error": "No Sync thermostats are configured on this panel."})
        return result

    action = str(request_payload.get("action") or "arm").strip().lower()
    source = str(request_payload.get("source") or "home-assistant").strip().lower()[:40] or "home-assistant"
    try:
        duration = float(request_payload.get("durationSeconds", SYNC_ARM_DURATION_SECONDS) or SYNC_ARM_DURATION_SECONDS)
    except (TypeError, ValueError):
        duration = SYNC_ARM_DURATION_SECONDS
    duration = max(5.0, min(120.0, duration))

    with _CONFIG_WEB_PORTAL_LOCK, _SYNC_ARM_LOCK:
        if _config_web_portal_active(touch=False):
            return {"ok": False, "active": False, "armed": False, "haActionsPaused": True,
                    "remainingSeconds": 0, "error": WEB_MAINTENANCE_MESSAGE}
        currently_active = time.monotonic() < float(_SYNC_ARMED_UNTIL or 0.0)
        if action in {"off", "disable", "disarm", "cancel"} or (action == "toggle" and currently_active):
            _SYNC_ARMED_UNTIL = 0.0
            _SYNC_ARM_SOURCE = ""
            _SYNC_LAST_REQUEST_SIGNATURE = ""
            _SYNC_LAST_REQUEST_AT = 0.0
        else:
            if not currently_active:
                _SYNC_LAST_REQUEST_SIGNATURE = ""
                _SYNC_LAST_REQUEST_AT = 0.0
            _SYNC_ARMED_UNTIL = time.monotonic() + duration
            _SYNC_ARM_SOURCE = source
    return _sync_status_payload()


def _sync_changes_from_control_payload(payload: dict, accepted: dict | None = None) -> dict:
    incoming = payload.get("thermostat", payload) if isinstance(payload, dict) else {}
    if not isinstance(incoming, dict):
        return {}
    sources = {
        str(incoming.get(key) or "").strip().lower()
        for key in (
            "commandSource",
            "source",
            "modeChangeSource",
            "targetChangeSource",
            "presetChangeSource",
        )
    }
    if any(source in {"peer-sync", "sync-receiver", "thermostat-sync"} for source in sources):
        return {}

    changes: dict[str, object] = {}
    mode_raw = incoming.get("mode", incoming.get("hvac_mode", incoming.get("hvacMode")))
    mode = _sync_hvac_mode_for_ha(mode_raw)
    if mode in {"off", "heat", "cool"}:
        changes["mode"] = mode

    preset = _sync_preset_mode_for_ha(incoming.get("preset_mode", incoming.get("presetMode", incoming.get("preset"))))
    if not preset:
        override = incoming.get("presenceHomeOverride", incoming.get("presence_home_override"))
        if isinstance(override, dict) and str(override.get("reason") or "").strip().lower() == "arriving":
            preset = "arriving"
    if preset == "arriving":
        changes["presetMode"] = "arriving"

    target = None
    for key in ("targetTemp", "target_temperature", "temperature", "targetTemperature"):
        if key in incoming:
            target = _sync_target_temperature(incoming.get(key))
            break
    accepted_state = accepted if isinstance(accepted, dict) else {}
    if target is not None and not bool(accepted_state.get("away")):
        changes["targetTemp"] = target
    return changes


def _schedule_armed_thermostat_sync(changes: dict) -> dict:
    """Queue one peer Sync operation while the shared window is armed.

    Both the thermostat control endpoint and explicit UI/HA dispatch path observe
    the same command. Suppress the duplicate copy for a brief interval so every
    user action reaches each destination exactly once.
    """
    global _SYNC_LAST_RESULT, _SYNC_LAST_REQUEST_SIGNATURE, _SYNC_LAST_REQUEST_AT
    if _config_web_portal_active(touch=False):
        return {"ok": False, "queued": False, "active": False,
                "haActionsPaused": True, "error": WEB_MAINTENANCE_MESSAGE}
    status = _sync_status_payload()
    if not isinstance(changes, dict) or not changes:
        return {"ok": False, "queued": False, "active": bool(status.get("active")), "error": "Nothing to sync"}
    if not status.get("active"):
        return {"ok": True, "queued": False, "active": False, "reason": "sync-not-armed"}

    if _read_thermostat_record()["thermostat"].get("kidMode"):
        return {"ok": True, "queued": False, "active": True, "reason": "kid-mode"}

    payload: dict[str, object] = {}
    mode = _sync_hvac_mode_for_ha(changes.get("mode", changes.get("hvacMode", changes.get("hvac_mode"))))
    if mode:
        payload["mode"] = mode
    preset = _sync_preset_mode_for_ha(changes.get("presetMode", changes.get("preset_mode", changes.get("preset"))))
    if preset:
        payload["presetMode"] = preset
    target = None
    for key in ("targetTemp", "target_temperature", "temperature", "targetTemperature"):
        if key in changes:
            target = _sync_target_temperature(changes.get(key))
            break
    if target is not None:
        payload["targetTemp"] = target
    if not payload:
        return {"ok": False, "queued": False, "active": True, "error": "Nothing to sync"}

    context = _sync_panel_context()
    if not context.get("entityIds"):
        result = {
            "ok": False,
            "queued": False,
            "active": True,
            "error": "Sync is armed, but no peer thermostats are configured.",
            "at": int(time.time() * 1000),
        }
        with _SYNC_ARM_LOCK:
            _SYNC_LAST_RESULT = result
        return result

    # A direct panel URL can carry Sync through a temporary HA outage. If none of
    # the selected peers has one yet, HA credentials remain required for discovery
    # and the compatibility service fallback.
    peers = list(context.get("peers") or [])
    has_saved_direct_peer = any(_normalize_sync_panel_url(peer.get("panelUrl")) for peer in peers if isinstance(peer, dict))
    if (not context.get("url") or not context.get("token")) and not has_saved_direct_peer:
        result = {
            "ok": False,
            "queued": False,
            "active": True,
            "error": "Sync is armed, but Home Assistant connection details are missing.",
            "at": int(time.time() * 1000),
        }
        with _SYNC_ARM_LOCK:
            _SYNC_LAST_RESULT = result
        return result

    signature = json.dumps(payload, sort_keys=True, separators=(",", ":"))
    now = time.monotonic()
    with _SYNC_ARM_LOCK:
        if signature == _SYNC_LAST_REQUEST_SIGNATURE and now - float(_SYNC_LAST_REQUEST_AT or 0.0) <= 1.5:
            return {
                "ok": True,
                "queued": False,
                "active": True,
                "reason": "duplicate-suppressed",
                "configuredCount": len(context.get("entityIds") or []),
                "requested": payload,
            }
        _SYNC_LAST_REQUEST_SIGNATURE = signature
        _SYNC_LAST_REQUEST_AT = now

    context_snapshot = {
        "url": str(context.get("url") or ""),
        "token": str(context.get("token") or ""),
        "entityIds": list(context.get("entityIds") or []),
        "peers": _deepcopy_json(peers),
    }

    def _worker() -> None:
        global _SYNC_LAST_RESULT
        try:
            result = _call_ha_sync_thermostat_services(
                context_snapshot["url"],
                context_snapshot["token"],
                context_snapshot["entityIds"],
                mode=payload.get("mode"),
                target_temp=payload.get("targetTemp"),
                preset_mode=payload.get("presetMode"),
                peer_metadata=context_snapshot["peers"],
            )
        except Exception as exc:  # noqa: BLE001 - sync must never block local HVAC control
            result = {"ok": False, "error": str(exc), "synced": [], "errors": [{"error": str(exc)}]}
        result = dict(result or {})
        result["at"] = int(time.time() * 1000)
        result["requested"] = dict(payload)
        with _SYNC_ARM_LOCK:
            _SYNC_LAST_RESULT = result

    threading.Thread(target=_worker, name="thermostat-peer-sync", daemon=True).start()
    return {
        "ok": True,
        "queued": True,
        "active": True,
        "configuredCount": len(context_snapshot["entityIds"]),
        "requested": payload,
    }


def _normalize_weather_item(item: dict) -> dict:
    attrs = item.get("attributes") or {}
    entity_id = str(item.get("entity_id", ""))

    def optional_number(raw: object, minimum: float, maximum: float) -> float | None:
        if raw is None or raw == "":
            return None
        try:
            value = float(raw)
        except (TypeError, ValueError):
            return None
        return min(max(value, minimum), maximum)

    temperature = optional_number(attrs.get("temperature"), -100, 180)
    wind_speed = optional_number(attrs.get("wind_speed"), 0, 250)
    temp_unit = str(attrs.get("temperature_unit") or attrs.get("unit_of_measurement") or "°F").strip() or "°F"
    wind_unit = str(attrs.get("wind_speed_unit") or "mph").strip() or "mph"

    # The wall panel and thermostat logic are Fahrenheit based. HA weather.home
    # normally follows the HA unit system, but convert if a Celsius weather entity
    # is ever selected so auto-switch targets stay consistent.
    if temperature is not None and temp_unit.lower() in {"°c", "c", "celsius"}:
        temperature = (temperature * 9 / 5) + 32
        temp_unit = "°F"

    return {
        "entityId": entity_id,
        "name": attrs.get("friendly_name") or entity_id,
        "state": item.get("state") or "unknown",
        "temperature": temperature,
        "temperatureUnit": temp_unit,
        "windSpeed": wind_speed,
        "windSpeedUnit": wind_unit,
        "humidity": attrs.get("humidity"),
        "pressure": attrs.get("pressure"),
        "pressureUnit": attrs.get("pressure_unit"),
        "windBearing": attrs.get("wind_bearing"),
        "lastChanged": item.get("last_changed") or "",
        "lastUpdated": item.get("last_updated") or "",
    }


def _fetch_ha_weather_state(ha_url: str, token: str, entity_id: str = "weather.home") -> dict:
    entity_id = (entity_id or "weather.home").strip() or "weather.home"
    if not entity_id.startswith("weather."):
        raise ValueError("Entity must be a weather.* entity")
    item = _ha_json_request(ha_url, token, "GET", f"/api/states/{entity_id}")
    if not isinstance(item, dict):
        raise RuntimeError("Home Assistant did not return a weather state")
    return _normalize_weather_item(item)


def _audio_control_entity_id(controls: dict, kind: str) -> str:
    value = (controls or {}).get(kind)
    if kind == "music_surround" and not value:
        value = (controls or {}).get("musicSurround")
    if isinstance(value, dict):
        return str(value.get("entityId") or value.get("entity_id") or "").strip()
    return str(value or "").strip()


def _fetch_ha_switch_control_states(ha_url: str, token: str, controls: dict) -> dict:
    kinds = ("subwoofer", "surround", "projector")
    entity_by_kind = {kind: _audio_control_entity_id(controls, kind) for kind in kinds}
    wanted = [
        entity_id for entity_id in entity_by_kind.values()
        if entity_id.startswith("switch.") or entity_id.startswith("input_boolean.")
    ]
    items = _fetch_ha_state_items_for_entities(ha_url, token, wanted, {"switch", "input_boolean"}, all_states_threshold=2)
    by_id = {str(item.get("entity_id", "")): item for item in items}
    refreshed: dict[str, dict | None] = {}
    for kind in kinds:
        entity_id = entity_by_kind[kind]
        item = by_id.get(entity_id)
        refreshed[kind] = _normalize_generic_entity(item) if item else None
    return refreshed


def _external_hvac_entity_required_on(entity_id: str) -> tuple[bool, str]:
    """Return whether the *current persisted thermostat decision* owns entity ON.

    This is the final arbitration point for HA-controlled HVAC equipment.  It is
    intentionally based on the current thermostat record rather than a caller's
    possibly stale snapshot, so concurrent backend paths cannot momentarily turn
    off an external compressor/fan that the live thermostat still requires.
    """
    entity_id = str(entity_id or "").strip()
    if not entity_id:
        return False, ""
    try:
        thermostat = _merge_thermostat_state(_read_thermostat_record().get("thermostat") or {})
        outputs = _thermostat_outputs(thermostat)
    except Exception as exc:
        # Fail open here: inability to calculate thermostat state must not make
        # unrelated HA controls unusable. The HVAC loop will still reassert.
        print(f"HVAC ownership check failed entity={entity_id}: {exc}", flush=True)
        return False, ""

    for kind in ("heat", "cool", "fan"):
        if _equipment_control_mode(thermostat, kind) != "external":
            continue
        entry = _external_air_entity_for_kind(thermostat, kind)
        configured_id = str((entry or {}).get("entityId") or "").strip()
        if configured_id == entity_id and bool(outputs.get(kind)):
            return True, kind
    return False, ""


def _block_external_hvac_off_if_owned(entity_id: str, action: str, source: str) -> bool:
    """Block OFF/toggle commands that conflict with the current HVAC decision."""
    normalized_action = str(action or "").strip().lower()
    if normalized_action not in {"off", "toggle"}:
        return False
    required, kind = _external_hvac_entity_required_on(entity_id)
    if not required:
        return False
    print(
        f"BLOCKED conflicting HA {normalized_action}: source={source} "
        f"entity={entity_id} thermostat_requires={kind}:on",
        flush=True,
    )
    return True


def _call_switch_service(ha_url: str, token: str, entity_id: str, action: str) -> dict:
    _require_ha_actions_available()
    entity_id = (entity_id or "").strip()
    domain = entity_id.split(".", 1)[0] if "." in entity_id else ""
    if domain not in {"switch", "input_boolean"}:
        raise ValueError("Entity must be a switch.* or input_boolean.* entity")
    action = (action or "toggle").strip().lower()
    if _block_external_hvac_off_if_owned(entity_id, action, "audio-switch"):
        try:
            item = _ha_json_request(ha_url, token, "GET", f"/api/states/{entity_id}")
            control = _normalize_generic_entity(item) if isinstance(item, dict) else {"entityId": entity_id, "domain": domain, "state": "on"}
        except Exception:
            control = {"entityId": entity_id, "name": entity_id, "domain": domain, "state": "on"}
        control["actionApplied"] = False
        control["blockedByThermostat"] = True
        return control
    service = {"on": "turn_on", "off": "turn_off", "toggle": "toggle"}.get(action)
    if not service:
        raise ValueError("Unsupported switch action")
    _ha_json_request(ha_url, token, "POST", f"/api/services/{domain}/{service}", {"entity_id": entity_id})
    _invalidate_ha_state_cache(ha_url, token)
    try:
        item = _ha_json_request(ha_url, token, "GET", f"/api/states/{entity_id}")
        return _normalize_generic_entity(item)
    except Exception:
        return {"entityId": entity_id, "name": entity_id, "domain": domain, "state": action}


def _room_control_domain(entity_id: str) -> str:
    entity_id = (entity_id or "").strip()
    domain = entity_id.split(".", 1)[0] if "." in entity_id else ""
    if not domain or not entity_id or "." not in entity_id:
        raise ValueError("Entity ID must include a Home Assistant domain, for example switch.kitchen")
    return domain


def _fetch_ha_room_control_states_for_entities(ha_url: str, token: str, entity_ids: list[str]) -> list[dict]:
    wanted: list[str] = []
    seen: set[str] = set()
    for raw in entity_ids or []:
        entity_id = str(raw or "").strip()
        try:
            _room_control_domain(entity_id)
        except ValueError:
            continue
        if entity_id in seen:
            continue
        seen.add(entity_id)
        wanted.append(entity_id)

    items = _fetch_ha_state_items_for_entities(ha_url, token, wanted, None, all_states_threshold=3)
    controls = [_normalize_generic_entity(item) for item in items]
    by_id = {item["entityId"]: item for item in controls}
    return [by_id[entity_id] for entity_id in wanted if entity_id in by_id]


def _room_control_service_for_action(domain: str, action: str) -> tuple[str, str] | None:
    domain = (domain or "").strip().lower()
    action = (action or "toggle").strip().lower()

    turn_domains = {
        "switch", "input_boolean", "light", "fan", "automation", "humidifier",
        "remote", "siren", "water_heater", "climate",
    }
    read_only_domains = {
        "binary_sensor", "sensor", "number", "input_number", "select", "input_select",
        "person", "device_tracker", "sun", "weather", "calendar", "alarm_control_panel",
    }

    if domain in read_only_domains:
        return None

    if domain in turn_domains:
        service = {"on": "turn_on", "off": "turn_off", "toggle": "toggle"}.get(action)
        if service:
            return domain, service
        return None

    if domain == "cover":
        service = {
            "open": "open_cover",
            "on": "open_cover",
            "close": "close_cover",
            "off": "close_cover",
            "stop": "stop_cover",
            "toggle": "toggle",
            "position": "set_cover_position",
            "set_position": "set_cover_position",
        }.get(action)
        return (domain, service) if service else None

    if domain == "lock":
        service = {
            "lock": "lock",
            "off": "lock",
            "unlock": "unlock",
            "on": "unlock",
            "open": "open",
        }.get(action)
        return (domain, service) if service else None

    if domain in {"button", "input_button"}:
        return domain, "press"

    if domain in {"scene", "script"}:
        return domain, "turn_on"

    if domain == "media_player":
        service = {
            "play_pause": "media_play_pause",
            "toggle": "media_play_pause",
            "on": "turn_on",
            "off": "turn_off",
        }.get(action)
        return (domain, service) if service else None

    if domain == "vacuum":
        service = {
            "start": "start",
            "on": "start",
            "return_to_base": "return_to_base",
            "off": "return_to_base",
            "stop": "stop",
        }.get(action)
        return (domain, service) if service else None

    # Best effort for HA domains that expose the common turn_on/turn_off pair.
    service = {"on": "turn_on", "off": "turn_off", "toggle": "toggle", "run": "turn_on", "press": "press"}.get(action)
    return (domain, service) if service else None


def _save_panel_feature_config(payload: dict) -> dict:
    from native_app.device_lockout import normalize, save_records
    if not isinstance(payload, dict):
        raise ValueError("Feature settings must be an object")
    with _PANEL_CONFIG_LOCK:
        config = _deepcopy_json(_read_panel_config_record().get("config") or {})
        if "camera" in payload:
            if set(payload) != {"camera"}:
                raise ValueError("Save Camera settings separately.")
            config["camera"] = camera_config.validate(payload["camera"])
            _write_panel_config_record(config, allow_camera_settings=True)
            # A successful response must reflect the durable primary record.
            persisted = _panel_config_record_from_path(PANEL_CONFIG_FILE)
            if not persisted or persisted["config"].get("camera") != config["camera"]:
                raise RuntimeError("Camera settings could not be verified on disk; reload before trying again.")
            return {"ok": True, **persisted}
        if "deviceLockout" in payload:
            entries = payload["deviceLockout"]
            if not isinstance(entries, list):
                raise ValueError("Device lockout must be a list")
            for entry in entries:
                if not isinstance(entry, dict) or entry.get("lockedState") not in {"on", "off"} or not normalize(entry, alexa=bool(entry.get("alexa"))):
                    raise ValueError("Invalid device lockout entry")
            ha = config.setdefault("integrations", {}).setdefault("homeAssistant", {})
            save_records(ha, entries)
        elif "audio" in payload:
            changes = payload["audio"]
            if not isinstance(changes, dict) or not changes or set(changes) - {"volumeLockFeatureEnabled", "volumeLock"}:
                raise ValueError("Invalid Volume Lock settings")
            audio = config.setdefault("audio", {})
            if "volumeLockFeatureEnabled" in changes:
                if type(changes["volumeLockFeatureEnabled"]) is not bool:
                    raise ValueError("Volume Lock feature must be enabled or disabled")
                audio["volumeLockFeatureEnabled"] = changes["volumeLockFeatureEnabled"]
            if "volumeLock" in changes:
                raw = changes["volumeLock"]
                allowed = {"autoEnabled", "days", "startTime", "endTime", "maxVolume", "forceOffControls", "lastScheduleEventKey"}
                if not isinstance(raw, dict) or set(raw) - allowed:
                    raise ValueError("Invalid Volume Lock limits or schedule")
                audio.setdefault("volumeLock", {}).update(_deepcopy_json(raw))
        else:
            raise ValueError("No recognized feature settings")
        record = _write_panel_config_record(config, allow_feature_settings=True)
    return {"ok": True, **record}


def _device_lockout_action(payload: dict) -> dict:
    _require_ha_actions_available()
    from native_app.device_lockout import records as lockout_records
    entity_id = str(payload.get("entityId") or "").strip()
    action = str(payload.get("action") or "").strip().lower()
    config = _read_panel_config_record().get("config") or {}
    ha = (config.get("integrations") or {}).get("homeAssistant") or {}
    selected = next((item for item in lockout_records(ha) if item["entityId"] == entity_id), None)
    if not selected or action not in {"on", "off"} or (
        action != selected["lockedState"] and not (selected.get("alexa") and action == "on")
    ):
        raise ValueError("Device lockout action is not configured on this panel")
    thermostat = _read_thermostat_record().get("thermostat") or {}
    if any(str((_external_air_entity_for_kind(thermostat, kind) or {}).get("entityId") or "") == entity_id
           for kind in ("heat", "cool", "fan")):
        return {"entityId": entity_id, "state": "unknown", "actionApplied": False, "blockedByThermostat": True}
    ha_url, token = _ha_credentials_from_panel_config()
    # Re-read current state before any action; never send blind commands to
    # an unavailable entity and do not repeat a command already satisfied.
    state = _fetch_ha_entity_state(ha_url, token, entity_id)
    current = str(state.get("state") or "").lower()
    if current not in {"on", "off"} or current == action:
        return {**state, "actionApplied": False}
    return _call_room_control_service(ha_url, token, entity_id, action)


def _call_room_control_service(ha_url: str, token: str, entity_id: str, action: str, code: str | None = None, position: int | float | str | None = None, *, authoritative_hvac: bool = False) -> dict:
    if not authoritative_hvac:
        _require_ha_actions_available()
    entity_id = (entity_id or "").strip()
    domain = _room_control_domain(entity_id)
    action = (action or "toggle").strip().lower()
    # Thermostat-owned HVAC reconciliation has already made the authoritative
    # heat/cool/fan decision. Do not let the generic room-control ownership guard
    # second-guess that same decision (which can strand an external compressor ON
    # after a missed OFF). All user/audio/room-control calls still use the guard.
    if (
        not authoritative_hvac
        and domain in {"switch", "input_boolean"}
        and _block_external_hvac_off_if_owned(entity_id, action, "room-control")
    ):
        try:
            item = _ha_json_request(ha_url, token, "GET", f"/api/states/{entity_id}")
            control = _normalize_generic_entity(item) if isinstance(item, dict) else {"entityId": entity_id, "domain": domain, "state": "on"}
        except Exception:
            control = {"entityId": entity_id, "name": entity_id, "domain": domain, "state": "on"}
        control["actionApplied"] = False
        control["blockedByThermostat"] = True
        return control
    spec = _room_control_service_for_action(domain, action)
    if spec is None:
        item = _ha_json_request(ha_url, token, "GET", f"/api/states/{entity_id}")
        if isinstance(item, dict):
            control = _normalize_generic_entity(item)
            control["actionApplied"] = False
            return control
        return {"entityId": entity_id, "name": entity_id, "domain": domain, "state": "unknown", "actionApplied": False}

    service_domain, service = spec
    service_payload = {"entity_id": entity_id}
    code_value = str(code or "").strip()
    if code_value and service_domain == "lock":
        service_payload["code"] = code_value
    position_value: int | None = None
    if service_domain == "cover" and service == "set_cover_position":
        try:
            position_value = max(0, min(100, int(round(float(position)))))
        except (TypeError, ValueError):
            raise ValueError("Missing cover position")
        service_payload["position"] = position_value
    _ha_json_request(ha_url, token, "POST", f"/api/services/{service_domain}/{service}", service_payload,
                     **({"authoritative_hvac": True} if authoritative_hvac else {}))
    _invalidate_ha_state_cache(ha_url, token)
    try:
        item = _ha_json_request(ha_url, token, "GET", f"/api/states/{entity_id}")
        if isinstance(item, dict):
            control = _normalize_generic_entity(item)
            if position_value is not None:
                control["currentPosition"] = position_value
                control["state"] = "open" if position_value > 0 else "closed"
            control["actionApplied"] = True
            return control
    except Exception:
        pass

    optimistic = {
        "on": "on",
        "open": "open",
        "unlock": "unlocked",
        "lock": "locked",
        "off": "off",
        "close": "closed",
        "press": "on",
        "run": "on",
        "start": "cleaning",
        "return_to_base": "returning",
        "position": "open" if (position_value or 0) > 0 else "closed",
        "set_position": "open" if (position_value or 0) > 0 else "closed",
    }.get(action, "on")
    payload = {"entityId": entity_id, "name": entity_id, "domain": domain, "state": optimistic, "actionApplied": True}
    if position_value is not None:
        payload["currentPosition"] = position_value
    return payload



def _rgb_to_hex(rgb_value) -> str:
    if not isinstance(rgb_value, (list, tuple)) or len(rgb_value) < 3:
        return "#ffd76f"
    try:
        parts = [max(0, min(255, int(round(float(part))))) for part in rgb_value[:3]]
    except (TypeError, ValueError):
        return "#ffd76f"
    return "#" + "".join(f"{part:02x}" for part in parts)


def _light_hex_to_rgb(color_value: str | None) -> list[int] | None:
    raw = str(color_value or "").strip().lstrip("#")
    if len(raw) == 3:
        raw = "".join(part * 2 for part in raw)
    if len(raw) != 6:
        return None
    try:
        return [int(raw[idx:idx + 2], 16) for idx in (0, 2, 4)]
    except ValueError:
        return None


def _light_supports_color(color_modes) -> bool:
    color_mode_set = {str(mode or "").lower() for mode in (color_modes or [])}
    return bool(color_mode_set.intersection({"hs", "rgb", "rgbw", "rgbww", "xy"}))


def _light_supports_brightness(attrs: dict, color_modes) -> bool:
    # Home Assistant's on/off-only lights advertise the `onoff` color mode and
    # do not expose a brightness attribute. Every other normal light color mode
    # supports brightness, and an explicit brightness attribute is authoritative.
    if attrs.get("brightness") is not None:
        return True
    modes = {str(mode or "").strip().lower() for mode in (color_modes or []) if str(mode or "").strip()}
    if modes == {"onoff"}:
        return False
    if modes:
        return any(mode != "onoff" for mode in modes)
    return False


def _normalize_light_item(item: dict) -> dict:
    attrs = item.get("attributes") or {}
    entity_id = str(item.get("entity_id", ""))
    domain = entity_id.split(".", 1)[0] if "." in entity_id else "light"
    raw_brightness = attrs.get("brightness")
    try:
        brightness_pct = int(round((float(raw_brightness) / 255.0) * 100)) if raw_brightness is not None else 0
    except (TypeError, ValueError):
        brightness_pct = 0
    brightness_pct = max(0, min(100, brightness_pct))
    state = item.get("state") or "unknown"
    if str(state).lower() != "on":
        brightness_pct = 0

    supported_color_modes = attrs.get("supported_color_modes") or []
    rgb_color = attrs.get("rgb_color")
    hs_color = attrs.get("hs_color")
    color_hex = _rgb_to_hex(rgb_color)
    if color_hex == "#ffd76f" and isinstance(hs_color, (list, tuple)) and len(hs_color) >= 2:
        try:
            import colorsys
            hue = max(0.0, min(360.0, float(hs_color[0]))) / 360.0
            saturation = max(0.0, min(100.0, float(hs_color[1]))) / 100.0
            red, green, blue = colorsys.hsv_to_rgb(hue, saturation, 1.0)
            color_hex = _rgb_to_hex([red * 255, green * 255, blue * 255])
        except Exception:
            color_hex = "#ffd76f"

    return {
        "entityId": entity_id,
        "domain": domain,
        "name": attrs.get("friendly_name") or entity_id,
        "state": state,
        "brightnessPct": brightness_pct if domain == "light" else (100 if str(state).lower() == "on" else 0),
        "brightnessSupported": False if domain == "switch" else _light_supports_brightness(attrs, supported_color_modes),
        "supportedColorModes": supported_color_modes,
        "colorMode": attrs.get("color_mode") or "",
        "colorSupported": False if domain == "switch" else (_light_supports_color(supported_color_modes) or bool(rgb_color or hs_color)),
        "colorHex": color_hex,
    }


def _fetch_ha_light_state(ha_url: str, token: str, entity_id: str) -> dict:
    entity_id = (entity_id or "").strip()
    if not entity_id.startswith(("light.", "switch.")):
        raise ValueError("Entity must be a light.* or switch.* entity")
    item = _ha_json_request(ha_url, token, "GET", f"/api/states/{entity_id}")
    return _normalize_light_item(item)


def _fetch_ha_light_states_for_entities(ha_url: str, token: str, entity_ids: list[str], fresh: bool = False) -> list[dict]:
    wanted = _ordered_unique_entity_ids(entity_ids, {"light", "switch"})
    if len(wanted) == 1 and not fresh:
        return [_fetch_ha_light_state(ha_url, token, wanted[0])]
    items = _fetch_ha_state_items_for_entities(ha_url, token, wanted, {"light", "switch"}, all_states_threshold=2, use_cache=not fresh)
    lights = [_normalize_light_item(item) for item in items]
    by_id = {item["entityId"]: item for item in lights}
    return [by_id[entity_id] for entity_id in wanted if entity_id in by_id]


def _call_light_service(ha_url: str, token: str, entity_id: str, action: str, brightness: int | float | None = None, color: str | None = None, transition: int | float | None = None, refresh: bool = True) -> dict:
    _require_ha_actions_available()
    entity_id = (entity_id or "").strip()
    if not entity_id.startswith(("light.", "switch.")):
        raise ValueError("Entity must be a light.* or switch.* entity")
    action = (action or "on").strip().lower()
    if action not in {"on", "off", "toggle", "brightness", "color"}:
        raise ValueError("Unsupported light action")

    domain = entity_id.split(".", 1)[0]
    capability_state = None
    if domain == "light":
        # Do not trust client-side brightness metadata. Home Assistant supports
        # light.* entities whose only capability is plain on/off
        # (`supported_color_modes: [onoff]`, supported_features: 0). If an older
        # panel config still thinks one of those is a dimmer, strip dim/color
        # fields here before calling HA so light.turn_on remains a clean power
        # command and cannot immediately snap back off.
        try:
            capability_state = _fetch_ha_light_state(ha_url, token, entity_id)
        except Exception:
            capability_state = None
        if isinstance(capability_state, dict) and capability_state.get("brightnessSupported") is False:
            brightness = None
            transition = None
            if action in {"brightness", "color"}:
                action = "on"
        if isinstance(capability_state, dict) and capability_state.get("colorSupported") is False:
            color = None
            if action == "color":
                action = "on"

    if domain == "switch":
        if action in {"brightness", "color"}:
            action = "on"
        if _block_external_hvac_off_if_owned(entity_id, action, "light-switch"):
            return {
                "entityId": entity_id,
                "domain": "switch",
                "name": entity_id,
                "state": "on",
                "brightnessPct": 100,
                "brightnessSupported": False,
                "colorSupported": False,
                "colorHex": "#ffd76f",
                "actionApplied": False,
                "blockedByThermostat": True,
            }
        service = {"on": "turn_on", "off": "turn_off", "toggle": "toggle"}.get(action, "turn_on")
        _ha_json_request(ha_url, token, "POST", f"/api/services/switch/{service}", {"entity_id": entity_id})
        _invalidate_ha_state_cache(ha_url, token)
        if not refresh:
            return {
                "entityId": entity_id,
                "domain": "switch",
                "name": entity_id,
                "state": "off" if action == "off" else "on",
                "brightnessPct": 0 if action == "off" else 100,
                "brightnessSupported": False,
                "colorSupported": False,
                "colorHex": "#ffd76f",
            }
        try:
            return _fetch_ha_light_state(ha_url, token, entity_id)
        except Exception:
            return {
                "entityId": entity_id,
                "domain": "switch",
                "name": entity_id,
                "state": "off" if action == "off" else "on",
                "brightnessPct": 0 if action == "off" else 100,
                "brightnessSupported": False,
                "colorSupported": False,
                "colorHex": "#ffd76f",
            }

    if action == "off":
        payload = {"entity_id": entity_id}
        try:
            if transition is not None:
                payload["transition"] = max(0.0, min(5.0, float(transition)))
        except (TypeError, ValueError):
            pass
        _ha_json_request(ha_url, token, "POST", "/api/services/light/turn_off", payload)
    elif action == "toggle":
        _ha_json_request(ha_url, token, "POST", "/api/services/light/toggle", {"entity_id": entity_id})
    else:
        payload = {"entity_id": entity_id}
        if brightness is not None:
            try:
                payload["brightness_pct"] = max(0, min(100, int(round(float(brightness)))))
            except (TypeError, ValueError):
                pass
        try:
            if transition is not None:
                payload["transition"] = max(0.0, min(5.0, float(transition)))
        except (TypeError, ValueError):
            pass
        rgb_color = _light_hex_to_rgb(color)
        if action == "color" and rgb_color:
            payload["rgb_color"] = rgb_color
        _ha_json_request(ha_url, token, "POST", "/api/services/light/turn_on", payload)

    _invalidate_ha_state_cache(ha_url, token)

    def fallback_state() -> dict:
        fallback_brightness = 0
        if action != "off":
            try:
                fallback_brightness = max(0, min(100, int(round(float(brightness if brightness is not None else 100)))))
            except (TypeError, ValueError):
                fallback_brightness = 100
        known_power_only = bool(
            isinstance(capability_state, dict)
            and capability_state.get("brightnessSupported") is False
        )
        return {
            "entityId": entity_id,
            "domain": "light",
            "name": (capability_state or {}).get("name") or entity_id,
            "state": "off" if action == "off" else "on",
            "brightnessPct": (0 if action == "off" else 100) if known_power_only else fallback_brightness,
            "brightnessSupported": False if known_power_only else brightness is not None,
            "supportedColorModes": (capability_state or {}).get("supportedColorModes") or [],
            "colorSupported": False if known_power_only else bool(_light_hex_to_rgb(color)),
            "colorHex": f"#{str(color or '').strip().lstrip('#').lower()}" if _light_hex_to_rgb(color) else "#ffd76f",
        }

    if not refresh:
        return fallback_state()

    try:
        return _fetch_ha_light_state(ha_url, token, entity_id)
    except Exception:
        return fallback_state()


def _normalize_number_control(item: dict, kind: str | None = None) -> dict:
    attrs = item.get("attributes") or {}
    entity_id = str(item.get("entity_id", ""))
    raw_state = item.get("state")
    try:
        value = float(raw_state)
    except (TypeError, ValueError):
        value = None

    def num_attr(name: str, fallback: float | None = None) -> float | None:
        raw = attrs.get(name, fallback)
        try:
            return float(raw) if raw is not None and raw != "" else fallback
        except (TypeError, ValueError):
            return fallback

    return {
        "kind": kind or "",
        "entityId": entity_id,
        "name": attrs.get("friendly_name") or entity_id,
        "state": raw_state,
        "value": value,
        "min": num_attr("min", -10),
        "max": num_attr("max", 10),
        "step": num_attr("step", 1),
        "unit": attrs.get("unit_of_measurement") or "",
        "mode": attrs.get("mode") or "",
    }


def _compact_key(value: str) -> str:
    return "".join(ch for ch in str(value or "").lower() if ch.isalnum())


def _score_audio_control(item: dict, kind: str, player_entity_id: str, player_name: str) -> int:
    """Score a number.* tone control against the selected media player.

    Generic words such as ``sonos`` or ``connect`` are deliberately excluded
    from the identity match. A house can contain several Sonos products, and
    treating the brand as a strong match can assign Living Room Bass to a
    Bedroom player. Room/device-specific tokens are what make a candidate safe.
    """
    attrs = item.get("attributes") or {}
    entity_id = str(item.get("entity_id", ""))
    friendly = str(attrs.get("friendly_name") or "")
    haystack = f"{entity_id} {friendly}".lower()
    compact = _compact_key(haystack)

    kind_terms = {
        "bass": ["bass"],
        "treble": ["treble"],
        "gain": ["gain", "subwoofergain", "subgain"],
        "music_surround": ["musicsurround", "surroundmusic", "surroundlevel", "surroundvolume", "musicvolume"],
    }
    if not any(term in compact for term in kind_terms.get(kind, [kind])):
        return -1

    generic_tokens = {
        "media", "player", "audio", "speaker", "sound", "sonos", "connect",
        "amp", "port", "zone", "room", "home", "number", "level", "control",
        "bass", "treble", "gain", "sub", "subwoofer", "surround", "music",
    }

    def identity_tokens(value: str) -> set[str]:
        return {
            token
            for token in re.findall(r"[a-z0-9]+", str(value or "").lower())
            if len(token) > 2 and token not in generic_tokens
        }

    player_slug = player_entity_id.split(".", 1)[-1]
    player_compact = _compact_key(player_slug)
    player_tokens = identity_tokens(player_slug) | identity_tokens(player_name)
    candidate_tokens = identity_tokens(entity_id) | identity_tokens(friendly)
    shared_tokens = player_tokens & candidate_tokens

    score = 5
    if player_compact and player_compact in compact:
        score += 30
    score += 12 * len(shared_tokens)
    if kind == "gain" and "subwoofer" in compact:
        score += 10
    return score


def _fetch_ha_audio_controls(ha_url: str, token: str, media_player_id: str, media_player_name: str = "") -> dict:
    """Find HA number.* entities that represent tone controls for a media player.

    Sonos exposes bass/treble/subwoofer-gain as number entities in Home Assistant,
    not as generic media_player services. This lookup is done when selecting or
    loading an audio device, not on every UI tick.
    """
    media_player_id = (media_player_id or "").strip()
    if not media_player_id.startswith("media_player."):
        raise ValueError("Entity must be a media_player.* entity")

    states = _ha_json_request(ha_url, token, "GET", "/api/states")
    if not isinstance(states, list):
        return {"gain": None, "bass": None, "treble": None, "music_surround": None}

    controls: dict[str, dict | None] = {"gain": None, "bass": None, "treble": None, "music_surround": None}
    for kind in list(controls.keys()):
        best = None
        best_score = -1
        for item in states:
            entity_id = str(item.get("entity_id", ""))
            if not entity_id.startswith("number."):
                continue
            score = _score_audio_control(item, kind, media_player_id, media_player_name)
            if score > best_score:
                best = item
                best_score = score
        # Require at least one device/room identity match. The base kind score
        # is only 5, so unrelated tone controls from another Sonos zone cannot
        # be selected merely because they share the same brand.
        if best is not None and best_score >= 12:
            controls[kind] = _normalize_number_control(best, kind)
    return controls


def _fetch_ha_audio_control_states(ha_url: str, token: str, controls: dict) -> dict:
    kinds = ("gain", "bass", "treble", "music_surround")
    entity_by_kind = {kind: _audio_control_entity_id(controls, kind) for kind in kinds}
    wanted = [entity_id for entity_id in entity_by_kind.values() if entity_id.startswith("number.")]
    items = _fetch_ha_state_items_for_entities(ha_url, token, wanted, {"number"}, all_states_threshold=2)
    by_id = {str(item.get("entity_id", "")): item for item in items}
    refreshed: dict[str, dict | None] = {}
    for kind in kinds:
        entity_id = entity_by_kind[kind]
        item = by_id.get(entity_id)
        refreshed[kind] = _normalize_number_control(item, kind) if item else None
    return refreshed


def _call_number_service(ha_url: str, token: str, entity_id: str, value: int | float) -> dict:
    _require_ha_actions_available()
    entity_id = (entity_id or "").strip()
    if not entity_id.startswith("number."):
        raise ValueError("Entity must be a number.* entity")
    try:
        numeric_value = float(value)
    except (TypeError, ValueError) as exc:
        raise ValueError("Missing or invalid numeric value") from exc

    _ha_json_request(ha_url, token, "POST", "/api/services/number/set_value", {
        "entity_id": entity_id,
        "value": numeric_value,
    })
    _invalidate_ha_state_cache(ha_url, token)
    try:
        item = _ha_json_request(ha_url, token, "GET", f"/api/states/{entity_id}")
        return _normalize_number_control(item)
    except Exception:
        return {"entityId": entity_id, "name": entity_id, "value": numeric_value, "state": str(numeric_value)}

def _call_media_service(ha_url: str, token: str, entity_id: str, action: str, value: int | float | None = None) -> dict:
    _require_ha_actions_available()
    entity_id = (entity_id or "").strip()
    if not entity_id.startswith("media_player."):
        raise ValueError("Entity must be a media_player.* entity")

    service_by_action = {
        "play_pause": "media_play_pause",
        "play": "media_play",
        "pause": "media_pause",
        "previous": "media_previous_track",
        "next": "media_next_track",
        "volume": "volume_set",
        "volume_up": "volume_up",
        "volume_down": "volume_down",
        "source": "select_source",
    }
    service = service_by_action.get(action)
    if not service:
        raise ValueError("Unsupported media action")

    payload = {"entity_id": entity_id}
    if action == "volume":
        if value is None:
            raise ValueError("Missing volume value")
        raw_volume = float(value)
        # Accept either the native panel's percent values (0-100) or older
        # fractional values (0.0-1.0) so volume actions stay backward compatible.
        payload["volume_level"] = max(0.0, min(1.0, raw_volume if raw_volume <= 1 else raw_volume / 100.0))

    if action == "source":
        source = str(value or "").strip()
        if not source:
            raise ValueError("Missing source value")
        payload["source"] = source

    _ha_json_request(ha_url, token, "POST", f"/api/services/media_player/{service}", payload)
    _invalidate_ha_state_cache(ha_url, token)
    try:
        return _fetch_ha_media_state(ha_url, token, entity_id)
    except Exception:
        return {"entityId": entity_id, "name": entity_id, "state": action}


def _call_media_group_service(ha_url: str, token: str, members: list[str], coordinator_id: str = "", action: str = "toggle") -> dict:
    _require_ha_actions_available()
    normalized: list[str] = []
    for value in members if isinstance(members, list) else []:
        entity_id = str(value or "").strip()
        if entity_id.startswith("media_player.") and entity_id not in normalized:
            normalized.append(entity_id)
    if len(normalized) < 2:
        raise ValueError("A media group needs at least two media_player.* entities")

    coordinator = str(coordinator_id or "").strip()
    if coordinator not in normalized:
        coordinator = normalized[0]
    others = [entity_id for entity_id in normalized if entity_id != coordinator]
    action = str(action or "toggle").strip().lower()
    if action not in {"toggle", "join", "unjoin"}:
        raise ValueError("Unsupported media group action")

    current = _fetch_ha_media_state(ha_url, token, coordinator)
    current_members = current.get("groupMembers") if isinstance(current.get("groupMembers"), list) else []
    currently_active = set(normalized).issubset(set(current_members))
    should_join = action == "join" or (action == "toggle" and not currently_active)

    if should_join:
        _ha_json_request(ha_url, token, "POST", "/api/services/media_player/join", {
            "entity_id": coordinator,
            "group_members": others,
        })
        active = True
    else:
        # Unjoin each follower rather than the coordinator. This leaves the
        # coordinator playing normally and avoids disturbing unrelated members
        # that may have been added to its Sonos group outside this panel.
        for entity_id in others:
            _ha_json_request(ha_url, token, "POST", "/api/services/media_player/unjoin", {
                "entity_id": entity_id,
            })
        active = False

    _invalidate_ha_state_cache(ha_url, token)
    states: list[dict] = []
    try:
        # Return refreshed states for the UI, but keep the service result
        # optimistic. Sonos can publish group_members a moment after the REST
        # service returns; recomputing here can otherwise make a successful
        # press flash back to the old state until the next Audio-page poll.
        states = _fetch_ha_media_states_for_entities(ha_url, token, normalized)
    except Exception:
        pass
    return {
        "active": bool(active),
        "action": "join" if should_join else "unjoin",
        "coordinatorId": coordinator,
        "members": normalized,
        "states": states,
    }


def _fetch_ha_state(ha_url: str, token: str, entity_id: str) -> dict:
    entity_id = (entity_id or "").strip()
    if not entity_id.startswith("cover."):
        raise ValueError("Entity must be a cover.* entity")
    item = _ha_json_request(ha_url, token, "GET", f"/api/states/{entity_id}")
    attrs = item.get("attributes") or {}
    return {
        "entityId": item.get("entity_id") or entity_id,
        "name": attrs.get("friendly_name") or item.get("entity_id") or entity_id,
        "state": item.get("state") or "unknown",
        "currentPosition": attrs.get("current_position"),
        "currentTiltPosition": attrs.get("current_tilt_position"),
        "supportedFeatures": attrs.get("supported_features"),
    }


def _call_cover_service(ha_url: str, token: str, entity_id: str, action: str, position: int | None = None) -> dict:
    _require_ha_actions_available()
    entity_id = (entity_id or "").strip()
    if not entity_id.startswith("cover."):
        raise ValueError("Entity must be a cover.* entity")

    action = (action or "").strip().lower()
    service_by_action = {
        "open": "open_cover",
        "close": "close_cover",
        "stop": "stop_cover",
        "position": "set_cover_position",
        "open_tilt": "open_cover_tilt",
        "close_tilt": "close_cover_tilt",
        "stop_tilt": "stop_cover_tilt",
        "tilt": "set_cover_tilt_position",
        "set_tilt_position": "set_cover_tilt_position",
    }
    service = service_by_action.get(action)
    if not service:
        raise ValueError("Unsupported cover action")

    payload = {"entity_id": entity_id}
    position_value = None
    if action in {"position", "tilt", "set_tilt_position"}:
        if position is None:
            raise ValueError("Missing position")
        position_value = max(0, min(100, int(position)))
        if action == "position":
            payload["position"] = position_value
        else:
            payload["tilt_position"] = position_value

    _ha_json_request(ha_url, token, "POST", f"/api/services/cover/{service}", payload)
    _invalidate_ha_state_cache(ha_url, token)
    try:
        state = _fetch_ha_state(ha_url, token, entity_id)
    except Exception:
        # Some cover integrations update state slowly. Return an optimistic value so the UI changes immediately.
        optimistic = 100 if action in {"open", "open_tilt"} else 0 if action in {"close", "close_tilt"} else position_value
        state = {"entityId": entity_id, "name": entity_id, "state": action, "currentPosition": optimistic}
        if action in {"open_tilt", "close_tilt", "tilt", "set_tilt_position"}:
            state["currentTiltPosition"] = optimistic
    return state


# House uses a fresh instance ID on every restart. A stale card cannot send
# a command to a replacement device at the same DHCP address.
_HOUSE_ID = secrets.token_hex(16)
_HOUSE_PORT = 45819
_HOUSE_PREFIX = b"IHA-HOUSE/1 "


def _house_responder(port):
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            sock.bind(("", _HOUSE_PORT))
            while True:
                data, addr = sock.recvfrom(128)
                if not (data.startswith(_HOUSE_PREFIX) and len(data) == len(_HOUSE_PREFIX) + 16
                        and ipaddress.ip_address(addr[0]).is_private):
                    continue
                try:
                    t = _read_thermostat_record()["thermostat"]
                    reply = {"id": _HOUSE_ID, "port": port,
                             "name": str(t.get("name") or "Thermostat").strip()[:64]}
                    sock.sendto(data + json.dumps(reply).encode(), addr)
                except Exception as exc:
                    print(f"House reply skipped: {exc}", flush=True)
    except OSError as exc:
        print(f"House discovery unavailable: {exc}", flush=True)


def _house_discover(destination="255.255.255.255"):
    query = _HOUSE_PREFIX + secrets.token_bytes(16)
    peers = {}
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
        for _ in range(2):
            sock.sendto(query, (destination, _HOUSE_PORT))
            end = time.monotonic() + 0.45
            while time.monotonic() < end and len(peers) < 64:
                sock.settimeout(max(0.001, end - time.monotonic()))
                try:
                    raw, (ip, source_port) = sock.recvfrom(1536)
                except socket.timeout:
                    break
                if (source_port != _HOUSE_PORT or not raw.startswith(query)
                        or not ipaddress.ip_address(ip).is_private):
                    continue
                try:
                    info = json.loads(raw[len(query):])
                    key = info["id"]
                    if key == _HOUSE_ID or not isinstance(key, str) or not re.fullmatch("[a-f0-9]{32}", key):
                        continue
                    port = int(info["port"])
                    if 1 <= port <= 65535:
                        peers[key] = dict(id=key, host=ip, port=port,
                                          name=str(info["name"])[:64].strip() or "Thermostat")
                except (ValueError, TypeError, KeyError, OverflowError):
                    continue
    return sorted(peers.values(), key=lambda p: (p["name"].casefold(), p["host"]))


def _apps_peers():
    return apps_discovery.combined(_HOUSE_ID, _house_discover)


def _apps_credentials():
    return (_photo_sync_pin(), family_games.name(_read_thermostat_record()["thermostat"].get("name")), _APPS_PORT)


_APPS_PORT = 8080
_GAME_CENTER.peer_lookup = lambda peer_id: next((p for p in _apps_peers() if p.get("id")==peer_id), None)
_GAME_CENTER.credentials = _apps_credentials
_GAME_CENTER.instance = _HOUSE_ID
_GAME_CENTER.local_available = lambda: _games_allowed()


def _house_panel(payload):
    if not isinstance(payload, dict) or payload.get("id") != _HOUSE_ID:
        raise ValueError("Panel changed. Reopen House.")
    action = payload.get("action", "status")
    value = payload.get("value")
    with _THERMOSTAT_RECORD_LOCK:
        t = _read_thermostat_record()["thermostat"]
        reason = ""
        if _thermal_protection_status().get("active"):
            reason = "Thermal protection active"
        # Kid Mode limits the originating touchscreen. A receiving kids'
        # thermostat still accepts House commands unless separately locked.
        elif (screen_lock := _screen_lock_status_payload())["locked"]:
            reason = "Security Lock active" if screen_lock.get("securityLocked") else "Guest Lock active"
        elif _intimacy_hold_is_active(t):
            reason = "Temperature hold active"
        if action != "status" and not reason:
            if action == "mode" and value in ("off", "cool", "heat"):
                change = dict(mode=value, modeChangeSource="panel", away=False, awaySource="",
                              manualAwayPresenceLatch=None, presenceHomeOverride=None)
            elif action == "fan" and value in ("off", "on", "auto"):
                change = dict(fan=value)
            elif action == "preset" and value in ("home", "away", "arriving", "babysitter"):
                change = dict(preset_mode=value, presetChangeSource="panel")
            elif action == "target" and type(value) is int:
                mode = t.get("mode")
                if mode == "off" and not t.get("away"):
                    raise ValueError("Thermostat is off")
                if mode == "auto":
                    mode = t.get("autoActiveMode") or t.get("activeMode") or "cool"
                limits = t.get("limits") or {}
                bounds = limits.get(mode) or limits.get("auto") or {}
                if not float(bounds.get("min", 55)) <= value <= float(bounds.get("max", 90)):
                    raise ValueError("Outside temperature limits")
                change = dict(targetTemp=value, lastComfortTarget=value, targetChangeSource="panel")
            else:
                raise ValueError("Invalid House command")
            # Same transaction and output scheduling as local controls. Skip
            # the outer group-sync dispatcher and HA status enrichment.
            t, _, _ = _handle_thermostat_update_locked({"thermostat": change})
        state = {k: t.get(k) for k in ("name", "currentTemp", "targetTemp", "mode",
                 "autoActiveMode", "activeMode", "limits", "away", "fan")}
        override = t.get("presenceHomeOverride") or {}
        state["preset"] = ("away" if t.get("away") else
                           override.get("reason") if override.get("active") else "")
        state["canBabysit"] = bool(t.get("away") and t.get("awaySource") in ("presence", "auto")
                                   and _thermostat_auto_away_entity_ids(t))
        return {"ok": True, "id": _HOUSE_ID, "state": state, "locked": reason}


def _draw_read_body(handler, limit, content_type="application/json"):
    length = int(handler.headers.get("Content-Length", "0"))
    if handler.headers.get_content_type() != content_type or not 0 < length <= limit:
        raise ValueError("Invalid drawing request.")
    handler.connection.settimeout(5)
    data = handler.rfile.read(length)
    if len(data) != length:
        raise ValueError("Incomplete drawing request.")
    return data


def _draw_locks():
    config = _read_panel_config_record().get("config")
    if not isinstance(config, dict) and (PANEL_CONFIG_FILE.exists() or PANEL_CONFIG_BACKUP_FILE.exists()):
        raise RuntimeError("Saved app lock settings unavailable.")
    return draw_pad.locks(config)


def _draw_change_lock(payload):
    if (not isinstance(payload, dict) or payload.get("app") not in draw_pad.APP_NAMES
            or type(payload.get("locked")) is not bool):
        raise ValueError("Invalid app lock request.")
    with _PANEL_CONFIG_LOCK:
        result = _verify_settings_pin(payload)
        if not result["valid"]:
            return {"ok": True, "valid": False}
        config = result["config"]
        locked = draw_pad.locks(config)
        if locked[payload["app"]] != payload["locked"]:
            locked[payload["app"]] = payload["locked"]
            config["appLocks"] = locked
            _write_panel_config_record(config, allow_app_lock_change=True)
        return {"ok": True, "valid": True, "locks": locked}


def _draw_get(handler, path, query):
    if not _request_client_is_loopback(handler):
        return _json(handler, 403, {"ok": False})
    if path == "/api/apps/peers":
        return _json(handler, 200, {"ok": True, "peers": _apps_peers()})
    if path == "/api/apps/status":
        return _json(handler, 200, {**_DRAW_INBOX.status(), "gameMatch": _GAME_CENTER.snapshot()})
    if path == "/api/apps/locks":
        try:
            return _json(handler, 200, {"ok": True, "locks": _draw_locks()})
        except RuntimeError:
            return _json(handler, 503, {"ok": False, "error": "App lock settings unavailable."})
    if path == "/api/apps/chores":
        # The common /api/apps GET guard above requires a loopback client.
        return _json(handler, 200, _family_center_chores_payload())
    if path == "/api/apps/gallery":
        try:
            locked = _draw_locks()["storage"] or _screen_lock_status_payload()["locked"]
        except RuntimeError:
            return _json(handler, 503, {"ok":False,"error":"App lock settings unavailable."})
        if locked:
            return _json(handler, 403, {"ok":False,"error":"Storage is locked."})
        return _json(handler, 200, _DRAW_INBOX.gallery())
    if path == "/api/apps/image":
        drawing_id = (query.get("id") or [""])[0]
        status = _DRAW_INBOX.status()
        live = query.get("live") == ["1"]
        if live:
            if not status["ids"] or status["ids"][0] != drawing_id or status["remaining"] <= 0:
                return _json(handler, 404, {"ok": False, "error": "Drawing expired."})
        else:
            try:
                locked = _draw_locks()["storage"] or _screen_lock_status_payload()["locked"]
            except RuntimeError:
                return _json(handler, 503, {"ok": False, "error": "App lock settings unavailable."})
            if locked:
                return _json(handler, 403, {"ok": False, "error": "Storage is locked."})
        image = _DRAW_INBOX.image(drawing_id)
        return _json(handler, 200 if image else 404, {"ok": bool(image), "image": image})
    return _json(handler, 404, {"ok": False})


def _games_allowed():
    return (not _draw_locks().get("games", False) and not _screen_lock_status_payload()["locked"]
            and not _thermal_protection_status().get("active"))


def _games_post(handler, path):
    center = _GAME_CENTER
    if path in (family_games.SESSION, family_games.INVITE, family_games.RPC):
        client = handler.client_address[0]
        if not photo_sync.lan_ip(client):
            return _json(handler, 403, {"ok": False})
        try:
            if path == family_games.SESSION:
                if not _games_allowed():
                    raise ValueError("Games locked.")
                body = json.loads(_draw_read_body(handler, 1024))
                return _json(handler, 200, photo_sync.issue_session(body, client, _HOUSE_ID, _photo_sync_pin(), game=True))
            raw = _draw_read_body(handler, family_games.LIMIT, "application/octet-stream")
            if path == family_games.INVITE:
                key = photo_sync.session_key(handler.headers.get("X-IHA-Game-Session", ""), client,
                                             _photo_sync_pin(), game=True)
                payload = photo_sync.unseal(key, raw, b":game:"+path.encode())
                try:
                    if not _games_allowed(): raise ValueError("Games locked.")
                    center.receive_invite(client, payload)
                    result = {"ok": True}
                except ValueError as exc:
                    result = {"ok": False, "error": str(exc)}
                reply = family_games.response(key, raw, result)
            else:
                reply = center.rpc(handler.headers.get("X-IHA-Game-Match", ""), client, raw, _games_allowed())
        except photo_sync.PeerSessionBusy:
            return _json(handler, 429, {"ok": False})
        except Exception:
            return _json(handler, 403, {"ok": False, "error": "Game peer unavailable."})
        handler.send_response(200)
        handler.send_header("Content-Type", "application/octet-stream")
        handler.send_header("Content-Length", str(len(reply)))
        handler.send_header("Cache-Control", "no-store")
        handler.send_header("Connection", "close")
        handler.end_headers()
        handler.close_connection = True
        try: handler.wfile.write(reply)
        except OSError: pass
        return
    if not _request_client_is_loopback(handler):
        return _json(handler, 403, {"ok": False})
    try:
        body = json.loads(_draw_read_body(handler, 4096))
    except (ValueError, OSError, TypeError):
        return _json(handler, 400, {"ok": False, "error": "Invalid game request."})
    is_status = (path == family_games.BASE + "/action" and isinstance(body, dict)
                 and body.get("action") == "status")
    # Separate the single-flight remote read from mutation/invitation commands
    # so a slow status poll never holds the interactive move lock.
    operation = center.status_operation if is_status else center.operation
    if not operation.acquire(blocking=False):
        return _json(handler, 409, {"ok": False, "error": "Game request already in progress."})
    try:
        if not isinstance(body, dict) or not _games_allowed():
            raise ValueError("Games are locked or unavailable.")
        if path == family_games.BASE + "/invite":
            # Only peers returned by the existing discovery system are used.
            peers = _apps_peers()
            peer = next((p for p in peers if p["id"] == body.get("peerId")), None)
            if peer is None: raise ValueError("That room is no longer online.")
            local = _read_thermostat_record()["thermostat"].get("name")
            match = center.invite(peer, body.get("game"), _photo_sync_pin(), family_games.name(local),
                                  handler.server.server_address[1])
        elif path == family_games.BASE + "/local":
            match = center.local_start(body.get("game"), _apps_credentials()[1])
        elif path == family_games.BASE + "/action":
            match = center.local_action(body)
        else:
            return _json(handler, 404, {"ok": False})
        return _json(handler, 200, {"ok": True, "match": match})
    except (ValueError, OSError, TypeError, KeyError) as exc:
        return _json(handler, 400, {"ok": False, "error": str(exc)})
    except Exception:
        return _json(handler, 503, {"ok": False, "error": "Game connection unavailable."})
    finally:
        operation.release()


def _draw_post(handler, path):
    if path.startswith(family_games.BASE + "/"):
        return _games_post(handler, path)
    if path not in (draw_pad.SESSION_PATH, draw_pad.RECEIVE_PATH):
        if not _request_client_is_loopback(handler):
            return _json(handler, 403, {"ok": False})
        try:
            body = json.loads(_draw_read_body(handler, draw_pad.MAX_BODY if path == "/api/apps/send" else 1024))
            if path == "/api/apps/lock":
                if _screen_lock_status_payload()["locked"]:
                    return _json(handler, 403, {"ok": False, "error": "Screen is locked."})
                return _json(handler, 200, _draw_change_lock(body))
            if path == "/api/apps/chores/decision":
                return _json(handler, 200, _family_center_chore_decision(body))
            if path == "/api/apps/send":
                if _draw_locks()["drawPad"] or _screen_lock_status_payload()["locked"]:
                    return _json(handler, 403, {"ok": False, "error": "Draw Pad is locked."})
                if _thermal_protection_status().get("active"):
                    return _json(handler, 403, {"ok": False, "error": "Thermal protection active."})
                pin = _photo_sync_pin()
                drawing_id = _DRAW_INBOX.begin_send(body.get("image"))
                try:
                    threading.Thread(target=draw_pad.broadcast,
                        args=(_DRAW_INBOX, drawing_id, body["image"], pin, _apps_peers),
                        name="draw-broadcast", daemon=True).start()
                except Exception:
                    _DRAW_INBOX.finish_send(drawing_id, 0, 0)
                    raise
                return _json(handler, 200, {"ok": True, "id": drawing_id})
            return _json(handler, 404, {"ok": False})
        except (ValueError, TypeError, AttributeError, OSError) as exc:
            return _json(handler, 400, {"ok": False, "error": str(exc)})
        except Exception:
            return _json(handler, 503, {"ok": False, "error": "Apps service unavailable."})
    client = handler.client_address[0]
    if not photo_sync.lan_ip(client):
        return _json(handler, 403, {"ok": False})
    if path == draw_pad.SESSION_PATH:
        try:
            body = json.loads(_draw_read_body(handler, 1024))
            result = photo_sync.issue_session(body, client, _HOUSE_ID, _photo_sync_pin(), draw=True)
            return _json(handler, 200, result)
        except photo_sync.PeerSessionBusy:
            return _json(handler, 429, {"ok": False})
        except Exception:
            return _json(handler, 403, {"ok": False})
    if not _DRAW_RECEIVE_LOCK.acquire(blocking=False):
        return _json(handler, 429, {"ok": False})
    try:
        key = photo_sync.session_key(handler.headers.get("X-IHA-Draw-Session", ""), client,
                                     _photo_sync_pin(), draw=True)
        raw = _draw_read_body(handler, photo_sync.MAX_MESSAGE, "application/octet-stream")
        payload = photo_sync.unseal(key, raw, b":draw-request")
        _DRAW_INBOX.accept(payload.get("id"), payload.get("image"))
        response = photo_sync.seal(key, {"ok": True}, b":draw-response:" + hashlib.sha256(raw).digest())
    except Exception:
        return _json(handler, 403, {"ok": False})
    else:
        handler.send_response(200)
        handler.send_header("Content-Type", "application/octet-stream")
        handler.send_header("Content-Length", str(len(response)))
        handler.send_header("Cache-Control", "no-store")
        handler.send_header("Connection", "close")
        handler.end_headers()
        handler.close_connection = True
        try:
            handler.wfile.write(response)
        except OSError:
            pass
    finally:
        _DRAW_RECEIVE_LOCK.release()


class SmartThermostatHandler(BaseHTTPRequestHandler):
    server_version = "SmartThermostatServer/0.1"

    def log_message(self, fmt: str, *args) -> None:  # token-safe basic logs
        if ACCESS_LOGS_ENABLED:
            print(f"{self.address_string()} - {fmt % args}")

    def do_GET(self) -> None:
        parsed = urlparse(self.path)
        path = parsed.path
        query = parse_qs(parsed.query)
        if path.startswith("/api/apps/"):
            return _draw_get(self, path, query)
        audio_path = _assistant_audio_path_from_request(path)
        if audio_path is not None:
            return _send_assistant_audio(self, audio_path, head_only=False)
        if path == "/api/house/peers":
            if not _request_client_is_loopback(self):
                return _json(self, 403, {"ok": False})
            try:
                return _json(self, 200, {"ok": True, "peers": _house_discover()})
            except OSError:
                return _json(self, 503, {"ok": False})
        if path == "/api/health":
            return _json(self, 200, {"ok": True})
        if path == "/api/ha/camera-image":
            return _serve_camera_image(self, query)
        if path == "/api/ha/camera-names":
            if not _request_client_is_loopback(self):
                return _json(self, 403, {"ok": False})
            try:
                return _json(self, 200, {"ok": True, "names": _camera_friendly_names(*_camera_context())})
            except Exception:
                return _json(self, 503, {"ok": False, "error": "Camera names unavailable."})
        if path == "/api/ha/camera-trigger-states":
            if not _request_client_is_loopback(self):
                return _json(self, 403, {"ok": False})
            try:
                return _json(self, 200, {"ok": True, "states": _camera_trigger_states(*_camera_context())})
            except Exception:
                return _json(self, 503, {"ok": False, "error": "Camera trigger states unavailable."})
        if path == "/api/photo-frame/status":
            if not _request_client_is_loopback(self):
                return _json(self, 403, {"ok": False})
            return _json(self, 200, _photo_frame_payload())
        if path == "/api/system/info":
            server_port = getattr(self.server, "server_address", (None, None))[1]
            return _json(self, 200, _system_info_payload(server_port))
        if path == "/api/system/thermal":
            thermal_protection = _thermal_protection_status()
            return _json(self, 200, {
                "ok": True,
                "thermalProtection": thermal_protection,
                "thermal_protection": thermal_protection,
            })
        if path == "/api/system/update-status":
            refresh = str((query.get("refresh") or [""])[0]).strip().lower() in {"1", "true", "yes", "on"}
            return _json(self, 200, _update_status_payload(refresh_remote=refresh))
        if path.startswith("/api/web-mirror/"):
            return _web_mirror_get(self, path)
        if path in {"/", "/config-transfer", "/config", "/config-backup", "/config/web-settings"}:
            if not _web_portal_local_request(self) or not _config_web_portal_active(touch=True):
                return _send_html(self, _config_transfer_closed_html())
            server_port = getattr(self.server, "server_address", (None, None))[1]
            if path == "/config/web-settings":
                return _send_html(self, _legacy_config_transfer_html(server_port))
            return _send_html(self, _config_transfer_html(server_port))
        if path == "/api/system/config-export":
            if not _web_portal_local_request(self) or not _config_web_portal_active(touch=True):
                self.send_error(403, "Web UI is closed")
                return
            server_port = getattr(self.server, "server_address", (None, None))[1]
            return _send_json_download(self, _config_backup_filename(), _config_export_payload(server_port))
        if path == "/api/hardware/status":
            return _json(self, 200, _hardware_status_payload(force_i2c=True))
        if path == "/api/hardware/telemetry":
            return _json(self, 200, _hardware_telemetry_payload())
        if path == "/api/screen/lock-command":
            if not _request_client_is_loopback(self):
                return _json(self, 403, {"ok": False, "error": "Screen lock commands can only be consumed by the local panel."})
            return _json(self, 200, {"ok": True, "command": _screen_lock_command_payload(),
                                     "screenLock": _screen_lock_status_payload(),
                                     "webMaintenance": _web_maintenance_state()})
        if path == "/api/hardware/temperature-sensors":
            refresh = str((query.get("refresh") or [""])[0]).strip().lower() in {"1", "true", "yes", "on"}
            return _json(self, 200, _temperature_sensor_configuration_payload(force=refresh))
        if path == "/api/hardware/motion":
            # GET is strictly read-only. Configuration is applied at startup and
            # only changed by an explicit POST from the panel or Home Assistant.
            return _json(self, 200, _motion_status_payload(apply_config=False))
        if path == "/api/history":
            requested_date = (query.get("date") or [None])[0]
            return _json(self, 200, _hvac_history_payload(requested_date))
        if path == "/api/history/dates":
            return _json(self, 200, _hvac_history_dates_payload())
        if path == "/api/settings/web/room":
            if not _config_web_portal_active(touch=True):
                return _json(self, 403, {"ok": False, "error": "Web UI is closed"})
            return _json(self, 200, _web_room_settings_payload())
        if path == "/api/config":
            if not _request_client_is_loopback(self):
                return _json(self, 403, {"ok": False, "error": "Panel configuration is local-only."})
            return _json(self, 200, _panel_config_payload())
        if path == "/api/audio/volume-lock/shared":
            if not _request_client_is_private_network(self):
                return _json(self, 403, {"ok": False})
            _volume_lock_shared_reconcile_if_due()
            return _json(self, 200, {"ok": True, "records": _volume_lock_shared_record()})
        if path == "/api/house-sync/profile":
            result = _house_sync_profile_payload()
            return _json(self, 200 if result.get("ok") else 409, result)
        if path == "/api/device-internet/config":
            return _json(self, 410, {"ok": False, "error": "Device Internet is retired. Saved settings have been retained."})
        if path == "/api/family-center/status":
            if not _request_client_is_loopback(self):
                return _json(self, 403, {"ok": False, "error": "Family Center status is local-only."})
            refresh = str((query.get("refresh") or [""])[0]).strip().lower() in {"1", "true", "yes", "on"}
            return _json(self, 200, _family_center_status_payload(force=refresh))
        if path == "/api/thermostat/status":
            return _json(self, 200, _thermostat_status_payload(refresh_runtime=False, apply_hardware=False))
        if path == "/api/sync/status":
            return _json(self, 200, _sync_status_payload())
        if path == "/api/discovery":
            return _json(self, 200, _discovery_payload())
        if path == "/api/assistant/status":
            if not _assistant_client_access_allowed(self.client_address[0] if self.client_address else ""):
                return _json(self, 403, {"ok": False, "error": "Assistant status is local-only unless the temporary config portal is open."})
            include_config = str((query.get("include_config") or [""])[0]).strip().lower() in {"1", "true", "yes", "on"}
            return _json(self, 200, _assistant_status_payload(include_config=include_config))
        if path == "/api/ha/connection":
            if not _request_client_is_loopback(self) and not _config_web_portal_active(touch=True):
                return _json(self, 403, {"ok": False, "error": "The temporary config portal is closed."})
            return _json(self, 200, _ha_connection_settings_payload())
        if path == "/api/settings/web":
            if not _config_web_portal_active(touch=True):
                return _json(self, 403, {"ok": False, "error": "The temporary config portal is closed."})
            return _json(self, 200, _config_settings_payload())
        if path == "/api/assistant/config":
            if not _config_web_portal_active(touch=True):
                return _json(self, 403, {"ok": False, "error": "The temporary config portal is closed."})
            return _json(self, 200, {"ok": True, "assistant": _assistant_config_payload()})
        if path == "/api/assistant/knowledge":
            if not _config_web_portal_active(touch=True):
                return _json(self, 403, {"ok": False, "error": "The temporary config portal is closed."})
            result = _assistant_knowledge_admin_payload()
            return _json(self, 200 if result.get("ok") else 502, result)

        file_path = _safe_join_public(path)
        if not file_path or not file_path.exists() or not file_path.is_file():
            self.send_error(404, "Not found")
            return

        content_type = mimetypes.guess_type(str(file_path))[0] or "application/octet-stream"
        data = file_path.read_bytes()
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Connection", "close")
        self.end_headers()
        self.close_connection = True
        self.wfile.write(data)

    def do_HEAD(self) -> None:
        path = urlparse(self.path).path
        audio_path = _assistant_audio_path_from_request(path)
        if audio_path is not None:
            return _send_assistant_audio(self, audio_path, head_only=True)
        self.send_error(404, "Not found")

    def do_POST(self) -> None:
        path = urlparse(self.path).path
        if path.startswith("/api/apps/"):
            return _draw_post(self, path)
        if path.startswith("/api/web-mirror/"):
            return _web_mirror_post(self, path)
        if path == photo_sync.SESSION_PATH:
            return _photo_sync_session_request(self)
        if path == "/api/photo-sync":
            return _photo_sync_request(self)
        if path == "/api/photo-frame/sync-now":
            if not _request_client_is_loopback(self):
                return _json(self, 403, {"ok": False})
            value = _photo_frame_payload()
            if _photo_sync_enabled(value["settings"]):
                _PHOTO_SYNC_WAKE.set()
                # Keep the most recent result visible while a new check is queued.
                value["syncStatus"] += " New check requested."
                value["syncRequested"] = True
            return _json(self, 200, value)
        if path == "/api/photo-frame/settings":
            if not _request_client_is_loopback(self):
                return _json(self, 403, {"ok": False, "error": "Photo frame settings are local-only."})
            try:
                length = int(self.headers.get("Content-Length", "0"))
                if self.headers.get_content_type() != "application/json" or not 0 < length <= 4096:
                    raise ValueError("Invalid request")
                self.connection.settimeout(5)
                value = _photo_save_local_settings(json.loads(self.rfile.read(length)))
                return _json(self, 200, _photo_frame_payload(value))
            except (ValueError, TypeError, OSError, KeyError) as exc:
                return _json(self, 400, {"ok": False, "error": str(exc)})
        if path in {"/api/system/config-web-portal", "/api/system/config-web-portal/close", "/api/system/config-import"} and not _web_portal_local_request(self):
            return _json(self, 403, {"ok": False, "error": "Web UI is available only on the local network."})
        if path in {settings_pin_sync.LOCAL_PATH, settings_pin_sync.CHALLENGE_PATH, settings_pin_sync.APPLY_PATH}:
            local = path == settings_pin_sync.LOCAL_PATH
            if not (_request_client_is_loopback(self) if local else _request_client_is_private_network(self)):
                return _json(self, 403, {"ok": False, "error": "Settings PIN changes are local-network only."})
            try:
                length = int(self.headers.get("Content-Length", "0"))
                if self.headers.get_content_type() != "application/json" or not 0 < length <= 1024:
                    raise ValueError("Invalid Settings PIN request.")
                self.connection.settimeout(5)
                body = json.loads(self.rfile.read(length))
                if local:
                    result = _change_settings_pin(body)
                elif path == settings_pin_sync.CHALLENGE_PATH:
                    result = settings_pin_sync.issue_challenge(body, self.client_address[0], _HOUSE_ID)
                else:
                    result = _receive_settings_pin(body, self.client_address[0])
                return _json(self, 200, result)
            except (ValueError, TypeError) as exc:
                return _json(self, 400, {"ok": False, "error": str(exc)})
            except Exception:
                return _json(self, 503, {"ok": False, "error": "Settings PIN operation could not be confirmed."})

        if path not in {"/api/house/panel", "/api/security/settings/verify", "/api/config/alarm", "/api/config", "/api/thermostat/status", "/api/thermostat/control", "/api/thermostat/run-schedule", "/api/system/fetch-update", "/api/system/reboot", "/api/system/config-web-portal", "/api/system/config-web-portal/close", "/api/system/config-export-usb", "/api/system/config-import", "/api/system/config-import-usb", "/api/hardware/relay", "/api/hardware/rgb", "/api/hardware/release", "/api/hardware/motion", "/api/hardware/temperature-sensors", "/api/screen/lock-status", "/api/screen/lock-control", "/api/ha/covers", "/api/ha/cover/action", "/api/ha/cover/states", "/api/ha/entities", "/api/ha/entity/state", "/api/ha/device-lockout/action", "/api/ha/alexa-lockout/devices", "/api/ha/weather/state", "/api/ha/media_players", "/api/ha/media/action", "/api/ha/media/group", "/api/ha/media/states", "/api/ha/audio/controls", "/api/ha/audio/control_states", "/api/ha/audio/control/action", "/api/ha/audio/switch_states", "/api/ha/audio/switch/action", "/api/ha/alarm/states", "/api/ha/alarm/action", "/api/ha/binary_sensor/states", "/api/ha/light/states", "/api/ha/light/action", "/api/ha/room/states", "/api/ha/room/action", "/api/device-internet/config", "/api/device-internet/config/sync", "/api/audio/volume-lock/shared", "/api/audio/volume-lock/shared/sync", "/api/sync/thermostats", "/api/sync/apply", "/api/house-sync/apply", "/api/sync/dispatch", "/api/sync/arm", "/api/assistant/process", "/api/assistant/playback", "/api/assistant/config", "/api/assistant/knowledge", "/api/settings/web", "/api/settings/feature-config", "/api/settings/web/room", "/api/settings/house-sync", "/api/ha/connection"}:
            self.send_error(404, "Not found")
            return

        if path in {"/api/config", "/api/config/alarm", "/api/security/settings/verify"} and not _request_client_is_loopback(self):
            return _json(self, 403, {"ok": False, "error": "Panel configuration is local-only."})

        if path == "/api/house/panel":
            if not _request_client_is_private_network(self) or self.headers.get_content_type() != "application/json":
                return _json(self, 403, {"ok": False})
            try:
                length = int(self.headers.get("Content-Length", "0"))
                if not 0 < length <= 512:
                    raise ValueError()
                result = _house_panel(json.loads(self.rfile.read(length)))
            except (ValueError, TypeError):
                return _json(self, 400, {"ok": False})
            return _json(self, 200, result)

        try:
            length = int(self.headers.get("Content-Length", "0"))
            payload = json.loads(self.rfile.read(length).decode("utf-8") or "{}")

            if path in _WEB_MAINTENANCE_ACTION_PATHS:
                _require_ha_actions_available()

            if path in {"/api/audio/volume-lock/shared", "/api/audio/volume-lock/shared/sync"}:
                if not (_request_client_is_loopback(self) if path.endswith("/shared") else _request_client_is_private_network(self)):
                    return _json(self, 403, {"ok": False})
                try:
                    result = _volume_lock_shared_apply(payload, incoming=path.endswith("/sync"))
                except (ValueError, TypeError) as exc:
                    return _json(self, 400, {"ok": False, "error": str(exc)})
                return _json(self, 200, result)

            if path in {"/api/device-internet/config", "/api/device-internet/config/sync"}:
                return _json(self, 410, {"ok": False, "error": "Device Internet is retired. Saved settings have been retained."})

            if path == "/api/assistant/process":
                if not _assistant_client_access_allowed(self.client_address[0] if self.client_address else ""):
                    return _json(self, 403, {"ok": False, "error": "Assistant commands are local-only unless the temporary config portal is open."})
                result = _assistant_process_payload(payload)
                status = 200 if result.get("ok") else (409 if result.get("busy") else 400)
                return _json(self, status, result)

            if path == "/api/assistant/playback":
                if not _assistant_client_access_allowed(self.client_address[0] if self.client_address else ""):
                    return _json(self, 403, {"ok": False, "error": "Assistant playback updates are local-only."})
                result = _assistant_external_playback_payload(payload)
                return _json(self, 200 if result.get("ok") else 409 if result.get("stale") else 400, result)

            if path == "/api/ha/connection":
                if not _request_client_is_loopback(self) and not _config_web_portal_active(touch=True):
                    return _json(self, 403, {"ok": False, "error": "The temporary config portal is closed."})
                try:
                    result = _ha_connection_settings_save(payload)
                except (ValueError, RuntimeError, TimeoutError) as exc:
                    return _json(self, 400, {"ok": False, "error": str(exc)})
                return _json(self, 200, result)

            if path == "/api/settings/web":
                try:
                    result = _config_settings_save(payload)
                except ValueError as exc:
                    result = {"ok": False, "error": str(exc)}
                return _json(self, 200 if result.get("ok") else 400, result)

            if path == "/api/assistant/config":
                try:
                    result = _assistant_update_config(payload)
                except ValueError as exc:
                    result = {"ok": False, "error": str(exc)}
                return _json(self, 200 if result.get("ok") else 400, result)

            if path == "/api/assistant/knowledge":
                result = _assistant_knowledge_admin_update(payload)
                return _json(self, 200 if result.get("ok") else 400, result)

            if path == "/api/settings/house-sync":
                if not _config_web_portal_active(touch=True):
                    return _json(self, 403, {"ok": False, "error": "The temporary config portal is closed."})
                result = _apply_house_sync_payload(payload)
                return _json(self, 200 if result.get("ok") else 400, result)

            if path == "/api/house-sync/apply":
                if not _request_client_is_loopback(self):
                    return _json(self, 403, {"ok": False, "error": "House Sync can only be started from this thermostat screen."})
                result = _apply_house_sync_payload(payload)
                return _json(self, 200 if result.get("ok") else 400, result)

            if path == "/api/settings/web/room":
                if not _config_web_portal_active(touch=True):
                    return _json(self, 403, {"ok": False, "error": "Web UI is closed"})
                try:
                    return _json(self, 200, _web_room_settings_update(payload))
                except (ValueError, TypeError) as exc:
                    return _json(self, 409, {"ok": False, "error": str(exc)})

            if path == "/api/security/settings/verify":
                try:
                    return _json(self, 200, _verify_settings_pin(payload))
                except RuntimeError:
                    return _json(self, 503, {"ok": False, "error": "Saved settings configuration is unavailable"})

            if path == "/api/config/alarm":
                if not isinstance(payload, dict):
                    return _json(self, 400, {"ok": False, "error": "Expected an alarm entity selection"})
                try:
                    return _json(self, 200, _alarm_assignment_payload(payload))
                except ValueError as exc:
                    return _json(self, 400, {"ok": False, "error": str(exc)})

            if path == "/api/config":
                config_payload = payload.get("config", payload) if isinstance(payload, dict) else {}
                if not isinstance(config_payload, dict):
                    return _json(self, 400, {"ok": False, "error": "config must be an object"})
                expected_version = payload.get("expectedVersion", payload.get("baseVersion")) if isinstance(payload, dict) else None
                with _PANEL_CONFIG_LOCK:
                    if expected_version is not None:
                        current_version = int(_read_panel_config_record().get("version", 0) or 0)
                        if type(expected_version) is not int or expected_version != current_version:
                            return _json(self, 409, {"ok": False, "error": "Config changed since it was loaded. Refresh before saving.", "currentVersion": current_version})
                    record = _write_panel_config_record(
                        config_payload,
                        allow_external_air_source_change=bool(payload.get("authoritativeExternalAir")),
                        allow_alarm_code=bool(payload.get("authoritativeAlarmCode")),
                    )
                return _json(self, 200, {"ok": True, "version": record["version"], "updatedAt": record["updatedAt"], "config": record["config"]})

            if path == "/api/thermostat/run-schedule":
                result = _run_thermostat_schedule_payload(payload)
                return _json(self, 200 if result.get("ok") else 400, result)

            if path == "/api/system/fetch-update":
                # House update requests are scoped to the freshly discovered
                # peer instance. Ordinary local and HA firmware requests keep
                # their existing behavior; a peer must never fan out again.
                if isinstance(payload, dict) and "houseId" in payload:
                    if not _request_client_is_private_network(self):
                        return _json(self, 403, {"ok": False, "error": "Peer updates are local network only."})
                    if payload["houseId"] != _HOUSE_ID:
                        return _json(self, 409, {"ok": False, "error": "Thermostat instance changed. Scan again."})
                result = _fetch_update_payload()
                return _json(self, 200 if result.get("ok") else 500, result)

            if path == "/api/system/reboot":
                result = _reboot_payload()
                return _json(self, 200 if result.get("ok") else 500, result)

            if path == "/api/system/config-web-portal":
                server_port = getattr(self.server, "server_address", (None, None))[1]
                result = _config_web_portal_payload(server_port)
                return _json(self, 200 if result.get("ok") else 500, result)

            if path == "/api/system/config-web-portal/close":
                result = _config_web_portal_stop_payload()
                return _json(self, 200 if result.get("ok") else 500, result)

            if path == "/api/system/config-export-usb":
                server_port = getattr(self.server, "server_address", (None, None))[1]
                result = _config_export_usb_payload(server_port)
                return _json(self, 200 if result.get("ok") else 400, result)

            if path == "/api/system/config-import":
                if not _config_web_portal_active(touch=True):
                    return _json(self, 403, {"ok": False, "error": "Web UI is closed. Open Web UI again on the thermostat panel."})
                result = _config_import_payload(payload)
                return _json(self, 200 if result.get("ok") else 400, result)

            if path == "/api/system/config-import-usb":
                result = _config_import_usb_payload()
                return _json(self, 200 if result.get("ok") else 400, result)

            if path == "/api/hardware/temperature-sensors":
                try:
                    result = _save_temperature_sensor_config(payload)
                except ValueError as exc:
                    result = {"ok": False, "error": str(exc)}
                return _json(self, 200 if result.get("ok") else 400, result)

            if path == "/api/hardware/relay":
                return _json(self, 200, _set_manual_relay(payload.get("relay", ""), bool(payload.get("on"))))

            if path == "/api/hardware/rgb":
                return _json(self, 200, _set_rgb_hardware(bool(payload.get("on")), payload.get("color")))

            if path == "/api/hardware/release":
                return _json(self, 200, _release_manual_hardware())

            if path == "/api/hardware/motion":
                return _json(self, 200, _set_motion_hardware(payload))

            if path == "/api/screen/lock-status":
                if not _request_client_is_loopback(self):
                    return _json(self, 403, {"ok": False, "error": "Screen lock status can only be reported by the local panel."})
                return _json(self, 200, _set_screen_lock_status(payload))

            if path == "/api/screen/lock-control":
                result = _request_screen_lock_control(payload)
                return _json(self, 200 if result.get("ok") else 409, result)

            if path == "/api/thermostat/status":
                return _json(self, 200, _thermostat_status_payload(refresh_runtime=False, apply_hardware=False))

            if path == "/api/thermostat/control":
                return _json(self, 200, _handle_thermostat_update(payload))

            if path == "/api/sync/arm":
                result = _set_sync_arm(payload)
                return _json(self, 200 if result.get("ok") else 400, result)

            if path == "/api/ha/covers":
                covers = _fetch_ha_covers(payload.get("url", ""), payload.get("token", ""))
                return _json(self, 200, {"ok": True, "covers": covers, "count": len(covers)})

            if path == "/api/ha/entities":
                entities = _fetch_ha_entities(
                    payload.get("url", ""),
                    payload.get("token", ""),
                    payload.get("domains", []),
                )
                return _json(self, 200, {"ok": True, "entities": entities, "count": len(entities)})

            if path == "/api/ha/entity/state":
                entity = _fetch_ha_entity_state(
                    payload.get("url", ""),
                    payload.get("token", ""),
                    payload.get("entityId", ""),
                )
                return _json(self, 200, {"ok": True, "entity": entity})

            if path == "/api/settings/feature-config":
                if not _request_client_is_loopback(self):
                    return _json(self, 403, {"ok": False, "error": "Feature settings are local-only."})
                return _json(self, 200, _save_panel_feature_config(payload))

            if path == "/api/ha/device-lockout/action":
                if not _request_client_is_loopback(self):
                    return _json(self, 403, {"ok": False, "error": "Device lockout is local-only."})
                control = _device_lockout_action(payload)
                return _json(self, 200, {"ok": True, "control": control})

            if path == "/api/ha/alexa-lockout/devices":
                result = _fetch_ha_alexa_lockout_devices(
                    payload.get("url", ""),
                    payload.get("token", ""),
                )
                return _json(self, 200, {"ok": True, **result})

            if path == "/api/sync/thermostats":
                peers = _fetch_ha_sync_thermostats(
                    payload.get("url", ""),
                    payload.get("token", ""),
                    payload.get("selected", payload.get("selectedEntities", [])),
                    str((_read_thermostat_record().get("thermostat") or {}).get("name") or ""),
                )
                return _json(self, 200, {"ok": True, "thermostats": peers, "count": len(peers)})

            if path == "/api/sync/dispatch":
                # The wall screen can be tapped again immediately after Sync. If
                # its arm request and command arrive on separate server threads,
                # make the command deterministic by arming here only when needed.
                if bool(payload.get("ensureArmed")) and not _sync_status_payload().get("active"):
                    arm_result = _set_sync_arm({
                        "action": "arm",
                        "durationSeconds": payload.get("durationSeconds", SYNC_ARM_DURATION_SECONDS),
                        "source": payload.get("source", "touchscreen"),
                    })
                    if not arm_result.get("ok"):
                        return _json(self, 400, arm_result)
                raw_changes = payload.get("changes") if isinstance(payload.get("changes"), dict) else payload
                changes = _sync_changes_from_control_payload(raw_changes, {})
                result = _schedule_armed_thermostat_sync(changes)
                return _json(self, 200 if result.get("ok") else 400, result)

            if path == "/api/sync/apply":
                result = _call_ha_sync_thermostat_services(
                    payload.get("url", ""),
                    payload.get("token", ""),
                    payload.get("entityIds", []),
                    mode=payload.get("mode", payload.get("hvacMode", payload.get("hvac_mode"))),
                    target_temp=payload.get("targetTemp", payload.get("target_temperature", payload.get("temperature"))),
                    preset_mode=payload.get("presetMode", payload.get("preset_mode", payload.get("preset"))),
                    peer_metadata=payload.get("peers") if isinstance(payload.get("peers"), list) else None,
                )
                return _json(self, 200 if result.get("ok") else 500, result)

            if path == "/api/ha/weather/state":
                weather = _fetch_ha_weather_state(
                    payload.get("url", ""),
                    payload.get("token", ""),
                    payload.get("entityId", "weather.home"),
                )
                return _json(self, 200, {"ok": True, "weather": weather})

            if path == "/api/ha/alarm/states":
                alarms = _fetch_ha_alarm_states_for_entities(
                    payload.get("url", ""),
                    payload.get("token", ""),
                    payload.get("entityIds", []),
                )
                return _json(self, 200, {"ok": True, "alarms": alarms, "count": len(alarms)})

            if path == "/api/ha/alarm/action":
                alarm = _call_alarm_service(
                    payload.get("url", ""),
                    payload.get("token", ""),
                    payload.get("entityId", ""),
                    payload.get("action", ""),
                    payload.get("code", ""),
                    payload.get("confirmation"),
                    payload.get("source", ""),
                )
                return _json(self, 200, {"ok": True, "alarm": alarm})

            if path == "/api/ha/binary_sensor/states":
                sensors = _fetch_ha_binary_sensor_states_for_entities(
                    payload.get("url", ""),
                    payload.get("token", ""),
                    payload.get("entityIds", []),
                )
                return _json(self, 200, {"ok": True, "sensors": sensors, "count": len(sensors)})

            if path == "/api/ha/light/states":
                lights = _fetch_ha_light_states_for_entities(
                    payload.get("url", ""),
                    payload.get("token", ""),
                    payload.get("entityIds", []),
                    bool(payload.get("fresh", False)),
                )
                return _json(self, 200, {"ok": True, "lights": lights, "count": len(lights)})

            if path == "/api/ha/light/action":
                light = _call_light_service(
                    payload.get("url", ""),
                    payload.get("token", ""),
                    payload.get("entityId", ""),
                    payload.get("action", "on"),
                    payload.get("brightness"),
                    payload.get("color"),
                    payload.get("transition"),
                    bool(payload.get("refresh", True)),
                )
                return _json(self, 200, {"ok": True, "light": light})

            if path == "/api/ha/room/states":
                controls = _fetch_ha_room_control_states_for_entities(
                    payload.get("url", ""),
                    payload.get("token", ""),
                    payload.get("entityIds", []),
                )
                return _json(self, 200, {"ok": True, "controls": controls, "count": len(controls)})

            if path == "/api/ha/room/action":
                control = _call_room_control_service(
                    payload.get("url", ""),
                    payload.get("token", ""),
                    payload.get("entityId", ""),
                    payload.get("action", "toggle"),
                    payload.get("code", ""),
                    payload.get("position"),
                )
                return _json(self, 200, {"ok": True, "control": control})

            if path == "/api/ha/cover/states":
                covers = _fetch_ha_cover_states_for_entities(
                    payload.get("url", ""),
                    payload.get("token", ""),
                    payload.get("entityIds", []),
                )
                return _json(self, 200, {"ok": True, "covers": covers, "count": len(covers)})

            if path == "/api/ha/media_players":
                players = _fetch_ha_media_players(payload.get("url", ""), payload.get("token", ""))
                return _json(self, 200, {"ok": True, "players": players, "count": len(players)})

            if path == "/api/ha/media/states":
                players = _fetch_ha_media_states_for_entities(
                    payload.get("url", ""),
                    payload.get("token", ""),
                    payload.get("entityIds", []),
                )
                return _json(self, 200, {"ok": True, "players": players, "count": len(players)})

            if path == "/api/ha/audio/controls":
                controls = _fetch_ha_audio_controls(
                    payload.get("url", ""),
                    payload.get("token", ""),
                    payload.get("mediaPlayerId", ""),
                    payload.get("mediaPlayerName", ""),
                )
                return _json(self, 200, {"ok": True, "controls": controls})

            if path == "/api/ha/audio/control_states":
                controls = _fetch_ha_audio_control_states(
                    payload.get("url", ""),
                    payload.get("token", ""),
                    payload.get("controls", {}),
                )
                return _json(self, 200, {"ok": True, "controls": controls})

            if path == "/api/ha/audio/switch_states":
                controls = _fetch_ha_switch_control_states(
                    payload.get("url", ""),
                    payload.get("token", ""),
                    payload.get("controls", {}),
                )
                return _json(self, 200, {"ok": True, "controls": controls})

            if path == "/api/ha/audio/control/action":
                control = _call_number_service(
                    payload.get("url", ""),
                    payload.get("token", ""),
                    payload.get("entityId", ""),
                    payload.get("value"),
                )
                return _json(self, 200, {"ok": True, "control": control})

            if path == "/api/ha/audio/switch/action":
                control = _call_switch_service(
                    payload.get("url", ""),
                    payload.get("token", ""),
                    payload.get("entityId", ""),
                    payload.get("action", "toggle"),
                )
                return _json(self, 200, {"ok": True, "control": control})

            if path == "/api/ha/media/group":
                result = _call_media_group_service(
                    payload.get("url", ""),
                    payload.get("token", ""),
                    payload.get("members", []),
                    payload.get("coordinatorId", ""),
                    payload.get("action", "toggle"),
                )
                return _json(self, 200, {"ok": True, **result})

            if path == "/api/ha/media/action":
                state = _call_media_service(
                    payload.get("url", ""),
                    payload.get("token", ""),
                    payload.get("entityId", ""),
                    payload.get("action", ""),
                    payload.get("value"),
                )
                return _json(self, 200, {"ok": True, "state": state})

            state = _call_cover_service(
                payload.get("url", ""),
                payload.get("token", ""),
                payload.get("entityId", ""),
                payload.get("action", ""),
                payload.get("position"),
            )
            return _json(self, 200, {"ok": True, "state": state})
        except WebMaintenanceError:
            _json(self, 409, {"ok": False, "haActionsPaused": True, "error": WEB_MAINTENANCE_MESSAGE})
        except Exception as exc:
            _json(self, 502, {"ok": False, "error": str(exc)})


def main() -> None:
    global _SERVER_PORT
    parser = argparse.ArgumentParser(description="Run the Smart Thermostat local server")
    parser.add_argument("--host", default="0.0.0.0")
    parser.add_argument("--port", type=int, default=int(os.environ.get("PORT", "8080")))
    args = parser.parse_args()
    _SERVER_PORT = int(args.port)
    _recover_interrupted_config_restore()

    class SmartThermostatHTTPServer(ThreadingHTTPServer):
        daemon_threads = True
        allow_reuse_address = True
        request_queue_size = 32

    def _clean_shutdown(signum=None, frame=None):
        _CONTROL_LOOP_STOP.set()
        _PHOTO_SYNC_STOP.set()
        _PHOTO_SHARE_WAKE.set()
        _PHOTO_SYNC_WAKE.set()
        _flush_thermostat_state_to_disk()
        _flush_hvac_history_to_disk()
        if signum is not None:
            raise SystemExit(0)

    atexit.register(_flush_thermostat_state_to_disk)
    atexit.register(_flush_hvac_history_to_disk)
    try:
        signal.signal(signal.SIGTERM, _clean_shutdown)
        signal.signal(signal.SIGINT, _clean_shutdown)
    except Exception:
        pass

    _initialize_motion_hardware()
    _start_thermostat_control_loop()
    try:
        _PHOTO_STORE.seed_artwork(Path(__file__).resolve().parent / "artwork")
    except (OSError, ValueError, ImportError) as exc:
        print("Artwork initialization failed:", type(exc).__name__, flush=True)
    threading.Thread(target=_photo_share_loop, name="photo-sharing-coordinator", daemon=True).start()
    threading.Thread(target=_photo_sync_loop, name="photo-sync-coordinator", daemon=True).start()

    httpd = SmartThermostatHTTPServer((args.host, args.port), SmartThermostatHandler)
    if args.host == "0.0.0.0":
        global _APPS_PORT
        _APPS_PORT = httpd.server_port
        threading.Thread(target=apps_discovery.responder, args=(_HOUSE_ID, _APPS_PORT,
            lambda: _read_thermostat_record()["thermostat"].get("name") or "Thermostat", lambda: True),
            name="apps-discovery", daemon=True).start()
        threading.Thread(target=_house_responder, args=(httpd.server_port,), name="house-discovery", daemon=True).start()
    print(f"Smart Thermostat server running at http://{args.host}:{args.port}")
    print("Open http://localhost:%s" % args.port)
    try:
        httpd.serve_forever()
    finally:
        _CONTROL_LOOP_STOP.set()
        _flush_thermostat_state_to_disk()
        _flush_hvac_history_to_disk()


if __name__ == "__main__":
    main()
