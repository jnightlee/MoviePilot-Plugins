"""思齐个人插件。仅访问指定站点。默认停用，首次启用只预览。"""
from collections import Counter
from math import ceil
import json
import re
import time
from http.client import HTTPSConnection
from threading import Lock
from urllib.parse import urlsplit
from uuid import uuid4
from app.sdk.logging import logger
from app.sdk.plugin import _PluginBase

HOST = 'si-qi.xyz'
PATH = '/siqi_emoji.php'
TITLE = '思齐表情演出'
OPTIONS = ['等级优先', '声誉优先', '魔力优先']
ACTIONS = ('recall_stage', 'confirm_stage_cast')
LOCK = Lock()


class Halt(Exception):
    """只包含固定提示，不记录响应、Cookie 或用户资料。"""


def flag(value):
    return value is True or value in (1, '1')


def seconds(value):
    if isinstance(value, bool) or not re.fullmatch(r'\d+', str(value)):
        raise Halt("缺少可靠的倒计时或数量，停止操作")
    return int(value)


def uid(d):
    value = seconds(d['user']['id'])
    if value < 1:
        raise Halt("无法确认当前账号")
    return value


def parse_html(html, name):
    m = re.search(r'\bconst\s+'+re.escape(name)+r'\s*=\s*', html)
    if not m:
        raise Halt("未找到站点数据，请检查站点登录、验证提示和页面版本")
    return json.JSONDecoder().raw_decode(html, m.end())[0]


def load_site():
    try:
        from app.db.oper.site_oper import SiteOper
    except ImportError:
        from app.db.site_oper import SiteOper
    oper = SiteOper()
    if hasattr(oper, "get_by_domain"):
        site = oper.get_by_domain(HOST)
    else:
        sites = [s for s in oper.list() if urlsplit(str(s.url)).hostname == HOST]
        site = sites[0] if len(sites) == 1 else None
    if not site or not getattr(site, "cookie", None):
        raise Halt("请先在 MoviePilot 的思齐站点更新登录状态")
    if getattr(site, "is_active", True) in (False, 0):
        raise Halt("思齐站点已停用")
    if urlsplit(str(site.url)).hostname != HOST:
        raise Halt("站点域名不匹配，未使用登录信息")
    return site


class Client:
    def __init__(self, site, dry, guard):
        self.headers = {'Cookie':site.cookie, 'User-Agent':getattr(site,'ua',None) or 'Mozilla/5.0',
                        'Referer':'https://'+HOST+PATH, 'Cache-Control':'no-cache'}
        self.dry, self.guard, self.last = dry, guard, 0

    def request(self, action=None, **fields):
        if action is not None and (self.dry or action not in ACTIONS):
            raise Halt("预览模式或非允许的操作，已阻止提交")
        post = action is not None
        path = PATH if post or PATH.endswith('emoji.php') else PATH+'?action=fetch'
        headers = dict(self.headers)
        body = None
        if post:
            boundary = "----Siqi"+uuid4().hex
            headers.update({'Origin':'https://'+HOST,'Content-Type':'multipart/form-data; boundary='+boundary})
            body = ''.join(f'--{boundary}\r\nContent-Disposition: form-data; name="{name}"\r\n\r\n{value}\r\n'
                           for name,value in dict(action=action,**fields).items())
            body = (body + f'--{boundary}--\r\n').encode('utf-8')
        time.sleep(max(0, 1.2 - (time.monotonic()-self.last)))
        self.guard()
        self.last = time.monotonic()
        conn = HTTPSConnection(HOST, timeout=12)
        try:
            conn.request('POST' if post else 'GET', path, body=body, headers=headers)
            response = conn.getresponse()
            if response.status != 200:
                raise Halt(f"站点 HTTP {response.status}，请检查登录或网络，不跟随重定向")
            raw = response.read(8*1024*1024+1)
            if len(raw) > 8*1024*1024:
                raise Halt("页面超出预期大小")
            text = raw.decode("utf-8-sig")
        finally:
            conn.close()
        if not post and PATH.endswith('emoji.php'):
            return parse_html(text,'SIQI_EMOJI_DATA')
        if not text.lstrip().startswith('{'):
            raise Halt("未返回预期数据，检查登录、网站验证或站点维护状态")
        data = json.loads(text)
        if action=='random_target' and not flag(data.get('success')):
            return {'unavailable':True}
        if not flag(data.get('success')):
            raise Halt((action or 'fetch')+" 未成功，请在站内核对，本轮不重发")
        return data

    def after(self, reply, field, who):
        updated = reply.get(field) or self.request()
        if uid(updated) != who:
            raise Halt("账号已变化，中止本轮")
        return updated


