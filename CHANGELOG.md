# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## Unreleased

### When you ask about your heart rate

- When during a night or a day it was high:
  - `health_get_heart_rate_intraday` returns your heart rate through a window, as the lowest, average and highest rate per 5, 10, 15, 30 or 60 minutes, and says when it peaked. Use it to see whether a late dinner or an afternoon workout raised your pulse overnight.
  - Without a window it covers the latest night's sleep in the cache. A window can run to 7 days.
  - The cache keeps Google's five-minute summary of your heart rate rather than every reading.

### When you ask about your activity

- Active minutes:
  - `health_get_activity` now fills `lightly_active_minutes`, `fairly_active_minutes`, `very_active_minutes` and `active_minutes` (fairly plus very) from Google's active minutes. Before, they were empty for anything synced from Google. `sedentary_minutes` stays empty: Google has no daily figure for it.

### After upgrading

- On a multi-host setup, upgrade the syncing host first and let it sync once. This release adds a table, and the first host to open the cache creates it.
- A first sync of heart rate through the day covers the last 30 days. For older history, run `google-health-mcp sync --types heart_rate_intraday --since <date>`. For active minutes on days synced before this release, run `google-health-mcp sync --types activity --since <date>`.
- This release asks for no new permission.

### Packaging

- The repository no longer carries a Dockerfile. No image was ever published from it. Install from PyPI (`pip install google-health-mcp` / `uvx google-health-mcp`).

## 1.13.0 - 2026-11-22

This release reads more of what Google holds: heart-rate zones, sedentary periods, altitude, swim lengths, breathing by sleep stage, and each food and drink you log. What you change or delete in the app now changes in the cache too, and a new rebuild shows anything else that differs from Google. This release asks for no new permission.

### When you ask about your activity

- More of your day:
  - `health_get_activity_events` returns each sedentary period, altitude gain and swim length. Each comes with its start, end, UTC offset and values, or the whole record with `include_records`. It covers the last 7 days unless you ask for more.
  - Swim lengths are the ones your watch notices on its own. They can appear on days without a swim workout.
  - `health_get_heart_rate_zones` returns Google's four heart-rate zones for each day. Each zone has its lowest and highest heart rate.

### When you ask about food and drink

- Each entry, not only the day's total:
  - `health_get_food_log` takes `include_entries`. It adds each food and drink you logged, with its time and UTC offset. A food comes with its name, meal, serving, calories and nutrients, and a drink with its amount. It covers the last 7 days unless you ask for more.
  - A day's totals and its entries are refreshed together.
- A clearer empty answer:
  - When the cache holds nothing for the period, the tool offers a live fetch, as the other tools do.

### When you ask about sleep

- Breathing by sleep stage:
  - `health_get_breathing_rate` takes `include_sleep_summaries`. It adds your breathing rate for the whole night and for deep, light and REM sleep, each with its time and UTC offset.
- Steadier nightly figures:
  - Some figures arrive only with Google's own readings: HRV entropy and non-REM heart rate, the SpO2 bounds and spread, and every skin temperature figure. When Google revises a day, these follow the revision. A figure the revised day lacks is cleared, not left behind. Imported history is untouched.

### When you change or delete something in the app

- What you log by hand now matches the app:
  - A food, drink, body temperature, weigh-in, body-fat reading or workout you delete in the app leaves the cache at the next sync of its date. A deleted workout takes its route with it.
  - An entry or reading you edit in the app replaces its old value, so trends count it once.
  - A day whose entries you all deleted has its daily totals cleared too.
  - Imported history is never touched.
- A way to check everything else:
  - `health_rebuild`, or `google-health-mcp rebuild`, fetches a date range again from Google, for any type. It lists every row that would go and every value that would change.
  - It changes nothing unless you pass `apply`, so you can read the list first.
  - An imported value beside Google's stays, as long as Google still holds that row. A row Google no longer holds goes, with anything imported on it, and the list shows it.
  - If Google sends back nothing a type can store, that type keeps its rows and the list says why.

### After upgrading

