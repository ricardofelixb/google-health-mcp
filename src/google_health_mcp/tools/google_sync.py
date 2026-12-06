"""Normalise Google Health data points into the cache's tables.

Three things about this API make a wrong number easy and a loud failure rare,
and every helper here exists for one of them: integers arrive as JSON strings,
a quantity that was not measured is absent rather than zero, and a few
quantities arrive defined differently from the figure an imported history
holds for them.
"""

import json
import logging
from datetime import date, datetime, timedelta, timezone

from .. import api, auth, config, db

logger = logging.getLogger(__name__)

#: Written into every row this module stores. The provider of the most recent
#: write, not of the row - the upsert keeps columns a writer does not name.
PROVIDER = "google"


def _number(value, cast):
    """A JSON value as a number, or None if it is not one.

    int64 arrives as a string, so every integer needs converting and a
    forgotten conversion concatenates instead of adding. Anything unparseable
    is absent rather than zero: a value we cannot read is not a measurement
    of nothing.
    """
    if value is None or isinstance(value, bool):
        return None
    try:
        return cast(value)
    except (TypeError, ValueError):
        return None


def _text(value) -> str | None:
    """An enum or label as Google sent it, or None if it is not a string."""
    return value if isinstance(value, str) and value else None


def _flag(value) -> int | None:
    """A JSON boolean as 1 or 0, or None: a string or number is not a yes or no."""
    return int(value) if isinstance(value, bool) else None


def _object(value) -> dict:
    """A nested JSON object, or an empty one if the field holds anything else."""
    return value if isinstance(value, dict) else {}


def _json(value) -> str | None:
    """An object or array as Google sent it, as JSON text; None for anything else."""
    return json.dumps(value) if isinstance(value, (dict, list)) and value else None


def _source(point: dict) -> str | None:
    """The point's `dataSource`, whole, as JSON text."""
    source = point.get("dataSource")
    return _json(source) if isinstance(source, dict) else None


def _date(payload: dict) -> str | None:
    """The day a daily point belongs to, from its own `date` field.

    Taken from the point rather than the requested window: binning a month's
    points onto the day we asked for would be silent and wrong.
    """
    parts = (payload or {}).get("date") or {}
    try:
        return f"{parts['year']:04d}-{parts['month']:02d}-{parts['day']:02d}"
    except (KeyError, TypeError, ValueError):
        return None


def _remove_absent(conn, table: str, start, end, held: set, key_of, unreadable: bool) -> int:
    """Remove what this provider wrote for [start, end] that the answer no longer holds.

    For the types a person logs and deletes by hand: Google stops sending a
    deleted entry with nothing to say so, and the cache should answer as
    Google does. Called once the handler has Google's complete answer for
    those dates, since every walk raises rather than return part of one.
    Rows another provider or an import wrote are never touched. An answer
    holding a point the handler could not read removes nothing, because that
    point may be one already stored. Returns the rows removed.
    """
    if unreadable:
        logger.info("kept every stored %s row: the answer held a point it could not read", table)
        return 0
    stored = db.rows_written_by(conn, table, PROVIDER, start.isoformat(), end.isoformat())
    removed = db.remove_rows(conn, table, [row for row in stored if key_of(row) not in held])
    if removed:
        logger.info(
            "removed %d %s row(s) Google no longer holds for %s to %s", removed, table, start, end
        )
    return removed


def _withdraw_absent(
    conn,
    table: str,
    start,
    end,
    held: dict[str, set],
    values: tuple,
    save,
    unreadable: bool,
    owned: str | None = None,
) -> int:
    """Clear each column this provider wrote on a day its source no longer answers for.

    For a daily row built from several sources, any of which a person can
    empty by deleting a day's entries: `held` maps each column to the days
    its source still answers for. `provider` names only a row's last writer,
    so on a table an import also writes, `owned` names the column listing
    which columns this provider wrote, and only those are withdrawn; an
    import's value beside them stays. A row left with none of `values` is
    removed. Returns the rows changed or removed.
    """
    if unreadable:
        logger.info("kept every stored %s row: the answer held a point it could not read", table)
        return 0
    changed = 0
    for row in db.rows_written_by(conn, table, PROVIDER, start.isoformat(), end.isoformat()):
        mine = set(held) if owned is None else set(_decoded_list(row[owned]))
        withdrawn = {
            column: None
            for column, days in held.items()
            if column in mine and row[column] is not None and row["date"] not in days
        }
        if not withdrawn:
            continue
        if all({**row, **withdrawn}[column] is None for column in values):
            db.remove_rows(conn, table, [row])
        else:
            if owned is not None:
                withdrawn[owned] = json.dumps(sorted(mine - set(withdrawn)))
            save(conn, {"date": row["date"], **withdrawn})
        changed += 1
    if changed:
        logger.info("withdrew from %d %s row(s) for %s to %s", changed, table, start, end)
    return changed


def _decoded_list(text) -> list:
    """A stored JSON list of column names, or an empty one if it is anything else."""
    try:
        value = json.loads(text) if isinstance(text, str) else None
    except ValueError:
        return []
    return value if isinstance(value, list) else []


def _window(start, end):
    """The half-open window a Google filter needs, from the loop's inclusive one.

    The sync loop hands every handler an inclusive end date; Google's ranges
    are closed-open, so passing it through would silently drop the most recent
    day - every run, invisibly, since the day arrives eventually anyway once
    it stops being the last one.
    """
    return start, end + timedelta(days=1)


def _daily_rows(
    data_type: str, start, end, field: str, build, qualifiers=frozenset(), google_only=frozenset()
):
    """Every daily point in the window, as (date, row) pairs ready to store.

    `build` returns the columns for one point, or None to skip it. A point
    with no date of its own is skipped rather than guessed at. `qualifiers`
    name columns that describe a measurement (how it was calculated, how sure
    it is): stored beside one, they never make a row on their own.
    `google_only` name measurements no import writes, which a point lacking
    them withdraws.
    """
    for point in api.list_google_data_points(data_type, *_window(start, end)):
        payload = point.get(field)
        if not isinstance(payload, dict):
            continue
        day = _date(payload)
        if day is None:
            logger.debug("%s point carried no date", data_type)
            continue
        columns = build(payload)
        if columns is None:
            continue
        # A column Google did not report for this day is omitted, not written
        # as None. The upsert treats an explicit None as "withdraw the stored
        # value", so naming every column unconditionally would clear whatever
        # an import left on days Google is quieter about.
        measured = {name: value for name, value in columns.items() if value is not None}
        if not set(measured) - qualifiers:
            continue
        # Named even when absent, and only once a measurement is found: a
        # qualifier, a source or a value only Google writes belongs to this
        # point, so one left from an earlier point would sit beside a value it
        # was not reported with.
        for name in qualifiers | google_only:
            measured.setdefault(name, None)
        measured["data_source"] = _source(point)
        yield {"date": day, "provider": PROVIDER, **measured}


