# Panasonic Doorphone — Home Assistant Integration

Unofficial Home Assistant integration for Panasonic Doorphone Connect compatible base units (tested on VL-MWD505).

> 日本語のドキュメントは [README_ja.md](README_ja.md) をご覧ください。

## Features

- Arm mode control: disarmed / armed home (在宅) / armed away (留守)
- Current arm mode, so changes made on the base unit or in the official app are reflected
- Open/close state of the registered window/door sensors
- Local polling (30 seconds). No cloud access is needed after setup.

## Entities

| Entity | Type | Description |
|---|---|---|
| `alarm_control_panel.panasonic_doorphone` | Alarm control panel | Arm mode. No code required. |
| `binary_sensor.<sensor name>` | Binary sensor (opening) | One per registered window/door sensor |
| `sensor.panasonic_doorphone_last_sensor_alert` | Sensor (timestamp, diagnostic) | Last time a window/door sensor triggered an alert |
| `sensor.panasonic_doorphone_last_sensor_link_lost` | Sensor (timestamp, diagnostic) | Last time a sensor lost its link to the base unit |

## Requirements

- Home Assistant 2024.11.0 or later
- A base unit on the same network as Home Assistant
- The device ID of a Wi-Fi handset that is already registered to the base unit

Registering a new handset from this integration is not supported yet. For now the device ID has to be entered manually.

> **The device ID is a secret.** The base unit accepts any request on the LAN that carries a registered device ID, with no other authentication. Anyone on your network who knows it can change the arm mode. Do not post it publicly, and keep the base unit off the internet.

## Installation

### HACS (custom repository)

1. HACS → Integrations → ⋮ → Custom repositories
2. Add `https://github.com/iot-develop-ja/panasonic-doorphone` as category **Integration**
3. Download **Panasonic Doorphone** and restart Home Assistant
4. Settings → Devices & services → Add integration → **Panasonic Doorphone**

## Example: arm away when nobody is home

With a presence helper such as `input_boolean.home_presence` (on = home, off = away):

```yaml
alias: Doorphone arm mode follows presence
mode: restart
triggers:
  - trigger: state
    entity_id: input_boolean.home_presence
    to: "off"
    id: away
  - trigger: state
    entity_id: input_boolean.home_presence
    to: "on"
    id: home
actions:
  - choose:
      - conditions:
          - condition: trigger
            id: away
        sequence:
          - action: alarm_control_panel.alarm_arm_away
            target:
              entity_id: alarm_control_panel.panasonic_doorphone
      - conditions:
          - condition: trigger
            id: home
        sequence:
          - action: alarm_control_panel.alarm_disarm
            target:
              entity_id: alarm_control_panel.panasonic_doorphone
```

Armed home (`alarm_control_panel.alarm_arm_home`) is available as well and can be used from your own automations or dashboards.

## Doorbell (optional)

When a cloud authentication value is set, the integration keeps a connection to Panasonic's cloud and exposes:

| Entity | Type | Description |
|---|---|---|
| `event.panasonic_doorphone_doorbell` | Event (doorbell) | Fires `ring` when the doorbell rings. Use it as an automation trigger. |
| `binary_sensor.panasonic_doorphone_ringing` | Binary sensor | On while the call is ringing |
| `binary_sensor.panasonic_doorphone_cloud_connection` | Binary sensor (diagnostic) | Whether the cloud connection is up |

```yaml
triggers:
  - trigger: event.received
    target:
      entity_id: event.panasonic_doorphone_doorbell
    options:
      event_type:
        - ring
```

- **Getting the value:** the integration cannot register a handset by itself yet, so the value has to be taken from a handset that is already registered (for example the official app on an Android phone). `tools/viana_export_signature.py` writes it to a private file from a copy of the app's data. A proper registration feature is in development.
- **The value is a secret.** Anyone who has it can use that handset registration. Do not post it publicly.
- **One registration, one client.** The same handset registration cannot be used by the official app and Home Assistant at the same time. Keep the app closed.
- Set it from the integration page: Configure (reconfigure) → "Cloud authentication value". Leave it empty to keep the doorbell off.

## Notes

- The base unit uses a self-signed certificate chain, so certificate verification is disabled for connections to the IP address you enter.
- If setting the arm mode fails, the request is retried up to 3 times.
- Arming takes effect after the exit delay configured on the base unit (60 seconds on the tested unit).
- Panasonic does not publish this protocol. It may change without notice.

## Disclaimer

This project is not affiliated with Panasonic. Use at your own risk. Do not rely on it as your only security measure.
