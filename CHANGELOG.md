# 0.1.11

- Fix the PF006HA feeder local manual-feed action (DP3) even when idle reads omit the command or return zero. Only the exact verified product/schema and authenticated local session qualify; no speculative readback or command replay. Track genuine feed-state transitions and expose redacted feeder transport diagnostics.

# Changelog

## 0.1.10 (development)

- Retain previously verified or explicitly reserved LAN device registry identities across outages, including if absent from the current account catalogue.
- Explicit HA deletion of an unavailable physical device forgets its stored target and suppresses re-discovery; saving device options explicitly restores discovery. Preserve active devices.

## 0.1.9 (development)

- Explicit per-device offline LAN reservation for known local-capable devices during migration. Local-only and unavailable until actual authenticated discovery; never includes cloud-only devices or invents state.
- Preserve reserved registry identities when offline, without persisting unverified device keys.

## 0.1.8 (development)

- Continue explicitly confirmed account handover as a managed background transaction even if the browser request disconnects; repeated confirmation joins that task and cannot reverse direction.
- Permit verified shared-login takeover when native was already disabled, retaining its original disabled state on rollback.

## 0.1.7 (development)

- Optional setup and options-based shared account takeover: stop native, reuse its current grant, verify independent cloud and previously verified LAN connections, roll back if unsuccessful.
- Same-account QR reauth and token refresh preserve entity IDs, local settings and internal ONVIF credentials; sync disabled native grant and support explicit safe hand-back.
- Learn newly reported, schema-valid authenticated datapoints while connected and invalidate mismatched local observation types.

## 0.1.6 (development)

- Hybrid owns its ONVIF media connection directly; existing camera profiles can be adopted through a read-only authenticated image test. No separate ONVIF entity is required after adoption.
- Discover matching private LAN endpoints and current H264 profiles, handle profile token changes after privacy mode, and keep credentials in a separate private HA store, never in diagnostics or account cache.
- GUI accepts existing or new local credentials, explicit camera password rotation, and masked credential retrieval for trusted external clients. Previous native stream links remain supported until explicitly migrated.

## 0.1.5 (development)

- Missing local command acknowledgements and transient routing failures no longer raise an error popup. Wait briefly and refresh actual device state, with a bounded second readback if needed.
- No duplicate writes or cloud replay of uncertain local commands; confirmed invalid/rejected commands still report errors.
- Keep normal controls tied to real observations, including when state does not change.

## 0.1.4 (development, isolated testing)

- Offline restart support for standalone and linked native accounts using an opt-out, private, account-bound catalogue of authenticated local devices and their LAN keys. No cloud credentials, raw state or camera passwords are cached.
- Local sessions continue during a linked-account outage; cloud recovery reattaches the account. Standalone accounts retry in the background without repeatedly dropping local sessions.
- More explicit ONVIF credential redaction and confirmed rollback state, and an automatic camera endpoint suggestion without opening a competing camera session.
- Actual Home Assistant fixture verifies cloud loss/reload/recovery, cache account binding and opt-out deletion, secure ONVIF confirmation, password result and local readback.

## 0.1.3 (development, isolated testing)

- Guided ONVIF matching by verified address, native onboarding and local profile selection.
- Explicit admin credential viewing/copying and randomly generated strong passwords, never derived from a device ID.
- Reviewed SC013HA local ONVIF enable and credential rotation protocol, requiring explicit confirmation, actual capability reads, one password write, native authentication verification, and restoration of a newly enabled endpoint when securing it fails.
- Synthetic native HA tests cover password result parsing, rejected-password rollback, local-only behavior, and credential redaction. Actual camera password rotation has not been trialled.

## 0.1.2 (development)

- Handle authenticated Tuya 3.5 control acknowledgements with independent response sequence numbers without replaying writes.
- Schedule local registry cleanup safely and preserve child devices and explicit user customisation.
- Dispatch shared native account cloud events on the HA event loop.

## 0.1.1 (development)

- Discover Tuya 3.5 devices via bounded local-network discovery broadcasts.
- Only show authenticated, observed local devices (including their last verified LAN endpoints) unless cloud-only discovery is explicitly enabled.
- Add a product-scoped camera profile and optional existing LocalTuya endpoint/key reuse; local ONVIF video remains independent.
- Require fresh local status readback; never replay an uncertain write, including a wire dialect change.
- Resolve native translations and add original Marketplace brand assets.

## 0.1.0 (development)

- Native Home Assistant Tuya entity and device semantics with an independent integration domain.
- Optional existing native account link without copying tokens.
- Verified local scalar/enum/HSV datapoint routing, readback, and conservative cloud fallback.
- Optional local ONVIF camera binding (existing camera entity), automatic passive LAN discovery and per-device private endpoint configuration.
- Redacted connection diagnostics. Initial tests use real Home Assistant Core 2026.12.3 with synthetic devices and no network.
- A development deployment verified one local light command and a local ONVIF-backed image. Additional live device discovery and controls are still being validated.