_HEART_RATE_QUALIFIERS = frozenset({"calculation_method"})
_CARDIO_QUALIFIERS = frozenset({"cardio_fitness_level", "estimated", "vo2_max_covariance"})
#: Every column that describes a daily measurement rather than being one.
_DAILY_QUALIFIERS = _HEART_RATE_QUALIFIERS | _CARDIO_QUALIFIERS


def sync_heart_rate(conn, start, end) -> int:
    """Resting heart rate.

    Written through the upsert rather than through `save_heart_rate`, which
    always names `zones`: that helper would put an empty list over whatever
    zones the day already holds. `zones` is an import's time in each zone;
    Google's zone boundaries are another quantity, in `heart_rate_zones`.
    """
    count = 0
    for row in _daily_rows(
        "daily-resting-heart-rate",
        start,
        end,
        "dailyRestingHeartRate",
        lambda p: {
            "resting_hr": _number(p.get("beatsPerMinute"), int),
            "calculation_method": _text(
                _object(p.get("dailyRestingHeartRateMetadata")).get("calculationMethod")
            ),
        },
        qualifiers=_HEART_RATE_QUALIFIERS,
    ):
        db.save_heart_rate_row(conn, row)
        count += 1
    conn.commit()
    return count


def sync_heart_rate_zones(conn, start, end) -> int:
    """The four zone boundaries Google reports for each day, as sent.

    Read from Google's merged stream. Where Google holds two zone records for
    a day, a per-source list answers every date in the request twice, with
    differing zones and no telling which is right; the merged stream answers
    each date once, and matched a single-day list request on every date
    checked. On the two days measured holding two records, nothing showed
    which of them it picks is right. It carries no `dataSource`. A day the
    answer still carries twice is stored as the later point, as the upsert
    does for every daily type. Asked for exactly the range given, with no
    margin: a day's zones are one record rather than intervals an edge can
    cut, and every point is stored under the date it carries.
    """
    count = 0
    points = api.list_google_data_points(
        "daily-heart-rate-zones", *_window(start, end), view="reconcile"
    )
    for point in points:
        payload = point.get("dailyHeartRateZones")
        if not isinstance(payload, dict):
            continue
        day, zones = _date(payload), payload.get("heartRateZones")
        if day is None or not isinstance(zones, list) or not zones:
            continue
        db.save_heart_rate_zones(
            conn, {"date": day, "zone_boundaries": json.dumps(zones), "provider": PROVIDER}
        )
        count += 1
    conn.commit()
    return count


def sync_spo2(conn, start, end) -> int:
    """Nightly oxygen saturation.

    Google's bounds go to `avg_ci_low`/`avg_ci_high`. `min`/`max` are left to
    an import: on the history checked they matched, so writing them here
    would store one figure twice.
    """
    count = 0
    for row in _daily_rows(
        "daily-oxygen-saturation",
        start,
        end,
        "dailyOxygenSaturation",
        lambda p: {
            "avg": _number(p.get("averagePercentage"), float),
            "avg_ci_low": _number(p.get("lowerBoundPercentage"), float),
            "avg_ci_high": _number(p.get("upperBoundPercentage"), float),
            "std_dev": _number(p.get("standardDeviationPercentage"), float),
        },
        google_only=frozenset({"avg_ci_low", "avg_ci_high", "std_dev"}),
    ):
        db.save_spo2(conn, row)
        count += 1
    conn.commit()
    return count


def sync_hrv(conn, start, end) -> int:
    count = 0
    for row in _daily_rows(
        "daily-heart-rate-variability",
        start,
        end,
        "dailyHeartRateVariability",
        lambda p: {
            "daily_rmssd": _number(p.get("averageHeartRateVariabilityMilliseconds"), float),
            "deep_rmssd": _number(
                p.get("deepSleepRootMeanSquareOfSuccessiveDifferencesMilliseconds"), float
            ),
            "entropy": _number(p.get("entropy"), float),
            "non_rem_hr": _number(p.get("nonRemHeartRateBeatsPerMinute"), int),
        },
        google_only=frozenset({"entropy", "non_rem_hr"}),
    ):
        db.save_hrv(conn, row)
        count += 1
    conn.commit()
    return count


def sync_breathing_rate(conn, start, end) -> int:
    count = 0
    for row in _daily_rows(
        "daily-respiratory-rate",
        start,
        end,
        "dailyRespiratoryRate",
        lambda p: {"breaths_per_min": _number(p.get("breathsPerMinute"), float)},
    ):
        db.save_breathing_rate(conn, row)
        count += 1
    conn.commit()
    return count


def sync_skin_temperature(conn, start, end) -> int:
    """Nightly skin temperature, as a delta and as the two absolutes.

    `nightly_relative` is the delta from the personal baseline; Google reports
    the two absolutes instead, so one subtraction keeps the column meaning one
    thing. Both absolutes are stored beside it because they are strictly more
    information. Without a baseline there is no delta, and no delta is not a
    drift of zero. No import writes this table, so every column is Google's
    and a revision withdraws it.
    """

    def build(payload):
        nightly = _number(payload.get("nightlyTemperatureCelsius"), float)
        baseline = _number(payload.get("baselineTemperatureCelsius"), float)
        # Rounded to the precision the column already holds: 41.5 - 41.4 is
        # 0.10000000000000142 in binary, a precision neither reading had.
        relative = None if nightly is None or baseline is None else round(nightly - baseline, 4)
        return {
            "nightly_absolute": nightly,
            "baseline": baseline,
            "nightly_relative": relative,
            "nightly_stddev_30d": _number(payload.get("relativeNightlyStddev30dCelsius"), float),
        }

    count = 0
    for row in _daily_rows(
        "daily-sleep-temperature-derivations",
        start,
        end,
        "dailySleepTemperatureDerivations",
        build,
        google_only=frozenset(
            {"nightly_absolute", "baseline", "nightly_relative", "nightly_stddev_30d"}
        ),
    ):
        db.save_skin_temperature(conn, row)
        count += 1
    conn.commit()
    return count


def _rollup_date(point: dict) -> str | None:
    """The day a rollup point covers, from `civilStartTime`.

    A rollup answers under a different key from a daily list point, and its
    date sits one level further in - the same shape of difference that makes
    `rollupDataPoints` easy to read as `dataPoints`.
    """
    return _date((point or {}).get("civilStartTime") or {})


#: The only quantities where nothing measured and zero are the same thing.
#: A day can genuinely have no steps and no floors climbed; it cannot
#: genuinely have no heart rate. Naming them means adding a type forces the
#: decision rather than inheriting whichever default was nearest.
#:
#: Google's own list, from
#: developers.google.com/health/data-presence-and-true-zeros: altitude,
#: distance, floors, steps, total calories.
_TRUE_ZERO_TYPES = frozenset({"steps", "distance", "floors", "total-calories", "altitude"})


