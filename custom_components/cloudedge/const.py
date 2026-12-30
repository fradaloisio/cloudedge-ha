"""Constants for the CloudEdge integration."""

DOMAIN = "cloudedge"

# Configuration keys
CONF_USERNAME = "username"
CONF_PASSWORD = "password"
CONF_COUNTRY_CODE = "country_code"
CONF_PHONE_CODE = "phone_code"
CONF_REFRESH_INTERVAL = "refresh_interval"
# Options
CONF_BATTERY_MAX_LIVE_MINUTES = "battery_max_live_minutes"
CONF_BATTERY_KEEPALIVE = "battery_keepalive"
CONF_STREAM_AUDIO = "stream_audio"
# SD card recordings saved to Home Assistant (experimental)
CONF_RECORDINGS = "recordings"
CONF_RECORDINGS_PATH = "recordings_path"
CONF_RECORDINGS_RETENTION_DAYS = "recordings_retention_days"
CONF_RECORDINGS_MAX_SIZE_GB = "recordings_max_size_gb"
CONF_RECORDINGS_MIN_FREE_MB = "recordings_min_free_mb"
CONF_RECORDINGS_BACKFILL = "recordings_backfill"
CONF_RECORDINGS_BACKFILL_HOURS = "recordings_backfill_hours"
CONF_RECORDINGS_AUDIO = "recordings_audio"
# Video passwords set in the vendor app, by serial number
CONF_VIDEO_PASSWORDS = "video_passwords"

# Default values
DEFAULT_REFRESH_INTERVAL = 5  # minutes
# A live view keeps a battery camera awake for as long as a viewer stays
# connected (a dashboard left open, a preloaded stream), so it is limited.
DEFAULT_BATTERY_MAX_LIVE_MINUTES = 10  # 0 = no limit
MAX_BATTERY_MAX_LIVE_MINUTES = 120
DEFAULT_BATTERY_KEEPALIVE = True
DEFAULT_STREAM_AUDIO = True
# Off until enabled: every download keeps a battery camera awake longer.
DEFAULT_RECORDINGS = False
DEFAULT_RECORDINGS_PATH = "/media/cloudedge"
DEFAULT_RECORDINGS_RETENTION_DAYS = 7  # 0 = no age limit
MAX_RECORDINGS_RETENTION_DAYS = 365
DEFAULT_RECORDINGS_MAX_SIZE_GB = 0.0  # 0 = no size limit
DEFAULT_RECORDINGS_MIN_FREE_MB = 1024
DEFAULT_RECORDINGS_BACKFILL = False
DEFAULT_RECORDINGS_BACKFILL_HOURS = 24
MAX_RECORDINGS_BACKFILL_HOURS = 168
DEFAULT_RECORDINGS_AUDIO = True
# IoT 216: the camera has a video password; the cloud does not hand it out.
VIDEO_PASSWORD_SET_CODE = "216"
DEFAULT_COUNTRY_CODE = "US"
DEFAULT_PHONE_CODE = "+1"

# Supported country codes and phone codes
COUNTRY_CODES = {
    "AF": "+93",
    "AL": "+355",
    "DZ": "+213",
    "AD": "+376",
    "AO": "+244",
    "AG": "+1",
    "AR": "+54",
    "AM": "+374",
    "AU": "+61",
    "AT": "+43",
    "AZ": "+994",
    "BS": "+1",
    "BH": "+973",
    "BD": "+880",
    "BB": "+1",
    "BY": "+375",
    "BE": "+32",
    "BZ": "+501",
    "BJ": "+229",
    "BT": "+975",
    "BO": "+591",
    "BA": "+387",
    "BW": "+267",
    "BR": "+55",
    "BN": "+673",
    "BG": "+359",
    "BF": "+226",
    "BI": "+257",
    "CV": "+238",
    "KH": "+855",
    "CM": "+237",
    "CA": "+1",
    "CF": "+236",
    "TD": "+235",
    "CL": "+56",
    "CN": "+86",
    "CO": "+57",
    "KM": "+269",
    "CG": "+242",
    "CD": "+243",
    "CR": "+506",
    "CI": "+225",
    "HR": "+385",
    "CU": "+53",
    "CY": "+357",
    "CZ": "+420",
    "DK": "+45",
    "DJ": "+253",
    "DM": "+1",
    "DO": "+1",
    "EC": "+593",
    "EG": "+20",
    "SV": "+503",
    "GQ": "+240",
    "ER": "+291",
    "EE": "+372",
    "SZ": "+268",
    "ET": "+251",
    "FJ": "+679",
    "FI": "+358",
    "FR": "+33",
    "GA": "+241",
    "GM": "+220",
    "GE": "+995",
    "DE": "+49",
    "GH": "+233",
    "GR": "+30",
    "GD": "+1",
    "GT": "+502",
    "GN": "+224",
    "GW": "+245",
    "GY": "+592",
    "HT": "+509",
    "HN": "+504",
    "HU": "+36",
    "IS": "+354",
    "IN": "+91",
    "ID": "+62",
    "IR": "+98",
    "IQ": "+964",
    "IE": "+353",
    "IL": "+972",
    "IT": "+39",
    "JM": "+1",
    "JP": "+81",
    "JO": "+962",
    "KZ": "+7",
    "KE": "+254",
    "KI": "+686",
    "KP": "+850",
    "KR": "+82",
    "KW": "+965",
    "KG": "+996",
    "LA": "+856",
    "LV": "+371",
    "LB": "+961",
    "LS": "+266",
    "LR": "+231",
    "LY": "+218",
    "LI": "+423",
    "LT": "+370",
    "LU": "+352",
    "MG": "+261",
    "MW": "+265",
    "MY": "+60",
    "MV": "+960",
    "ML": "+223",
    "MT": "+356",
    "MH": "+692",
    "MR": "+222",
    "MU": "+230",
    "MX": "+52",
    "FM": "+691",
    "MD": "+373",
    "MC": "+377",
    "MN": "+976",
    "ME": "+382",
    "MA": "+212",
    "MZ": "+258",
    "MM": "+95",
    "NA": "+264",
    "NR": "+674",
    "NP": "+977",
    "NL": "+31",
    "NZ": "+64",
    "NI": "+505",
    "NE": "+227",
    "NG": "+234",
    "MK": "+389",
    "NO": "+47",
    "OM": "+968",
    "PK": "+92",
    "PW": "+680",
    "PS": "+970",
    "PA": "+507",
    "PG": "+675",
    "PY": "+595",
    "PE": "+51",
    "PH": "+63",
    "PL": "+48",
    "PT": "+351",
    "QA": "+974",
    "RO": "+40",
    "RU": "+7",
    "RW": "+250",
    "KN": "+1",
    "LC": "+1",
    "VC": "+1",
    "WS": "+685",
    "SM": "+378",
    "ST": "+239",
    "SA": "+966",
    "SN": "+221",
    "RS": "+381",
    "SC": "+248",
    "SL": "+232",
    "SG": "+65",
    "SK": "+421",
    "SI": "+386",
    "SB": "+677",
    "SO": "+252",
    "ZA": "+27",
    "SS": "+211",
    "ES": "+34",
    "LK": "+94",
    "SD": "+249",
    "SR": "+597",
    "SE": "+46",
    "CH": "+41",
    "SY": "+963",
    "TW": "+886",
    "TJ": "+992",
    "TZ": "+255",
    "TH": "+66",
    "TL": "+670",
    "TG": "+228",
    "TO": "+676",
    "TT": "+1",
    "TN": "+216",
    "TR": "+90",
    "TM": "+993",
    "TV": "+688",
    "UG": "+256",
    "UA": "+380",
    "AE": "+971",
    "GB": "+44",
    "US": "+1",
    "UY": "+598",
    "UZ": "+998",
    "VU": "+678",
    "VA": "+379",
    "VE": "+58",
    "VN": "+84",
    "YE": "+967",
    "ZM": "+260",
    "ZW": "+263",
}

