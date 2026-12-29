import importlib,pathlib,sys,types,unittest,json
root=pathlib.Path(__file__).resolve().parents[1]/"custom_components/tuya_hybrid"
pkg=types.ModuleType("hybrid_fixture_core");pkg.__path__=[str(root)];sys.modules[pkg.__name__]=pkg
s=importlib.import_module("hybrid_fixture_core.native_strategy")
a=importlib.import_module("hybrid_fixture_core.native_account_adapter")
h=importlib.import_module("hybrid_fixture_core.hybrid_transport")
st=importlib.import_module("hybrid_fixture_core.hybrid_state")
onvif=importlib.import_module("hybrid_fixture_core.onvif_provision")

def strategy(code,kind="default",mapping=None,t="Boolean",values=None):
 return {"status_code":code,"value_convert":kind,"config_item":{"statusFormat":json.dumps({code:"$"}),"valueType":t,"valueDesc":json.dumps(values or {}),"enumMappingMap":{k:{"value":v} for k,v in (mapping or {}).items()}}}
def meta(t,values=None):return {"type":t,"values":json.dumps(values or {})}
class NativeStrategy(unittest.IsolatedAsyncioTestCase):
 def test_secure_camera_password_protocol(self):
  self.assertEqual(json.loads(onvif.encode_password_change("old","SyntheticSecurePass927", "device-id")),{"oldpwd":"old","newpwd":"SyntheticSecurePass927"})
  for unsafe in ("cloud-device-id","short","old"):
   with self.assertRaises(ValueError):onvif.encode_password_change("old",unsafe,"cloud-device-id")
  self.assertEqual(onvif.parse_password_response('{"res":"ok"}'),onvif.PasswordOutcome.CHANGED)
  self.assertEqual(onvif.parse_password_response('{"res":"failed","errcode":1}'),onvif.PasswordOutcome.INVALID_CURRENT)
  self.assertEqual(onvif.parse_password_response('{"res":"failed","errcode":2}'),onvif.PasswordOutcome.INVALID_FORMAT)
  self.assertEqual(onvif.parse_password_response('{"oldpwd":"secret","newpwd":"secret"}'),onvif.PasswordOutcome.UNKNOWN)
 def test_identity_range(self):
  raw=s.RawSchema(2,"Integer","rw",{"min":15,"max":31,"step":1})
  m=s.build_strategy_map(support_local=True,local_strategy={2:strategy("temp_set",t="Integer",values=raw.schema)},raw_schemas=[raw],functions={"temp_set":meta("Integer",raw.schema)},status_ranges={"temp_set":meta("Integer",raw.schema)})
  self.assertEqual(m.bindings[0].raw(22),22)
  self.assertEqual(m.decode_status({2:24}),{"temp_set":24})
  self.assertEqual(m.decode_status({2:None}),{})
  with self.assertRaises(ValueError):m.bindings[0].raw(50)
 def test_enum_inverse_and_missing(self):
  raw=s.RawSchema(4,"Enum","rw",{"range":["1","2"]})
  f=meta("Enum",{"range":["cool","heat"]})
  m=s.build_strategy_map(support_local=True,local_strategy={4:strategy("mode","enum",{"1":"cool","2":"heat"},"Enum")},raw_schemas=[raw],functions={"mode":f},status_ranges={"mode":f})
  self.assertEqual(m.bindings[0].raw("heat"),"2")
  self.assertEqual(m.decode_status({4:"1"}),{"mode":"cool"})
  self.assertEqual(m.decode_status({4:"3"}),{})
  n=s.build_strategy_map(support_local=True,local_strategy={4:strategy("mode","enum",{"1":"cool","2":"cool"},"Enum")},raw_schemas=[raw],functions={"mode":f},status_ranges={"mode":f})
  self.assertFalse(n.bindings);self.assertEqual(n.decode_status({4:"2"}),{"mode":"cool"})
 def test_verified_native_hsv(self):
  schema={k:{"min":0,"max":m,"step":1,"scale":0} for k,m in (("h",360),("s",1000),("v",1000))}
  raw=s.RawSchema(24,"hsv_hex","rw",schema)
  f=meta("Json",schema)
  m=s.build_strategy_map(support_local=True,local_strategy={24:strategy("colour_data","dj_v2_color_alg",t="Json",values=schema)},raw_schemas=[raw],functions={"colour_data":f},status_ranges={"colour_data":f})
  self.assertEqual(m.bindings[0].raw('{"h":120,"s":1000,"v":500}'),"007803e801f4")
  self.assertEqual(json.loads(m.decode_status({24:"007803e801f4"})["colour_data"]),{"h":120,"s":1000,"v":500})
  self.assertEqual(m.decode_status({24:"ffff03e801f4"}),{})
  with self.assertRaises(ValueError):m.bindings[0].raw('{"h":361,"s":1000,"v":500}')
 def test_unverified_transform(self):
  raw=s.RawSchema(1,"Boolean","rw",{})
  m=s.build_strategy_map(support_local=True,local_strategy={1:strategy("switch","dj_v1_hsv_alg")},raw_schemas=[raw],functions={"switch":meta("Boolean")},status_ranges={"switch":meta("Boolean")})
  self.assertFalse(m.bindings);self.assertFalse(m.decoders)
 def test_duplicate_semantic(self):
  m=s.build_strategy_map(support_local=True,local_strategy={1:strategy("switch"),2:strategy("switch")},raw_schemas=[s.RawSchema(1,"Boolean","rw"),s.RawSchema(2,"Boolean","rw")],functions={"switch":meta("Boolean")},status_ranges={"switch":meta("Boolean")})
  self.assertFalse(m.bindings)
 async def test_cloud_sdk_void_not_confirmed(self):
  sent=[]
  def send(did,commands):sent.append((did,commands))
  async def executor(fn,*args):return fn(*args)
  cloud=a.NativeCloudSender("fixture",send,executor,lambda:True)
  out=await cloud([h.Command("switch",True)])
  self.assertEqual(out.delivery,h.Delivery.UNKNOWN);self.assertEqual(len(sent),1)
  blocked=a.NativeCloudSender("fixture",send,executor,lambda:False)
  self.assertEqual((await blocked([h.Command("switch",False)])).delivery,h.Delivery.NOT_SENT)
  self.assertEqual(len(sent),1)
 def test_local_freshness(self):
  cache=st.HybridState();cache.observe("local","switch",False,100);cache.observe("cloud","switch",True,105)
  self.assertEqual(cache.get("switch",106).source,"local")
  self.assertEqual(cache.get("switch",170).source,"cloud")
  self.assertIsNone(cache.get("switch",170,cloud_allowed=False))
  self.assertFalse(cache.observe("cloud","switch",False,90))
  self.assertIsNone(cache.get("switch",300))