def _rollup_values(
    data_type: str, start, end, field: str, extract, skipped=None, seen=None
) -> dict:
    """Map of day to extracted value for one rollup type.

    `skipped`, given a list, collects every point with no readable date;
    `seen`, given a set, collects every day a point arrived for whose value
    could not be read, which is still a day Google answers for.

    Three states, not two. No point for a day means the day is unknown and it
    is absent from the map. A point present whose value field is omitted means
    a measured zero - but only for the quantities where zero is a real reading;
    for anything else it is still absence, because a heart rate of nothing is
    not a heart rate of zero.

    Google documents the omitted field for `list`, and says a rollup reports a
    true zero as an explicit 0 instead - so the last branch covers a shape the
    reference does not describe, and reads it the way `list` would.
    """
    values = {}
    for point in api.daily_roll_up(data_type, *_window(start, end)):
        day = _rollup_date(point)
        payload = point.get(field)
        if day is None:
            if skipped is not None:
                skipped.append(point)
            continue
        extracted = extract(payload) if isinstance(payload, dict) else None
        if extracted is not None:
            values[day] = extracted
        elif data_type in _TRUE_ZERO_TYPES and isinstance(payload, dict):
            values[day] = 0
        elif seen is not None:
            seen.add(day)
    return values


#: Google's activity levels, and the column each one's minutes fill.
_ACTIVITY_LEVEL_COLUMNS = {
    "LIGHT": "lightly_active_minutes",
    "MODERATE": "fairly_active_minutes",
    "VIGOROUS": "very_active_minutes",
}


def _activity_minutes(payload: dict) -> dict | None:
    """The minute columns one `active-minutes` rollup point fills, or None for none."""
    levels = payload.get("activeMinutesRollupByActivityLevel")
    columns = {}
    for entry in levels if isinstance(levels, list) else ():
        column = _ACTIVITY_LEVEL_COLUMNS.get(entry.get("activityLevel"))
        minutes = _number(entry.get("activeMinutesSum"), int)
        if column is not None and minutes is not None:
            columns[column] = minutes
    parts = [columns.get(c) for c in ("fairly_active_minutes", "very_active_minutes")]
    if parts != [None, None]:
        # A part written alone would leave a stored total that no longer adds
        # up, so the total is rewritten with its parts, or withdrawn.
        columns["active_minutes"] = None if None in parts else sum(parts)
    return columns or None


def sync_activity(conn, start, end) -> int:
    """A day of activity, assembled from five rollups.

    Each source is independent, so a day present in one and missing from
    another still gets a row carrying what is known - the upsert leaves the
    columns this writer does not name.

    `calories_out` comes from `total-calories` and never from adding active
    and basal energy: basal can return nothing at all for an account, so that
    sum would silently drop the larger half of the number.

    The activity minutes come from `active-minutes`, Google's daily rollup of
    time at each activity level: LIGHT, MODERATE and VIGOROUS fill
    `lightly_active_minutes`, `fairly_active_minutes` and `very_active_minutes`,
    and `active_minutes` is the moderate plus the vigorous minutes, as the
    column has always been defined. A level the point omits is left unwritten
    rather than read as zero, as `sync_azm` treats a zone. The total is
    written whenever either of its parts is, and withdrawn when only one is:
    one part alone would understate it, and a stored total beside a rewritten
    part would no longer add up. A point naming neither leaves it untouched.

    `activity-level` is not read for them, though its vocabulary maps onto the
    same columns: its raw list returns more minute-long segments than the day
    has minutes, because `list` is the per-source view and the sources
    overlap, and it has no daily rollup to carry Google's reconciliation.

    `sedentary_minutes` is not written: nothing Google sends partitions a day,
    so deriving it as the day minus the rest would invent a number. It stays
    NULL, as `sleep.efficiency` and `weight.bmi` already do, and an imported
    row's value is left untouched.
    """
    steps = _rollup_values("steps", start, end, "steps", lambda p: _number(p.get("countSum"), int))
    distance = _rollup_values(
        "distance",
        start,
        end,
        "distance",
        lambda p: (
            None
            if (mm := _number(p.get("millimetersSum"), float)) is None
            else round(mm / 1_000_000, 6)
        ),
    )
    floors = _rollup_values(
        "floors", start, end, "floors", lambda p: _number(p.get("countSum"), int)
    )
    calories = _rollup_values(
        "total-calories", start, end, "totalCalories", lambda p: _number(p.get("kcalSum"), float)
    )
    minutes = _rollup_values("active-minutes", start, end, "activeMinutes", _activity_minutes)
    count = 0
    for day in sorted(set(steps) | set(distance) | set(floors) | set(calories) | set(minutes)):
        row = {"date": day, "provider": PROVIDER, **minutes.get(day, {})}
        for source, column in (
            (steps, "steps"),
            (distance, "distance_km"),
            (floors, "floors"),
            (calories, "calories_out"),
        ):
            if day in source:
                row[column] = source[day]
        db.save_activity(conn, row)
        count += 1
    conn.commit()
    return count


def sync_azm(conn, start, end) -> int:
    """Active zone minutes. The total is the sum of the three zones."""
    zones = (
        ("sumInFatBurnHeartZone", "fat_burn_minutes"),
        ("sumInCardioHeartZone", "cardio_minutes"),
        ("sumInPeakHeartZone", "peak_minutes"),
    )
    count = 0
    for point in api.daily_roll_up("active-zone-minutes", *_window(start, end)):
        day = _rollup_date(point)
        payload = point.get("activeZoneMinutes")
        if day is None or not isinstance(payload, dict):
            continue
        measured = {
            column: value
            for field, column in zones
            if (value := _number(payload.get(field), int)) is not None
        }
        # A point carrying no zone at all is not a day of no active minutes.
        # Writing the row anyway inserts a day of NULLs that health_get_azm
        # returns as an entry and compare mode counts, and stamps `provider`
        # over whatever wrote the day's values.
        if not measured:
            continue
        row = {
            "date": day,
            "provider": PROVIDER,
            **measured,
            "total_minutes": sum(measured.values()),
        }
        db.save_azm(conn, row)
        count += 1
    conn.commit()
    return count


_SLEEP_STAGE_COLUMNS = {
    "DEEP": "deep_minutes",
    "LIGHT": "light_minutes",
    "REM": "rem_minutes",
    "AWAKE": "wake_minutes",
}