# Curated switch parameters (mapped to parameter codes, not names — the
# coordinator keys device configuration by numeric IoT parameter code).
# Codes from pycloudedge cloudedge/iot_parameters.py IOT_PARAMETERS.
SWITCH_PARAMETERS = {
    "front_light": "167",       # FRONT_LIGHT_SWITCH
    "motion_detection": "150",  # MOTION_DET_ENABLE
    "led_enable": "103",        # LED_ENABLE
    "sound_detection": "109",   # SOUND_DET_ENABLE
}

# Parameter names for sensors (mapped to parameter codes, not names)
SENSOR_PARAMETERS = {
    "battery_level": "154",        # BATTERY_PERCENT
    "wifi_strength": "1007",       # WIFI_STRENGTH
    "motion_sensitivity": "151",   # MOTION_DET_SENSITIVITY
    "speaker_volume": "152",       # SPEAK_VOLUME
    "device_temperature": "1012",  # DEVICE_TEMPERATURE
}

# Parameter codes that should be enabled by default for generic sensors (DIAGNOSTIC)
ENABLED_BY_DEFAULT_SENSOR_PARAMS = [
    "154",   # BATTERY_PERCENT - Battery percentage (diagnostic)
]

# BATTERY_PERCENT: only battery-powered devices report it.
BATTERY_PARAMETER_CODE = "154"

# Settings that number.py and select.py can change.
SENSITIVITY_CODE = "151"     # MOTION_DET_SENSITIVITY
SPEAKER_VOLUME_CODE = "152"  # SPEAK_VOLUME

# The name that pycloudedge gives to a pressed doorbell button.
DOORBELL_EVENT = "Doorbell"
# Its name for a login elsewhere, which ends the session of Home Assistant.
LOGIN_ELSEWHERE_EVENT = "Login elsewhere"
ACCOUNT_ISSUE = "account_used_elsewhere"

# Parameter names that should be enabled by default for switches (CONFIG)
ENABLED_BY_DEFAULT_SWITCH_PARAMS = [
    "MOTION_DET_ENABLE",  # Motion detection enable (config)
    "LED_ENABLE",         # LED enable (config)
]

# PTZ: START_PTZ takes a JSON string of motor speeds (ps pan, ts tilt, zs
# zoom), not offsets. The camera keeps turning until STOP_PTZ or its end stop,
# so the time between the two decides how far it moves.
# Start and stop codes; the second pair is START_PTZ_2 and STOP_PTZ_2.
PTZ_CODES = ("807", "808")
PTZ2_CODES = ("841", "842")
PTZ_STOP_VALUE = "{}"
PTZ_DIRECTIONS = {
    "up": '{"ps":0,"ts":20,"zs":0}',
    "down": '{"ps":0,"ts":-20,"zs":0}',
    "left": '{"ps":-80,"ts":0,"zs":0}',
    "right": '{"ps":80,"ts":0,"zs":0}',
}
# Seconds. A full pan takes about 4 s, so the default is a small nudge.
PTZ_DEFAULT_DURATION = 0.15
PTZ_MIN_DURATION = 0.05
PTZ_MAX_DURATION = 5.0
