"""鱼之窟 · 子嗣相册（2026-12-10）

每个孩子一本自己的相册：<data_dir>/kids_album/<kid_id>/
图跟图库一个规格：长边 1024 / JPEG q80，XOR 加扰存 .dat，安卓相册扫不到。
孩子删了，目录跟着删（main 里调用 purge）。
"""

from __future__ import annotations

import hashlib
import io
import os
import shutil
import time

from PIL import Image, ImageOps

try:
    from .gallery import mask, STORE_EXT
except ImportError:
    from gallery import mask, STORE_EXT

_EXT_OK = (STORE_EXT, ".jpg", ".jpeg", ".png", ".webp")


class KidsAlbum:
    def __init__(self, data_dir: str, size: int = 1024, quality: int = 80):
        self.root = os.path.join(data_dir, "kids_album")
        self.size = max(256, int(size))
        self.quality = max(40, min(95, int(quality)))
        os.makedirs(self.root, exist_ok=True)
        self._nomedia(self.root)

    def _nomedia(self, d: str) -> None:
        try:
            p = os.path.join(d, ".nomedia")
            if not os.path.exists(p):
                open(p, "w").close()
        except Exception:
            pass

    def _dir(self, kid) -> str | None:
        kid = str(kid or "").strip()
        if not kid or len(kid) > 48 or any(c in kid for c in ("/", "\\", "..")):
            return None
        return os.path.join(self.root, kid)

    def _ensure(self, kid) -> str | None:
        d = self._dir(kid)
        if not d:
            return None
        os.makedirs(d, exist_ok=True)
        self._nomedia(d)
        return d

    # ---------- 读 ----------
    def items(self, kid) -> list[dict]:
        d = self._dir(kid)
        if not d or not os.path.isdir(d):
            return []
        out = []
        for name in os.listdir(d):
            if not name.lower().endswith(_EXT_OK):
                continue
            p = os.path.join(d, name)
            try:
                st = os.stat(p)
            except OSError:
                continue
            out.append({"file": name, "bytes": st.st_size, "mtime": int(st.st_mtime)})
        out.sort(key=lambda x: x["mtime"], reverse=True)
        return out

    def count(self, kid) -> int:
        d = self._dir(kid)
        if not d or not os.path.isdir(d):
            return 0
        return sum(1 for n in os.listdir(d) if n.lower().endswith(_EXT_OK))

    def count_all(self) -> dict:
        out = {}
        if not os.path.isdir(self.root):
            return out
        for name in os.listdir(self.root):
            d = os.path.join(self.root, name)
            if os.path.isdir(d):
                out[name] = sum(1 for n in os.listdir(d) if n.lower().endswith(_EXT_OK))
        return out

    def path_of(self, kid, file) -> str | None:
        d = self._dir(kid)
        if not d or not file or "/" in file or "\\" in file or ".." in file:
            return None
        p = os.path.realpath(os.path.join(d, file))
        base = os.path.realpath(d)
        if p.startswith(base + os.sep) and os.path.isfile(p):
            return p
        return None

    # ---------- 写 ----------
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

    def add_bytes(self, kid, raw: bytes) -> dict:
        d = self._ensure(kid)
        if not d:
            return {"ok": False, "error": "子嗣 id 不对"}
        comp = self._compress(raw)
        if not comp:
            return {"ok": False, "error": "这不是能读的图"}
        h = hashlib.md5(comp).hexdigest()
        tag = h[:8]
        for name in os.listdir(d):
            if tag in name:
                return {"ok": True, "skipped": True, "file": name}
        name = f"{int(time.time() * 1000)}_{tag}{STORE_EXT}"
        try:
            with open(os.path.join(d, name), "wb") as f:
                f.write(mask(comp))
        except Exception as e:
            return {"ok": False, "error": repr(e)}
        return {"ok": True, "file": name, "bytes": len(comp)}

    def delete(self, kid, file) -> dict:
        p = self.path_of(kid, file)
        if not p:
            return {"ok": False, "error": "找不到这张"}
        try:
            os.remove(p)
            return {"ok": True}
        except Exception as e:
            return {"ok": False, "error": repr(e)}

    def purge(self, kid) -> bool:
        """孩子删掉时整本相册一起清。"""
        d = self._dir(kid)
        if not d or not os.path.isdir(d):
            return False
        try:
            shutil.rmtree(d)
            return True
        except Exception:
            return False