LEVELS = {4:'顶流',3:'知名',2:'实力',1:'新人'}


def remaining(d):
    stage = d['stage']
    slots = stage['active_slots']
    if not isinstance(slots,list) or flag(stage['has_active']) != bool(slots):
        raise Halt("舞台状态不一致，暂不提交")
    if not slots:
        if stage['has_active'] not in (False, 0, '0'):
            raise Halt("舞台状态未知")
        return None
    return max(seconds(s.get('remaining_seconds')) for s in slots)


def cast_plan(d, mode, effect_mode):
    if remaining(d) is not None:
        raise Halt("有正在演出的演员，不补位")
    seats = [(seconds(r['row_index']), i) for r in d['stage']['rows'] if flag(r['unlocked'])
             for i in range(1,seconds(r['slot_count'])+1)]
    if len(set(seats)) != len(seats) or any(row <= 0 for row,_ in seats):
        raise Halt("舞台格编号异常")
    effects = [e for e in d['effects'] if flag(e['unlocked'])]
    if not effects:
        raise Halt("未发现可用舞台效果")
    if effect_mode == '最高已解锁加成':
        effect = max(effects,key=lambda e:(e['point_bonus'],e['magic_bonus']))
    else:
        key = 'basic' if effect_mode == '简陋舞台' else d['stage']['selected_effect']
        effect = next((e for e in effects if e['key']==key),None)
    if not effect:
        raise Halt("舞台效果尚未解锁")
    inventory = d['actor_inventory_by_tier']
    if inventory == []:
        inventory = {}
    actors = [a for t in LEVELS for a in inventory.get(str(t),[]) if seconds(a['available']) > 0]
    def score(a):
        p,m,t = int(a['points']),int(a['magic']),int(a['tier'])
        return {'等级优先':(t,p,m),'声誉优先':(p,m,t),'魔力优先':(m,p,t)}[mode]
    actors.sort(key=score,reverse=True)
    plan, counts, points, magic = [],Counter(),0,0
    for a in actors:
        for _ in range(min(len(seats)-len(plan),int(a['available']))):
            row,slot = seats[len(plan)]
            plan.append(dict(row_index=row,slot_index=slot,emoji_code=a['code']))
            counts[int(a['tier'])]+=1
            points+=ceil(a['points']*(1+effect['point_bonus']))
            magic+=ceil(a['magic']*(1+effect['magic_bonus']))
        if len(plan)==len(seats):
            break
    stat = '、'.join(f"{LEVELS[k]} {counts[k]}" for k in LEVELS if counts[k])
    duration = seconds(effect['duration_seconds'])
    return plan,effect['key'],f"{len(plan)}/{len(seats)} 格 {stat}，{duration/3600:g} 小时，预计声誉 +{points}、魔力 +{magic}"


def process(c, dry, mode, effect, attempts):
    data = c.request()
    who = uid(data)
    left = remaining(data)
    lead = ''
    if left is not None:
        if left > 0:
            return f"演出中，最后一位还需 {left} 秒，不提前召回", [left]
        if not flag(data['stage'].get('can_recall')):
            return "计时已到，等待站点允许结算", [15]
        if dry:
            return "整场已到期，计划召回后按最新库存重新排演", []
        data = c.after(c.request('recall_stage'),'data',who)
        if remaining(data) is not None:
            raise Halt("召回尚未确认，暂不上场")
        lead = "已召回，"
    plan,key,summary = cast_plan(data,mode,effect)
    if not plan or dry:
        return lead+summary, []
    data = c.after(c.request('confirm_stage_cast',effect_key=key,
                            placements=json.dumps(plan,separators=(',',':'))),'data',who)
    left = remaining(data)
    if left is None:
        raise Halt("提交后未确认开演，请查看舞台")
    return lead+"已开演，"+summary,[left]