- On a multi-host setup, upgrade the syncing host first and let it sync once. This release adds tables, and the first host to open the cache creates them. A cache-only host doing that would write to the shared file.
- A first sync of the new data covers the last 30 days. For older history, run `google-health-mcp sync --types heart_rate_zones,sedentary_periods,altitude_gains,swim_lengths,respiratory_rate_sleep,food_entries,water_entries --since <date>`.
- `sync --types` and `health_sync` accept those seven new names.
- Something you deleted or edited before this release is put right when its date is next synced. For older dates, run `google-health-mcp rebuild --since <date>` to see what would change, then again with `--apply`.
- One exception: a daily weight or body-fat figure synced before this release stays in `health_get_weight` after you delete every reading behind it, and a rebuild does not clear it either. The readings themselves leave `health_get_weight_readings`.

### For developers

- VO2 max is read under the activity and fitness permission, where Google's data-type reference lists it.

## 1.12.0 - 2026-11-06

### Fixed

- In offline mode an empty answer keeps the tool's own note, such as "Requires sleep tracking.", and replaces only the re-fetch hint with the offline one. It replaced the whole hint, note included.
- Opening the cache closes the connection when the schema or a migration cannot be applied, for example on a read-only copy of an older cache. It was left open until the error was cleaned up.

### Changed

- Tool results are sent as text only. Each also carried the same JSON again as escaped structured content, which some clients, Claude Code among them, show the model in place of the text. That copy is longer than the text by its `{"result": ...}` wrapper and by one character for every quotation mark and backslash. Tools no longer declare an output schema, so a client that read `structuredContent` must read the text content instead.

## 1.11.1 - 2026-11-06

### Fixed

- An empty answer from a query tool called with `live=True` no longer says "Try live=True". The call has just re-fetched the window, so the hint sent the model to repeat it. The tool's own note, such as "Requires sleep tracking.", is still given. An empty answer from the cache still offers the re-fetch. Every query tool's re-fetch hint now has the same wording.
- A query tool that fails while reading the cache closes its database connection there and then, rather than leaving it open until the error is cleaned up.

## 1.11.0 - 2026-11-05

### Fixed

- A date range whose start is after its end is refused, naming both dates. It got an empty answer, which reads as no data. An end date given without a start does not reach that refusal: the start now counts back from the end date or today, whichever is earlier, so `end_date="2020-01"` alone covers the tool's default span before the end of January 2020, where it got an empty answer.
- A date of the right shape that does not exist, such as `2026-13` or `2026-02-30`, or a count of days reaching past year 1, is refused with the accepted formats. It ended in "Error executing tool" with no reason given, and so did a full date followed by a newline and an end date of `9999-12`, which is now read as the last day of 9999. A month or a day count followed by a newline was read as if the newline were not there, and is refused too.
- `health_trends` checks its dates before syncing, as the other tools do.
- `health_trends`' `compare` refuses a period that names no dates, saying which one, before it syncs. A month of 13 or a count of days reaching past year 1 ended in "Error executing tool". `last_0d` was answered over a range ending before it started, and a period with trailing characters, such as `last_30dx`, was read as if they were not there. Both periods now count from the same day, where a compare running across midnight could give them a day in common or leave a day between them.

### Changed

- A `compare` that cannot be parsed is refused as an error, like any other bad date, rather than returned as an `error` field inside a normal reply.
- Tool results are compact JSON rather than indented. Indentation made a result's size grow with the square of its nesting, so a deeply nested reply from Google could become megabytes. Only whitespace changes.

### Packaging

- The container image is built on Python 3.15 instead of 3.14. Python 3.15 joins the CI matrix and the supported-version classifiers. `requires-python` is unchanged at `>=3.13`.

## 1.10.0 - 2026-11-02

### Fixed

