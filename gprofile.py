# -*- coding: utf-8 -*-
"""群聊用户画像：只记来找她说过话的人，每人存一句话画像。

存储用 sqlite（WAL），一条消息一次小事务，不再整文件重写。
老版本留下的 group_profiles.json 会在第一次打开时导入，导完改名留底。
"""
import json
import os
import sqlite3
import threading
import time

MAX_GROUPS = 30          # 最多记这么多个群，满了丢最久没动静的
KEEP_PER_GROUP = 200     # 一个群最多记这么多人（按最近活跃留）
SAMPLES = 10             # 每人留这么几条最近发言，给生成画像用
SAMPLE_LEN = 100         # 单条发言留这么长

_LOCK = threading.RLock()
_CONN = {}
_SCHEMA = """
CREATE TABLE IF NOT EXISTS groups(
  gid TEXT PRIMARY KEY,
  name TEXT DEFAULT '',
  t TEXT DEFAULT ''
);
CREATE TABLE IF NOT EXISTS users(
  gid TEXT NOT NULL,
  uid TEXT NOT NULL,
  name TEXT DEFAULT '',
  n INTEGER DEFAULT 0,
  t TEXT DEFAULT '',
  note TEXT DEFAULT '',
  auto TEXT DEFAULT '',
  note_t TEXT DEFAULT '',
  PRIMARY KEY(gid, uid)
);
CREATE TABLE IF NOT EXISTS samples(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  gid TEXT NOT NULL,
  uid TEXT NOT NULL,
  text TEXT DEFAULT '',
  t TEXT DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_samples_user ON samples(gid, uid, id);
"""


def path_of(data_dir: str) -> str:
    """数据库放这儿；同目录的 group_profiles.json 是上一版数据。"""
    return os.path.join(data_dir, "group_profiles.db")


def _now() -> str:
    return time.strftime("%Y-%m-%d %H:%M")


