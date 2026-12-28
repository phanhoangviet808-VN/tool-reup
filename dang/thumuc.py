"""Quét thư mục: <gốc>/<kênh>/<thư mục ngày>/video. Sắp đúng thứ tự phần, cảnh báo thiếu/trùng phần,
chặn video trùng nội dung hoặc đã đăng trên kênh (sổ da_dang.json)."""
import hashlib
from datetime import date, datetime
from pathlib import Path

from chung import read_json, write_json

from . import phan
from .cauhinh import JST, PROGRESS_FILE, REGISTRY_FILE, lock

VIDEO_EXT = {".mp4", ".mov", ".webm", ".m4v"}
_hash_cache = {}


def file_hash(p: Path) -> str:
    """Mã nội dung (kích thước + 1MB đầu + 1MB cuối): đổi tên / chép chỗ khác vẫn nhận ra."""
    st = p.stat()
    key = (str(p), st.st_size, st.st_mtime)
    if key in _hash_cache:
        return _hash_cache[key]
    h = hashlib.sha1(str(st.st_size).encode())
    with open(p, "rb") as f:
        h.update(f.read(1 << 20))
        if st.st_size > 2 << 20:
            f.seek(-(1 << 20), 2)
            h.update(f.read())
    _hash_cache[key] = h.hexdigest()
    return _hash_cache[key]


def date_folders(ch_dir: Path, day: date):
    """Các thư mục con của kênh có tên trùng ngày `day` (28-11, 2026-11-28, 11月28日 ...)."""
    out = []
    for d in ch_dir.iterdir():
        if d.is_dir():
            pr = phan.parse_folder(d.name, day)
            if pr and pr[0] == day:
                out.append(d)
    return sorted(out, key=lambda d: d.name)


def videos(kenh, ch_dir: Path, day: date):
    """Danh sách video của kênh trong (các) thư mục ngày, đúng thứ tự đăng, kèm lý do chặn/cảnh báo."""
    folders = date_folders(ch_dir, day)
    files = [f for d in folders for f in d.iterdir() if f.is_file() and f.suffix.lower() in VIDEO_EXT]
    ordered, warns = phan.order_videos(files, "thoi_gian")
    reg = read_json(REGISTRY_FILE, {})
    seen, out = {}, []
    for it in ordered:
        f = it["file"]
        try:
            h = file_hash(f)
        except OSError:
            h = str(f)
        r = reg.get(f"{kenh}|{h}")
        dup = None
        if r:
            dup = f"Đã đăng trên kênh này ({r.get('ngay', '')}, {Path(r['video']).name})"
        elif h in seen:
            dup = f"Giống hệt {seen[h]}"
        seen.setdefault(h, f.name)
        out.append({"ten": f.name, "duong_dan": str(f), "thu_muc": f.parent.name, "phan": it["phan"],
                    "tong": it["tong"], "nhom": it["ten"], "hash": h, "trung": dup,
                    "canh_bao": it["loi"] or ""})
    return {"thu_muc": [str(d) for d in folders], "video": out, "canh_bao": warns}


def count_new(info):
    """Số video chưa đăng (không trùng)."""
    return sum(1 for v in info["video"] if not v["trung"])


def fallback_folder(kenh, ch_dir: Path, day: date):
    """Kênh KHÔNG có thư mục ngày `day`: lấy thư mục có ngày GẦN NHẤT với `day` (không giới hạn số ngày)
    mà còn video chưa đăng. Cách đều 2 phía thì lấy ngày sau. Trả về {ngay, thu_muc, so_video} hoặc None."""
    days = sorted({pr[0] for d in ch_dir.iterdir() if d.is_dir()
                   for pr in [phan.parse_folder(d.name, day)] if pr and pr[0] != day},
                  key=lambda dd: (abs((dd - day).days), -dd.toordinal()))
    for dd in days:
        info = videos(kenh, ch_dir, dd)
        n = count_new(info)
        if n:
            return {"ngay": dd.isoformat(), "thu_muc": ", ".join(Path(f).name for f in info["thu_muc"]), "so_video": n}
    return None


def videos_for(kenh, ch_dir: Path, day: date):
    """Video sẽ đăng cho kênh trong phiên ngày `day`: thư mục đúng ngày, không có thì thư mục cũ chưa đăng."""
    info = videos(kenh, ch_dir, day)
    info["du_phong"] = None
    if not info["thu_muc"]:
        fb = fallback_folder(kenh, ch_dir, day)
        if fb:
            info = videos(kenh, ch_dir, date.fromisoformat(fb["ngay"]))
            info["du_phong"] = fb
    return info


def mark_posted(kenh, vids, day: date):
    """Bấm 'Xong kênh': mọi video KHÔNG trùng được ghi vào sổ đã đăng."""
    now = datetime.now(JST).isoformat(timespec="seconds")  # giờ Nhật, khớp đồng hồ trên giao diện
    with lock:
        reg = read_json(REGISTRY_FILE, {})
        n = 0
        for v in vids:
            if v["trung"]:
                continue
            reg.setdefault(f"{kenh}|{v['hash']}", {"video": v["duong_dan"], "ngay": day.strftime("%d/%m"), "luc": now})
            n += 1
        write_json(REGISTRY_FILE, reg)
        prog = read_json(PROGRESS_FILE, {})
        prog.setdefault(day.isoformat(), {})[kenh] = {"luc": now, "so_video": n}
        write_json(PROGRESS_FILE, prog)
    return n


def progress(day: date):
    return read_json(PROGRESS_FILE, {}).get(day.isoformat(), {})