- A running server now picks up the tokens written by `google-health-mcp auth` without a restart. It read the token and client files once and kept using those copies. While the OAuth app is in Testing, a refresh token expires after a week. Re-authorising did not help a running server: it kept sending the expired token, so every request failed until a restart.
- A running server no longer undoes a new consent. When its access token next expired, it refreshed with the grant it had first read. It then saved that old grant over the new one. A consent that added permissions could be lost within the hour.
- A token refresh no longer saves over a token file that changed while its request to Google was in flight. The server uses the file's token if it is still valid.
- A refused refresh is no longer reported as needing `google-health-mcp auth` when the token file changed meanwhile. The server uses the new token if it is still valid. Otherwise it reports a network error, and the next call refreshes from the new file. A sync records that as an error, which `doctor` grades as a warning rather than a failure.
- A token refresh answered with success but no usable access token no longer asks for `google-health-mcp auth`. The answer is reported as a network error, which `doctor` grades as a warning. The next call asks again with the same grant. An access token that is not text is no longer saved.
- A refresh answer no longer overwrites the stored refresh token with an unusable one. Unusable means blank, not text, or outside the characters OAuth allows in a token. The stored copy is the only one. `google-health-mcp auth` now fails rather than saving a consent holding an unusable access or refresh token.
- An unusable token already in the token file is no longer used. Unusable means blank, not text, or outside the characters OAuth allows in a token. A blank or numeric access token used to be sent to Google. One that an HTTP header cannot carry failed the request with an unexpected error. An unusable access token is now refreshed. An unusable refresh token is no longer sent, and the error asks for `google-health-mcp auth`. `doctor` reports an unusable refresh token as a failure. For an unusable access token it says the next call refreshes it.
- `doctor` no longer fails over a missing or empty access token beside a usable refresh token. That alone no longer makes it exit 1, because the next call repairs it. Its checks on the refresh token's expiry and age now run in that case too, and can still fail. It no longer says a token will be refreshed when there is no refresh token to do it.
- A blank `scope`, in a token answer or in the token file, no longer reads as a grant holding nothing. Every later sync used to skip every type until the next `google-health-mcp auth`. A blank scope now counts as not reported. The next sync refreshes a token file holding one, which replaces it.
- A stored `scope` holding none of the requested permissions is now refreshed once by each sync before any type is skipped. A junk value used to skip every type with no request to correct it. A grant that really holds none of them costs one extra request per sync.
- A token answer's `expires_in` now gets the default lifetime if it is not a finite number. `Infinity` used to be stored as never expiring, so that token was never refreshed. `NaN` and `-Infinity` were read as already expired. A `refresh_token_expires_in` that is not a finite number now records no expiry. `google-health-mcp auth` no longer warns of a week's expiry for one. An oversized integer in either field no longer ends `google-health-mcp auth` in a traceback.
- A token file whose `expires_at` is not a finite number is refreshed on the next call, which replaces the value. `doctor` no longer asks for `google-health-mcp auth` over one, or over an expiry far in the past. A stored refresh token expiry that is not a number is now dropped at the next refresh. An expiry that refresh reports can then replace it. The kept value could hide the short-lived token warning in `doctor`.
- A reply or credential file nested too deeply to parse is now treated as unreadable. A data reply reports an unreadable response and saves nothing. A token refresh reply reports a network error and saves nothing. `doctor` reports such a file as unreadable rather than as a bug in `doctor`.
- `doctor` no longer says an access token is valid in its last five minutes. The next call refreshes such a token rather than sending it, and `doctor` now says so.

## 1.9.0 - 2026-10-20

### Changed

- Exercise routes and sleep sessions are stored compressed. They take up most of a cache that holds many GPS workouts. What the tools return is unchanged.
- A cache written by an earlier release keeps working as it is. The first sync after upgrading compresses the routes and sessions it already holds. It then rewrites the file to give the freed space back. This happens once, and only on a host that syncs. A cache-only host (`GOOGLE_HEALTH_MCP_OFFLINE`) never rewrites the cache.
- **On a multi-host setup, upgrade the cache-only hosts first, then the syncing host.** An earlier release cannot read the compressed values. Its `health_get_sleep_sessions` fails on them. Its `health_get_exercise_route` returns unreadable text with `include_tcx`. Nothing converts a cache back to the old storage.

## 1.8.0 - 2026-10-04

### Changed

- A one-off 500, 502 or 503 from the Google Health API no longer fails a data type. The request is sent again after short waits. An error that outlasts them is reported as before, with the same message. A failed token refresh is not retried. During a lasting outage each failing request takes longer to report. A full sync can then take minutes longer to fail.

## 1.7.0 - 2026-09-29

### Added

