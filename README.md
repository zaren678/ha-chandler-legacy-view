# Chandler Legacy View Home Assistant Integration

Chandler Legacy View is a Home Assistant custom integration for Bluetooth
water-system valves, including water softeners and filtration systems. It
discovers supported Evb019 and Evb034 valves, exposes their readings, and
provides monitoring and display controls. One integration entry tracks
multiple valves by Bluetooth address.

## Current capabilities

| Capability | Behavior |
| --- | --- |
| Discovery and presence | Recognizes Chandler Bluetooth names/manufacturer data, registers each valve separately, and tracks reachability through connectable scanners or an active session. |
| Dashboard readings | Exposes flow, daily usage/peak flow, hardness, remaining water, days until regeneration/backwash, battery, and valve time where applicable. Model/type/Clack restrictions and missing-data/freshness rules govern availability. |
| Regeneration and backwash status | Shows whether the cycle is active, the confirmed step, valve movement, and time left in the current step where reported. Applicable valves also show brine soak or aeration status. |
| Regeneration and backwash actions | Start now, advance an eligible running cycle, or request a cycle at the next scheduled time where supported. See [cycle controls](docs/polling.md#manual-cycle-controls). |
| Monitoring | Reads on demand every 15 minutes by default, supports manual refresh, and offers optional persistent monitoring with saved entry defaults and per-valve overrides. |
| Configuration controls | Provides **Persistent connection**, **Persistent poll interval**, **Authentication lockout** where applicable, and a confirmed **Display off** setting on supported valves. |
| Device metadata | Reports model, firmware, and available type/variant diagnostics without requiring YAML configuration. |
| Valve error | A **Valve error** problem sensor turns on for any nonzero advertised error, including bit patterns the app would show as No Error, with the decoded text and raw code as attributes. |
| Recovery watchdog | After the configurable **Recovery timeout** (35 minutes by default, never shorter than one polling period) without a validated reading, three refreshes are tried 30 seconds apart; **Recovery required** turns on only if all fail and clears on the next reading. **Last successful update** records each validated reading. Both stay available while the valve is unreachable. |
| EVB019 clock | **Sync time** sets the valve clock to Home Assistant's local time, and a periodic check (every 6 hours by default) does so automatically when drift exceeds five minutes. **Last clock sync** records the last write. **Regeneration time** shows the scheduled cycle time. |
| EVB019 settings and history | Optional, disabled-by-default diagnostics: eight regeneration step durations from Advanced Settings (read hourly) and lifetime/resettable gallons, regeneration counts, and 62-day graphs from Status and History (read every 6 hours). A valve is only read while one of these entities is enabled. Decoding follows the Water System app but has not yet been checked against a captured response. |

Evb034 support follows the reviewed Legacy View protocol and has automated
coverage across its conversion families and Clack variants. Physical C6.x
behavior and adapter/proxy recovery still need hardware evidence; see the
[protocol reference](docs/evb034-support.md). Retained Evb034 readings use a
[session-health assumption](docs/polling.md#evb034-session-health-policy), which
cannot detect every individual field producer stopping while other reading
updates continue.

## Availability and refreshing readings

Availability follows Home Assistant's connectable Bluetooth scanners, including
ESP32 proxies. A valve remains available if another proxy can still reach it.
After a valve or proxy goes offline, Home Assistant's advertisement expiry can
take up to five minutes to report the loss; see the
[Bluetooth availability documentation](https://developers.home-assistant.io/docs/core/bluetooth/api/#subscribing-to-unavailable-callbacks).
A live Bluetooth data session also keeps the valve available if it stops
advertising while connected. If that session ends after advertisements have
expired, its entities become unavailable. A new advertisement restores them
and allows polling to resume.

Bluetooth presence and reading freshness are separate. An available valve can
have expired or never-received readings. See [Polling and refreshing
readings](docs/polling.md) for interval settings, manual refresh, custom
automations, expiration, and recovery behavior.

Type-specific Dashboard sensors appear once Bluetooth identification confirms
support. Metered softeners and twins get **Water hardness** and **Soft water
remaining**. Other recognized programs get the backwash or regeneration
countdown. The **Battery** sensor requires a non-Clack controller. Existing
registry entries retain their IDs and settings. Unsupported readings from those
entries are unavailable.

The **Time of day** sensor is disabled by default when first registered to avoid
frequent clock updates in Activity and history. Enable it in the entity settings
if you want to display the valve's clock. Existing entities keep their current
enabled or disabled setting; disable an existing **Time of day** sensor manually
to stop its updates. The integration still reads the valve clock during normal
dashboard polling when this sensor is disabled.

## Display off control

The **Display off** configuration switch is available on supported C4.13+
valves and twins, including supported newer BLE/Clack variants. Turning the
switch **on blanks the valve's display**; turning it **off restores the
display**. C4.10–C4.12 non-twin valves do not get this control. The switch
reports confirmed valve data and becomes unavailable when that data expires
or authentication is locked out. Merely loading the integration never sends
a display-setting command.

Changes wait for active reads and connection cleanup, then use a fresh
authenticated connection. Unsent changes coalesce to the latest value;
already-sent changes require readback. A failed or unconfirmed command reports
an error and is not automatically repeated. See
[display-control reference](docs/display-control.md) for batching, cooldown,
persistent recovery, protocol details, and validation limits.

## Firmware and advertisement updates

Short status advertisements refresh presence without replacing trusted
firmware metadata. After reload, firmware can remain unknown until complete
identification arrives; an old incorrect value such as `C0.00` is cleared.
A successful connection alone does not count as a successful Dashboard update.

For Evb019, a complete validated DeviceList response can resolve the session's
firmware and authentication format, allowing clock/water-use polling to recover
after incomplete advertisements. Advertisement and device-registry firmware
still wait for a complete advertisement. Evb034 instead publishes validated
packet identity, including model and firmware, to the device registry even
after a partial advertisement.

On Home Assistant versions offering per-device advertisement callbacks
(2026.10 onward), complete raw reports from Home Assistant's preferred
connectable scanner can refresh valve status and the advertised clock even
when Home Assistant's merged manufacturer data appears unchanged. Discovery,
availability, and versions without this API retain the existing callback path;
the minimum Home Assistant version remains 2026.8.0. Duplicate raw reports are
ignored, and subscriptions and pending updates are removed on unload.
Short reports still preserve the last accepted status, and separate reports
are not joined together. Recovery on the C4.40 valves reported in issue #52
still needs live validation; simulated Bluetooth checks establish the callback
behavior, not the affected hardware's delivery pattern.

## History database and diagnostics

Home Assistant's recorder keeps entity history. To limit its growth, the
**Presence** sensor's fast-changing attributes (`rssi`, `connection_counter`,
`valve_time_hours`, and `valve_time_minutes`) and the History sensors' 62-entry
graph lists are shown on the live entity but not recorded. To keep an entire
entity out of history, exclude it in `configuration.yaml`; for example:

```yaml
recorder:
  exclude:
    entities:
      - binary_sensor.metered_softener_presence
```

For a bug report, open **Settings → Devices & Services → Chandler Legacy
View**, then choose **Download diagnostics** from the menu. The file describes
each valve's advertisement, connection, readings, and recovery state. Passcodes
are redacted, valve addresses are replaced with `valve_1`, `valve_2`, and so
on, and serial numbers are left out. Review the file before attaching it to a
public issue anyway.

## Installation

Requires Home Assistant 2026.8.0 or later for config-entry-scoped device registry
lookups and parent-device links by registry ID. Each valve must be within range
of a connectable Bluetooth adapter set up in Home Assistant, or of an ESPHome
Bluetooth proxy with active connections enabled.

1. Copy the `custom_components/chandler_legacy_view` directory into your Home
   Assistant `custom_components` folder.
2. Restart Home Assistant to load the new integration.
3. In Home Assistant, navigate to **Settings → Devices & Services**. When a
   connectable Bluetooth adapter or proxy has heard a Chandler valve, the
   integration appears under **Discovered**; select **Add** there. Otherwise,
   select **Add Integration** and search for "Chandler Legacy View".
4. Complete the configuration flow to enable Bluetooth-based discovery of
   Chandler valves. The integration uses the factory default valve passcode
   (`1234`) automatically; per-valve overrides can be configured later from the
   integration options. Only one instance of the integration is required.

Home Assistant combines the device and entity labels when generating an ID.
For example, a new **Battery** sensor on a device named **Backwashing Filter**
gets `sensor.backwashing_filter_battery` with default naming and no area prefix.
Existing entity IDs are retained, including IDs that repeat the device name.

## Removing a valve or the integration

Removal changes no valve settings; only Home Assistant's records and
connections are affected.

- **A replaced or retired valve:** restart Home Assistant, then delete the old
  valve's device from its device page. Home Assistant refuses to delete a valve
  the integration has heard since it started, because that valve's entities are
  still live.
- **The whole integration:** open **Settings → Devices & Services → Chandler
  Legacy View**, choose **Delete** from the entry's menu, then remove the
  `custom_components/chandler_legacy_view` directory and restart Home
  Assistant.

## Upgrading from the fork's 0.1.x releases

Version 0.2.0 rebuilds the fork on this upstream code, keeping the fork's
additions above under their original unique IDs, so their entity IDs and
history carry over. Back up Home Assistant before installing it.

- The fork's **Backwash/Regeneration State** and **Remaining** sensors and its
  **Next Regeneration Step** button are replaced by upstream's **Current
  cycle**, **Cycle time remaining**, **Valve moving**, and **Advance to next
  cycle step**. Their states differ (`service`, `decompress`, `air_release`, …),
  so update automations; see [examples/ui](examples/ui/README.md).
  **Regenerate now** keeps its entity ID.
- Saved per-valve persistent-connection choices are not migrated; set them
  again on each valve. The recovery timeout and clock interval options carry
  over.
- The device page no longer shows firmware for valves that send only short
  advertisements; the integration still uses the DeviceList firmware.
- Retired entities show as "no longer provided" and can be deleted once no
  automation uses them.

Example automations for stuck-regeneration remediation and Bluetooth proxy
recovery are in [examples](examples/README_TREATMENT_VALVE.md).

## Development

### Tests

Use Python 3.14 (validated with 3.14.2). Create and activate a virtual
environment, then choose a requirements file for the HA version to test:

| Home Assistant target | Test requirements |
| --- | --- |
| 2026.11.1 | `requirements-test.txt` |
| 2026.8.0, the declared minimum | `requirements-test-min.txt` |

Install the selected requirements and run the suite, for example:

```console
python -m pip install -r requirements-test.txt
python -m pytest
```

The tests exercise production integration code with real HA objects and
Bleak data objects. Bluetooth scanner and GATT I/O are simulated, external
I/O is blocked, and HA storage uses per-test temporary directories.

Recorded local validation covers both HA targets on Windows. CI is configured
to run both targets on Ubuntu and Windows; macOS is outside that matrix.
Simulated Bluetooth I/O does not establish physical disconnects, released
proxy capacity, or live hardware recovery.

* `custom_components/chandler_legacy_view/discovery.py` implements the Bluetooth
  discovery logic.
* `custom_components/chandler_legacy_view/connection.py` owns reads, setting
  commands, session recovery, and their cleanup.
* The `binary_sensor.py`, `sensor.py`, `number.py`, `switch.py`, and
  `button.py` platforms expose presence, readings, controls, and actions.
* Configuration flow strings are located in
  `custom_components/chandler_legacy_view/translations/en.json`.

Use [GitHub Issues](https://github.com/sharwell/ha-chandler-legacy-view/issues)
for future scope and work tracking. The documents under `docs/` explain current
use, protocol decisions, and the evidence still needed for hardware acceptance.

### Local Codex initialization prompt

> Read AGENTS.md and README.md to familiarize yourself with this repository.
