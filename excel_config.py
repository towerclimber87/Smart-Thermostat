"""Bounded, page-scoped XLSX configuration exchange for the thermostat.

The deployed Python server creates and reads workbooks in memory. The editable
rows are a projection of existing config, not a replacement for other settings.
No workbook contains existing Room PINs or credentials.
"""
from __future__ import annotations

import copy
import hashlib
import io
import json
import re
import time
import zipfile
import xml.etree.ElementTree as ET
from pathlib import PurePosixPath

PROFILES = {
    "Blinds": ("blinds", "blinds", "Blind", 6, {"cover"}),
    "Lights": ("lights", "lights", "Light", 12, {"light", "switch"}),
    "Room": ("roomControl", "controls", "Control", 12,
             {"switch", "input_boolean", "button", "input_button", "fan", "cover", "light", "lock", "scene", "script", "media_player", "vacuum"}),
}
MAX_ROOMS = 50
MAX_ROWS = 700
MAX_BYTES = 4 * 1024 * 1024
FORMAT = "IHA-Thermostat-Excel-1"
HEADERS = ("Room", "Entry name", "Home Assistant entity ID", "Room reference", "Entry reference")
CODE_HEADERS = ("Existing code", "Code action", "New 4-digit code", "Protect action 1", "Protect action 2", "Protect action 3")
ACTIONS = {"On": "on", "Off": "off", "Open": "open", "Close": "close", "Lock": "lock", "Unlock": "unlock",
           "Press": "press", "Run": "run", "Play/Pause": "play_pause", "Start": "start", "Return Home": "return_to_base", "Stop": "stop"}
ACTION_NAMES = {value: label for label, value in ACTIONS.items()}
EID_RE = re.compile(r"^[a-z0-9_]+\.[a-z0-9_]+$")
META_SHEET = "_IHA"
HEADER_ROW = 5
FIRST_ROW = HEADER_ROW + 1


class WorkbookError(ValueError):
    pass


def _openpyxl():
    try:
        import openpyxl
        return openpyxl
    except ImportError as exc:
        raise WorkbookError("Excel support is not installed. Install python3-openpyxl using the thermostat installer.") from exc


def _profile(page):
    if page not in PROFILES:
        raise WorkbookError("Excel is available only on Blinds, Lights and Room.")
    return PROFILES[page]


def _section(config, page):
    key, items, _, _, _ = _profile(page)
    section = (config or {}).get(key)
    if not isinstance(section, dict):
        section = {}
    rooms = section.get("rooms")
    if not isinstance(rooms, dict) or not rooms:
        # The same empty-room model the native manager creates.
        if rooms is not None and not isinstance(rooms, dict):
            raise WorkbookError("Saved room configuration is malformed.")
        return {**section, "room": "living", "rooms": {"living": {"label": "Living Room", items: []}}}
    for room in rooms.values():
        if not isinstance(room, dict) or not isinstance(room.get(items, []), list) or any(not isinstance(x, dict) for x in room.get(items, [])):
            raise WorkbookError("Saved room configuration is malformed. Correct it on the panel first.")
    return section


def _room_label(key, room):
    return str(room.get("label") or str(key).replace("-", " ").title())


def _entry_name(entry, prefix, i):
    return str(entry.get("name") or entry.get("haName") or f"{prefix} {i+1}")


def _entity(entry):
    return str(entry.get("haEntityId") or "")


def _domain(entry):
    eid = _entity(entry)
    return str(entry.get("domain") or (eid.split(".", 1)[0] if "." in eid else "switch")).lower()


def choices(domain):
    return {
        "lock": ("lock", "unlock"), "cover": ("open", "close"),
        "button": ("press",), "input_button": ("press",),
        "scene": ("run",), "script": ("run",),
        "media_player": ("on", "off", "play_pause"), "vacuum": ("start", "return_to_base", "stop"),
    }.get(domain, ("on", "off"))


def policy_actions(entry):
    if not str(entry.get("accessCode") or ""):
        return ()
    valid = choices(_domain(entry))
    raw = entry.get("codeRequiredStates")
    if isinstance(raw, dict):
        return tuple(a for a in valid if raw.get(a))
    if isinstance(raw, (list, tuple)):
        selected = {str(a).strip().lower() for a in raw}
        return tuple(a for a in valid if a in selected)
    return ("unlock",) if _domain(entry) == "lock" else valid