class SiqiStage(_PluginBase):
    plugin_name = TITLE
    plugin_desc = "整场到期后召回，按可用库存与舞台格自动再次演出。"
    plugin_icon = "Moviepilot_A.png"
    plugin_version = "0.1.0"
    plugin_author = "LHW"
    author_url = ""
    plugin_config_prefix = "siqistage_"
    plugin_order = 61
    auth_level = 1
    _enabled = False
    _epoch = 0
    _mode = OPTIONS[0]
    _dry = True
    _effect = "站点当前效果"
    _attempts = 0
    _interval = 600
    _due = 0
    _info = "尚未运行"

    def init_plugin(self, config=None):
        self.stop_service()
        cfg = dict(config or {})
        self._dry = cfg.get("dry", True) is not False
        self._mode = cfg.get("mode") if cfg.get("mode") in OPTIONS else OPTIONS[0]
        try:
            self._interval = 60 * max(1, min(30, int(cfg.get("minutes", 10))))
        except (TypeError, ValueError):
            self._interval = 600
        self._effect = cfg.get("effect","站点当前效果")
        self._enabled = cfg.get("enabled") is True
        self._due = 0
        self._info = "等待首次检查" if self._enabled else "未启用"
        if self._enabled and cfg.get("once"):
            cfg["once"] = False
            self.update_config(cfg)
            self._once(3)

    def _once(self, delay):
        from app.sdk import scheduler
        scheduler.add_plugin_once_job(self.__class__.__name__, "check_due",
            self.run, TITLE + "到期检查", delay_seconds=int(delay))

    def get_state(self):
        return self._enabled

    def get_service(self):
        if not self._enabled:
            return []
        from apscheduler.triggers.cron import CronTrigger
        return [dict(id=self.__class__.__name__+".Check", name=TITLE+"巡检",
                     trigger=CronTrigger(second="*/10"), func=self.run, kwargs={})]

    @staticmethod
    def get_command():
        return []

    def get_api(self):
        return []

    def get_form(self):
        def item(component, model, label, **kw):
            return {"component":component, "props":dict(model=model, label=label, **kw)}
        return [{"component":"VForm", "content":[
            {"component":"VAlert","props":{"type":"info","text":"默认从顶流到新人，同级优先声誉。整场确认后无法撤回，提前召回无收益。不购买或扩格。"}},
            item("VSwitch","enabled","启用定时任务"),
            item("VSwitch","dry","只预览计划，不提交操作"),
            item("VSwitch","once","保存后立即检查一次（需启用）"),
            item("VSelect","mode","放置顺序",items=OPTIONS),
            item("VSelect","effect","舞台效果",items=["站点当前效果","最高已解锁加成","简陋舞台"]),
            item("VTextField","minutes","常规检查间隔（分钟，1 至 30）",type="number",min=1,max=30),
        ]}], dict(enabled=False,dry=True,once=False,mode=OPTIONS[0],minutes=10,effect="站点当前效果")

    def get_page(self):
        return [{"component":"VAlert","props":{"type":"info","variant":"tonal",
                 "text":TITLE+" ｜ "+self._info}}]

    def stop_service(self):
        self._enabled = False
        self._epoch += 1

    def run(self):
        if not self._enabled or time.monotonic() < self._due or not LOCK.acquire(False):
            return
        try:
            if self._enabled and time.monotonic() >= self._due:
                self._execute()
        finally:
            LOCK.release()

    def _execute(self):
        started = time.monotonic()
        epoch = self._epoch
        delay = self._interval
        def guard():
            if epoch != self._epoch or not self._enabled:
                raise Halt("任务已停止")
        try:
            guard()
            client = Client(load_site(),self._dry,guard)
            summary,times = process(client,self._dry,self._mode,self._effect,self._attempts)
            # 以启动时刻为下界，避免运行开销把守候窗口推迟。最低 10 秒。
            delay = max(10,int(min([self._interval]+[v+1 for v in times])-(time.monotonic()-started)))
            result = ("预览" if self._dry else "执行") + " ｜ " + summary
        except Halt as exc:
            result = str(exc)
            delay = self._interval if any(k in result for k in ('登录','网络','站点','HTTP','域名')) else min(30,self._interval)
        except Exception as exc:
            result = "检查失败（"+type(exc).__name__+"），请核对网络、站点登录及页面结构"
            delay = self._interval if any(k in result for k in ('登录','网络','站点','HTTP','域名')) else min(30,self._interval)
        if epoch != self._epoch or not self._enabled:
            return
        self._due = time.monotonic()+delay
        self._info = time.strftime("%m-%d %H:%M:%S")+" ｜ "+result+f" ｜ 约 {delay} 秒后检查"
        logger.info(f"[{TITLE}] {self._info}")
        try:
            self._once(delay+1)
        except Exception:
            logger.warning(f"[{TITLE}] 到期任务未能注册，保留定时复查")

