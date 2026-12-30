"""思齐个人插件。仅访问指定站点。默认停用，首次启用只预览。"""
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
PATH = '/toy_show.php'
TITLE = '思齐抢曝光'
OPTIONS = ['每小时曝光', '单次曝光', '每小时魔力', '网页一键放置']
ACTIONS = ('bulk_place_doll', 'place_doll', 'collect_slot', 'view_target', 'random_target')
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


def free_slots(slots, owner):
    return [s for s in slots if seconds(s['owner_id']) == owner and seconds(s['slot_index']) > 0
            and s['occupant'] is None and s['cooldown_active'] in (False,0,'0')
            and s.get('state','idle') in ('idle','empty')]


def rank(d,mode):
    def value(item):
        exp = int(item.get('final_exposure_reward',item.get('exposure_reward',0)))
        magic = int(item.get('final_magic_reward',item.get('magic_reward',0)))
        duration = seconds(item['display_seconds'])
        if not duration:
            raise Halt("玩偶时长异常")
        return {'每小时曝光': (exp/duration,exp,magic), '单次曝光': (exp,magic,-duration),
                '每小时魔力':(magic/duration,magic,exp),
                '网页一键放置':(-int(item.get('cooldown_remaining') or 0),)}[mode]
    dolls = [a for a in d['doll_inventory'] if seconds(a['available']) > 0]
    return sorted(dolls,key=value,reverse=True)


def plan_home(d,mode):
    slots = free_slots(d['personal_slots'],uid(d))
    plan = []
    for a in rank(d,mode):
        for _ in range(min(int(a['available']),len(slots)-len(plan))):
            s = slots[len(plan)]
            plan.append(dict(owner_id=s['owner_id'],slot_index=s['slot_index'],doll_key=a['doll_key']))
    return plan


def inspect(d):
    who = uid(d)
    ready, times = [], []
    def add(owner,idx,occ):
        if occ['status']=='collectable':
            ready.append((seconds(occ['time_until_forced']),owner,idx))
        elif occ['status']=='displaying':
            times.append(seconds(occ['time_until_collect']))
        elif occ['status']!='expired':
            raise Halt("未知展出状态，暂停本轮")
    for s in d['personal_slots']:
        if seconds(s['owner_id']) != who:
            raise Halt("个人展柜归属不一致")
        occ = s['occupant']
        if occ and flag(occ.get('viewer_is_occupant')):
            add(who,seconds(s['slot_index']),occ)
        if occ and not flag(occ.get('viewer_is_occupant')) and occ.get('time_until_forced'):
            times.append(seconds(occ['time_until_forced']))
        if flag(s.get('cooldown_active')) and s.get('cooldown_remaining'):
            times.append(seconds(s['cooldown_remaining']))
    for r in d['remote_deployments']:
        owner,idx = seconds(r['owner_id']),seconds(r['slot_index'])
        if not owner or owner==who or not idx:
            raise Halt("外展记录异常")
        add(owner,idx,r)
    for doll in d['doll_inventory']:
        if doll.get('cooldown_remaining'):
            times.append(seconds(doll['cooldown_remaining']))
    return sorted(ready), times


def verify_remote(c,owner,idx):
    target = c.request('view_target',target_id=owner)['target']
    if seconds(target['user_id'])!=owner:
        return False
    for s in target['slots']:
        if (seconds(s['owner_id']),seconds(s['slot_index'])) == (owner,idx):
            occ = s['occupant']
            return bool(occ and flag(occ.get('viewer_is_occupant')) and occ['status']=='collectable')
    return False


