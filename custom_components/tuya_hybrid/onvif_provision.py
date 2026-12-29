"""Reviewed SC013HA ONVIF provisioning protocol, distinct from generic controls.

TuyaOS documents ONVIF switch, changed-status and password-update JSON. A
password write is a separate explicitly confirmed local action. The caller must
verify the new ONVIF login; never infer success from a TCP acknowledgment alone.
https://developer.tuya.com/en/docs/iot-device-dev/IPC_custome_function?id=Kb0lbwks8ta2u
"""
from __future__ import annotations

import json
from enum import StrEnum

ONVIF_ENABLED_DP = "237"
ONVIF_PASSWORD_CHANGED_DP = "238"
ONVIF_PASSWORD_DP = "239"
ONVIF_ADDRESS_DP = "240"

class PasswordOutcome(StrEnum):
    CHANGED="changed"
    INVALID_CURRENT="incorrect_current_password"
    INVALID_FORMAT="invalid_password_format"
    REJECTED="rejected"
    UNKNOWN="unknown"

def supports_provisioning(device):
    return getattr(device,"product_id",None)=="4ytpmbeshyoy9rkr" and getattr(device,"category",None)=="sp"

def encode_password_change(current: str,new: str,device_id: str) -> str:
    """Use the documented credential-specific data point, not a generic setter."""
    if not isinstance(current,str) or not isinstance(new,str):raise ValueError("Invalid credentials")
    if new==current or new==device_id or not 12<=len(new)<=64 or any(ord(c)<32 for c in new):
        raise ValueError("Choose a distinct strong password with 12–64 characters")
    if len(current)>128:raise ValueError("Invalid existing password")
    payload=json.dumps({"oldpwd":current,"newpwd":new},separators=(",",":"))
    if len(payload.encode())>255:raise ValueError("Camera payload limit")
    return payload

def parse_password_response(value) -> PasswordOutcome:
    """Inspect only the documented result, never retain or log credential data."""
    if not isinstance(value,str) or len(value)>255:return PasswordOutcome.UNKNOWN
    try:d=json.loads(value)
    except (TypeError,ValueError):return PasswordOutcome.UNKNOWN
    if not isinstance(d,dict):return PasswordOutcome.UNKNOWN
    if d.get("res")=="ok" and set(d)<={"res","errcode"}:return PasswordOutcome.CHANGED
    if d.get("res")=="failed":
        return {1:PasswordOutcome.INVALID_CURRENT,2:PasswordOutcome.INVALID_FORMAT}.get(d.get("errcode"),PasswordOutcome.REJECTED)
    return PasswordOutcome.UNKNOWN