def _revision(entry):
    try:
        return max(0, int(entry.get("codePolicyRevision") or 0))
    except (ValueError, TypeError):
        return 0


def references(config, page):
    """Stable within the layout fingerprint, even for legacy missing/duplicate IDs."""
    _, items, prefix, _, _ = _profile(page)
    sec = _section(config, page)
    rooms, entries = {}, {}
    for i, (key, room) in enumerate(sorted(sec["rooms"].items()), 1):
        rref = f"R{i}"
        rooms[rref] = (key, room)
        for j, entry in enumerate(room.get(items, []), 1):
            entries[f"{rref}-E{j}"] = (rref, key, j-1, entry)
    return sec, rooms, entries


def fingerprint(config, page):
    _, items, prefix, _, _ = _profile(page)
    _, rooms, _ = references(config, page)
    # Exclude runtime selection, state, brightness and actual PIN values. PIN
    # edits are revisioned by the native and web settings paths; exporting a
    # hash of four-digit secrets would permit guessing them offline.
    projection = []
    for ref, (key, room) in rooms.items():
        rows = []
        for i, entry in enumerate(room.get(items, [])):
            item = [entry.get("id"), _entry_name(entry, prefix, i), _entity(entry), _domain(entry)]
            if page == "Room":
                item.extend([bool(entry.get("accessCode")), _revision(entry), policy_actions(entry)])
            rows.append(item)
        projection.append([key, _room_label(key, room), rows])
    return hashlib.sha256(json.dumps(projection, ensure_ascii=True, separators=(",", ":")).encode()).hexdigest()


def panel_key(serial):
    return hashlib.sha256(("iha-excel:" + str(serial)).encode()).hexdigest()


def _literal(cell, value):
    # A configured name beginning with =, +, - or @ is data, not a formula.
    if isinstance(value, str):
        cell.value = value
        cell.data_type = "s"
    else:
        cell.value = value


