# Garmin Trainer for Hermes

[![CI](https://github.com/jacobwiseberg/garmin-trainer/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/jacobwiseberg/garmin-trainer/actions/workflows/ci.yml)
[![Release](https://img.shields.io/github/v/release/jacobwiseberg/garmin-trainer)](https://github.com/jacobwiseberg/garmin-trainer/releases/latest)
[![Hermes](https://img.shields.io/badge/Hermes-%E2%89%A50.22.2-blue)](https://github.com/NousResearch/hermes-agent)
[![Python](https://img.shields.io/badge/python-3.11%2B-blue)](pyproject.toml)
[![License: MIT](https://img.shields.io/badge/license-MIT-green)](LICENSE)

Your Garmin data in [Hermes Agent](https://github.com/NousResearch/hermes-agent): sleep, HRV, Body Battery,
stress, steps, heart rate, activities, heart-rate zones, fitness age and weight, read through Garmin's official
[Personal API](https://developer.garmin.com/gc-developer-program/personal/personal-api/). No password, no
scraping, no third-party relay: Hermes talks to Garmin directly with a key you create in Garmin Connect.

On top of the raw numbers it computes your own baselines, so Hermes can say "overnight HRV 18% below your
baseline, resting heart rate up 6 bpm" or "zone 4-5 time 2.1x your 4-week average" instead of guessing from one
night.

And it coaches: pick a coach preset (*The Physiologist*, *The Drill Sergeant*, *Minimum Effective Dose* or
*Injury-Averse*), let it plan your weeks from your own recent training, and check in each morning. The coach
compares last night's HRV, resting heart rate, sleep and Body Battery with your baseline using the preset's
rules, then keeps, scales, swaps or skips today's session, logs why, and exports the plan to your calendar. History
and plans stay in a local database in your Hermes profile. See [Coaching](#coaching).

> **Unofficial.** This is a community project. It is not affiliated with, endorsed by or supported by Garmin
> or Nous Research. Garmin and Garmin Connect are trademarks of Garmin Ltd. or its subsidiaries.

> **Forked from [adrianlaborda/hermes-garmin](https://github.com/adrianlaborda/hermes-garmin).**
> `garmin-trainer` builds on adrianlaborda's MIT-licensed *Garmin Connect for Hermes* plugin (catalog name
> `garmin-connect`): the Garmin client, summaries, baselines and trends, tools and Desktop panel are his work,
> and his copyright notice is kept in [LICENSE](LICENSE). This fork adds a training/coaching layer on top
> (see [Roadmap](#roadmap)).

> [!WARNING]
> **Do not install `hermes-garmin` (`garmin-connect`) and `garmin-trainer` at the same time.** Both register
> the same `garmin_*` tools and `/garmin` command, so whichever loads last silently replaces the other.
> Disable or remove one before enabling the other.

**Requirements:** Hermes Agent 0.22.2 or later, Python 3.11 or later, a Garmin Connect account with a device
that records the metrics you want. MIT licensed ([LICENSE](LICENSE)). Changes are listed in
[CHANGELOG.md](CHANGELOG.md).

![The Garmin Trainer panel in Hermes Desktop, light theme](docs/screenshots/pane-light.png)

*The Desktop panel. All screenshots in this README are rendered from synthetic test data, not a real account.*

## Quick start

1. **Create a Personal API key.** In Garmin Connect on the web, open
   [Settings > Personal API Key](https://connect.garmin.com/app/settings/personalApiToken), select **Create
   Key**, accept the terms and pick an expiry (30, 90, 180 or 365 days). Copy the key: Garmin shows it once.
2. **Install the plugin and add the key.** No terminal needed in Hermes Desktop; the terminal route follows.

### In Hermes Desktop

1. Open **Capabilities** in the sidebar, then the **Plugins** tab.
2. Install the package:
   - from the catalog: under **Plugin catalog** select **Browse**, find *Garmin Trainer* (once it is listed)
     and select **+ Add to this Agent**, then **Install** in the dialog; or
   - from GitHub: select **Install from Git**, paste `https://github.com/jacobwiseberg/garmin-trainer` in
     **Repository**, then **Install**.

   Leave **Enable agent plugin after install** checked: Desktop turns on both halves of the package (its
   **Agent** and **Desktop** switches in the **Garmin Trainer** row) and the **Garmin Trainer** panel opens on the right. A
   toast saying the plugin needs `GARMIN_PERSONAL_API_KEY` is expected: that is the next step.
3. The panel opens the **Set up your coach** walkthrough:
   1. **Connect your key.** Paste it in the key field and select **Save**, then **Test connection**. The
      field is write-only: the key goes straight to Hermes' credential store for this profile and is never
      shown again. (**Other ways to add the key** opens Settings > Plugins > garmin-trainer instead.)
   2. **Choose your coach** from the four preset cards.
   3. **Set your goal and week:** primary goal, training days per week, and whether your week starts on
      Sunday, Monday or Saturday.
   4. **Sync & build my first week:** reads 90 days of history (read-only), computes your baselines and plans
      the first week; the coaching hub takes over from there.

   No restart is needed: the panel and the plugin read the key on every request. The Garmin tools join the
   agent within about 30 seconds; start a new chat if one that was already open does not see them.

When the key expires, the panel says so, and the walkthrough's key step reopens for the new one.

### From a terminal

```sh
hermes plugins install jacobwiseberg/garmin-trainer
hermes plugins enable garmin-trainer
```

The installer asks for `GARMIN_PERSONAL_API_KEY` with a masked prompt and saves it to your profile's `.env`.
To set or replace it later: `hermes plugins config garmin-trainer` (a masked prompt, so the key never lands on a
command line or in your shell history). Then run `/garmin setup` in any chat to create your coach.

### Where the key lives

Hermes keeps the key in this profile's credential store: the profile's `.env` file (readable only by you, mode
`0600`), written through Hermes' own secret store API. That is the same place whichever way you enter it: the
walkthrough's key field, Settings > Plugins, `hermes plugins config`, or Hermes' masked "Skill setup" prompt in a
chat. If you resolve secrets from Bitwarden, 1Password or a command (`hermes secrets`), the plugin reads it from
there too. Hermes has no operating-system keychain for these keys (its keychain protects browser logins only), and
the plugin never writes the key anywhere else: not to its database, its logs, or the panel.

> [!WARNING]
> Never paste your API key into a chat message. Messages go to your model provider and stay in the transcript.
> `/garmin` and the coach tools refuse anything that looks like a key, but by then it is already in the chat:
> delete that key in Garmin Connect and create a new one.

### Check it

Replies are written for a phone screen: the verdict first (**Keep**, **Scale**, **Swap** or **Skip** and why),
then a few short bullets, and plans as one line per session rather than tables.

In any chat, `/garmin status` exchanges the key for an access token and shows when it expires. `/garmin today`
prints today's overview. `/garmin setup` walks you through creating your coach (key check, coach preset, goal and
training week, first sync); in a conversation, *"set up my Garmin coach"* does the same through
`coach_onboarding_status`.

Never paste the key into a chat message: messages go to your model provider. No chat or command path takes the
key: text that looks like one is refused and not repeated, and you are told to replace that key.

Then just ask:

> How did I sleep this week?
> Am I recovered enough for intervals today?
> Compare my last three long runs.
> Has my resting heart rate changed since I started marathon training?

## What Hermes gets

All tools are read-only against Garmin. Dates are your local calendar days and default to today.

| Tool | What it returns |
|---|---|
| `garmin_today` | One-call overview: last night's sleep and score, overnight HRV and status, Body Battery (now, at wake, high/low), stress, steps vs goal, resting heart rate, latest activity, and when the watch last synced |
| `garmin_sleep` | Per night: duration, stages, score, bedtime and wake time, heart rate, respiration, SpO2. `detail: true` explains one night: each score component (duration, deep/light/REM %, awakenings, restlessness, sleep stress) with Garmin's rating and optimal range, the respiration range, sleep need and naps when present |
| `garmin_hrv` | Overnight HRV (ms), Garmin's HRV status (which rates the 7-day average) and where last night falls against your balanced range. `detail: true` adds one night's curve: 30-minute averages, first vs second half, lowest and highest window |
| `garmin_body_battery` | Charged, drained, high, low and latest (and the events that moved it, when Garmin includes them) |
| `garmin_stress` | Average stress and time in high/medium/low/rest stress |
| `garmin_steps` | Steps, goal and distance, with totals for ranges |
| `garmin_heart_rate` | Resting/min/max, 7-day resting average, optional hourly means |
| `garmin_activities` | Search and list activities by date, type or text; strength workouts include sets, reps and exercises |
| `garmin_activity` | One activity in detail: pace, HR, cadence, power, running dynamics, training effect and load, stamina, splits, and minutes and % in each heart-rate zone with its bpm range |
| `garmin_activity_fit` | Downloads an activity's original file (ZIP with the `.fit`) and returns the local path |
| `garmin_body` | Weight and body composition, water intake |
| `garmin_trends` | Baselines and flags for HRV, resting HR, sleep, sleep score, stress, Body Battery, steps and intensity minutes |
| `garmin_training_load` | Time in heart-rate zones 1-5 over the last N days (7 by default) against your weekly average of the 4 weeks before, easy/moderate/hard shares, time per activity type, intensity minutes vs the weekly goal, and flags |
| `garmin_fitness_age` | Garmin's fitness age vs your age, previous and achievable fitness age, and its inputs (vigorous days and minutes per week, resting HR, BMI or body fat) against Garmin's targets, most effective first |
| `garmin_sync_history` | Copies your daily metrics and activities' training fields into a local database and refreshes 28-day baselines (see [Local history](#local-history)); `status_only` reports what is stored |
| `coach_set_preset` | Lists the coach presets or switches the active one (see [Coaching](#coaching)) |
| `coach_generate_plan` | Generates and saves 1-8 weeks of sessions from the active preset, sized from your synced training volume |
| `coach_check_in` | Judges today's readiness against your baseline with the preset's rules; keeps, scales, swaps or skips today's session and logs why |
| `coach_export_calendar` | Writes the plan to an `.ics` file for your calendar app |
| `coach_onboarding_status` | Guided first-run setup (key check, coach, goal and week, first sync). Available before a key is saved; never takes the key |

Responses are compact summaries made for a model to read: units in the field names (`_bpm`, `_km`, `_ms`),
durations as `h:mm`, local times, and no GPS coordinates, profile or social fields. Every data tool takes
`raw: true` when Hermes needs Garmin's full payload.

### Coaching

The coach turns the data into a plan and adapts it every morning. All decisions are deterministic plugin code
driven by the active **preset**; the model only explains them, in the preset's voice.

| Preset | Character | Reacts to an HRV drop at | Progression |
|---|---|---|---|
| **The Physiologist** (default) | Calm, data-first; polarized 80/5/15 | -10% (scale), -20% (swap) | +10%/week, deload every 4th week |
| **The Drill Sergeant** | Blunt and encouraging; consistency first | -18% (trim), -25% (swap) | +10%/week, deload every 4th week |
| **Minimum Effective Dose** | Economical; 2-4 short sessions | -15% (skip) | +5%/week, deload every 6th week |
| **Injury-Averse** | Patient, physio-minded | -8% (scale), -15% (recovery) | +5%/week, deload every 3rd week |

Every preset stops training when a large HRV drop comes with a raised resting heart rate, a common sign of
oncoming illness. A typical flow:

1. *"Sync my Garmin history"*: `garmin_sync_history` (90 days the first time).
2. *"Use the injury-averse coach"*: `coach_set_preset`.
3. *"Plan 4 weeks for a 10k, I can train Sunday, Tuesday, Thursday and Friday"*: `coach_generate_plan`.
4. Each morning, *"Check today's workout"*: `coach_check_in` syncs, compares last night's HRV, resting heart
   rate, sleep and Body Battery at wake with your baseline, and keeps, scales, swaps or skips the session.
   The decision and its reason are saved in an adaptation log.
5. *"Put the plan in my calendar"*: `coach_export_calendar` writes
   `<HERMES_HOME>/plugin-data/garmin-trainer/calendar/garmin-trainer.ics`. Each session keeps one `UID`, so
   importing it again updates events instead of duplicating them, and skipped sessions are cancelled.

**Presets are JSON files** (`presets/*.json`) with a persona, a philosophy (intensity split, sessions and hard
sessions per week, spacing, long session, progression, deloads, recovery) and readiness rules. To make your own,
put a file in `<HERMES_HOME>/plugin-data/garmin-trainer/presets/`; start from a built-in and change only what
you need:

```json
{"extends": "injury-averse", "id": "knee-rehab", "name": "Knee Rehab",
 "tagline": "Injury-Averse with no hard sessions.",
 "philosophy": {"hard_sessions_per_week_max": 0}}
```

Files are validated when loaded; an invalid one is skipped and `coach_set_preset` lists the reason.

Weeks start on Monday; set `week_starts_on` to `sunday` or `saturday` in the plugin settings for another work
week.

### Local history

`garmin_sync_history` copies your Garmin history into a SQLite database in your profile,
`<HERMES_HOME>/plugin-data/garmin-trainer/trainer.db`, so the coaching features can work from months of data
without asking Garmin again. The first sync backfills 90 days (up to 365 with `days`); later syncs fetch from
three days before the newest stored day, so they are small and can run as often as you like. Each sync then
recomputes 28-day baselines from the stored days with the same arithmetic as `garmin_trends`.

What is stored, per day: sleep duration and score, overnight HRV, its 7-day average and Garmin's HRV status,
resting heart rate, Body Battery (high, low, at wake for the day of the sync), average stress, steps and
intensity minutes. Per activity: id, start time, type, name, duration, distance, average and max heart rate,
training load and effect, and seconds in heart-rate zones 1-5. Never stored: GPS coordinates, your name or
profile, and any credential (the API key, the access token or anything derived from them). The database is
**not encrypted**: anyone who can read your Hermes home can read it. Delete the file to remove the history.

### Trends

`garmin_trends` fetches up to 120 days (28 by default) and, for each metric, compares the latest value with a
baseline made of the earlier days: mean, standard deviation, z-score and percent change. It also compares the
7-day with the 28-day average. A change is flagged only when it is both large (10% by default) and unusual for
you (|z| of at least 1), and each flag says whether the direction is favourable:

```json
{"metric": "hrv_ms", "kind": "latest_vs_baseline", "verdict": "unfavourable",
 "text": "overnight HRV 18% below baseline (41 ms on 2026-11-06 vs 50 ms, z=-2.4)"}
```

The arithmetic is deterministic and runs in the plugin, so the model interprets numbers instead of estimating
them. Today's running totals (steps, stress, intensity minutes) are compared up to yesterday, so a morning's
low step count never reads as a decline.

### Training intensity

`garmin_training_load` is a separate tool rather than part of `garmin_trends`: trends compares daily recovery
metrics with a per-day baseline, while intensity is a sum over activities in a period, read from another
endpoint (the activity list) with its own baseline. Keeping them apart keeps `garmin_trends` fast and lets the
model call each for its own question.

It sums Garmin's time in heart-rate zones for every activity started in the window and compares it with the
weekly average of the 28 days before (a 14-day window is scaled to a weekly rate). The zone bounds come from your
Garmin heart-rate zone settings (cached for 12 hours). Flags are deterministic:

- zone 4-5 time at least 1.5x or at most 0.5x your 4-week weekly average (that average must be at least
  10 min/week), or at least 20 min/week of zone 4-5 work over a baseline with almost none;
- all time in zones at least 1.3x or at most 0.7x the average (that average must be at least 60 min/week);
- with at least 30 minutes in zones: 90% or more in zones 1-2, 40% or more in zone 3, or 25% or more in zones 4-5;
- for 7-day windows, intensity minutes (moderate + 2 x vigorous, as Garmin counts them) against your weekly goal.

```json
{"kind": "z4_z5_vs_baseline", "direction": "up", "caution": true,
 "text": "Zone 4-5 time 2.1x your 4-week weekly average (32 min this week vs 15 min/week)"}
```

### Daily context (optional)

With `inject_daily_context` on, the first message of each session adds one line such as
`[Garmin status 2026-11-06 ...: slept 7:05 h (score 82); overnight HRV 48 ms, BALANCED; Body Battery 64, 78 at
wake; ...]`, so Hermes knows how you are doing without calling a tool. It runs at most once per session and
day, never waits more than 3 seconds, and is skipped silently on any error.

**Background thread.** To keep the turn from waiting on Garmin, the line is fetched on a short-lived daemon
thread named `garmin-context`, started only when the setting is on, a key is set, and the session has not had
its line yet today. The thread makes the same read-only calls as `garmin_today` (a token exchange when needed,
then the daily summary, sleep, HRV and latest activity, in parallel, with no retries). The turn waits for it at
most 3 seconds; if the thread is slower it keeps running in the background until its requests finish or hit
the 15-second HTTP timeout (about 30 seconds at worst, token exchange included), and its result warms the cache
for the next session. One fetch runs at a time, the line is reused for 30 minutes, and after a failure no
fetch is tried for 10 minutes. With the setting off, no thread is ever started.

The only other background work is the **time zone lookup**. While the `timezone` setting is `auto` (the
default) and a key is set, the first request that needs "today" reads your time zone from your Garmin profile
settings on a short-lived daemon thread named `garmin-zone` (one read-only call, no retries). The request waits
for it at most 2 seconds and otherwise falls back to Hermes' time zone, then the server's. The answer is
reused for 12 hours, and after a failure no lookup is tried for 10 minutes. Picking a zone in the setting
turns the lookup off. The plugin starts no other background process.

It is **off by default** because it sends a summary of your health data to your model provider in every new
session, including ones that have nothing to do with health. Turn it on in Desktop **Settings > Plugins >
garmin-trainer > Add today's Garmin status to chats**, or from a terminal:

```sh
hermes config set plugins.entries.garmin-trainer.settings.inject_daily_context true
```

### Morning readiness brief

The plugin adds the automation blueprint **Morning readiness brief** (`garmin-trainer:morning-readiness`). Schedule it
from `/blueprint`, the dashboard or Desktop's automations: pick a time (leave a few minutes after waking for the
watch to sync), the days, your training context and where to deliver it (Telegram, Discord, email, the chat you
set it up from...). Each run calls `garmin_today` and `garmin_trends` and sends a few lines: sleep, HRV and
resting heart rate against your baseline, Body Battery at wake, flags, and one suggestion for today's training.

### Skill

The bundled `garmin-trainer:garmin` skill tells the agent which tool answers which question, how to read HRV, Body
Battery, stress and sleep scores against your own baseline, to check trends before concluding anything, and
when to suggest seeing a doctor instead.

## Hermes Desktop panel

The package also ships a **Garmin Trainer** panel for [Hermes Desktop](https://github.com/NousResearch/hermes-agent):
one look at today's readiness next to your chat.

| Dark theme | Before a key is set |
|---|---|
| ![The Garmin Trainer panel, dark theme](docs/screenshots/pane-dark.png) | ![The panel's setup steps when no key is set](docs/screenshots/setup.png) |

![The full Garmin page in Hermes Desktop](docs/screenshots/page.png)

- **Readiness strip:** sleep score and duration, overnight HRV, Body Battery (now, high, low, at wake),
  average stress, resting heart rate and steps against your goal. Each card has a 28-day sparkline with your
  baseline as a dashed line. Sleep, HRV and resting heart rate get a coloured badge for today against that
  baseline (green better, red worse, grey within 5%). Stress, steps and Body Battery are running totals of a day
  that is not over, so they show today's value "so far" without a baseline badge (steps show the % of your goal);
  the Signals compare them on complete days, as `garmin_trends` does.
- **Overnight HRV** shows last night against your balanced range and, separately, Garmin's status, which rates
  the 7-day average: a *Balanced* week can contain a night below the range.
- **Sync time:** the header shows when the watch last synced. When that is more than 2 hours ago, the stress and
  steps cards say "as of HH:MM sync" and a note suggests syncing, so a low step count is not read as inactivity.
- **Signals:** the flags from `garmin_trends`, in plain words ("Overnight HRV 18% below your baseline").
- **Fitness age:** Garmin's fitness age and how far it is from your age, with the achievable fitness age and
  the change since the previous estimate. Hidden when Garmin has none for the account.
- **Last activity:** name and type ("Strength training"), when ("Yesterday, 13:05"), distance, time, pace or speed,
  average heart rate, training load.
- **On a phone** (Hermes Mobile or the Webapp in a mobile browser) the panel is a single column with 44px touch
  targets, and **Export calendar** downloads the `.ics` to the phone instead of pointing at a file on the
  Hermes computer.
- **Setup walkthrough:** on first use (no key, or setup unfinished) a *Set up your coach* card opens with four
  steps: how to create the Garmin key, with a write-only field that saves it to Hermes' credential store and a
  **Test connection** button (a read-only call); coach preset cards; goal, training days and the first day of your
  week; and **Sync & build my first week**. It can be skipped once a key is saved, and reopened with
  `/garmin setup reset`.
- **Coach:** the active preset in a dropdown (switching it changes the persona and rules for the next check-in),
  this week's plan next to the readiness cards (today highlighted; scaled, swapped and skipped sessions badged,
  with the reason on hover), **Check today's workout** (runs `coach_check_in`: syncs, shows the verdict, the
  numbers behind it and the adjusted session) and **Export calendar (.ics)** (writes the plan file and reveals it
  in your file manager, or copies its path). With no plan yet, **Ask Hermes to plan my week** starts that in chat.
- **Ask Hermes for my readiness brief** sends a prompt to the chat that is on screen (or a new one), so the agent
  answers with the tools. Also in the command palette as *Garmin Trainer: Ask Hermes for my readiness brief*.
- No key yet, or an expired one: the panel shows the setup steps instead, with an **Add your API key** button that
  opens the plugin's settings page. A key that expires within 7 days is flagged in the footer.

**To see it:** install the plugin from Desktop as in [Quick start](#in-hermes-desktop); Desktop turns on the
panel with the plugin. It is also a full page under **Garmin Trainer** in the sidebar and in the command palette
(*Garmin Trainer: Open readiness overview*). If the panel says the backend is not reachable, open **Capabilities >
Plugins** and switch on **Agent** in the **Garmin Trainer** row: the panel's data comes from the plugin's own backend
routes, which Hermes serves only for enabled plugins. Closing the panel's tab turns the plugin's Desktop half
off; switch **Desktop** back on in the same row. Installed from a terminal, the Desktop half starts off: select
**Rescan** there if Garmin is not listed yet, then switch **Desktop** on.

Developing from a checkout, link it instead of installing: `ln -s ~/src/garmin-trainer ~/.hermes/plugins/garmin-trainer`.
Desktop then reloads the panel on every save of `desktop/plugin.js`.

The panel is plain JavaScript (`desktop/plugin.js`, no build step) that imports only the Desktop plugin SDK and
React, uses the Desktop theme colours so it follows light, dark and custom themes, and reads data only through
`/api/plugins/garmin-trainer/` (`dashboard/plugin_api.py`). Those routes are read-only against Garmin (the `/coach`
routes write only the plugin's local database and calendar file), answer with a `state`
(`ok`, `not_configured`, `auth_error`, `rate_limited`, `error`) instead of HTTP errors, and never return the key
or the access token:

| Route | Returns |
|---|---|
| `GET /overview?days=28` | everything the panel shows: cards with sparklines, signals, last activity, key status. `fresh=true` skips the 5-minute cache (the refresh button) |
| `GET /today` | the same overview as `garmin_today` |
| `GET /trends?days=28` | baselines, flags and signals as in `garmin_trends`, plus the daily series (`series=false` to omit) |
| `GET /series?metric=hrv&days=28` | daily values of one metric: `hrv`, `rhr`, `sleep`, `sleep_score`, `stress`, `body_battery`, `steps`, `intensity` |
| `GET /status` | key configured, key expiry when the key carries one; `check=true` also tries a token exchange |
| `GET /coach` | presets and the active one, this week's plan with each session's latest adaptation, the last check-in. Local database only |
| `POST /coach/preset` | `{"preset_id": ...}`: switch the active preset |
| `POST /coach/check-in` | run today's check-in (`{"recheck": true}` re-judges); returns the verdict, its inputs and the adjusted sessions |
| `POST /coach/calendar` | `{"weeks": 4}`: write the `.ics` and return its path |
| `GET /onboarding` | the walkthrough: each step's state, presets, profile, and key status (configured, verified, expiry; never the key) |
| `POST /onboarding/key` | `{"key": ...}`: write-only, saved through Hermes' secret store; the response never contains it |
| `POST /onboarding/verify` | read-only probe of the saved key (token exchange plus one settings read) |
| `POST /onboarding/preset`, `/profile`, `/sync`, `/skip`, `/reset` | the other steps; `/sync` runs the first 90-day sync and plans the first week |

## Settings

In Desktop **Settings > Plugins > garmin-trainer**, or under `plugins.entries.garmin-trainer.settings` in
`config.yaml`:

| Setting | Default | |
|---|---|---|
| `api_key` | | The Garmin Personal API key. A masked field in Desktop, stored in the profile's `.env` as `GARMIN_PERSONAL_API_KEY`, never in `config.yaml` |
| `region` | `global` | `china` uses `personal.connectapi.garmin.cn` for Garmin China accounts |
| `timezone` | `auto` | Which day is "today". A dropdown: `auto` uses the time zone in your Garmin profile, then Hermes' `timezone`, then the server's; or pick an IANA zone such as `Europe/Madrid`. `/garmin status` shows the zone in use and where it came from |
| `week_starts_on` | `monday` | First day of planned weeks and calendar exports: `monday`, `sunday` or `saturday` |
| `inject_daily_context` | `false` | See [Daily context](#daily-context-optional) |

## Privacy, security and limits

**Where your data goes.** Garmin's servers send your data to your Hermes; when a tool runs, its result goes to
the model provider you use with Hermes, like anything else in the chat. No telemetry, no analytics, no update
check, no remote fonts or images.

**Network hosts.** The plugin's Python code contacts exactly one host, over HTTPS with `GET` requests (plus the
`POST` that exchanges the key for a token):

- `personal.connectapi.garmin.com`, or `personal.connectapi.garmin.cn` when `region` is `china`.

The Desktop panel makes no network requests of its own: it talks only to your Hermes backend
(`/api/plugins/garmin-trainer/`). Its **Open the key page** and **Create a new one** buttons open
`https://connect.garmin.com/app/settings/personalApiToken` in your browser; the plugin never fetches that page.

**Background work.** Only the optional daily context line runs off the turn, on a short-lived thread (see
[Daily context](#daily-context-optional)). Nothing runs on a schedule unless you schedule the Morning readiness
brief yourself.

**Read-only.** Garmin's Personal API data endpoints are all `GET`, and the plugin uses nothing else; the one
`POST` is the token exchange, which changes nothing in your account.

**The key.** It is read through Hermes' secret route (`get_secret`, per profile) on each request and never from
files. The plugin exchanges it for a 24-hour access token that stays in memory and is renewed 5 minutes before
it expires. Neither is logged or written to disk, and error messages are scrubbed of both. A rejected key gives
you the link to create a new one. Delete the key in Garmin Connect at any time to revoke all access.

**What is stored.** Responses are cached in memory for 5 minutes to avoid repeated calls. When you sync history
(`garmin_sync_history`), daily health metrics and activities' training fields are written, unencrypted, to
`<HERMES_HOME>/plugin-data/garmin-trainer/trainer.db` (see [Local history](#local-history)); no GPS, profile or
credential is ever written there. `coach_export_calendar` writes your plan to
`<HERMES_HOME>/plugin-data/garmin-trainer/calendar/garmin-trainer.ics`. Files downloaded with
`garmin_activity_fit` are saved in `<HERMES_HOME>/plugin-data/garmin-trainer/activity-files/` (50 MB limit per file);
delete them whenever you like.

**Limits.**

- No push: Garmin's Personal API has no webhooks, so data is fetched when asked, after your watch has synced.
- Data is as fresh as the last sync. `garmin_today` and the panel say when that was; today's steps, stress and
  Body Battery stop there.
- History depth and range sizes are not documented by Garmin. What one account saw in November 2026 (observed,
  not guaranteed):
  - **History:** sleep, daily summaries and activities answered for dates 5 years back, HRV 3 years back, and
    the activity list paged back to the account's first activity, several years earlier. How far yours goes depends on when
    you started wearing the watch.
  - **Range per request:** steps and stress 28 days, Body Battery and hydration 31, sleep 32 (35 rejected),
    HRV and daily summaries 366 (400 rejected), weight 1,100 or more. Longer ranges get HTTP 400. The plugin
    splits long ranges into windows of 28 (steps, stress), 31 (sleep, Body Battery, hydration), 120 (HRV, daily
    summaries) and 366 days (weight).
  - **Activities:** pages of 100 worked; the plugin pages 40 at a time because larger pages have been reported
    to fail. Garmin's type filter took parent types (`running`, `fitness_equipment`) and some specific
    ones (`indoor_cycling`) but rejected `strength_training` with HTTP 400; on a 400 the plugin filters the
    newest 400 activities itself.
  - **Body Battery** comes as about 6 points per day, so highest and lowest come from the daily summary; the
    per-event breakdown the spec describes was not returned.
  - **Heart-rate zones:** one `DEFAULT` set (lactate-threshold method, five floors plus the max heart rate; the
    resting heart rate field was empty). Time in zone is only on activity-list items (`hrTimeInZone_1..5`,
    seconds), not in the activity detail, so `garmin_activity` makes one extra list request for that day. The
    five zones covered 70 to 97% of a strength session's duration; the rest (below zone 1 or no reading) is
    reported as `outside_zones_min`. Bounds are your current settings; Garmin timed older activities with the
    zones in effect then.
  - **Fitness age** came back as a single object, not the array the spec documents, with four components
    (`vigorousDaysAvg`, `vigorousMinutesAvg`, `rhr`, `bmi`). Garmin's `potentialAge` for the vigorous
    components was above the current fitness age even though they were below target, so the plugin only shows
    a "fitness age at target" when it is lower than the current one.
  - **One night:** `/sleep-service/sleep/dailySleep` returned the same fields as the range endpoint, with no stage
    timeline (no `sleepLevels`, also with extra parameters), so stage segments, time to deep sleep and the
    length of each awakening are not available; sleep need, alignment, sleep heart rate and SpO2 were empty for
    that watch. `/hrv-service/hrv/{date}` sent about 90 readings, one every 5 minutes.
  - Responses took 0.15 to 0.5 s; the token exchange about 1 s; a 15 KB activity file 0.2 s.
- Garmin publishes no rate limit. The plugin retries 429 and 5xx responses with backoff.
- Weight comes in grams (5-digit values for an adult) and is converted to kilograms.
- The Personal API is for **personal use only** (Garmin FAQ): your own data, not a service for other people.
  Read the terms Garmin shows when you create the key. This plugin does not train or fine-tune any model on
  your data; it only passes summaries to the model you chose, when you ask.

**Not medical advice.** Garmin's metrics are estimates from a wrist sensor, and Hermes' reading of them is not
a diagnosis.

## Development

```sh
python -m venv .venv && . .venv/bin/activate
pip install -e '.[test]'
python -m pytest
hermes plugins validate .
```

`hermes plugins validate . --install-deps` (what the catalog CI runs) installs the plugin's dependencies into
the Hermes environment, so run it in a disposable Hermes install, not your daily one. CI
(`.github/workflows/ci.yml`) runs the tests on Python 3.11 and 3.13 and validates the plugin against the
latest stable Hermes release. See [CONTRIBUTING.md](CONTRIBUTING.md) and, for vulnerabilities,
[SECURITY.md](SECURITY.md).

The tests run without network or a Hermes checkout, against fixtures shaped from Garmin's OpenAPI DTOs. With
`HERMES_AGENT_SRC` pointing at a Hermes checkout (and Hermes' interpreter), they also check the automation
blueprint against Hermes' own validator.

Layout: `garmin_trainer/client.py` (token exchange, retries, cache, chunking), `endpoints.py` (Garmin paths and
range limits), `summaries.py` (raw DTO to compact dict), `trends.py` (baseline math), `training.py` (heart-rate zones,
intensity distribution and fitness age), `reports.py` (multi-call
overview and trends), and the Hermes surfaces in `tools.py`, `context.py` and `commands.py`. `panel.py` builds the
Desktop panel's payloads from the same reports; `dashboard/plugin_api.py` serves them and `desktop/plugin.js`
draws them. The coach lives in `storage.py` (SQLite schema and migrations), `sync.py` (history and
baselines), `presets.py` with `presets/*.json`, `readiness.py` (rules), `planner.py`, `ics.py` and `coach.py`
(the services the tools and the panel share). Install `fastapi` in the test environment to also run the routes
over HTTP; with Node installed, `tests/test_desktop_js.py` also renders the panel's coaching hub.

## Roadmap

Shipped in 0.2.0: local history and baselines, coach presets, plans, check-ins with an adaptation log, `.ics`
export and the Desktop coaching hub. Shipped in 0.3.0: the guided onboarding walkthrough (Desktop card,
`/garmin setup`, `coach_onboarding_status`) and key setup through Hermes' secret store. Shipped in 0.3.1:
mobile support for the panel, the wizard and chat replies. Next:

- mark sessions completed automatically by matching them to synced activities;
- feed the adaptation log back into planning (repeated swaps shrink the next week);
- a morning check-in automation blueprint next to the readiness brief;
- a prefix for the `garmin_*` tools, so this plugin can coexist with `garmin-connect`.

**Upstream first.** We plan to offer the coaching layer to [adrianlaborda/hermes-garmin](https://github.com/adrianlaborda/hermes-garmin)
as a pull request before anything else. If it is not taken upstream, `garmin-trainer` may ship on its own as a
clearly attributed fork (named `Derived from garmin-connect` in any catalog listing, per the Hermes catalog's
one-listing-per-lineage rule).

## License

[MIT](LICENSE). Original work copyright (c) 2026 adrianlaborda
([hermes-garmin](https://github.com/adrianlaborda/hermes-garmin)); his notice is preserved in [LICENSE](LICENSE).
Endpoint behaviour was learned from Garmin's
[connect-personal-api-python](https://github.com/garmin/connect-personal-api-python) (Apache-2.0); no code from it
is included.

---

*Not affiliated with, endorsed by, or sponsored by Garmin Ltd. Garmin and Garmin Connect are trademarks of Garmin Ltd.*
