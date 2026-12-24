# Changelog

All notable changes to this project are documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and this project
adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Added

- First entities, per selected room: valve position per output, valve opening (mean; on relay
  floors share of open outputs), heating, and one temperature per return-flow sensor. The gateway
  types from the options are used. New outputs and sensors appear without a reload.
- Room entities use the room device of the official Controme integration, also if it is installed
  later, and an own room device otherwise (also while the official integration is disabled). The
  entities move while running and keep their IDs. The official device is not changed.
- Deselecting a room in the options removes its entities. Rooms, outputs or sensors that are
  missing in an answer are only unavailable.
- Reconfigure flow: change the address (e.g. after an IP address change) and credentials of an
  entry. The password is always entered again and checked against the device. As the API
  reports no serial number, at least one of the selected rooms must exist at the new address
  (without a selection: any room; otherwise `wrong_device`), checked before the credentials
  are sent. The house ID is no evidence: the tested one-house system returned house 1's data
  for house ID 99 (live test 2026-11-20). An address of another entry aborts with
  `already_configured`. The unique ID and the generated title follow the new address.
- Diagnostics download: entry (host, username, password and title redacted), options, system
  info, status per coordinator (last success, last error without host or credentials) and the
  data of all coordinators. Sensor IDs, MACs and IP addresses are replaced by
  `aiocontrome.redact()`, room names by `Raum <ID>` (whole words, also with transcribed umlauts;
  compounds, short forms, former names, names of digits and separators only, encoded or cut
  names in error texts, and names in parts of the raw answers that were always empty so far are not
  recognized). The house name is redacted by the same rules.
- Diagnostics: raw answers of `info/`, `temps/`, `outs/`, `room_details/`, `upcomingoffsets/` and
  `fps/`, requested only for the download and redacted like the rest, with the same sensor
  placeholders. A failed request is shown as an error, the others continue. `vtr/` and
  `wetter_pro/` are missing because their structure with data is unknown.
- Diagnostics: error counters per coordinator (`error_count`, `consecutive_errors`,
  `last_error_time`).
- Diagnostics can also be downloaded if the setup fails at `temps/` or `outs/`.
- README: Security section (plain HTTP, storage of credentials, dedicated Controme user).

### Changed

- Options: selected rooms that Controme currently does not report stay selected when saving.
- Requires `aiocontrome` 0.3.0.
- Setup, reauth and reconfigure verify the credentials with `verify_credentials()` and fail
  closed: rejected → `invalid_auth`, not reachable → `cannot_connect`, any unexpected answer →
  the new form error `cannot_verify`; nothing is saved. Read endpoints, `room_details/`
  included, do not check credentials (live test 2026-11-20), so previously wrong credentials
  could be stored. The check is a POST to `roomoffset/99999/` (a room that does not exist) with
  offset 0; it showed no effect live, but it is a write call and runs only in these flows,
  never while polling. Setup and reconfigure send it only after `temps/` at the address returned
  a Controme house with rooms (reconfigure: one of the selected rooms). Firmware without
  `room_details/` can be set up; only the room details entities are unavailable then.

### Security

- After a form error in the setup, the password is no longer sent back to the form as a
  suggested value.
- Tests prove that the password appears neither in the log nor in error messages, flow
  results or the diagnostics.
- Diagnostics also remove the HTML-escaped and URL-encoded password and the Basic Auth token
  from error texts.