def export_workbook(config, page, serial, catalog=(), catalog_available=False):
    x = _openpyxl()
    from openpyxl.styles import Alignment, Font, PatternFill
    from openpyxl.worksheet.datavalidation import DataValidation
    from openpyxl.workbook.defined_name import DefinedName
    from openpyxl.utils import get_column_letter

    _, items, prefix, _, domains = _profile(page)
    sec, room_refs, entry_refs = references(config, page)
    headers = HEADERS + (CODE_HEADERS if page == "Room" else ())
    wb = x.Workbook()
    ws = wb.active
    ws.title = page
    ws.sheet_view.showGridLines = False
    ws.freeze_panes = "C6"
    last = len(headers)
    ws.merge_cells(start_row=1, start_column=1, end_row=1, end_column=last)
    _literal(ws.cell(1, 1), f"{page} configuration")
    ws.cell(1, 1).font = Font(name="Calibri", size=18, bold=True, color="FFFFFF")
    ws.cell(1, 1).fill = PatternFill("solid", fgColor="24494D")
    ws.row_dimensions[1].height = 32
    ws.merge_cells(start_row=2, start_column=1, end_row=2, end_column=last)
    _literal(ws.cell(2, 1), "Room heading in column A; its device entries go underneath in B and C. Delete the whole group to remove a room.")
    ws.merge_cells(start_row=3, start_column=1, end_row=3, end_column=last)
    _literal(ws.cell(3, 1), "New rows: leave reference cells blank. Keep existing references unchanged. See Instructions and Entities.")
    for i in (2, 3):
        ws.cell(i, 1).alignment = Alignment(vertical="center", wrap_text=True)
        ws.cell(i, 1).font = Font(name="Calibri", size=11, color="334155")
        ws.row_dimensions[i].height = 26
    for j, label in enumerate(headers, 1):
        c = ws.cell(HEADER_ROW, j)
        _literal(c, label)
        c.font = Font(name="Calibri", size=11, bold=True, color="FFFFFF")
        c.fill = PatternFill("solid", fgColor="416B70")
        c.alignment = Alignment(vertical="center", wrap_text=True)
    ws.row_dimensions[HEADER_ROW].height = 33
    widths = [29, 32, 48, 17, 17, 16, 15, 19, 18, 18, 18]
    for j in range(1, last + 1):
        ws.column_dimensions[get_column_letter(j)].width = widths[j-1]
    if page == "Room":
        ws.column_dimensions["H"].number_format = "@"
    row = FIRST_ROW
    for rref, (key, room) in room_refs.items():
        for j in range(1, last + 1):
            c = ws.cell(row, j)
            c.fill = PatternFill("solid", fgColor="DCEBE9")
            c.font = Font(name="Calibri", size=11, bold=True, color="21454A")
            c.alignment = Alignment(vertical="center")
        _literal(ws.cell(row, 1), _room_label(key, room))
        _literal(ws.cell(row, 4), rref)
        ws.row_dimensions[row].height = 23
        row += 1
        for j, entry in enumerate(room.get(items, []), 1):
            _literal(ws.cell(row, 2), _entry_name(entry, prefix, j-1))
            _literal(ws.cell(row, 3), _entity(entry))
            _literal(ws.cell(row, 5), f"{rref}-E{j}")
            for col in range(1, last+1):
                c = ws.cell(row, col)
                c.font = Font(name="Calibri", size=11, color="344054" if col in (4,5,6) else "14549B")
                c.alignment = Alignment(vertical="center", indent=1 if col==2 else 0)
                if col in (4,5) or (page=="Room" and col==6):
                    c.fill = PatternFill("solid", fgColor="F1F3F4")
            if page=="Room":
                _literal(ws.cell(row, 6), "Configured" if entry.get("accessCode") else "Not set")
                _literal(ws.cell(row, 7), "Keep")
                ws.cell(row, 8).number_format = "@"
                for col, action in enumerate(policy_actions(entry), 9):
                    _literal(ws.cell(row, col), ACTION_NAMES[action])
            ws.row_dimensions[row].outlineLevel = 1
            ws.row_dimensions[row].height = 20
            row += 1
    if row-1 > MAX_ROWS+HEADER_ROW:
        raise WorkbookError("This configuration is too large for Excel exchange.")
    entities = wb.create_sheet("Entities")
    entities.sheet_view.showGridLines = False
    entities.freeze_panes = "B3"
    entities.append(["Home Assistant entity ID", "Friendly name", "Domain"])
    entities.append(["", "Catalog from Home Assistant" if catalog_available else "Home Assistant unavailable; existing assignments shown. Type IDs manually.", ""])
    # Keep valid existing assignments as selectable choices even when HA is offline.
    by_id = {}
    for entity in catalog or ():
        if not isinstance(entity, dict):
            continue
        eid = str(entity.get("entityId") or "")
        if EID_RE.fullmatch(eid) and eid.split(".")[0] in domains:
            by_id[eid] = (str(entity.get("name") or eid), eid.split(".")[0])
    for _, _, _, entry in entry_refs.values():
        eid = _entity(entry)
        if EID_RE.fullmatch(eid):
            by_id.setdefault(eid, (str(entry.get("haName") or entry.get("name") or eid), eid.split(".")[0]))
    # Bound the optional catalog. Users can type any newly created valid ID.
    for eid, (name, domain) in sorted(by_id.items())[:5000]:
        r = entities.max_row+1
        for col, value in enumerate((eid,name,domain),1):
            _literal(entities.cell(r,col),value)
    for cell in entities[1]:
        cell.fill=PatternFill("solid",fgColor="416B70")
        cell.font=Font(name="Calibri",bold=True,color="FFFFFF")
    for col,width in (("A",48),("B",50),("C",23)):
        entities.column_dimensions[col].width=width
    if entities.max_row>2:
        defined = DefinedName("IHAEntityIDs", attr_text=f"'Entities'!$A$3:$A${entities.max_row}")
        if hasattr(wb.defined_names, "add"):
            wb.defined_names.add(defined)
        else:
            wb.defined_names.append(defined)
        dv = DataValidation(type="list", formula1="IHAEntityIDs", allow_blank=True)
        # Not an allow-list: the HA catalog could change after download.
        dv.showErrorMessage = False
        ws.add_data_validation(dv)
        dv.add(f"C{FIRST_ROW}:C{HEADER_ROW+MAX_ROWS}")
    if page=="Room":
        for col, formula in (("G", '"Keep,Set,Clear"'),
                             ("I", '"' + ",".join(ACTIONS) + '"'),
                             ("J", '"' + ",".join(ACTIONS) + '"'),
                             ("K", '"' + ",".join(ACTIONS) + '"')):
            dv = DataValidation(type="list", formula1=formula, allow_blank=True, showErrorMessage=True,
                                errorStyle="stop", errorTitle="Invalid selection", error="Choose a value from the list.")
            ws.add_data_validation(dv)
            dv.add(f"{col}{FIRST_ROW}:{col}{HEADER_ROW+MAX_ROWS}")
        dv = DataValidation(type="custom", formula1=f'OR(H{FIRST_ROW}="",AND(LEN(H{FIRST_ROW})=4,IFERROR(TEXT(VALUE(H{FIRST_ROW}),"0000")=H{FIRST_ROW},FALSE)))',
                            allow_blank=True, showErrorMessage=True, errorStyle="stop",
                            errorTitle="Four digits required", error="Enter exactly four digits as text, including any leading zeros.")
        ws.add_data_validation(dv)
        dv.add(f"H{FIRST_ROW}:H{HEADER_ROW+MAX_ROWS}")
    guide = wb.create_sheet("Instructions")
    guide.sheet_view.showGridLines=False
    guide.column_dimensions["A"].width=110
    instructions = [
        f"Edit {page} configuration", "1. Keep the header row and the hidden metadata sheet intact.",
        "2. A room row has a name in A and no entry or entity. An entry row has its name in B and its optional entity ID in C.",
        "3. Add room rows and device rows beneath them; leave the references blank for new rows.",
        "4. To rename an existing room or entry, edit its name; do not change its gray reference. To remove a room delete its whole group.",
        "5. To delete one device remove its row. Existing device rows cannot be moved under a different room reference. Create a new row instead.",
        f"6. At least one room, at most {MAX_ROOMS} rooms; 0–{_profile(page)[3]} entries per room. An entity ID must belong to a supported HA domain.",
        "7. The Entities tab offers a snapshot for selection. New or reassigned IDs are verified against live Home Assistant on upload.",
        "8. Save as .xlsx, return to this same panel/page, upload, enter the Settings PIN, review the preview, and confirm.",
        "9. If this page's layout changed after download, download a fresh workbook and reapply your edits.",
        "10. Upload only modifies this page's room and entry configuration. It does not send any HA device commands.",
    ]
    if page=="Room":
        instructions += [
            "Room entry security: Existing code values are never exported. 'Configured' means a code exists.",
            "Keep: retain an existing code; change the protected action dropdowns to adjust where it is required.",
            "Set: type a new four-digit code as text in H and choose at least one applicable protected action.",
            "Clear: deliberately remove the code; clear H and all three protected action cells. Blank code action is not allowed on existing controls.",
            "Action choices: switches/lights/fans On/Off; covers Open/Close; locks Lock/Unlock; buttons Press; scenes/scripts Run; media players On/Off/Play-Pause; vacuums Start/Return Home/Stop.",
            "Protect action cells must be valid for the assigned entity and may not repeat. Keep cannot carry an old code to a different device.",
            "Store any workbook containing newly entered codes securely. Delete that copy when finished.",
        ]
    for i,line in enumerate(instructions,1):
        c=guide.cell(i,1);_literal(c,line)
        c.alignment=Alignment(wrap_text=True,vertical="center")
        c.font=Font(name="Calibri",size=14 if i==1 else 11,bold=i==1,color="FFFFFF" if i==1 else "263746")
        if i==1:c.fill=PatternFill("solid",fgColor="24494D")
        guide.row_dimensions[i].height=30 if i==1 else 38
    meta=wb.create_sheet(META_SHEET)
    for i,(key,value) in enumerate((("format",FORMAT),("page",page),("panel",panel_key(serial)),("fingerprint",fingerprint(config,page))),1):
        _literal(meta.cell(i,1),key);_literal(meta.cell(i,2),value)
    meta.sheet_state="veryHidden"
    out=io.BytesIO()
    wb.save(out)
    wb.close()
    return out.getvalue()


