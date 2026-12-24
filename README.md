# Controme Insights

Home Assistant custom integration that **complements the official Controme integration** with
valve positions, return-flow temperatures, offsets per source, next schedule change, Smart Timing,
FPS blocks, system sensors and transmission monitoring.

> Status: early development – not ready for use yet. Specification: `docs/ENTWURF.md` (German).

Not affiliated with Controme GmbH. License: GPL-3.0.

## Entities

For every room selected in the options:

| Entity | Type | Content |
|---|---|---|
| Valve output N | sensor, % | position of one output; relay outputs show 0 or 100 % |
| Valve opening | sensor, % | mean of the room's outputs; on relay floors "Share of open outputs" |
| Heating | binary sensor | on while any output is open |
| Return flow … | sensor, °C | one per return-flow sensor; attributes: sensor ID, connection, last transmission |

The entities belong to the room device of the official Controme integration. Without it, Controme
Insights creates its own room devices; if the official integration is installed, removed, disabled or
enabled later, the entities move and keep their entity IDs. If several of its devices match a room
(several Mini-Servers), Controme Insights uses its own room device and logs a warning.

Known limits:

- With the gateway type "Detect automatically", valve values are unknown until a value above 1 was
  reported. The detection is not stored yet and starts again after every restart or reload. Set the
  type in the options to avoid this.
- "Heating" is only proven for heating mode. What Controme reports while cooling is unknown.
- Controme does not mark return-flow sensors: every sensor of a room that is neither its room sensor
  nor a 1-Wire humidity sensor counts as one.
- Output numbers are only known to be unique with one gateway per floor.
- The official devices carry only the room ID. With several Mini-Servers, entities can end up on the
  room device of the wrong one, also when one of two official entries is disabled.
- Relay values are only tested with synthetic data.
- A room moved to another floor in Controme gets new entities; the old ones stay unavailable.
- A replaced return-flow sensor has a new ID and becomes a new entity; the old one stays
  unavailable and can be deleted in Home Assistant.
- Entities are removed only if their room is deselected in the options. A room deleted in Controme
  stays selected; its entities are unavailable and can be deleted in Home Assistant.
- Two Mini-Servers with the same house, floor and room IDs would produce the same unique IDs; Home
  Assistant rejects the second entity.

## Requirements

- A Controme Smart-Heat system with the local JSON API enabled.
- Username and password of a Controme user. Read endpoints do not check them (live test
  2026-11-20), so setup, reauthentication and reconfiguration verify them with a POST to
  `set/json/v1/<house>/roomoffset/99999/` (a room that does not exist) with offset 0: the
  Mini-Server checks the credentials before the room and answers 404 (valid) or 403 (wrong)
  (live test 2026-11-20 on a NOVA 27, room 99999, house 1). No effect was observed, but it is
  still a write call; it runs only in these flows, never while polling and never in the
  background. Setup and reconfiguration send it only after the address answered `temps/` with
  a Controme house with rooms (reconfiguration: one of the selected rooms). Any other answer stops with the error `cannot_verify` and nothing
  is saved.
- `room_details/` (undocumented) is optional: without it only the room details entities are
  unavailable.

## Security

- The Controme Mini-Server speaks **plain HTTP only** (no TLS). Username and password travel
  unencrypted in your local network as form fields of every write call and of the credential
  check. Read calls send no credentials (HTTP Basic Auth only as a fallback if `room_details/`
  answers 401/403). Use the integration only in a trusted local network.
- Reads do not check the credentials, so a changed Controme password is not noticed while
  polling. Planned: a write call answered with HTTP 403 starts reauthentication (this version
  has no write functions yet). Until then, and without write functions, enter the new password
  via **Reconfigure**.
- Home Assistant stores the credentials in `.storage/core.config_entries`, like those of every
  other integration. The integration keeps them out of logs, error messages and the diagnostics
  download.
- The diagnostics download replaces room names by `Raum <ID>`, removes the house name and replaces
  sensor IDs, MACs and IP addresses by placeholders. Floor, scene, gateway and FPS names, sensor
  descriptions and FPS texts stay readable apart from room and house names in them. Some names are
  not recognized: former names (e.g. in an FPS name), short forms (`gaeste_rl` for "Gästezimmer"),
  compounds ("Badheizung" for "Bad"), names of digits and separators only ("10/30"), encoded or
  cut names in error texts, and names in parts of the raw answers that were always empty so far.
  Have a quick look through the file before you share it.
- The download also contains the raw answers of `info/`, `temps/`, `outs/`, `room_details/`,
  `upcomingoffsets/` and `fps/`, redacted in the same way. They are requested (read-only) at that
  moment, so the download can take about a minute if the Mini-Server does not answer. `vtr/` and
  `wetter_pro/` are not included, because their structure with data is unknown.
- Recommended: create a dedicated Controme user for Home Assistant with the minimum rights it
  needs, instead of using your administrator account.
