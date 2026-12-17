# Security policy

## Supported versions

Only the latest release gets security fixes.

## Reporting a vulnerability

Please **do not open a public issue**. Report it privately through
[GitHub's private vulnerability reporting](https://github.com/jacobwiseberg/garmin-trainer/security/advisories/new).

Include what an attacker can do, the steps to reproduce and the plugin and Hermes Agent versions. You will get an
answer within a week. Once a fix is released, the advisory is published and you are credited unless you prefer
otherwise.

Never include a real Garmin Personal API key, access token or health data in a report. Synthetic values are enough.

## What the plugin handles

- **The Garmin Personal API key.** Read through Hermes' secret route (`get_secret`, per profile) on each request,
  stored by Hermes in the profile's `.env` (mode `0600`). The plugin never logs or returns it and never reads it
  from files. Its only write is the Desktop walkthrough's key field: `POST /api/plugins/garmin-trainer/onboarding/key`
  hands the value to Hermes' public secret port (`hermes_secret_port`, the profile's `local` store), the same place
  Settings > Plugins and `hermes plugins config` write. That route is write-only (no route returns the key), sits
  behind Hermes' dashboard authentication like every `/api/` route, refuses a request the plugin host marks as
  not admitted, never echoes the body (no validation error reflects it), and replaces any store error with a fixed
  message. The panel clears the field before sending and keeps the key in no storage. There is no fallback file.
  The local database keeps only when the key was verified and when it expires. Hermes has no operating-system
  keychain backend for these keys (its vault keychain protects browser logins only), so the `.env` file, readable
  only by your user, is where the key rests unless you resolve it from Bitwarden, 1Password or a command through
  `hermes secrets`; the plugin then reads it from there, read-only.
- **Chat and slash commands never take the key.** `/garmin` and the `coach_onboarding_status` tool refuse text that
  looks like a key or token (and any argument named like one) without using, saving or repeating it, and tell
  the user to replace that key. The skill tells the model never to ask for the key in chat; when the key is
  missing, Hermes' own masked "Skill setup" prompt collects it outside the transcript.
- **The access token.** Exchanged from the key, kept in memory only, renewed before it expires. Never logged,
  written to disk or returned by the panel routes. Error messages are scrubbed of the key and the token.
- **Your health and activity data.** Fetched read-only from `personal.connectapi.garmin.com` (or `.cn`), cached in
  memory for 5 minutes, and passed to the model provider you chose only when a tool runs or, if you turn it on,
  in the one-line daily context. No telemetry, no other host.
- **Local history.** `garmin_sync_history` writes daily health metrics (sleep, HRV, resting heart rate, Body
  Battery, stress, steps, intensity minutes) and activities' training fields to an **unencrypted** SQLite file,
  `<HERMES_HOME>/plugin-data/garmin-trainer/trainer.db`, readable by anyone who can read the Hermes home. It never
  holds GPS coordinates, profile fields, the API key, the access token or a key fingerprint, and free text is
  scrubbed of credentials before it is written. Delete the file to remove the history.
- **Plans and the adaptation log.** Goals, constraints, generated plans and the reason for every adjusted session
  live in the same local database. `coach_export_calendar` writes the plan to
  `<HERMES_HOME>/plugin-data/garmin-trainer/calendar/garmin-trainer.ics` (session titles, times, zones and the
  reason a session changed; no credentials). Nothing is sent to a calendar service: you import the file.
- **Activity files.** `garmin_activity_fit` saves original activity files under
  `<HERMES_HOME>/plugin-data/garmin-trainer/activity-files/`, with a 50 MB limit per file.
- **The Desktop panel's backend routes** (`/api/plugins/garmin-trainer/`). Read-only, served by Hermes for enabled
  plugins, and they never return the key or the token.

## Out of scope

- Garmin's own services, accounts and key management. Report those to Garmin.
- Hermes Agent itself. Report those to [NousResearch/hermes-agent](https://github.com/NousResearch/hermes-agent).
- What the model provider you chose does with data you send it.
