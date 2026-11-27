"""The ecobee installer "Thresholds" settings this app tracks, plus your recorded values.

Settings are stored as dated snapshots so a later analysis can compare runtime/comfort
before vs. after a change. Values below were read off the thermostat on 2026-11-26.
"""

CATALOG = [
    # key, label, unit, kind, group, what it does
    ("equipment", "Equipment", "", "text", "System",
     "What the thermostat is driving. Used to frame advice (e.g. electric strips make aux expensive)."),
    ("weather_location", "Ecobee Location", "", "text", "System",
     "Location set on the thermostat. Its outdoor temperature (used for lockouts and staging) is the online forecast for here."),
    ("auto_heat_cool", "Auto Heat/Cool", "", "enum:Enabled|Disabled", "Mode",
     "Allows the thermostat to switch between heating and cooling on its own."),
    ("heat_cool_min_delta", "Heat/Cool Min Delta", "°F", "number", "Mode",
     "Minimum gap enforced between the heat and cool setpoints when in Auto."),
    ("configure_staging", "Configure Staging", "", "enum:Manually|Automatically", "Staging",
     "Whether stage/aux decisions use the manual thresholds below or ecobee's automatic logic."),
    ("aux_heat_max_outdoor", "Aux Heat Max Outdoor Temp", "°F", "number", "Aux heat",
     "Aux (backup) heat is locked out when it's warmer than this outside."),
    ("compressor_min_outdoor", "Compressor Min Outdoor Temp", "°F", "number", "Compressor",
     "Heat pump compressor is locked out below this outdoor temperature (aux only)."),
    ("compressor_to_aux_delta", "Compressor to Aux Temperature Delta", "°F", "number", "Aux heat",
     "Aux engages when indoor temp falls this far below the heat setpoint."),
    ("compressor_to_aux_runtime", "Compressor to Aux Runtime", "min", "text", "Aux heat",
     "Aux engages after the compressor has run this long without reaching setpoint ('Not Used' = off)."),
    ("aux_reverse_staging", "Aux Reverse Staging", "", "enum:On|Off", "Aux heat",
     "When on, aux shuts off first as setpoint is approached, letting the heat pump finish the cycle."),
    ("temperature_correction", "Temperature Correction", "°F", "number", "Sensor",
     "Offset added to the thermostat's temperature reading."),
    ("humidity_correction", "Humidity Correction", "%", "number", "Sensor",
     "Offset added to the thermostat's humidity reading."),
    ("installer_code", "Installer Code", "", "enum:Enabled|Disabled", "Other",
     "PIN-protects the installation settings."),
    ("cool_dissipation_time", "Cool Dissipation Time", "sec", "text", "Fan",
     "Fan keeps running this long after cooling stops to pull remaining cooling from the coil."),
    ("heat_dissipation_time", "Heat Dissipation Time", "sec", "text", "Fan",
     "Fan keeps running this long after heating stops ('Auto' lets ecobee decide)."),
    ("compressor_min_on_time", "Compressor Min On Time", "min", "number", "Compressor",
     "Once started, the compressor runs at least this long (prevents short cycling, may overshoot)."),
    ("compressor_min_cycle_off", "Compressor Min Cycle Off Time", "sec", "number", "Compressor",
     "Minimum rest between compressor cycles (protects the compressor)."),
    ("aux_min_on_time", "Aux Min On Time", "min", "number", "Aux heat",
     "Once started, aux heat runs at least this long."),
    ("heat_differential", "Heat Differential Temperature", "°F", "number", "Differential",
     "How far below the heat setpoint indoor temp must drop before a heat cycle starts."),
    ("cool_differential", "Cool Differential Temperature", "°F", "number", "Differential",
     "How far above the cool setpoint indoor temp must rise before a cool cycle starts."),
    ("ac_overcool_max", "AC Overcool Max", "°F", "number", "Humidity",
     "How far below the cool setpoint the AC may run to remove humidity (dehumidify with AC)."),
]

CATALOG_DICTS = [
    {"key": k, "label": l, "unit": u, "kind": kind, "group": g, "help": h}
    for k, l, u, kind, g, h in CATALOG
]

INITIAL_SNAPSHOT = {
    "effective_from": "2026-11-26",
    "note": "Set the morning of 2026-11-26 (from thermostat photos). Data before this date ran on earlier, unrecorded settings.",
    "values": {
        "equipment": "Gree Flex heat pump with electric aux heat strips",
        "weather_location": "Old address (wrong location)",
        "auto_heat_cool": "Enabled",
        "heat_cool_min_delta": 4,
        "configure_staging": "Manually",
        "aux_heat_max_outdoor": 25,
        "compressor_min_outdoor": -10,
        "compressor_to_aux_delta": 4,
        "compressor_to_aux_runtime": "Not Used",
        "aux_reverse_staging": "On",
        "temperature_correction": 0,
        "humidity_correction": -10,
        "installer_code": "Disabled",
        "cool_dissipation_time": "30",
        "heat_dissipation_time": "Auto",
        "compressor_min_on_time": 15,
        "compressor_min_cycle_off": 300,
        "aux_min_on_time": 5,
        "heat_differential": 1.0,
        "cool_differential": 1.0,
        "ac_overcool_max": 1.5,
    },
}

# Temperature Correction was changed shortly after the photos, to match a calibrated reference.
# Data shows the step at ~06:45 on 2026-11-26: indoor reading jumped 67.1 -> 69.7°F in 25 min with
# the heat pump idle, i.e. +2°F (the thermostat had been reading ~2°F low).
CORRECTION_SNAPSHOT = {
    "effective_from": "2026-11-26",
    "note": "Temperature Correction 0 -> +2°F (~06:45) to match a calibrated reference. Indoor readings "
            "from here on are ~2°F higher than the same actual temperature read before.",
    "values": {**INITIAL_SNAPSHOT["values"], "temperature_correction": 2},
}

# Before the morning of 2026-11-26 staging was Automatic: ecobee chose differentials, aux thresholds
# and timings itself. Only what's actually known is recorded; everything else stays "not recorded".
BASELINE_SNAPSHOT = {
    "effective_from": "2000-01-01",
    "note": "Baseline before 2026-11-26: Configure Staging = Automatically (ecobee managed thresholds). "
            "Exact start date unknown; other values not recorded.",
    "values": {
        "equipment": INITIAL_SNAPSHOT["values"]["equipment"],
        "weather_location": "Old address (wrong location)",
        "configure_staging": "Automatically",
        "temperature_correction": 0,
    },
}

# The thermostat's location was an old address until ~21:15 on 2026-11-26; corrected to 65669 (trusted from 22:00 to allow the forecast to refresh).
LOCATION_SNAPSHOT = {
    "effective_from": "2026-11-26",
    "note": "Ecobee location corrected from an old address to Highlandville, MO 65669 (~21:15). "
            "Outdoor temps before this were another city's weather.",
    "values": {**CORRECTION_SNAPSHOT["values"], "weather_location": "Highlandville, MO 65669"},
}

# Seeded in this order on a fresh database.
SEED_SNAPSHOTS = [BASELINE_SNAPSHOT, INITIAL_SNAPSHOT, CORRECTION_SNAPSHOT, LOCATION_SNAPSHOT]