def _validate_zip(raw):
    if not isinstance(raw, bytes) or not 0 < len(raw) <= MAX_BYTES:
        raise WorkbookError("Excel file is empty or exceeds the 4 MB limit.")
    try:
        with zipfile.ZipFile(io.BytesIO(raw)) as z:
            files=z.infolist()
            if len(files)>200 or sum(i.file_size for i in files)>24*1024*1024:
                raise WorkbookError("Excel file is too large when decompressed.")
            names=set()
            for item in files:
                low=item.filename.lower()
                path=PurePosixPath(item.filename)
                if (item.filename in names or path.is_absolute() or ".." in path.parts or item.flag_bits&1
                        or low.endswith((".bin",".xlsm")) or "vbaproject" in low or low.startswith("xl/externallinks/")):
                    raise WorkbookError("Macros, external workbook links, encrypted or malformed files are not supported.")
                names.add(item.filename)
            # Bound real worksheet coordinates, not just the untrusted XLSX
            # dimension declaration that read-only readers normally trust.
            for name in names:
                if not re.fullmatch(r"xl/worksheets/[^/]+\.xml", name):
                    continue
                data = z.read(name)
                if b"<!DOCTYPE" in data.upper() or b"<!ENTITY" in data.upper():
                    raise WorkbookError("Unsafe worksheet XML is not supported.")
                last_row = 0
                for _, element in ET.iterparse(io.BytesIO(data), events=("end",)):
                    tag = element.tag.rsplit("}", 1)[-1]
                    if tag == "row":
                        r = int(element.get("r", "0"))
                        if not last_row < r <= 10000:
                            raise WorkbookError("Malformed or oversized worksheet rows.")
                        last_row = r
                        seen = set()
                        for c in element:
                            if c.tag.rsplit("}", 1)[-1] != "c":
                                continue
                            ref = c.get("r", "")
                            m = re.fullmatch(r"([A-Z]{1,2})([0-9]{1,5})", ref)
                            if not m or int(m.group(2)) != r or ref in seen:
                                raise WorkbookError("Malformed or duplicate worksheet cells.")
                            col = 0
                            for letter in m.group(1):
                                col = col * 26 + ord(letter) - 64
                            if col > 100:
                                raise WorkbookError("Worksheet has too many columns.")
                            seen.add(ref)
                        element.clear()
            if "[Content_Types].xml" not in names or "xl/workbook.xml" not in names:
                raise WorkbookError("Select a valid .xlsx file.")
    except WorkbookError:
        raise
    except (zipfile.BadZipFile, OSError, ET.ParseError, ValueError) as exc:
        raise WorkbookError("Select a valid .xlsx file.") from exc


