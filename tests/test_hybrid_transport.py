import importlib.util,pathlib,sys,unittest
root=pathlib.Path(__file__).resolve().parents[1]/"custom_components/tuya_hybrid"
def load(name):
    spec=importlib.util.spec_from_file_location(name,root/(name+".py"));m=importlib.util.module_from_spec(spec);sys.modules[name]=m;spec.loader.exec_module(m);return m
h=load("hybrid_transport")
c=load("camera_setup")

class Test(unittest.IsolatedAsyncioTestCase):
    def make(self,local_result,mode=h.Mode.LOCAL_FIRST,fallback=True,include=False):
        calls=[]
        async def local(raw):
            calls.append(("local",dict(raw)))
            if isinstance(local_result,Exception):raise local_result
            return h.Receipt("local",local_result)
        async def cloud(commands):
            calls.append(("cloud",[(x.code,x.value) for x in commands]))
            return h.Receipt("cloud",h.Delivery.CONFIRMED)
        router=h.Router(h.Policy(mode,fallback,include),[h.LocalBinding(2,"temp_set",lambda x:x,lambda v:type(v) is int and 15<=v<=31)],local,cloud,{"temp_set","mode"})
        return router,calls
    async def test_local_preferred(self):
        r,calls=self.make(h.Delivery.CONFIRMED)
        out=await r.send([h.Command("temp_set",22)],local_capable=True,cloud_capable=True)
        self.assertEqual(out.transport,"local");self.assertEqual(calls,[("local",{2:22})])
    async def test_verified_pre_send_failure(self):
        r,calls=self.make(h.Delivery.NOT_SENT)
        out=await r.send([h.Command("temp_set",22)],local_capable=True,cloud_capable=True)
        self.assertEqual(out.transport,"cloud");self.assertEqual(len(calls),2)
    async def test_never_replay_uncertain(self):
        for delivery in [h.Delivery.UNKNOWN,h.Delivery.REJECTED,TimeoutError()]:
            r,calls=self.make(delivery)
            out=await r.send([h.Command("temp_set",22)],local_capable=True,cloud_capable=True)
            self.assertEqual(out.transport,"local");self.assertEqual(len(calls),1)
    async def test_batch_preflight(self):
        r,calls=self.make(h.Delivery.CONFIRMED)
        out=await r.send([h.Command("temp_set",22),h.Command("mode","cold")],local_capable=True,cloud_capable=True)
        self.assertEqual(out.transport,"cloud");self.assertEqual(calls,[("cloud",[("temp_set",22),("mode","cold")])])
    async def test_local_only(self):
        r,calls=self.make(h.Delivery.NOT_SENT,mode=h.Mode.LOCAL_ONLY)
        self.assertEqual((await r.send([h.Command("temp_set",22)],local_capable=True,cloud_capable=True)).delivery,h.Delivery.NOT_SENT)
        self.assertEqual(len(calls),1)
    async def test_cloud_only_devices_require_include(self):
        r,calls=self.make(h.Delivery.CONFIRMED)
        self.assertEqual((await r.send([h.Command("temp_set",22)],local_capable=False,cloud_capable=True)).delivery,h.Delivery.NOT_SENT)
        self.assertEqual(calls,[])
        r,calls=self.make(h.Delivery.CONFIRMED,include=True)
        self.assertEqual((await r.send([h.Command("temp_set",22)],local_capable=False,cloud_capable=True)).transport,"cloud")
        self.assertEqual(len(calls),1)
    async def test_invalid_local_no_fallback(self):
        r,calls=self.make(h.Delivery.CONFIRMED)
        self.assertEqual((await r.send([h.Command("temp_set",999)],local_capable=True,cloud_capable=True)).delivery,h.Delivery.REJECTED)
        self.assertEqual(calls,[])
    def test_enum_inverse(self):
        self.assertEqual(h.invert_enum({"cold":"cool"})("cool"),"cold")
        with self.assertRaises(ValueError):h.invert_enum({"cold":"cool","cool":"cool"})
    def test_onvif_wizard(self):
        from dataclasses import replace
        e=c.CameraEvidence(onvif_advertised=True,local_route_verified=True,onvif_enabled=False,cloud_stream_advertised=True)
        self.assertEqual(c.next_step(e,c.VideoMode.LOCAL_FIRST),c.SetupNext.ASK_ENABLE_ONVIF)
        e=replace(e,enable_requested=True)
        self.assertEqual(c.next_step(e,c.VideoMode.LOCAL_FIRST),c.SetupNext.ENABLE_ONVIF)
        e=replace(e,enable_sent=True)
        self.assertEqual(c.next_step(e,c.VideoMode.LOCAL_FIRST),c.SetupNext.VERIFY_ONVIF_ENABLED)
        e=replace(e,onvif_enabled=True,authentication_required=True)
        self.assertEqual(c.next_step(e,c.VideoMode.LOCAL_FIRST),c.SetupNext.ASK_CAMERA_CREDENTIALS)
        e=replace(e,credentials_supplied=True)
        self.assertEqual(c.next_step(e,c.VideoMode.LOCAL_FIRST),c.SetupNext.DISCOVER_ONVIF_PROFILES)
        e=replace(e,profiles_found=True)
        self.assertEqual(c.next_step(e,c.VideoMode.LOCAL_FIRST),c.SetupNext.VALIDATE_LOCAL_STREAM)
        e=replace(e,local_stream_verified=True)
        self.assertEqual(c.next_step(e,c.VideoMode.LOCAL_FIRST),c.SetupNext.READY_LOCAL)
    def test_cloud_video_requires_consent(self):
        from dataclasses import replace
        e=c.CameraEvidence(cloud_stream_advertised=True)
        self.assertEqual(c.next_step(e,c.VideoMode.LOCAL_FIRST),c.SetupNext.ASK_CLOUD_VIDEO)
        self.assertEqual(c.next_step(replace(e,cloud_video_approved=True),c.VideoMode.LOCAL_FIRST),c.SetupNext.READY_CLOUD)
        self.assertEqual(c.next_step(e,c.VideoMode.LOCAL_ONLY),c.SetupNext.UNAVAILABLE)
        remote=replace(e,onvif_advertised=True,local_route_verified=False,cloud_video_approved=True)
        self.assertEqual(c.next_step(remote,c.VideoMode.LOCAL_FIRST),c.SetupNext.READY_CLOUD)
