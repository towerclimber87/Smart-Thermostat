"""Presentation-only Comfort Setup navigation and help.

Section IDs are the original SettingsDialog section titles. They are used only
to locate the existing widgets; none of these names are configuration keys.
"""
GROUPS = {
    "thermostat": (
        "Thermostat Settings",
        "Heating, cooling, comfort, equipment protection and sensors.",
        ("Auto Away / Home", "Range", "Safety / Mode Switches",
         "Changeover / Fan", "Temperature Differential", "Minimum Runtime",
         "Internal / External Sources"),
    ),
    "screen": (
        "Screen Settings",
        "Display, screen behavior, security codes and thermostat name.",
        ("Screen Settings", "Security Codes", "Thermostat Unit"),
    ),
    "home_assistant": (
        "Home Assistant",
        "Manage the connection and Home Assistant device assignments.",
        ("Home Assistant Connection", "Doors / Comfort Pause", "Outside Temperature",
         "Person Tracking", "Device Lockout"),
    ),
    "features": (
        "Features",
        "Optional smart-home and family features.",
        ("Kid Mode", "Family Center Application", "Jarvis", "Intimacy Hold", "Volume Lock", "Photo Frame", "Camera"),
    ),
}

# UI title, short description, and explanatory popup. Stable IDs are unchanged.
SECTIONS = {
    "Camera": (
        "Camera", "View assigned Home Assistant cameras and optional trigger views.",
        "Enable Camera, select the cameras you want, set each numbered display position, and choose 2, 4, 6, 8 or 10 per page. "
        "One assigned camera is fullscreen; tap it to return. With multiple cameras, tap a tile to expand it and tap again to restore the same grid. Auto-Navigate uses three times the usual inactivity delay for Camera. "
        "Visible snapshots refresh once a second when available. Optional trigger entries use new state changes; "
        "any matching entry opens the selected one or two cameras for the configured timeout (one camera uses the full screen), then returns to the previous tab. "
        "Camera viewing and triggers remain available in Kid Mode. Camera views take visual priority over JARVIS without stopping voice audio. Configured triggers temporarily interrupt Photos or Artwork and resume the same gallery afterward. Sleep, screen lock, alarms and thermal protection still take priority. Automatic triggers pause during Web UI maintenance. Save Camera Settings to apply."
    ),
    "Photo Frame": (
        "Photo Frame", "Display photos or artwork as an edge-to-edge slideshow.",
        "Enable Frame to show Photos beside the sleep moon; Artwork appears when artwork exists. Each gallery holds up to 60 images. "
        "Set seconds per image, total duration and shuffle. Playback is capped at 35% brightness. Tap the overlaid side arrows to navigate and elsewhere to exit. Camera triggers and JARVIS temporarily pause the gallery and resume the same image and timers afterward. "
        "Replace Auto Sleep substitutes your selected Photos or Artwork gallery for inactivity and no-motion timeouts. A finite automatic slideshow ends in real sleep; the moon and HA sleep still turn off the screen. "
        "Network Photo Sharing provides separate Photos and Artwork Samba shares using the Settings PIN; find addresses in Photo Frame Link. Delete a managed image to remove it from its gallery and opted-in synced panels. Enable Sync galleries on each participating panel. No new key or pairing is required. "
        "Sync is independent of Home Assistant and SMB. Kid Mode allows both galleries. Sleep, alarm, thermal protection and screen lock take priority."
    ),
    "Home Assistant Connection": (
        "Connection", "Enter the server address and long-lived access token.",
        "Connect this panel to your Home Assistant server. Test Connection verifies the address and token "
        "without changing saved settings. Save Connection verifies and saves them. Leave the token blank "
        "to retain the existing one when the server address is unchanged. The token is never displayed."
    ),
    "Auto Away / Home": (
        "Auto Away / Home", "Save energy when the selected people are away.",
        "Choose the people whose Home Assistant presence determines whether the home is occupied. "
        "When everyone selected is away, the thermostat uses the Away heating or cooling temperature. "
        "When someone returns, it restores home comfort. This list is separate from Person Tracking."
    ),
    "Range": (
        "Range Settings", "Limit the temperatures users can select.",
        "The range is the lowest and highest target temperature that can be selected for each mode. "
        "Heating and cooling have independent limits. These are setpoint limits, not the emergency safety temperatures."
    ),
    "Safety / Mode Switches": (
        "Safety & Mode Switching", "Protect against extreme temperatures and control mode changes.",
        "Safety temperatures are emergency room-temperature limits. The thermostat can call for heat or cooling "
        "to protect the room, even outside normal comfort operation, unless that side is locked. "
        "The mode-switch temperatures use the indoor room temperature to decide whether to recommend Heat or Cool. "
        "They are not outdoor-temperature settings."
    ),
    "Changeover / Fan": (
        "Changeover & Fan", "Set heating/cooling transition delays and fan behavior.",
        "Changeover is switching between heating and cooling. Delays prevent equipment from immediately "
        "reversing direction. Manual Delay protects when a user changes between Heat and Cool; Auto Delay "
        "is the delay for the backend's legacy Auto mode. Fan run-on is a separate timer after cooling ends."
    ),
    "Temperature Differential": (
        "Temperature Differential", "How far the room can drift before heating or cooling starts.",
        "The differential sets the start threshold relative to the target. For example, with a 72°F "
        "cooling target and a 2°F differential, cooling can start at 74°F. With a 72°F heating target, "
        "heating can start at 70°F. Zero uses the target itself; normal run-through and equipment protection still apply."
    ),
    "Minimum Runtime": (
        "Minimum Runtime", "Minimum time equipment stays on and off between cycles.",
        "Heating and cooling have separate minimum-cycle times. Each value applies to both the minimum ON time "
        "and the minimum OFF time. This helps avoid rapid cycling; use the equipment manufacturer's requirements."
    ),
    "Internal / External Sources": (
        "Internal / External Sources", "Choose where temperature comes from and what controls the equipment.",
        "Room temperature is an input; Heat, Cool and Fan are outputs. Internal room temperature uses the two "
        "onboard sensors. Internal outputs use the panel's GPIO relays. External uses the selected Home Assistant "
        "temperature entity or output switch/input boolean. Each of the four choices is independent. "
        "Verify the selected devices and wiring before changing an output source."
    ),
    "Doors / Comfort Pause": (
        "Doors / Comfort Pause", "Pause normal heating or cooling when selected doors stay open.",
        "Choose Home Assistant door or cover entities and set how long they can remain open before comfort "
        "operation pauses. Closing the selected open doors restores normal operation. The main-screen Resume "
        "action can temporarily override the pause, subject to the hourly limit."
    ),
    "Outside Temperature": (
        "Outside Temperature", "Choose an outdoor temperature or weather source.",
        "Select a Home Assistant weather or outdoor temperature entity for the outdoor display and weather data. "
        "This is separate from the indoor Room Temperature source used to regulate heating and cooling."
    ),
    "Screen Settings": (
        "Display & Brightness", "Theme, orientation, automatic sleep and brightness.",
        "Adjust the touchscreen's appearance, rotation, wake/sleep rules and brightness. "
        "These settings affect the panel display, not the heating and cooling equipment."
    ),
    "Security Codes": (
        "Security Codes", "Manage the settings PIN and alarm disarm code.",
        "The Settings Access PIN protects entry to Comfort Setup. The Alarm Disarm code is separate and "
        "is used for the alarm system. Choose the connected Home Assistant alarm entity here as well. "
        "Existing codes are masked."
    ),
    "Thermostat Unit": (
        "Thermostat Unit", "Name this thermostat so you can identify it.",
        "Give the panel a recognizable name, such as Bedroom or Living Room. The name identifies this unit "
        "on its touchscreen and in the House view. The network hostname follows the saved name (lowercase, hyphenated) after the installer has run. Device assignments and hardware identity stay unchanged."
    ),
    "Sync": (
        "Sync", "Link thermostats or copy house and camera setup between panels.",
        "Thermostat Sync selects peers to share changes for 30 seconds when the main-screen Sync button is used. "
        "House Sync is a separate one-time copy of Blinds, Lights, Room and Camera setup from another panel. "
        "It does not copy thermostat, security, Home Assistant, schedules or JARVIS settings."
    ),
    "Audio Settings": (
        "Audio Settings", "Configure visible audio controls, scenes and speaker groups.",
        "Choose which Audio controls are visible, define scene save points, and configure speaker groups. "
        "The existing Audio Settings dialog opens on Groups from Comfort Setup."
    ),
    "Kid Mode": (
        "Kid Mode", "Limit the controls available on this touchscreen.",
        "Kid Mode restricts local mode changes and hides selected thermostat shortcuts while allowing temperature "
        "adjustment. It also prevents outgoing House control and Sync. The enabled Camera tab and automatic camera triggers remain available; other authorized panels retain their existing access."
    ),
    "Family Center Application": (
        "Family Center Application", "Connect family points and privileges.",
        "Connect the optional Family Center application with its URL and API key to show each child's points "
        "and privileges below Alarmo. The saved API key is not displayed."
    ),
    "Jarvis": (
        "Jarvis", "Set assistant announcements and response display.",
        "Home Assistant handles JARVIS processing, speech and playback. These options control announcements, "
        "the response overlay and how long it remains visible."
    ),
    "Device Lockout": (
        "Device Lockout", "Enforce selected device states while this screen is locked.",
        "Choose Home Assistant lights, switches, input booleans and Alexa access switches. "
        "Set ON or OFF for each device while the screen is locked. The panel checks immediately "
        "and every 30 seconds, correcting devices that change. Unlocking stops enforcement; "
        "Alexa access switches are turned ON to restore access, while ordinary devices retain their last state. "
        "Unavailable devices are skipped until a later check. Thermostat HVAC outputs are protected."
    ),
    "Volume Lock": (
        "Volume Lock", "Enable or hide Volume Lock and configure its schedule and volume ceiling.",
        "Enabled shows the Volume Lock button on the Audio screen. Choose Schedule & Limits to "
        "configure automatic start/end times, maximum volume and audio controls kept off during Volume Lock. "
        "Disabling hides the button and stops this panel from enforcing the schedule or volume limits. "
        "Saved settings remain, and other panels controlling the same media player may still enforce their own Volume Lock."
    ),
    "Intimacy Hold": (
        "Intimacy Hold", "Set the two-hour two-person temperature hold.",
        "Enable the two-person button and select its target temperature. While the hold is active, it "
        "overrides schedules, Away/Arriving and manual setpoint changes for two hours unless ended early."
    ),
    "Person Tracking": (
        "Person Tracking", "Choose people shown on the thermostat's main screen.",
        "Choose which Home Assistant people appear on the main screen. This list only controls the display; "
        "Auto Away / Home uses its own separate list."
    ),
}