def _cell_value(cell, row):
    if cell.data_type in {"f","e"}:
        raise WorkbookError(f"Row {row}: formulas and Excel error values are not allowed in configuration cells.")
    return cell.value


def _text(value, label, row, limit=240):
    if value is None:
        return ""
    if not isinstance(value,str):
        raise WorkbookError(f"Row {row}: {label} must be text.")
    text=value.strip()
    if len(text)>limit or any(ord(ch)<32 for ch in text):
        raise WorkbookError(f"Row {row}: invalid {label}.")
    return text


def _code(value, row):
    if value is None or value=="":
        return ""
    if type(value) is int and 1000<=value<=9999:
        value=str(value)
    if not isinstance(value,str) or not re.fullmatch(r"[0-9]{4}",value):
        raise WorkbookError(f"Row {row}: new code must be exactly four digits (enter leading zeros as text).")
    return value


def parse_workbook(raw, page, serial):
    _profile(page)
    _validate_zip(raw)
    x=_openpyxl()
    try:
        wb=x.load_workbook(io.BytesIO(raw), read_only=True, data_only=False, keep_links=False)
    except Exception as exc:
        raise WorkbookError("Unable to read Excel workbook. Save it as a normal .xlsx file.") from exc
    try:
        if page not in wb.sheetnames or META_SHEET not in wb.sheetnames:
            raise WorkbookError(f"Download the {page} Excel template from this panel first.")
        meta=wb[META_SHEET]
        meta.reset_dimensions()
        meta.calculate_dimension(force=True)
        if meta.max_row!=4 or meta.max_column!=2:
            raise WorkbookError("Workbook metadata is malformed. Download a fresh Excel file.")
        values={_cell_value(a,i):_cell_value(b,i) for i,(a,b) in enumerate(meta.iter_rows(min_row=1,max_row=4,max_col=2),1)}
        if values.get("format")!=FORMAT or values.get("page")!=page:
            raise WorkbookError(f"This is not a {page} configuration workbook.")
        if values.get("panel")!=panel_key(serial):
            raise WorkbookError("This workbook was downloaded from a different thermostat.")
        base=values.get("fingerprint")
        if not isinstance(base,str) or not re.fullmatch(r"[0-9a-f]{64}",base):
            raise WorkbookError("Workbook metadata is malformed. Download a fresh Excel file.")
        ws=wb[page]
        ws.reset_dimensions()
        ws.calculate_dimension(force=True)
        headers=HEADERS+(CODE_HEADERS if page=="Room" else ())
        if not ws.max_row or not ws.max_column or ws.max_row>HEADER_ROW+MAX_ROWS or ws.max_column>len(headers):
            raise WorkbookError("Workbook has too many rows/columns or incorrect dimensions. Use the downloaded template.")
        actual=tuple(_cell_value(c,HEADER_ROW) for c in next(ws.iter_rows(min_row=HEADER_ROW,max_row=HEADER_ROW,max_col=len(headers))))
        if actual!=headers:
            raise WorkbookError("The Excel column headers were changed. Download a new template.")
        rows=[]
        for row_num,cells in enumerate(ws.iter_rows(min_row=FIRST_ROW,max_row=ws.max_row,max_col=len(headers)),FIRST_ROW):
            vals=[_cell_value(c,row_num) for c in cells]
            if all(v is None or v=="" for v in vals):
                continue
            room,name,eid,rref,eref=(_text(v,headers[j],row_num) for j,v in enumerate(vals[:5]))
            if room:
                if name or eid or eref or any(v not in (None,"") for v in vals[5:]):
                    raise WorkbookError(f"Row {row_num}: room headings must not contain device or code values.")
                rows.append({"row":row_num,"room":room,"rref":rref,"entries":[]})
                continue
            if not rows or not name or rref:
                raise WorkbookError(f"Row {row_num}: entries need a name in column B, beneath a room heading; room reference must be blank.")
            mode=code=""
            actions=[]
            if page=="Room":
                mode=_text(vals[6],"code action",row_num,16)
                if not mode:
                    if eref:
                        raise WorkbookError(f"Row {row_num}: choose Keep, Set or Clear for this existing Room control.")
                    mode="Keep"
                if mode not in ("Keep","Set","Clear"):
                    raise WorkbookError(f"Row {row_num}: invalid code action; choose Keep, Set or Clear.")
                code=_code(vals[7],row_num)
                for v in vals[8:11]:
                    a=_text(v,"protected action",row_num,24)
                    if a:
                        if a not in ACTIONS or ACTIONS[a] in actions:
                            raise WorkbookError(f"Row {row_num}: invalid or duplicate protected action.")
                        actions.append(ACTIONS[a])
            rows[-1]["entries"].append({"row":row_num,"name":name,"eid":eid,"eref":eref,"mode":mode,"code":code,"actions":tuple(actions)})
        if not 1<=len(rows)<=MAX_ROOMS:
            raise WorkbookError(f"Keep between 1 and {MAX_ROOMS} room headings.")
        return base,rows
    except WorkbookError:
        raise
    except Exception as exc:
        raise WorkbookError("Workbook data is malformed. Use the original template.") from exc
    finally:
        wb.close()


