"""Local transport lifecycle for the experimental native-based hybrid bridge."""
from __future__ import annotations
import asyncio
from copy import deepcopy
from dataclasses import dataclass,field
from ipaddress import IPv4Address
import json
import logging
import time
from typing import Any
from .wire.discovery import TuyaDiscovery
from .wire import pytuya
from .hybrid_transport import Command, Delivery, Mode, Policy, Receipt, Router
from .hybrid_state import HybridState
from .native_strategy import RawSchema, StrategyMap, build_strategy_map, bounded_object, get, type_name
from .native_account_adapter import NativeCloudSender
from .local_profiles import explicit_profile, feeder_action_schema, FEEDER_PRODUCT
from .internal_onvif import CameraCredentials,discover_stream
from .offline_catalogue import CONF_OFFLINE_STARTUP, snapshot_device, cache_envelope, account_binding
from .onvif_provision import supports_provisioning,encode_password_change,parse_password_response,PasswordOutcome
from .const import TUYA_HA_SIGNAL_UPDATE_ENTITY
from homeassistant.helpers.dispatcher import async_dispatcher_send
from homeassistant.helpers.storage import Store

_LOGGER=logging.getLogger(__name__)
CONF_NATIVE_ENTRY="native_entry"
CONF_INCLUDE_CLOUD_ONLY="include_cloud_only"
CONF_CLOUD_FALLBACK="cloud_fallback"
CONF_CLOUD_VIDEO="cloud_video"
CONF_DEVICE_OPTIONS="device_options"
CONF_LOCAL_HOST="host"
CONF_PROTOCOL="protocol"
CONF_MODE="transport_mode"
CONF_RESERVE_LOCAL="reserve_local"
ALLOWED_PROTOCOLS={"3.1","3.2","3.3","3.4","3.5"}
COMMAND_SETTLE_DELAY=0.8


def valid_host(host):
    try:
        a=IPv4Address(host)
        return a.is_private and not (a.is_loopback or a.is_link_local or a.is_reserved or a.is_unspecified)
    except (ValueError,TypeError):return False


@dataclass(frozen=True)
class Target:
    host:str
    protocol:str
    def __post_init__(self):
        if not valid_host(self.host) or self.protocol not in ALLOWED_PROTOCOLS:
            raise ValueError("Invalid private LAN target")


def derive_raw_schemas(device, observations, local_strategy=None):
    """Only derive access/range where native strategy and a real raw value agree."""
    result=[]
    local_strategy=device.local_strategy if local_strategy is None else local_strategy
    for raw_id,raw in observations.items():
        try:dp=int(raw_id)
        except (TypeError,ValueError):continue
        strategy=local_strategy.get(dp,local_strategy.get(str(dp)))
        if not isinstance(strategy,dict):continue
        code=strategy.get("status_code");cfg=strategy.get("config_item") or {}
        func=device.function.get(code);status=device.status_range.get(code)
        meta=func or status
        if meta is None:continue
        mode="rw" if func and status else "wr" if func else "ro"
        sem=type_name(get(meta,"type"))
        if strategy.get("value_convert")=="default":
            raw_type={bool:"bool",int:"value",str:"enum" if sem=="enum" else "string"}.get(type(raw))
            if raw_type!=sem:continue
            schema=bounded_object(get(meta,"values")) or {}
        elif strategy.get("value_convert")=="dj_v2_color_alg" and sem=="json" and isinstance(raw,str):
            raw_type="hsv_hex";schema=bounded_object(cfg.get("valueDesc")) or {}
        elif strategy.get("value_convert")=="enum":
            raw_type={bool:"bool",str:"enum"}.get(type(raw))
            if not raw_type:continue
            mapping=bounded_object(cfg.get("enumMappingMap")) or {}
            if raw_type=="enum":schema={"range":[k for k in mapping if isinstance(k,str)]}
            else:schema={}
        else:continue
        r=RawSchema(dp,raw_type,mode,schema)
        if r.accepts(raw):result.append(r)
    action=feeder_action_schema(device,local_strategy,observations)
    if action:
        result=[r for r in result if r.dp!=action.dp]
        result.append(action)
    return result


