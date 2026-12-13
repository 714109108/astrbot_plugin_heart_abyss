"""孩子成长：事件池抽取 + 档案存储。

纯逻辑，不依赖 AstrBot。main.py 显式加载这个文件。
"""
import os
import json
import hashlib
import random
import time
import functools
import threading
import re

HERE = os.path.dirname(os.path.abspath(__file__))
DATA_DIR = os.path.join(HERE, "data")
STORE_PATH = os.path.join(DATA_DIR, "kids.json")
POOL_BOY = os.path.join(DATA_DIR, "kids_pool.txt")
POOL_GIRL = os.path.join(DATA_DIR, "kids_pool_girl.txt")

_LOCK = threading.RLock()


def _locked(fn):
    """档案是读-改-写，两个会话同时生的时候不加锁会互相盖掉。"""

    @functools.wraps(fn)
    def w(*a, **k):
        with _LOCK:
            return fn(*a, **k)

    return w


# 可在插件设置里改，main.py 启动时调 configure()
CONF = {"life_days": 365, "cooldown": 30, "recent": 3, "page": 80}


def set_data_dir(path):
    """档案存到 AstrBot 的插件数据目录；事件池留在插件目录里，随插件走。"""
    global DATA_DIR, STORE_PATH, POOL_BOY, POOL_GIRL
    DATA_DIR = path
    STORE_PATH = os.path.join(path, "kids.json")
    POOL_BOY = os.path.join(HERE, "data", "kids_pool.txt")
    POOL_GIRL = os.path.join(HERE, "data", "kids_pool_girl.txt")
    _CACHE.clear()


def configure(**kw):
    for k, v in kw.items():
        if v is not None:
            CONF[k] = v

# (阶段名, 人生年龄, 起始天, 结束天)
STAGES = [
    ("婴儿", "0-1", 1, 30),
    ("幼儿·学步", "1-3", 31, 45),
    ("幼儿园", "3-6", 46, 67),
    ("孩童·小学", "6-12", 68, 99),
    ("初中", "12-15", 100, 125),
    ("高中", "15-18", 126, 153),
    ("大学", "18-22", 154, 179),
    ("分支", "23-30", 180, 219),
    ("成家立业", "30-45", 220, 264),
    ("中年", "45-60", 265, 309),
    ("老年", "60-85", 310, 357),
    ("回归自然", "85+", 358, 365),
]
BRANCHES = ["分支·工作", "分支·考研读博", "分支·创业"]

# 每个阶段真的会做、还不会做什么，给模型写事件时当尺子用
STAGE_HINTS = {
    "婴儿": "刚出生几十天。会吃奶、吐奶、惊跳、抓大人的手指、盯人脸看很久。不会翻身、不会坐、不会说话，别写这些。",
    "幼儿·学步": "刚会走路，走不稳。会说几个词，爱摔、爱爬、怕生、什么东西都往嘴里塞。还不会说完整句子。",
    "幼儿园": "能说完整的话，会抢玩具、告状、画涂鸦、唱歌跳舞，偶尔尿裤子。认字不多。",
    "孩童·小学": "上学、写作业、跳绳、丢东西、被老师留堂、养小动物、和同学闹别扭。开始懂事但还会哭。",
    "初中": "长个子、变声、叛逆、偷偷玩手机、有喜欢的同学、和父母顶嘴又和好。",
    "高中": "早自习、晚自习、模拟考、熬夜、压力大、和父母吵完又一起吃饭。",
    "大学": "离家住宿舍、社团、兼职、挂科、放假回家、开始想以后干什么。",
    "分支": "刚进社会的头几年，工作或读书或创业，租房、通勤、加班、第一次拿工资。",
    "成家立业": "谈婚论嫁、买房、婚礼、工作上升期、有自己的孩子、开始照顾老人。",
    "中年": "上有老下有小，体检报告开始有问题，事业到顶或者换方向，孩子长大离家。",
    "老年": "退休、带孙辈、慢性病、老朋友一个个走、爱回忆、学不会新手机。",
    "回归自然": "最后的日子。写安静、具体、不煽情的事，不写死亡场面。",
}


