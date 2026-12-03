"""Sunrise/sunset tables for the day/night-by-sun patch (pure Python, no tzdata).

The unit has no GPS and no time zone: its clock is local wall time set by hand (or by the phone
over Bluetooth). So the table is built here, for a place chosen in the patcher, in that place's
local clock time, and indexed by day of year (index i = 1 Jan + i days of a leap year, which is
what the on-unit code computes; in common years dates after February are off by one day, which
moves sunrise by at most a few minutes).

Solar position: NOAA's "General Solar Position Calculations" (fractional-year series for the
equation of time and declination), sun centre at -0.833 deg for sunrise/sunset. Accuracy is a
minute or two, far finer than a screen theme needs.
"""
from __future__ import annotations

import datetime as _dt
import math
from dataclasses import dataclass

# Summer-time rules: (start, end) as (month, week, weekday) with week 5 = last, weekday 6 = Sunday.
# The on-unit table is fixed, so each boundary is placed on its average date over 28 years
# (at most 3-4 days from the real one); in those few days the switch is an hour off.
DST_RULES: dict[str, tuple[str, tuple[int, int, int] | None, tuple[int, int, int] | None]] = {
    "none": ("No summer time", None, None),
    "eu": ("Europe (last Sun Mar - last Sun Oct)", (3, 5, 6), (10, 5, 6)),
    "na": ("USA / Canada (2nd Sun Mar - 1st Sun Nov)", (3, 2, 6), (11, 1, 6)),
    "au": ("SE Australia (1st Sun Oct - 1st Sun Apr)", (10, 1, 6), (4, 1, 6)),
    "nz": ("New Zealand (last Sun Sep - 1st Sun Apr)", (9, 5, 6), (4, 1, 6)),
    "cl": ("Chile (1st Sun Sep - 1st Sun Apr)", (9, 1, 6), (4, 1, 6)),
}


@dataclass(frozen=True)
class Place:
    name: str
    lat: float          # degrees north
    lon: float          # degrees east
    utc_offset_min: int  # standard (winter) offset of the local clock
    dst: str            # key of DST_RULES


