import sys,json,unittest
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from helper import Fixture,plugin
m=plugin("siqistage")

def make():
    return dict(user=dict(id=1),stage=dict(selected_effect='basic',has_active=False,active_slots=[],can_recall=False,
        rows=[dict(unlocked=True,row_index=1,slot_count=3),dict(unlocked=False,row_index=2,slot_count=5)]),
        effects=[dict(unlocked=True,key='basic',duration_seconds=86400,point_bonus=0,magic_bonus=0)],
        actor_inventory_by_tier={'4':[dict(code='A',tier=4,available=1,points=20,magic=0)],
            '2':[dict(code='B',tier=2,available=3,points=5,magic=8)]})

def active(d,*nums):
    d['stage'].update(has_active=True,can_recall=True,active_slots=[dict(remaining_seconds=n) for n in nums])
    return d

def run(c,dry=False):return m.process(c,dry,m.OPTIONS[0],'站点当前效果',0)

class TestStage(unittest.TestCase):
    def test_priority(self):
        plan,_,_=m.cast_plan(make(),m.OPTIONS[0],'站点当前效果')
        self.assertEqual([x['emoji_code'] for x in plan],['A','B','B'])
        self.assertEqual([x['slot_index'] for x in plan],[1,2,3])
    def test_magic(self):
        p,_,_=m.cast_plan(make(),'魔力优先','站点当前效果')
        self.assertEqual([x['emoji_code'] for x in p],['B']*3)
    def test_preview(self):
        c=Fixture(make());run(c,True);self.assertFalse(c.actions)
    def test_no_early(self):
        c=Fixture(active(make(),0,100));self.assertEqual(run(c)[1],[100]);self.assertFalse(c.actions)
    def test_missing_clock(self):
        c=Fixture(active(make(),None))
        with self.assertRaises(m.Halt):run(c)
        self.assertFalse(c.actions)
    def test_cycle(self):
        c=Fixture(active(make(),0,0))
        c.handlers['recall_stage']=lambda:dict(data=make())
        c.handlers['confirm_stage_cast']=lambda **kw:dict(data=active(make(),86400))
        self.assertEqual(run(c)[1],[86400])
        self.assertEqual([a for a,_ in c.actions],['recall_stage','confirm_stage_cast'])
    def test_no_duplicate(self):
        c=Fixture(active(make(),0))
        c.handlers['recall_stage']=lambda:dict(data=c.d)
        with self.assertRaises(m.Halt):run(c)
        self.assertEqual(len(c.actions),1)
    def test_init(self):
        p=m.SiqiStage();p.init_plugin();self.assertFalse(p.get_service())
        self.assertTrue(p.get_form()[1]['dry'])
        p.init_plugin({'enabled':True});self.assertTrue(p.get_state());p.stop_service()
        self.assertFalse(p.get_state())
    def test_parser(self):
        d=make()
        self.assertEqual(m.parse_html('const SIQI_EMOJI_DATA = '+json.dumps(d)+';', 'SIQI_EMOJI_DATA'),d)