def _local_date(timestamp: str | None, offset: str | None) -> str | None:
    """The calendar date a UTC timestamp falls on in the user's own time.

    Sleep is binned by when a night ended locally, and the response carries no
    civil end time - only the UTC instant and an offset like "3600s". Ignoring
    the offset moves every night that ends just after local midnight back a
    day, which is a whole night in the wrong row.
    """
    if not timestamp:
        return None
    try:
        moment = datetime.fromisoformat(timestamp.replace("Z", "+00:00"))
    except ValueError:
        return None
    # An unreadable offset is not zero: defaulting to UTC moves a whole night
    # into the wrong day, silently. Absent is treated as zero because that is
    # what the field means when the instant is already UTC.
    seconds = 0 if offset is None else _number(str(offset).rstrip("s"), int)
    if seconds is None:
        return None
    return (moment + timedelta(seconds=seconds)).date().isoformat()


def sync_sleep(conn, start, end) -> int:
    """One row a night, aggregating every session that night was recorded as.

    A fragmented night - a wake-and-resume, or a main sleep plus a nap -
    arrives as several sessions sharing an end date. The table is keyed by
    date, so without aggregation the last session written replaces the night
    with its shortest piece. Summing them is also what an imported row holds,
    which keeps a series comparable across the two.

    `efficiency` is never written: nothing Google reports corresponds to it,
    and a lookalike computed here would sit in a column beside values that
    mean something else. The column keeps whatever it already holds.
    """
    nights: dict[str, dict] = {}
    for point in api.list_google_data_points("sleep", *_window(start, end)):
        payload = point.get("sleep")
        if not isinstance(payload, dict):
            continue
        interval = payload.get("interval") or {}
        night = _local_date(interval.get("endTime"), interval.get("endUtcOffset"))
        if night is None:
            continue
        summary = payload.get("summary") or {}

        accumulated = nights.setdefault(night, {"date": night, "provider": PROVIDER, "sessions": 0})
        accumulated["sessions"] += 1
        for field, column in (
            ("minutesAsleep", "total_minutes"),
            ("minutesInSleepPeriod", "sleep_period_minutes"),
        ):
            value = _number(summary.get(field), int)
            if value is not None:
                accumulated[column] = accumulated.get(column, 0) + value
        for stage in summary.get("stagesSummary") or []:
            column = _SLEEP_STAGE_COLUMNS.get(stage.get("type"))
            minutes = _number(stage.get("minutes"), int)
            if column and minutes is not None:
                accumulated[column] = accumulated.get(column, 0) + minutes

        started, ended = interval.get("startTime"), interval.get("endTime")
        if started and (accumulated.get("start_time") or started) >= started:
            accumulated["start_time"] = started
        if ended and (accumulated.get("end_time") or ended) <= ended:
            accumulated["end_time"] = ended

    for row in nights.values():
        db.save_sleep(conn, row)
    conn.commit()
    return len(nights)


def sync_sleep_sessions(conn, start, end) -> int:
    """Each session, stored whole: the point exactly as Google sent it.

    Keyed by the session's resource name and dated like the nightly row, by
    its local end, so the two agree on which night a session belongs to.
    Nothing is extracted but what the key, the date and the ordering need.
    """
    count = 0
    for point in api.list_google_data_points("sleep", *_window(start, end)):
        payload = point.get("sleep")
        identifier = point.get("name")
        if not isinstance(payload, dict) or not isinstance(identifier, str) or not identifier:
            continue
        interval = payload.get("interval") or {}
        night = _local_date(interval.get("endTime"), interval.get("endUtcOffset"))
        if night is None:
            continue
        db.save_sleep_session(
            conn,
            {
                "session_id": identifier,
                "date": night,
                "start_time": _text(interval.get("startTime")),
                "end_time": _text(interval.get("endTime")),
                "record": json.dumps(point),
                "provider": PROVIDER,
            },
        )
        count += 1
    conn.commit()
    return count


def _civil(payload: dict) -> tuple[str | None, str | None]:
    """The local date and timestamp a sample was taken at.

    A sample carries the moment rather than a day, and `civilTime` is already
    the user's own clock - so the date comes from there rather than from the
    UTC `physicalTime`, which would move an early-morning reading to the day
    before.
    """
    civil = (payload.get("sampleTime") or {}).get("civilTime") or {}
    day = _date(civil)
    if day is None:
        return None, None
    clock = civil.get("time") or {}
    stamp = "{}T{:02d}:{:02d}:{:02d}".format(
        day,
        clock.get("hours", 0) or 0,
        clock.get("minutes", 0) or 0,
        clock.get("seconds", 0) or 0,
    )
    return day, stamp


def _samples(data_type: str, field: str, start, end, skipped: list):
    """Each readable sample in the window; `skipped` collects the rest."""
    for point in api.list_google_data_points(data_type, *_window(start, end)):
        payload = point.get(field)
        day, stamp = _civil(payload) if isinstance(payload, dict) else (None, None)
        if day is None:
            skipped.append(point)
            continue
        yield day, stamp, payload


def sync_weight(conn, start, end) -> int:
    """Weight and body fat: two data types, one row a day.

    They are recorded by the same event on the scales, so a reading of each
    belongs in one row. `bmi` is never written - Google reports height and
    weight but no BMI, and computing one would put a derived value in a
    column holding measured ones. A day whose weigh-ins or body-fat readings
    were all deleted has that figure withdrawn. An import writes this table
    too, so `google_columns` lists which columns Google wrote, and only those
    are ever withdrawn; an imported figure on the same day stays.
    """
    days: dict[str, dict] = {}
    # A day a reading arrived for is a day Google still holds, even when the
    # reading's value cannot be read.
    held: dict[str, set] = {"weight_kg": set(), "fat_pct": set()}
    undated: list = []
    for day, _stamp, payload in _samples("weight", "weight", start, end, undated):
        held["weight_kg"].add(day)
        grams = _number(payload.get("weightGrams"), float)
        if grams is not None:
            days.setdefault(day, {"date": day, "provider": PROVIDER})["weight_kg"] = grams / 1000
    for day, _stamp, payload in _samples("body-fat", "bodyFat", start, end, undated):
        held["fat_pct"].add(day)
        percentage = _number(payload.get("percentage"), float)
        if percentage is not None:
            days.setdefault(day, {"date": day, "provider": PROVIDER})["fat_pct"] = percentage

    written = db.google_columns(conn, "weight", start.isoformat(), end.isoformat())
    for day, row in days.items():
        mine = written.get(day, set()) | {c for c in ("weight_kg", "fat_pct") if c in row}
        db.save_weight(conn, {**row, "google_columns": json.dumps(sorted(mine))})
    _withdraw_absent(
        conn,
        "weight",
        start,
        end,
        held,
        ("weight_kg", "fat_pct", "bmi"),
        db.save_weight,
        bool(undated),
        owned="google_columns",
    )
    conn.commit()
    return len(days)