- `health_get_sleep_sessions` returns each sleep session as Google recorded it, where `health_get_sleep` sums a night: its type, Google's metadata (main sleep, nap, manually edited, stage status), its full summary, and the device that recorded it. Every stage segment, short awakening and out-of-bed segment is returned with `include_stages`; without it, how many of each. `sync --types` and `health_sync` accept `sleep_sessions`.
- `health_get_weight_readings` returns every weigh-in and body-fat reading as Google recorded each one, where `health_get_weight` keeps one row a day: the reading in Google's own unit, when it was taken, and the device or app that recorded it. `sync --types` and `health_sync` accept `weight_readings` and `body_fat_readings`.
- A first sync of the three new types covers the last 30 days (or `--days`). Fetch older history with `sync --types sleep_sessions,weight_readings,body_fat_readings --since <date>`.
- The daily list types store more of what Google sends with them: HRV `entropy` and `non_rem_hr`, the resting heart rate's `calculation_method`, SpO2's `std_dev` (the spread of the daily averages over the past 7 to 30 days), skin temperature's `nightly_stddev_30d`, and cardio fitness's `cardio_fitness_level`, `estimated` and `vo2_max_covariance`. Each of these types, breathing rate included, also stores `data_source`: the device, platform, application and recording method Google says the reading came from. The query tools return them.
- `health_get_exercises` returns everything else a workout carries: its end time and UTC offsets, Google's own active duration, notes, and Google's metrics summary whole (pace, speed, elevation gain, heart-rate zone durations, mobility), its metadata and data source. Every exercise event, split and split summary is returned with `include_detail`; without it, how many of each, as `detail_counts`, where `null` means none is stored.
- `health_get_core_temperature` returns where each reading was taken (`measurement_location`), Google's id for it, and its data source.

### Changed

- **On a multi-host setup, upgrade the syncing host first and let it sync once, then upgrade the cache-only hosts promptly.** This release adds tables and adds columns to existing ones, and whichever host opens the database first with the new version makes those changes, so a cache-only host upgraded first writes to the shared database. Until a cache-only host is upgraded, it returns the new columns as stored: `data_source` on the daily types, body temperature and workouts as unprocessed JSON text, and every workout with its metrics summary, metadata, events, splits and split summaries as JSON text too, all of them on every call.
- The first schema migrations: an existing database gains these columns on open. Rows synced before the upgrade keep them empty until a re-sync of their window with `sync --since`.
- A day's calories burned, a day's food calories and water, and a workout's calories are stored as Google sends them, decimals included, rather than cut to a whole number, so calorie totals in `health_trends` and `health_get_lifetime_stats` carry a decimal too. `health_get_lifetime_stats` rounds its calorie and distance totals to one decimal. Rows synced before the upgrade keep the whole number until their window is re-synced.
- Body temperature readings are now corrected by a re-sync rather than left as first stored, which is what lets the new fields fill on readings already held, and a synced reading now carries `provider`. A sync reports every body temperature reading it wrote, where it used to count only new ones.

## 1.6.0 - 2026-09-28

### Added

- `health_get_profile` returns your profile (age, membership start, stride lengths), settings (units, time zone, locale) and irregular-rhythm enrolment, each as the record Google returns.
- `health_get_height` returns height readings, in millimetres as Google reports them. Every sync reads the whole height history, since a single reading from years back is the usual case.
- `health_get_exercise_route` returns a workout's GPS route as the TCX file Google exports. Only workouts recorded with GPS have one. The TCX text is returned only with `include_tcx`. Days whose workouts came from an import are left out, since the workouts listed for them carry the import's ids and a route could not be looked up.
- `sync --types` and `health_sync` accept three new types: `account` (profile, settings and enrolment), `height` and `exercise_routes`. A first sync of routes covers the last 30 days (or `--days`), so fetch older ones with `sync --types exercise_routes --since <date>`. One workout whose export fails is left out and logged rather than failing the type, so it cannot fail every run; a later sync asks again only while that workout is inside its window, so an older one needs `--since`. No answer from Google, a refusal or a rate limit still fails the type.
- When your authorisation lacks a permission this version reads, every successful tool response carries an `authorisation` note naming it and the fix, `doctor` reports it under the new check `missing-scopes`, and `sync` prints it. The note comes from the shared database, so a cache-only host with no token carries it too.
- `auth` checks the account you consented with. Choosing a Google account that is not linked to Google Health produces a grant that authorises but reads nothing; `auth` now says so and exits 1, and `sync` and `health_sync` say to authorise again with the right account instead of reporting a bare `API error 400`.

### Changed

- Two more read-only scopes are requested: `profile.readonly` and `location.readonly`, the second for workout routes. **Tick both on your project's Data Access page, then run `google-health-mcp auth` again** to grant them, and `google-health-mcp sync` to fetch the new data straight away rather than on tomorrow's first query. Until you do, the data types that need them are skipped rather than failed, so `sync` still exits 0, everything else keeps syncing, and the `authorisation` note names what is missing.
- A data type whose permission the grant lacks is now skipped by every sync, recorded as `skipped` in the sync log rather than as an error.
- A 504 from Google outside a paged listing is reported as an API error rather than as an unexpected failure, and so is a connection reset or a response cut off mid-read, which is reported as a network error.
- The token file now also records the scopes Google reports granting. A token from before this release records none, so the first sync after upgrading refreshes it once to learn them before fetching anything.
- **On a multi-host setup, upgrade the syncing host first and let it sync once before upgrading the cache-only hosts.** This release adds tables, and whichever host opens the database first with the new version creates them.