if __name__=="__main__":unittest.main()

class FeederActions(unittest.TestCase):
 def test_exact_feeder_action_has_write_only_binding_even_while_idle(self):
  from types import SimpleNamespace
  from copy import deepcopy
  p=importlib.import_module("hybrid_fixture_core.local_profiles")
  spec={3:strategy("manual_feed",t="Integer",values=p.FEED_SCHEMA)}
  device=SimpleNamespace(product_id=p.FEEDER_PRODUCT,category="cwwsq",function={"manual_feed":meta("Integer",p.FEED_SCHEMA)})
  for idle in ({"17":True},{"17":True,"3":0},{"17":True,"3":1}):
   raw=p.feeder_action_schema(device,spec,idle)
   self.assertEqual(raw.access,"wr")
   m=s.build_strategy_map(support_local=True,local_strategy=spec,raw_schemas=[raw],functions=device.function,status_ranges=device.function)
   self.assertEqual(m.bindings[0].raw(1),1)
   self.assertEqual(m.bindings[0].raw(12),12)
   self.assertEqual(m.decode_status({3:1}),{})
   for bad in (0,13,True,1.5):
    with self.assertRaises(ValueError):m.bindings[0].raw(bad)
  for bad in ({},{"17":True,"3":"0"},{"17":True,"3":13}):
   self.assertIsNone(p.feeder_action_schema(device,spec,bad))
  tampered=deepcopy(spec);tampered[3]["config_item"]["valueDesc"]='{"min":1,"max":20,"step":1,"scale":0}'
  self.assertIsNone(p.feeder_action_schema(device,tampered,{"17":True}))
  device.product_id="different"
  self.assertIsNone(p.feeder_action_schema(device,spec,{"17":True}))