def _store_readings(conn, points, field: str, save, table: str, start, end) -> int:
    """Every sample point given, stored whole under its resource name.

    Dated by the sample's own civil time, as the daily `weight` row is. A
    reading Google no longer sends for the window is removed. The fetch
    stays in each handler, where the scope check can read its data type.
    """
    count = 0
    held: set = set()
    unreadable = False
    for point in points:
        payload = point.get(field)
        identifier = point.get("name")
        if not isinstance(identifier, str) or not identifier:
            unreadable = True
            continue
        # Held even if it cannot be stored: Google still has it.
        held.add(identifier)
        day, stamp = _civil(payload) if isinstance(payload, dict) else (None, None)
        if day is None:
            continue
        save(
            conn,
            {
                "reading_id": identifier,
                "datetime": stamp,
                "date": day,
                "record": json.dumps(point),
                "provider": PROVIDER,
            },
        )
        count += 1
    _remove_absent(conn, table, start, end, held, lambda r: r["reading_id"], unreadable)
    conn.commit()
    return count


def sync_weight_readings(conn, start, end) -> int:
    """Every weigh-in, where the daily `weight` row keeps one a day."""
    points = api.list_google_data_points("weight", *_window(start, end))
    return _store_readings(
        conn, points, "weight", db.save_weight_reading, "weight_readings", start, end
    )


def sync_body_fat_readings(conn, start, end) -> int:
    """Every body-fat reading, where the daily `weight` row keeps one a day."""
    points = api.list_google_data_points("body-fat", *_window(start, end))
    return _store_readings(
        conn, points, "bodyFat", db.save_body_fat_reading, "body_fat_readings", start, end
    )


def _interval_day(payload: dict) -> str | None:
    """The civil date an interval starts on, which is what its list filter reads."""
    interval = payload.get("interval")
    civil = interval.get("civilStartTime") if isinstance(interval, dict) else None
    return _date(civil) if isinstance(civil, dict) else None


def _with_margin(start, end):
    """The window to ask for when storing [start, end] a day at a time.

    A day of margin either side, so neither day asked for sits at the edge of
    the request, where a merged stream could answer it in part.
    """
    return max(start, date.min + timedelta(days=1)) - timedelta(days=1), end + timedelta(days=2)


def _store_day_lists(
    conn, points, field: str | None, day_of, save, start, end, emptied_table: str | None = None
) -> int:
    """Each local day in [start, end] the answer holds, stored as its points as sent.

    For types where a per-point key would not hold: points with no usable
    name, whose intervals Google may revise after first sending them, or
    entries a person deletes. The day is the row, and a re-sync of it
    replaces the day's points. A row is written only for a day the answer
    holds, from an answer paged to exhaustion. With `emptied_table`, for the
    hand-logged types, a day in [start, end] the answer no longer holds is
    removed from that table, as a day whose every entry was deleted;
    otherwise no row is ever removed. Days outside [start, end] are the
    request's margin and are left alone. The fetch stays in each handler,
    where the scope check can read its data type. With `field` None, `day_of`
    is given the whole point, for a rollup bucket dated by its own start.
    Returns the days written.
    """
    first, last = start.isoformat(), end.isoformat()
    days: dict[str, list] = {}
    unreadable = False
    for point in points:
        payload = point if field is None else point.get(field)
        day = day_of(payload) if isinstance(payload, dict) else None
        if day is None:
            unreadable = True
            continue
        if not first <= day <= last:
            continue
        days.setdefault(day, []).append(point)
    for day, held in days.items():
        save(conn, {"date": day, "points": json.dumps(held), "provider": PROVIDER})
    if emptied_table is not None:
        _remove_absent(conn, emptied_table, start, end, set(days), lambda r: r["date"], unreadable)
    conn.commit()
    return len(days)


def sync_sedentary_periods(conn, start, end) -> int:
    """Sedentary periods, from Google's merged stream: phone tracking can write them too."""
    points = api.list_google_data_points(
        "sedentary-period", *_with_margin(start, end), view="reconcile"
    )
    return _store_day_lists(
        conn, points, "sedentaryPeriod", _interval_day, db.save_sedentary_periods, start, end
    )


def sync_altitude_gains(conn, start, end) -> int:
    """Altitude gained per interval. Google counts altitude among its true zeros."""
    points = api.list_google_data_points("altitude", *_with_margin(start, end))
    return _store_day_lists(
        conn, points, "altitude", _interval_day, db.save_altitude_gains, start, end
    )


def sync_swim_lengths(conn, start, end) -> int:
    """Lengths the watch detected passively, which need not belong to a swim workout."""
    points = api.list_google_data_points("swim-lengths-data", *_with_margin(start, end))
    return _store_day_lists(
        conn, points, "swimLengthsData", _interval_day, db.save_swim_lengths, start, end
    )


def sync_respiratory_rate_sleep(conn, start, end) -> int:
    """Breathing rate by sleep stage, every summary a night carries.

    Each point's `name` has an empty data-point id, so every summary shares
    one: a key on it would hold a single row. Dated by the sample's civil time.
    """
    points = api.list_google_data_points(
        "respiratory-rate-sleep-summary", *_with_margin(start, end)
    )
    return _store_day_lists(
        conn,
        points,
        "respiratoryRateSleepSummary",
        lambda payload: _civil(payload)[0],
        db.save_respiratory_rate_sleep,
        start,
        end,
    )


def sync_food_entries(conn, start, end) -> int:
    """Each food logged, as sent: name, meal, serving, energy and nutrients.

    Kept a day at a time rather than by each entry's own name, so a re-sync
    of a day replaces its entries, and a day the answer no longer holds,
    whose every entry was deleted, is removed.
    """
    points = api.list_google_data_points("nutrition-log", *_with_margin(start, end))
    return _store_day_lists(
        conn,
        points,
        "nutritionLog",
        _interval_day,
        db.save_food_entries,
        start,
        end,
        emptied_table="food_entries",
    )


def sync_water_entries(conn, start, end) -> int:
    """Each drink logged, as sent. Kept a day at a time, as food entries are."""
    points = api.list_google_data_points("hydration-log", *_with_margin(start, end))
    return _store_day_lists(
        conn,
        points,
        "hydrationLog",
        _interval_day,
        db.save_water_entries,
        start,
        end,
        emptied_table="water_entries",
    )


#: The bucket the cache keeps heart rate in. Google stores it a second apart,
#: and the tool's finest answer is this, so nothing finer is ever kept.
HEART_RATE_BUCKET_SECONDS = 300


def _local_midnight(day: date) -> datetime:
    """The host's midnight starting `day`, as an aware datetime.

    UTC's, for a day too early to convert: no reading is that old, and the
    conversion raises at the first representable date. The exception is the
    host's: `ValueError` or `OverflowError` where the conversion overflows, and
    `OSError` on Windows, which refuses a local time it will not represent.
    """
    try:
        return datetime(day.year, day.month, day.day).astimezone()
    except (OSError, OverflowError, ValueError):
        return datetime(day.year, day.month, day.day, tzinfo=timezone.utc)


