"""Read-only ONVIF media discovery owned by Tuya Hybrid.

Only access the explicitly matched private camera. Never invoke PTZ, camera
configuration, or time-change requests during discovery or stream creation.
"""
from __future__ import annotations

import asyncio
from dataclasses import dataclass
from ipaddress import IPv4Address
from urllib.parse import quote, urlsplit, urlunsplit

from onvif import ONVIFCamera


@dataclass(frozen=True, repr=False)
class CameraCredentials:
    host: str
    port: int
    username: str
    password: str

    def __post_init__(self):
        ip=IPv4Address(self.host)
        if not ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved or ip.is_unspecified:
            raise ValueError("Invalid private camera address")
        if type(self.port) is not int or not 1<=self.port<=65535:
            raise ValueError("Invalid ONVIF port")
        if not isinstance(self.username,str) or not isinstance(self.password,str) or max(len(self.username),len(self.password))>256:
            raise ValueError("Invalid ONVIF credentials")

    def as_private_dict(self):
        return {"host":self.host,"port":self.port,"username":self.username,"password":self.password}


def local_rtsp_url(uri: str, credentials: CameraCredentials) -> str:
    """Attach credentials only to the exact local camera; reject foreign URLs."""
    u=urlsplit(uri)
    if u.scheme not in ("rtsp","rtsps") or u.hostname not in (credentials.host,"0.0.0.0"):
        raise ValueError("ONVIF stream is not on the configured camera")
    host=credentials.host
    if u.port is not None:host+=f":{u.port}"
    if credentials.username or credentials.password:
        host=quote(credentials.username,safe="")+":"+quote(credentials.password,safe="")+"@"+host
    return urlunsplit((u.scheme,host,u.path,u.query,""))


async def discover_stream(credentials: CameraCredentials) -> str:
    """Use the same async ONVIF library as HA, without creating a config entry."""
    camera=ONVIFCamera(credentials.host,credentials.port,credentials.username,credentials.password,no_cache=True,nat_override=False)
    try:
        async with asyncio.timeout(12):
            await camera.update_xaddrs()
            address,_,_=camera.get_definition("media")
            endpoint=urlsplit(address)
            if endpoint.scheme not in ("http","https") or endpoint.hostname!=credentials.host or endpoint.username or endpoint.password:
                raise ValueError("Foreign ONVIF media endpoint")
            media=await camera.create_media_service()
            profiles=await media.GetProfiles()
            compatible=[]
            for profile in profiles or []:
                cfg=getattr(profile,"VideoEncoderConfiguration",None)
                if cfg is None or getattr(cfg,"Encoding",None)!="H264" or not getattr(profile,"token",None):
                    continue
                resolution=getattr(cfg,"Resolution",None)
                size=(getattr(resolution,"Width",0) or 0)*(getattr(resolution,"Height",0) or 0)
                compatible.append((size,profile))
            if not compatible:raise ValueError("No compatible H264 camera profile")
            # Resolve a current profile each time; Tuya cameras can change token
            # IDs after privacy mode. Don't persist ephemeral profile tokens.
            profile=max(compatible,key=lambda item:item[0])[1]
            req=media.create_type("GetStreamUri")
            req.ProfileToken=profile.token
            req.StreamSetup={"Stream":"RTP-Unicast","Transport":{"Protocol":"RTSP"}}
            response=await media.GetStreamUri(req)
            return local_rtsp_url(response.Uri,credentials)
    finally:
        try:await asyncio.wait_for(camera.close(),3)
        except Exception:pass
