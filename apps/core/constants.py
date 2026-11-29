ALERT_TYPES = [
    ("intrusion", "Intrusion / burglary"),
    ("fire", "Fire / smoke"),
    ("gas", "Gas leak"),
    ("flood", "Water leak / flood"),
    ("panic", "Panic / SOS"),
    ("duress", "Duress (silent)"),
    ("medical", "Medical emergency"),
    ("tamper", "Tamper"),
    ("offline", "Device offline"),
    ("power", "Power / battery"),
    ("other", "Other"),
]

SEVERITIES = [
    ("info", "Info"),
    ("low", "Low"),
    ("medium", "Medium"),
    ("high", "High"),
    ("critical", "Critical"),
]
SEVERITY_RANK = {"info": 0, "low": 1, "medium": 2, "high": 3, "critical": 4}
SEVERITY_COLOR = {"info": "secondary", "low": "info", "medium": "warning", "high": "danger", "critical": "danger"}

ALERT_ICONS = {
    "intrusion": "bi-person-bounding-box", "fire": "bi-fire", "gas": "bi-cloud-haze2", "flood": "bi-water",
    "panic": "bi-exclamation-octagon-fill", "duress": "bi-incognito", "medical": "bi-heart-pulse",
    "tamper": "bi-tools", "offline": "bi-wifi-off", "power": "bi-battery-half", "other": "bi-bell",
}

# Which authority kind fits an alert type best (used for suggestions)
AUTHORITY_FOR_ALERT = {
    "intrusion": ["police", "private_security"],
    "panic": ["police", "private_security"],
    "duress": ["police", "private_security"],
    "tamper": ["private_security", "police"],
    "fire": ["fire", "ambulance"],
    "gas": ["fire"],
    "flood": ["fire"],
    "medical": ["ambulance", "medical"],
}

CHANNELS = [
    ("in_app", "In-app (instant)"),
    ("email", "Email"),
    ("sms", "SMS"),
    ("whatsapp", "WhatsApp"),
    ("voice", "Voice call"),
]

TARGET_ROLES = [
    ("on_call", "On-call responders"),
    ("responder", "All responders"),
    ("manager", "Managers"),
    ("owner", "Owners"),
    ("viewer", "Viewers"),
    ("platform", "Platform operations (our staff)"),
]

# Recommended Tuya data-point rules per device category
RECOMMENDED_RULES = {
    "door_contact": [("Door/window opened", "doorcontact_state", "truthy", "", "intrusion", "high", "armed")],
    "motion_pir": [("Motion detected", "pir", "eq", "pir", "intrusion", "high", "armed")],
    "smoke": [("Smoke alarm", "smoke_sensor_status", "eq", "alarm", "fire", "critical", "always"),
              ("Smoke alarm (state)", "smoke_sensor_state", "in", "1,alarm", "fire", "critical", "always")],
    "gas": [("Gas detected", "gas_sensor_status", "eq", "alarm", "gas", "critical", "always"),
            ("Gas detected (state)", "gas_sensor_state", "in", "1,alarm", "gas", "critical", "always")],
    "water_leak": [("Water leak", "watersensor_state", "eq", "alarm", "flood", "medium", "always")],
    "panic_button": [("SOS pressed", "sos_state", "truthy", "", "panic", "critical", "always")],
    "glass_break": [("Glass break", "alarm_state", "truthy", "", "intrusion", "high", "armed_or_closed")],
    "alarm_hub": [("Panel SOS", "master_mode", "eq", "sos", "panic", "critical", "always"),
                  ("Panel alarm ringing", "alarm_state", "in", "alarm_sound,alarm_light,alarm_sound_light", "intrusion", "high", "always")],
    "siren": [],
    "camera": [("Camera motion", "movement_detect_pic", "changed", "", "intrusion", "medium", "armed")],
    "smart_lock": [("Lock hijack / forced", "hijack", "truthy", "", "duress", "critical", "always"),
                   ("Lock alarm", "alarm_lock", "changed", "", "tamper", "high", "always")],
    "_common": [("Tamper", "temper_alarm", "truthy", "", "tamper", "high", "always"),
                ("Low battery", "battery_state", "eq", "low", "power", "low", "always")],
}