def _bucket_day(point: dict) -> str | None:
    """The host's local date a rollup bucket starts on, or None if it will not parse."""
    try:
        moment = datetime.fromisoformat(point.get("startTime"))
    except (TypeError, ValueError):
        return None
    if moment.tzinfo is None:
        return None
    return moment.astimezone().date().isoformat()


def sync_heart_rate_intraday(conn, start, end) -> int:
    """Heart rate through each local day, as Google's five-minute rollup of it.

    A rollup bucket is fixed physical time and carries no offset, so the days
    are the host's: each bucket is dated by the local date it starts on, and
    the request runs between local midnights, with the margin every day-list
    type asks for. A bucket nothing was worn in carries no value and is not
    kept, so a day with nothing worn writes no row.
    """
    first, last = _with_margin(start, end)
    points = api.roll_up(
        "heart-rate", _local_midnight(first), _local_midnight(last), HEART_RATE_BUCKET_SECONDS
    )
    worn = [p for p in points if isinstance(p, dict) and isinstance(p.get("heartRate"), dict)]
    return _store_day_lists(conn, worn, None, _bucket_day, db.save_heart_rate_intraday, start, end)


def sync_core_temperature(conn, start, end) -> int:
    """Manually logged body temperature, keyed by timestamp and value.

    Google gives these an `id`, which is not keyed on: the table's key
    predates it, and changing a primary key is a table rebuild rather than a
    migration. A reading deleted in the app is removed, and so is the old
    key of one edited there: an edit keeps the id and changes the value
    (measured on a value edit), so the old key is one Google no longer
    sends. The removal comes after every save, so a save that fails removes
    nothing. The other fields are written as None when absent, since the row
    is one reading rather than a day several writers share.
    """
    count = 0
    held: set = set()
    unreadable = False
    for point in api.list_google_data_points("core-body-temperature", *_window(start, end)):
        payload = point.get("coreBodyTemperature")
        day, stamp = _civil(payload) if isinstance(payload, dict) else (None, None)
        celsius = _number(payload.get("temperatureCelsius"), float) if day else None
        if day is None or celsius is None:
            unreadable = True
            continue
        held.add((stamp, celsius))
        db.save_core_temperature(
            conn,
            {
                "datetime": stamp,
                "date": day,
                "temp_celsius": celsius,
                "reading_id": _text(payload.get("id")),
                "measurement_location": _text(payload.get("measurementLocation")),
                "data_source": _source(point),
                "provider": PROVIDER,
            },
        )
        count += 1
    _remove_absent(
        conn,
        "core_temperature",
        start,
        end,
        held,
        lambda r: (r["datetime"], r["temp_celsius"]),
        unreadable,
    )
    conn.commit()
    return count


def _seconds(duration: str | None) -> float | None:
    """A protobuf duration like "1576.800s" as a number of seconds."""
    if not isinstance(duration, str) or not duration.endswith("s"):
        return None
    return _number(duration[:-1], float)


def _days_another_provider_recorded(conn) -> set[str]:
    """Days whose workouts belong to an earlier provider, and are left to it.

    An imported workout carries whatever identifier its source used, and
    Google keys a workout by a resource name, so the same session arrives
    under a key that inserts rather than corrects - and a backfill over an
    imported history would hold every workout twice. Nothing stored can tell
    the pair apart either: workouts mirrored from another service collide on
    (start_time, duration, name), so deduping on it would delete rows that are
    genuinely distinct.

    Per day rather than a cut-off date, so a day the earlier provider never
    recorded is still filled. A day this provider wrote is not in the set, so
    re-syncing a window still corrects its own rows.
    """
    return {
        row[0]
        for row in conn.execute(
            "SELECT DISTINCT date FROM exercises WHERE provider IS NULL OR provider != ?",
            (PROVIDER,),
        )
    }


def sync_exercises(conn, start, end) -> int:
    """Workouts, keyed by the resource name Google gives each one.

    A workout with no identifier is skipped rather than stored under an empty
    key, where each one would overwrite the last. A workout deleted in the
    app is removed, and its route with it. Google filters workouts by their
    civil start and they are dated here from the UTC start and offset, which
    can disagree by a day, so the request carries a day of margin either
    side: a workout stored under any date in [start, end] is then in the
    answer if Google still holds it.
    """
    covered = _days_another_provider_recorded(conn)
    skipped = 0
    count = 0
    held: set = set()
    unreadable = False
    for point in api.list_google_data_points("exercise", *_with_margin(start, end)):
        payload = point.get("exercise")
        identifier = point.get("name")
        if not isinstance(identifier, str) or not identifier:
            unreadable = True
            continue
        # Held even if it cannot be stored or is left to another provider:
        # Google still has it.
        held.add(identifier)
        if not isinstance(payload, dict):
            continue
        interval = payload.get("interval") or {}
        day = _local_date(interval.get("startTime"), interval.get("startUtcOffset"))
        if day is None:
            continue
        if day in covered:
            skipped += 1
            continue

        metrics = payload.get("metricsSummary") or {}
        seconds = _seconds(payload.get("activeDuration"))
        millimetres = _number(metrics.get("distanceMillimeters"), float)
        row = {
            "date": day,
            "name": payload.get("displayName") or payload.get("exerciseType"),
            "duration_min": None if seconds is None else round(seconds / 60),
            "calories": _number(metrics.get("caloriesKcal"), float),
            "avg_hr": _number(metrics.get("averageHeartRateBeatsPerMinute"), int),
            "steps": _number(metrics.get("steps"), int),
            "distance_km": None if millimetres is None else round(millimetres / 1_000_000, 6),
            "start_time": interval.get("startTime"),
            "source": ((point.get("dataSource") or {}).get("device") or {}).get("displayName"),
            "log_type": payload.get("exerciseType"),
            "provider": PROVIDER,
            # Everything else the workout carries, as Google sent it. Written
            # even when absent, as this id-keyed row's other fields are, so a
            # revised workout withdraws what Google stopped sending.
            "end_time": _text(interval.get("endTime")),
            "start_utc_offset": _text(interval.get("startUtcOffset")),
            "end_utc_offset": _text(interval.get("endUtcOffset")),
            "active_seconds": seconds,
            "notes": _text(payload.get("notes")),
            "create_time": _text(payload.get("createTime")),
            "update_time": _text(payload.get("updateTime")),
            "metrics_summary": _json(payload.get("metricsSummary")),
            "exercise_metadata": _json(payload.get("exerciseMetadata")),
            "exercise_events": _json(payload.get("exerciseEvents")),
            "splits": _json(payload.get("splits")),
            "split_summaries": _json(payload.get("splitSummaries")),
            "data_source": _source(point),
        }
        db.save_exercise(conn, identifier, row)
        count += 1
    if unreadable:
        logger.info("kept every stored exercises row: the answer held a point it could not read")
    else:
        stored = db.rows_written_by(conn, "exercises", PROVIDER, start.isoformat(), end.isoformat())
        gone = [{"log_id": row["log_id"]} for row in stored if row["log_id"] not in held]
        db.remove_rows(conn, "exercise_routes", gone)
        removed = db.remove_rows(conn, "exercises", gone)
        if removed:
            logger.info(
                "removed %d exercises row(s) Google no longer holds for %s to %s",
                removed,
                start,
                end,
            )
    conn.commit()
    if skipped:
        logger.info("left %d workout(s) to the provider that already recorded their day", skipped)
    return count