@dataclass
class Session:
    runtime:Any
    device:Any
    target:Target
    protocol:Any=None
    mapping:StrategyMap|None=None
    raw:dict=field(default_factory=dict)
    lock:asyncio.Lock=field(default_factory=asyncio.Lock)
    last_read:float=0.0
    closed:bool=False
    last_error:str|None=None
    camera_reply:Any=None
    camera_reply_event:Any=None
    onvif_rollback_verified:bool|None=None
    feed_event_count:int=0
    last_feed_receipt:str|None=None

    def record_raw(self,status):
        if supports_provisioning(self.device):
            status=dict(status)
            reply=status.pop("239",status.pop(239,None))
            if self.camera_reply_event is not None and reply is not None:
                outcome=parse_password_response(reply)
                if outcome!=PasswordOutcome.UNKNOWN:
                    self.camera_reply=outcome
                    self.camera_reply_event.set()
        # Keys can arrive only after a device reports a state transition.
        # Normalize IDs, and expand/revalidate mappings using authenticated
        # samples from this session, rather than requiring a reconnect.
        status={str(k):v for k,v in status.items()}
        if self.mapping:
            previous=self.mapping
            mapped=set(previous.decoders)|{b.dp for b in previous.bindings}
            strategy=self.runtime.effective_strategy(self.device)
            changed=False
            for dp,value in status.items():
                if not dp.isdigit() or (dp not in strategy and int(dp) not in strategy):continue
                n=int(dp);old=self.raw.get(dp)
                if dp not in self.raw or type(value) is not type(old) or (n not in mapped and value!=old):
                    changed=True;break
                if n in previous.decoders:
                    try:previous.decoders[n][1](value)
                    except (ValueError,TypeError,KeyError):changed=True;break
            self.raw.update(status)
            if changed:
                self.mapping=self.compile_mapping(strategy)
                lost={code for code,_ in previous.decoders.values()}-{code for code,_ in self.mapping.decoders.values()}
                if lost:self.runtime.invalidate_local_fields(self.device,lost)
        else:self.raw.update(status)
        return status

    def compile_mapping(self,strategy):
        return build_strategy_map(support_local=bool(strategy),local_strategy=strategy,raw_schemas=derive_raw_schemas(self.device,self.raw,strategy),functions=self.device.function,status_ranges=self.device.status_range)

    def status_updated(self,status):
        if isinstance(status,dict) and not self.closed:
            # A feeder action is acknowledged by a genuine state transition,
            # not by an assumed persistent value for the write-only DP3.
            if getattr(self.device,"product_id",None)==FEEDER_PRODUCT:
                phase=status.get("4",status.get(4))
                if phase in ("feeding","done") and phase!=self.raw.get("4"):
                    self.feed_event_count+=1
            status=self.record_raw(status)
            if self.mapping:self.runtime.observe_local(self.device,self.mapping.decode_status(status))

    def disconnected(self,exc=None):
        self.mapping=None
        self.last_read=0
        if not self.closed:self.runtime.invalidate_local(self.device)

    def subdevice_state_updated(self,state):pass

    async def ensure(self):
        if self.closed:return False
        if self.protocol is not None and self.protocol.is_connected and self.mapping:return True
        await self.close_protocol()
        key=self.runtime.local_key(self.device)
        if not isinstance(key,str) or len(key)!=16:self.last_error="missing_key";return False
        try:
            self.protocol=await asyncio.wait_for(pytuya.connect(
                self.target.host,self.device.id,key,float(self.target.protocol),False,listener=self),8)
            strategy=self.runtime.effective_strategy(self.device)
            requested=[int(k) for k in strategy if str(k).isdigit()]
            if supports_provisioning(self.device) and self.runtime.explicit_target(self.device):
                requested.extend([237,238,240])
                self.protocol.sensitive_dps={"239"}
            self.protocol.add_dps_to_request(requested)
            status=await asyncio.wait_for(self.protocol.status_fresh(),8)
            if not isinstance(status,dict) or not status:raise ValueError("No local status")
            status=self.record_raw(status)
            self.mapping=self.compile_mapping(strategy)
            if not self.mapping.bindings and not self.mapping.decoders:
                raise ValueError("No verified strategy mapping")
            self.last_error=None
            self.last_read=time.monotonic()
            self.runtime.observe_local(self.device,self.mapping.decode_status(status))
            return True
        except Exception as exc:
            self.last_error=type(exc).__name__
            await self.close_protocol()
            return False

    async def poll(self):
        async with self.lock:
            if not await self.ensure():return
            try:
                result=await asyncio.wait_for(self.protocol.status_fresh(),8)
                if isinstance(result,dict):
                    result=self.record_raw(result)
                    self.last_read=time.monotonic()
                    if self.mapping:self.runtime.observe_local(self.device,self.mapping.decode_status(result))
                    else:await self.close_protocol()
            except Exception:await self.close_protocol()

    async def send(self,values):
        async with self.lock:
            # Router preflight selected bindings. A connection failure before
            # calling set_dps is definitively NOT_SENT.
            if not await self.ensure():return Receipt("local",Delivery.NOT_SENT,"Local connect failed before send")
            if not self.mapping or any(dp not in {b.dp for b in self.mapping.bindings} for dp in values):
                return Receipt("local",Delivery.NOT_SENT,"Local mapping changed")
            current={b.dp:b for b in self.mapping.bindings}
            if any(not current[dp].validate(v) for dp,v in values.items()):return Receipt("local",Delivery.REJECTED,"Local range changed")
            before=dict(self.raw)
            feed_action=3 in values and getattr(self.device,"product_id",None)==FEEDER_PRODUCT and current[3].code=="manual_feed"
            before_feed_event=self.feed_event_count
            if feed_action:self.last_feed_receipt="sent_unconfirmed"
            send_error=None
            try:
                await asyncio.wait_for(self.protocol.set_dps({str(k):v for k,v in values.items()}),8)
            except Exception as exc:
                send_error=type(exc).__name__
                self.last_error=send_error
            # An absent ACK, slow device or unchanged first read does not
            # establish that a write failed. Allow it to settle, then query
            # real state. Never resend the action, even after reconnecting.
            # Keep the device lock until these bounded readbacks finish.
            for attempt in range(2):
                if send_error is not None or attempt:
                    await asyncio.sleep(COMMAND_SETTLE_DELAY)
                if self.closed or self.runtime.stopped:
                    break
                try:
                    if self.protocol is None or not self.protocol.is_connected:
                        if not await self.ensure():
                            continue
                    status=await asyncio.wait_for(self.protocol.status_fresh(),8)
                    if isinstance(status,dict) and status:
                        status=self.record_raw(status);self.last_read=time.monotonic()
                        if self.mapping:
                            self.runtime.observe_local(self.device,self.mapping.decode_status(status))
                        all_match=all(status.get(str(k),status.get(k))==v for k,v in values.items())
                        observed_change=any(before.get(str(k),before.get(k))!=v for k,v in values.items())
                        if feed_action and (self.feed_event_count>before_feed_event or status.get("4") in ("feeding","done") and status.get("4")!=before.get("4")):
                            self.last_feed_receipt="feeding_event"
                            self.last_error=None
                            return Receipt("local",Delivery.CONFIRMED,"Authenticated feeder state transition",readback_attempted=True)
                        if all_match and not feed_action:
                            # A same-state match proves the displayed state,
                            # but a missing ACK doesn't prove command delivery.
                            self.last_error=None
                            if send_error is None or observed_change:
                                return Receipt("local",Delivery.CONFIRMED,"Fresh local readback matches",readback_attempted=True)
                            return Receipt("local",Delivery.UNKNOWN,"Requested state already matches fresh readback",readback_attempted=True)
                except Exception as exc:
                    self.last_error=send_error or type(exc).__name__
                    await self.close_protocol()
            if feed_action and self.feed_event_count>before_feed_event:
                self.last_feed_receipt="feeding_event"
                self.last_error=None
                return Receipt("local",Delivery.CONFIRMED,"Authenticated feeder state transition",readback_attempted=True)
            self.last_error=send_error or "ReadbackMismatch"
            return Receipt("local",Delivery.UNKNOWN,"Local delivery or fresh readback not confirmed",readback_attempted=True)

    def onvif_provisioning_available(self):
        return (supports_provisioning(self.device) and self.runtime.explicit_target(self.device)
                and self.mapping is not None and type(self.raw.get("237",self.raw.get(237))) is bool
                and type(self.raw.get("238",self.raw.get(238))) is bool)

    async def provision_onvif(self,current,new):
        """Explicit local credential provisioning: one write, documented reply.
        Call only from the confirmed admin setup flow; never as discovery.
        """
        payload=encode_password_change(current,new,self.device.id)
        self.onvif_rollback_verified=None
        async with self.lock:
            if not await self.ensure() or not self.onvif_provisioning_available():
                return PasswordOutcome.UNKNOWN
            try:
                fresh=self.record_raw(await asyncio.wait_for(self.protocol.status_fresh(),8))
                original=fresh.get("237",fresh.get(237))
                if type(original) is not bool or type(fresh.get("238",fresh.get(238))) is not bool:return PasswordOutcome.UNKNOWN
            except Exception:return PasswordOutcome.UNKNOWN
            enabled_here=False
            outcome=PasswordOutcome.UNKNOWN
            try:
                if original is False:
                    await asyncio.wait_for(self.protocol.set_dps({"237":True}),8)
                    fresh=self.record_raw(await asyncio.wait_for(self.protocol.status_fresh(),8))
                    enabled_here=fresh.get("237",fresh.get(237)) is True
                    if not enabled_here:return PasswordOutcome.UNKNOWN
                self.camera_reply_event=asyncio.Event();self.camera_reply=None
                try:
                    result=await asyncio.wait_for(self.protocol.set_dps({"239":payload}),8)
                    if isinstance(result,dict) and isinstance(result.get("dps"),dict):
                        self.record_raw(result["dps"])
                except Exception:
                    # A missing transport acknowledgement is not proof of a
                    # failed credential change. Never send the write again.
                    pass
                if self.camera_reply is None:
                    try:await asyncio.wait_for(self.camera_reply_event.wait(),4)
                    except TimeoutError:pass
                outcome=self.camera_reply or PasswordOutcome.UNKNOWN
                return outcome
            except Exception:return PasswordOutcome.UNKNOWN
            finally:
                self.camera_reply_event=None;self.camera_reply=None
                if original is False and outcome!=PasswordOutcome.CHANGED:
                    # Restore the previous disabled ONVIF state if securing a
                    # newly enabled endpoint could not be verified. Report
                    # uncertainty if a fresh read cannot prove rollback.
                    self.onvif_rollback_verified=False
                    try:
                        fresh=self.record_raw(await asyncio.wait_for(self.protocol.status_fresh(),8))
                        if fresh.get("237",fresh.get(237)) is True:
                            await asyncio.wait_for(self.protocol.set_dps({"237":False}),8)
                            fresh=self.record_raw(await asyncio.wait_for(self.protocol.status_fresh(),8))
                        self.onvif_rollback_verified=fresh.get("237",fresh.get(237)) is False
                    except Exception:pass
    async def close_protocol(self):
        proto=self.protocol;self.protocol=None;self.mapping=None;self.last_read=0;self.raw.clear()
        if proto:
            self.runtime.invalidate_local(self.device)
            try:await asyncio.wait_for(proto.close(),3)
            except (Exception,asyncio.CancelledError):pass

    async def close(self):
        self.closed=True
        async with self.lock:await self.close_protocol()


