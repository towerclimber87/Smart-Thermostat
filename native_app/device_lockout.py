"""Per-panel screen-lockout records. Legacy Alexa selections remain intact."""
from __future__ import annotations
import copy
import re

DOMAINS = ("light", "switch", "input_boolean")
ALEXA_KEY = "alexaLockoutSwitchEntitiesV2"
DEVICE_KEY = "deviceLockoutEntitiesV1"


def normalize(item, *, alexa=False):
    if not isinstance(item, dict):
        return None
    eid = str(item.get("entityId") or item.get("entity_id") or "").strip()
    domain, sep, object_id = eid.partition(".")
    if not sep or not re.fullmatch(r"[a-z0-9_]+", object_id) or domain not in DOMAINS or (alexa and domain != "switch"):
        return None
    result = copy.deepcopy(item)
    name = str(item.get("name") or item.get("friendly_name") or item.get("controlName") or eid).strip() or eid
    state = str(item.get("lockedState") or "off").lower()
    result.update(entityId=eid, name=name, controlName=str(item.get("controlName") or name),
                  lockedState=state if state in ("on", "off") else "off",
                  alexa=bool(alexa))
    return result


def records(ha):
    ha = ha if isinstance(ha, dict) else {}
    result = {}
    for key, alexa in ((ALEXA_KEY, True), (DEVICE_KEY, False)):
        raw = ha.get(key)
        for item in raw if isinstance(raw, list) else []:
            entry = normalize(item, alexa=alexa)
            if entry:
                result.setdefault(entry["entityId"], entry)
    return list(result.values())


def save_records(ha, entries):
    chosen = {}
    for raw in entries:
        entry = normalize(raw, alexa=bool(raw.get("alexa"))) if isinstance(raw, dict) else None
        if entry:
            chosen.setdefault(entry["entityId"], entry)
    for key, alexa in ((ALEXA_KEY, True), (DEVICE_KEY, False)):
        values = []
        for entry in chosen.values():
            if entry["alexa"] != alexa:
                continue
            entry = copy.deepcopy(entry)
            entry.pop("alexa", None)
            values.append(entry)
        ha[key] = values
    ha["alexaLockoutSchemaVersion"] = 2
