"""Actual HA Core 2026.12.3 synthetic smoke; no credentials/network."""
import asyncio
import json
import logging
from pathlib import Path
from types import MappingProxyType, SimpleNamespace
from unittest.mock import patch
from homeassistant.core import HomeAssistant
from homeassistant import bootstrap,loader
from homeassistant.config_entries import ConfigEntry,ConfigEntryState
from homeassistant.helpers import entity_registry as er
from tuya_sharing import CustomerDevice,DeviceFunction,DeviceStatusRange
from custom_components.tuya_hybrid import coordinator,local_runtime,config_flow
from tuya_device_handlers.devices import register_tuya_quirks

def synthetic_device():
    types={"switch_led":("Boolean",{}),"bright_value":("Integer",{"min":10,"max":1000,"step":1,"scale":0})}
    function={k:DeviceFunction(code=k,type=t,values=json.dumps(s)) for k,(t,s) in types.items()}
    status_range={k:DeviceStatusRange(code=k,type=t,values=json.dumps(s)) for k,(t,s) in types.items()}
    strategy={n:{"status_code":k,"value_convert":"default","config_item":{"statusFormat":json.dumps({k:""}),"valueType":t,"valueDesc":json.dumps(s),"enumMappingMap":{}}} for n,(k,(t,s)) in enumerate(types.items(),20)}
    return CustomerDevice(id="fixture-device",name="Synthetic Tuya Light",product_id="fixture-product",product_name="Synthetic model",category="dd",online=True,local_key="1234567890123456",sub=False,support_local=True,local_strategy=strategy,function=function,status_range=status_range,status={"switch_led":False,"bright_value":500},uuid="fixture",icon="",ip="",asset_id="",set_up=False)

def device_fixture(did,name,category,types,values):
    function={k:DeviceFunction(code=k,type=t,values=json.dumps(r)) for k,(dp,t,r,w) in types.items() if w}
    sr={k:DeviceStatusRange(code=k,type=t,values=json.dumps(r)) for k,(dp,t,r,w) in types.items()}
    strategy={dp:{"status_code":k,"value_convert":"default","config_item":{"statusFormat":json.dumps({k:"$"}),"valueType":t,"valueDesc":json.dumps(r),"enumMappingMap":{}}} for k,(dp,t,r,w) in types.items()}
    return CustomerDevice(id=did,name=name,product_id="synthetic-"+category,product_name="Synthetic model",category=category,online=True,local_key="1234567890123456",sub=False,support_local=True,local_strategy=strategy,function=function,status_range=sr,status=values,uuid=did,icon="",ip="",asset_id="",set_up=False)

class Manager:
    def __init__(self):
        self.device_map={"fixture-device":synthetic_device()}
        cloud=synthetic_device();cloud.id="cloud-fixture";cloud.name="Cloud-only test";cloud.support_local=False;cloud.local_key=None;cloud.local_strategy={}
        self.device_map[cloud.id]=cloud
        plug=device_fixture("fixture-plug","Fixture Plug","cz",{"switch_1":(1,"Boolean",{},True),"cur_current":(2,"Integer",{"min":0,"max":20000,"step":1,"scale":0,"unit":"mA"},False)},{"switch_1":False,"cur_current":0})
        ac=device_fixture("fixture-ac","Fixture AC","kt",{
            "switch":(1,"Boolean",{},True),
            "temp_set":(2,"Integer",{"unit":"℃","min":15,"max":31,"scale":0,"step":1},True),
            "temp_current":(3,"Integer",{"unit":"℃","min":-20,"max":100,"scale":0,"step":1},False),
            "mode":(4,"Enum",{"range":["cold","wet","wind"]},True),
            "windspeed":(5,"Enum",{"range":["1","3"]},True)
        },{"switch":True,"temp_set":24,"temp_current":26,"mode":"cold","windspeed":"1"})
        remote=device_fixture("fixture-remote","Other site light","dd",{"switch_led":(20,"Boolean",{},True)},{"switch_led":False})
        camera=device_fixture("fixture-camera","Fixture Camera","sp",{
            "basic_private":(105,"Boolean",{},True),"motion_switch":(134,"Boolean",{},True)
        },{"basic_private":False,"motion_switch":True})
        camera.product_id="4ytpmbeshyoy9rkr";camera.support_local=False;camera.local_strategy={};camera.local_key=None
        reserved=device_fixture("fixture-reserve","Explicit offline LAN light","dd",{"switch_led":(20,"Boolean",{},True)},{"switch_led":False})
        for device in (plug,ac,remote,camera,reserved):self.device_map[device.id]=device
        self.mq=None;self.cloud_calls=[];self.listeners=set()
    def refresh_mq(self):pass
    def add_device_listener(self,listener):self.listeners.add(listener)
    def remove_device_listener(self,listener):self.listeners.discard(listener)
    def send_commands(self,did,commands):self.cloud_calls.append((did,commands));return None

class FakeProtocol:
    is_connected=True
    def __init__(self,values=None):self.values=values or {"20":False,"21":500};self.calls=[]
    def add_dps_to_request(self,ids):pass
    async def status(self):return self.values.copy()
    async def status_fresh(self):return self.values.copy()
    async def set_dps(self,values):self.calls.append(values.copy());self.values.update(values);return True
    async def close(self):self.is_connected=False

class CameraProtocol(FakeProtocol):
    def __init__(self):
        super().__init__({"105":False,"134":True,"237":False,"238":False})
        self.rotate_fail=False
    async def set_dps(self,values):
        self.calls.append({k:"redacted" if k=="239" else v for k,v in values.items()})
        if "239" in values:
            payload=json.loads(values["239"])
            assert set(payload)=={"oldpwd","newpwd"}
            if self.rotate_fail:return {"dps":{"239":'{"res":"failed","errcode":1}'}}
            self.values["238"]=True
            return {"dps":{"239":'{"res":"ok"}'}}
        self.values.update(values);return True