class HybridRuntime:
    def __init__(self,hass,entry,manager,offline_store=None):
        self.hass=hass;self.entry=entry;self.manager=manager
        self.targets={};self.sessions={};self.states={};self.locks={}
        self.discovery=None;self.poller=None;self.stopped=False;self.last_discovery=0
        self.verified_targets={};self.announced=set();self.on_local_verified=None
        self.store=Store(hass,1,f"tuya_hybrid.{entry.entry_id}.local_targets",private=True,atomic_writes=True)
        self.offline_store=offline_store or Store(hass,1,f"tuya_hybrid.{entry.entry_id}.verified_devices",private=True,atomic_writes=True)
        self.offline_saved=set()
        self.ignored_store=Store(hass,1,f"tuya_hybrid.{entry.entry_id}.ignored_devices",private=True,atomic_writes=True)
        self.ignored_devices=set()
        self.onvif_store=Store(hass,1,f"tuya_hybrid.{entry.entry_id}.onvif_credentials",private=True,atomic_writes=True)
        self.onvif_credentials={}
        self.onvif_streams={}
        self.onvif_locks={}
        self.cache_binding=account_binding(getattr(manager,"source",entry))

        self.cleanup_task=None;self.prune_removed=0;self.prune_completed=False;self.prune_protected=0;self.reconnect_task=None;self.cloud_reconnect_error=None
        for device in manager.device_map.values():
            self.ingest_cloud(device,dict(getattr(device,"status",{})),notify=False)
        for did,cfg in entry.options.get(CONF_DEVICE_OPTIONS,{}).items():
            try:self.targets[did]=Target(cfg[CONF_LOCAL_HOST],cfg[CONF_PROTOCOL])
            except (KeyError,ValueError,TypeError):continue

    async def load_verified_targets(self):
        ignored=await self.ignored_store.async_load() or {}
        if ignored.get("account_binding")==self.cache_binding:
            self.ignored_devices={x for x in ignored.get("devices",[]) if isinstance(x,str)}
        for did in self.ignored_devices:self.targets.pop(did,None)
        saved=await self.store.async_load() or {}
        for did,item in saved.items():
            if did in self.ignored_devices:continue
            try:target=Target(item["host"],item["protocol"])
            except (KeyError,ValueError,TypeError):continue
            manual=self.targets.get(did)
            if manual and manual!=target:continue
            # Retain verified identities even if the cloud account no longer
            # lists them; do not attempt a LAN connection without device data.
            self.verified_targets[did]=target
            if did in self.manager.device_map:self.targets.setdefault(did,target)

    async def load_internal_onvif(self):
        saved=await self.onvif_store.async_load() or {}
        if saved.get("account_binding")!=(self.cache_binding or f"entry:{self.entry.entry_id}"):return
        for did,row in saved.get("cameras",{}).items():
            if did not in self.manager.device_map:continue
            try:credential=CameraCredentials(**row)
            except (TypeError,ValueError):continue
            target=self.verified_targets.get(did) or self.targets.get(did)
            if target and target.host!=credential.host:continue
            self.onvif_credentials[did]=credential

    def internal_camera(self,did):
        if self.policy(did).mode==Mode.CLOUD_ONLY:return None
        credential=self.onvif_credentials.get(did)
        target=self.verified_targets.get(did) or self.targets.get(did)
        return credential if credential and (not target or target.host==credential.host) else None

    async def configure_internal_onvif(self,did,host,port,username,password,*,verify_image=False):
        # Identity and private host are checked before any network call.
        device=self.manager.device_map.get(did)
        target=self.verified_targets.get(did) or self.targets.get(did)
        if not device or device.category not in ("sp","dghsxj","cdsxj") or (target and target.host!=host):
            return False
        try:
            credential=CameraCredentials(host,port,username,password)
            source=await discover_stream(credential)
            if verify_image:
                from homeassistant.components import ffmpeg
                async with asyncio.timeout(15):
                    image=await ffmpeg.async_get_image(self.hass,source)
                if not image or not image.startswith(b"\xff\xd8") or not image.endswith(b"\xff\xd9"):return False
        except Exception:
            return False
        # Persist only after authenticated ONVIF discovery succeeded. Private
        # store is separate from account cache, options, and diagnostics.
        candidate={**self.onvif_credentials,did:credential}
        try:await self.onvif_store.async_save({"account_binding":self.cache_binding or f"entry:{self.entry.entry_id}","cameras":{k:v.as_private_dict() for k,v in candidate.items()}})
        except Exception:return False
        self.onvif_credentials=candidate
        self.onvif_streams[did]=(source,time.monotonic())
        return True

    async def internal_stream(self,did):
        credential=self.internal_camera(did)
        if not credential or self.stopped:return None
        lock=self.onvif_locks.setdefault(did,asyncio.Lock())
        async with lock:
            cached=self.onvif_streams.get(did)
            if cached and time.monotonic()-cached[1]<20:return cached[0]
            try:
                source=await discover_stream(credential)
            except Exception:
                self.onvif_streams.pop(did,None)
                return None
            self.onvif_streams[did]=(source,time.monotonic())
            return source

    async def forget_local(self,did):
        """Forget only on explicit HA registry deletion; prevent auto-readd."""
        candidate=self.ignored_devices|{did}
        try:await self.ignored_store.async_save({"account_binding":self.cache_binding,"devices":sorted(candidate)})
        except Exception:return False
        self.ignored_devices=candidate
        self.verified_targets.pop(did,None);self.targets.pop(did,None)
        self.announced.discard(did);self.offline_saved.discard(did)
        session=self.sessions.pop(did,None)
        if session:await session.close()
        await self.store.async_save({k:{"host":v.host,"protocol":v.protocol} for k,v in self.verified_targets.items()})
        if self.entry.options.get(CONF_OFFLINE_STARTUP,True):
            await self.offline_store.async_save(self.cache_payload())
        if did in self.onvif_credentials:
            self.onvif_credentials.pop(did,None);self.onvif_streams.pop(did,None)
            await self.onvif_store.async_save({"account_binding":self.cache_binding or f"entry:{self.entry.entry_id}","cameras":{k:v.as_private_dict() for k,v in self.onvif_credentials.items()}})
        return True

    async def unignore(self,did):
        """Explicitly saving per-device options permits discovery again."""
        if did not in self.ignored_devices:return True
        candidate=self.ignored_devices-{did}
        try:await self.ignored_store.async_save({"account_binding":self.cache_binding,"devices":sorted(candidate)})
        except Exception:return False
        self.ignored_devices=candidate
        return True

    def mark_verified(self,device):
        did=device.id
        if did in self.ignored_devices:return
        target=self.targets.get(did)
        if not target:return
        previous=self.verified_targets.get(did)
        self.verified_targets[did]=target
        if previous!=target:
            self.store.async_delay_save(lambda:{k:{"host":v.host,"protocol":v.protocol} for k,v in self.verified_targets.items()},3)
        if self.cache_binding and self.entry.options.get(CONF_OFFLINE_STARTUP,True) and did not in self.offline_saved:
            self.offline_saved.add(did)
            self.offline_store.async_delay_save(self.cache_payload,3)
        if did not in self.announced and self.visible(device) and self.on_local_verified:
            self.announced.add(did)
            self.on_local_verified(device)

    def offline_snapshot(self):
        result={}
        for did in self.verified_targets:
            device=self.manager.device_map.get(did)
            if device and (snapshot:=snapshot_device(device,self.local_key(device))):
                result[did]=snapshot
        return result

    def cache_payload(self):
        return cache_envelope(self.cache_binding,self.offline_snapshot())

    def cloud_disconnected(self):
        # Cloud authentication may be temporarily unavailable; do not stop
        # already authenticated local sessions or their periodic reads.
        for device in self.manager.device_map.values():
            device.online=False
            state=self.states.setdefault(device.id,HybridState())
            keys=state.invalidate("cloud")
            self.apply(device,keys)
            self.notify(device.id,None)

    def policy(self,did):
        item=self.entry.options.get(CONF_DEVICE_OPTIONS,{}).get(did,{})
        try:mode=Mode(item.get(CONF_MODE,"local_first"))
        except ValueError:mode=Mode.LOCAL_FIRST
        return Policy(mode,self.entry.options.get(CONF_CLOUD_FALLBACK,True),self.entry.options.get(CONF_INCLUDE_CLOUD_ONLY,False))

    def explicit_target(self,device):
        cfg=self.entry.options.get(CONF_DEVICE_OPTIONS,{}).get(device.id,{})
        try:return Target(cfg[CONF_LOCAL_HOST],cfg[CONF_PROTOCOL])
        except (KeyError,ValueError,TypeError):return None

    def effective_strategy(self,device):
        if getattr(device,"support_local",False):
            return getattr(device,"local_strategy",{})
        # A known profile is allowed only after a matching explicit LAN
        # endpoint is configured; cloud-only flags alone never trigger a probe.
        if self.explicit_target(device):
            return explicit_profile(device)
        return {}

    def local_key(self,device):
        key=getattr(device,"local_key",None)
        if isinstance(key,str) and len(key)==16:return key
        target=self.explicit_target(device)
        if not target or not explicit_profile(device):return None
        # Reuse an explicitly matching, existing LocalTuya device configuration
        # without exporting its key, changing it, or enabling the integration.
        for entry in self.hass.config_entries.async_entries("localtuya"):
            data=entry.data.get("devices",{}).get(device.id,{})
            if data.get("host")==target.host and str(data.get("protocol_version"))==target.protocol:
                key=data.get("local_key")
                if isinstance(key,str) and len(key)==16:return key
        return None

    def local_capable(self,device):
        key=self.local_key(device)
        return bool(self.effective_strategy(device) and not getattr(device,"sub",False) and isinstance(key,str) and len(key)==16)

    def local_camera_entity(self,did):
        cfg=self.entry.options.get(CONF_DEVICE_OPTIONS,{}).get(did,{})
        source=cfg.get("local_camera_entity")
        if not source or self.policy(did).mode==Mode.CLOUD_ONLY:return None
        from homeassistant.helpers import entity_registry as er
        entry=er.async_get(self.hass).async_get(source)
        return source if entry and entry.platform=="onvif" and source.startswith("camera.") else None

    def reserved_local_ids(self):
        """Explicitly selected offline LAN identities, never cloud-only."""
        return {did for did,cfg in self.entry.options.get(CONF_DEVICE_OPTIONS,{}).items()
                if cfg.get(CONF_RESERVE_LOCAL) is True and cfg.get(CONF_MODE)==Mode.LOCAL_ONLY and did not in self.ignored_devices}

    def reserved_local(self,device):
        return device.id in self.reserved_local_ids() and self.local_capable(device)

    def visible(self,device):
        if device.id in self.ignored_devices:return False
        if getattr(device,"category",None) in ("sp","dghsxj","cdsxj") and (self.internal_camera(device.id) or self.local_camera_entity(device.id)):
            return True
        # Cloud accounts can span multiple homes. A local-capable model is
        # not evidence that this instance has ever reached that physical device.
        policy=self.policy(device.id)
        return self.reserved_local(device) or (policy.include(local_capable=device.id in self.verified_targets,cloud_capable=True) and (policy.mode!=Mode.CLOUD_ONLY or policy.include_cloud_only))

    def notify(self,did,keys):
        if not self.stopped:async_dispatcher_send(self.hass,f"{TUYA_HA_SIGNAL_UPDATE_ENTITY}_{did}",keys,None)

    def ingest_cloud(self,device,values,notify=True):
        if self.stopped:return
        state=self.states.setdefault(device.id,HybridState());now=time.monotonic()
        for code,value in values.items():state.observe("cloud",code,value,now)
        self.apply(device,values.keys())
        if notify:self.notify(device.id,list(values))

    def observe_local(self,device,values):
        if self.stopped or device.id in self.ignored_devices:return
        state=self.states.setdefault(device.id,HybridState());now=time.monotonic()
        if "basic_private" in values and device.status.get("basic_private")!=values["basic_private"]:
            self.onvif_streams.pop(device.id,None)
        for code,value in values.items():state.observe("local",code,value,now)
        self.apply(device,values.keys())
        if values:self.mark_verified(device)
        self.notify(device.id,list(values))

    def invalidate_local(self,device):
        state=self.states.setdefault(device.id,HybridState())
        keys=state.invalidate("local");self.apply(device,keys)
        if keys:self.notify(device.id,keys)
    def invalidate_local_fields(self,device,codes):
        state=self.states.setdefault(device.id,HybridState())
        keys=state.invalidate("local",codes);self.apply(device,keys)
        if keys:self.notify(device.id,keys)
    def cloud_state_allowed(self,device):
        p=self.policy(device.id)
        if not getattr(self.manager,"cloud_ready",True):return False
        return p.mode==Mode.CLOUD_ONLY or p.mode==Mode.LOCAL_FIRST and (p.cloud_fallback or (device.id not in self.verified_targets and p.include_cloud_only))
    def apply(self,device,keys):
        state=self.states.setdefault(device.id,HybridState());now=time.monotonic()
        policy=self.policy(device.id)
        for code in keys:
            obs=state.get(code,now,local_ttl=0 if policy.mode==Mode.CLOUD_ONLY else 60,cloud_allowed=self.cloud_state_allowed(device))
            if obs:device.status[code]=obs.value
            else:device.status.pop(code,None)

    def available(self,device):
        if self.stopped or device.id in self.ignored_devices:return False
        policy=self.policy(device.id);session=self.sessions.get(device.id)
        local=bool(session and session.last_read and time.monotonic()-session.last_read<60)
        cloud=bool(getattr(device,"online",False))
        if policy.mode==Mode.LOCAL_ONLY:return local
        if policy.mode==Mode.CLOUD_ONLY:return cloud
        return local or (self.cloud_state_allowed(device) and cloud)

    def discovered(self,packet):
        if self.stopped or not isinstance(packet,dict):return
        did=packet.get("gwId")
        if did in self.ignored_devices:return
        device=self.manager.device_map.get(did)
        if not device:return
        # A camera may deliberately lack native's support_local flag. Record
        # exact-device broadcast evidence for the guided ONVIF setup without
        # probing an existing camera's credentials or opening a second session.
        if not self.local_capable(device) and not supports_provisioning(device):return
        try:target=Target(packet.get("ip"),str(packet.get("version")))
        except ValueError:return
        if did in self.entry.options.get(CONF_DEVICE_OPTIONS,{}) and self.entry.options[CONF_DEVICE_OPTIONS][did].get(CONF_LOCAL_HOST):return
        if self.targets.get(did)!=target:
            self.targets[did]=target

    async def start(self):
        self.discovery=TuyaDiscovery(self.discovered)
        try:await self.discovery.start()
        except (OSError,RuntimeError):
            self.discovery.close();self.discovery=None
            _LOGGER.warning("Local Tuya passive discovery unavailable; manual hosts and cloud policy remain usable")
    def start_polling(self):
        self.poller=self.hass.async_create_background_task(self.poll_loop(),"tuya_hybrid_poll")

    async def session(self,device):
        if device.id in self.ignored_devices:return None
        target=self.targets.get(device.id)
        if not target or not self.local_capable(device) or self.policy(device.id).mode==Mode.CLOUD_ONLY:return None
        current=self.sessions.get(device.id)
        if current and current.target!=target:
            await current.close();self.sessions.pop(device.id,None);current=None
        if current is None:
            current=Session(self,device,target);self.sessions[device.id]=current
        return current

    async def poll_loop(self):
        while not self.stopped:
            # Advertise on each enabled private LAN only; no key guessing or
            # TCP scans. 7000 broadcasts supplement passive 6666/6667.
            if self.discovery and time.monotonic()-self.last_discovery>60:
                self.last_discovery=time.monotonic()
                from homeassistant.components import network
                try:
                    adapters=await network.async_get_adapters(self.hass)
                    await self.discovery.request_info(adapters)
                except (OSError,RuntimeError):
                    _LOGGER.debug("Tuya active LAN discovery failed")
            # Sequential bounded polls; no broad subnet scanning.
            for did in tuple(self.targets):
                if self.stopped:break
                device=self.manager.device_map.get(did)
                if device and self.local_capable(device) and self.policy(did).mode!=Mode.CLOUD_ONLY:
                    session=await self.session(device)
                    if session:await session.poll()
            await asyncio.sleep(20)

    async def send(self,device,commands):
        lock=self.locks.setdefault(device.id,asyncio.Lock())
        async with lock:
            policy=self.policy(device.id)
            sess=await self.session(device)
            if sess:
                async with sess.lock:await sess.ensure()
            async def local_send(values):
                if not sess:return Receipt("local",Delivery.NOT_SENT,"No verified local target")
                return await sess.send(values)
            cloud=NativeCloudSender(device.id,self.manager.send_commands,self.hass.async_add_executor_job,lambda:bool(getattr(device,"online",False) and getattr(self.manager,"cloud_ready",True)))
            router=Router(policy,sess.mapping.bindings if sess and sess.mapping else (),local_send,cloud,set(device.function))
            receipt=await router.send([Command(x["code"],x["value"]) for x in commands],local_capable=device.id in self.verified_targets,cloud_capable=bool(getattr(device,"online",False) and getattr(self.manager,"cloud_ready",True)))
            # Session.send already performed the delayed authenticated
            # readbacks for an uncertain local write. If routing definitely
            # did not send, or the cloud provided no receipt, refresh local
            # state when that route exists; otherwise let the native push
            # events settle. Never turn a refresh into a blind command retry.
            if receipt.delivery in (Delivery.UNKNOWN,Delivery.NOT_SENT) and not receipt.readback_attempted:
                await asyncio.sleep(COMMAND_SETTLE_DELAY)
                if not self.stopped and sess:
                    await sess.poll()
            if receipt.delivery in (Delivery.UNKNOWN,Delivery.NOT_SENT):
                self.notify(device.id,None)
            return receipt

    async def close(self):
        self.stopped=True
        for did in self.states:
            async_dispatcher_send(self.hass,f"{TUYA_HA_SIGNAL_UPDATE_ENTITY}_{did}",None,None)
        if self.cache_binding and self.entry.options.get(CONF_OFFLINE_STARTUP,True) and self.verified_targets:
            try:await self.offline_store.async_save(self.cache_payload())
            except Exception:_LOGGER.warning("Could not save the private local restart catalogue")
        elif not self.entry.options.get(CONF_OFFLINE_STARTUP,True):
            # Cancel any pending delayed writes when the user opts out.
            await self.offline_store.async_remove()
        if self.discovery:self.discovery.close()
        if self.reconnect_task:
            self.reconnect_task.cancel()
            self.reconnect_task=None
        if self.cleanup_task:
            self.cleanup_task()
            self.cleanup_task=None
        if self.poller:
            self.poller.cancel()
            try:await self.poller
            except asyncio.CancelledError:pass
        await asyncio.gather(*(s.close() for s in self.sessions.values()),return_exceptions=True)
        self.sessions.clear()
        self.onvif_streams.clear()
        self.onvif_credentials.clear()


