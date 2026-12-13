"""鱼之窟 · 图库（2026-12-05）

七档：d0 / d1_10 / d11_35 / d36_65 / d66_80 / d81_120 / ejac
内置图随插件走，首次运行复制到 plugin_data 当工作副本；
用户传的与内置的同池洗牌，不分优先级；两边都能删。
所有图统一压到长边 1024 / JPEG q80，已够小的不二次压。
"""

from __future__ import annotations

import hashlib
import io
import json
import os
import random
import shutil
import time

from PIL import Image, ImageOps

SLOTS = [
    ("d0", "深度 0"),
    ("d1_10", "深度 1–10"),
    ("d11_35", "G 点 11–35"),
    ("d36_65", "深度 36–65"),
    ("d66_80", "深度 66–80"),
    ("d81_120", "深度 81–120"),
    ("ejac", "射精"),
    ("oral0", "口·舌尖舔龟头"),
    ("oral1_10", "口·嘴唇吮吸"),
    ("oral11_30", "口·含住龟头"),
    ("oral31_60", "口·含住阴茎"),
    ("oral61_100", "口·吞到根部与深喉"),
    ("oral_ejac", "口内射精"),
]
SLOT_KEYS = [k for k, _ in SLOTS]
SLOT_NAMES = dict(SLOTS)

IMG_EXT = (".jpg", ".jpeg", ".png", ".webp", ".bmp")
# 新存的图统一用 .dat：内容还是 JPEG，但安卓媒体扫描不认这个后缀，进不了相册
STORE_EXT = ".dat"

# 图库里存的图一律加扰，二进制里看不出是图片，群里传包不会因为图被扫到
_MASK_KEY = b"yzk0x5a7c3e1d"


def _looks_image(b: bytes) -> bool:
    if not b or len(b) < 12:
        return False
    return (b[:3] == b"\xff\xd8\xff" or b[:4] == b"RIFF" or b[:8] == b"\x89PNG\r\n\x1a\n"
            or b[:6] in (b"GIF87a", b"GIF89a"))