def _new_key(label, occupied):
    base=re.sub(r"[^a-z0-9]+","-",label.lower()).strip("-")[:60] or "room"
    key=base
    n=2
    while key in occupied:
        key=f"{base}-{n}"; n+=1
    occupied.add(key)
    return key


def _new_entry(page,key,index,used):
    _,_,prefix,_,_=_profile(page)
    base=f"{key}-{prefix.lower()}-{index}"
    ident=base
    n=2
    while ident in used:
        ident=f"{base}-{n}";n+=1
    used.add(ident)
    item={"id":ident,"name":f"{prefix} {index}"}
    if page=="Blinds":item["position"]=100
    elif page=="Lights":item.update(brightness=0,lastBrightness=100,on=False)
    else:item.update(domain="switch",on=False)
    return item


def _assigned_metadata(item, page, eid, entity, name):
    # Reassignment creates a clean slot rather than carrying capability/state
    # information belonging to a different device.
    item["name"]=name
    if not eid:
        return
    domain=eid.split(".")[0]
    item.update(haEntityId=eid,haName=str(entity.get("name") or name),domain=domain,state=entity.get("state") or "unknown")
    state=str(item["state"]).lower()
    item["on"]=state in ({"unlocked","open","opening"} if domain=="lock" else {"open","opening"} if domain=="cover" else {"on","open","opening","playing","heat","cool","true","1"})
    for k in ("deviceClass","icon","supportedFeatures","currentPosition","brightnessSupported","colorSupported","supportedColorModes"):
        if k in entity:
            item[k]=copy.deepcopy(entity[k])
    if page=="Blinds" and isinstance(entity.get("currentPosition"), (int,float)):
        item["position"]=max(0,min(100,round(entity["currentPosition"])))
    if page=="Lights":
        if isinstance(entity.get("brightnessPct"), (int,float)):
            item["brightness"]=max(0,min(100,round(entity["brightnessPct"])))
            if item["brightness"]:
                item["lastBrightness"]=item["brightness"]
        for key in ("colorHex","colorMode"):
            if key in entity:
                item[key]=entity[key]
        if domain=="switch":
            item.update(brightnessSupported=False,colorSupported=False,brightness=100 if item["on"] else 0)