class BorrowedManager:
    """An owned device snapshot over a live official account, without copied tokens."""
    def __init__(self, raw, source, cached=None):
        self.raw=raw
        self.source=source
        self.device_map={did:deepcopy(device) for did,device in list(raw.device_map.items())} if raw is not None else dict(cached or {})
        self.mq=None
    @property
    def cloud_ready(self):return self.raw is not None and self.source.state.value=="loaded"
    def refresh_mq(self):pass
    def add_device_listener(self,listener):
        if self.raw is not None:self.raw.add_device_listener(listener)
    def remove_device_listener(self,listener):
        if self.raw is None:return
        try:self.raw.remove_device_listener(listener)
        except KeyError:pass
    def send_commands(self,did,commands):
        if not self.cloud_ready:raise RuntimeError("Native account is unavailable")
        return self.raw.send_commands(did,commands)
    def get_device_stream_allocate(self,did,stream_type):
        if not self.cloud_ready:return None
        return self.raw.get_device_stream_allocate(did,stream_type)

class HybridManager:
    """Preserve native entity manager interface, filter cloud-only by policy."""
    def __init__(self,manager,runtime):self.raw=manager;self.runtime=runtime
    @property
    def device_map(self):return {k:v for k,v in self.raw.device_map.items() if self.runtime.visible(v)}
    def __getattr__(self,key):return getattr(self.raw,key)
    def get_device_stream_allocate(self,did,stream_type):
        # Only the native camera video path calls this, never implicit cloud
        # allocation while discovery or DP control is running.
        cfg=self.runtime.entry.options.get(CONF_DEVICE_OPTIONS,{}).get(did,{})
        local=cfg.get("local_stream")
        if local and self.runtime.policy(did).mode!=Mode.CLOUD_ONLY:return local
        if not self.runtime.entry.options.get(CONF_CLOUD_VIDEO,False):return None
        if self.runtime.policy(did).mode==Mode.LOCAL_ONLY:return None
        return self.raw.get_device_stream_allocate(did,stream_type)
