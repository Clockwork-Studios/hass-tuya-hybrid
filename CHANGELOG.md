# Changelog

## 0.1.0 (development)

- Native Home Assistant Tuya entity and device semantics with an independent integration domain.
- Optional existing native account link without copying tokens.
- Verified local scalar/enum/HSV datapoint routing, readback, and conservative cloud fallback.
- Optional local ONVIF camera binding (existing camera entity), automatic passive LAN discovery and per-device private endpoint configuration.
- Redacted connection diagnostics. Initial tests use real Home Assistant Core 2026.12.3 with synthetic devices and no network.
- A development deployment verified one local light command and a local ONVIF-backed image. Additional live device discovery and controls are still being validated.
