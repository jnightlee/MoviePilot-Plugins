"""No network, no real account. Only mock the MoviePilot runtime when running these tests."""
import sys,types,runpy,json
from pathlib import Path
from unittest.mock import patch,Mock

ROOT = Path(__file__).resolve().parents[2]

def plugin(key):
    stubs={'app.sdk.logging':types.SimpleNamespace(logger=Mock()),
           'app.sdk.plugin':types.SimpleNamespace(_PluginBase=object)}
    with patch.dict(sys.modules,stubs):
        obj=runpy.run_path(str(ROOT/'plugins.v3'/key/'__init__.py'))
    return types.SimpleNamespace(**obj)

class Fixture:
    def __init__(self,d):
        self.d=d
        self.actions=[]
        self.handlers={}
    def request(self,action=None,**kw):
        if action is None:return self.d
        self.actions.append((action,kw))
        return self.handlers[action](**kw)
    def after(self,reply,field,who):
        assert reply[field]['user']['id']==who
        return reply[field]