def sync_ecg(conn, start, end) -> int:
    """Electrocardiograms, stored whole.

    The waveform is kept with the two numbers that make it readable - the
    sampling frequency and the millivolt scaling factor - because without
    either it is an array of meaningless integers.

    Duration is stored rather than derived on read: the interval carries only
    a start time, so a reading's length is samples over frequency and nothing
    downstream should have to know that. Without a frequency there is no
    duration, and dividing by an absent rate would invent one.
    """
    count = 0
    for point in api.list_google_data_points("electrocardiogram", *_window(start, end)):
        reading = point.get("electrocardiogram")
        identifier = point.get("name")
        if not isinstance(reading, dict) or not identifier:
            continue
        interval = reading.get("interval") or {}
        day = _local_date(interval.get("startTime"), interval.get("startUtcOffset"))
        if day is None:
            continue

        samples = reading.get("waveformSamples")
        hertz = _number(reading.get("samplingFrequencyHertz"), int)
        duration = None
        if isinstance(samples, list) and hertz:
            duration = round(len(samples) / hertz, 3)

        db.save_ecg(
            conn,
            {
                "reading_id": identifier,
                "date": day,
                "start_time": interval.get("startTime"),
                "avg_bpm": _number(reading.get("beatsPerMinuteAvg"), int),
                "classification": reading.get("resultClassification"),
                "lead_number": _number(reading.get("leadNumber"), int),
                "sampling_hz": hertz,
                "scaling_factor": _number(reading.get("millivoltsScalingFactor"), int),
                "duration_sec": duration,
                "waveform": None if samples is None else json.dumps(list(samples)),
                "device_model": (reading.get("medicalDeviceInfo") or {}).get("deviceModel"),
                "provider": PROVIDER,
            },
        )
        count += 1
    conn.commit()
    return count


def sync_irn(conn, start, end) -> int:
    """Irregular-rhythm notifications.

    Not exercised against a real alert, so the shape follows the published
    schema alone.
    """
    count = 0
    for point in api.list_google_data_points("irregular-rhythm-notification", *_window(start, end)):
        alert = point.get("irregularRhythmNotification")
        identifier = point.get("name")
        if not isinstance(alert, dict) or not identifier:
            continue
        interval = alert.get("interval") or {}
        day = _local_date(interval.get("startTime"), interval.get("startUtcOffset"))
        if day is None:
            continue
        windows = alert.get("alertWindows")
        db.save_irn(
            conn,
            {
                "alert_id": identifier,
                "date": day,
                "start_time": interval.get("startTime"),
                "end_time": interval.get("endTime"),
                "alert_windows": None if windows is None else json.dumps(windows),
                "device_model": (alert.get("medicalDeviceInfo") or {}).get("deviceModel"),
                "provider": PROVIDER,
            },
        )
        count += 1
    conn.commit()
    return count


def sync_cardio_fitness(conn, start, end) -> int:
    """Cardio fitness, as one value rather than the range the column also holds.

    `vo2_max_low` and `vo2_max_high` are never written. Google reports a single
    figure where the band columns hold a reported range, so writing it into
    both ends would collapse a real four-wide range to a point and store the
    difference between two definitions as though it were a measurement.

    Not exercised against a live reading, so the field name follows
    `DailyVO2Max` in the discovery document.
    """
    count = 0
    for row in _daily_rows(
        "daily-vo2-max",
        start,
        end,
        "dailyVo2Max",
        lambda p: {
            "vo2_max": _number(p.get("vo2Max"), float),
            "cardio_fitness_level": _text(p.get("cardioFitnessLevel")),
            "estimated": _flag(p.get("estimated")),
            "vo2_max_covariance": _number(p.get("vo2MaxCovariance"), float),
        },
        qualifiers=_CARDIO_QUALIFIERS,
    ):
        db.save_cardio_fitness(conn, row)
        count += 1
    conn.commit()
    return count


def sync_food_log(conn, start, end) -> int:
    """A day's intake and hydration, from two independent rollups.

    Rolled up rather than listed, though both types answer either way: a list
    returns one point per logged entry, so a day's figure would end up being
    whichever apple was logged last.

    The two sources are independent, so a day carrying only one of them writes
    only that column and leaves the other as it stands. A day a source no
    longer answers for, its entries all deleted, has that column withdrawn,
    and a day left with neither is removed. No import writes this table, so
    every row this provider last wrote is Google's alone.
    """
    skipped: list = []
    food_days: set = set()
    water_days: set = set()
    calories = _rollup_values(
        "nutrition-log",
        start,
        end,
        "nutritionLog",
        lambda p: _number((p.get("energy") or {}).get("kcalSum"), float),
        skipped,
        food_days,
    )
    water = _rollup_values(
        "hydration-log",
        start,
        end,
        "hydrationLog",
        lambda p: _number((p.get("amountConsumed") or {}).get("millilitersSum"), float),
        skipped,
        water_days,
    )
    count = 0
    for day in sorted(set(calories) | set(water)):
        row = {"date": day, "provider": PROVIDER}
        for source, column in ((calories, "calories_in"), (water, "water_ml")):
            if day in source:
                row[column] = source[day]
        db.save_food_log(conn, row)
        count += 1
    _withdraw_absent(
        conn,
        "food_log",
        start,
        end,
        {"calories_in": set(calories) | food_days, "water_ml": set(water) | water_days},
        ("calories_in", "water_ml"),
        db.save_food_log,
        bool(skipped),
    )
    conn.commit()
    return count


#: Each account record, the scope it is read under, and its fetch.
_ACCOUNT_RECORDS = (
    ("profile", "profile", lambda: api.get_profile()),
    ("settings", "settings", lambda: api.get_settings()),
    ("irn_profile", "irn", lambda: api.get_irn_profile()),
)