# Major cities by country/region. Offsets are standard time; DST rule as of 2025.
PLACES: tuple[Place, ...] = (
    # Europe
    Place("Austria - Vienna", 48.21, 16.37, 60, "eu"),
    Place("Belgium - Brussels", 50.85, 4.35, 60, "eu"),
    Place("Bulgaria - Sofia", 42.70, 23.32, 120, "eu"),
    Place("Croatia - Zagreb", 45.81, 15.98, 60, "eu"),
    Place("Czechia - Prague", 50.08, 14.44, 60, "eu"),
    Place("Denmark - Copenhagen", 55.68, 12.57, 60, "eu"),
    Place("Estonia - Tallinn", 59.44, 24.75, 120, "eu"),
    Place("Finland - Helsinki", 60.17, 24.94, 120, "eu"),
    Place("France - Paris", 48.86, 2.35, 60, "eu"),
    Place("France - Marseille", 43.30, 5.37, 60, "eu"),
    Place("Germany - Berlin", 52.52, 13.40, 60, "eu"),
    Place("Germany - Hamburg", 53.55, 9.99, 60, "eu"),
    Place("Germany - Cologne", 50.94, 6.96, 60, "eu"),
    Place("Germany - Frankfurt", 50.11, 8.68, 60, "eu"),
    Place("Germany - Munich", 48.14, 11.58, 60, "eu"),
    Place("Greece - Athens", 37.98, 23.73, 120, "eu"),
    Place("Hungary - Budapest", 47.50, 19.04, 60, "eu"),
    Place("Iceland - Reykjavik", 64.15, -21.94, 0, "none"),
    Place("Ireland - Dublin", 53.35, -6.26, 0, "eu"),
    Place("Italy - Rome", 41.90, 12.50, 60, "eu"),
    Place("Italy - Milan", 45.46, 9.19, 60, "eu"),
    Place("Latvia - Riga", 56.95, 24.11, 120, "eu"),
    Place("Lithuania - Vilnius", 54.69, 25.28, 120, "eu"),
    Place("Luxembourg", 49.61, 6.13, 60, "eu"),
    Place("Netherlands - Amsterdam", 52.37, 4.90, 60, "eu"),
    Place("Norway - Oslo", 59.91, 10.75, 60, "eu"),
    Place("Norway - Tromso", 69.65, 18.96, 60, "eu"),
    Place("Poland - Warsaw", 52.23, 21.01, 60, "eu"),
    Place("Portugal - Lisbon", 38.72, -9.14, 0, "eu"),
    Place("Romania - Bucharest", 44.43, 26.10, 120, "eu"),
    Place("Russia - Moscow", 55.76, 37.62, 180, "none"),
    Place("Russia - St Petersburg", 59.93, 30.36, 180, "none"),
    Place("Serbia - Belgrade", 44.79, 20.45, 60, "eu"),
    Place("Slovakia - Bratislava", 48.15, 17.11, 60, "eu"),
    Place("Slovenia - Ljubljana", 46.06, 14.51, 60, "eu"),
    Place("Spain - Madrid", 40.42, -3.70, 60, "eu"),
    Place("Spain - Barcelona", 41.39, 2.17, 60, "eu"),
    Place("Spain - Canary Islands", 28.12, -15.43, 0, "eu"),
    Place("Sweden - Stockholm", 59.33, 18.07, 60, "eu"),
    Place("Switzerland - Zurich", 47.38, 8.54, 60, "eu"),
    Place("Turkey - Istanbul", 41.01, 28.98, 180, "none"),
    Place("Ukraine - Kyiv", 50.45, 30.52, 120, "eu"),
    Place("United Kingdom - London", 51.51, -0.13, 0, "eu"),
    Place("United Kingdom - Edinburgh", 55.95, -3.19, 0, "eu"),
    # Americas
    Place("Argentina - Buenos Aires", -34.60, -58.38, -180, "none"),
    Place("Brazil - Sao Paulo", -23.55, -46.63, -180, "none"),
    Place("Canada - Toronto", 43.65, -79.38, -300, "na"),
    Place("Canada - Montreal", 45.50, -73.57, -300, "na"),
    Place("Canada - Calgary", 51.05, -114.07, -420, "na"),
    Place("Canada - Vancouver", 49.28, -123.12, -480, "na"),
    Place("Chile - Santiago", -33.45, -70.67, -240, "cl"),
    Place("Colombia - Bogota", 4.71, -74.07, -300, "none"),
    Place("Mexico - Mexico City", 19.43, -99.13, -360, "none"),
    Place("Peru - Lima", -12.05, -77.04, -300, "none"),
    Place("USA - New York", 40.71, -74.01, -300, "na"),
    Place("USA - Miami", 25.76, -80.19, -300, "na"),
    Place("USA - Chicago", 41.88, -87.63, -360, "na"),
    Place("USA - Dallas", 32.78, -96.80, -360, "na"),
    Place("USA - Denver", 39.74, -104.99, -420, "na"),
    Place("USA - Phoenix", 33.45, -112.07, -420, "none"),
    Place("USA - Los Angeles", 34.05, -118.24, -480, "na"),
    Place("USA - Seattle", 47.61, -122.33, -480, "na"),
    Place("USA - Anchorage", 61.22, -149.90, -540, "na"),
    Place("USA - Honolulu", 21.31, -157.86, -600, "none"),
    # Asia / Middle East / Africa
    Place("China - Beijing", 39.90, 116.41, 480, "none"),
    Place("China - Shanghai", 31.23, 121.47, 480, "none"),
    Place("Hong Kong", 22.32, 114.17, 480, "none"),
    Place("India - Delhi", 28.61, 77.21, 330, "none"),
    Place("India - Mumbai", 19.08, 72.88, 330, "none"),
    Place("Indonesia - Jakarta", -6.21, 106.85, 420, "none"),
    Place("Israel - Tel Aviv", 32.09, 34.78, 120, "eu"),
    Place("Japan - Tokyo", 35.68, 139.69, 540, "none"),
    Place("Malaysia - Kuala Lumpur", 3.14, 101.69, 480, "none"),
    Place("Philippines - Manila", 14.60, 120.98, 480, "none"),
    Place("Saudi Arabia - Riyadh", 24.71, 46.68, 180, "none"),
    Place("Singapore", 1.35, 103.82, 480, "none"),
    Place("South Korea - Seoul", 37.57, 126.98, 540, "none"),
    Place("Taiwan - Taipei", 25.03, 121.57, 480, "none"),
    Place("Thailand - Bangkok", 13.76, 100.50, 420, "none"),
    Place("UAE - Dubai", 25.20, 55.27, 240, "none"),
    Place("Vietnam - Ho Chi Minh City", 10.82, 106.63, 420, "none"),
    Place("Kenya - Nairobi", -1.29, 36.82, 180, "none"),
    Place("Nigeria - Lagos", 6.52, 3.38, 60, "none"),
    Place("South Africa - Johannesburg", -26.20, 28.05, 120, "none"),
    Place("South Africa - Cape Town", -33.92, 18.42, 120, "none"),
    # Oceania
    Place("Australia - Sydney", -33.87, 151.21, 600, "au"),
    Place("Australia - Melbourne", -37.81, 144.96, 600, "au"),
    Place("Australia - Brisbane", -27.47, 153.03, 600, "none"),
    Place("Australia - Adelaide", -34.93, 138.60, 570, "au"),
    Place("Australia - Perth", -31.95, 115.86, 480, "none"),
    Place("New Zealand - Auckland", -36.85, 174.76, 720, "nz"),
)