async def main():
    from custom_components.tuya_hybrid.wire.discovery import discovery_endpoints, discovery_packet, decrypt_udp
    packet=discovery_packet("192.168.12.2")
    assert json.loads(decrypt_udp(packet))=={"from":"app","ip":"192.168.12.2"}
    adapters=[{"name":"end0","enabled":True,"ipv4":[{"address":"192.168.12.2","network_prefix":22}]},{"name":"tailscale0","enabled":True,"ipv4":[{"address":"100.64.1.2","network_prefix":32}]}]
    assert discovery_endpoints(adapters)==[("192.168.12.2","192.168.15.255")]
    print("Active discovery packet and local broadcast boundaries verified",flush=True)
    # PF006HA reports an action rather than a persistent feed setpoint at idle.
    feeder=device_fixture("fixture-feeder","Synthetic Feeder","cwwsq",{
        "manual_feed":(3,"Integer",{"min":1,"max":12,"step":1,"scale":0},True),
        "light":(17,"Boolean",{},True),
        "feed_state":(4,"Enum",{"range":["standby","feeding","done"]},False),
    },{"light":True,"feed_state":"standby"})
    feeder.product_id="u4tv6qzw8mvkmxrc"
    raw=local_runtime.derive_raw_schemas(feeder,{"17":True,"4":"standby"})
    mapping=local_runtime.build_strategy_map(support_local=True,local_strategy=feeder.local_strategy,raw_schemas=raw,functions=feeder.function,status_ranges=feeder.status_range)
    assert next(b for b in mapping.bindings if b.code=="manual_feed").raw(1)==1
    assert mapping.decode_status({"3":1})=={}
    print("Exact feeder manual action remains locally writable without fabricating readback",flush=True)

    from custom_components.tuya_hybrid.wire.pytuya import MessageDispatcher,CMDType
    from custom_components.tuya_hybrid.wire.pytuya.const import TuyaMessage
    observed=[]
    dispatcher=MessageDispatcher("synthetic",lambda msg,ack=False:observed.append((msg.cmd,ack)),3.5,b"1234567890123456")
    dispatcher.set_logger(logging.getLogger("synthetic"),"synthetic")
    task=asyncio.create_task(dispatcher.wait_for(dispatcher.CONTROL_ACK_SEQNO,CMDType.CONTROL_NEW,timeout=0.5))
    await asyncio.sleep(0)
    dispatcher._dispatch(TuyaMessage(31,CMDType.STATUS,0,b"{}",0,True))
    assert not task.done()
    dispatcher._dispatch(TuyaMessage(32,CMDType.CONTROL_NEW,0,b"",0,True))
    assert (await task).seqno==32
    assert observed==[(CMDType.STATUS,False),(CMDType.CONTROL_NEW,True)]
    print("3.5 independent sequence control acknowledgement verified without request replay",flush=True)
    # Exercise the real internal ONVIF discovery implementation, substituting
    # only the external SOAP camera client. No actual network or credentials.
    from custom_components.tuya_hybrid import internal_onvif
    from types import SimpleNamespace as NS
    class FakeMedia:
        async def GetProfiles(self):
            def profile(token,w,h,encoding):
                return NS(token=token,VideoEncoderConfiguration=NS(Encoding=encoding,Resolution=NS(Width=w,Height=h)))
            return [profile("small",640,480,"H264"),profile("big",1920,1080,"H264"),profile("unsupported",4000,2000,"H265")]
        def create_type(self,name):return NS()
        async def GetStreamUri(self,request):
            assert request.ProfileToken=="big" and request.StreamSetup["Transport"]["Protocol"]=="RTSP"
            return NS(Uri="rtsp://192.168.0.126:554/live/main")
    class FakeONVIF:
        closed=0
        address="http://192.168.0.126:835/onvif/media"
        def __init__(self,host,port,user,passwd,**kwargs):
            assert host=="192.168.0.126" and port==835 and user=="admin"
        async def update_xaddrs(self):pass
        def get_definition(self,name):return self.address,"wsdl","binding"
        async def create_media_service(self):return FakeMedia()
        async def close(self):FakeONVIF.closed+=1
    with patch.object(internal_onvif,"ONVIFCamera",FakeONVIF):
        c=internal_onvif.CameraCredentials("192.168.0.126",835,"admin","p@ss:/word")
        uri=await internal_onvif.discover_stream(c)
        assert uri=="rtsp://admin:p%40ss%3A%2Fword@192.168.0.126:554/live/main"
        assert "p@ss" not in repr(c)
        FakeONVIF.address="http://192.168.1.222/onvif/media"
        try:await internal_onvif.discover_stream(c)
        except ValueError:pass
        else:raise AssertionError("foreign ONVIF endpoint accepted")
        FakeONVIF.address="http://192.168.0.126:835/onvif/media"
        assert FakeONVIF.closed==2
        try:internal_onvif.local_rtsp_url("rtsp://192.168.1.222/live",c)
        except ValueError:pass
        else:raise AssertionError("foreign RTSP endpoint accepted")
    print("Internal ONVIF H264 profile selection, credential URL encoding, exact-host safeguards and client cleanup passed",flush=True)
    hass=HomeAssistant("/config");loader.async_setup(hass);hass.config.skip_pip=True
    manager=Manager();proto=FakeProtocol();plug=FakeProtocol({"1":False});ac=FakeProtocol({"1":True,"2":24,"3":26,"4":"cold","5":"1"});camera=CameraProtocol();reserved_proto=FakeProtocol({"20":False})
    def initialize(listener):
        register_tuya_quirks()
        listener.manager=manager
    async def connect(*args,**kwargs):
        connection={"192.168.0.123":proto,"192.168.0.124":plug,"192.168.0.125":ac,"192.168.0.126":camera,"192.168.0.127":reserved_proto}[args[0]]
        connection.is_connected=True
        return connection
    async def discovery_start(self):
        for did,ip in (("fixture-device","192.168.0.123"),("fixture-plug","192.168.0.124"),("fixture-ac","192.168.0.125"),("fixture-camera","192.168.0.126")):
            self.device_found({"gwId":did,"ip":ip,"version":"3.4" if did=="fixture-camera" else "3.3"})
    def discovery_close(self):pass
    class FakeLogin:
        def qr_code(self,*args):return {"success":True,"result":{"qrcode":"synthetic-test-qr"}}
        def login_result(self,*args):return True,{"t":0,"uid":"synthetic-user","expire_time":123456,"access_token":"synthetic","refresh_token":"synthetic","terminal_id":"fixture-terminal","endpoint":"https://example.invalid","username":"Synthetic hybrid"}
    with patch.object(config_flow,"LoginControl",FakeLogin),patch.object(coordinator.DeviceListener,"initialize",initialize),patch.object(local_runtime.pytuya,"connect",connect),patch.object(local_runtime.TuyaDiscovery,"start",discovery_start),patch.object(local_runtime.TuyaDiscovery,"close",discovery_close):
        assert await bootstrap.async_from_config_dict({"homeassistant":{},"ffmpeg":{}},hass)
        flow=await hass.config_entries.flow.async_init("tuya_hybrid",context={"source":"user"})
        assert flow["step_id"]=="user"
        flow=await hass.config_entries.flow.async_configure(flow["flow_id"],{"user_code":"synthetic-code"})
        assert flow["step_id"]=="scan"
        flow=await hass.config_entries.flow.async_configure(flow["flow_id"],{})
        assert flow["type"]=="create_entry"
        entry=flow["result"]
        print("Native user-code and QR flow completed against synthetic login",flush=True)
        await asyncio.sleep(0.2)
        await hass.async_block_till_done()
        print("HA entry state:",entry.state,flush=True)
        assert entry.state.value=="loaded"
        registry=er.async_get(hass);entries=er.async_entries_for_config_entry(registry,entry.entry_id)
        lights=[e.entity_id for e in entries if e.entity_id.startswith("light.")]
        print("Synthetic native entities:",len(entries),lights,flush=True)
        assert lights and not any("cloud-fixture" in e.unique_id or "fixture-remote" in e.unique_id for e in entries)
        from homeassistant.helpers import device_registry as dr
        from custom_components.tuya_hybrid import prune_stale_registry
        dreg=dr.async_get(hass)
        stale=dreg.async_get_or_create(config_entry_id=entry.entry_id,identifiers={("tuya_hybrid","fixture-remote")},name="Previously imported remote")
        registry.async_get_or_create("light","tuya_hybrid","fixture-remote-auto",config_entry=entry,device_id=stale.id,suggested_object_id="remote_trial")
        # 2026.12's default automatic alias is a computed-name sentinel,
        # not a user-defined string alias.
        remote_entry=registry.async_get("light.remote_trial")
        assert not any(isinstance(a,str) and a for a in remote_entry.aliases)
        runtime=entry.runtime_data.manager.runtime
        prune_stale_registry(hass,entry,entry.runtime_data.manager,runtime)
        assert dreg.async_get(stale.id) is None and runtime.prune_removed==1
        assert dreg.async_get_device_by_identifier(("tuya_hybrid","fixture-device"),entry.entry_id) is not None
        print("Stale remote trial record pruned; verified local device preserved",flush=True)
        await hass.services.async_call("light","turn_on",{"entity_id":lights[0],"brightness":180},blocking=True)
        await hass.async_block_till_done()
        print("Local batch count:",len(proto.calls),"cloud calls:",len(manager.cloud_calls),flush=True)
        assert len(proto.calls)==1 and proto.calls[0].get("20") is True and not manager.cloud_calls
        assert hass.states.get(lights[0]).state=="on"
        switches=[e.entity_id for e in entries if e.entity_id.startswith("switch.")]
        climates=[e.entity_id for e in entries if e.entity_id.startswith("climate.")]
        assert switches and climates
        await hass.services.async_call("switch","turn_on",{"entity_id":switches[0]},blocking=True)
        await hass.services.async_call("climate","set_temperature",{"entity_id":climates[0],"temperature":25},blocking=True)
        await hass.async_block_till_done()
        assert plug.calls==[{"1":True}] and ac.calls==[{"2":25}] and not manager.cloud_calls
        assert hass.states.get(switches[0]).state=="on"
        assert hass.states.get(climates[0]).attributes["temperature"]==25
        assert hass.states.get(climates[0]).attributes["current_temperature"]==26
        print("Native plug relay and AC setpoint/current temperature verified locally",flush=True)
        # Actual HA service entry point: missing ACK, delayed device update,
        # dropped write, and definite pre-send failure. State must stay real,
        # no popup exception or duplicate write, no uncertain cloud replay.
        initial_calls=len(plug.calls)
        read_count=0
        pending={}
        async def slow_write(values):
            plug.calls.append(values.copy());pending.update(values)
            raise TimeoutError("synthetic lost ACK")
        async def slow_read():
            nonlocal read_count
            read_count+=1
            if read_count==2:plug.values.update(pending)
            return plug.values.copy()
        with patch.object(local_runtime,"COMMAND_SETTLE_DELAY",.05),patch.object(plug,"set_dps",slow_write),patch.object(plug,"status_fresh",slow_read):
            await hass.services.async_call("switch","turn_off",{"entity_id":switches[0]},blocking=True)
            await hass.async_block_till_done()
        assert read_count==2 and len(plug.calls)==initial_calls+1 and not manager.cloud_calls
        assert hass.states.get(switches[0]).state=="off"
        async def dropped_write(values):
            plug.calls.append(values.copy())
            raise TimeoutError("synthetic dropped write")
        with patch.object(local_runtime,"COMMAND_SETTLE_DELAY",.05),patch.object(plug,"set_dps",dropped_write):
            await hass.services.async_call("switch","turn_on",{"entity_id":switches[0]},blocking=True)
            await hass.async_block_till_done()
        assert len(plug.calls)==initial_calls+2 and not manager.cloud_calls
        assert hass.states.get(switches[0]).state=="off"
        # Ordinary ACK with a delayed status also gets a second observation.
        read_count=0;pending.clear()
        async def accepted_slowly(values):
            plug.calls.append(values.copy());pending.update(values);return True
        with patch.object(local_runtime,"COMMAND_SETTLE_DELAY",.05),patch.object(plug,"set_dps",accepted_slowly),patch.object(plug,"status_fresh",slow_read):
            await hass.services.async_call("switch","turn_on",{"entity_id":switches[0]},blocking=True)
            await hass.async_block_till_done()
        assert read_count==2 and len(plug.calls)==initial_calls+3 and not manager.cloud_calls
        assert hass.states.get(switches[0]).state=="on"
        print("Missing ACK, late state, and dropped write: bounded fresh reads, no error popup or replay; truthful HA state",flush=True)
        # Read-only datapoints not included in the first authenticated packet
        # may arrive later. Learn them without reconnect or any DP write, and
        # discard a mismatched raw type instead of manufacturing state.
        session=runtime.sessions["fixture-plug"]
        assert 2 not in session.mapping.decoders
        plug.values["2"]=321
        await session.poll();await hass.async_block_till_done()
        assert session.mapping.decoders[2][0]=="cur_current"
        assert session.device.status["cur_current"]==321
        assert not any("2" in packet for packet in plug.calls)
        plug.values["2"]="invalid"
        # Cloud fallback is enabled in this fixture; the local observation
        # must vanish and any allowed cloud value may remain.
        await session.poll()
        assert 2 not in session.mapping.decoders
        assert session.device.status.get("cur_current")!=321
        plug.values["2"]=456
        session.status_updated({"2":456})
        assert session.device.status["cur_current"]==456
        print("Late authenticated read-only DP expands live mapping; type mismatch invalidates and later valid report recovers",flush=True)


        # Remote / local target absence: cloud-only fallback before sending a local batch.
        runtime=entry.runtime_data.manager.runtime
        runtime.targets.clear()
        result=await runtime.send(manager.device_map["fixture-device"],[{"code":"switch_led","value":False}])
        assert result.transport=="cloud" and len(manager.cloud_calls)==1
        print("Cloud fallback sent exactly once; SDK receipt:",result.delivery,flush=True)
        flow=await hass.config_entries.options.async_init(entry.entry_id)
        assert flow["step_id"]=="init"
        flow=await hass.config_entries.options.async_configure(flow["flow_id"],{"next_step_id":"general"})
        assert flow["step_id"]=="general"
        print("Transport options menu and form verified",flush=True)
        assert await hass.config_entries.async_unload(entry.entry_id)
        await hass.async_block_till_done()
        print("HA native entity / local-control / fallback / unload smoke passed",flush=True)
        # Standalone QR account also starts from only persisted, verified LAN
        # identities when the network is down. The retry is background-only.
        from homeassistant.exceptions import ConfigEntryNotReady
        recovery={"ready":False,"attempts":0}
        def temporarily_offline(candidate):
            recovery["attempts"]+=1
            if not recovery["ready"]:raise ConfigEntryNotReady("synthetic cloud unreachable")
            initialize(candidate)
        from custom_components import tuya_hybrid as hybrid_component
        for p in (proto,plug,ac,camera):p.is_connected=True
        with patch.object(coordinator.DeviceListener,"initialize",temporarily_offline),patch.object(hybrid_component,"CLOUD_RECONNECT_DELAY",0.6):
            assert await hass.config_entries.async_setup(entry.entry_id)
            await asyncio.sleep(.3);await hass.async_block_till_done()
            off=entry.runtime_data.manager.runtime
            assert not off.manager.cloud_ready and off.cloud_reconnect_error=="unreachable"
            assert off.available(off.manager.device_map["fixture-device"])
            assert (await off.send(off.manager.device_map["fixture-device"],[{"code":"switch_led","value":False}])).transport=="local"
            recovery["ready"]=True
            await asyncio.sleep(1.1);await hass.async_block_till_done()
            assert recovery["attempts"]>=3 and entry.runtime_data.manager.runtime is not off
            assert getattr(entry.runtime_data.manager.runtime.manager,"cloud_ready",True)
            assert await hass.config_entries.async_unload(entry.entry_id)
            print("Standalone QR account offline restart and background cloud recovery verified",flush=True)
        # A loaded native integration is represented by its actual SDK interface.
        # No credentials are copied or added. Local entity writes must not mutate
        # the original SDK's live status dictionary.
        source_callbacks=[]
        def source_listener(fn):
            source_callbacks.append(fn)
            return lambda:source_callbacks.remove(fn) if fn in source_callbacks else None
        source=SimpleNamespace(entry_id="native-fixture",domain="tuya",title="Native fixture",data={"token_info":{"uid":"synthetic-account","t":1,"expire_time":123456,"access_token":"synthetic-native","refresh_token":"synthetic-refresh"},"user_code":"synthetic-code","terminal_id":"synthetic-terminal","endpoint":"https://example.invalid"},
            disabled_by=None,state=SimpleNamespace(value="loaded"), runtime_data=SimpleNamespace(manager=manager),
            async_on_state_change=source_listener)
        def onvif_entry(entry_id,host,password):
            return ConfigEntry(domain="onvif",entry_id=entry_id,title="Synthetic camera",data={"host":host,"port":835,"username":"admin","password":password},options={},source="user",unique_id=entry_id,version=1,minor_version=1,discovery_keys=MappingProxyType({}),subentries_data=None,state=ConfigEntryState.LOADED)
        native_onvif=onvif_entry("onvif-fixture-local","192.168.0.126","SyntheticExisting927")
        remote_onvif=onvif_entry("onvif-fixture-remote","192.168.1.126","SyntheticOther928")
        get_entries=hass.config_entries.async_entries
        get_entry=hass.config_entries.async_get_entry
        def entries(domain=None,*args,**kwargs):
            if domain=="tuya":return [source]
            if domain=="onvif":return [native_onvif,remote_onvif]
            if domain=="localtuya":return [SimpleNamespace(data={"devices":{"fixture-camera":{"host":"192.168.0.126","protocol_version":"3.4","local_key":"1234567890123456"}}})]
            return get_entries(domain,*args,**kwargs)
        def one_entry(entry_id):
            return {source.entry_id:source,native_onvif.entry_id:native_onvif,remote_onvif.entry_id:remote_onvif}.get(entry_id) or get_entry(entry_id)
        proto.is_connected=True;proto.values={"20":False,"21":500};proto.calls.clear()
        with patch.object(hass.config_entries,"async_entries",side_effect=entries),patch.object(hass.config_entries,"async_get_entry",side_effect=one_entry):
            flow=await hass.config_entries.flow.async_init("tuya_hybrid",context={"source":"user"})
            assert flow["type"]=="menu"
            flow=await hass.config_entries.flow.async_configure(flow["flow_id"],{"next_step_id":"existing_account"})
            assert flow["step_id"]=="existing_account"
            flow=await hass.config_entries.flow.async_configure(flow["flow_id"],{"native_entry":source.entry_id})
            assert flow["type"]=="create_entry"
            borrowed=flow["result"]
            await asyncio.sleep(0.2)
            await hass.async_block_till_done()
            assert borrowed.state.value=="loaded"
            assert dict(borrowed.data)=={"native_entry":source.entry_id}
            own=borrowed.runtime_data.manager.device_map["fixture-device"]
            original=manager.device_map["fixture-device"]
            assert own is not original and own.status is not original.status
            old=original.status.copy()
            result=await borrowed.runtime_data.manager.runtime.send(own,[{"code":"switch_led","value":True}])
            assert result.transport=="local" and original.status==old
            assert len(manager.listeners)==1
            listener=next(iter(manager.listeners))
            await asyncio.to_thread(listener.update_device,original,["switch_led"])
            await hass.async_block_till_done()
            assert own.status["switch_led"] is True and original.status==old
            runtime=borrowed.runtime_data.manager.runtime
            assert "fixture-remote" not in borrowed.runtime_data.manager.device_map
            assert "fixture-camera" not in borrowed.runtime_data.manager.device_map
            assert runtime.targets["fixture-camera"].host=="192.168.0.126"
            # Configured camera endpoint must match the exact existing LocalTuya
            # ID/address/protocol, never just a similar name.
            flow=await hass.config_entries.options.async_init(borrowed.entry_id)
            flow=await hass.config_entries.options.async_configure(flow["flow_id"],{"next_step_id":"device"})
            flow=await hass.config_entries.options.async_configure(flow["flow_id"],{"device_id":"fixture-camera"})
            assert flow["step_id"]=="camera_menu"
            flow=await hass.config_entries.options.async_configure(flow["flow_id"],{"next_step_id":"local_endpoint"})
            flow=await hass.config_entries.options.async_configure(flow["flow_id"],{"host":"192.168.0.126","protocol":"3.4","transport_mode":"local_only","local_stream":"","local_camera_entity":""})
            assert flow["type"]=="create_entry"
            await asyncio.sleep(0.4);await hass.async_block_till_done()
            runtime=borrowed.runtime_data.manager.runtime
            cam=runtime.manager.device_map["fixture-camera"]
            assert runtime.local_capable(cam) and runtime.local_key(cam)=="1234567890123456"
            assert "fixture-camera" in runtime.verified_targets and cam.status["basic_private"] is False
            assert not camera.calls
            print("Exact camera product profile and borrowed existing endpoint: local reads, no writes",flush=True)
            sess=runtime.sessions["fixture-camera"]
            assert sess.onvif_provisioning_available()
            camera.rotate_fail=True
            assert (await sess.provision_onvif("old","SyntheticSecurePass927")).value=="incorrect_current_password"
            assert camera.values["237"] is False and sess.onvif_rollback_verified is True
            assert camera.calls==[{"237":True},{"239":"redacted"},{"237":False}]
            camera.calls.clear();camera.rotate_fail=False
            assert (await sess.provision_onvif("old","SyntheticSecurePass927")).value=="changed"
            assert camera.values["237"] is True and camera.values["238"] is True
            assert camera.calls==[{"237":True},{"239":"redacted"}] and "239" not in sess.raw
            print("Secure ONVIF enable/rotate fixture, rejection rollback and credential redaction verified",flush=True)
            # Exercise the actual HA OptionsFlow entry point for exact host
            # discovery, explicit credential view, and confirmed provisioning.
            from custom_components.tuya_hybrid import onvif_wizard
            from unittest.mock import AsyncMock
            record=logging.LogRecord("homeassistant.components.onvif.config_flow",logging.DEBUG,"fixture",0,"Fetching profiles from ONVIF device %s",("SyntheticHiddenPassword927",),None)
            onvif_wizard._CredentialLogGuard().filter(record)
            assert "SyntheticHiddenPassword927" not in record.getMessage()
            from homeassistant.helpers import entity_registry as er2
            registry=er2.async_get(hass)
            local=registry.async_get_or_create("camera","onvif","local-native-profile",config_entry=native_onvif,suggested_object_id="fixture_local_profile")
            remote=registry.async_get_or_create("camera","onvif","remote-native-profile",config_entry=remote_onvif,suggested_object_id="fixture_remote_profile")
            hass.states.async_set(local.entity_id,"idle",{"friendly_name":"Fixture local ONVIF"})
            hass.states.async_set(remote.entity_id,"idle",{"friendly_name":"Fixture remote ONVIF"})
            assert onvif_wizard.matching_cameras(hass,"192.168.0.126")==[(local.entity_id,"Fixture local ONVIF")]
            assert onvif_wizard.bound_entry(hass,"192.168.0.126",remote.entity_id) is None
            assert len(onvif_wizard.generate_password())==20 and onvif_wizard.generate_password()!=onvif_wizard.generate_password()
            async def camera_menu():
                f=await hass.config_entries.options.async_init(borrowed.entry_id)
                f=await hass.config_entries.options.async_configure(f["flow_id"],{"next_step_id":"device"})
                return await hass.config_entries.options.async_configure(f["flow_id"],{"device_id":"fixture-camera"})
            f=await camera_menu()
            f=await hass.config_entries.options.async_configure(f["flow_id"],{"next_step_id":"find_onvif"})
            assert f["step_id"]=="find_onvif"
            f=await hass.config_entries.options.async_configure(f["flow_id"],{"host":"192.168.0.126"})
            assert f["step_id"]=="onvif_select"
            from homeassistant.components import ffmpeg
            from homeassistant.components.camera import async_get_stream_source
            with patch.object(internal_onvif,"ONVIFCamera",FakeONVIF),patch.object(ffmpeg,"async_get_image",AsyncMock(return_value=b"\xff\xd8syntheticjpeg\xff\xd9")):
                f=await hass.config_entries.options.async_configure(f["flow_id"],{"local_camera_entity":local.entity_id})
            assert f["type"]=="create_entry"
            await asyncio.sleep(0.4);await hass.async_block_till_done()
            assert not borrowed.options["device_options"]["fixture-camera"].get("local_camera_entity")
            assert "SyntheticExisting927" not in repr(dict(borrowed.options))
            runtime=borrowed.runtime_data.manager.runtime
            assert runtime.internal_camera("fixture-camera").password=="SyntheticExisting927"
            # Remove the legacy camera's HA state: Hybrid must obtain a stream
            # directly, without calling the native integration or its entity.
            hass.states.async_remove(local.entity_id)
            hybrid_camera=next(e.entity_id for e in er2.async_entries_for_config_entry(registry,borrowed.entry_id) if e.entity_id.startswith("camera."))
            with patch.object(internal_onvif,"ONVIFCamera",FakeONVIF):
                direct=await async_get_stream_source(hass,hybrid_camera)
            assert direct=="rtsp://admin:SyntheticExisting927@192.168.0.126:554/live/main"
            assert "SyntheticExisting927" not in repr(runtime.internal_camera("fixture-camera"))
            f=await camera_menu()
            f=await hass.config_entries.options.async_configure(f["flow_id"],{"next_step_id":"view_onvif_credentials"})
            assert f["step_id"]=="view_onvif_credentials"
            f=await hass.config_entries.options.async_configure(f["flow_id"],{})
            assert f["step_id"]=="camera_menu"
            f=await hass.config_entries.options.async_configure(f["flow_id"],{"next_step_id":"secure_onvif"})
            assert f["step_id"]=="secure_onvif"
            camera.calls.clear()
            creds={"username":"admin","port":835,"current_password":"SyntheticExisting927","new_password":"SyntheticSecurePass928","confirm":False}
            f=await hass.config_entries.options.async_configure(f["flow_id"],creds)
            assert f["step_id"]=="secure_onvif" and f["errors"]["base"]=="secure_confirm" and not camera.calls
            creds["confirm"]=True
            with patch.object(internal_onvif,"ONVIFCamera",FakeONVIF):
                f=await hass.config_entries.options.async_configure(f["flow_id"],creds)
                assert f["type"]=="create_entry" and camera.calls==[{"239":"redacted"}]
            assert not borrowed.options["device_options"]["fixture-camera"].get("local_camera_entity")
            assert "SyntheticSecurePass928" not in repr(dict(borrowed.options))
            print("ONVIF GUI exact-host adoption, independent direct stream, credential viewing, explicit rotation and private storage verified",flush=True)
            await asyncio.sleep(0.3);await hass.async_block_till_done()
            # A borrowed native account can temporarily unload/offline while
            # Hybrid's already verified local sessions remain operational.
            runtime=borrowed.runtime_data.manager.runtime
            assert runtime.internal_camera("fixture-camera").password=="SyntheticSecurePass928"
            owning_devices=borrowed.runtime_data.manager.device_map
            source.state.value="not_loaded"
            for fn in list(source_callbacks):fn()
            await hass.async_block_till_done()
            assert not runtime.stopped and not manager.listeners
            assert runtime.local_capable(owning_devices["fixture-device"])
            assert runtime.available(owning_devices["fixture-device"])
            assert (await runtime.send(owning_devices["fixture-device"],[{"code":"switch_led","value":True}])).transport=="local"
            # Unload saves a private catalogue (not cloud tokens, raw values,
            # camera passwords), then reload while the source is still offline.
            assert await hass.config_entries.async_unload(borrowed.entry_id)
            from homeassistant.helpers.storage import Store
            cached=await Store(hass,1,f"tuya_hybrid.{borrowed.entry_id}.verified_devices",private=True).async_load()
            from custom_components.tuya_hybrid.offline_catalogue import bound_catalogue,account_binding
            assert not bound_catalogue(cached,"different-account")
            assert bound_catalogue(cached,account_binding(source))
            assert "fixture-device" in cached["devices"] and "fixture-remote" not in cached["devices"]
            for record in cached["devices"].values():
                assert "status" not in record and "token_info" not in record and "password" not in record
            for p in (proto,plug,ac,camera):p.is_connected=True
            assert await hass.config_entries.async_setup(borrowed.entry_id)
            await asyncio.sleep(.4);await hass.async_block_till_done()
            off=borrowed.runtime_data.manager.runtime
            recovered=borrowed.runtime_data.manager.device_map["fixture-device"]
            assert not off.manager.cloud_ready and off.available(recovered) and not manager.listeners
            assert (await off.send(recovered,[{"code":"switch_led","value":False}])).transport=="local"
            source.state.value="loaded"
            for fn in list(source_callbacks):fn()
            await asyncio.sleep(.5);await hass.async_block_till_done()
            assert borrowed.runtime_data.manager.runtime.manager.cloud_ready
            assert len(manager.listeners)==1
            # Adopt the same existing login and disable native only after its
            # session unloads, preserving the exact config entry/registries.
            from custom_components.tuya_hybrid import account_ownership
            owned_manager=Manager()
            def initialize_owned(candidate):
                register_tuya_quirks()
                candidate.manager=owned_manager
                owned_manager.add_device_listener(candidate)
            native_changes=[]
            real_update=hass.config_entries.async_update_entry
            def native_update(candidate=None,**kwargs):
                if candidate is None:candidate=kwargs.pop("entry")
                if candidate is source:
                    if "data" in kwargs:source.data=kwargs["data"]
                    return True
                return real_update(candidate,**kwargs)
            async def native_disabled(eid,value):
                assert eid==source.entry_id
                if value is None:assert not owned_manager.listeners,"Hybrid must stop before native resumes"
                source.disabled_by=value
                source.state.value="loaded" if value is None else "not_loaded"
                native_changes.append(value is not None)
                for fn in list(source_callbacks):fn()
                return True
            # Losing the browser request must not leave a half-completed
            # account transfer; duplicate confirmation joins the same task.
            gate=asyncio.Event()
            async def simulate_ownership(*args):
                await gate.wait()
                return True
            with patch.object(account_ownership,"take_ownership",AsyncMock(side_effect=simulate_ownership)) as operation:
                a=asyncio.create_task(account_ownership.run_ownership_change(hass,borrowed,True))
                await asyncio.sleep(.01);a.cancel()
                try:await a
                except asyncio.CancelledError:pass
                assert not await account_ownership.run_ownership_change(hass,borrowed,False)
                b=asyncio.create_task(account_ownership.run_ownership_change(hass,borrowed,True))
                await asyncio.sleep(.01);gate.set()
                assert await b and operation.await_count==1
            print("Ownership survives disconnected UI and coalesces duplicate confirmation",flush=True)
            before_ids={e.unique_id:e.entity_id for e in er2.async_entries_for_config_entry(registry,borrowed.entry_id)}
            binding=borrowed.runtime_data.manager.runtime.cache_binding
            async def ownership(confirm=True):
                f=await hass.config_entries.options.async_init(borrowed.entry_id)
                f=await hass.config_entries.options.async_configure(f["flow_id"],{"next_step_id":"account_ownership"})
                assert f["step_id"] in ("take_ownership","return_ownership")
                return await hass.config_entries.options.async_configure(f["flow_id"],{"confirm":confirm})
            with patch.object(hass.config_entries,"async_set_disabled_by",side_effect=native_disabled),patch.object(hass.config_entries,"async_update_entry",side_effect=native_update),patch.object(coordinator.DeviceListener,"initialize",initialize_owned):
                # A failed independent readiness verification rolls back.
                with patch.object(account_ownership,"_verified",AsyncMock(return_value=False)):
                    f=await ownership()
                    assert f["step_id"]=="take_ownership" and f["errors"]["base"]=="ownership_failed"
                    hass.config_entries.options.async_abort(f["flow_id"])
                assert not source.disabled_by and borrowed.data.get("native_entry")==source.entry_id
                assert native_changes==[True,False] and not owned_manager.listeners
                f=await ownership(False)
                assert f["errors"]["base"]=="ownership_confirm" and native_changes==[True,False]
                f=await hass.config_entries.options.async_configure(f["flow_id"],{"confirm":True})
                assert f["type"]=="create_entry" and source.disabled_by and not manager.listeners
                assert "native_entry" not in borrowed.data and borrowed.data["shared_native_origin"]==source.entry_id
                rt=borrowed.runtime_data.manager.runtime
                assert rt.manager is owned_manager and rt.cache_binding==binding
                assert rt.internal_camera("fixture-camera").password=="SyntheticSecurePass928"
                assert {e.unique_id:e.entity_id for e in er2.async_entries_for_config_entry(registry,borrowed.entry_id)}==before_ids
                # Independent SDK rotation updates its own grant and the
                # disabled native entry; no options reload or LAN disconnect.
                rotated={**borrowed.data["token_info"],"t":2,"access_token":"synthetic-next","refresh_token":"synthetic-next-refresh"}
                await asyncio.to_thread(coordinator._TokenListener(hass,borrowed).update_token,rotated)
                await hass.async_block_till_done()
                assert borrowed.data["token_info"]==rotated and source.data["token_info"]==rotated
                assert borrowed.runtime_data.manager.runtime is rt
                # Reauthentication updates the same entry, preserves ownership
                # and rebinds neither the registry nor the account-local stores.
                class SameAccountLogin(FakeLogin):
                    def login_result(self,*args):
                        ok,info=super().login_result(*args)
                        return ok,{**info,"uid":"synthetic-account","t":3,"access_token":"synthetic-reauth","refresh_token":"synthetic-reauth-refresh"}
                with patch.object(config_flow,"LoginControl",SameAccountLogin):
                    authflow=await hass.config_entries.flow.async_init("tuya_hybrid",context={"source":"reauth","entry_id":borrowed.entry_id},data=dict(borrowed.data))
                    assert authflow["step_id"]=="reauth_confirm"
                    authflow=await hass.config_entries.flow.async_configure(authflow["flow_id"],{})
                    assert authflow["step_id"]=="scan"
                    authflow=await hass.config_entries.flow.async_configure(authflow["flow_id"],{})
                    assert authflow["type"]=="abort" and authflow["reason"]=="reauth_successful"
                await asyncio.sleep(.3);await hass.async_block_till_done()
                rotated=dict(borrowed.data["token_info"])
                assert rotated["access_token"]=="synthetic-reauth" and source.data["token_info"]==rotated
                assert borrowed.data["shared_native_origin"]==source.entry_id and source.disabled_by
                assert borrowed.runtime_data.manager.runtime.internal_camera("fixture-camera").password=="SyntheticSecurePass928"
                # Return through the supported hand-back path before enabling
                # native, so two SDK refreshers never run together.
                f=await ownership()
                assert f["type"]=="create_entry" and source.disabled_by is None and not owned_manager.listeners
                assert borrowed.data=={"native_entry":source.entry_id}
                assert source.data["token_info"]==rotated
                assert native_changes==[True,False,True,False]
                assert borrowed.runtime_data.manager.runtime.internal_camera("fixture-camera").password=="SyntheticSecurePass928"
                assert {e.unique_id:e.entity_id for e in er2.async_entries_for_config_entry(registry,borrowed.entry_id)}==before_ids
            print("Shared login takeover/rollback/hand-back, independent refresh token sync, unchanged entity IDs and ONVIF credentials verified",flush=True)
            # The explicit site-scoped reserve option creates an unavailable
            # local-only identity without showing other account devices or
            # routing commands to cloud. It recovers on authenticated discovery.
            async def reserve_form(did):
                f=await hass.config_entries.options.async_init(borrowed.entry_id)
                f=await hass.config_entries.options.async_configure(f["flow_id"],{"next_step_id":"device"})
                return await hass.config_entries.options.async_configure(f["flow_id"],{"device_id":did})
            f=await reserve_form("cloud-fixture")
            data={"host":"","protocol":"3.3","transport_mode":"local_first","reserve_local":True,"local_stream":"","local_camera_entity":""}
            f=await hass.config_entries.options.async_configure(f["flow_id"],data)
            assert f["errors"]["base"]=="reserve_local_unavailable"
            hass.config_entries.options.async_abort(f["flow_id"])
            f=await reserve_form("fixture-reserve")
            f=await hass.config_entries.options.async_configure(f["flow_id"],data)
            assert f["type"]=="create_entry"
            await asyncio.sleep(.3);await hass.async_block_till_done()
            rt=borrowed.runtime_data.manager.runtime
            assert rt.reserved_local_ids()=={"fixture-reserve"} and not rt.verified_targets.get("fixture-reserve")
            assert rt.policy("fixture-reserve").mode.value=="local_only" and not rt.available(rt.manager.device_map["fixture-reserve"])
            assert "cloud-fixture" not in borrowed.runtime_data.manager.device_map and "fixture-remote" not in borrowed.runtime_data.manager.device_map
            entity=next(e for e in er2.async_entries_for_config_entry(registry,borrowed.entry_id) if "fixture-reserve" in e.unique_id)
            assert hass.states.get(entity.entity_id).state=="unavailable"
            assert (await rt.send(rt.manager.device_map["fixture-reserve"],[{"code":"switch_led","value":True}])).delivery.value=="not_sent"
            assert not reserved_proto.calls
            rt.discovered({"gwId":"fixture-reserve","ip":"192.168.0.127","version":"3.3"})
            sess=await rt.session(rt.manager.device_map["fixture-reserve"]);await sess.poll();await hass.async_block_till_done()
            assert "fixture-reserve" in rt.verified_targets and hass.states.get(entity.entity_id).state=="off"
            assert not reserved_proto.calls
            print("Explicit offline LAN reservation rejects cloud-only; truthful unavailable state and actual discovery preserve entity identity",flush=True)
            # Even a previously verified device missing from the current
            # cloud list must keep its registry identity until explicit deletion.
            from custom_components.tuya_hybrid import cleanup_device_registry,async_remove_config_entry_device
            remembered=rt.manager.device_map.pop("fixture-reserve")
            await cleanup_device_registry(hass,borrowed.runtime_data.manager,borrowed)
            assert dreg.async_get(entity.device_id) is not None and registry.async_get(entity.entity_id) is not None
            rt.manager.device_map["fixture-reserve"]=remembered
            await sess.close();await hass.async_block_till_done()
            assert not rt.available(remembered)
            assert await async_remove_config_entry_device(hass,borrowed,dreg.async_get(entity.device_id))
            assert "fixture-reserve" in rt.ignored_devices and "fixture-reserve" not in rt.verified_targets
            dreg.async_remove_device(entity.device_id)
            rt.discovered({"gwId":"fixture-reserve","ip":"192.168.0.127","version":"3.3"})
            assert "fixture-reserve" not in rt.targets and "fixture-reserve" not in borrowed.runtime_data.manager.device_map
            # Persisted ignore prevents re-registration after a reload.
            assert await hass.config_entries.async_reload(borrowed.entry_id)
            await asyncio.sleep(.3);await hass.async_block_till_done()
            rt=borrowed.runtime_data.manager.runtime
            assert "fixture-reserve" in rt.ignored_devices and "fixture-reserve" not in borrowed.runtime_data.manager.device_map
            assert await rt.unignore("fixture-reserve")
            rt.discovered({"gwId":"fixture-reserve","ip":"192.168.0.127","version":"3.3"})
            sess=await rt.session(rt.manager.device_map["fixture-reserve"]);await sess.poll()
            assert "fixture-reserve" in rt.verified_targets and not reserved_proto.calls
            print("Verified registry identity retained when unavailable; manual forget persists across reload and explicit restore enables discovery",flush=True)
            # Opt-out must erase old private cached keys, including any delayed save.
            f=await hass.config_entries.options.async_init(borrowed.entry_id)
            f=await hass.config_entries.options.async_configure(f["flow_id"],{"next_step_id":"general"})
            f=await hass.config_entries.options.async_configure(f["flow_id"],{"include_cloud_only":False,"cloud_fallback":False,"cloud_video":False,"offline_startup":False})
            assert f["type"]=="create_entry"
            await asyncio.sleep(.4);await hass.async_block_till_done()
            assert await Store(hass,1,f"tuya_hybrid.{borrowed.entry_id}.verified_devices",private=True).async_load() is None
            assert await hass.config_entries.async_unload(borrowed.entry_id)
            print("Borrowed account remains local during cloud outage and reloads with only verified private keys",flush=True)
            print("Borrowed account: QR-free setup, independent state, local write and detach verified",flush=True)
        await hass.async_stop()
if __name__=="__main__":
    logging.basicConfig(level=logging.WARNING)
    asyncio.run(main())