def sync_account(conn, start, end) -> int:
    """The profile, settings and irregular-rhythm enrolment, as Google sent them.

    Records of the account rather than dated series, so the window does not
    apply: each run stores the current record whole. An empty answer writes
    nothing rather than a record of nothing.

    Gated per record rather than per type, because the three sit under
    different scopes: a grant lacking one still stores the other two. A
    record that fails is re-raised once the rest are stored, so the type
    fails; unlike a route, these are three fixed records, and one that keeps
    failing is worth seeing. No answer, a token refresh answered 200 with no
    token, or a rate limit stops at once, since the next record is likely to
    fare the same.
    """
    missing = set(config.missing_scopes(auth.granted_scopes()) or ())
    fetched_at = datetime.now(timezone.utc).isoformat()
    refused = None
    count = 0
    for resource, scope, fetch in _ACCOUNT_RECORDS:
        if scope in missing or scope not in config.GOOGLE_SCOPE_READERS:
            continue
        try:
            body = fetch()
        except (api.HealthNetworkError, api.HealthRateLimitError):
            raise
        except (api.HealthAuthError, api.HealthAPIError) as e:
            refused = refused or e
            continue
        if not isinstance(body, dict) or not body:
            continue
        db.save_account(
            conn,
            {
                "resource": resource,
                "body": json.dumps(body),
                "fetched_at": fetched_at,
                "provider": PROVIDER,
            },
        )
        count += 1
    conn.commit()
    if refused is not None:
        raise refused
    return count


#: Height is logged rarely and long ago, so every sync reads its whole history
#: rather than the window: a single reading from years back is the usual case,
#: and no incremental window would ever reach it.
_HEIGHT_HISTORY_START = date(1970, 1, 1)


def sync_height(conn, start, end) -> int:
    """Height readings, in millimetres as Google reports them."""
    count = 0
    until = _window(start, end)[1]
    for point in api.list_google_data_points("height", _HEIGHT_HISTORY_START, until):
        payload = point.get("height")
        if not isinstance(payload, dict):
            continue
        day, stamp = _civil(payload)
        millimetres = _number(payload.get("heightMillimeters"), int)
        if day is None or millimetres is None:
            continue
        db.save_height(
            conn, {"datetime": stamp, "date": day, "height_mm": millimetres, "provider": PROVIDER}
        )
        count += 1
    conn.commit()
    return count


def sync_exercise_routes(conn, start, end) -> int:
    """The TCX export of every exercise in the window that recorded GPS.

    Only an exercise Google marks `hasGps` is exported: without GPS the export
    is an empty activity. A route already held is not fetched again, since a
    recorded route does not change and one can run to hundreds of kilobytes.

    A day whose workouts `sync_exercises` leaves to another provider is left
    here too: the workout listed for it carries that provider's id, so a
    route stored under Google's would be one nothing can look up.

    One workout whose export fails is left out and logged, so it cannot fail
    the type on every run; a later sync asks again while the workout is still
    inside its window. No answer, a token refresh answered 200 with no token,
    a refusal or a rate limit fails the type, since each says the next export
    is likely to fare the same.
    """
    held = db.route_ids(conn)
    covered = _days_another_provider_recorded(conn)
    failed = 0
    count = 0
    for point in api.list_google_data_points("exercise", *_window(start, end)):
        payload = point.get("exercise")
        identifier = point.get("name")
        if not isinstance(payload, dict) or not isinstance(identifier, str) or identifier in held:
            continue
        metadata = payload.get("exerciseMetadata")
        if not isinstance(metadata, dict) or metadata.get("hasGps") is not True:
            continue
        interval = payload.get("interval") or {}
        day = _local_date(interval.get("startTime"), interval.get("startUtcOffset"))
        if day is None or day in covered:
            continue
        try:
            tcx = api.export_exercise_tcx(identifier)
        except api.HealthNetworkError:
            raise
        except api.HealthAPIError:
            failed += 1
            continue
        db.save_exercise_route(
            conn, {"log_id": identifier, "date": day, "tcx": tcx, "provider": PROVIDER}
        )
        count += 1
    conn.commit()
    if failed:
        logger.info("%d route export(s) failed and were not stored", failed)
    return count


#: What the sync loop calls for each cached type. Taken as an argument by
#: `run_sync` rather than read inside it, so a caller can sync a subset into a
#: copy of the database without the loop knowing anything about providers.
GOOGLE_SYNC_HANDLERS = {
    "heart_rate": sync_heart_rate,
    "heart_rate_zones": sync_heart_rate_zones,
    "spo2": sync_spo2,
    "hrv": sync_hrv,
    "breathing_rate": sync_breathing_rate,
    "skin_temperature": sync_skin_temperature,
    "activity": sync_activity,
    "azm": sync_azm,
    "sleep": sync_sleep,
    "weight": sync_weight,
    "core_temperature": sync_core_temperature,
    "exercises": sync_exercises,
    "ecg": sync_ecg,
    "irn": sync_irn,
    "cardio_fitness": sync_cardio_fitness,
    "food_log": sync_food_log,
    "account": sync_account,
    "height": sync_height,
    "exercise_routes": sync_exercise_routes,
    "sleep_sessions": sync_sleep_sessions,
    "weight_readings": sync_weight_readings,
    "body_fat_readings": sync_body_fat_readings,
    "sedentary_periods": sync_sedentary_periods,
    "altitude_gains": sync_altitude_gains,
    "swim_lengths": sync_swim_lengths,
    "respiratory_rate_sleep": sync_respiratory_rate_sleep,
    "food_entries": sync_food_entries,
    "water_entries": sync_water_entries,
    "heart_rate_intraday": sync_heart_rate_intraday,
}

_METRICS = ("health_metrics_and_measurements",)
_ACTIVITY = ("activity_and_fitness",)

#: The scopes each handler reads under, so a sync skips a type the grant
#: cannot read rather than failing it on a 403 every run until the person
#: consents again. `account` gates its records one by one instead.
HANDLER_SCOPES = {
    "heart_rate": _METRICS,
    "heart_rate_zones": _METRICS,
    "spo2": _METRICS,
    "hrv": _METRICS,
    "breathing_rate": _METRICS,
    "skin_temperature": _METRICS,
    "activity": _ACTIVITY,
    "azm": _ACTIVITY,
    "sleep": ("sleep",),
    "weight": _METRICS,
    "core_temperature": _METRICS,
    "exercises": _ACTIVITY,
    "ecg": ("ecg",),
    "irn": ("irn",),
    "cardio_fitness": _ACTIVITY,
    "food_log": ("nutrition",),
    "account": (),
    "height": _METRICS,
    "exercise_routes": ("activity_and_fitness", "location"),
    "sleep_sessions": ("sleep",),
    "weight_readings": _METRICS,
    "body_fat_readings": _METRICS,
    "sedentary_periods": _ACTIVITY,
    "altitude_gains": _ACTIVITY,
    "swim_lengths": _ACTIVITY,
    "respiratory_rate_sleep": _METRICS,
    "food_entries": ("nutrition",),
    "water_entries": ("nutrition",),
    "heart_rate_intraday": _METRICS,
}