### Fixed

- `health_get_spo2` and `health_trends` no longer tell the model that an imported night's `min`/`max` and a synced night's `avg_ci_low`/`avg_ci_high` are different measurements that must never be combined. On the history checked, the imported pair matched Google's bounds on every night carrying both. Stored data and responses are unchanged.
- A query tool no longer re-syncs on every call in the hours after local midnight east of UTC. Its once-a-day check compared the last sync's UTC date with the local date, so a sync made after local midnight read as the day before.
- `doctor` no longer tells an upgraded install that the tables this version added have lost their history. A database an older release last wrote simply lacks them, and nothing is lost.

## 1.5.0 - 2026-09-06

### Fixed

- `doctor` no longer reports a data type as a stopped series when no successful sync has ever recorded a row for it. Such a series cannot resume, so the warning was permanent, and a warning nothing can clear is the state the report then spends its life in. Where a monitor matches the `stopped-series` slug it also held that monitor down, which on a monitor carrying other signals silenced those too.
- The exempted type is still reported, graded `ok`, carrying the new `series-never-filled` check name. A check that simply goes quiet about a type reads as one that has gone blind, and a monitor watching `stopped-series` cannot otherwise tell a series that recovered from one this build stopped judging.

### Changed

- The exemption is on positive evidence only, and says only what it observed: that no successful sync wrote those rows, never where they came from. A type absent from `sync_log`, or whose `records_added` total is NULL, is unknown and judged exactly as before, so an existing cache and one this package did not write both keep today's behaviour. Only `ok` rows count, because a run that errored records no rows either. And the total must sum to an integer: SQLite sums a text column to a real `0.0`, so a foreign writer storing something other than a count would otherwise exempt a type that genuinely stopped.

## 1.4.0 - 2026-09-06

### Fixed

- `health_get_exercises` refuses an `exercise_type` that matches no workout name in your cache, instead of reporting the period as empty. A typo came back as `No exercise entries found for this period`, which says you did not train rather than that the filter could not be used, and a caller has no way to tell one from the other. The refusal names the workouts the cache holds and keeps the `live=True` hint, since a name absent from the cache may be a window that was never synced rather than a workout you have never done. Google names the workouts, so those names are read from your own data rather than declared in the tool's schema, and a workout type recorded for the first time needs no change here.
- In offline mode the refusal says live fetch is disabled and that the host owning the cache must sync the period, rather than suggesting `live=True`. An empty answer already said that, but a refusal is raised rather than returned, so it bypassed the correction.
- A filter is matched against stored names in one place, so a name outside ASCII is found whatever case you ask in. The match ran in SQL, whose `LOWER` folds ASCII alone, so `LÄUFEN` found nothing while `CYCLING` worked.

### Changed

- `exercise_type` now refuses two things it used to answer. A value matching no cached name is refused rather than reported as an empty period, and `%` and `_` are ordinary characters rather than SQL wildcards, so `%` no longer matches every workout. It is still a substring match rather than an exact one.

## 1.3.0 - 2026-09-02

### Fixed

- `health_trends` reads the aggregation period it was asked for. Any value other than `weekly` or `quarterly` fell through to monthly, so a period the tool did not recognise returned twelve months of correct figures labelled with whatever was sent. `"aggregation": "not-a-period"` sat beside a full year of real data. Nothing was empty and nothing failed, which made it worse than an error: the numbers were right and the label describing them was not.

### Changed

- `data_type` and `period` accept only their listed values, and those values are declared in the tool's schema rather than checked inside it. A caller sending anything else now gets a validation error naming the accepted values, where an unrecognised `data_type` previously returned `{"error": ...}` after the tool had already run a sync for it. The `data_type` values a caller is offered are exactly the ones the tool can answer, because the schema is built from the dispatch it reads.

## 1.2.0 - 2026-08-31

### Fixed

- `health_trends` no longer abandons its database connection when it is given a date it cannot parse. It opened the cache before validating the argument and closed it only on the way out, so a rejected call left the handle for the cyclic garbage collector to reclaim instead of closing it at the point of failure.