def stage_hint(stage):
    return STAGE_HINTS.get(stage, "")


# ---------- 事件池 ----------
def _parse_pool(path):
    """把 txt 拆成 {段名: [条目]}，里程碑单独一张表。"""
    pool, milestones = {}, []
    try:
        text = open(path, encoding="utf-8").read()
    except OSError:
        return pool, milestones
    cur = None
    in_ms = False
    for line in text.split("\n"):
        s = line.strip()
        if not s:
            continue
        if s.startswith("【"):
            title = s.strip("【】")
            name = title.split("（")[0].replace("条", "").strip()
            name = re.sub(r"\d+条$", "", name).strip()
            in_ms = name.startswith("里程碑")
            cur = None if in_ms else name
            pool.setdefault(cur, []) if cur else None
            continue
        if in_ms:
            cells = [c.strip() for c in s.strip("|").split("|")] if s.startswith("|") else [
                x for x in re.split(r"\s{2,}", s) if x.strip()]
            if len(cells) >= 3 and cells[0].isdigit():
                milestones.append({"day": int(cells[0]), "age": cells[1], "text": cells[2]})
            continue
        m = re.match(r"^\d+\.\s*(.+)$", s)
        if m and cur:
            pool.setdefault(cur, []).append(m.group(1).strip())
    return pool, milestones


_CACHE = {}


def pool_for(gender, branch=None):
    key = (gender, branch)
    if key in _CACHE:
        return _CACHE[key]
    path = POOL_GIRL if gender == "f" else POOL_BOY
    pool, ms = _parse_pool(path)
    # 池里段名是「分支·工作」这种，抽的时候按 STAGES 的「分支」取，得先接上
    src = pool.get(branch) or pool.get("分支·工作")
    if src:
        pool["分支"] = src
    _CACHE[key] = (pool, ms)
    return _CACHE[key]


BD_POOL = os.path.join(HERE, "data", "birthday_pool.txt")


def _bd_pool():
    """生日文案池，两段：【生日】平常那岁，【末次】最后一个生日。改文件即生效。"""
    key = "_bd"
    try:
        m = os.path.getmtime(BD_POOL)
    except OSError:
        return {"生日": [], "末次": []}
    hit = _CACHE.get(key)
    if hit and hit[0] == m:
        return hit[1]
    pool, _ = _parse_pool(BD_POOL)
    out = {"生日": pool.get("生日") or [], "末次": pool.get("末次") or []}
    _CACHE[key] = (m, out)
    return out


def bd_text(n, last=False):
    import random as _r
    arr = _bd_pool().get("末次" if last else "生日") or []
    if not arr:
        return ("最后一个生日，蜡烛一根根吹完。" if last else "满 %s 岁了。" % n)
    return _r.choice(arr).replace("{n}", str(n))


def stages_of(life=None):
    """阶段表按这个孩子的一生天数等比缩放；365 天就是原表。"""
    try:
        life = int(life or CONF.get("life_days") or 365)
    except (TypeError, ValueError):
        life = 365
    life = max(1, life)
    if life == 365:
        return STAGES
    k = life / 365.0
    out = []
    prev = 0
    for idx, (name, age, lo, hi) in enumerate(STAGES):
        nlo = prev + 1
        nhi = int(round(hi * k))
        if nhi < nlo:
            nhi = nlo
        if idx == len(STAGES) - 1:
            nhi = max(nhi, life)
        out.append((name, age, nlo, nhi))
        prev = nhi
    return out


def stage_for(day, life=None):
    table = stages_of(life)
    for name, age, lo, hi in table:
        if lo <= day <= hi:
            return name, age, lo, hi
    name, age, lo, hi = table[-1]
    return name, age, lo, hi


