"""鱼之窟 · 醒着的格子

从 astrbot_plugin_clock_watch 搬进来的：每小时打点、单日格子图、月历热图。
数据在 plugin_data/astrbot_plugin_heart_abyss/awake/，和原插件互不干扰。
"""
from __future__ import annotations

import calendar as pycal
import glob
import json
import os
import re
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from astrbot.api import logger

try:
    from PIL import Image, ImageDraw, ImageFont
    HAS_PIL = True
except Exception:      # 没装 Pillow 也能记，只是不出图
    HAS_PIL = False

BASE = os.path.dirname(os.path.abspath(__file__))
DEFAULT_TZ = "Asia/Shanghai"
FONT_IN_PLUGIN = os.path.join(BASE, "fonts", "LXGWWenKai-Regular.ttf")

SEG_GAP_SEC = 60        # 两次醒之间空超过 1 分钟，就算睡过去一次


def _pick_tz(name: str):
    for cand in (name, DEFAULT_TZ):
        if not cand:
            continue
        try:
            return ZoneInfo(cand)
        except Exception:
            continue
    return datetime.now().astimezone().tzinfo


class _BoldDraw:
    """给每次写字加一圈同色描边，等于把字加粗一档；字号越大描得越粗。"""

    def __init__(self, draw):
        self._draw = draw

    def text(self, xy, text, *args, **kwargs):
        fill = kwargs.get("fill")
        size = getattr(kwargs.get("font"), "size", 20) or 20
        kwargs.setdefault("stroke_width", min(2, max(1, int(round(size / 30)))))
        kwargs.setdefault("stroke_fill", fill)
        return self._draw.text(xy, text, *args, **kwargs)

    def __getattr__(self, name):
        return getattr(self._draw, name)