def _xor(b: bytes) -> bytes:
    n = len(b)
    if not n:
        return b
    k = _MASK_KEY
    kb = (k * (n // len(k) + 1))[:n]
    return (int.from_bytes(b, "big") ^ int.from_bytes(kb, "big")).to_bytes(n, "big")


def mask(b: bytes) -> bytes:
    return b if not b else _xor(b)


def unmask(b: bytes) -> bytes:
    if not b or _looks_image(b):
        return b                      # 早期明文图，原样用
    d = _xor(b)
    return d if _looks_image(d) else b


def read_image(path):
    """读一张图，自动解扰。读不到给空串。"""
    try:
        with open(path, "rb") as f:
            return unmask(f.read())
    except Exception:
        return b""


def slot_for_depth(value) -> str:
    """深度换算档位；自动抽插走 d81_120。"""
    try:
        v = int(value)
    except (TypeError, ValueError):
        v = 0
    if v <= 0:
        return "d0"
    if v <= 10:
        return "d1_10"
    if v <= 35:
        return "d11_35"
    if v <= 65:
        return "d36_65"
    if v <= 80:
        return "d66_80"
    return "d81_120"


ORAL_SLOTS = ("oral0", "oral1_10", "oral11_30", "oral31_60", "oral61_100")


def slot_for_oral(value) -> str:
    """口交深度换算档位；61 以上共用一个图档。"""
    try:
        v = int(value)
    except (TypeError, ValueError):
        v = 0
    if v <= 0:
        return "oral0"
    if v <= 10:
        return "oral1_10"
    if v <= 30:
        return "oral11_30"
    if v <= 60:
        return "oral31_60"
    return "oral61_100"


def restore_assets(plugin_dir: str) -> int:
    """把 assets.blob 里的图标与视图图还原到插件目录（安装包里不带图）。"""
    blob = os.path.join(plugin_dir, "assets.blob")
    if not os.path.isfile(blob):
        return 0
    try:
        with open(blob, "rb") as f:
            raw = _xor(f.read())
        tag = hashlib.md5(raw).hexdigest()
        mark = os.path.join(plugin_dir, ".assets.tag")
        old = ""
        if os.path.isfile(mark):
            with open(mark, "r", encoding="utf-8") as f:
                old = f.read().strip()
        if old == tag:
            return 0
        import tarfile
        with tarfile.open(fileobj=io.BytesIO(raw), mode="r:") as tf:
            try:
                tf.extractall(plugin_dir, filter="data")
            except TypeError:
                tf.extractall(plugin_dir)
        with open(mark, "w", encoding="utf-8") as f:
            f.write(tag)
        return 1
    except Exception:
        return 0


MANIFEST_NAME = "gallery_manifest.json"
_REMOTE_UA = ("Mozilla/5.0 (Linux; Android 14) AppleWebKit/537.36 "
              "(KHTML, like Gecko) Chrome/120.0 Mobile Safari/537.36")


def _http_get(url: str, timeout: float = 25) -> bytes:
    import urllib.request
    req = urllib.request.Request(url, headers={"User-Agent": _REMOTE_UA, "Accept": "*/*"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read()


def fetch_remote_images(plugin_dir: str, data_dir: str, timeout: float = 25) -> str:
    """包内只有 gallery_manifest.json：按清单把内置图拉进 plugin_data，之后只读本地。

    清单格式 {"version": "0.11.3", "base": "https://.../images",
              "files": [{"slot": "d0", "name": "x.webp", "md5": "..."}]}
    第一次要联网，之后不再下载；换包/换版本才重新拉。没清单、没网、拉不全都不抛，
    返回已拿到的目录（一张都没有返回 ""），图库空着但插件照跑、文字照发。
    """
    man_path = os.path.join(plugin_dir, MANIFEST_NAME)
    if not os.path.isfile(man_path):
        return ""
    try:
        with open(man_path, "r", encoding="utf-8") as f:
            man = json.load(f)
    except Exception:
        return ""
    base = str(man.get("base") or "").rstrip("/")
    files = man.get("files") or []
    if not base or not files:
        return ""

    src_root = os.path.join(data_dir, "gallery_src")
    dst_root = os.path.join(src_root, "images")
    mark = os.path.join(src_root, ".remote")
    tag = f"{man.get('version', '0')}:{len(files)}"
    if os.path.isfile(mark) and os.path.isdir(dst_root):
        try:
            with open(mark, "r", encoding="utf-8") as f:
                same = f.read().strip() == tag
        except Exception:
            same = False
        if same:
            # 标记对不代表图都在：被删过一张就补那一张
            intact = True
            for it in files:
                parts = str(it.get("path") or "").split("/")
                slot = str(it.get("slot") or (parts[1] if len(parts) >= 3 else ""))
                name = str(it.get("name") or (parts[-1] if parts else ""))
                if not slot or not name or not os.path.isfile(os.path.join(dst_root, slot, name)):
                    intact = False
                    break
            if intact:
                return dst_root

    ok_list = []
    for it in files:
        rel = str(it.get("path") or "")
        parts = rel.split("/")
        slot = str(it.get("slot") or (parts[1] if len(parts) >= 3 else ""))
        name = str(it.get("name") or (parts[-1] if parts else ""))
        if slot not in SLOT_KEYS or not name or "/" in name or "\\" in name or name.startswith("."):
            continue
        dst = os.path.join(dst_root, slot, name)
        if os.path.isfile(dst):
            if not it.get("md5"):
                ok_list.append(dst)
                continue
            try:
                with open(dst, "rb") as f:
                    if hashlib.md5(f.read()).hexdigest() == it["md5"]:
                        ok_list.append(dst)
                        continue
            except Exception:
                pass
        ok_list.append(None)   # 占位，后面补下载

    todo = [it for it, got in zip(files, ok_list) if got is None]

    def _one(it):
        rel = str(it.get("path") or "")
        parts = rel.split("/")
        slot = str(it.get("slot") or (parts[1] if len(parts) >= 3 else ""))
        name = str(it.get("name") or (parts[-1] if parts else ""))
        url = f"{base}/{rel.lstrip('/')}"
        want = str(it.get("md5") or "")
        for _ in range(2):
            try:
                raw = _http_get(url, timeout)
                if want and hashlib.md5(raw).hexdigest() != want:
                    raise ValueError("md5 对不上")
                d = os.path.join(dst_root, slot)
                os.makedirs(d, exist_ok=True)
                tmp = os.path.join(d, name + ".part")
                with open(tmp, "wb") as f:
                    f.write(raw)
                os.replace(tmp, os.path.join(d, name))
                return True
            except Exception:
                continue
        return False

    if todo:
        from concurrent.futures import ThreadPoolExecutor
        with ThreadPoolExecutor(max_workers=4) as ex:
            list(ex.map(_one, todo))

    # 视图图与 logo：同样按清单下到插件目录，缺一两张不影响图库
    amark = os.path.join(src_root, ".assets.remote")
    atag = f"{tag}:assets"
    need_assets = True
    if os.path.isfile(amark):
        try:
            with open(amark, "r", encoding="utf-8") as f:
                need_assets = f.read().strip() != atag
        except Exception:
            need_assets = True
    if need_assets and man.get("assets"):
        miss = 0
        for it in man["assets"]:
            rel = str(it.get("path") or "")
            parts = rel.split("/")
            if not rel or rel.startswith("/") or ".." in parts:
                continue
            dst = os.path.join(plugin_dir, rel)
            want = str(it.get("md5") or "")
            if os.path.isfile(dst):
                try:
                    with open(dst, "rb") as f:
                        if not want or hashlib.md5(f.read()).hexdigest() == want:
                            continue
                except Exception:
                    pass
            try:
                raw = _http_get(f"{base}/{rel}", timeout)
                if want and hashlib.md5(raw).hexdigest() != want:
                    miss += 1
                    continue
                os.makedirs(os.path.dirname(dst), exist_ok=True)
                with open(dst + ".part", "wb") as f:
                    f.write(raw)
                os.replace(dst + ".part", dst)
            except Exception:
                miss += 1
        if not miss:
            try:
                os.makedirs(src_root, exist_ok=True)
                with open(amark, "w", encoding="utf-8") as f:
                    f.write(atag)
            except Exception:
                pass

    have = 0
    for it in files:
        rel = str(it.get("path") or "")
        parts = rel.split("/")
        slot = str(it.get("slot") or (parts[1] if len(parts) >= 3 else ""))
        name = str(it.get("name") or (parts[-1] if parts else ""))
        if os.path.isfile(os.path.join(dst_root, slot, name)):
            have += 1
    try:
        os.makedirs(dst_root, exist_ok=True)
        open(os.path.join(src_root, ".nomedia"), "w").close()
    except Exception:
        pass
    if have >= len(files):
        try:
            with open(mark, "w", encoding="utf-8") as f:
                f.write(tag)
        except Exception:
            pass
    return dst_root if have else ""


class Gallery:
    def __init__(self, plugin_dir: str, data_dir: str, size: int = 1024, quality: int = 80):
        self.plugin_dir = os.path.abspath(plugin_dir)
        self.builtin_src = os.path.join(self.plugin_dir, "images")
        if not os.path.isdir(self.builtin_src):
            # 安装包里不带图目录时，首次运行从 gallery.blob 释放到 plugin_data
            self.builtin_src = self._unpack_builtin(data_dir)
        if not os.path.isdir(self.builtin_src) or not os.listdir(self.builtin_src):
            # 也没有 blob：包里只带 manifest，从外链拉一遍，之后读本地
            got = fetch_remote_images(self.plugin_dir, data_dir)
            if got:
                self.builtin_src = got
        self.root = os.path.join(data_dir, "gallery")
        self.user_dir = os.path.join(self.root, "user")
        self.builtin_dir = os.path.join(self.root, "_builtin")
        self.state_path = os.path.join(self.root, "_state.json")
        self.size = max(256, int(size))
        self.quality = max(40, min(95, int(quality)))
        self._state = {"md5": {}, "deleted_builtin": [], "version": 1}
        self._bucket: dict[str, list[str]] = {}
        self._ensure()
        self._load_state()
        self.import_builtin()

    # ---------- 基础 ----------
    def _ensure(self) -> None:
        for d in (self.builtin_dir, self.user_dir):
            for k in SLOT_KEYS:
                os.makedirs(os.path.join(d, k), exist_ok=True)
        # 让安卓相册别把这里扫进去：.nomedia 放在图库根和每个档位目录
        marks = [self.root, self.builtin_dir, self.user_dir]
        marks += [os.path.join(self.user_dir, k) for k in SLOT_KEYS]
        marks += [os.path.join(self.builtin_dir, k) for k in SLOT_KEYS]
        for d in marks:
            try:
                p = os.path.join(d, ".nomedia")
                if not os.path.exists(p):
                    open(p, "w").close()
            except Exception:
                pass

    def _load_state(self) -> None:
        try:
            with open(self.state_path, "r", encoding="utf-8") as f:
                data = json.load(f)
            if isinstance(data, dict):
                self._state.update({k: data.get(k, v) for k, v in self._state.items()})
        except Exception:
            pass

    def _save_state(self) -> None:
        tmp = self.state_path + ".tmp"
        try:
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(self._state, f, ensure_ascii=False, indent=1)
            os.replace(tmp, self.state_path)
        except Exception:
            pass

    # ---------- 内置图 ----------
    def _unpack_builtin(self, data_dir: str) -> str:
        """包里不带 images/ 时，从 gallery.blob 解到 plugin_data/gallery_src。"""
        dst_root = os.path.join(data_dir, "gallery_src")
        blob = os.path.join(self.plugin_dir, "gallery.blob")
        if not os.path.isfile(blob):
            return os.path.join(dst_root, "images")
        try:
            with open(blob, "rb") as f:
                raw = _xor(f.read())
            tag = hashlib.md5(raw).hexdigest()
            mark = os.path.join(dst_root, ".blob")
            old = ""
            if os.path.isfile(mark):
                with open(mark, "r", encoding="utf-8") as f:
                    old = f.read().strip()
            if old != tag or not os.path.isdir(os.path.join(dst_root, "images")):
                import tarfile
                if os.path.isdir(dst_root):
                    shutil.rmtree(dst_root, ignore_errors=True)
                os.makedirs(dst_root, exist_ok=True)
                with tarfile.open(fileobj=io.BytesIO(raw), mode="r:") as tf:
                    tf.extractall(dst_root)
                with open(mark, "w", encoding="utf-8") as f:
                    f.write(tag)
            open(os.path.join(dst_root, ".nomedia"), "w").close()
        except Exception:
            pass
        return os.path.join(dst_root, "images")

    def import_builtin(self) -> int:
        """把 images/ 下的图复制成工作副本；已删过的不复活，只补新文件。"""
        deleted = set(self._state.get("deleted_builtin") or [])
        copied = 0
        for k in SLOT_KEYS:
            src_dir = os.path.join(self.builtin_src, k)
            if not os.path.isdir(src_dir):
                continue
            dst_dir = os.path.join(self.builtin_dir, k)
            for name in os.listdir(src_dir):
                if not name.lower().endswith(IMG_EXT + (STORE_EXT,)):
                    continue
                tag = f"{k}/{name}"
                if tag in deleted:
                    continue
                dst = os.path.join(dst_dir, name)
                if os.path.exists(dst):
                    continue
                try:
                    shutil.copy2(os.path.join(src_dir, name), dst)
                    copied += 1
                except Exception:
                    pass
        return copied

    # ---------- 扫描 ----------
    def _dirs(self, slot: str):
        return [
            (os.path.join(self.user_dir, slot), "user"),
            (os.path.join(self.builtin_dir, slot), "builtin"),
        ]

    def items(self, slot: str) -> list[dict]:
        out = []
        seen = set()
        for d, src in self._dirs(slot):
            if not os.path.isdir(d):
                continue
            for name in sorted(os.listdir(d)):
                if not name.lower().endswith(IMG_EXT + (STORE_EXT,)):
                    continue
                if name in seen:
                    continue
                p = os.path.join(d, name)
                try:
                    st = os.stat(p)
                except OSError:
                    continue
                seen.add(name)
                out.append({
                    "file": name,
                    "src": src,
                    "bytes": st.st_size,
                    "mtime": int(st.st_mtime),
                })
        return out

    def list_all(self) -> dict:
        slots = {}
        total = 0
        for k, label in SLOTS:
            its = self.items(k)
            total += len(its)
            slots[k] = {"name": label, "count": len(its), "items": its}
        return {"slots": slots, "total": total, "compress": {"size": self.size, "quality": self.quality}}

    def path_of(self, slot: str, file: str) -> str | None:
        """只认插件自己目录里的文件，防目录穿越。"""
        if slot not in SLOT_KEYS or not file:
            return None
        if os.path.sep in file or "/" in file or ".." in file:
            return None
        for d, _src in self._dirs(slot):
            p = os.path.realpath(os.path.join(d, file))
            base = os.path.realpath(d)
            if p.startswith(base + os.sep) and os.path.isfile(p):
                return p
        return None

    def first_path(self, slot: str) -> str | None:
        its = self.items(slot)
        return self.path_of(slot, its[0]["file"]) if its else None

    # ---------- 压缩入库 ----------
    def _compress(self, raw: bytes) -> bytes | None:
        try:
            im = Image.open(io.BytesIO(raw))
            im = ImageOps.exif_transpose(im)
            if im.mode in ("RGBA", "LA", "P"):
                im = im.convert("RGBA")
                bg = Image.new("RGB", im.size, (255, 255, 255))
                bg.paste(im, mask=im.split()[-1])
                im = bg
            else:
                im = im.convert("RGB")
            w, h = im.size
            if max(w, h) > self.size:
                s = self.size / float(max(w, h))
                im = im.resize((max(1, int(w * s)), max(1, int(h * s))), Image.LANCZOS)
            buf = io.BytesIO()
            im.save(buf, "JPEG", quality=self.quality, optimize=True, progressive=True)
            return buf.getvalue()
        except Exception:
            return None

    def add_bytes(self, slot: str, raw: bytes) -> dict:
        if slot not in SLOT_KEYS:
            return {"ok": False, "error": "档位不对"}
        if not raw:
            return {"ok": False, "error": "空文件"}
        if len(raw) > 25 * 1024 * 1024:
            return {"ok": False, "error": "单张别超过 25MB"}
        md5 = hashlib.md5(raw).hexdigest()
        known = self._state.get("md5") or {}
        if md5 in known:
            fname = known[md5]
            alive = any(
                os.path.exists(os.path.join(d, s, fname))
                for d in (self.user_dir, self.builtin_dir) for s in SLOT_KEYS
            )
            if alive:
                return {"ok": True, "skipped": True, "file": fname, "reason": "重复"}
            # 键还在、文件已经不在了：删图时漏清的脏数据，清掉当新图走
            known.pop(md5, None)
            self._state["md5"] = known
        need = len(raw) >= 80 * 1024
        is_jpeg = False
        try:
            probe = Image.open(io.BytesIO(raw))
            is_jpeg = (probe.format or "").upper() == "JPEG"
            if max(probe.size) > self.size:
                need = True          # 尺寸超了必须缩
            elif not is_jpeg:
                need = True          # PNG/WebP 一律转 JPEG，体积稳
        except Exception:
            need = True
        out = self._compress(raw) if need else raw
        if out is None:
            out = raw
        if is_jpeg and out is not raw and len(out) >= len(raw):
            out = raw               # 压完反而更大，就用原件
        name = md5[:10] + STORE_EXT
        dst = os.path.join(self.user_dir, slot, name)
        try:
            with open(dst, "wb") as f:
                f.write(mask(out))
        except Exception as e:
            return {"ok": False, "error": f"写不进去：{e!r}"}
        known[md5] = name
        self._state["md5"] = known
        self._save_state()
        self._bucket.pop(slot, None)
        return {"ok": True, "file": name, "bytes": len(out)}

    # ---------- 删除 ----------
    def delete_many(self, slot: str, files) -> dict:
        """批量删。逐张走 delete，返回删掉的与失败的清单。"""
        ok, bad = [], []
        for f in files or []:
            f = str(f or "").strip()
            if not f:
                continue
            r = self.delete(slot, f)
            (ok if r.get("ok") else bad).append(f)
        self._bucket.pop(slot, None)
        return {"ok": True, "deleted": ok, "failed": bad}

    def delete(self, slot: str, file: str) -> dict:
        p = self.path_of(slot, file)
        if not p:
            return {"ok": False, "error": "找不到这张"}
        is_builtin = os.path.realpath(p).startswith(os.path.realpath(self.builtin_dir) + os.sep)
        try:
            os.remove(p)
        except Exception as e:
            return {"ok": False, "error": f"删不掉：{e!r}"}
        if is_builtin:
            lst = list(self._state.get("deleted_builtin") or [])
            tag = f"{slot}/{file}"
            if tag not in lst:
                lst.append(tag)
            self._state["deleted_builtin"] = lst
        # 删图要把去重键一起清，否则同一张再加回来会被判成"重复"
        known = dict(self._state.get("md5") or {})
        for k in [k for k, v in known.items() if v == file]:
            known.pop(k, None)
        self._state["md5"] = known
        self._save_state()
        self._bucket.pop(slot, None)
        return {"ok": True, "builtin": is_builtin}

    def rescan(self) -> dict:
        self._bucket.clear()
        return self.list_all()

    # ---------- 选图 ----------
    def pick(self, slot: str, exclude: str | None = None) -> str | None:
        its = self.items(slot)
        if not its:
            return None
        names = [i["file"] for i in its]
        if exclude and len(names) > 1:
            names = [n for n in names if n != exclude]
        q = self._bucket.get(slot) or []
        q = [n for n in q if n in names]
        if not q:
            q = names[:]
            random.shuffle(q)
            if len(q) > 1 and exclude and q[-1] == exclude:
                q[0], q[-1] = q[-1], q[0]
        name = q.pop()
        self._bucket[slot] = q
        return self.path_of(slot, name)