def age_text(day, life=None):
    """按阶段线性插位，给一句人话年龄。"""
    name, age, lo, hi = stage_for(day, life)
    day = max(lo, min(hi, day))      # 生涯到顶就停在最后一天，别拿超出的天数往外推（会算出 900 多岁）
    a0, a1 = [float(x) for x in age.replace("+", "").split("-")] if "-" in age else (float(age.replace("+", "")), float(age.replace("+", "")) + 2)
    span = max(1, hi - lo)
    v = a0 + (a1 - a0) * ((day - lo) / span)
    years = int(v)
    months = int((v - years) * 12)
    if years <= 0:
        return f"{max(1, int(v * 12))} 个月"
    return f"{years} 岁" + (f" {months} 个月" if months else "")


# ---------- 存储 ----------
SCHEMA_VERSION = 1          # 档案结构版本；动字段就加一，_load 里对着迁移
STAGE_SCHEMA = 2            # 阶段表版本；STAGES 的天数分配一改就加一，_load 里按新表重算


def _recalc_stages(d):
    """按当前 STAGES 把老记录的 stage / age 重算一遍；返回是否有改动。"""
    changed = False
    for c in d.get("children") or []:
        life = life_of(c)
        for r in c.get("records") or []:
            day = r.get("day")
            if not isinstance(day, int):
                continue
            st = stage_for(day, life)[0]
            if r.get("stage") != st:
                r["stage"] = st
                changed = True
            if not r.get("ms"):
                a = age_text(day, life)
                if a and r.get("age") != a:
                    r["age"] = a
                    changed = True
    return changed


def _load():
    try:
        d = json.load(open(STORE_PATH, encoding="utf-8"))
    except (OSError, ValueError):
        return {"children": [], "schema": SCHEMA_VERSION}
    if not isinstance(d, dict) or not isinstance(d.get("children"), list):
        return {"children": [], "schema": SCHEMA_VERSION}
    dirty = False
    if d.get("schema") != SCHEMA_VERSION:
        d["schema"] = SCHEMA_VERSION      # 老档没有版本号，就地补上，不动数据
        dirty = True
    if d.get("stage_schema") != STAGE_SCHEMA:
        try:
            _recalc_stages(d)
        except Exception:
            pass
        d["stage_schema"] = STAGE_SCHEMA  # 阶段表换过，老记录按新表对齐
        dirty = True
    if dirty:
        try:
            _save(d)
        except Exception:
            pass
    return d


def _save(d):
    os.makedirs(DATA_DIR, exist_ok=True)
    tmp = STORE_PATH + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(d, f, ensure_ascii=False, indent=1)
    os.replace(tmp, STORE_PATH)


@_locked
def list_children(umo=None):
    d = _load()
    out = [c for c in d["children"] if not umo or c.get("umo") == umo]
    changed = False
    for c in out:
        if catch_up(c):
            changed = True
    if changed:
        _save(d)
    return out


@_locked
def get_child(cid):
    d = _load()
    for c in d["children"]:
        if c["id"] == cid:
            if catch_up(c):
                _save(d)
            return c
    return None


@_locked
def create_child(umo, born=None, name="", gender=None, avatar="", parent=""):
    """parent 填父辈的孩子 id 就是下一代，不填就是第一代（0）。"""
    d = _load()
    born = float(born or time.time())
    gen = 0
    if parent:
        for p in d["children"]:
            if p["id"] == parent:
                gen = int(p.get("generation") or 0) + 1
                break
        else:
            parent = ""
    c = {
        "id": "k%d%03d" % (int(born), random.randint(0, 999)),
        "umo": umo,
        "name": name or "",
        "gender": gender or random.choice(["f", "m"]),
        "branch": random.choice(BRANCHES),
        "avatar": avatar,
        "born": born,
        "life_days": int(CONF["life_days"]),
        "records": [],
        "ms_done": [],
        "last_day": 0,
        "parent": parent or "",
        "generation": gen,
        "traits": inherit_traits(_traits_of_raw(d, parent)) if parent else roll_traits(),
    }
    d["children"].append(c)
    catch_up(c, texts={} if AI_MODE else None)   # 模型模式只写出生那条，其余等模型来写
    _save(d)
    return c


