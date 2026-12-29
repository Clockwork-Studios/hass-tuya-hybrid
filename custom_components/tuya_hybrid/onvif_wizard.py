"""Local ONVIF setup through Home Assistant's native integration.

Only explicitly matched private addresses are reused. Camera credentials live
in the native ONVIF configuration entry, not Tuya Hybrid options or logs.
"""
from __future__ import annotations
import asyncio
import logging
from contextlib import contextmanager
import secrets
import string

from homeassistant.helpers import entity_registry as er

from .local_runtime import valid_host


def generate_password(length=20):
    """A unique random ONVIF password; never derive it from a cloud/device ID."""
    if not 12<=length<=64:raise ValueError("Password length must be 12–64")
    alphabet=string.ascii_letters+string.digits
    while True:
        value="".join(secrets.choice(alphabet) for _ in range(length))
        if any(c.islower() for c in value) and any(c.isupper() for c in value) and any(c.isdigit() for c in value):
            return value


def matching_entries(hass,host):
    if not valid_host(host):return []
    return [e for e in hass.config_entries.async_entries("onvif") if e.data.get("host")==host]


def bound_entry(hass,host,source_entity):
    entries=matching_entries(hass,host)
    if source_entity:
        entity=er.async_get(hass).async_get(source_entity)
        if entity and entity.platform=="onvif":
            return next((e for e in entries if e.entry_id==entity.config_entry_id),None)
    loaded=[e for e in entries if e.state.value=="loaded"]
    return loaded[0] if len(loaded)==1 else None

def matching_cameras(hass,host):
    registry=er.async_get(hass);choices=[]
    for entry in matching_entries(hass,host):
        if entry.state.value!="loaded":continue
        for entity in er.async_entries_for_config_entry(registry,entry.entry_id):
            if entity.platform!="onvif" or entity.disabled_by or not entity.entity_id.startswith("camera."):continue
            state=hass.states.get(entity.entity_id)
            if state is None or state.state in ("unavailable","unknown"):continue
            choices.append((entity.entity_id,state.attributes.get("friendly_name",entity.entity_id)))
    return sorted(choices)

class _CredentialLogGuard(logging.Filter):
    def filter(self,record):
        # The native ONVIF config flow's DEBUG message can include its full
        # configuration dictionary. Preserve the fact of the probe, not secret
        # credentials. Other diagnostics and log levels are unaffected.
        if isinstance(record.msg,str) and record.msg.startswith("Fetching profiles from ONVIF device"):
            record.msg="Fetching ONVIF device profiles (credentials omitted)"
            record.args=()
        return True

@contextmanager
def protected_native_log():
    logger=logging.getLogger("homeassistant.components.onvif.config_flow")
    guard=_CredentialLogGuard()
    logger.addFilter(guard)
    try:yield
    finally:logger.removeFilter(guard)


async def setup_native_onvif(hass,host,port,username,password):
    """Ask the native config flow to validate and create the ONVIF entry."""
    if not valid_host(host) or type(port) is not int or not 1<=port<=65535:return []
    flow=hass.config_entries.flow;flow_id=None
    try:
        result=await flow.async_init("onvif",context={"source":"user"})
        flow_id=result.get("flow_id")
        if result.get("step_id")!="user":return []
        result=await flow.async_configure(flow_id,{"auto":False})
        if result.get("step_id")!="configure":return []
        with protected_native_log():
            result=await flow.async_configure(flow_id,{"host":host,"port":port,"username":username,"password":password})
        if result.get("type")=="form":return []
        flow_id=None
        # Native creation/reconfiguration can register entities asynchronously.
        for _ in range(8):
            if choices:=matching_cameras(hass,host):return choices
            await asyncio.sleep(0.5)
        return []
    finally:
        if flow_id:
            try:flow.async_abort(flow_id)
            except Exception:pass


async def discover_port(hass,host):
    """Match a native discovery response to a known address, not by name."""
    if not valid_host(host):return 80
    try:
        from homeassistant.components.onvif.config_flow import async_discovery
        candidates=await asyncio.wait_for(async_discovery(hass),12)
        ports={c.get("port") for c in candidates if c.get("host")==host and isinstance(c.get("port"),int)}
        if len(ports)==1:return ports.pop()
    except (ImportError,RuntimeError,TimeoutError,OSError):
        pass
    return 80


async def reconfigure_native_onvif(hass,entry,host,port,username,password):
    """Verify a rotated camera password via the official native reconfigure flow."""
    if entry.domain!="onvif" or entry.data.get("host")!=host:return []
    flow=hass.config_entries.flow;flow_id=None
    try:
        result=await flow.async_init("onvif",context={"source":"reconfigure","entry_id":entry.entry_id})
        flow_id=result.get("flow_id")
        if result.get("step_id")!="reconfigure":return []
        with protected_native_log():
            result=await flow.async_configure(flow_id,{"host":host,"port":port,"username":username,"password":password})
        if result.get("type")!="abort" or result.get("reason")!="reconfigure_successful":return []
        flow_id=None
        for _ in range(8):
            if choices:=matching_cameras(hass,host):return choices
            await asyncio.sleep(.5)
        return []
    finally:
        if flow_id:
            try:flow.async_abort(flow_id)
            except Exception:pass