class Awake:
    """只记「醒着的时刻」，画成格子图和月历热图。不当 Star，跟着鱼之窟跑。"""

    FONT_SCALE = 1.1
    BLUE_STEPS = (
        (20, "#DDE7F8"),
        (40, "#B4C7EA"),
        (60, "#7E9BD0"),
        (80, "#4A6BA8"),
        (10 ** 9, "#1C3763"),
    )

    def __init__(self, data_dir: str, tzname: str = DEFAULT_TZ, cell: int = 10, keep_days: int = 0):
        self.dir = data_dir
        os.makedirs(self.dir, exist_ok=True)
        self.legacy = os.path.join(self.dir, "timeline.jsonl")
        self.cfg = {}
        self.tz = _pick_tz(tzname or DEFAULT_TZ)
        try:
            self.cell_default = max(1, int(cell or 10))
        except Exception:
            self.cell_default = 10
        try:
            self.keep_days = int(keep_days or 0)
        except Exception:
            self.keep_days = 0
        self._font_path = None
        self._font_checked = False
        self._last_minute = None
        self._last_time = None
        self._mark_count = 0
        self._cal_cache = {}

    def _path_for(self, d) -> str:
        return os.path.join(self.dir, f"timeline_{d.strftime('%Y-%m-%d')}.jsonl")

    def _all_files(self):
        files = sorted(glob.glob(os.path.join(self.dir, "timeline_*.jsonl")))
        legacy = getattr(self, "legacy", os.path.join(self.dir, "timeline.jsonl"))
        if os.path.exists(legacy):
            files.append(legacy)
        return files

    def _prune(self, today):
        if not self.keep_days:
            return
        edge = today - timedelta(days=self.keep_days)
        for f in glob.glob(os.path.join(self.dir, "timeline_*.jsonl")):
            m = re.search(r"(\d{4}-\d{2}-\d{2})", os.path.basename(f))
            if not m:
                continue
            try:
                d = datetime.strptime(m.group(1), "%Y-%m-%d").date()
            except Exception:
                continue
            if d < edge:
                try:
                    os.remove(f)
                except OSError:
                    pass

    # ---------- 记 ----------
    def _mark(self) -> bool:
        now = datetime.now(self.tz).replace(microsecond=0)
        key = now.strftime("%Y-%m-%d %H:%M")
        if key == self._last_minute:
            return False
        self._last_minute = key
        rec = {"t": now.isoformat()}
        if self._last_time is not None:
            rec["gap"] = int((now - self._last_time).total_seconds())
        self._last_time = now
        with open(self._path_for(now), "a", encoding="utf-8") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
        self._mark_count += 1
        if self._mark_count % 10 == 1:
            try:
                self._cal_touch(now.date())
            except Exception:
                pass
        if self._mark_count % 200 == 0:
            self._prune(now.date())
        return True

    def _load_range(self, start, end):
        out = []
        for f in self._all_files():
            try:
                with open(f, encoding="utf-8") as fh:
                    for line in fh:
                        line = line.strip()
                        if not line:
                            continue
                        try:
                            t = datetime.fromisoformat(json.loads(line)["t"])
                        except Exception:
                            continue
                        if t.tzinfo is None:
                            t = t.replace(tzinfo=self.tz)
                        if start <= t < end:
                            out.append(t)
            except OSError:
                continue
        return sorted(out)

    def days_over_cells(self, need: int = 100, prefix: str = "timeline_") -> int:
        """单日亮起的格子数超过 need 的天数。一天按 24 小时分 144 格，一格 10 分钟。"""
        cell = max(1, int(getattr(self, "cell_default", 10) or 10))
        days = 0
        for f in self._all_files():
            if prefix and not os.path.basename(f).startswith(prefix):
                continue
            cells = set()
            try:
                with open(f, encoding="utf-8") as fh:
                    for line in fh:
                        line = line.strip()
                        if not line:
                            continue
                        try:
                            t = datetime.fromisoformat(json.loads(line)["t"])
                        except Exception:
                            continue
                        if t.tzinfo is None:
                            t = t.replace(tzinfo=self.tz)
                        t = t.astimezone(self.tz)
                        cells.add((t.hour, (t.minute // cell) * cell))
            except OSError:
                continue
            if len(cells) > need:
                days += 1
        return days

    # ---------- 操作鱼之窟的打点 ----------
    def _play_path_for(self, d) -> str:
        return os.path.join(self.dir, f"play_{d.strftime('%Y-%m-%d')}.jsonl")

    def _mark_play(self) -> bool:
        """操作鱼之窟时打一笔，按分钟去重，跟醒着的格子分开存。"""
        now = datetime.now(self.tz).replace(microsecond=0)
        key = now.strftime("%Y-%m-%d %H:%M")
        if key == getattr(self, "_last_play_minute", None):
            return False
        self._last_play_minute = key
        try:
            with open(self._play_path_for(now), "a", encoding="utf-8") as f:
                f.write(json.dumps({"t": now.isoformat()}, ensure_ascii=False) + "\n")
        except OSError:
            return False
        return True

    def _load_play(self, start, end):
        out = []
        for f in sorted(glob.glob(os.path.join(self.dir, "play_*.jsonl"))):
            try:
                with open(f, encoding="utf-8") as fh:
                    for line in fh:
                        line = line.strip()
                        if not line:
                            continue
                        try:
                            t = datetime.fromisoformat(json.loads(line)["t"])
                        except Exception:
                            continue
                        if t.tzinfo is None:
                            t = t.replace(tzinfo=self.tz)
                        if start <= t < end:
                            out.append(t)
            except OSError:
                continue
        return sorted(out)

    # ---------- 解析命令 ----------
    def _parse_range(self, text: str):
        now = datetime.now(self.tz)
        dm = re.search(r"(\d{4})-(\d{1,2})-(\d{1,2})", text)
        if dm:
            try:
                day = datetime(int(dm.group(1)), int(dm.group(2)), int(dm.group(3)), tzinfo=self.tz)
            except ValueError:
                return None
        else:
            day = now.replace(hour=0, minute=0, second=0, microsecond=0)

        # 时刻支持三种写法：15:00 / 1500 / 15；按出现顺序取前两个
        rest = text
        if dm:
            rest = rest.replace(dm.group(0), " ")

        tokens = []
        for m in re.finditer(r"(\d{1,2}):(\d{2})|(?<![\d])(\d{1,4})(?![\d])", rest):
            if m.group(1) is not None:
                h, mi = int(m.group(1)), int(m.group(2))
                if 0 <= h < 24 and mi < 60:
                    tokens.append(["hm", (h, mi)])
            else:
                tok = m.group(3)
                n = int(tok)
                if len(tok) == 4 and n <= 2359 and (n % 100) < 60:
                    tokens.append(["hm", (n // 100, n % 100)])   # 1515 → 15:15
                elif len(tok) <= 2 and n <= 23:
                    tokens.append(["small", n])                  # 15 → 15 点，也可能是格宽
                elif 1 <= n <= 240:
                    tokens.append(["cell", n])

        fixed = sum(1 for k, _ in tokens if k == "hm")
        small_idx = [i for i, (k, _) in enumerate(tokens) if k == "small"]
        need = max(0, 2 - fixed)
        # 只有一个 1–2 位数字、又没有别的时刻时，它是格宽
        if fixed == 0 and len(small_idx) == 1:
            promote = []
        else:
            promote = small_idx[:need]

        times, cell = [], None
        for i, (k, v) in enumerate(tokens):
            if k == "hm":
                times.append(v)
            elif k == "small":
                if i in promote:
                    times.append((v, 0))
                elif cell is None:
                    cell = v
            elif cell is None:
                cell = v

        if not times:
            start, end = day, day + timedelta(days=1)
        elif len(times) == 1:
            h, m = times[0]
            start = day.replace(hour=h, minute=m)
            end = day + timedelta(days=1)
        else:
            (h1, m1), (h2, m2) = times[0], times[1]
            if not (0 <= h1 < 24 and 0 <= h2 < 24):
                return None
            start = day.replace(hour=h1, minute=m1)
            end = day.replace(hour=h2, minute=m2)
            if end <= start:  # 结束早于开始 = 跨夜
                end += timedelta(days=1)

        total = int((end - start).total_seconds() // 60)
        if cell is None:
            cell = max(5, min(60, round(total / 144)))
        elif not (1 <= cell <= 240):
            cell = self.cell_default
        cell = max(1, min(cell, total))   # 时段比一格还短，就按整段画一格
        return start, end, cell

    # ---------- 算 ----------
    def _grid(self, start, end, cell):
        cell = max(1, int(cell or 1))          # 防外部传 0/None 直接除零
        total = max(1, int((end - start).total_seconds() // 60))
        per = max(1, total // cell)
        grid = [0] * per
        raw = self._load_range(start, end)
        times = sorted({x.replace(second=0, microsecond=0) for x in raw})
        for t in times:
            i = int((t - start).total_seconds() // 60) // cell
            if 0 <= i < per:
                grid[i] += 1
        now = datetime.now(self.tz)
        cursor = None
        if start <= now < end:
            cursor = min(per - 1, int((now - start).total_seconds() // 60) // cell)
        return grid, times, per, cursor

    @staticmethod
    def _stats(times):
        if len(times) < 2:
            return None
        gaps = [(b - a).total_seconds() / 60 for a, b in zip(times, times[1:])]
        return max(gaps), sum(gaps) / len(gaps)

    def _grid_of(self, times, start, end, cell, per):
        """把一组时间点铺进格子（操作那行用）。"""
        grid = [0] * per
        for t in sorted({x.replace(second=0, microsecond=0) for x in times}):
            i = int((t - start).total_seconds() // 60) // cell
            if 0 <= i < per:
                grid[i] += 1
        return grid

    # ---------- 日历 ----------

    def _fit_font(self, text, base, maxw, floor=11):
        """字号从 base 往下试，直到这行字塞得进 maxw 宽。"""
        size = base
        while size > floor:
            f = self._get_font(size)
            try:
                if f.getlength(text) <= maxw:
                    return f
            except AttributeError:
                break
            size -= 1
        return self._get_font(floor)


    def _get_font(self, size):
        size = max(8, int(round(size * self.FONT_SCALE)))
        if self._font_path is None and not self._font_checked:
            self._font_checked = True
            cands = []
            custom = str(self.cfg.get("font_path") or "").strip()
            if custom:
                cands.append(custom)
            cands.append(FONT_IN_PLUGIN)
            cands += sorted(glob.glob("/usr/share/fonts/**/*CJK*.[ot]tf", recursive=True))
            cands += sorted(glob.glob("/usr/share/fonts/**/*.ttc", recursive=True))
            cands += sorted(glob.glob("/usr/share/fonts/**/*.ttf", recursive=True))
            cands += sorted(glob.glob(os.path.expanduser("~/.fonts/**/*.tt[fc]"), recursive=True))
            for c in cands:
                if c and os.path.isfile(c):
                    self._font_path = c
                    break
            if self._font_path is None:
                logger.warning("[醒着的格子] 找不到中文字体，图上的字会变成方块。放一个 TTF 到插件 fonts/ 目录即可。")
        if self._font_path:
            try:
                return ImageFont.truetype(self._font_path, size)
            except Exception:
                pass
        try:
            return ImageFont.load_default(size)
        except Exception:
            return ImageFont.load_default()

    # ---------- 出图 ----------

    def _awake_segments(self, times, gap_sec=SEG_GAP_SEC):
        """把醒着的分钟点串成段：相邻两点隔超过 gap_sec 就算歇过一段，一段=醒一次。"""
        seg = 0
        prev = None
        for t in sorted({x.replace(second=0, microsecond=0) for x in times}):
            if prev is None or (t - prev).total_seconds() / 60 > gap_sec / 60:
                seg += 1
            prev = t
        return seg

    def _render(self, start, end, cell):
        grid, times, per, cursor = self._grid(start, end, cell)
        W, H = 1600, 700
        BG, BASE_C, ON, CUR, FG, SUB = "#0B1220", "#182337", "#78AEDE", "#FF6B8A", "#CFE0FF", "#8B9DC0"
        img = Image.new("RGB", (W, H), BG)
        d0 = ImageDraw.Draw(img)
        d = _BoldDraw(d0)
        f_title, f_tick, f_sub = self._get_font(48), self._get_font(32), self._get_font(36)

        same_day = start.date() == end.date()
        if end.hour == 0 and end.minute == 0 and (end.date() - start.date()).days == 1:
            tail = "24:00"          # 全天图：别写成「次日 00:00」，那看着像跨夜
        elif same_day:
            tail = (end - timedelta(minutes=1)).strftime("%H:%M")
        else:
            tail = "次日 " + end.strftime("%H:%M")
        d0.text((64, 44), f"唤醒时刻密度 · {start.strftime('%m-%d %H:%M')} → {tail}", font=f_title, fill=FG)
        seg = self._awake_segments(times)

        x0, x1, y0, h = 64, W - 64, 236, 150
        timesp = self._load_play(start, end)
        gridp = self._grid_of(timesp, start, end, cell, per)
        y0b = y0 + h + 68
        f_row = self._get_font(29)
        d0.text((x0, y0 - 46), "唤醒时刻密度", font=f_row, fill=SUB)
        d0.text((x0, y0b - 46), "操作鱼之窟", font=f_row, fill="#C9668A")
        d.rounded_rectangle([x0, y0, x1, y0 + h], radius=8, fill=BASE_C)
        gap = (x1 - x0) / per
        for i, v in enumerate(grid):
            if v <= 0:
                continue
            left = x0 + i * gap
            right = left + max(2.0, min(gap - 1.2, gap))
            idx = 0
            for k in range(1, 5):
                if v > cell * k / 5.0:
                    idx = k
            col = self.PALETTE[idx]   # 五阶：越满越暖
            d.rounded_rectangle([left, y0 + 2, right, y0 + h - 2], radius=3, fill=col)
        # ---- 第二行：这一天操作鱼之窟的时段（粉，跟高潮条一个色）----
        d.rounded_rectangle([x0, y0b, x1, y0b + h], radius=8, fill=BASE_C)
        for i, v in enumerate(gridp):
            if v <= 0:
                continue
            left = x0 + i * gap
            right = left + max(2.0, min(gap - 1.2, gap))
            # 五档粉：越密越深（原来是三档）
            _ops_pal = ("#FFD3E0", "#FFAFC7", "#FF8BAD", "#FF6693", "#FF3D7A")
            _step = cell / 5.0
            _k = 0
            for _i in range(5):
                if v > _step * (_i + 1):
                    _k = _i + 1
            col = _ops_pal[min(_k, 4)]
            d.rounded_rectangle([left, y0b + 2, right, y0b + h - 2], radius=3, fill=col)

        if cursor is not None:
            cx = x0 + cursor * gap
            d.line([(cx, y0 - 16), (cx, y0b + h + 16)], fill=CUR, width=4)
            # 红线就够，文字标签会跟行名挤在一起，不写

        for k in range(5):
            t = start + (end - start) * (k / 4)
            x = x0 + (x1 - x0) * (k / 4)
            if t >= end:
                label = "24:00"          # 跟标题统一，别写「次日 00:00」
            elif t.date() != start.date():
                label = "次日 " + t.strftime("%H:%M")
            else:
                label = t.strftime("%H:%M")
            tw = d0.textlength(label, font=f_tick)
            d0.text((min(max(x - tw / 2, x0), x1 - tw), y0b + h + 24), label, font=f_tick, fill=SUB)


        head_txt = f"一格为 {cell} 分钟，一天共 {per} 格，唤醒 {len(times)} 分钟，操作 {len(timesp)} 次"
        d0.text((64, 128), head_txt, font=self._fit_font(head_txt, 33, W - 128, 24), fill=SUB)

        # 说明、图例、统计不再画进图里（字多挤，容易花眼）
        # 收进 meta，图外由页面排版
        _b = [max(1, round(cell * k / 5)) for k in range(1, 5)]
        _ranges = [(1, _b[0]), (_b[0] + 1, _b[1]), (_b[1] + 1, _b[2]), (_b[2] + 1, _b[3]), (_b[3] + 1, cell)]
        leg_min = [{"lab": f"{lo}-{hi}", "col": col} for (lo, hi), col in zip(_ranges, self.PALETTE)]
        leg_ops = [{"lab": "少", "col": "#FFD3E0"},
                   {"lab": "偏少", "col": "#FFAFC7"},
                   {"lab": "中", "col": "#FF8BAD"},
                   {"lab": "偏密", "col": "#FF6693"},
                   {"lab": "密", "col": "#FF3D7A"}]

        gapmin = SEG_GAP_SEC // 60
        notes = [f"每次唤醒间隔大于 {gapmin} 分钟视作沉睡状态，不记录格子数。",
                 f"（间隔大于 {gapmin} 分钟沉睡并非模型实际沉睡条件，仅作为记录标尺使用）"]

        st = self._stats(times)
        if st:
            stats = (f"当日最长连续沉睡 {st[0]:.0f} 分钟；"
                     f"当日首次唤醒 {times[0].strftime('%H:%M')}；当日最后唤醒 "
                     f"{('次日 ' if times[-1].date() != start.date() else '') + times[-1].strftime('%H:%M')}")
        else:
            stats = "这一段没有记录。空着就是空着，我不补。"
        self._last_meta = {
            "groups": [{"title": "唤醒（分）", "items": leg_min}, {"title": "操作", "items": leg_ops}],
            "notes": notes, "stats": stats,
        }

        out = os.path.join(self.dir, f"chart_{start.strftime('%Y%m%d_%H%M')}_{cell}.png")
        img.save(out)
        return out

    # ---------- 出字（兜底） ----------
    def _render_text(self, start, end, cell):
        grid, times, per, cursor = self._grid(start, end, cell)
        row = 24
        lines = [f"一格为 {cell} 分钟，一天共 {per} 格，唤醒 {len(times)} 分钟",
                 f"每次唤醒间隔大于 {SEG_GAP_SEC // 60} 分钟视作沉睡状态，不记录格子数。",
                 f"（间隔大于 {SEG_GAP_SEC // 60} 分钟沉睡并非模型实际沉睡条件，仅作为记录标尺使用）"]
        for s in range(0, per, row):
            chunk = grid[s:s + row]
            t0 = start + timedelta(minutes=s * cell)
            t1 = start + timedelta(minutes=min(per, s + len(chunk)) * cell)
            lines.append(t0.strftime("%H:%M") + " " + "".join("█" if v else "·" for v in chunk) + " " + t1.strftime("%H:%M"))
        st = self._stats(times)
        if st:
            lines.append(f"最长 {st[0]:.0f} 分钟，平均 {st[1]:.0f} 分钟")
        else:
            lines.append("这一段没有记录。")
        return "\n".join(lines)

    # ---------- 权限 ----------
    def _cal_path(self):
        return os.path.join(self.dir, "calendar.json")

    def _cal_load(self):
        try:
            with open(self._cal_path(), encoding="utf-8") as f:
                d = json.load(f)
            return d if isinstance(d, dict) else {}
        except Exception:
            return {}

    def _cal_save(self, d):
        try:
            tmp = self._cal_path() + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(d, f, ensure_ascii=False, sort_keys=True)
            os.replace(tmp, self._cal_path())
        except Exception as e:
            logger.warning(f"[醒着的格子] 日历索引写不进去: {e}")

    def _day_cells(self, f):
        """某天醒过几个格子。按分钟去重再折格子，同一条消息不会数成两次。"""
        seen = set()
        try:
            with open(f, encoding="utf-8") as fh:
                for line in fh:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        t = datetime.fromisoformat(json.loads(line)["t"])
                    except Exception:
                        continue
                    seen.add((t.hour * 60 + t.minute))
        except OSError:
            return 0
        cell = max(1, self.cell_default)
        return len({m // cell for m in seen})

    def _cal_sync(self):
        """jsonl 还在就照文件数，文件被清掉的日子留在索引里，日历上的蓝不会因为 prune 变回去。"""
        idx = self._cal_load()
        hit = False
        for f in glob.glob(os.path.join(self.dir, "timeline_*.jsonl")):
            m = re.search(r"timeline_(\d{4}-\d{2}-\d{2})\.jsonl$", os.path.basename(f))
            if not m:
                continue
            day = m.group(1)
            n = self._day_cells(f)
            if idx.get(day) != n:
                idx[day] = n
                hit = True
        if hit:
            self._cal_save(idx)
        self._cal_cache = idx
        return idx

    def _cal_touch(self, day):
        key = day.strftime("%Y-%m-%d")
        n = self._day_cells(self._path_for(day))
        if self._cal_cache.get(key) != n:
            self._cal_cache[key] = n
            self._cal_save(self._cal_cache)

    # 内置生日：发布版留空，需要的话按 "MM-DD:称呼" 往里加，例如 ("01-01:自己",)
    BUILTIN_BDAYS = ()

    def _days_left(self, md, today=None):
        """离下一个 月-日 还有几天，今天算 0。跨年自己滚，闰年 2-29 也能算。"""
        today = today or datetime.now(self.tz).date()
        mm, dd = int(md[:2]), int(md[3:])
        for y in range(today.year, today.year + 4):
            try:
                t = datetime(y, mm, dd).date()
            except ValueError:
                continue
            if t >= today:
                return (t - today).days
        return None


    @classmethod
    def _blue(cls, n):
        if n <= 0:
            return None
        for top, col in cls.BLUE_STEPS:
            if n <= top:
                return col
        return cls.BLUE_STEPS[-1][1]

    # 冷到暖 5 阶：低档几乎融进底，高档走暖金。月历和单日图共用这一套
    PALETTE = ("#2E4E70", "#3D7C97", "#4B9F97", "#88C98F", "#EBC97D")

    # 固定档位：20 / 45 / 70 / 95 / 120，不随当月最大值浮动
    CAL_STEPS = (
        (20, PALETTE[0]),
        (45, PALETTE[1]),
        (70, PALETTE[2]),
        (95, PALETTE[3]),
        (120, PALETTE[4]),
    )

    def _cal_blue(self, n, mx=None):
        """按当月最大值分五档：低档融进底，高档暖金。"""
        if n <= 0:
            return None
        for lim, col in self.CAL_STEPS:
            if n <= lim:
                return col
        return self.PALETTE[-1]

    def _render_cal(self, year, month, cards=None, marks=None):
        """月历热图。cards=[(还剩几天, "12-19", 名字)]，marks={"2026-12-10": {"bd|period|fertile|ovu|expect": ...}}"""
        import calendar as pycal

        idx = self._cal_sync()
        _pre = f"{year:04d}-{month:02d}-"
        _mx = max([int(v or 0) for k, v in (idx or {}).items() if str(k).startswith(_pre)] or [1]) or 1
        marks = marks or {}
        first_wd, ndays = pycal.monthrange(year, month)
        lead = first_wd % 7                # calendar.monthrange 本来就是 0=周一，别再 +1，否则整月右移一格
        rows = ((lead + ndays) + 6) // 7

        W, margin, head, rowh = 1170, 44, 198, 159
        H = head + rows * rowh + 26
        BG, EMPTY, FG, SUB, CUR = "#0B1220", "#182337", "#CFE0FF", "#8B9DC0", "#FF6B8A"
        img = Image.new("RGB", (W, H), BG)
        d0 = ImageDraw.Draw(img)
        d = _BoldDraw(d0)
        f_title, f_sub, f_num, f_tiny = self._get_font(39), self._get_font(25), self._get_font(31), self._get_font(21)

        days = [(year, month, dd) for dd in range(1, ndays + 1)]
        rects = []
        self._last_more_rect = None
        self._last_bd_rects = []
        got = [idx.get(f"{y:04d}-{m:02d}-{dd:02d}", 0) for y, m, dd in days]
        awake = sum(1 for g in got if g > 0)
        best = max(got) if got else 0
        best_day = days[got.index(best)][2] if best else 0

        today = datetime.now(self.tz).date()

        cards = sorted(cards or [])

        # 摆三张，剩下的折成一块「另 N 个」，字往大里给
        gap, cw2, mw = 10, 172, 78      # mw 留宽：圆钮 30 居中，两侧各留 24，别贴着牌子
        show, more = cards[:3], max(0, len(cards) - 3)
        block_w = 0
        if show:
            block_w = cw2 * len(show) + gap * (len(show) - 1) + (gap + mw if more else 0)

        title = f"{year} 年 {month} 月 · 唤醒日期密度"
        # 描边会让字视觉上更宽，留 70px 余量，别跟倒计时牌顶在一起
        avail = W - margin * 2 - block_w - 44
        _dt = d0
        f_title = self._fit_font(title, 35, avail, 17)
        d0.text((margin, 52), title, font=f_title, fill=FG)

        line = f"这个月唤醒 {awake} 天"
        if best:
            line += f" · 最长 {best_day} 号 {best} 格"
        f_subx = self._fit_font(line, 25, avail, 15)
        d0.text((margin, 109), line, font=f_subx, fill=SUB)

        # ---- 生日倒计时小牌 ----
        if show:
            f_big = self._fit_font("888 天", 39, cw2 - 20, 18)
            f_small = self._fit_font("名称 12-31", 22, cw2 - 20, 14)
            cx = W - margin - block_w - 26   # 整排再往左让一截，给右上角圆钮和它的光留出空地
            for n, md, who in show:
                self._last_bd_rects.append({"md": md, "who": who, "x": cx, "y": 36, "w": cw2, "h": 117})
                d.rounded_rectangle([cx, 36, cx + cw2, 153], radius=14, fill="#16233A", outline="#2C3E5E", width=2)
                name_txt = f"{who} {int(md[:2])}-{int(md[3:])}"
                d.text((cx + 12, 50), name_txt, font=self._fit_font(name_txt, 26, cw2 - 24, 14), fill=SUB)
                left = "今天" if n == 0 else f"{n} 天"
                d.text((cx + 12, 86), left, font=f_big, fill=CUR)
                cx += cw2 + gap
            if more:
                # 位置留出来给页面右上角的圆钮（页面上是 HTML 按钮，点开才看得到全部）
                self._last_more_rect = {"x": cx, "y": 36, "w": mw, "h": 117}

        labels = "一二三四五六日"
        colw = (W - 2 * margin) / 7
        for i, ch in enumerate(labels):
            d.text((margin + i * colw + colw / 2 - 13, 172), ch, font=f_sub, fill=SUB)

        for i, (y, m, dd) in enumerate(days):
            pos = lead + i
            r, c = divmod(pos, 7)
            x0 = margin + c * colw + 4
            y0 = head + r * rowh + 4
            x1, y1 = x0 + colw - 8, y0 + rowh - 8
            key = f"{y:04d}-{m:02d}-{dd:02d}"
            n = idx.get(key, 0)
            fill = self._cal_blue(n, _mx) or EMPTY
            d.rounded_rectangle([x0, y0, x1, y1], radius=12, fill=fill)
            # 浅底色一律换深字，别让紫灰小字压在青/绿/金上
            _r, _g, _b = int(fill[1:3], 16), int(fill[3:5], 16), int(fill[5:7], 16)
            _light = (0.299 * _r + 0.587 * _g + 0.114 * _b) > 100
            tcol = "#14202F" if _light else ("#54678A" if (y, m, dd) > (today.year, today.month, today.day) else FG)
            _mk = marks.get(key) or {}
            d.text((x0 + 16, y0 + 11), str(dd), font=f_num,
                   fill=CUR if _mk.get("bd") else tcol)
            if n:
                sub = f"{n} 格"
                tw = d.textlength(sub, font=f_tiny)
                d.text((x1 - tw - 13, y1 - 36), sub, font=f_tiny, fill="#1B2A3E" if _light else SUB)
            if _mk.get("bd"):
                who = str(_mk["bd"])
                if True:
                    d.ellipse([x1 - 26, y0 + 13, x1 - 11, y0 + 28], fill=CUR)
                    maxw = (x1 - x0) - 24
                    fw = self._fit_font(who, 21, maxw, 12)
                    tw = d.textlength(who, font=fw)
                    tx = x0 + ((x1 - x0) - tw) / 2
                    ty = y0 + ((y1 - y0) - 40) / 2
                    col = "#14202F" if _light else "#FF8FA6"
                    d.text((tx, ty), who, font=fw, fill=col,
                           stroke_width=2, stroke_fill=fill)
            # 周期标记：格子底下一道条
            _pc = None
            if _mk.get("period"):
                _pc = "#A8284C"
            elif _mk.get("ovu"):
                _pc = "#FF6B8A"
            elif _mk.get("fertile"):
                _pc = "#6A4FA0"
            elif _mk.get("expect"):
                _pc = "#5FD3E6"      # 原来 #3E5C8C 跟格子底色太靠，换成亮青
            if _pc:
                d.rounded_rectangle([x0 + 9, y1 - 13, x1 - 9, y1 - 4], radius=4, fill=_pc)
            if (y, m, dd) == (today.year, today.month, today.day):
                d.rounded_rectangle([x0, y0, x1, y1], radius=12, outline=CUR, width=3)
            rects.append({"d": key, "x": int(x0), "y": int(y0), "w": int(x1 - x0), "h": int(y1 - y0), "n": n})

        # 图例不画在图里了，攒进 meta 交给页面排版（跟单日图一个做法）
        leg_cells = [{"lab": f"≤{lim}", "col": col} for lim, col in self.CAL_STEPS]
        leg_period = []
        # 只有真有周期标记时才列这组图例：怀着的时候一条都没有，图例也不该出现
        _cyc_kinds = ("period", "ovu", "fertile", "expect")
        if any(any(k in v for k in _cyc_kinds) for v in marks.values()):
            leg_period = [{"lab": "经期", "col": "#A8284C"}, {"lab": "排卵", "col": "#FF6B8A"},
                          {"lab": "易孕", "col": "#6A4FA0"}, {"lab": "预计经期", "col": "#5FD3E6"}]
        _groups = [{"title": "唤醒格数", "items": leg_cells}]
        if leg_period:
            _groups.append({"title": "周期", "items": leg_period})
        self._last_meta = {
            "groups": _groups,
            "notes": ["暗的是没唤醒的日子；点格子能跳到那天。"],
        }

        self._last_rects = rects
        self._last_size = (W, H)

        out = os.path.join(self.dir, f"calendar_{year}{month:02d}.png")
        img.save(out)
        return out

    def _render_cal_text(self, year, month):
        import calendar as pycal

        idx = self._cal_sync()
        _, ndays = pycal.monthrange(year, month)
        cell = max(1, self.cell_default)
        lines = []
        for dd in range(1, ndays + 1):
            n = idx.get(f"{year:04d}-{month:02d}-{dd:02d}", 0)
            if n:
                mins = n * cell
                lines.append(f"{month:02d}-{dd:02d} 醒着 {n} 格（{mins // 60} 小时 {mins % 60} 分）")
        if not lines:
            return f"{year} 年 {month} 月：一天都没醒过。空着就是空着。"
        return f"{year} 年 {month} 月，醒了 {len(lines)} 天\n" + "\n".join(lines)

