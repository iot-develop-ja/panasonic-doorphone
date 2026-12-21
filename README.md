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

## Notes

- The base unit uses a self-signed certificate chain, so certificate verification is disabled for connections to the IP address you enter.
- If setting the arm mode fails, the request is retried up to 3 times.
- Arming takes effect after the exit delay configured on the base unit (60 seconds on the tested unit).
- Panasonic does not publish this protocol. It may change without notice.

## Disclaimer

This project is not affiliated with Panasonic. Use at your own risk. Do not rely on it as your only security measure.