# Keyed by the existing control key (or a presentation-only action ID).
# Each entry is (popup title, explanation). No data writes are performed here.
CONTROLS = {
    "awayHeat": ("Away heating temperature", "The target used in Away heating mode. It allows the room to be cooler while nobody is home. The safety low limit is separate."),
    "awayCool": ("Away cooling temperature", "The target used in Away cooling mode. It allows the room to be warmer while nobody is home. The safety high limit is separate."),
    "awayUsers": ("Choose Away Users", "Select the people whose Home Assistant presence information drives automatic Away and Return Home. This is separate from the people shown on the main screen."),
    "coolMin": ("Lowest cooling target", "The lowest temperature someone can select as the cooling target. This prevents setting the air conditioner colder than the chosen limit."),
    "coolMax": ("Highest cooling target", "The highest temperature someone can select in cooling mode. This is a selectable target limit, not the high safety threshold."),
    "heatMin": ("Lowest heating target", "The lowest temperature someone can select in heating mode. The low safety temperature is configured separately."),
    "heatMax": ("Highest heating target", "The highest temperature someone can select in heating mode. This prevents setting an excessively warm heating target."),
    "safetyLow": ("Low safety temperature", "If the measured room temperature drops below this limit, the thermostat can request heat for protection, even outside normal comfort operation. Heat lockout still applies."),
    "safetyHigh": ("High safety temperature", "If the measured room temperature rises above this limit, the thermostat can request cooling for protection, even outside normal comfort operation. Cool lockout still applies."),
    "autoCoolOutdoorTarget": ("Switch to cooling", "If the measured indoor room temperature rises above this value, the comfort mode-switching rule can select cooling when cooling is available. The stored setting has a legacy name; this is not an outdoor threshold."),
    "autoHeatOutdoorTarget": ("Switch to heating", "If the measured indoor room temperature falls to or below this value, the comfort mode-switching rule can select heating when heating is available. It must be lower than the cooling switch threshold."),
    "heatLockout": ("Heat lockout", "When ON, heating is unavailable, including low-temperature safety heating. Only use this when you intentionally need to disable the heating side."),
    "coolLockout": ("Cool lockout", "When ON, cooling is unavailable, including high-temperature safety cooling. Only use this when you intentionally need to disable the cooling side."),
    "autoChangeoverLockoutMinutes": ("Automatic changeover delay", "For the legacy backend Auto mode, this is the waiting period after the opposite equipment last ran before switching between heat and cooling. The current Heat/Cool comfort mode-switching paths also have their own manual-transition protections. This value is shown in hours."),
    "manualChangeoverLockoutMinutes": ("Manual changeover delay", "When you manually select heating after cooling ran, or cooling after heating ran, the selected equipment waits for this protection time before starting. This value is shown in minutes."),
    "coolFanRemainOnMinutes": ("Fan run-on after cooling", "After cooling stops, the fan continues running for this many minutes to circulate the remaining cool air. Zero disables the extra run-on time."),
    "fanMode": ("Fan operation", "On requests continuous circulation. Auto lets the equipment control fan operation. Off removes the continuous fan request; cooling and its run-on timer can still require the fan. It is not an equipment power switch."),
    "temperatureDifferential": ("Temperature differential", SECTIONS["Temperature Differential"][2]),
    "heatMinimumRuntimeMinutes": ("Heating minimum cycle", "Minimum heating ON time and minimum heating OFF time. For example, a two-minute setting requires an ordinary heating cycle to wait at least two minutes between changes. Equipment safety and protection logic still apply."),
    "coolMinimumRuntimeMinutes": ("Cooling minimum cycle", "Minimum cooling ON time and minimum cooling OFF time. This helps prevent rapid compressor cycling. Use the minimum cycle time required by your equipment."),
    "source:room": ("Room temperature source", "Internal uses the onboard temperature sensors. External uses a selected Home Assistant temperature sensor or climate entity. The temperature input is independent of which devices control heating, cooling and the fan."),
    "source:heat": ("Heating output", "Internal uses the heating relay on this panel. External sends heating commands to the selected Home Assistant switch or input boolean. Verify the assigned output before changing its source."),
    "source:cool": ("Cooling output", "Internal uses the cooling relay on this panel. External sends cooling commands to the selected Home Assistant switch or input boolean. Verify the assigned output before changing its source."),
    "source:fan": ("Fan output", "Internal uses the fan relay on this panel. External sends fan commands to the selected Home Assistant switch or input boolean. Verify the assigned output before changing its source."),
    "sensorTools": ("Onboard sensor tools", "Defaults loads the original calibration values into this screen, Refresh reads the sensors again, and Save Sensors applies the calibration and health settings. These tools are for the onboard sensors, not the external Home Assistant sensor."),
    "primarySensor": ("Primary onboard sensor", "Choose the onboard sensor used first for internal room temperature. The other onboard sensor is a comparison and automatic fallback when available."),
    "sensorOffset": ("Temperature calibration offset", "An offset is added to the raw reading to correct a measured bias. Compare against a reliable reference under stable conditions. Save Sensors applies the change."),
    "maxDisagreementF": ("Sensor difference warning", "Sets how many degrees the two onboard readings can differ before the panel flags a disagreement. It helps detect readings that cannot be trusted."),
    "maxJumpF": ("Sudden temperature jump", "Sets how large a sudden change in a sensor reading can be before the onboard sensor health checks flag it."),
    "doorPauseDurationMinutes": ("Door open delay", "How many minutes a selected door must remain open before the thermostat pauses normal comfort operation. The configured duration is also used for the normal resume snooze interval."),
    "doorMaxResumesPerHour": ("Manual resumes per hour", "Limit the number of times someone can manually resume comfort operation within a rolling one-hour period while doors remain open. Zero means unlimited."),
    "doorEntries": ("Door and cover entries", "Add each Home Assistant door sensor or cover to monitor. Remove Last removes the last configured entry. The comfort pause uses these entries to determine when a door is open."),
    "outdoorEntity": ("Outdoor weather source", SECTIONS["Outside Temperature"][2]),
    "displayTheme": ("Display theme", "Choose the appearance of the native touchscreen. Glassy and Original change the visual style, not settings or thermostat behavior."),
    "screenRotation": ("Screen rotation", "Choose upright or upside-down landscape orientation. The touchscreen remaps touch input after the change."),
    "inactivityAutoOffMinutes": ("Turn screen off when idle", "When enabled, the screen turns off after the selected time without touchscreen activity. Heating, cooling and other background functions continue."),
    "motionAutoSleepMinutes": ("Turn screen off without motion", "When enabled, the screen can go to sleep after the selected period without detected motion, independent of the touch inactivity timeout."),
    "motionWake": ("Wake screen on motion", "When enabled, detected motion can wake a sleeping screen. This changes screen behavior only."),
    "timeoutStep": ("Timeout adjustment step", "Choose whether the screen timeout plus/minus buttons adjust the timeout one minute or five minutes at a time."),
    "brightnessNormalPercent": ("Normal brightness", "The usual screen brightness when no enabled time rule or matching entity rule is active."),
    "brightnessTimeEnabled": ("Time-based brightness", "Enable a brightness level for a selected start and end time. The time window can cross midnight."),
    "brightnessTimePercent": ("Scheduled brightness", "The brightness used while the enabled time-based rule is active. If multiple rules match, the lowest brightness wins."),
    "brightnessRules": ("Home Assistant brightness rules", "Choose a Home Assistant entity and state to dim the display or put it to sleep. Sleep overrides dimming; a matching sleep rule must clear before it can re-arm."),
    "alarmCode": ("Alarm disarm code", "The separate PIN used to disarm the assigned alarm system. This is not the PIN for entering Comfort Setup."),
    "settingsCode": ("Settings access code", "The four-digit PIN required to open settings or page configuration. Changing it updates reachable compatible thermostat screens that share the previous Settings PIN. Alarm and Room-entry PINs are independent."),
    "alarmEntity": ("Alarm system entity", "Choose which Home Assistant alarm control panel is shown and controlled through the thermostat's Alarmo interface."),
    "unitName": ("Thermostat name", SECTIONS["Thermostat Unit"][2]),
    "jarvisAnnouncementVolumePercent": ("Announcement volume", "The percentage volume used for JARVIS announcements."),
    "jarvisResponseHoldSeconds": ("Response display time", "How many seconds the JARVIS response remains visible on the screen."),
    "intimacyHoldTargetTemp": ("Intimacy hold temperature", "The target temperature used while the enabled two-hour hold is active."),
}


def section_title(section_id):
    return SECTIONS.get(section_id, (section_id, "", ""))[0]


def section_description(section_id):
    return SECTIONS.get(section_id, (section_id, "", ""))[1]


def help_content(key):
    if key.startswith("category:"):
        title, desc, entries = GROUPS[key.split(":", 1)[1]]
        return title, desc + "\n\nIncludes: " + ", ".join(section_title(entry) for entry in entries) + "."
    if key in CONTROLS:
        return CONTROLS[key]
    title, desc, detail = SECTIONS.get(key, (key, "", "Open this section to view and edit its settings."))
    return title, detail
