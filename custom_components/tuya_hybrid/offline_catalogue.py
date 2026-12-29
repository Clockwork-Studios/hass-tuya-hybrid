"""Minimal private restart catalogue for authenticated, local devices only.

No Tuya cloud tokens, raw state, ONVIF passwords or external endpoints are
persisted. Home Assistant's private Store holds the local key needed to
authenticate after an internet outage; it can be disabled and erased.
"""
from __future__ import annotations

import hashlib
import json

from tuya_sharing import CustomerDevice, DeviceFunction, DeviceStatusRange

from .native_strategy import CODE, INACCESSIBLE, bounded_object, get

CONF_OFFLINE_STARTUP="offline_startup"


def account_binding(entry):
    """Bind the private cache to an account, not a replaceable config slot."""
    data=getattr(entry,"data",{})
    token=data.get("token_info",{}) if isinstance(data,dict) or hasattr(data,"get") else {}
    uid=token.get("uid") if hasattr(token,"get") else None
    identity=str(uid) if isinstance(uid,(str,int)) and uid else data.get("user_code")
    if not isinstance(identity,str) or not identity:return None
    # An explicit same-account ownership transfer preserves the account
    # namespace for LAN keys and the separate private ONVIF store.
    slot=data.get("shared_native_origin") or entry.entry_id
    return hashlib.sha256((slot+":"+identity).encode()).hexdigest()

def cache_envelope(binding,devices):
    return {"account_binding":binding,"devices":devices}

def bound_catalogue(envelope,binding):
    if not isinstance(envelope,dict) or not binding or envelope.get("account_binding")!=binding:return {}
    return restore_catalogue(envelope.get("devices"))

def _safe_mapping(metadata):
    result={}
    for code,meta in metadata.items():
        if not isinstance(code,str) or not CODE.fullmatch(code) or INACCESSIBLE.search(code):continue
        type_value=get(meta,"type")
        values=get(meta,"values")
        schema=bounded_object(values)
        if not isinstance(type_value,str) or schema is None:continue
        # Retain only specification fields; don't store device data or descriptive
        # strings that could have received an arbitrary account payload.
        result[code]={"code":code,"type":type_value,"values":json.dumps(schema,separators=(",",":"))}
        if isinstance(report:=get(meta,"report_type"),str) and report in ("sum","minux","un_known"):
            result[code]["report_type"]=report
    return result


def snapshot_device(device,key):
    if not isinstance(key,str) or len(key)!=16 or getattr(device,"sub",False):return None
    identity={k:getattr(device,k,"") for k in ("id","name","category","product_id","product_name")}
    if not all(isinstance(v,str) and len(v)<=512 for v in identity.values()) or not identity["id"]:return None
    function=_safe_mapping(device.function)
    ranges=_safe_mapping(device.status_range)
    strategies={}
    for dp,spec in getattr(device,"local_strategy",{}).items():
        if not isinstance(spec,dict) or not str(dp).isdigit():continue
        if not 0<int(dp)<=65535:continue
        code=spec.get("status_code");cfg=bounded_object(spec.get("config_item"))
        if code not in function and code not in ranges:continue
        if cfg is None:continue
        # Only public protocol mapping metadata; never copy arbitrary SDK
        # device properties, login structures, or reported current values.
        strategies[str(dp)]={"status_code":code,"value_convert":spec.get("value_convert"),"config_item":{
            k:cfg[k] for k in ("statusFormat","valueType","valueDesc","enumMappingMap") if k in cfg}}
    return {**identity,"local_key":key,"support_local":bool(getattr(device,"support_local",False)),
            "function":function,"status_range":ranges,"local_strategy":strategies}


def restore_catalogue(data):
    if not isinstance(data,dict):return {}
    result={}
    for did,item in data.items():
        try:
            if not isinstance(item,dict) or item["id"]!=did or not isinstance(item["local_key"],str) or len(item["local_key"])!=16:continue
            device=CustomerDevice(id=did,name=item["name"],category=item["category"],product_id=item["product_id"],
                product_name=item["product_name"],local_key=item["local_key"],support_local=item["support_local"],
                sub=False,online=False,set_up=False,status={},local_strategy=item["local_strategy"],
                function={k:DeviceFunction(**{x:v for x,v in m.items() if x!="report_type"}) for k,m in item["function"].items()},
                status_range={k:DeviceStatusRange(**m) for k,m in item["status_range"].items()},
                uuid=did,icon="",ip="",asset_id="")
            result[did]=device
        except (KeyError,ValueError,TypeError):continue
    return result