def process(c,dry,mode,effect,attempts):
    d = c.request()
    who = uid(d)
    ready,times = inspect(d)
    if dry:
        plan = plan_home(d,mode)
        free = len(free_slots(d['personal_slots'],who))
        count = sum(int(i['available']) for i in rank(d,mode))
        names = {a["doll_key"]:str(a["name"])[:18] for a in d["doll_inventory"]}
        detail = "、".join(f"{p['slot_index']}号 {names[p['doll_key']]}" for p in plan)
        return (f"可收 {len(ready)}，自有空位 {free}，拟上架 {len(plan)}（{detail or '无'}），"
                f"余 {count-len(plan)} 个可用，每轮最多随机匹配 {attempts} 次，预览不发起匹配"),times
    done = set()
    home = away = matches = 0
    note = ""
    def report(state):
        more, upcoming = inspect(state)
        if more:
            upcoming.append(10)
        return f"收回 {len(done)}，自己上架 {home}，随机匹配 {matches} 次，外展上架 {away}{note}",upcoming

    # 每次从最新状态重新确定最紧急的收回项，避免处理旧快照。
    for _ in range(30):
        ready,times = inspect(d)
        if not ready:
            break
        _,owner,idx = ready[0]
        if (owner,idx) in done:
            raise Halt("上一笔收回状态未更新，暂停重复操作")
        if owner!=who and not verify_remote(c,owner,idx):
            return report(d)
        d = c.after(c.request('collect_slot',owner_id=owner,slot_index=idx),'state',who)
        done.add((owner,idx))
    else:
        return report(d)
    if times and min(times) <= 12:
        return report(d)

    plan = plan_home(d,mode)
    if plan:
        d = c.after(c.request('bulk_place_doll',placements=json.dumps(plan,separators=(',',':'))),'state',who)
        wanted = {(int(s['slot_index']),s['doll_key']) for s in plan}
        home = sum(1 for s in d['personal_slots'] if s['occupant'] and flag(s['occupant'].get('viewer_is_occupant'))
                   and (int(s['slot_index']),s['occupant']['doll_key']) in wanted)
        if home!=len(plan):
            raise Halt("自有展位未全部确认，不继续外展，请查看展柜")
    for _ in range(attempts):
        ready,times = inspect(d)
        if ready or (times and min(times) <= 12) or not rank(d,mode):
            break
        if free_slots(d['personal_slots'],who):
            break
        reply = c.request('random_target')
        matches+=1
        if reply.get('state'):
            d = c.after(reply,'state',who)
        target = reply.get('target')
        if not target:
            note = "，本轮未匹配到展台"
            break
        owner = seconds(target['user_id'])
        if owner<=0 or owner==who:
            continue
        slots = free_slots(target['slots'],owner)
        dolls = rank(d,mode)
        if not slots or not dolls:
            continue
        idx = seconds(slots[0]['slot_index'])
        if any(int(r['owner_id'])==owner and int(r['slot_index'])==idx for r in d['remote_deployments']):
            continue
        d = c.after(c.request('place_doll',owner_id=owner,slot_index=idx,
                             doll_key=dolls[0]['doll_key']),'state',who)
        if not any(int(r['owner_id'])==owner and int(r['slot_index'])==idx for r in d['remote_deployments']):
            raise Halt("外展尚未确认，停止继续放置")
        away+=1
    return report(d)

class SiqiShow(_PluginBase):
    plugin_name = TITLE
    plugin_desc = "收取本人到期玩偶，优先自己的展柜，再随机匹配外展。"
    plugin_icon = "Moviepilot_A.png"
    plugin_version = "0.1.0"
    plugin_author = "LHW"
    author_url = ""
    plugin_config_prefix = "siqishow_"
    plugin_order = 62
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
        try:
            self._attempts = min(5,max(0,int(cfg.get("attempts",2))))
        except (TypeError,ValueError):
            self._attempts = 0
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
            {"component":"VAlert","props":{"type":"info","text":"只收取本人可结算展品。先填自己展柜，匹配次数设为 0 可停止新增外展。不回收库存、不拍卖。"}},
            item("VSwitch","enabled","启用定时任务"),
            item("VSwitch","dry","只预览计划，不提交操作"),
            item("VSwitch","once","保存后立即检查一次（需启用）"),
            item("VSelect","mode","放置顺序",items=OPTIONS),
            item("VTextField","attempts","每轮最多随机匹配次数，每次最多放一个",type="number",min=0,max=5),
            item("VTextField","minutes","常规检查间隔（分钟，1 至 30）",type="number",min=1,max=30),
        ]}], dict(enabled=False,dry=True,once=False,mode=OPTIONS[0],minutes=10,attempts=2)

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