def _db(path: str) -> sqlite3.Connection:
    with _LOCK:
        conn = _CONN.get(path)
        if conn is not None:
            return conn
        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
        conn = sqlite3.connect(path, timeout=10.0, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        try:
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("PRAGMA synchronous=NORMAL")
        except Exception:
            pass
        conn.executescript(_SCHEMA)
        conn.commit()
        _CONN[path] = conn
        _migrate_json(conn, path)
        return conn


def _migrate_json(conn: sqlite3.Connection, path: str) -> None:
    """上一版的 json 导进来一次，导完改名为 .migrated，不删。"""
    old = os.path.join(os.path.dirname(path) or ".", "group_profiles.json")
    if not os.path.exists(old):
        return
    try:
        with open(old, encoding="utf-8") as f:
            d = json.load(f)
        groups = d.get("groups") if isinstance(d, dict) else None
        if not isinstance(groups, dict):
            groups = {}
        for gid, g in groups.items():
            if not isinstance(g, dict):
                continue
            conn.execute("INSERT OR REPLACE INTO groups(gid,name,t) VALUES(?,?,?)",
                         (str(gid), str(g.get("name") or "")[:40], str(g.get("t") or "")))
            users = g.get("users") if isinstance(g.get("users"), dict) else {}
            for uid, u in users.items():
                if not isinstance(u, dict):
                    continue
                conn.execute(
                    "INSERT OR REPLACE INTO users(gid,uid,name,n,t,note,auto,note_t) VALUES(?,?,?,?,?,?,?,?)",
                    (str(gid), str(uid), str(u.get("name") or "")[:24], int(u.get("n") or 0),
                     str(u.get("t") or ""), str(u.get("note") or "")[:800],
                     str(u.get("auto") or "")[:400], str(u.get("note_t") or "")))
                smp = u.get("s") if isinstance(u.get("s"), list) else []
                for s in smp[-SAMPLES:]:
                    conn.execute("INSERT INTO samples(gid,uid,text,t) VALUES(?,?,?,?)",
                                 (str(gid), str(uid), str(s)[:SAMPLE_LEN], str(u.get("t") or "")))
        conn.commit()
        os.replace(old, old + ".migrated")
    except Exception:
        pass


def close_all() -> None:
    with _LOCK:
        for conn in list(_CONN.values()):
            try:
                conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            except Exception:
                pass
            try:
                conn.commit()
                conn.close()
            except Exception:
                pass
        _CONN.clear()


def record(path: str, gid: str, gname: str, uid: str, uname: str, text: str,
           keep: int = KEEP_PER_GROUP) -> bool:
    """记一条：这个人来找她说过话。"""
    gid, uid = str(gid or "").strip(), str(uid or "").strip()
    text = " ".join(str(text or "").split())
    if not gid or not uid or not text:
        return False
    now = _now()
    with _LOCK:
        conn = _db(path)
        try:
            # 群名只在这次带了非空值时才更新，别把原本记着的名字冲掉
            conn.execute(
                "INSERT INTO groups(gid,name,t) VALUES(?,?,?) "
                "ON CONFLICT(gid) DO UPDATE SET "
                "name=CASE WHEN excluded.name<>'' THEN excluded.name ELSE groups.name END, "
                "t=excluded.t",
                (gid, str(gname or "")[:40], now))
            row = conn.execute("SELECT n FROM users WHERE gid=? AND uid=?", (gid, uid)).fetchone()
            n = (int(row["n"]) if row else 0) + 1
            # 昵称只有这次拿到了才更新；拿不到就留着上次的名字，别写成 QQ 号
            conn.execute(
                "INSERT INTO users(gid,uid,name,n,t) VALUES(?,?,?,?,?) "
                "ON CONFLICT(gid,uid) DO UPDATE SET "
                "name=CASE WHEN excluded.name<>'' THEN excluded.name ELSE users.name END, "
                "n=excluded.n, t=excluded.t",
                (gid, uid, str(uname or "").strip()[:24], n, now))
            conn.execute("INSERT INTO samples(gid,uid,text,t) VALUES(?,?,?,?)",
                         (gid, uid, text[:SAMPLE_LEN], now))
            conn.execute("DELETE FROM samples WHERE gid=? AND uid=? AND id NOT IN "
                         "(SELECT id FROM samples WHERE gid=? AND uid=? ORDER BY id DESC LIMIT ?)",
                         (gid, uid, gid, uid, SAMPLES))
            # 超员的挤掉，连他的样本一起删，别留孤儿
            conn.execute("DELETE FROM users WHERE gid=? AND uid NOT IN "
                         "(SELECT uid FROM users WHERE gid=? ORDER BY t DESC, n DESC LIMIT ?)",
                         (gid, gid, max(20, int(keep or KEEP_PER_GROUP))))
            conn.execute("DELETE FROM samples WHERE gid=? AND uid NOT IN "
                         "(SELECT uid FROM users WHERE gid=?)", (gid, gid))
            # 群数超了：样本、人、群三张表一起裁，不然废样本会在库里越堆越多
            conn.execute("DELETE FROM samples WHERE gid NOT IN "
                         "(SELECT gid FROM groups ORDER BY t DESC LIMIT ?)", (MAX_GROUPS,))
            conn.execute("DELETE FROM users WHERE gid NOT IN "
                         "(SELECT gid FROM groups ORDER BY t DESC LIMIT ?)", (MAX_GROUPS,))
            conn.execute("DELETE FROM groups WHERE gid NOT IN "
                         "(SELECT gid FROM groups ORDER BY t DESC LIMIT ?)", (MAX_GROUPS,))
            conn.commit()
            return True
        except Exception:
            try:
                conn.rollback()
            except Exception:
                pass
            return False


def groups_list(path: str) -> list:
    with _LOCK:
        conn = _db(path)
        rows = conn.execute(
            "SELECT g.gid, g.name, g.t, COUNT(u.uid) AS n, COALESCE(SUM(u.n),0) AS msg "
            "FROM groups g LEFT JOIN users u ON u.gid=g.gid GROUP BY g.gid "
            "ORDER BY g.t DESC").fetchall()
        return [{"gid": r["gid"], "name": r["name"] or r["gid"], "t": r["t"] or "",
                 "n": int(r["n"] or 0), "msg": int(r["msg"] or 0)} for r in rows]


def users_list(path: str, gid: str) -> list:
    gid = str(gid or "").strip()
    if not gid:
        return []
    with _LOCK:
        conn = _db(path)
        rows = conn.execute(
            "SELECT u.*, (SELECT s.text FROM samples s WHERE s.gid=u.gid AND s.uid=u.uid "
            "ORDER BY s.id DESC LIMIT 1) AS last FROM users u WHERE u.gid=? "
            "ORDER BY u.n DESC, u.t DESC", (gid,)).fetchall()
        return [{"uid": r["uid"], "name": r["name"] or r["uid"], "n": int(r["n"] or 0),
                 "t": r["t"] or "", "last": (r["last"] or "")[:70],
                 "note": r["note"] or "", "auto": r["auto"] or "",
                 "note_t": r["note_t"] or ""} for r in rows]


def get_user(path: str, gid: str, uid: str) -> dict:
    with _LOCK:
        conn = _db(path)
        r = conn.execute("SELECT * FROM users WHERE gid=? AND uid=?",
                         (str(gid or "").strip(), str(uid or "").strip())).fetchone()
        if not r:
            return {}
        return {"uid": r["uid"], "name": r["name"] or r["uid"], "n": int(r["n"] or 0),
                "t": r["t"] or "", "note": r["note"] or "", "auto": r["auto"] or "",
                "note_t": r["note_t"] or ""}


def set_note(path: str, gid: str, uid: str, note: str = None, auto: str = None) -> bool:
    gid, uid = str(gid or "").strip(), str(uid or "").strip()
    sets, args = [], []
    if note is not None:
        sets.append("note=?")
        args.append(str(note)[:800])
        sets.append("note_t=?")          # 手填也算改过，时间要跟着走
        args.append(_now())
    if auto is not None:
        sets.append("auto=?")
        args.append(str(auto)[:400])
        sets.append("note_t=?")
        args.append(_now())
    if not sets:
        return False
    with _LOCK:
        conn = _db(path)
        try:
            cur = conn.execute(f"UPDATE users SET {','.join(sets)} WHERE gid=? AND uid=?",
                               args + [gid, uid])
            conn.commit()
            return cur.rowcount > 0
        except Exception:
            return False


def del_user(path: str, gid: str, uid: str) -> bool:
    gid, uid = str(gid or "").strip(), str(uid or "").strip()
    with _LOCK:
        conn = _db(path)
        try:
            cur = conn.execute("DELETE FROM users WHERE gid=? AND uid=?", (gid, uid))
            conn.execute("DELETE FROM samples WHERE gid=? AND uid=?", (gid, uid))
            conn.commit()
            return cur.rowcount > 0
        except Exception:
            return False


def clear_group(path: str, gid: str) -> bool:
    gid = str(gid or "").strip()
    with _LOCK:
        conn = _db(path)
        try:
            conn.execute("DELETE FROM users WHERE gid=?", (gid,))
            conn.execute("DELETE FROM samples WHERE gid=?", (gid,))
            conn.execute("DELETE FROM groups WHERE gid=?", (gid,))
            conn.commit()
            return True
        except Exception:
            return False


def clear_all(path: str) -> bool:
    with _LOCK:
        conn = _db(path)
        try:
            conn.execute("DELETE FROM users")
            conn.execute("DELETE FROM samples")
            conn.execute("DELETE FROM groups")
            conn.commit()
            return True
        except Exception:
            return False


def sample_text(path: str, gid: str, uid: str) -> str:
    with _LOCK:
        conn = _db(path)
        rows = conn.execute("SELECT text FROM samples WHERE gid=? AND uid=? ORDER BY id DESC LIMIT ?",
                            (str(gid or "").strip(), str(uid or "").strip(), SAMPLES)).fetchall()
        return "\n".join(str(r["text"]) for r in reversed(rows))