def _apply_code(item, old, row, domain, max_revision, changed_entity, old_alias_protected=False):
    mode,code,actions=row["mode"],row["code"],row["actions"]
    num=row["row"]
    old_code=str((old or {}).get("accessCode") or "")
    if any(a not in choices(domain) for a in actions):
        raise WorkbookError(f"Row {num}: protected action is not supported by the {domain} device.")
    if mode=="Keep":
        if code:
            raise WorkbookError(f"Row {num}: choose Set to enter a new code.")
        if (old_code and changed_entity) or ((not old or changed_entity) and old_alias_protected):
            raise WorkbookError(f"Row {num}: this device assignment has an existing code policy; choose Set or Clear explicitly.")
        if actions and not old_code:
            raise WorkbookError(f"Row {num}: set a four-digit code before selecting protected actions.")
        if old and set(actions)==set(policy_actions(old)):
            return False
        if not old_code:
            return False
        new_code=old_code
    elif mode=="Set":
        if not code or not actions:
            raise WorkbookError(f"Row {num}: Set requires a four-digit code and at least one protected action.")
        new_code=code
    else:
        if code or actions:
            raise WorkbookError(f"Row {num}: Clear requires an empty new code and empty protected action cells.")
        new_code=""
    if old and new_code==old_code and set(actions)==set(policy_actions(old)) and not changed_entity:
        return False
    item["accessCode"]=new_code
    item["codeRequiredStates"]={a: a in actions for a in choices(domain)} if new_code else {}
    item["codePolicyRevision"]=max(max_revision+1,_revision(old or {})+1,int(time.time()*1000))
    return True


