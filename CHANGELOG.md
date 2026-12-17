# Changelog

All notable changes to the `garmin-trainer` plugin are documented here. The format is based on
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and the project follows
[Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

## [0.3.1] - 2026-12-17

Mobile support: the Desktop panel, the onboarding wizard and chat replies on phones (Hermes Mobile, the Webapp
in a phone browser).

### Changed

- The Desktop panel is first-class on phones (Hermes Mobile, the Webapp in a phone browser; 360-430px):
  - Below 480px of panel width everything is one column. Actions, the preset dropdown and form buttons go full
    width, the wizard's step bodies lose their indent and step summaries wrap onto their own line, and the stats
    grid drops to two columns. Below 300px the metric cards stack too.
  - The panel never scrolls sideways (`overflow-x: hidden`, no fixed widths over 300px). A long host path
    scrolls inside its own box.
  - On touch devices (Hermes' own `(hover: none), (pointer: coarse)` query) every control is at least 44px tall
    and fields use 16px text, so iOS does not zoom on focus. Mouse-driven narrow Desktop panes keep compact
    controls.
  - The write-only key field adds `inputMode="text"`, `autoCapitalize`/`autoCorrect="off"` and
    `enterKeyHint="done"`, on top of `type="password"`, `autoComplete="off"` and `spellCheck={false}`.
- Chat replies are built for phones:
  - `coach_check_in` results start with a `summary`: the verdict first (`Swap: <reason>`), today's session
    before → after, and the numbers in one line.
  - `coach_generate_plan` results start with one headline per week and one line per session
    (`Sun 8 Nov · Easy run · 40 min · Z1–2`).
  - `coach_onboarding_status` starts with a four-line checklist.
  - The skill has a new "Formatting replies" section: verdict first, 3-5 short bullets, no tables (the old
    instruction to show plans as a "compact table" is gone), about 8 lines, day names instead of ISO dates.
  - `/garmin`, `/garmin setup` and their help are plain text in short lines: `✓`/`○` checklists, one command
    per line with its description underneath (no space-aligned columns), each coach's name, tagline and
    command on separate lines, weekday-named plan days. `/garmin status` no longer prints the 59-character
    config path that could not wrap.
- **Export calendar** works where the host's file path means nothing. `/coach/calendar` also returns the
  `.ics` text (up to 512 kB), and when Desktop cannot reveal the file the panel saves it on the device through
  a local Blob link, so opening it offers "Add to Calendar". After that it falls back to copying the path,
  then to showing it. The outcome appears inline under the buttons as well as in a toast.

## [0.3.0] - 2026-12-17

Guided onboarding walkthrough and secure key setup.

### Added

- Onboarding state machine (`garmin_trainer/onboarding.py`): four steps (`api_key`, `preset`, `profile`,
  `initial_sync`) derived from facts, so a step done through any surface counts, with the position mirrored in
  the local `kv` table (`onboarding_step`, `onboarding_complete`, `onboarding_skipped`). The key step needs a
  live read-only probe (token exchange plus one settings read); only `key_verified_at` and the key's own
  expiry are stored, never the key or anything derived from it. A new key (different expiry) asks for
  verification again; an expired one reopens the step without restarting a completed walkthrough. The profile
  step saves a primary goal, days per week, first day of the week, available days and free-text constraints,
  validated before any write.
- `garmin_trainer/keystore.py`: saves the key through Hermes' public secret port
  (`hermes_secret_port`, the profile's `local` store), the same place `hermes plugins config` and Desktop's
  plugin settings write. Errors are replaced with fixed messages that never contain the value; there is no
  fallback file.
- `Store.clear_value`.
- `/garmin setup`: the onboarding checklist with the next step, and subcommands for each step (`verify`,
  `preset`, `goal`, `days`, `week`, `available`, `notes`, `sync`, `skip`, `reset`). `/garmin status` and the
  coach tools suggest it once while setup is unfinished.
- `coach_onboarding_status` tool, registered without the key check so a brand-new user's model can run setup:
  reports the steps and does them (preset, profile, read-only key check, first sync and first week). It has no
  key parameter and refuses any key-shaped argument without using, storing or repeating it.
- Desktop onboarding walkthrough: a *Set up your coach* card opens while setup is unfinished (and whenever no key
  is configured) with the four steps: key instructions, a write-only key field and **Test connection**; preset
  cards; goal, days per week and first day of the week; **Sync & build my first week**. Skippable once a key exists.
  New routes `GET /onboarding` and `POST /onboarding/{key,verify,preset,profile,sync,skip,reset}`. The key route
  saves through Hermes' secret port, never returns or echoes the value (not even in validation errors), and
  refuses requests the plugin host did not admit. Node tests drive the wizard and prove the field is cleared
  before the single POST and that the panel uses no storage, console or direct network API.
- The garmin skill declares `GARMIN_PERSONAL_API_KEY` in `required_environment_variables`, so Hermes opens its
  masked setup prompt when the key is missing, and explains the first-run walkthrough.

### Changed

- Terminal instructions now use `hermes plugins config garmin-trainer` (a masked prompt) instead of
  `hermes config set GARMIN_PERSONAL_API_KEY <key>`, which put the key on the command line and in shell history.
  Covers the README, the skill, error messages and the panel's copyable command.
- The coach's first day of the week now comes from the onboarding profile when one is saved, then the
  `week_starts_on` plugin setting, then Monday.

## [0.2.0] - 2026-12-17

First release of `garmin-trainer`: the coaching layer on top of the data plugin.

### Added

- Local SQLite storage (`garmin_trainer/storage.py`) at `<HERMES_HOME>/plugin-data/garmin-trainer/trainer.db`,
  opened through Hermes' `plugin_db` on first use: daily metrics, activities (training fields only, no GPS
  or owner fields), baselines, goals and constraints, weekly plans and sessions, and an adaptation log, with
  numbered migrations. It never stores the API key, an access token or a key fingerprint, and free text is
  scrubbed of credentials before it is written.
- Coach presets (`presets/*.json`, loaded by `garmin_trainer/presets.py`): *The Physiologist* (default),
  *The Drill Sergeant*, *Minimum Effective Dose* and *Injury-Averse*. Each bundles a persona (tone, style,
  things to avoid, sample lines per decision), a training philosophy (intensity distribution, sessions and
  hard sessions per week, spacing, long-session cap, progression and deloads, recovery) and readiness rules:
  HRV vs baseline, resting HR vs baseline, Body Battery at wake, sleep hours and score and Garmin's HRV status,
  each mapped to keep, scale, swap or skip, with an action for missing data. Every preset is validated; user
  presets in `<HERMES_HOME>/plugin-data/garmin-trainer/presets/` can add new presets or replace a built-in,
  optionally starting from one with `"extends"`, and invalid files are skipped with a reason. The active
  preset is saved in the local database.
- `garmin_sync_history`: copies daily metrics (sleep, HRV and status, resting HR, Body Battery including at
  wake, stress, steps, intensity minutes) and activities' training fields into the local database and recomputes
  28-day baselines from it with the same arithmetic as `garmin_trends`. The first sync backfills 90 days (up to
  365); later syncs top up from three days before the newest stored day. `status_only` reports what is stored
  without contacting Garmin. README and SECURITY.md document that this history is stored unencrypted.
- Coach tools. `coach_set_preset` lists or switches presets. `coach_generate_plan` builds and saves 1-8 weeks of
  sessions from the active preset (sessions and hard sessions per week, spacing, long session, +N%/week
  progression and deloads, zones with bpm from the user's Garmin settings), sized from synced training volume,
  honouring available days, a session cap and a start time, which are remembered. `coach_check_in` syncs, judges
  last night's HRV and resting heart rate against the user's own 28-day baseline plus sleep, sleep score, Body
  Battery at wake and HRV status with the preset's rules (most severe match wins; multi-day rules need
  consecutive days), keeps, scales, swaps or skips today's session, and logs the reason; it is idempotent, and
  `recheck` re-judges from the original prescription. `coach_export_calendar` writes an RFC 5545 `.ics` with one
  stable `UID` per session, so re-imports update events and skipped sessions are cancelled. Every coach result
  carries the preset's voice for the model.
- Desktop coaching hub: a preset dropdown, this week's plan next to the readiness cards (today highlighted,
  adapted sessions badged with their reason), **Check today's workout** with the verdict, the numbers behind it
  and the adjusted session, and **Export calendar (.ics)**, which reveals the file or copies its path. New
  backend routes `GET /coach`, `POST /coach/preset`, `POST /coach/check-in` and `POST /coach/calendar` touch only
  the local database and the calendar file, and return no credential. The panel's JavaScript is now tested in
  Node against stub SDK and React modules, plus a scan proving it handles no key or token.
- `week_starts_on` setting (`monday`, `sunday` or `saturday`) for plans and calendar exports.
- The skill explains the coaching workflow and keeps its safety rules above any persona.

### Changed

- Forked from [adrianlaborda/hermes-garmin](https://github.com/adrianlaborda/hermes-garmin) and renamed to
  `garmin-trainer` (repository `jacobwiseberg/garmin-trainer`): plugin ID, Python package (`garmin_trainer`),
  settings path (`plugins.entries.garmin-trainer.settings`), panel routes (`/api/plugins/garmin-trainer/`),
  data folder (`plugin-data/garmin-trainer/`) and Desktop titles. Tool names (`garmin_*`) and `/garmin` are
  unchanged, so do not enable this plugin together with `garmin-connect`.
- README: attribution to the original project, roadmap, trademark notice.

## [0.1.0] - 2026-11-06

Released upstream as `garmin-connect` by adrianlaborda; entries below use the names of that release.

First release.

### Added

- Garmin Connect through Garmin's official Personal API, with a Personal API key read through Hermes' secret
  route. The key is exchanged for an access token that stays in memory and renews itself before it expires.
- The key can be entered without a terminal: Hermes Desktop shows a masked **Garmin Personal API key** field in
  **Settings > Plugins > garmin-connect** (manifest `config_schema` secret, stored in the profile's `.env` as
  `GARMIN_PERSONAL_API_KEY`). No restart is needed after saving it. The installer also prompts for it.
- Read-only tools: `garmin_today`, `garmin_sleep`, `garmin_hrv`, `garmin_body_battery`, `garmin_stress`,
  `garmin_steps`, `garmin_heart_rate`, `garmin_activities`, `garmin_activity`, `garmin_activity_fit`,
  `garmin_body`, `garmin_trends`, `garmin_training_load` and `garmin_fitness_age`. They are hidden until the
  key is set.
- `garmin_training_load`: minutes in heart-rate zones 1-5 over the last N days (7 by default) with each zone's
  bpm range, easy/moderate/hard shares, time per activity type and intensity minutes against the weekly goal,
  compared with the weekly average of the 4 weeks before, and deterministic flags ("Zone 4-5 time 2.1x your
  4-week weekly average", "92% of time in zones 1-2"). Heart-rate zones are cached for 12 hours.
- `garmin_activity` adds time in each heart-rate zone (minutes, % and bpm range) from the activity list, since
  the detail endpoint does not carry it.
- `garmin_fitness_age`: Garmin's fitness age against the user's age, previous and achievable fitness age, and
  each input (vigorous days and minutes per week, resting heart rate, BMI or body fat) against Garmin's target,
  ordered by priority. Accepts the single object the live API returns as well as the documented array.
- `garmin_sleep` and `garmin_hrv` take `detail: true` for one night. Sleep: each sleep-score component with its
  value, Garmin's rating and optimal range, the components rated below GOOD, the respiration range, and sleep
  need and naps when present (Garmin's Personal API has no stage timeline). HRV: 30-minute averages of the
  5-minute overnight readings, first vs second half of the night, and the lowest and highest window.
- `garmin_trends`: baselines, z-scores, 7-day vs 28-day changes and plain-language flags for HRV, resting heart
  rate, sleep, sleep score, stress, Body Battery, steps and intensity minutes. Today's running totals are compared
  up to yesterday.
- `garmin_today`, `/garmin today`, the daily context line and the panel say when the watch last synced
  (`synced_local`). When that is more than 2 hours ago, the tool adds a `freshness_note` telling the model that
  low steps or stress mean an old sync, not inactivity. The sync time is the newest of the daily summary's
  last sync and the end of the day's wellness data, so a daily summary Garmin is still processing right after a
  sync does not report the previous sync; the day's totals then carry `day_totals_note`.
- HRV summaries include `last_night_vs_range` (`below`, `within`, `above`), `status_basis` and a `reading`
  sentence, since Garmin's status rates the 7-day average, not last night.
- Activities carry a readable `type_label` ("Strength training"); strength workouts add `sets`, `reps` and
  `exercises`; runs add `avg_run_cadence_spm`. Sleep adds Garmin's `insight`.
- `garmin_activities` accepts `strength_training` and other types Garmin's filter rejects with HTTP 400: the
  plugin then filters the newest 400 activities itself.
- Optional daily context line in new sessions (`inject_daily_context`, off by default), fetched on a short-lived
  background thread with a 3-second budget.
- `/garmin status`, `/garmin today` and `/garmin help`.
- The `garmin-connect:garmin` skill and the **Morning readiness brief** automation blueprint.
- Hermes Desktop panel (**Garmin**): a readiness strip of sleep, overnight HRV, Body Battery, stress, resting
  heart rate and steps, each with a 28-day sparkline placed by date, a badge against your baseline for the
  overnight metrics and today's value so far for running totals; trend signals in plain words; the last activity;
  fitness age against your age; an **Ask Hermes for my readiness brief** button; setup steps with an **Add your API key** button when no key is
  set or it was rejected; and a warning when the key expires within 7 days. Also a full page and two command
  palette entries.
- Read-only backend routes for the panel under `/api/plugins/garmin-connect/`: `overview`, `today`, `trends`,
  `series` and `status`. They answer with a renderable state instead of HTTP errors and never return the key or
  the token.
- Retries with backoff on 429 and 5xx, long ranges split into the per-endpoint windows the API accepted (28 days
  for steps and stress, 31 for sleep, Body Battery and hydration, 120 for HRV and daily summaries, 366 for
  weight), a short in-memory cache, and error messages that say what to do and never contain the key or token.
- `timezone` setting for "today", a dropdown of IANA zones. The default, `auto`, uses the time zone in the
  user's Garmin profile (cached for 12 hours, never holding up a request), then Hermes' configured `timezone`,
  then the server's; an empty value from older configs also means `auto`. `/garmin status` shows the zone in use
  and its source.
- README screenshots of the panel rendered from synthetic data, `SECURITY.md`, `CONTRIBUTING.md`, and CI that
  runs the tests on Python 3.11 and 3.13 and validates the plugin against the latest stable Hermes release.

[0.1.0]: https://github.com/adrianlaborda/hermes-garmin/releases/tag/v0.1.0
[Unreleased]: https://github.com/jacobwiseberg/garmin-trainer/compare/v0.3.1...HEAD
[0.3.1]: https://github.com/jacobwiseberg/garmin-trainer/compare/v0.3.0...v0.3.1
[0.3.0]: https://github.com/jacobwiseberg/garmin-trainer/compare/v0.2.0...v0.3.0
[0.2.0]: https://github.com/jacobwiseberg/garmin-trainer/releases/tag/v0.2.0
