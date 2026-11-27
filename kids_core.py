"""汐灵成长：事件池抽取 + 档案存储。

纯逻辑，不依赖 AstrBot。main.py 显式加载这个文件。
"""
import os
import json
import random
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
    ("婴儿", "0-1", 1, 40),
    ("幼儿·学步", "1-3", 41, 57),
    ("幼儿园", "3-6", 58, 90),
    ("孩童·小学", "6-12", 91, 150),
    ("初中", "12-15", 151, 195),
    ("高中", "15-18", 196, 250),
    ("大学", "18-22", 251, 295),
    ("分支", "23-30", 296, 330),
    ("成家立业", "30-45", 331, 344),
    ("中年", "45-60", 345, 355),
    ("老年", "60-85", 356, 363),
    ("回归自然", "85+", 364, 365),
]
BRANCHES = ["分支·工作", "分支·考研读博", "分支·创业"]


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


def stage_for(day):
    for name, age, lo, hi in STAGES:
        if lo <= day <= hi:
            return name, age, lo, hi
    return STAGES[-1][0], STAGES[-1][1], STAGES[-1][2], STAGES[-1][3]


def age_text(day):
    """按阶段线性插位，给一句人话年龄。"""
    name, age, lo, hi = stage_for(day)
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


def _load():
    try:
        d = json.load(open(STORE_PATH, encoding="utf-8"))
    except (OSError, ValueError):
        return {"children": [], "schema": SCHEMA_VERSION}
    if not isinstance(d, dict) or not isinstance(d.get("children"), list):
        return {"children": [], "schema": SCHEMA_VERSION}
    if d.get("schema") != SCHEMA_VERSION:
        d["schema"] = SCHEMA_VERSION      # 老档没有版本号，就地补上，不动数据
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
def create_child(umo, born=None, name="", gender=None, avatar=""):
    d = _load()
    born = float(born or __import__("time").time())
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
    }
    d["children"].append(c)
    catch_up(c)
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
def delete_child(cid):
    d = _load()
    n = len(d["children"])
    d["children"] = [c for c in d["children"] if c["id"] != cid]
    _save(d)
    return len(d["children"]) < n


def life_of(c):
    """每个汐灵凝成那天就把寿命定死，之后改设置不影响已凝成的。"""
    v = c.get("life_days")
    if v is None:
        v = int(CONF["life_days"])
        c["life_days"] = v
    return int(v)


def day_now(c, now=None):
    now = now or __import__("time").time()
    return max(1, int((now - float(c["born"])) // 86400) + 1)


def catch_up(c, now=None):
    """把缺的天数补齐。惰性调用，不靠定时任务。"""
    today = min(life_of(c), day_now(c, now))
    last = int(c.get("last_day") or 0)
    if last >= today:
        return []
    pool, ms = pool_for(c.get("gender", "f"), c.get("branch"))
    used = {r["text"] for r in c["records"]}
    recent = [r["text"] for r in c["records"][-CONF["cooldown"]:]] if CONF["cooldown"] else []
    made = []
    for day in range(last + 1, today + 1):
        stage, age, lo, hi = stage_for(day)
        hit = next((m for m in ms if m["day"] == day and m["day"] not in c["ms_done"]), None)
        if hit:
            rec = {"day": day, "age": hit["age"], "stage": stage, "text": hit["text"], "ms": 1}
            c["ms_done"].append(day)
        else:
            items = pool.get(stage) or pool.get("婴儿") or []
            cand = [x for x in items if x not in used and x not in recent]
            if not cand:
                cand = [x for x in items if x not in recent] or items
            if not cand:
                continue
            rec = {"day": day, "age": age_text(day), "stage": stage, "text": random.choice(cand), "ms": 0}
        c["records"].append(rec)
        used.add(rec["text"])
        recent.append(rec["text"])
        recent[:] = recent[-CONF["cooldown"]:] if CONF["cooldown"] else []
        made.append(rec)
    c["last_day"] = today
    return made


def summary(c):
    raw = day_now(c)
    life = life_of(c)
    day = min(raw, life)
    stage, age, lo, hi = stage_for(day)
    return {
        "id": c["id"], "name": c["name"], "gender": c["gender"], "avatar": c["avatar"],
        "born": c["born"], "day": day, "stage": stage, "age": age_text(day),
        "alive": raw <= life, "total": len(c["records"]),
        "recent": c["records"][-CONF["recent"]:][::-1],
    }
