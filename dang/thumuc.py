"""Quét thư mục: <gốc>/<kênh>/<thư mục ngày>/video. Sắp đúng thứ tự phần, cảnh báo thiếu/trùng phần,
chặn video trùng nội dung hoặc đã đăng trên kênh (sổ da_dang.json)."""
import hashlib
import os
from datetime import date, datetime
from pathlib import Path

from chung import read_json, write_json

from . import phan
from .cauhinh import JST, PENDING_FILE, PROGRESS_FILE, REGISTRY_FILE, lock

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
    waiting = pending_hashes(kenh)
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
        elif h in waiting:   # lượt trước bấm Xong kênh nhưng chưa xác nhận -> tạm chặn để khỏi đăng trùng
            dup = "Chờ xác nhận đã đăng hay chưa (tick ở mục “Chờ xác nhận” trong thẻ Đăng TikTok)"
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
    """Ghi các video (đã được anh xác nhận là đăng thật) vào sổ đã đăng. Trả về số video ghi mới."""
    now = datetime.now(JST).isoformat(timespec="seconds")  # giờ Nhật, khớp đồng hồ trên giao diện
    with lock:
        reg = read_json(REGISTRY_FILE, {})
        n = 0
        for v in vids:
            key = f"{kenh}|{v['hash']}"
            if key in reg:
                continue
            reg[key] = {"video": v["duong_dan"], "ngay": day.strftime("%d/%m"), "luc": now}
            n += 1
        write_json(REGISTRY_FILE, reg)
        prog = read_json(PROGRESS_FILE, {})
        old = prog.setdefault(day.isoformat(), {}).get(kenh) or {}
        prog[day.isoformat()][kenh] = {"luc": now, "so_video": int(old.get("so_video") or 0) + n}
        write_json(PROGRESS_FILE, prog)
    return n


# ---------------------------------------------------------------- Chờ xác nhận đã đăng
# Bấm "Xong kênh" (nút hoặc phím tắt khi đang ở Firefox) KHÔNG tự ghi cả thư mục là đã đăng nữa: video mới của kênh được
# đưa vào danh sách chờ; anh tick đúng video đã đăng thật rồi bấm Ghi sổ. Video còn chờ thì tạm chặn ở lượt sau.

def queue_confirm(kenh, vids, day: date):
    """Đưa các video chưa đăng (không trùng) của kênh vào danh sách chờ xác nhận. Trả về số video."""
    new = [{"hash": v["hash"], "duong_dan": v["duong_dan"], "ten": v["ten"], "phan": v.get("phan")}
           for v in vids if not v["trung"]]
    if not new:
        return 0
    now = datetime.now(JST).isoformat(timespec="seconds")
    with lock:
        items = read_json(PENDING_FILE, [])
        for it in items:   # cùng kênh + cùng ngày đã có trong danh sách chờ -> gộp thêm video
            if it["kenh"] == kenh and it["ngay"] == day.isoformat():
                have = {v["hash"] for v in it["video"]}
                it["video"] += [v for v in new if v["hash"] not in have]
                it["luc"] = now
                break
        else:
            items.append({"id": f"{kenh}|{day.isoformat()}|{now}", "kenh": kenh, "ngay": day.isoformat(),
                          "luc": now, "video": new})
        write_json(PENDING_FILE, items)
    return len(new)


def pending():
    return read_json(PENDING_FILE, [])


def pending_hashes(kenh):
    return {v["hash"] for it in pending() if it["kenh"] == kenh for v in it["video"]}


def confirm(pid, hashes):
    """Anh xác nhận: video có mã trong `hashes` đã đăng thật -> ghi sổ; video còn lại bỏ khỏi danh sách chờ
    (lượt sau lại được đăng). Trả về (kênh, số video ghi sổ)."""
    hashes = set(hashes or [])
    with lock:
        items = read_json(PENDING_FILE, [])
        it = next((x for x in items if x["id"] == pid), None)
        if not it:
            raise RuntimeError("Không còn mục chờ xác nhận này (có thể đã xác nhận rồi)")
        posted = [v for v in it["video"] if v["hash"] in hashes]
        n = mark_posted(it["kenh"], posted, date.fromisoformat(it["ngay"])) if posted else 0
        write_json(PENDING_FILE, [x for x in items if x["id"] != pid])
    return it["kenh"], n, len(it["video"]) - len(posted)


# ---------------------------------------------------------------- Part nào của video đang cắt đã đăng rồi
_posted_cache = {"sig": None}


def _posted_index():
    """Đường dẫn video đã đăng / đang chờ xác nhận -> giờ ghi; kèm (kênh, tên file). Sổ chưa đổi thì dùng lại bản đã đọc."""
    sig = tuple(os.stat(f).st_mtime_ns if os.path.exists(f) else 0 for f in (REGISTRY_FILE, PENDING_FILE))
    if _posted_cache["sig"] != sig:
        rows = [(k.split("|", 1)[0], r.get("video"), r.get("luc")) for k, r in read_json(REGISTRY_FILE, {}).items()]
        rows += [(it["kenh"], v["duong_dan"], it["luc"]) for it in pending() for v in it["video"]]
        paths, names = {}, set()
        for kenh, path, luc in rows:
            if not path:
                continue
            try:
                t = datetime.fromisoformat(luc).timestamp()
            except (TypeError, ValueError):
                t = 0
            key = os.path.normcase(os.path.normpath(path))
            paths[key] = max(t, paths.get(key, 0))
            names.add((os.path.normcase(kenh), os.path.basename(key)))
        _posted_cache.update(sig=sig, paths=paths, names=names)
    return _posted_cache["paths"], _posted_cache["names"]


def posted_parts(parts):
    """Số các part (của phần cắt) đã đăng hoặc đang chờ xác nhận -> nút Xuất chung bỏ qua, khỏi xuất lại + đăng trùng."""
    paths, names = _posted_index()
    out = []
    for p in parts:
        if p.get("status") != "done" or not p.get("file"):
            continue
        key = os.path.normcase(os.path.normpath(p["file"]))
        ok = p.get("posted") or paths.get(key, -1) >= (p.get("finished") or 0)   # file bị xuất đè SAU khi đăng thì không tính
        if not ok and "posted" not in p:   # part xuất từ bản tool cũ: nhận theo kênh + tên file (tiêu đề + số part)
            ok = (os.path.basename(os.path.dirname(os.path.dirname(key))), os.path.basename(key)) in names
        if ok:
            out.append(p["n"])
    return out


def progress(day: date):
    return read_json(PROGRESS_FILE, {}).get(day.isoformat(), {})
