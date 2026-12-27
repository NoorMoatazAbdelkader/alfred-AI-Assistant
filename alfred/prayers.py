"""Prayer times worked out on this PC from the position of the sun, without the internet."""
import math
from datetime import datetime, timedelta, timezone
from importlib.resources import files

from PySide6.QtCore import QCalendar, QDate, QLocale, QTimeZone

NAMES = {"fajr": "Fajr", "sunrise": "Sunrise", "dhuhr": "Dhuhr", "asr": "Asr", "maghrib": "Maghrib", "isha": "Isha"}
PRAYERS = [p for p in NAMES if p != "sunrise"]
# How far the sun is below the horizon at Fajr and Isha, in degrees. "90 min" is a fixed time after Maghrib.
METHODS = {
    "Egypt (General Authority of Survey)": (19.5, 17.5),
    "Muslim World League": (18, 17),
    "Umm al-Qura, Makkah": (18.5, "90 min"),
    "North America (ISNA)": (15, 15),
    "Karachi": (18, 18),
    "Gulf region": (19.5, "90 min"),
    "Dubai": (18.2, 18.2),
    "Kuwait": (18, 17.5),
    "Qatar": (18, "90 min"),
    "Turkey (Diyanet)": (18, 17),
    "Tunisia": (18, 18),
    "Morocco": (19, 17),
    "Singapore, Malaysia, Indonesia": (20, 18),
    "France (UOIF)": (12, 12),
    "Russia": (16, 15),
}
_BY_COUNTRY = dict(EG=0, SD=0, LY=0, SY=0, LB=0, SA=2, US=3, CA=3, PK=4, IN=4, BD=4, AF=4, OM=5, BH=5, AE=6, KW=7, QA=8,
                   TR=9, TN=10, MA=11, SG=12, MY=12, ID=12, FR=13, RU=14)


def places():
    """City -> (latitude, longitude, country code), from the public time zone list."""
    def degrees(text):  # +DDMM or +DDDMMSS
        sign, digits = -1 if text[0] == "-" else 1, text[1:]
        size = 2 if len(digits) in (4, 6) else 3
        return sign * round(int(digits[:size]) + int(digits[size:size + 2]) / 60 + int(digits[size + 2:] or 0) / 3600, 4)

    found = {}
    for line in files("tzdata.zoneinfo").joinpath("zone.tab").read_text("utf-8").splitlines():
        if not line.startswith("#"):
            country, position, zone = line.split("\t")[:3]
            middle = max(position.rfind("+"), position.rfind("-"))
            found[zone] = (degrees(position[:middle]), degrees(position[middle:]), country)
    return found


def method_for(country):
    return list(METHODS)[_BY_COUNTRY.get(country, 1)]


def home():
    """A first guess from the time zone this PC is set to."""
    zone = bytes(QTimeZone.systemTimeZoneId().data()).decode()
    latitude, longitude, country = places().get(zone, (None, None, ""))
    return {"place": zone if latitude is not None else "", "latitude": latitude, "longitude": longitude,
            "method": method_for(country)}


def _sun(day):
    """The sun's declination in degrees, and the equation of time in hours."""
    d = day - 2451545.0
    g, q = math.radians((357.529 + 0.98560028 * d) % 360), (280.459 + 0.98564736 * d) % 360
    along = math.radians(q + 1.915 * math.sin(g) + 0.020 * math.sin(2 * g))
    tilt = math.radians(23.439 - 0.00000036 * d)
    right = math.degrees(math.atan2(math.cos(tilt) * math.sin(along), math.cos(along))) / 15 % 24
    return math.degrees(math.asin(math.sin(tilt) * math.sin(along))), (q / 15 - right + 12) % 24 - 12


def times(date, latitude, longitude, method, hanafi=False):
    """The six times of a date, as local datetimes. None where the sun does not rise and set that day."""
    fajr_angle, isha_angle = METHODS[method]
    lat = math.radians(latitude)
    start = date.toordinal() + 1721424.5 - longitude / 360

    def noon(guess):
        return 12 - _sun(start + guess / 24)[1]

    def at(angle, guess, before=False):
        down = math.radians(_sun(start + guess / 24)[0])
        cosine = (-math.sin(math.radians(angle)) - math.sin(down) * math.sin(lat)) / (math.cos(down) * math.cos(lat))
        if abs(cosine) > 1:
            return None
        hours = math.degrees(math.acos(cosine)) / 15
        return noon(guess) + (-hours if before else hours)

    sunrise, sunset = at(0.833, 6, before=True), at(0.833, 18)
    if sunrise is None or sunset is None:
        return None
    shadow = (2 if hanafi else 1) + math.tan(abs(lat - math.radians(_sun(start + 13 / 24)[0])))
    night = 24 - sunset + sunrise

    def twilight(angle, found, edge, direction):
        """In northern summers it never gets fully dark, so then a share of the night is used."""
        share = angle / 60 * night
        return edge + direction * share if found is None or abs(found - edge) > share else found

    hours = {
        "fajr": twilight(fajr_angle, at(fajr_angle, 5, before=True), sunrise, -1),
        "sunrise": sunrise,
        "dhuhr": noon(12),
        "asr": at(-math.degrees(math.atan(1 / shadow)), 13),
        "maghrib": sunset,
        "isha": sunset + int(isha_angle.split()[0]) / 60 if isinstance(isha_angle, str)
        else twilight(isha_angle, at(isha_angle, 18), sunset, 1),
    }
    midnight = datetime(date.year, date.month, date.day, tzinfo=timezone.utc)
    return {name: (midnight + timedelta(minutes=math.floor((h - longitude / 15) * 60 + 0.5))).astimezone()
            for name, h in hours.items()}


def hijri(date):
    """The Islamic date by calculation. The seen moon can make it a day different."""
    calendar = QCalendar(QCalendar.System.IslamicCivil)
    parts = calendar.partsFromDate(QDate(date.year, date.month, date.day))
    month = calendar.monthName(QLocale(QLocale.Language.English), parts.month, parts.year)
    return f"{parts.day} {month} {parts.year}"