### Changed

- `mcp` 2.1.1, up from 2.0.0. That release keeps a `ToolError`'s text and replaces every other exception's with `Error executing tool <name>`, which on its own would have left a query tool answering a date it cannot parse, or an expired token, with nothing but that line. The errors this package raises as its own types now travel as `ToolError`, so a caller still gets the text that says what to do: which date formats parse, that the token needs re-authorising, that the grant is missing a scope. Anything unplanned keeps the new behaviour and stays in the server's log, which is where the absolute path in a failure to read the token file or the cache belongs.

## 1.1.1 - 2026-08-21

### Fixed

- On Windows, `google-health-mcp doctor` no longer reports the OAuth callback port free while an earlier `google-health-mcp auth` still holds it. The check binds the port to see whether anything is there, and it asked for address reuse so that a socket left closing by the previous `auth` run would not read as a conflict. Windows grants that request against a socket that asked for reuse itself - which the callback server did until this release - so the one holder the check most needed to see was the one it could bind straight over. A port held by an unrelated process was reported correctly throughout. Reuse is now asked for only where it means what it is for, which on Windows trades that for the port reading as busy for a few minutes after authorising.
- `google-health-mcp auth` reports a busy callback port instead of ending in a traceback, and binds it before opening the browser rather than after, so a run that cannot receive the callback does not send you to an authorisation page first.

### Packaging

- The package declares `Operating System :: OS Independent`, and CI runs the suite on Linux, macOS and Windows. It had only ever been tested on Linux while claiming every platform.

### Security

- On Windows, `google-health-mcp auth` no longer lets another process take over the port the authorisation code arrives on. The callback listener inherited `allow_reuse_address` from `http.server`, which on POSIX only waives the wait after a previous run. Windows reads it as consent to be displaced, so another process could bind over the live listener and receive the callback - and the code it carries is enough to obtain the tokens. The listener no longer asks to share the address, which is what closes it, and asks for exclusive use as well. The cost is Windows-only: after a run the port stays held until the previous connection has finished closing, normally a couple of minutes, and `auth` has to be retried until it has. Nothing changes on Linux or macOS.

## 1.1.0 - 2026-08-20

### Added

- `doctor --json` emits the findings as JSON on stdout, for a monitor rather than a person. Each finding carries a `check` field: a stable identifier to match on, since `name` is prose and interpolates the data type. `stopped-series` is the first, because a stopped data series is graded a warning and `doctor` exits non-zero only on a failure, so the exit code cannot carry the one condition an external monitor most needs. The exit code is unchanged in both formats.
- The JSON payload names the package version that produced it. Without it a consumer cannot tell "no stopped series" from "this build has no such check": an earlier release omits the `check` field entirely, and one earlier still rejects `--json` and exits 2.

## 1.0.0 - 2026-08-20

### Added

- First release. Reads the Google Health API into a local SQLite cache and serves it over MCP: resting heart rate, activity, exercises, sleep, weight and body fat, SpO2, HRV, active zone minutes, breathing rate, skin and core temperature, cardio fitness, food and water, electrocardiograms, and irregular-rhythm notifications.
- `health_trends` aggregates any cached daily series by week, month or quarter, and compares two periods.
- `health_get_ecg` returns a reading's classification, average rate and duration; the waveform itself travels only when asked for, since a single trace is thousands of voltages.
- Offline mode (`GOOGLE_HEALTH_MCP_OFFLINE`) serves the cache with no credentials and makes no network call, so one host can sync a shared database and the rest only read.
- `doctor` diagnoses a setup offline and read-only, without spending quota or touching a token another host owns. It reports which paths resolved where, whether the client file is the Desktop-app JSON the console downloads, and whether the stored refresh token records a short expiry - Google grants a 7-day one while an OAuth app's publishing status is Testing, which otherwise stops syncing about a week after setup with nothing to point at.
- `doctor` also reports a single data type that filled most days and now fills none while the others carry on. That is the shape a renamed upstream field takes: every page parses to nothing, the request still succeeds, and the table stops filling with the sync log recording `ok`. Graded a warning, since a series can also stop because the device stopped being worn.
- `sync --since/--until` re-fetches an exact window, for backfilling history older than the cache or repairing a gap in the middle of it.
- `import --data-dir` bulk-loads exported JSON files into the cache.
