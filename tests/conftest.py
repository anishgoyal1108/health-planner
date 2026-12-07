"""The tests never read your real settings or vault: no env file, no key, no calendar, a throwaway vault."""
import os
import tempfile

os.environ["HEALTH_ENV"] = os.devnull
for key in ("INTERVALS_API_KEY", "INTERVALS_ATHLETE_ID", "GCAL_CALENDAR_ID", "HOST_CHECK", "MENU_URL", "MENU_LOCATION",
            "MENU_PROVIDER", "DAILY_NOTE_PATTERN", "HEALTH_DIR", "TIMETABLE_FILE", "DAY_PLANNER_CONFIG", "ICS_URLS", "DV_DIR",
            "WATER_CUE_CMD", "DINING_NAME"):
    os.environ.pop(key, None)
_tmp = tempfile.mkdtemp(prefix="health-planner-test-")
for key, sub in (("VAULT", "vault"), ("HEALTH_CACHE", "cache"), ("HEALTH_STATE", "state"), ("GARMIN_POLL_DIR", "poll")):
    os.makedirs(os.path.join(_tmp, sub))
    os.environ[key] = os.path.join(_tmp, sub)
os.environ["TIMEZONE"] = "Europe/Berlin"  # any fixed zone, so the results don't depend on the machine's
os.environ["DIET_EXCLUDE"] = "beef,pork,milk"  # the filter most tests are written against