def place_by_name(name: str) -> Place:
    for p in PLACES:
        if p.name == name:
            return p
    raise KeyError(name)


def _nth_weekday(year: int, month: int, week: int, weekday: int) -> _dt.date:
    if week == 5:
        d = _dt.date(year + (month == 12), month % 12 + 1, 1) - _dt.timedelta(days=1)
        return d - _dt.timedelta(days=(d.weekday() - weekday) % 7)
    d = _dt.date(year, month, 1)
    return d + _dt.timedelta(days=(weekday - d.weekday()) % 7 + 7 * (week - 1))


def _leap_index(d: _dt.date) -> int:
    """Day index as the unit computes it (leap-year numbering)."""
    return (_dt.date(2024, d.month, d.day) - _dt.date(2024, 1, 1)).days


def dst_window(rule: str) -> tuple[int, int] | None:
    """(start, end) day indexes of summer time, averaged over 2025-2052; end < start in the south."""
    _label, start, end = DST_RULES[rule]
    if start is None or end is None:
        return None
    years = range(2025, 2053)
    s = round(sum(_leap_index(_nth_weekday(y, *start)) for y in years) / len(years))
    e = round(sum(_leap_index(_nth_weekday(y, *end)) for y in years) / len(years))
    return s, e


def _in_dst(i: int, window: tuple[int, int] | None) -> bool:
    if window is None:
        return False
    s, e = window
    return s <= i < e if s < e else (i >= s or i < e)


def sun_minutes_utc(lat: float, lon: float, day_index: int) -> tuple[float | None, float | None, str]:
    """Sunrise and sunset in minutes after 00:00 UTC for a day of the (leap) year.
    Returns (None, None, 'day'|'night') when the sun does not rise or set."""
    gamma = 2 * math.pi / 366 * day_index        # day_index = day of year - 1, noon term negligible here
    eqtime = 229.18 * (0.000075 + 0.001868 * math.cos(gamma) - 0.032077 * math.sin(gamma)
                       - 0.014615 * math.cos(2 * gamma) - 0.040849 * math.sin(2 * gamma))
    decl = (0.006918 - 0.399912 * math.cos(gamma) + 0.070257 * math.sin(gamma)
            - 0.006758 * math.cos(2 * gamma) + 0.000907 * math.sin(2 * gamma)
            - 0.002697 * math.cos(3 * gamma) + 0.00148 * math.sin(3 * gamma))
    phi = math.radians(lat)
    cos_ha = (math.cos(math.radians(90.833)) - math.sin(phi) * math.sin(decl)) / (math.cos(phi) * math.cos(decl))
    if cos_ha > 1:
        return None, None, "night"
    if cos_ha < -1:
        return None, None, "day"
    ha = math.degrees(math.acos(cos_ha))
    noon = 720 - 4 * lon - eqtime
    return noon - 4 * ha, noon + 4 * ha, ""


def build_table(lat: float, lon: float, utc_offset_min: int, dst: str, clock_follows_dst: bool = True) -> list[tuple[int, int]]:
    """366 (sunrise, sunset) pairs in minutes of the unit's local clock day (0..1440).
    Night is minute < sunrise or minute >= sunset; polar day (0, 1440), polar night (1440, 0).
    If sunrise/sunset fall outside the local day (extreme offsets), they are clamped."""
    if not (-90 <= lat <= 90 and -180 <= lon <= 180 and -720 <= utc_offset_min <= 840):
        raise ValueError("latitude/longitude/UTC offset out of range")
    window = dst_window(dst) if clock_follows_dst else None
    table = []
    for i in range(366):
        rise, sset, polar = sun_minutes_utc(lat, lon, i)
        if polar == "day":
            table.append((0, 1440))
            continue
        if polar == "night":
            table.append((1440, 0))
            continue
        off = utc_offset_min + (60 if _in_dst(i, window) else 0)
        r = min(1440, max(0, round(rise + off)))
        s = min(1440, max(0, round(sset + off)))
        table.append((r, s))
    return table


def table_summary(table: list[tuple[int, int]]) -> str:
    def hm(m: int) -> str:
        return f"{m // 60:02d}:{m % 60:02d}" if m < 1440 else "24:00"
    picks = [("1 Jan", 0), ("21 Mar", 80), ("21 Jun", 172), ("23 Sep", 266), ("21 Dec", 355)]
    return ", ".join(f"{label} {hm(table[i][0])}-{hm(table[i][1])}" for label, i in picks)
