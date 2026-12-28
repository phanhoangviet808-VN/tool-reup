"""Nhận diện số phần trong tên video, gom các phần của cùng 1 video, đọc ngày/giờ từ tên thư mục.

Ví dụ tên file nhận được:
  Ten video_part3.mp4   Ten video パート3.mp4   Ten video phần 3.mp4   Ten video tập 3.mp4
  Ten video (3).mp4     Ten video [3].mp4       Ten video p3.mp4       Ten video_3.mp4    3.mp4
Ví dụ tên thư mục ngày:
  2026-11-28   28-11-2026   28.11   28-11   28_11   20261128   11月28日   ngày 28 tháng 11   28-11 19h30
"""
import re
import unicodedata
from datetime import date, datetime, time as dtime

# Thứ tự ưu tiên: dấu hiệu rõ ràng trước, số trơn sau cùng
_PART_PATTERNS = [
    r"(?:パート|ぱーと|part|pt|phần|phan|tập|tap|episode|ep|vol)\s*[-_#.:]?\s*(\d{1,3})",
    r"第\s*(\d{1,3})\s*[部話回]",
    r"[(\[（【]\s*(\d{1,3})\s*[)\]）】]",
    r"(?<![a-z])p\s*(\d{1,3})(?!\d)",
    r"[\s_\-.](\d{1,3})$",
    r"(?<=[^\x00-\x7f])(\d{1,3})$",   # số dính liền sau chữ Nhật/Việt: 神企画アリ1, 出現3
    r"^(\d{1,3})$",
    r"^(\d{1,3})[\s_\-.]",
]


def norm(s: str) -> str:
    return unicodedata.normalize("NFKC", s)


def parse_part(stem: str):
    """-> (số phần hoặc None, tên video đã bỏ phần số)."""
    s = norm(stem).strip()
    low = s.lower()
    for pat in _PART_PATTERNS:
        ms = list(re.finditer(pat, low))
        if ms:
            m = ms[-1]  # lấy dấu hiệu cuối cùng trong tên
            n = int(m.group(1))
            name = (s[:m.start()] + " " + s[m.end():])
            return n, _clean(name)
    return None, _clean(s)


def _clean(name):
    name = re.sub(r"[_\s\-.]+", " ", name).strip(" -_.")
    return name


def series_key(name: str) -> str:
    return re.sub(r"\s+", " ", name.casefold()).strip()


# ---------------------------------------------------------------- ngày / giờ trong tên thư mục
def _mk(y, m, d):
    try:
        return date(y, m, d)
    except ValueError:
        return None


def _nearest_year(m, d, today):
    cands = [x for x in (_mk(today.year + k, m, d) for k in (-1, 0, 1)) if x]
    return min(cands, key=lambda x: abs((x - today).days)) if cands else None


def parse_folder(name: str, today: date):
    """-> (date, time|None) hoặc None nếu tên thư mục không chứa ngày."""
    s = norm(name).lower()
    found = None
    span = None
    rules = [
        (r"(\d{4})\s*[-_./年]\s*(\d{1,2})\s*[-_./月]\s*(\d{1,2})", "ymd"),
        (r"(\d{1,2})\s*[-_./]\s*(\d{1,2})\s*[-_./]\s*(\d{4})", "dmy"),
        (r"(?<!\d)(20\d{2})(\d{2})(\d{2})(?!\d)", "ymd"),
        (r"(\d{1,2})\s*月\s*(\d{1,2})\s*日?", "md"),
        (r"(\d{1,2})\s*tháng\s*(\d{1,2})", "dm"),
        (r"(?<!\d)(\d{1,2})\s*[-_./]\s*(\d{1,2})(?![\d:hH])", "dm"),
    ]
    for pat, kind in rules:
        m = re.search(pat, s)
        if not m:
            continue
        g = [int(x) for x in m.groups()]
        if kind == "ymd":
            found = _mk(g[0], g[1], g[2])
        elif kind == "dmy":
            found = _mk(g[2], g[1], g[0])
        elif kind == "md":
            found = _nearest_year(g[0], g[1], today)
        else:
            found = _nearest_year(g[1], g[0], today)
        if found:
            span = m.span()
            break
    if not found:
        return None
    rest = s[:span[0]] + " " + s[span[1]:]
    t = None
    m = re.search(r"(?<!\d)(\d{1,2})\s*(?:[:h時]\s*(\d{2})?|giờ)", rest)
    if m and int(m.group(1)) < 24 and int(m.group(2) or 0) < 60:
        t = dtime(int(m.group(1)), int(m.group(2) or 0))
    return found, t


def order_videos(files, sort_by="thoi_gian"):
    """Gom phần theo video và sắp xếp.
    Trả về (danh_sach, canh_bao). danh_sach: [{file, ten, phan, tong, nhom, loi}] theo đúng thứ tự đăng.
    sort_by: 'thoi_gian' = video nào cắt/tạo trước đăng trước; 'ten' = theo tên A→Z."""
    groups = {}
    for f in files:
        n, name = parse_part(f.stem)
        k = series_key(name)
        g = groups.setdefault(k, {"ten": name or f.stem, "items": []})
        g["items"].append((n, f))
    warns = []
    out = []
    def gkey(item):
        k, g = item
        if sort_by == "ten":
            return (k,)
        return (min(f.stat().st_mtime for _, f in g["items"]), k)
    for k, g in sorted(groups.items(), key=gkey):
        items = g["items"]
        nums = [n for n, _ in items if n is not None]
        loi = ""
        if len(items) > 1 and len(nums) < len(items):
            loi = "có file không có số phần"
        elif nums:
            dup = sorted({n for n in nums if nums.count(n) > 1})
            miss = [i for i in range(min(min(nums), 1), max(nums) + 1) if i not in nums and i >= 1]
            if dup:
                loi = f"trùng phần {', '.join(map(str, dup))}"
            elif miss:
                loi = f"thiếu phần {', '.join(map(str, miss))}"
        if loi:
            warns.append(f"“{g['ten']}”: {loi}")
        items.sort(key=lambda x: (x[0] if x[0] is not None else 0, x[1].name))
        for n, f in items:
            out.append({"file": f, "ten": g["ten"], "phan": n, "tong": len(items),
                        "nhom": k, "loi": loi})
    return out, warns