def plan_import(config,page,base,rows,lookup):
    """Validate every row and return an isolated section and a PIN-free preview."""
    key,items,prefix,limit,domains=_profile(page)
    if base!=fingerprint(config,page):
        raise WorkbookError(f"{page} changed after download. Download a fresh workbook and reapply your edits.")
    old_sec,room_refs,entry_refs=references(config,page)
    occupied=set(old_sec["rooms"])
    used_ids={str(entry.get("id")) for _,_,_,entry in entry_refs.values() if entry.get("id")}
    used_rooms=set();used_entries=set();labels=set();new_rooms={}
    changes=[]
    counts={"roomsAdded":0,"roomsRemoved":0,"entriesAdded":0,"entriesRemoved":0,"assignmentsChanged":0,"codePoliciesChanged":0,"namesChanged":0}
    max_revision=max((_revision(e) for _,_,_,e in entry_refs.values()),default=0)
    for group in rows:
        n=group["row"];rref=group["rref"];label=group["room"]
        if ("<" in label or ">" in label) and (not rref or rref not in room_refs or label != _room_label(*room_refs[rref])):
            raise WorkbookError(f"Row {n}: room name must be plain text.")
        if label.casefold() in labels:
            raise WorkbookError(f"Row {n}: duplicate room name.")
        labels.add(label.casefold())
        if rref:
            if rref not in room_refs or rref in used_rooms:
                raise WorkbookError(f"Row {n}: unknown or duplicate room reference; leave it blank for a new room.")
            used_rooms.add(rref)
            room_key,old_room=room_refs[rref]
            room=copy.deepcopy(old_room)
            if label!=_room_label(room_key,old_room):
                room["label"]=label;counts["namesChanged"]+=1
                changes.append(f"Rename room: {_room_label(room_key,old_room)} → {label}")
        else:
            room_key=_new_key(label,occupied)
            old_room={}
            room={"label":label}
            counts["roomsAdded"]+=1;changes.append(f"Add room: {label}")
        if len(group["entries"])>limit:
            raise WorkbookError(f"Row {n}: {label} supports a maximum of {limit} entries.")
        result_entries=[];seen_entities={}
        old_controls=old_room.get(items,[])
        for index,row in enumerate(group["entries"],1):
            num,eref,eid,name=row["row"],row["eref"],row["eid"],row["name"]
            old=None
            if eref:
                if eref not in entry_refs or eref in used_entries:
                    raise WorkbookError(f"Row {num}: unknown or duplicate entry reference; leave it blank for a new entry.")
                source_rref,source_key,source_index,old=entry_refs[eref]
                if source_rref!=rref:
                    raise WorkbookError(f"Row {num}: existing entry belongs to a different room. Delete its original row and add a new row with blank reference instead.")
                used_entries.add(eref)
            if ("<" in name or ">" in name) and (old is None or name != _entry_name(old,prefix,source_index)):
                raise WorkbookError(f"Row {num}: entry name must be plain text.")
            old_eid=_entity(old or {})
            changed_entity=eid!=old_eid
            # Previously assigned legacy domains stay round-trip compatible,
            # but new assignments must use supported domains and valid IDs.
            if eid and (not EID_RE.fullmatch(eid) or (eid.split(".")[0] not in domains and not (old and not changed_entity))):
                raise WorkbookError(f"Row {num}: malformed or unsupported Home Assistant entity ID.")
            if eid and eid in seen_entities and not (old and not changed_entity and seen_entities[eid]):
                raise WorkbookError(f"Row {num}: duplicate entity within the same room.")
            if eid:
                seen_entities[eid]=bool(old and not changed_entity)
            if old is None:
                item=_new_entry(page,room_key,index,used_ids)
                counts["entriesAdded"]+=1;changes.append(f"Add {label} / {name}")
            elif changed_entity:
                item=_new_entry(page,room_key,index,used_ids)
                if "id" in old:item["id"]=old["id"]
                counts["assignmentsChanged"]+=1
                changes.append(f"Change assignment: {label} / {name} → {eid or 'Unassigned'}")
            else:
                item=copy.deepcopy(old)
            if old is None or changed_entity:
                ent=lookup(eid) if eid else {}
                if eid and not ent:
                    raise WorkbookError(f"Row {num}: entity {eid} was not found in live Home Assistant.")
                _assigned_metadata(item,page,eid,ent,name)
                if old is None and eid:
                    counts["assignmentsChanged"]+=1
            elif name!=_entry_name(old,prefix,source_index):
                item["name"]=name;item["haName"]=name if eid else item.get("haName","")
                counts["namesChanged"]+=1;changes.append(f"Rename entry: {label} / {name}")
            if page=="Room":
                alias_protected=any(_entity(x)==eid and x.get("accessCode") for _,_,_,x in entry_refs.values()) if eid else False
                if _apply_code(item,old,row,_domain(item),max_revision,changed_entity,alias_protected):
                    counts["codePoliciesChanged"]+=1
                    changes.append(f"Update code policy: {label} / {name} ({row['mode']})")
            result_entries.append(item)
        if rref and [e["eref"] for e in group["entries"] if e["eref"]]!=[f"{rref}-E{i}" for i in range(1,len(old_controls)+1) if f"{rref}-E{i}" in used_entries]:
            changes.append(f"Reorder entries: {label}")
        room[items]=result_entries
        new_rooms[room_key]=room
    for ref,(room_key,room) in room_refs.items():
        if ref not in used_rooms:
            counts["roomsRemoved"]+=1;changes.append(f"Remove room: {_room_label(room_key,room)}")
    for ref,(_,room_key,i,entry) in entry_refs.items():
        if ref not in used_entries:
            counts["entriesRemoved"]+=1
            protected = " (code configured)" if page=="Room" and entry.get("accessCode") else ""
            changes.append(f"Remove {_room_label(room_key,old_sec['rooms'][room_key])} / {_entry_name(entry,prefix,i)}{protected}")
    section=copy.deepcopy(old_sec)
    section["rooms"]=new_rooms
    if section.get("room") not in new_rooms:
        section["room"]=next(iter(new_rooms))
    return section,{"counts":counts,"rooms":len(new_rooms),"entries":sum(len(r[items]) for r in new_rooms.values()),"changes":changes,"more":0,"changed":section!=old_sec}
