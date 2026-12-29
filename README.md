# Tuya Hybrid

Experimental community integration for Home Assistant by Clockwork Studios. Tuya Hybrid brings the familiar native Tuya device entities together with verified local Tuya transport, and optional cloud fallback.

## Status

Under development. This is **not** a replacement for a working installation yet. Local control is supported only where the device's authenticated local datapoints can be mapped to native commands. Unsupported conversions are never guessed; ambiguous writes are not automatically repeated.

## Installation (when a beta release is available)

Open Settings → Marketplace → Add from link, and add `Clockwork-Studios/hass-tuya-hybrid` as an integration. Restart Home Assistant, then add Tuya Hybrid in Settings → Devices & services. The integration has its own domain and will not overwrite native Tuya or LocalTuya. When cloud-only devices are excluded, devices appear after successful authenticated local discovery; previously verified devices retain their identity if temporarily offline.

Select an existing native account (recommended for side-by-side testing) or sign in with Smart Life/Tuya Smart using its QR code. In the integration's options, configure whether to include cloud-only devices, permit fallback, permit cloud camera video, and manually specify private LAN endpoints when discovery is unavailable. A reviewed SC013HA camera profile can reuse an explicitly matching existing LocalTuya endpoint while retaining an existing ONVIF stream. Installing the integration does not enable ONVIF or change camera credentials.

Offline startup is optional (enabled by default). Only previously authenticated devices and their local keys are stored in Home Assistant’s private configuration storage, bound to the selected account. Cloud tokens, camera passwords, and last reported sensor values are not copied into this offline catalogue. Disabling the option removes the key catalogue. Existing local sessions continue during cloud outages; devices that need cloud remain unavailable until it returns.

The camera setup menu can match existing ONVIF profiles by verified local address, or use the native Home Assistant ONVIF setup. Existing native ONVIF credentials can be viewed/copied by an administrator. On explicitly supported camera firmware, Secure ONVIF can generate an independent random password and provision it after explicit confirmation; the camera must confirm the change and authenticate using the new credential. Physical password-rotation testing is still pending; save the new password before using the feature.

Avoid simultaneous independent local clients on devices that only accept one LAN connection. Keep the original integration installed until the migration has been tested against your devices and automations.

## Acknowledgments and licensing

Native entity descriptions and device semantics are adapted from [Home Assistant Core Tuya, 2026.12.3](https://github.com/home-assistant/core/tree/2026.12.3/homeassistant/components/tuya), Apache-2.0. The local protocol implementation is adapted from [xZetsubou/hass-localtuya](https://github.com/xZetsubou/hass-localtuya/tree/91f46771ea234ba1d39f7d1fd49f93fa8deadbe5), GPL-3.0. The combined distribution is GPL-3.0; the original licenses are retained alongside the integration.

Not affiliated with or endorsed by Tuya or the Home Assistant project.

### Internal ONVIF (0.1.6)
The camera setup menu can connect directly using ONVIF credentials. If an
existing native ONVIF profile matches the camera's exact LAN address, selecting
it imports the credentials only after authenticating directly and obtaining a
real image. The existing native entry is not changed. Hybrid resolves the
current H264 profile and supplies its own RTSP stream to Home Assistant,
including after a privacy-mode profile token change. The native ONVIF
integration is no longer required for this direct video path.
Credential retrieval is an explicit admin action and passwords are kept in a
separate private account-bound store, not the config options, diagnostics or
the Tuya offline catalogue. Uncertain control writes settle and read back
actual state without raising a transient error or repeating the action. Explicit
invalid/rejected commands still report errors. ONVIF password rotation remains
explicitly confirmed and is never retried on an ambiguous result.

### Shared account ownership (0.1.7)
Choose the existing native account at initial setup. Leave it active, or
explicitly request takeover once Hybrid has verified a local device. An
existing Hybrid entry can transfer the same login using **Account ownership /
native Tuya** in its options. Transfer stops native first, then uses its
current grant in Hybrid without a new QR scan; it verifies the independent
cloud session and previously verified LAN devices, restoring the native entry
on failure. Existing entity IDs, options, local cache and internal ONVIF
credentials remain associated with the exact same account.

Hybrid's standalone setup and same-account reauthentication still use the
native Tuya QR protocol. Token refreshes update Hybrid's credential data and
the disabled native entry for hand-back. Use the ownership menu to return
ownership before enabling native again; this stops Hybrid's SDK before
starting native and changes Hybrid back to borrowing. Do not enable two
independent SDK sessions with the same grant. Existing native entities become
unavailable when native is disabled: migrate automations and confirm any
unmatched controls before transfer. The old native entry is retained, not
deleted.

Authenticated datapoints first reported after the initial local handshake
now extend the live mapping; invalid raw types invalidate only affected local
observations. No speculative writes or reconnect are needed to learn them.

### Explicit offline LAN reservation (0.1.9)
During migration an already configured local-capable device may be switched
off, preventing initial LAN verification. In that device's local endpoint
options, explicitly reserve it only if you know it belongs to this home. The
reservation forces local-only control and exposes an unavailable entity until
the correct device authenticates on the LAN; it does not enable cloud-only
devices or manufacture state. Other account devices remain excluded. No
unverified device keys are added to the offline catalogue. Reserved identities
are kept in the registry across account-unavailable restarts, and normal
authenticated discovery updates the existing entity when the device returns.

### Retain locally discovered device identities (0.1.10)
A verified device remains registered when it stops responding, including when
it temporarily disappears from the account catalogue. LAN discovery keeps
running and restores the same identity when it returns. Delete an unavailable
physical device explicitly in Home Assistant to forget it locally; this
removes its cached target, local key and separately held camera credential
(if any) without deleting it from the Tuya account. An account-bound ignore
list prevents accidental re-addition. Selecting that device and saving its
local endpoint options explicitly permits discovery again. Connected devices
are not deleted by this operation, and no offsite/cloud-only devices are
automatically imported.
