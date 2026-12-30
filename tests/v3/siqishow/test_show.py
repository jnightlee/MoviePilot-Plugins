import sys,json,unittest,types
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from helper import Fixture,plugin
m=plugin("siqishow")

def slot(owner,number,occ=None,cool=False):
    return dict(slot_index=number,owner_id=owner,occupant=occ,cooldown_active=cool)
def occ(me=True,status='collectable'):
    return dict(status=status,viewer_is_occupant=me,time_until_collect=180,time_until_forced=240,doll_key='toy')
def make():
    return dict(user=dict(id=1),personal_slots=[slot(1,1,occ(False)),slot(1,2),slot(1,3,None,True)],
        remote_deployments=[],doll_inventory=[dict(available=2,display_seconds=3600,name='测试',doll_key='toy',exposure_reward=3,magic_reward=1)])
def run(c,dry=False,attempts=2):return m.process(c,dry,m.OPTIONS[0],None,attempts)
def ext():
    d=make()
    d['remote_deployments']=[dict(owner_id=5,slot_index=1,status='collectable',time_until_forced=45)]
    d['doll_inventory']=[]
    return d

class TestShow(unittest.TestCase):
    def test_slots(self):
        self.assertEqual(m.plan_home(make(),m.OPTIONS[0]),[dict(owner_id=1,slot_index=2,doll_key='toy')])
    def test_dry(self):
        c=Fixture(make());run(c,True);self.assertFalse(c.actions)
    def test_collect_remote(self):
        c=Fixture(ext())
        c.handlers['view_target']=lambda **kw:dict(target=dict(user_id=5,slots=[slot(5,1,occ())]))
        def finish(**kw):
            c.d['remote_deployments']=[]
            return dict(state=c.d)
        c.handlers['collect_slot']=finish
        run(c)
        self.assertEqual([a for a,_ in c.actions],['view_target','collect_slot'])
    def test_lost_remote(self):
        c=Fixture(ext())
        c.handlers['view_target']=lambda **kw:dict(target=dict(user_id=5,slots=[slot(5,1,occ(False))]))
        run(c)
        self.assertEqual([a for a,_ in c.actions],['view_target'])
    def test_owned_then_remote(self):
        c=Fixture(make())
        c.d['personal_slots'][1]['occupant']=occ()
        def collect(**kw):
            self.assertEqual(kw,dict(owner_id=1,slot_index=2))
            c.d['personal_slots'][1]['occupant']=None
            return dict(state=c.d)
        def home(placements):
            self.assertEqual(json.loads(placements)[0]['slot_index'],2)
            c.d['personal_slots'][1]['occupant']=occ(True,'displaying')
            c.d['doll_inventory'][0]['available']-=1
            return dict(state=c.d)
        def place(**kw):
            self.assertEqual(kw,dict(owner_id=5,slot_index=4,doll_key='toy'))
            c.d['remote_deployments']=[dict(owner_id=5,slot_index=4,status='displaying',time_until_collect=120)]
            c.d['doll_inventory'][0]['available']=0
            return dict(state=c.d)
        c.handlers.update(collect_slot=collect,bulk_place_doll=home,random_target=lambda:dict(target=dict(user_id=5,
            slots=[slot(5,1,occ(False)),slot(5,3,None,True),slot(5,4)])),place_doll=place)
        self.assertIn(120,run(c)[1])
        self.assertEqual([a for a,_ in c.actions],['collect_slot','bulk_place_doll','random_target','place_doll'])
        run(c)
        self.assertEqual(len(c.actions),4)
    def test_no_recycle(self):
        c=m.Client(types.SimpleNamespace(cookie='fake'),False,lambda:None)
        for a in ('recycle_doll','owner_clear_slot','auction','buy_box'):
            with self.assertRaises(m.Halt):c.request(a)
    def test_post_disabled(self):
        c=m.Client(types.SimpleNamespace(cookie='fake'),True,lambda:None)
        for a in m.ACTIONS:
            with self.assertRaises(m.Halt):c.request(a)
    def test_no_reclaim(self):
        c=Fixture(make());c.d['doll_inventory']=[]
        for s in ('displaying','expired'):
            c.d['personal_slots'][1]['occupant']=occ(True,s);run(c)
        self.assertFalse(c.actions)
    def test_cap(self):
        c=Fixture(make());c.d['personal_slots'][1]['occupant']=occ(False)
        c.handlers['random_target']=lambda:dict(target=dict(user_id=5,slots=[]))
        run(c);self.assertEqual(len(c.actions),2)
    def test_form(self):
        p=m.SiqiShow();p.init_plugin();self.assertFalse(p.get_state())
        self.assertTrue(p.get_form()[1]['dry'])
        p.init_plugin({'enabled':True,'attempts':0});self.assertEqual(p._attempts,0)
        p.stop_service();self.assertFalse(p.get_state())

class TestWire(unittest.TestCase):
    def test_fixed_origin_and_form(self):
        from unittest.mock import Mock,patch
        connection=Mock()
        response=connection.return_value.getresponse.return_value
        response.status=200
        response.read.return_value=b'{"success":true}'
        with patch.dict(m.Client.request.__globals__,{'HTTPSConnection':connection}):
            c=m.Client(types.SimpleNamespace(cookie='dummy=1'),False,lambda:None)
            c.request("collect_slot",owner_id=3,slot_index=2)
            connection.assert_called_once_with("si-qi.xyz",timeout=12)
            args=connection.return_value.request.call_args
            self.assertEqual(args.args,('POST','/toy_show.php'))
            self.assertIn(b'name="action"\r\n\r\ncollect_slot',args.kwargs['body'])
            self.assertIn(b'name="slot_index"\r\n\r\n2',args.kwargs['body'])
            self.assertNotIn(b'dummy',args.kwargs['body'])
    def test_redirect_stops(self):
        from unittest.mock import Mock,patch
        connection=Mock()
        connection.return_value.getresponse.return_value.status=302
        with patch.dict(m.Client.request.__globals__,{'HTTPSConnection':connection}):
            c=m.Client(types.SimpleNamespace(cookie='dummy=1'),True,lambda:None)
            with self.assertRaises(m.Halt):c.request()
            self.assertEqual(connection.return_value.request.call_count,1)
    def test_deadline_guard(self):
        from unittest.mock import Mock,patch
        c=Fixture(make())
        c.d['personal_slots'][1]['occupant']=occ(True,'displaying')
        c.d['personal_slots'][1]['occupant']['time_until_collect']=22
        p=m.SiqiShow()
        p.init_plugin({'enabled':True})
        p._once=Mock()
        with patch.dict(p._execute.__globals__,{'Client':lambda *args:c,'load_site':lambda:None}):
            p.run()
            self.assertTrue(20<=p._once.call_args.args[0]<=25)
            p.run()
            self.assertEqual(p._once.call_count,1)