@_locked
def update_child(cid, **fields):
    d = _load()
    for c in d["children"]:
        if c["id"] == cid:
            for k in ("name", "avatar", "gender"):
                if fields.get(k) is not None:
                    c[k] = fields[k]
            _save(d)
            return c
    return None


@_locked
def add_record(cid, text="", photos=None):
    """主人手动记一条。photos 是这本相册里的文件名，图已经在相册里了。"""
    d = _load()
    for c in d["children"]:
        if c["id"] != cid:
            continue
        catch_up(c)
        day = min(day_now(c), life_of(c))
        stage, age, lo, hi = stage_for(day, life_of(c))
        rec = {"day": day, "age": age, "stage": stage,
               "text": (text or "").strip()[:240] or "记了一条。", "ms": 0, "manual": 1}
        ph = [str(x) for x in (photos or []) if x][:9]
        if ph:
            rec["photos"] = ph
        c["records"].append(rec)
        _save(d)
        return rec
    return None


@_locked
def delete_child(cid):
    d = _load()
    n = len(d["children"])
    d["children"] = [c for c in d["children"] if c["id"] != cid]
    _save(d)
    return len(d["children"]) < n


def life_of(c):
    """每个孩子怀上那天就把寿命定死，之后改设置不影响已怀上的。"""
    v = c.get("life_days")
    if v is None:
        v = int(CONF["life_days"])
        c["life_days"] = v
    return int(v)


