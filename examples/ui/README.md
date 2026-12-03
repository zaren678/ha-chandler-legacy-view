# UI paste — one file per automation (no `automation:` wrapper)

Each file is a SINGLE dict ready for **Settings → Automations → Create Automation → ⋮ → Edit in YAML → paste → Save**.

1. First create helper: **Settings → Helpers → Toggle** → Name `Treatment Valve remediation lock` (→ `input_boolean.treatment_valve_remediation_lock`)
2. Paste each file as its own automation:
   - `01_enable_persistent.yaml` — 21:00 on, 60m before your 22:00 regen
   - `02_disable_persistent.yaml` — off 5m after Current cycle returns to `service`
   - `03_stuck_remediation.yaml` — valve_error 10s OR `decompress`/`air_release` 120s stall OR Valve moving 120s (10.4s/9.3s motors + 44.8s dropout) → Advance to next cycle step → plug `switch.unnamed_p316m_tapo_p316m_2` off 30s/on
   - `04_fake_idle_notify.yaml` — notify-only 10m `service`+flow>0.08
   - `05_bluetooth_watchdog.yaml` — `Recovery Required` turns on after the configured timeout + 3 failed Python refreshes → restart ESPHome proxy plug `switch.unnamed_p316m_tapo_p316m_4` → retry valve → only then restart filter plug `switch.unnamed_p316m_tapo_p316m_2`

The integration checks the valve clock on its configured interval (six hours by
default) and synchronizes it when drift exceeds five minutes, so no clock
automation is required. After installing/reloading the integration, verify the
generated `Recovery Required` entity ID and adjust automation 05 if Home
Assistant chose a different prefix.

## Updating from the fork's earlier release

The upstream-based release replaced the fork's cycle entities. Automations
01 and 05 need no changes. For 02–04, re-paste these files:

| Before | After |
| --- | --- |
| `sensor.…_backwash_state` = `Idle` / `Decompress (1)` / `Air Release (2)` | `sensor.…_current_cycle` = `service` / `decompress` / `air_release` |
| `sensor.…_backwash_remaining` stuck at `None` | `binary_sensor.…_valve_moving` on |
| `button.…_next_regeneration_step` | `button.…_advance_to_next_cycle_step` |

The new entity ids assume the device `Treatment Valve` in area
`Mechanical Room`; confirm them on the device page. Upstream's Advance
button is only available while the valve reports an active, stationary
step and re-checks the valve before sending, so 03 continues to the plug
fallback if the press is refused. The old fork entities show as "no longer
provided" in Home Assistant and can be deleted once nothing uses them.

Why separate? HA UI single-automation YAML expects `alias:` at top level, not `automation:` nor `- alias:` list — pasting the combined list gives `extra keys not allowed @ data['automation']`. These files avoid that.

Combined list for `automations.yaml` file is still in `../automation_treatment_valve_real_entities.yaml` (starts with `- alias:`).
