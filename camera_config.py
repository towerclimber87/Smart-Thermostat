"""Device-local camera settings and edge-trigger logic (no Qt or network)."""
import re

PAGE_SIZES = (2, 4, 6, 8, 10)
MAX_CAMERAS = 30
MAX_TRIGGERS = 16
MAX_TRIGGER_CAMERAS = 2
MIN_TIMEOUT, MAX_TIMEOUT = 5, 300
ENTITY = re.compile(r"[a-z0-9_]+\.[a-z0-9_]+")
INVALID_STATES = {"", "unknown", "unavailable", "none"}
DEFAULT = {"enabled": False, "cameras": [], "pageSize": 4,
           "triggerEnabled": False, "triggers": [], "triggerCameras": [], "timeoutSeconds": 30}


def entity_id(value, camera=False):
    return isinstance(value, str) and len(value) <= 255 and bool(ENTITY.fullmatch(value)) and (not camera or value.startswith("camera."))


def display_name(eid, name=None):
    """Use the HA friendly name; humanize only when HA has no friendly name."""
    value = str(name or "").strip()
    if not value or value == eid:
        value = str(eid).split(".", 1)[-1].replace("_", " ").strip().title()
    return value[:120]


def _entries(value, limit, *, camera=False, trigger=False):
    if not isinstance(value, list) or len(value) > limit:
        raise ValueError(f"Select at most {limit} entries.")
    entries = []
    seen = set()
    for entry in value:
        if not isinstance(entry, dict) or not entity_id(entry.get("entityId"), camera):
            raise ValueError("Invalid Home Assistant entity.")
        eid = entry["entityId"]
        if eid in seen:
            raise ValueError("Duplicate camera or trigger entity.")
        seen.add(eid)
        row = {"entityId": eid, "name": display_name(eid, entry.get("friendly_name") or entry.get("name"))}
        if trigger:
            state = entry.get("state", "*")
            if not isinstance(state, str) or not state.strip() or len(state) > 100 or state.lower() in INVALID_STATES:
                raise ValueError("Choose a valid trigger state.")
            row["state"] = state.strip().lower()
        entries.append(row)
    return entries


def validate(raw):
    if not isinstance(raw, dict) or set(raw) - set(DEFAULT):
        raise ValueError("Invalid Camera settings.")
    data = {**DEFAULT, **raw}
    if any(type(data[k]) is not bool for k in ("enabled", "triggerEnabled")):
        raise ValueError("Camera switches must be enabled or disabled.")
    if type(data["pageSize"]) is not int or data["pageSize"] not in PAGE_SIZES:
        raise ValueError("Choose 2, 4, 6, 8 or 10 cameras per page.")
    if type(data["timeoutSeconds"]) is not int or not MIN_TIMEOUT <= data["timeoutSeconds"] <= MAX_TIMEOUT:
        raise ValueError("Trigger timeout must be 5–300 seconds.")
    data["cameras"] = _entries(data["cameras"], MAX_CAMERAS, camera=True)
    data["triggers"] = _entries(data["triggers"], MAX_TRIGGERS, trigger=True)
    data["triggerCameras"] = _entries(data["triggerCameras"], MAX_TRIGGER_CAMERAS, camera=True)
    if data["enabled"] and not data["cameras"]:
        raise ValueError("Select at least one camera before enabling Camera.")
    if data["enabled"] and data["triggerEnabled"] and not (data["triggers"] and data["triggerCameras"]):
        raise ValueError("Select trigger entries and one or two trigger cameras.")
    return data


def get(config):
    # An old or damaged setting must never enable camera networking by accident.
    try:
        return validate((config or {}).get("camera") or {})
    except (ValueError, TypeError, AttributeError):
        return validate({})


def allowed_ids(settings):
    if not settings["enabled"]:
        return set()
    entries = settings["cameras"] + (settings["triggerCameras"] if settings["triggerEnabled"] else [])
    return {x["entityId"] for x in entries}


def page_count(count, size):
    return max(1, (count + size - 1) // size)


def page_entries(entries, size, page):
    page = min(max(0, page), page_count(len(entries), size) - 1)
    return entries[page*size:(page+1)*size]


def grid_shape(count):
    if count <= 2:
        return (1, max(1, count))
    if count >= 9:
        return (3, 3 if count == 9 else 4)
    return (2, (count + 1) // 2)


class TriggerEdges:
    """Only a new state transition fires. First samples/reconnects seed state."""
    def __init__(self):
        self.previous = {}

    def reset(self):
        self.previous.clear()

    def update(self, entries, values):
        fired = []
        for row in entries:
            eid = row["entityId"]
            raw = values.get(eid)
            state = raw.strip().lower() if isinstance(raw, str) else ""
            old = self.previous.get(eid)
            if state in INVALID_STATES:
                self.previous.pop(eid, None)
                continue
            self.previous[eid] = state
            if old is not None and old != state and row["state"] in ("*", state):
                fired.append(eid)
        return fired