def day_now(c, now=None):
    now = now or time.time()
    return max(1, int((now - float(c["born"])) // 86400) + 1)


AI_MODE = False             # True 时缺的天不抽池子，等模型来写（main 里按配置打开）


def set_ai_mode(on):
    global AI_MODE
    AI_MODE = bool(on)


def pending_days(c, now=None):
    """还差哪几天没写（只算，不改档）。给模型续写用。"""
    today = min(life_of(c), day_now(c, now))
    last = int(c.get("last_day") or 0)
    if last >= today:
        return []
    pool, ms = pool_for(c.get("gender", "f"), c.get("branch"))
    life = life_of(c)
    out = []
    for day in range(last + 1, today + 1):
        stage, age, lo, hi = stage_for(day, life)
        is_ms = any(m["day"] == day and day not in c.get("ms_done", []) for m in ms)
        is_bd = bool(life > 0 and day % life == 0 and day not in c.get("bd_done", []))
        out.append({"day": day, "stage": stage, "age": age_text(day, life), "ms": is_ms, "bd": is_bd})
    return out


@_locked
def apply_ai_texts(cid, texts):
    """把模型写好的 {天: 文本} 落进档案，剩下的天照旧走池子。"""
    d = _load()
    for c in d["children"]:
        if c["id"] != cid:
            continue
        made = catch_up(c, texts=texts or {})
        _save(d)
        return made
    return []


# 孩子会说话以后，偶尔自己冒一句。只用阶段和名字，不带任何一家人的设定，谁都能用。
SAY_POOL = {
    "幼儿园": ["{name}拽着衣角：「你看我自己穿的鞋，穿反了也没关系。」",
               "{name}举着一张画：「这个是爸爸，这个是妈妈，这个是我，我最高。」",
               "{name}趴在门框上：「今天能不能不睡觉，就再玩一小会儿。」"],
    "孩童·小学": ["{name}一路小跑进来：「老师今天夸我了，就一句。」",
                  "{name}把书包往地上一放：「作业真写完了。」",
                  "{name}小声说：「同学都有那个，我没有也行。」"],
    "初中": ["{name}戴着耳机，只摘下一边：「嗯，知道了。」",
             "{name}把门开一条缝：「同学叫我出去一会儿，就一会儿。」",
             "{name}把手机往回一缩：「你别看。」"],
    "高中": ["{name}揉着眼：「再睡五分钟，真的五分钟。」",
             "{name}把卷子摊开又合上：「考砸了，别问了。」",
             "{name}：「等我考完，我们去吃顿好的。」"],
    "大学": ["{name}发来一句：「钱够花，别转了。」",
             "{name}：「这周不回去了，社团有事。」",
             "{name}半夜打电话来：「宿舍有点冷。」"],
    "分支": ["{name}：「工作有点累，还行。」",
             "{name}：「过年回来。」"],
    "成家立业": ["{name}：「忙完这阵就回去看你。」",
                 "{name}抱着孩子：「你抱抱，他认生。」"],
    "中年": ["{name}：「体检报告我看了，你别瞎想。」",
             "{name}：「你血压量了没有。」"],
    "老年": ["{name}：「别老熬夜。」", "{name}：「今天想起以前的事了。」"],
}


def say_text(c):
    """当前阶段能说的一句；说不出来就给空串。"""
    try:
        life = life_of(c)
        day = min(day_now(c), life)
    except Exception:
        return ""
    if day < 1:
        return ""
    stage = stage_for(day, life)[0]
    lines = SAY_POOL.get(stage) or []
    if not lines:
        return ""
    # 上了年纪会提起小时候，用的是这个孩子自己的里程碑，不编别人家的事
    if stage in ("中年", "老年"):
        old = [r for r in (c.get("records") or []) if r.get("ms") and r.get("text")]
        if old and random.random() < 0.1:
            it = random.choice(old)
            body = str(it["text"]).strip().rstrip("。")
            name_ = str(c.get("name") or "").strip()
            if name_ and body.startswith(name_):
                body = body[len(name_):].lstrip("，, ")
            line = f"{name_}：「第 {it['day']} 天的事我还记得，{body}。」"
            if line != c.get("say_last"):
                return line
    cand = [x for x in lines if x != c.get("say_last")] or lines
    line = random.choice(cand).replace("{name}", str(c.get("name") or "").strip() or "孩子")
    return line


def say_ready(c, hours=6, now=None):
    """冷却到了没有，到点就说一句。"""
    now = now or time.time()
    try:
        gap = float(hours or 6) * 3600
    except (TypeError, ValueError):
        gap = 6 * 3600
    return now - float(c.get("say_ts") or 0) >= gap


@_locked
def mark_say(cid, now=None, text=""):
    d = _load()
    for c in d["children"]:
        if c["id"] == cid:
            c["say_ts"] = float(now or time.time())
            if text:
                c["say_last"] = str(text)[:200]
            _save(d)
            return True
    return False


@_locked
def add_chatter(cid, text, day=None):
    """把聊天里提到这个孩子的话记一句，最多留 8 句，给续写当背景。"""
    d = _load()
    for c in d["children"]:
        if c["id"] != cid:
            continue
        text = str(text or "").strip()[:100]
        if not text:
            return False
        got = c.setdefault("chatter", [])
        if got and got[-1].get("t") == text:
            return False
        got.append({"d": int(day or c.get("last_day") or 0), "t": text})
        c["chatter"] = got[-8:]
        _save(d)
        return True
    return False


def chatter(cid):
    d = _load()
    for c in d["children"]:
        if c["id"] == cid:
            return list(c.get("chatter") or [])
    return []


def pending_memory(cid):
    """里程碑和生日里，还没写进长期记忆的那些。"""
    d = _load()
    for c in d["children"]:
        if c["id"] != cid:
            continue
        done = set(c.get("mem_done") or [])
        out = []
        for r in c["records"]:
            kind = "ms" if r.get("ms") else ("bd" if r.get("bd") else "")
            if not kind:
                continue
            key = f"{r['day']}:{kind}"
            if key in done:
                continue
            out.append({"key": key, "day": r["day"], "age": r.get("age") or "",
                        "text": r["text"], "kind": kind})
        # 走完了这件事也只写一次，结局按这一生攒的东西推，不掷骰子
        if "end" not in done:
            life = life_of(c)
            if day_now(c) > life:
                try:
                    e = ending_of(c, _siblings(c))
                except Exception:
                    e = None
                if e:
                    out.append({"key": "end", "day": life,
                                "age": age_text(life, life),
                                "text": e["text"], "kind": "end"})
        return out
    return []


@_locked
def mark_memory(cid, keys):
    """记下这几条已经写进长期记忆了，别再写第二遍。"""
    d = _load()
    for c in d["children"]:
        if c["id"] != cid:
            continue
        got = c.setdefault("mem_done", [])
        for k in keys or []:
            if k not in got:
                got.append(k)
        _save(d)
        return len(got)
    return 0


@_locked
def fill_rest(cid):
    """模型没写到的天，用池子补齐，别让档案卡在中间。"""
    d = _load()
    for c in d["children"]:
        if c["id"] != cid:
            continue
        made = catch_up(c, pool_only=True)
        _save(d)
        return made
    return []


def catch_up(c, now=None, texts=None, pool_only=False):
    """补齐缺的天数。texts 给了就用那天的文本；给了 texts 但缺当天的，停在那天等模型，不抽池子。"""
    today = min(life_of(c), day_now(c, now))
    last = int(c.get("last_day") or 0)
    if last >= today:
        return []
    if texts is None and AI_MODE and not pool_only:
        texts = {}                     # 模型模式：普通天没文本就停，不抢着抽池子
    pool, ms = pool_for(c.get("gender", "f"), c.get("branch"))
    used = {r["text"] for r in c["records"]}
    recent = [r["text"] for r in c["records"][-CONF["cooldown"]:]] if CONF["cooldown"] else []
    made = []
    life = life_of(c)
    for day in range(last + 1, today + 1):
        stage, age, lo, hi = stage_for(day, life)
        ms_done = c.setdefault("ms_done", [])
        hit = next((m for m in ms if m["day"] == day and m["day"] not in ms_done), None)
        rec = None
        if hit:
            rec = {"day": day, "age": hit["age"], "stage": stage, "text": hit["text"], "ms": 1}
            ms_done.append(day)
        else:
            ext = (texts or {}).get(day)
            if ext:
                rec = {"day": day, "age": age_text(day, life), "stage": stage,
                       "text": str(ext)[:240], "ms": 0, "ai": 1}
            elif texts is not None:
                break                       # 走模型那边，这天还没写，回头再补
            else:
                items = pool.get(stage) or pool.get("婴儿") or []
                cand = [x for x in items if x not in used and x not in recent]
                if not cand:
                    cand = [x for x in items if x not in recent] or items
                if cand:
                    rec = {"day": day, "age": age_text(day, life), "stage": stage,
                           "text": random.choice(cand), "ms": 0}
        if not rec:
            break
        # 生日特写：一年一条，第 life 天是最后一个生日。生日占当天唯一一条，别一天两条
        if life > 0 and day % life == 0 and day not in c.setdefault("bd_done", []):
            nn = day // life
            if not rec.get("ms"):
                rec["text"] = bd_text(nn, day >= life)
            rec["bd"] = 1
            rec["n"] = nn
            c["bd_done"].append(day)
        c["records"].append(rec)
        used.add(rec["text"])
        recent.append(rec["text"])
        recent[:] = recent[-CONF["cooldown"]:] if CONF["cooldown"] else []
        made.append(rec)
        c["last_day"] = day
    return made


# 下一代自动起名用，中性、好念，谁都能用；撞名会顺延
KID_NAMES = ["小禾", "阿念", "小舟", "青禾", "阿迟", "小满", "阿箬", "小竹",
             "阿禾", "小念", "阿舟", "小穗", "小鹿"]


# 伴侣名字池，只用来给叙述一个着落，不建档案、不进家谱
PARTNER_F = ["阿岚", "阿月", "阿棠", "小枝", "阿夏", "小笙"]
PARTNER_M = ["阿岸", "阿川", "阿岭", "阿石", "小舟", "阿野"]


# 四个特质，0-100，第一代随机，下一代从父辈身上带一点走
TRAITS = ("look", "body", "mind", "gift")
TRAIT_WORDS = {
    "look": [(70, "眉眼清楚"), (40, "长得普通"), (0, "不那么起眼")],
    "body": [(70, "身子骨结实"), (40, "不算壮实"), (0, "从小体弱")],
    "mind": [(70, "性子烈"), (40, "脾气平和"), (0, "蔫蔫的")],
    "gift": [(70, "手上有巧劲"), (40, "学得一般"), (0, "学东西慢半拍")],
}


def trait_word(key, value):
    for line, word in TRAIT_WORDS.get(key) or []:
        if value >= line:
            return word
    return ""


def roll_traits():
    return {k: random.randint(30, 70) for k in TRAITS}


def inherit_traits(parent):
    """父辈每项 ±12 浮动，落在 10-95 之间，偶尔跳一下也跳不远。"""
    parent = parent or {}
    out = {}
    for k in TRAITS:
        base_v = int(parent.get(k) or 50)
        out[k] = max(10, min(95, base_v + random.randint(-12, 12)))
    return out


def stable_traits(cid):
    """老档没有 traits：按 id 算一份固定的，什么时候看都一样，不会每次刷新都换一副样子。"""
    seed = int(hashlib.md5(str(cid or "").encode("utf-8")).hexdigest()[:8], 16)
    rnd = random.Random(seed)
    return {k: rnd.randint(30, 70) for k in TRAITS}


def traits_of(c):
    got = c.get("traits") or {}
    if not got:
        return stable_traits(c.get("id"))
    return {k: int(got.get(k) or 50) for k in TRAITS}


def trait_text(c):
    """一句人话，给提示词和卡片用。"""
    tr = traits_of(c)
    return "，".join(trait_word(k, tr[k]) for k in TRAITS if trait_word(k, tr[k]))


def partner_name(child, kids=()):
    """按孩子的性别配一个伴侣名字，撞了现有名字就换一个。"""
    used = {str(k.get("name") or "") for k in kids} | {str(k.get("partner") or "") for k in kids}
    pool = PARTNER_M if (child.get("gender") == "f") else PARTNER_F
    for n in pool:
        if n not in used:
            return n
    return pool[0]


@_locked
def set_partner(cid, name):
    d = _load()
    for c in d["children"]:
        if c["id"] == cid:
            c["partner"] = str(name or "")[:20]
            _save(d)
            return True
    return False


def next_name(kids):
    used = {str(k.get("name") or "") for k in kids}
    for n in KID_NAMES:
        if n not in used:
            return n
    return f"小{len(kids) + 1}"


@_locked
def mark_offspring(cid):
    d = _load()
    for c in d["children"]:
        if c["id"] == cid:
            c["offspring"] = 1
            _save(d)
            return True
    return False


def tree(umo=None, kids=None):
    """把同一窝的孩子按 parent 拼成一棵树，父辈在前，孤儿照样挂在根上。"""
    kids = kids if kids is not None else list_children(umo)
    by_id = {k["id"]: {"id": k["id"], "name": k.get("name") or "", "gender": k.get("gender"),
                       "generation": int(k.get("generation") or 0),
                       "avatar": k.get("avatar") or "",
                       "partner": k.get("partner") or "",
                       "day": len(k.get("records") or []),
                       "kids": []} for k in kids}
    roots = []
    for k in kids:
        node = by_id[k["id"]]
        pid = k.get("parent") or ""
        if pid and pid in by_id and pid != k["id"]:
            by_id[pid]["kids"].append(node)
        else:
            roots.append(node)
    return roots


def tree_text(umo=None, kids=None):
    """家谱的文字版，缩进两层起步，多代也看得清。"""
    lines = []

    def walk(node, depth):
        pad = "  " * depth
        lines.append(f"{pad}{node['name'] or '孩子'}（第 {node['generation'] + 1} 代）")
        for k in node.get("kids") or []:
            walk(k, depth + 1)

    for root in tree(umo, kids):
        walk(root, 0)
    return "\n".join(lines)


# 结局按这一生攒下来的东西推，不掷骰子：里程碑、生日、被提起、有没有后来人
ENDINGS = [
    ("quiet", "走得很安静。窗还开着，屋里的东西都归了原位。"),
    ("warm", "床边有人守着。话说到一半，人就睡着了。"),
    ("full", "屋里一直有人进出。走的时候，手是暖的。"),
]


def life_score(c, kids=()):
    recs = c.get("records") or []
    ms = sum(1 for r in recs if r.get("ms"))
    bd = sum(1 for r in recs if r.get("bd"))
    mine = [k for k in (kids or []) if (k.get("parent") or "") == c["id"]]
    chat = len(c.get("chatter") or [])
    life = max(1, life_of(c))
    rec_rate = len(recs) / float(life)          # 一生记得多密，正常一天一条就是 1
    ms_rate = ms / (life / 60.0)                # 里程碑密度，正常约每 60 天一条
    score = (45 * min(1.0, rec_rate) + 25 * min(1.0, ms_rate / 3.0)
             + 20 * min(1.0, len(mine) / 2.0) + 10 * min(1.0, chat / 8.0))
    return {"ms": ms, "bd": bd, "records": len(recs), "kids": len(mine),
            "chatter": chat, "score": round(score, 1)}


def ending_of(c, kids=()):
    sc = life_score(c, kids)
    if sc["score"] < 50:
        key, text = ENDINGS[0]
    elif sc["score"] < 80:
        key, text = ENDINGS[1]
    else:
        key, text = ENDINGS[2]
    return {"key": key, "text": text, "score": sc["score"], "detail": sc}


def summary(c):
    raw = day_now(c)
    life = life_of(c)
    day = min(raw, life)
    stage, age, lo, hi = stage_for(day, life)
    return {
        "id": c["id"], "name": c["name"], "gender": c["gender"], "avatar": c["avatar"],
        "born": c["born"], "day": day, "stage": stage, "age": age_text(day, life),
        "alive": raw <= life, "total": len(c["records"]),
        "recent": c["records"][-CONF["recent"]:][::-1],
        # 最近一次里程碑，卡片顶上单独显示；没有就是 null
        "last_ms": next((r for r in reversed(c["records"]) if r.get("ms")), None),
        # 生日：passed 过一次了没，next 还有几天，last 最近那条生日记录
        "bd": _bd_info(c, day, life),
        "parent": c.get("parent") or "",
        "generation": int(c.get("generation") or 0),
        "partner": c.get("partner") or "",
        "traits": traits_of(c),
        "trait_text": trait_text(c),
        "ending": (None if raw <= life else ending_of(c, _siblings(c))),
    }


def _traits_of_raw(d, cid):
    for c in d.get("children") or []:
        if c["id"] == cid:
            return c.get("traits") or stable_traits(cid)
    return {}


def _siblings(c):
    d = _load()
    return [k for k in d.get("children") or [] if k.get("umo") == c.get("umo")]


def _bd_info(c, day, life):
    if life <= 0:
        return None
    nxt = ((day // life) + 1) * life
    last = next((r for r in reversed(c["records"]) if r.get("bd")), None)
    # 下一次生日若已越过这一生（例如最后一天那次），就没有下一次了
    return {"life": life, "next": (max(0, nxt - day) if nxt <= life else None),
            "last": last,
            "last_n": last.get("n") if last else 0}
