"""Explicit, reversible transfer of the same Tuya grant between integrations.

Never create an independent SDK manager while the linked native entry is
enabled. A native entry kept disabled is a rollback/hand-back destination;
Hybrid owns its own auth data and can survive removal of that destination.
"""
from __future__ import annotations

import asyncio
from copy import deepcopy

from homeassistant.config_entries import ConfigEntryDisabler, ConfigEntryState

from .const import CONF_ENDPOINT,CONF_TERMINAL_ID,CONF_TOKEN_INFO,CONF_USER_CODE

CONF_SHARED_NATIVE_ORIGIN="shared_native_origin"
CONF_TAKEOVER_ON_SETUP="takeover_when_ready"
CONF_NATIVE_ENTRY="native_entry"
AUTH_FIELDS=(CONF_USER_CODE,CONF_TOKEN_INFO,CONF_TERMINAL_ID,CONF_ENDPOINT)


def auth_data(entry):
    """Validate the existing grant without emitting credentials."""
    data=entry.data
    if any(k not in data for k in AUTH_FIELDS):
        raise ValueError("Existing account grant unavailable")
    info=data[CONF_TOKEN_INFO]
    if not all(info.get(k) for k in ("uid","access_token","refresh_token")):
        raise ValueError("Existing account grant incomplete")
    return {k:deepcopy(data[k]) for k in AUTH_FIELDS}


def same_account(a,b):
    return str(a.get(CONF_TOKEN_INFO,{}).get("uid") or "")!="" and str(a[CONF_TOKEN_INFO]["uid"])==str(b.get(CONF_TOKEN_INFO,{}).get("uid") or "")


async def _verified(hass,entry,expected):
    """Require a loaded, independent cloud SDK and previous LAN coverage."""
    for _ in range(60):
        runtime=getattr(getattr(getattr(entry,"runtime_data",None),"manager",None),"runtime",None)
        if entry.state==ConfigEntryState.LOADED and runtime and getattr(runtime.manager,"cloud_ready",True):
            from .local_runtime import BorrowedManager
            if not isinstance(runtime.manager,BorrowedManager):
                if all(did in runtime.manager.device_map and bool(runtime.sessions.get(did) and runtime.sessions[did].mapping) for did in expected):
                    return True
        await asyncio.sleep(.5)
    return False


async def take_ownership(hass,entry):
    """Stop native first; verify independent connection; roll back if needed."""
    native_id=entry.data.get(CONF_NATIVE_ENTRY)
    source=hass.config_entries.async_get_entry(native_id) if native_id else None
    if source is None or source.domain!="tuya" or source.disabled_by is not None:
        return False
    try:original_auth=auth_data(source)
    except ValueError:return False
    previous=dict(entry.data)
    runtime=getattr(getattr(getattr(entry,"runtime_data",None),"manager",None),"runtime",None)
    expected=set(runtime.verified_targets) if runtime else set()
    try:
        # The native SDK must finish stopping BEFORE another SDK uses its grant.
        if not await hass.config_entries.async_set_disabled_by(source.entry_id,ConfigEntryDisabler.USER):
            raise RuntimeError("Native unload failed")
        if source.state.value=="loaded" or source.disabled_by is None:
            raise RuntimeError("Native manager still loaded")
        latest=auth_data(source)
        if not same_account(original_auth,latest):
            raise RuntimeError("Source account changed")
        hass.config_entries.async_update_entry(entry,data={**latest,CONF_SHARED_NATIVE_ORIGIN:source.entry_id})
        if not await hass.config_entries.async_reload(entry.entry_id):
            raise RuntimeError("Hybrid setup failed")
        if not await _verified(hass,entry,expected):
            raise RuntimeError("Hybrid independent session not verified")
        return True
    except Exception:
        # An unverified independent login must stop before restoring native.
        if CONF_NATIVE_ENTRY not in entry.data:
            try:
                if not await hass.config_entries.async_unload(entry.entry_id):return False
                latest=auth_data(entry)
                if same_account(original_auth,latest):
                    hass.config_entries.async_update_entry(source,data={**source.data,**latest})
            except Exception:
                if entry.state==ConfigEntryState.LOADED:return False
            hass.config_entries.async_update_entry(entry,data=previous)
        if source.disabled_by is not None:
            await hass.config_entries.async_set_disabled_by(source.entry_id,None)
        await hass.config_entries.async_reload(entry.entry_id)
        return False


async def return_ownership(hass,entry):
    """Stop Hybrid's SDK, hand latest credentials back, then borrow native."""
    origin=entry.data.get(CONF_SHARED_NATIVE_ORIGIN)
    source=hass.config_entries.async_get_entry(origin) if origin else None
    if source is None or source.domain!="tuya" or source.disabled_by is None:
        return False
    try:
        previous=dict(entry.data);original_auth=auth_data(source);latest=auth_data(entry)
        if not same_account(original_auth,latest):return False
        if not await hass.config_entries.async_unload(entry.entry_id):return False
        latest=auth_data(entry)
        hass.config_entries.async_update_entry(source,data={**source.data,**latest})
        hass.config_entries.async_update_entry(entry,data={CONF_NATIVE_ENTRY:origin})
        if not await hass.config_entries.async_set_disabled_by(origin,None) or source.state.value!="loaded":
            raise RuntimeError("Native login could not be restored")
        if not await hass.config_entries.async_reload(entry.entry_id):
            raise RuntimeError("Hybrid borrow could not be restored")
        return True
    except Exception:
        # Stop native again before restarting Hybrid ownership.
        if source.disabled_by is None:
            if not await hass.config_entries.async_set_disabled_by(origin,ConfigEntryDisabler.USER):return False
        try:
            current=auth_data(source)
            if same_account(previous,current):previous.update(current)
        except Exception:pass
        hass.config_entries.async_update_entry(entry,data=previous)
        await hass.config_entries.async_reload(entry.entry_id)
        return False
