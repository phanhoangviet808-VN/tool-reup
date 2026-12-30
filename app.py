"""Máy chủ nhỏ chạy trên máy tính (bản reup), 1 chương trình cho cả 2 việc:
  - Cắt video: kiểm tra lồng tiếng Nhật, tải video, lấy phụ đề Nhật + Việt có sẵn trên YouTube (thiếu tiếng Việt thì
    dịch bằng Claude), khung xem + cắt part có phụ đề.
  - Đăng TikTok (gói dang/): mở từng kênh để anh đăng — IP Tokyo, Firefox TikTok Studio, thư mục video, sổ đã đăng."""
import glob
import json
import os
import re
import subprocess
import sys
import threading
import time
import traceback
import unicodedata
import uuid
import webbrowser
from datetime import date
from concurrent.futures import ThreadPoolExecutor

from flask import Flask, abort, jsonify, request, send_file, send_from_directory

import longtieng as L
import pipeline as P
import tiktok as T
import vpn
from chung import pick_folder, pick_videos, write_text
from dang import api as dang

# Mỗi video đã xử lý được lưu thành 1 file trong thư mục này -> tắt máy mở lại vẫn còn, không phải làm lại
JOBS_DIR = os.path.join(P.ROOT, "Video-da-tai")
os.makedirs(JOBS_DIR, exist_ok=True)
PORT = 8766   # khác cổng tool dịch cũ (8765) để 2 tool chạy cùng lúc được
VIDEO_EXT = {".mp4", ".mkv", ".mov", ".avi", ".webm", ".m4v", ".flv", ".wmv", ".ts", ".mp3", ".m4a", ".wav"}

app = Flask(__name__, static_folder=None)
app.json.ensure_ascii = False   # chữ Nhật / Việt gửi thẳng, danh sách nhẹ hơn hẳn
app.register_blueprint(dang.bp)   # thẻ 📤 Đăng TikTok: /dang/
jobs = {}
lock = threading.Lock()
save_lock = threading.Lock()
executor = ThreadPoolExecutor(max_workers=P.SETTINGS["max_parallel_videos"])
downloader = ThreadPoolExecutor(max_workers=2)   # đo thực tế: 2 là nhanh nhất, 3 trở lên bị YouTube chặn (403)
executor_io = ThreadPoolExecutor(max_workers=5)  # việc lặt vặt chạy song song (lấy tiêu đề video…)
cancels = {}   # id video -> tín hiệu "đã bấm Dừng"
FINISHED = ("done", "error", "stopped", "nodub")   # nodub = không có lồng tiếng Nhật, chờ bấm Tự lồng tiếng
_renderer = []   # bộ xuất part TikTok: 2 part cùng lúc nếu có GPU, 1 nếu chỉ có CPU (tạo khi cần)
_renderer_lock = threading.Lock()
part_cancels = {}   # id part -> tín hiệu dừng


def renderer():
    with _renderer_lock:
        if not _renderer:
            _renderer.append(ThreadPoolExecutor(max_workers=T.parallel_parts()))
        return _renderer[0]


def cancel_of(job):
    return cancels.setdefault(job["id"], threading.Event())


def save(job):
    with save_lock:   # chụp + ghi liền 1 mạch: 2 luồng cùng lưu 1 video thì bản mới hơn luôn ghi sau cùng
        with lock:
            data = json.dumps(job, ensure_ascii=False)
        write_text(os.path.join(JOBS_DIR, job["id"] + ".json"), data)


def run_download(job):
    """Tải video YouTube về thư mục edit — chạy song song, không làm chậm việc dịch."""
    update(job, dl_status="downloading", dl_progress=0, dl_message="Đang tải video…")

    def cb(pct, msg):
        update(job, dl_progress=round(pct, 1), dl_message="Đang tải video " + msg)

    try:
        # video có lồng tiếng Nhật tự động của YouTube mà chọn "âm thanh gốc" -> tải bản âm thanh gốc (file tên riêng)
        orig = job.get("ja_audio") == "dub" and bool(job.get("orig_audio"))
        ja = bool(job.get("ja_audio")) and not orig
        path = P.download_video(job["source"], cb, cancel_of(job), ja_only=ja, tag=" (am thanh goc)" if orig else "")
        if orig:
            update(job, dl_status="done", dl_progress=100, file=path, file_orig=path,
                   dl_message="Đã lưu video (âm thanh gốc)")
        elif ja:
            update(job, dl_status="done", dl_progress=100, file=path, file_ja=path, dl_message="Đã lưu video (tiếng Nhật)")
        else:   # video không có lồng tiếng Nhật: bản gốc — cắt được luôn, tự lồng tiếng sau cũng dùng lại file này
            update(job, dl_status="done", dl_progress=100, file=path, file_orig=path,
                   dl_message="Đã lưu video gốc (không lồng tiếng Nhật)")
    except P.Stopped:
        update(job, dl_status="stopped", dl_message="Đã dừng tải video")
        remove_partial(job)
    except Exception as e:
        if cancel_of(job).is_set():
            update(job, dl_status="stopped", dl_message="Đã dừng tải video")
            remove_partial(job)
            save(job)
            return
        traceback.print_exc()
        msg = re.sub(r"\x1b\[[0-9;]*m|^ERROR:\s*", "", str(e))   # bỏ mã màu của yt-dlp
        if P._is_net(e):
            msg = "mất kết nối YouTube (mạng / VPN) — kiểm tra mạng rồi bấm ↻ Làm tiếp"
        elif isinstance(e, P.Blocked):   # báo ngay ở dòng tải video, không thử lại
            msg = P.block_hint()
        update(job, dl_status="error", dl_message="Tải video lỗi: " + msg[:200])
    save(job)
    if job.get("dl_status") == "done":
        ensure_proxy(job)   # tải xong -> tạo ngay bản xem nhẹ để kéo timeline mượt


def audio_label(job):
    if job.get("ja_audio") == "dub":
        if job.get("orig_audio"):
            return "Âm thanh gốc — không dùng lồng tiếng Nhật của YouTube"
        return "Lồng tiếng Nhật tự động (YouTube)"
    return "Video gốc tiếng Nhật"


@app.post("/api/jobs/<jid>/audio")
def job_audio(jid):
    """Video có lồng tiếng Nhật tự động của YouTube: {orig: true} = dùng âm thanh gốc, {orig: false} = lồng tiếng Nhật.
    Bản nào tải rồi thì dùng lại, chưa có thì tải."""
    job = jobs.get(jid) or abort(404)
    if job.get("ja_audio") != "dub":
        return jsonify(error="Video này không có bản lồng tiếng Nhật của YouTube để đổi."), 400
    if job.get("dl_status") in ("queued", "downloading"):
        return jsonify(error="Video đang tải — chờ tải xong (hoặc bấm ⏹ Dừng) rồi đổi âm thanh."), 400
    orig = bool((request.get_json(force=True, silent=True) or {}).get("orig"))
    have = job.get("file_orig" if orig else "file_ja")
    if not orig and not have and job.get("file") and not job.get("orig_audio"):
        have = job["file"]   # bản cũ (chưa ghi file_ja): file hiện tại chính là bản tiếng Nhật
    cancels[jid] = threading.Event()
    with lock:
        job["orig_audio"] = orig
        job["audio_source"] = audio_label(job)
    if have and os.path.isfile(have):
        update(job, file=have, dl_status="done", dl_progress=100,
               dl_message="Đã lưu video (âm thanh gốc)" if orig else "Đã lưu video (tiếng Nhật)")
        ensure_proxy(job)
    else:
        update(job, file=None, dl_status=None, dl_progress=0, dl_message="")
        start_download(job)
    save(job)
    return jsonify(ok=True)


def remove_partial(job):
    """Xoá phần video tải dở để không rác thư mục."""
    vid = job.get("video_id") or ""
    folder = P.download_folder()   # cả mảnh tải dở của kiểu tải nhiều luồng (…​.part-Frag12)
    for f in glob.glob(os.path.join(folder, f"*[[]{vid}[]]*.part")) + glob.glob(os.path.join(folder, f"*[[]{vid}[]]*.part-Frag*")):
        try:
            os.remove(f)
        except OSError:
            pass


def start_download(job):
    # chưa kiểm tra lồng tiếng Nhật -> chưa tải (đã kiểm tra mà không có thì ja_audio = None, vẫn tải video gốc)
    if job["kind"] != "youtube" or "ja_audio" not in job:
        return
    if not job.get("ja_audio") and job.get("dub"):   # đang / đã tự lồng tiếng: file video do bước lồng tiếng tạo
        return
    if job.get("file") and os.path.exists(job["file"]):
        return
    if job.get("dl_status") in ("queued", "downloading"):
        return
    update(job, dl_status="queued", dl_progress=0, dl_message="Chờ tải video…", cleaned=None)
    downloader.submit(run_download, job)


def update(job, **kw):
    with lock:
        job.update(kw)
        if "file" in kw or "proxy" in kw:
            _exists.clear()
    if kw.get("status") in FINISHED:
        save(job)


def no_ja_audio(job, chk):
    """Video không có lồng tiếng Nhật: vẫn tải bản gốc để cắt, lấy sẵn phụ đề gốc phòng khi cần tự lồng tiếng."""
    langs = ", ".join(chk["audio_langs"]) or "không rõ"
    update(job, audio_source=f"Video gốc ({langs})")
    start_download(job)   # vẫn tải video gốc -> cắt / xuất part được luôn, không bắt buộc tự lồng tiếng
    src_lines, src_lang = [], None
    if not job.get("no_subs"):
        update(job, message="Không có lồng tiếng Nhật — đang kiểm tra phụ đề gốc (để tự lồng tiếng nếu cần)…")
        try:
            src_lines, src_lang = orig_lines(chk["info"])
        except P.UserError as e:   # phụ đề gốc bị chặn: không sao, vẫn cắt video gốc được
            print("  phu de goc loi:", str(e)[:120])
    if src_lines:
        update(job, src_lang=src_lang, lines=src_lines)
    has = f"có phụ đề gốc ({src_lang}, {len(src_lines)} câu) — " if src_lines else ""
    update(job, status="nodub", progress=0, finished=time.time(),
           message=f"Không có lồng tiếng Nhật (âm thanh: {langs}) — {has}đã tải video gốc, cắt part được luôn. "
                   "Muốn lồng tiếng Nhật thì bấm 🎙")
    if P.SETTINGS.get("auto_dub") and src_lines:
        request_dub(job, P.SETTINGS.get("dub_voice"), P.SETTINGS.get("dub_bg"))


# 3 hàm lấy câu thoại theo loại video. Trả về list câu; None = xong luôn, không cần phụ đề / dịch.

def youtube_lines(job, cancel, stage, started):
    # Bước 1: kiểm tra video có lồng tiếng Nhật + phụ đề Nhật/Việt không
    update(job, status="fetching", message="Đang kiểm tra lồng tiếng Nhật và phụ đề trên YouTube…", progress=2)
    try:
        chk = P.youtube_check(job["source"], lambda m: update(job, message=m), cancel)
    except P.Blocked:
        raise P.UserError(P.block_hint())
    update(job, title=chk["title"] or job["title"], duration=chk["duration"], ja_audio=chk["ja_audio"],
           ja_sub=chk["ja_sub"], vi_sub=chk["vi_sub"], audio_langs=chk["audio_langs"],
           channel_src=chk["info"].get("channel") or chk["info"].get("uploader") or "")
    if not chk["ja_audio"]:
        no_ja_audio(job, chk)
        return None
    update(job, audio_source=audio_label(job))
    if not (job.get("redo_subs") and job.get("cleaned")):   # làm lại phụ đề của video đã dọn file gốc -> không tải lại video
        start_download(job)   # có lồng tiếng Nhật -> tải ngay, song song với việc lấy phụ đề
    if job.get("no_subs"):   # video đã có phụ đề sẵn -> chỉ tải video để cắt, không lấy / dịch phụ đề
        finish_no_subs(job, started)
        return None
    update(job, message="Đang lấy phụ đề tiếng Nhật và tiếng Việt từ YouTube…", progress=5, src_lang=None)
    blocked = False
    try:
        lines = P.youtube_subtitles_pair(chk["info"])
    except Exception as e:   # lấy phụ đề lỗi vì bất kỳ lý do gì -> không dừng, chuyển sang AI nghe
        if P._is_net(e):   # mất mạng: AI nghe cũng phải tải âm thanh từ YouTube -> báo luôn để kiểm tra mạng / VPN
            raise P.UserError(P.NET_HINT)
        lines, blocked = None, True
        print("  lay phu de Nhat loi -> AI nghe am thanh tao phu de Nhat:", str(e)[:150])
    if lines:
        has_vi = sum(1 for l in lines if l.get("vi"))
        src = "Phụ đề YouTube: Nhật" + (" + Việt" if has_vi >= len(lines) * 0.7 else " · dịch Việt bằng AI")
        update(job, sub_source=src, progress=10, duration=job["duration"] or lines[-1]["end"])
    else:
        # không lấy được phụ đề Nhật (YouTube chặn / video không có) -> cách cũ: AI nghe tiếng Nhật
        # trong video tạo phụ đề Nhật, rồi Claude dịch sang tiếng Việt
        why = "bị chặn" if blocked else "không có"
        update(job, status="fetching", progress=4,
               message=f"Phụ đề tiếng Nhật trên YouTube {why} — đang lấy âm thanh để AI tự nghe tạo phụ đề…")
        audio = whisper_audio(job, cancel)
        update(job, status="transcribing", message="AI đang nghe tiếng Nhật để tạo phụ đề…",
               sub_source=f"AI nghe giọng nói tạo phụ đề Nhật (phụ đề YouTube {why}) · dịch Việt bằng AI")
        lines = P.transcribe(audio, job["duration"], stage(5, 60))
    return lines


def web_lines(job, cancel, stage, started):
    # link trang khác (TikTok, niconico, X…): tải video về rồi nhận diện giọng nói
    if not (job.get("file") and os.path.isfile(job["file"])):
        update(job, status="fetching", message="Đang tải video từ link…", progress=1)
        path = P.download_video(job["source"], lambda pct, msg: update(job, message="Đang tải video " + msg),
                                cancel)
        update(job, file=path, dl_status="done", dl_progress=100, dl_message="Đã lưu video",
               title=os.path.splitext(os.path.basename(path))[0])
    if job.get("no_subs"):
        update(job, duration=P.media_duration(job["file"]))
        finish_no_subs(job, started)
        return None
    update(job, duration=P.media_duration(job["file"]), status="transcribing",
           message="Đang nhận diện giọng nói tiếng Nhật…", sub_source="AI nhận diện giọng nói", progress=5)
    lines = P.transcribe(job["file"], job["duration"], stage(5, 60))
    return lines


def local_lines(job, cancel, stage, started):
    if not os.path.exists(job["source"]):
        raise P.UserError("Không tìm thấy file: " + job["source"])
    if job.get("no_subs"):
        update(job, duration=P.media_duration(job["source"]))
        finish_no_subs(job, started)
        return None
    update(job, duration=P.media_duration(job["source"]), status="transcribing",
           message="Đang nhận diện giọng nói tiếng Nhật…", sub_source="AI nhận diện giọng nói", progress=2)
    lines = P.transcribe(job["source"], job["duration"], stage(2, 60))
    return lines


def run_job(job):
    cancel = cancel_of(job)
    if cancel.is_set():   # bấm Dừng khi video còn đang chờ
        update(job, status="stopped", message="Đã dừng")
        return
    started = time.time()
    update(job, started=started)

    def stage(lo, hi):
        def cb(pct, msg):
            if cancel.is_set():
                raise P.Stopped()
            kw = {}
            if pct is not None:
                kw["progress"] = round(lo + (hi - lo) * pct / 100, 1)
            if msg:
                kw["message"] = msg
            if kw:
                update(job, **kw)
        return cb

    try:
        old = [] if job.get("redo_subs") else job.get("lines") or []   # làm lại: bản cũ vẫn giữ tới khi có câu mới
        if old and any(l.get("vi") for l in old) and all(l.get("ja") for l in old):
            # dịch tiếp video đã dừng giữa chừng: giữ phần đã dịch, chỉ dịch các câu còn thiếu
            lines = old
            update(job, progress=10)
        else:
            get = {"youtube": youtube_lines, "web": web_lines}.get(job["kind"], local_lines)
            lines = get(job, cancel, stage, started)
            if lines is None:
                return
        if not lines:
            raise P.UserError("Không nhận được câu thoại tiếng Nhật nào trong video.")
        if cancel.is_set():
            raise P.Stopped()
        base = job["progress"]
        job.pop("redo_subs", None)
        for l in lines:
            l.setdefault("vi", "")
        todo = sum(1 for l in lines if not l.get("vi"))
        # cùng một danh sách: câu nào dịch xong là giao diện thấy ngay. Chỉ dịch các câu chưa có tiếng Việt.
        if todo:
            update(job, status="translating", message=f"Đang dịch {todo} câu sang tiếng Việt…", lines=lines)
            P.translate(lines, job.get("title"), stage(base, 100), cancel)
        else:
            update(job, lines=lines)
        update(job, status="done", progress=100, lines=lines, message="Hoàn tất",
               finished=time.time(), elapsed=round(time.time() - started))
    except P.Stopped:
        done_n = sum(1 for l in (job.get("lines") or []) if l.get("vi"))
        update(job, status="stopped", finished=time.time(),
               message=f"Đã dừng (dịch được {done_n}/{len(job.get('lines') or [])} câu)")
    except P.UserError as e:
        update(job, status="error", message=str(e), finished=time.time())
    except Exception as e:
        traceback.print_exc()
        update(job, status="error", message=P.block_hint() if isinstance(e, P.Blocked) else
               P.NET_HINT if P._is_net(e) else "Lỗi: " + str(e)[:300], finished=time.time())


def whisper_audio(job, cancel):
    """File âm thanh tiếng Nhật cho AI nghe: video đã tải về rồi thì dùng luôn; chưa thì tải riêng bản âm thanh
    (nhỏ, nhanh); tải âm thanh lỗi -> chờ tải xong video rồi nghe từ file video."""
    # dùng âm thanh gốc (không phải tiếng Nhật) -> file video không nghe được tiếng Nhật, phải tải riêng bản tiếng Nhật
    orig = job.get("orig_audio") and job.get("ja_audio") == "dub"
    f = None if orig else video_path(job)
    if f:
        return f
    try:
        return P.youtube_audio(job["source"], job["video_id"])
    except Exception as e:
        if orig:
            raise P.UserError("Không lấy được phụ đề lẫn âm thanh tiếng Nhật từ YouTube: " + str(e)[:120]
                              + ". " + P.block_hint())
        print("  tai am thanh rieng loi -> cho tai xong video:", str(e)[:150])
    start_download(job)
    while job.get("dl_status") in ("queued", "downloading"):
        update(job, message="Đang chờ tải xong video để AI nghe tiếng Nhật… " + (job.get("dl_message") or ""))
        if cancel.wait(2):
            raise P.Stopped()
    f = video_path(job)
    if not f:
        raise P.UserError("Không lấy được phụ đề lẫn âm thanh từ YouTube (" + (job.get("dl_message") or "tải lỗi")
                          + "). " + P.block_hint())
    return f


NO_SUBS_MSG = "Không tạo phụ đề (video đã có phụ đề sẵn) — cắt part được luôn"


def finish_no_subs(job, started=None):
    update(job, status="done", progress=100, message=NO_SUBS_MSG, sub_source="", finished=time.time(),
           elapsed=round(time.time() - (started or time.time())))


def orig_lines(info):
    """Câu phụ đề ngôn ngữ gốc [{start, end, src}] + mã ngôn ngữ; ([], None) nếu không có / không lấy được."""
    try:
        return P.original_sentences(info)
    except Exception as e:
        print("  [phu de goc] loi:", str(e)[:150])
        if P._is_block(e):
            raise P.UserError(P.block_hint())
        return [], None


# ---------------------------------------------------------------- Tự lồng tiếng Nhật

def request_dub(job, voice=None, bg=None):
    voice = voice if voice in L.VOICES else "nu"
    bg = bg if bg in L.BG_MODES else "stems"
    cancels[job["id"]] = threading.Event()
    update(job, dub=True, dub_voice=voice, dub_bg=bg, status="queued", progress=0, message="Chờ tự lồng tiếng…")
    save(job)
    executor.submit(run_dub, job)


def finish_undub(job):
    """Bỏ tự lồng tiếng: dùng lại video gốc (không lồng tiếng Nhật) để cắt part. File lồng tiếng đã làm vẫn để nguyên."""
    cancels[job["id"]] = threading.Event()
    orig = job.get("file_orig")
    has = bool(orig and os.path.isfile(orig))
    langs = ", ".join(job.get("audio_langs") or []) or "không rõ"
    update(job, dub=False, file=orig if has else None, dl_status="done" if has else None,
           dl_progress=100 if has else 0, dl_message="Đã lưu video gốc (không lồng tiếng Nhật)" if has else "",
           audio_source=f"Video gốc ({langs})", sub_source="", status="nodub", progress=0, finished=time.time(),
           message="Đã bỏ tự lồng tiếng — dùng video gốc để cắt part (muốn lồng tiếng Nhật lại thì bấm 🎙)")
    save(job)
    if not has:
        start_download(job)
    else:
        ensure_proxy(job)


@app.post("/api/jobs/<jid>/undub")
def undub_job(jid):
    """✕ Bỏ tự lồng tiếng: đang lồng thì dừng hẳn; đã lồng xong thì quay về video gốc."""
    job = jobs.get(jid) or abort(404)
    if not job.get("dub"):
        return jsonify(error="Video này không tự lồng tiếng."), 400
    with lock:
        job["dub"] = False
    if job["status"] in FINISHED:
        finish_undub(job)
    else:
        cancel_of(job).set()   # run_dub đang chạy / đang chờ -> dừng rồi tự chuyển về video gốc
    return jsonify(ok=True)


def run_dub(job):
    """Song song: tải video gốc -> tách giọng  ||  Claude dịch (vừa thời gian) -> đọc giọng Nhật. Rồi ghép."""
    cancel = cancel_of(job)
    if cancel.is_set():
        if not job.get("dub"):   # bấm "bỏ lồng tiếng" khi còn đang chờ
            finish_undub(job)
        else:
            update(job, status="stopped", message="Đã dừng")
        return
    started = time.time()
    voice, vname, cps = L.voice_of(job.get("dub_voice"))
    stems = job.get("dub_bg", "stems") == "stems"
    st = {"tr": 0.0, "tts": 0.0, "dl": 0.0, "sep": 0.0, "sep_dev": "", "phase": ""}
    sep_box = []

    def show():
        parts = [f"dịch {st['tr']:.0f}%", f"đọc giọng {st['tts']:.0f}%", f"tải video {st['dl']:.0f}%"]
        if stems:
            dev = f" ({st['sep_dev']})" if st["sep_dev"] else ""
            parts.append(f"tách giọng{dev} {st['sep']:.0f}%")
        prog = st["tr"] * .3 + st["tts"] * .25 + st["dl"] * .15 + (st["sep"] * .2 if stems else 20) + 0
        update(job, progress=round(min(99, prog * 0.95), 1), message=(st["phase"] or "Đang tự lồng tiếng Nhật: ") + " · ".join(parts))

    def dl_work():
        # video gốc đang được tải sẵn (để cắt luôn) -> chờ xong rồi dùng lại, không tải 2 lần cùng 1 file
        while job.get("dl_status") in ("queued", "downloading") and not job.get("file_orig"):
            st["dl"] = job.get("dl_progress") or 0
            if cancel.wait(1):
                raise P.Stopped()
        src = job.get("file_orig")
        if not (src and os.path.isfile(src)):
            def cb(pct, msg):
                st["dl"] = pct
            src = P.download_video(job["source"], cb, cancel, ja_only=False)
            update(job, file_orig=src)
        st["dl"] = 100
        if stems:
            sep_box.append(L.Separator(src, L.bg_path(job.get("video_id") or job["id"])))
        return src

    try:
        update(job, status="dubbing", started=started, finished=None, message="Đang chuẩn bị tự lồng tiếng Nhật…")
        lines = job.get("lines") or []
        if not lines or not any(l.get("src") for l in lines):
            chk = P.youtube_check(job["source"], lambda m: update(job, message=m), cancel)
            lines, lang = orig_lines(chk["info"])
            if not lines:
                raise P.UserError("Video không có phụ đề nào để tự lồng tiếng.")
            update(job, lines=lines, src_lang=lang)
        dl_future = executor_io.submit(dl_work)
        # dịch Claude (câu ngắn vừa thời gian đọc) — song song với tải video + tách giọng
        if not all(P.l_ok(l) for l in lines) or job.get("dub_cps") != cps:
            if job.get("dub_cps") not in (None, cps):   # đổi giọng (tốc độ đọc khác) -> dịch lại cho vừa
                for l in lines:
                    l.pop("ja", None)
            def tr_cb(pct, msg):
                if cancel.is_set():
                    raise P.Stopped()
                if pct is not None:
                    st["tr"] = pct
                if msg:
                    st["phase"] = msg + " "
                show()
            P.translate_ja_vi(lines, job.get("title"), tr_cb, cancel, fit=True, cps=cps)
            update(job, dub_cps=cps)
        st["tr"] = 100
        st["phase"] = ""
        update(job, lines=lines)

        def tts_cb(pct):
            st["tts"] = pct
            if stems and sep_box:
                st["sep"], st["sep_dev"] = sep_box[0].progress, sep_box[0].label()
            show()
        paths = L.tts_all([l["ja"] for l in lines], voice, tts_cb, cancel)
        st["tts"] = 100
        # chờ tải video + tách giọng xong
        while not dl_future.done():
            if cancel.wait(0.5):
                raise P.Stopped()
            show()
        src = dl_future.result()
        bg = None
        if stems:
            sep = sep_box[0]
            while not sep.done.wait(0.5):
                if cancel.is_set():
                    sep.kill()
                    raise P.Stopped()
                st["sep"], st["sep_dev"] = sep.progress, sep.label()
                show()
            if sep.error:
                print("  tach giong loi -> giam nho tieng goc:", sep.error)
            else:
                bg = sep.out
            st["sep"] = 100
        st["phase"] = "Đang ghép giọng Nhật vào video… "
        show()
        total = P.media_duration(src) or job.get("duration") or (lines[-1]["end"] + 2)
        dub, fast, late = L.place(lines, paths, total)
        out = L.mix(src, dub, bg, L.dub_path(src), total)
        if not job.get("dub"):   # bấm "bỏ lồng tiếng" đúng lúc đang ghép -> vẫn dùng video gốc
            finish_undub(job)
            return
        how = "tách bỏ giọng gốc" if bg else "giảm nhỏ tiếng gốc" + (" (tách giọng lỗi)" if stems else "")
        update(job, file=out, dl_status="done", dl_progress=100, dl_message="Đã tự lồng tiếng Nhật", lines=lines,
               audio_source=f"Tự lồng tiếng Nhật ({vname}, {how})",
               sub_source=f"Phụ đề gốc ({job.get('src_lang') or '?'}) · Claude dịch Nhật + Việt",
               status="done", progress=100, finished=time.time(), elapsed=round(time.time() - started),
               message=f"Hoàn tất tự lồng tiếng · {len(lines)} câu, {fast} câu đọc nhanh hơn để vừa thời gian")
        ensure_proxy(job)
    except P.Stopped:
        for s in sep_box:
            s.kill()
        if not job.get("dub"):   # bấm "bỏ lồng tiếng" -> quay về video gốc
            finish_undub(job)
            return
        update(job, status="stopped", finished=time.time(), message="Đã dừng tự lồng tiếng (bấm ↻ Làm tiếp để làm nốt)")
    except P.UserError as e:
        update(job, status="error", message=str(e), finished=time.time())
    except Exception as e:
        traceback.print_exc()
        for s in sep_box:
            s.kill()
        update(job, status="error", message="Lỗi tự lồng tiếng: " + str(e)[:300], finished=time.time())


def same_video(a, b):
    if a["kind"] != b["kind"]:
        return False
    if a["kind"] == "youtube":
        return a.get("video_id") == b.get("video_id")
    if a["kind"] == "web":
        return a["source"] == b["source"]
    return (os.path.normcase(a["source"]) == os.path.normcase(b["source"])
            and a.get("size") == b.get("size"))


def add_job(kind, source, subs=True, ja_dub=True):
    """subs=False: video đã có phụ đề sẵn -> chỉ tải video (để cắt part), không lấy / dịch phụ đề.
    ja_dub=False: video có lồng tiếng Nhật tự động của YouTube thì vẫn tải ÂM THANH GỐC."""
    jid = uuid.uuid4().hex[:10]
    job = {"id": jid, "kind": kind, "source": source, "status": "queued", "progress": 0,
           "message": "Đang chờ tới lượt…", "created": time.time(), "lines": [], "duration": 0,
           "title": os.path.basename(source) if kind == "local" else source, "no_subs": not subs,
           "orig_audio": not ja_dub}
    if kind == "youtube":
        job["video_id"] = P.youtube_id(source)
    elif kind == "local":
        job["size"] = os.path.getsize(source)
    # Video đã dịch rồi -> dùng lại kết quả, không tốn hạn mức Claude
    with lock:
        old = next((j for j in jobs.values() if j["status"] == "done" and same_video(j, job)), None)
    if old:
        start_download(old)   # làm rồi nhưng chưa có file video (hoặc file đã bị xoá) -> tải lại
        if subs and old.get("no_subs"):   # lần trước bỏ qua phụ đề, lần này cần -> tạo phụ đề
            request_subs(old)
        return old
    with lock:
        jobs[jid] = job
    save(job)
    executor.submit(run_job, job)   # video YouTube: kiểm tra lồng tiếng Nhật xong mới tải (trong run_job)
    return job


def check_file(job):
    """File video đã bị xoá (edit xong dọn đi, hoặc chép tool sang máy khác) -> coi như chưa tải."""
    if job.get("dl_status") == "done" and not (job.get("file") and os.path.isfile(job["file"])):
        job.update(dl_status=None, dl_progress=0, dl_message="", file=None)


def load_history():
    for name in os.listdir(JOBS_DIR):
        try:
            with open(os.path.join(JOBS_DIR, name), encoding="utf-8") as f:
                job = json.load(f)
        except Exception:
            continue
        jobs[job["id"]] = job
        if job["status"] not in FINISHED:   # tắt máy giữa chừng -> làm tiếp
            job.update(status="queued", progress=0, message="Đang chờ tới lượt…")
            executor.submit(run_dub if job.get("dub") else run_job, job)
        if job.get("dl_status") in ("queued", "downloading"):   # tải dở -> tải tiếp
            job["dl_status"] = None
            start_download(job)
        elif job["status"] == "nodub" and not job.get("dub") and not job.get("dl_status"):
            start_download(job)   # video không lồng tiếng Nhật làm từ bản cũ (chưa tải) -> tải video gốc để cắt được
        for part in job.get("parts") or []:   # part đang xuất dở -> xuất lại
            if part["status"] in ("queued", "rendering"):
                part.update(status="queued", progress=0, message="Chờ xuất…")
                submit_part(job, part)


# ---------------------------------------------------------------- API

_CODE = glob.glob(os.path.join(P.ROOT, "*.py")) + glob.glob(os.path.join(P.ROOT, "dang", "*.py"))


def _code_stamp():
    return max((os.path.getmtime(f) for f in _CODE if os.path.exists(f)), default=0)


_STARTED_STAMP = _code_stamp()


@app.get("/api/version")
def version():
    """stale = code tool đã được sửa sau khi mở cửa sổ đen -> giao diện nhắc mở lại start.bat."""
    return jsonify(stale=_code_stamp() > _STARTED_STAMP + 1, tu_thay=True)   # tu_thay: bấm lại start.bat là tự thay bản này


def busy_reason():
    """Việc đang chạy dở (không dấu, để in ra cửa sổ đen); rảnh thì ""."""
    st = dang.brief()
    if st["active"] or st["busy"]:
        return "dang mo kenh de dang (bam Xong kenh truoc)"
    with lock:
        n = sum(map(_busy, jobs.values()))
    return f"{n} video dang tai / xu ly / xuat part" if n else ""


@app.post("/api/quit")
def quit_tool():
    """Tắt tool: nút ⏻ Tắt tool, hoặc start.bat / biểu tượng app thay bản cũ sau khi cập nhật. Đang dở việc thì không tắt."""
    if request.headers.get("X-Start-Bat") != "1":   # trang web lạ không gửi được tiêu đề này -> không tắt được tool
        abort(403)
    why = busy_reason()
    if why:
        return jsonify(busy=why), 409

    def bye():
        time.sleep(0.4)       # kịp trả lời xong
        with save_lock:       # không tắt giữa lúc đang ghi file video
            os._exit(EXIT_CLOSE)
    threading.Thread(target=bye, daemon=True).start()
    return jsonify(ok=True)


@app.get("/")
def index():
    return send_from_directory(os.path.join(P.ROOT, "static"), "index.html")


@app.get("/favicon.ico")
def favicon():
    return send_from_directory(os.path.join(P.ROOT, "static"), "app.ico")


@app.get("/icons.js")
def icons_js():
    return send_from_directory(os.path.join(P.ROOT, "static"), "icons.js")


@app.post("/api/jobs")
def create_jobs():
    body = request.get_json(force=True)
    created, errors, reused = [], [], []
    before = set(jobs)
    subs = body.get("subs", True) is not False
    ja_dub = body.get("ja_dub", True) is not False
    if "ja_dub" in body:
        P.save_settings(prefer_ja_dub=ja_dub)
    for url in body.get("youtube", []):
        url = url.strip()
        if not url:
            continue
        if P.youtube_id(url):
            created.append(add_job("youtube", url, subs, ja_dub)["id"])
        elif re.match(r"https?://", url):   # link trang khác: yt-dlp tải được hơn 1000 trang
            created.append(add_job("web", url, subs)["id"])
        else:
            errors.append("Link không hợp lệ: " + url)
    for path in body.get("local", []):
        path = path.strip().strip('"').strip()
        if not path:
            continue
        if not os.path.isfile(path):
            errors.append("Không tìm thấy file: " + path)
            continue
        if os.path.splitext(path)[1].lower() not in VIDEO_EXT:
            errors.append("Không phải file video: " + path)
            continue
        created.append(add_job("local", path, subs)["id"])
    reused = [jid for jid in created if jid in before]
    P.save_settings(make_subs=subs)   # nhớ lựa chọn cho lần thêm video sau
    channel = (body.get("channel") or "").strip()
    if channel:   # thêm video lúc đang làm kênh X -> video thuộc kênh X (tìm tên kênh là thấy)
        for jid in created:
            job = jobs.get(jid)
            if job and not job.get("channel"):
                with lock:
                    job["channel"] = channel
                save(job)
    return jsonify(created=created, errors=errors, reused=reused)


# các mục giao diện cần để vẽ danh sách; phần nặng (câu phụ đề, part, đoạn cắt…) chỉ gửi cho video đang mở
LIST_KEYS = ("id", "kind", "source", "status", "message", "progress", "title", "created", "started", "finished", "elapsed",
             "duration", "file", "dl_status", "dl_progress", "dl_message", "cleaned", "ja_audio", "ja_sub", "vi_sub",
             "src_lang", "audio_source", "sub_source", "no_subs", "dub", "orig_audio", "channel",
             "post_msg", "post_bad", "post_t")
_exists = {}   # đường dẫn -> (lúc kiểm tra, có file không): khỏi hỏi ổ đĩa cả nghìn lần mỗi 2 giây


def exists_quick(path):
    now = time.time()
    t, ok = _exists.get(path, (0, False))
    if now - t > 20:
        ok = os.path.isfile(path)
        _exists[path] = (now, ok)
    return ok


def list_item(j, full):
    out = {k: j[k] for k in LIST_KEYS if k in j}
    src = j["source"] if j["kind"] == "local" else j.get("file")
    has = bool(src) and exists_quick(src)
    if j.get("dl_status") == "done" and not (j.get("file") and exists_quick(j["file"])):   # file video đã bị xoá
        out.update(dl_status=None, dl_progress=0, dl_message="", file=None)
    out["proxy_ok"] = bool(has and j.get("proxy") and j.get("proxy_src") == src and exists_quick(j["proxy"]))
    out["proxy_busy"] = j["id"] in proxy_busy
    out["thumb"] = j["id"] in thumbs
    out["last_part"] = max((p["n"] for p in j.get("parts") or [] if p["status"] == "done"), default=0)
    if full:
        out["parts"] = j.get("parts") or []
        out["posted"] = dang.posted_parts(out["parts"])
    return out


@app.get("/api/jobs")
def list_jobs():
    """?open=<id>: video đang mở trong khung xem -> kèm chi tiết từng part của video đó."""
    cur = request.args.get("open")
    with lock:
        out = [list_item(j, j["id"] == cur) for j in jobs.values()]
        out.sort(key=lambda j: -j["created"])
    for j in out:
        if not j["thumb"]:
            ensure_thumb(jobs.get(j["id"]))
    return jsonify(jobs=out, dang=dang.brief())


@app.get("/api/jobs/<jid>")
def get_job(jid):
    job = jobs.get(jid) or abort(404)
    opened[jid] = time.time()
    ensure_proxy(job)   # mở video ra xem -> chưa có bản xem nhẹ thì tạo ngầm
    with lock:
        check_file(job)
        return jsonify(job | {"proxy_ok": proxy_ok(job), "proxy_busy": jid in proxy_busy,
                              "posted": dang.posted_parts(job.get("parts") or [])})


@app.delete("/api/jobs/<jid>")
def delete_job(jid):
    job = jobs.get(jid) or abort(404)
    if job["status"] not in FINISHED or job.get("dl_status") in ("queued", "downloading") \
            or any(p["status"] in ("queued", "rendering") for p in job.get("parts") or []):
        return jsonify(error="Video đang dịch, đang tải hoặc đang xuất part, không xoá được"), 400
    with lock:
        jobs.pop(jid, None)
    thumbs.discard(jid)
    for f in [os.path.join(JOBS_DIR, jid + ".json"), job.get("proxy"), thumb_file(jid)]:   # bỏ cả bản xem nhẹ, ảnh bìa (không đụng file video)
        try:
            if f:
                os.remove(f)
        except OSError:
            pass
    return jsonify(ok=True)


def video_path(job):
    p = job["source"] if job["kind"] == "local" else job.get("file")
    return p if p and os.path.isfile(p) else None


# ---------------------------------------------------------------- Bản xem nhẹ (kéo timeline mượt)
# Chỉ để xem / kéo trong khung xem; xuất part + ảnh xem trước vẫn dùng file gốc chất lượng cao.
PROXY_DIR = os.path.join(P.DATA, "cache", "proxy")
proxy_pool = ThreadPoolExecutor(max_workers=1)   # tạo lần lượt từng video, không tranh máy với việc xuất part
proxy_busy = set()


def proxy_ok(job):
    src, px = video_path(job), job.get("proxy")
    return bool(src and px and job.get("proxy_src") == src and os.path.isfile(px))


def ensure_proxy(job):
    """Video sẵn sàng (tải xong / mở ra xem / đổi âm thanh…) mà chưa có bản xem nhẹ đúng file hiện tại -> tạo ngầm."""
    if P.SETTINGS.get("scrub_proxy") is False or not video_path(job) or proxy_ok(job) or job["id"] in proxy_busy:
        return
    if not P.find_ffmpeg():
        return
    proxy_busy.add(job["id"])
    proxy_pool.submit(run_proxy, job, video_path(job))


def run_proxy(job, src):
    import hashlib
    try:
        os.makedirs(PROXY_DIR, exist_ok=True)
        # tên theo file nguồn: đổi âm thanh gốc <-> lồng tiếng Nhật thì ra bản mới, không ghi đè bản đang phát
        out = os.path.join(PROXY_DIR, f"{job['id']}_{hashlib.md5(src.encode('utf-8')).hexdigest()[:8]}.mp4")
        if not os.path.isfile(out):
            t = time.time()
            T.make_proxy(src, out)
            print(f"  ban xem nhe: {os.path.basename(src)[:40]} ({time.time() - t:.0f}s)")
        if video_path(job) == src:
            old = job.get("proxy")
            update(job, proxy=out, proxy_src=src)
            save(job)
            if old and old != out:
                try:
                    os.remove(old)
                except OSError:
                    pass   # trình duyệt còn đang phát bản cũ -> để lần dọn sau
    except Exception as e:
        print("  tao ban xem nhe loi:", str(e)[:200])
    finally:
        proxy_busy.discard(job["id"])


def clean_proxies():
    """Xoá bản xem nhẹ của video đã xoá khỏi danh sách / bản cũ không còn dùng."""
    if not os.path.isdir(PROXY_DIR):
        return
    with lock:
        keep = {os.path.normcase(j["proxy"]) for j in jobs.values() if j.get("proxy")}
    for f in os.listdir(PROXY_DIR):
        p = os.path.join(PROXY_DIR, f)
        if os.path.normcase(p) not in keep:
            try:
                os.remove(p)
            except OSError:
                pass


# ---------------------------------------------------------------- Ảnh bìa trong danh sách video
# 1 khung hình của video trên máy, làm ngầm lần lượt từng cái rồi dùng lại mãi (video gốc bị dọn thì ảnh vẫn còn).
THUMB_DIR = os.path.join(P.DATA, "cache", "thumb")
thumb_pool = ThreadPoolExecutor(max_workers=1)
thumbs, thumb_tried = set(), set()   # id video đã có ảnh / đã thử làm từ lúc bật tool


def thumb_file(jid):
    return os.path.join(THUMB_DIR, jid + ".jpg")


def load_thumbs():
    """Lúc bật tool: nhớ các ảnh đã có, xoá ảnh của video không còn trong danh sách."""
    os.makedirs(THUMB_DIR, exist_ok=True)
    for f in os.listdir(THUMB_DIR):
        jid, ext = os.path.splitext(f)
        if ext == ".jpg" and jid in jobs:
            thumbs.add(jid)
            continue
        try:
            os.remove(os.path.join(THUMB_DIR, f))
        except OSError:
            pass


def ensure_thumb(job):
    if not job or job["id"] in thumb_tried:
        return
    src = next((f for f in (job.get("proxy"), job["source"] if job["kind"] == "local" else job.get("file")) if f and exists_quick(f)), None)
    if src and P.find_ffmpeg():   # chưa tải xong thì lần sau hỏi lại
        thumb_tried.add(job["id"])
        thumb_pool.submit(make_thumb, job, src)


def make_thumb(job, src):
    jid = job["id"]
    try:
        img = T.grab_frame(src, min(90, (job.get("duration") or 30) / 3), "scale=192:108:force_original_aspect_ratio=increase,crop=192:108")
        if img and jid in jobs:
            with open(thumb_file(jid) + ".tmp", "wb") as f:
                f.write(img)
            os.replace(thumb_file(jid) + ".tmp", thumb_file(jid))
            thumbs.add(jid)
    except Exception as e:
        print("  lam anh bia loi:", str(e)[:200])


@app.get("/api/thumb/<jid>")
def thumb(jid):
    if jid not in thumbs:
        abort(404)
    return send_file(thumb_file(jid), max_age=86400)


# ---------------------------------------------------------------- Tự dọn ổ đĩa
CLEAN_LOG = os.path.join(P.DATA, "da-don.log")
CLEAN_FIRST = 10 * 60      # mở tool 10 phút mới dọn lần đầu -> kịp thấy thông báo, muốn giữ thì tắt đi
CLEAN_EVERY = 6 * 3600
opened = {}                # id video -> lần cuối mở / phát trong khung xem (từ lúc bật tool)
clean_lock = threading.Lock()
clean_state = {"next": 0, "last": None}


def last_used(job):
    """Lần cuối đụng tới video: file .json được ghi (tải, sửa đoạn cắt, xuất part, phát video…) hoặc vừa mở xem."""
    try:
        t = os.path.getmtime(os.path.join(JOBS_DIR, job["id"] + ".json"))
    except OSError:
        t = time.time()   # không biết chắc -> coi như đang dùng
    return max(t, opened.get(job["id"], 0))


def _busy(job):
    return (job["status"] not in FINISHED or job.get("dl_status") in ("queued", "downloading")
            or job["id"] in proxy_busy or job["id"] in title_busy
            or any(p["status"] in ("queued", "rendering") for p in job.get("parts") or []))


def source_files(job):
    """Các file video của job còn trên máy (bản tiếng Nhật, bản gốc…)."""
    out = {}
    for k in ("file", "file_ja", "file_orig"):
        f = job.get(k)
        if f and os.path.isfile(f):
            out[os.path.normcase(os.path.abspath(f))] = f
    return out


def _own_download(job, path):
    """Đúng là file tool tự tải từ YouTube (trong thư mục tải, tên có [mã video]) — không bao giờ xoá file anh tự gắn."""
    root = os.path.normcase(os.path.abspath(P.download_folder())) + os.sep
    return bool(job.get("video_id")) and path.startswith(root) and f"[{job['video_id']}]".lower() in path.lower()


def clean_plan():
    """(video gốc cần xoá [(job, [file])], bản xem nhẹ cần xoá [(job, file)]) — chỉ tính, chưa xoá. Gọi khi giữ lock."""
    limit = time.time() - max(1, float(P.SETTINGS.get("clean_days") or 7)) * 86400
    cand, src, px = {}, [], []
    for j in jobs.values():
        if _busy(j) or last_used(j) > limit:
            continue
        done = [p.get("finished") or p.get("created") or time.time() for p in j.get("parts") or [] if p["status"] == "done"]
        files = source_files(j)
        if j["kind"] == "youtube" and done and max(done) < limit and files and all(_own_download(j, f) for f in files):
            cand[j["id"]] = files
        if j.get("proxy") and os.path.isfile(j["proxy"]):
            px.append((j, j["proxy"]))
    # 1 file dùng chung cho 2 video trong danh sách mà video kia chưa tới hạn -> giữ
    keep = {f for j in jobs.values() if j["id"] not in cand for f in source_files(j)}
    for jid, files in cand.items():
        if not keep & set(files):
            src.append((jobs[jid], list(files.values())))
    return src, px


def _save_keep_time(job):
    """Lưu mà không tính là 'vừa đụng tới' (nếu không thì dọn bản xem nhẹ xong, video gốc lại được tính thêm 7 ngày)."""
    f = os.path.join(JOBS_DIR, job["id"] + ".json")
    try:
        t = os.path.getmtime(f)
    except OSError:
        t = None
    save(job)
    if t:
        os.utime(f, (t, t))


def clean_old():
    """Xoá video gốc đã xuất part + bản xem nhẹ quá hạn. Ghi tên từng file đã xoá vào data/da-don.log."""
    if not (P.SETTINGS.get("clean_source") or P.SETTINGS.get("clean_proxy")):
        return
    n_src = n_px = size = 0
    log, changed = [], []

    def rm(path, what):
        nonlocal size
        s = os.path.getsize(path)
        os.remove(path)
        size += s
        log.append(f"{time.strftime('%Y-%m-%d %H:%M')}\t{what}\t{s / 1e6:.0f} MB\t{path}")

    with clean_lock, lock:
        src, px = clean_plan()
        if P.SETTINGS.get("clean_source"):
            for job, files in src:
                try:
                    for f in files:
                        if os.path.isfile(f):   # 2 video chung 1 file: video trước đã xoá rồi
                            rm(f, "video goc")
                except OSError as e:   # đang mở ở chương trình khác -> để lần sau
                    print("  [don] chua xoa duoc:", str(e)[:150])
                if not source_files(job):
                    n_src += 1
                    # "stopped" chứ không để trống: mở lại tool không tự tải lại video vừa dọn
                    job.update(file=None, file_ja=None, file_orig=None, dl_status="stopped", dl_progress=0,
                               dl_message="Đã tự dọn video gốc", cleaned=time.time())
                    changed.append(job)
        if P.SETTINGS.get("clean_proxy"):
            for job, f in px:
                try:
                    rm(f, "ban xem nhe")
                except OSError:
                    continue
                n_px += 1
                job.update(proxy=None, proxy_src=None)
                if job not in changed:
                    changed.append(job)
    for job in changed:
        _save_keep_time(job)
    if log:
        with open(CLEAN_LOG, "a", encoding="utf-8") as f:
            f.write("\n".join(log) + "\n")
        print(f"  [don] da xoa {n_src} video goc, {n_px} ban xem nhe, giai phong {size / 1e9:.1f} GB")
    clean_state["last"] = {"t": time.time(), "src": n_src, "proxy": n_px, "size": size}


def clean_loop():
    wait = CLEAN_FIRST
    while True:
        clean_state["next"] = time.time() + wait
        time.sleep(wait)
        try:
            clean_old()
        except Exception:
            traceback.print_exc()
        wait = CLEAN_EVERY


@app.route("/api/clean", methods=["GET", "POST"])
def clean_api():
    """Cài đặt tự dọn + lần dọn tới sẽ xoá những gì."""
    if request.method == "POST":
        b = request.get_json(force=True, silent=True) or {}
        kw = {k: bool(b[k]) for k in ("clean_source", "clean_proxy") if k in b}
        try:
            if "clean_days" in b:
                kw["clean_days"] = min(365, max(1, int(b["clean_days"])))
        except (TypeError, ValueError):
            return jsonify(error="Số ngày không hợp lệ."), 400
        P.save_settings(**kw)
    with lock:
        src, px = clean_plan()
        s_files = {os.path.normcase(f): os.path.getsize(f) for _, fs in src for f in fs}
        titles = [j.get("title") or "" for j, _ in src]
        p_size = sum(os.path.getsize(f) for _, f in px)
    return jsonify({k: P.SETTINGS.get(k) for k in ("clean_source", "clean_proxy", "clean_days")}
                   | {"src_n": len(src), "src_size": sum(s_files.values()), "titles": titles,
                      "proxy_n": len(px), "proxy_size": p_size, **clean_state})


@app.post("/api/jobs/<jid>/stop")
def stop_job(jid):
    job = jobs.get(jid) or abort(404)
    cancel_of(job).set()
    if job["status"] == "queued":
        update(job, status="stopped", message="Đã dừng")
    if job.get("dl_status") == "queued":
        update(job, dl_status="stopped", dl_message="Đã dừng tải video")
        save(job)
    return jsonify(ok=True)


@app.post("/api/jobs/<jid>/retry")
def retry_job(jid):
    """Làm tiếp video đã dừng / bị lỗi (giữ phần đã dịch)."""
    job = jobs.get(jid) or abort(404)
    cancels[jid] = threading.Event()
    if job["status"] in ("stopped", "error") or (job.get("dub") and job["status"] == "done" and not video_path(job)):
        update(job, status="queued", progress=0, message="Đang chờ tới lượt…")
        save(job)
        executor.submit(run_dub if job.get("dub") else run_job, job)
    if job["kind"] == "youtube" and job.get("dl_status") in (None, "stopped", "error"):
        job["dl_status"] = None
        start_download(job)
    return jsonify(ok=True)


def request_subs(job):
    """Video trước đó bỏ qua phụ đề -> giờ cần: lấy / dịch phụ đề như bình thường."""
    cancels[job["id"]] = threading.Event()
    update(job, no_subs=False, status="queued", progress=0, message="Đang chờ tới lượt tạo phụ đề…")
    save(job)
    executor.submit(run_job, job)


@app.post("/api/jobs/<jid>/subs")
def job_subs(jid):
    """{on: true}  = 💬 Tạo phụ đề cho video đã chọn không tạo (hoặc tạo lỗi); đã có phụ đề thì làm lại từ đầu.
       {on: false} = bỏ qua phụ đề (video đã có phụ đề sẵn / lấy phụ đề bị lỗi) -> coi như xong, cắt part luôn."""
    job = jobs.get(jid) or abort(404)
    on = bool((request.get_json(force=True, silent=True) or {}).get("on"))
    if job["status"] not in FINISHED:
        return jsonify(error="Video đang được xử lý — chờ xong (hoặc bấm ⏹ Dừng) rồi đổi."), 400
    if on:
        if job.get("dub"):
            return jsonify(error="Video tự lồng tiếng đã có phụ đề."), 400
        if job.get("lines") and not job.get("no_subs"):   # ↻ làm lại: giữ nguyên các part và kiểu chữ đã chọn
            cancels[jid] = threading.Event()
            update(job, redo_subs=True, status="queued", progress=0, message="Đang chờ tới lượt làm lại phụ đề…")
            save(job)
            executor.submit(run_job, job)
        else:
            request_subs(job)
    else:
        with lock:
            job["no_subs"] = True
            if job.get("sub_style"):
                job["sub_style"]["on"] = 0   # video đã có phụ đề sẵn -> không nung thêm
        finish_no_subs(job)
        save(job)
        if job["kind"] == "youtube" and job.get("ja_audio"):
            start_download(job)   # chưa tải xong (vd lỗi lúc lấy phụ đề) -> tải tiếp để cắt được
    return jsonify(ok=True)


@app.post("/api/jobs/<jid>/dub")
def dub_job(jid):
    """Bấm 🎙 Tự lồng tiếng Nhật (hoặc lồng lại bằng giọng khác)."""
    job = jobs.get(jid) or abort(404)
    if job["kind"] != "youtube":
        return jsonify(error="Chỉ tự lồng tiếng được video YouTube."), 400
    if job["status"] not in FINISHED:
        return jsonify(error="Video đang được xử lý."), 400
    if job.get("ja_audio"):
        return jsonify(error="Video này đã có lồng tiếng Nhật của YouTube."), 400
    b = request.get_json(force=True, silent=True) or {}
    voice, bg = b.get("voice") or P.SETTINGS.get("dub_voice"), b.get("bg") or P.SETTINGS.get("dub_bg")
    P.save_settings(dub_voice=voice, dub_bg=bg)
    request_dub(job, voice, bg)
    return jsonify(ok=True)


@app.get("/api/hotkeys")
def get_hotkeys():
    return jsonify(P.SETTINGS.get("hotkeys") or {})


@app.post("/api/hotkeys")
def save_hotkeys():
    keys = request.get_json(force=True) or {}
    clean = {str(k)[:40]: str(v)[:60] for k, v in keys.items() if isinstance(k, str)}
    P.save_settings(hotkeys=clean)
    return jsonify(clean)


@app.get("/api/dub-settings")
def dub_settings():
    s = P.SETTINGS
    return jsonify(voice=s.get("dub_voice", "nu"), bg=s.get("dub_bg", "stems"), auto=bool(s.get("auto_dub")),
                   make_subs=s.get("make_subs", True) is not False,
                   prefer_ja_dub=s.get("prefer_ja_dub", True) is not False,
                   voices=[{"key": k, "name": v[1]} for k, v in L.VOICES.items()],
                   bgs=[{"key": k, "name": v} for k, v in L.BG_MODES.items()])


@app.post("/api/dub-settings")
def save_dub_settings():
    b = request.get_json(force=True)
    ch = {}
    if b.get("voice") in L.VOICES:
        ch["dub_voice"] = b["voice"]
    if b.get("bg") in L.BG_MODES:
        ch["dub_bg"] = b["bg"]
    if "auto" in b:
        ch["auto_dub"] = bool(b["auto"])
    if "make_subs" in b:
        ch["make_subs"] = bool(b["make_subs"])
    P.save_settings(**ch)
    return dub_settings()


@app.get("/api/media/<jid>")
def media(jid):
    """?proxy=1: bản xem nhẹ (kéo timeline mượt) nếu đã có, chưa có thì file gốc."""
    job = jobs.get(jid) or abort(404)
    if request.args.get("proxy") == "1" and proxy_ok(job):
        return send_file(job["proxy"], conditional=True)
    return send_file(video_path(job) or abort(404), conditional=True)


@app.get("/api/config")
def config():
    return jsonify(download_folder=P.download_folder())


@app.post("/api/open-folder")
def open_download_folder():
    os.makedirs(P.download_folder(), exist_ok=True)
    os.startfile(P.download_folder())
    return jsonify(ok=True)


@app.post("/api/reveal/<jid>")
def reveal_job(jid):
    job = jobs.get(jid) or abort(404)
    target = video_path(job)
    if target:
        subprocess.Popen(["explorer", "/select,", target])
    return jsonify(ok=bool(target))


@app.get("/api/fonts/<key>")
def font_file(key):
    """File font cho trình duyệt vẽ xem trước phụ đề đúng font sẽ nung."""
    f = T.FONTS.get(key)
    if not f or not f[1] or not f[1].exists():
        abort(404)
    return send_file(str(f[1]), mimetype="font/ttf", conditional=True)


@app.get("/api/sub/lines")
def sub_lines_api():
    """Câu phụ đề sẽ được chia dòng thế nào ở kiểu hiện tại (để xem trước trong khung video)."""
    a = request.args
    style = T.norm_sub({k: a.get("s_" + k) for k in T.SUB_DEFAULT})
    lines, size = T.sub_lines(a.get("text", ""), style)
    return jsonify(lines=lines, size=size, block_h=T.sub_block_h(style))


# ---------------------------------------------------------------- Cắt part TikTok

def run_part(job, part):
    cancel = part_cancels.setdefault(part["pid"], threading.Event())
    if cancel.is_set():
        with lock:
            part.update(status="stopped", message="Đã dừng")
        save(job)
        return
    with lock:
        part.update(status="rendering", progress=0, message="Đang xuất…")

    def cb(pct):
        with lock:
            part["progress"] = round(pct, 1)

    try:
        src = video_path(job)
        if not src:
            raise P.UserError("Chưa có file video trên máy (video YouTube cần tải xong trước).")
        out = T.render_part(src, part["start"], part["end"], part["n"], part["title1"], part["file"],
                            part.get("style"), cb, cancel, lines=job.get("lines") or [], sub_style=part.get("sub_style"),
                            cover=part.get("cover"), vframe=part.get("frame"), clips=part.get("clips"))
        with lock:
            part.update(status="done", progress=100, file=out, message="Đã xuất", finished=time.time())
    except P.Stopped:
        with lock:
            part.update(status="stopped", message="Đã dừng")
    except P.UserError as e:
        with lock:
            part.update(status="error", message=str(e))
    except Exception as e:
        traceback.print_exc()
        with lock:
            part.update(status="error", message="Lỗi: " + str(e)[:200])
    save(job)
    maybe_post(job)


# ---------------------------------------------------------------- Xuất part xong -> mở kênh để đăng
post_lock = threading.Lock()


def post_note(job, msg, bad=False):
    """Câu báo hiện ở giao diện (thông báo góc màn hình) sau khi mở kênh để đăng."""
    with lock:
        job["post_msg"], job["post_bad"], job["post_t"] = msg, bad, time.time()
    save(job)
    print(("  [dang] LOI: " if bad else "  [dang] ") + msg)


def post_now(job, parts=None):
    """Mở kênh của các part vừa xuất để đăng (thư mục kênh = 2 cấp trên file part)."""
    with lock:
        done = parts or [p for p in job.get("parts") or [] if p["status"] == "done" and os.path.isfile(p.get("file") or "")]
    if not done:
        return post_note(job, "Chưa có part nào xuất xong để đăng", True)
    last = max(done, key=lambda p: p.get("finished") or 0)
    day = date.fromtimestamp(last.get("created") or time.time())   # ngày của thư mục vừa xuất
    try:
        post_note(job, dang.open_channel(os.path.normpath(common_of(last["file"])), day))
    except Exception as e:
        post_note(job, "Không mở đăng được: " + str(e)[:300], True)


def maybe_post(job):
    """Xuất xong CẢ LƯỢT (không còn part nào chờ / đang xuất) -> tự mở đăng kênh đó (1 lần cho mỗi lượt)."""
    if P.SETTINGS.get("auto_post", True) is False:
        return
    with lock:
        parts = job.get("parts") or []
        if any(p["status"] in ("queued", "rendering") for p in parts):
            return
        sent = job.get("post_sent_at") or 0
        new = [p for p in parts if p["status"] == "done" and (p.get("finished") or 0) > sent]
        if not new:
            return
        job["post_sent_at"] = max(p["finished"] for p in new)
    threading.Thread(target=lambda: _post_once(job, new), daemon=True).start()


def _post_once(job, parts):
    with post_lock:   # nhiều video xuất xong cùng lúc -> lần lượt, không gửi chồng
        post_now(job, parts)


@app.post("/api/jobs/<jid>/post")
def post_job(jid):
    """Nút 📤 Mở đăng kênh này (bấm tay)."""
    job = jobs.get(jid) or abort(404)
    threading.Thread(target=lambda: _post_once(job, None), daemon=True).start()
    return jsonify(ok=True)


@app.post("/api/post-settings")
def post_settings():
    b = request.get_json(force=True, silent=True) or {}
    if "auto" in b:
        P.save_settings(auto_post=bool(b["auto"]))
    return jsonify(auto=P.SETTINGS.get("auto_post", True) is not False)


@app.route("/api/post-hotkey", methods=["GET", "POST"])
def post_hotkey():
    """Phím tắt "Xong kênh" (toàn máy): xem / đổi ngay từ bảng cắt part."""
    if request.method == "GET":
        return jsonify(dang.hotkey_get())
    b = request.get_json(force=True, silent=True) or {}
    try:
        return jsonify(dang.hotkey_set(b.get("phim"), b.get("bam_2_lan", True)))
    except RuntimeError as e:
        return jsonify(error=str(e)), 400


def submit_part(job, part):
    part_cancels[part["pid"]] = threading.Event()
    # renderer() lần đầu phải thử bộ mã hoá GPU (~1 giây) -> làm ở luồng riêng để giao diện không bị chờ
    threading.Thread(target=lambda: renderer().submit(run_part, job, part), daemon=True).start()


def parts_base():
    return os.path.normpath(os.path.expanduser(P.SETTINGS["parts_folder"]))


def today_folder():
    """Thư mục chung / thư mục của hôm nay (vd ...\\TikTok-part\\11-11)."""
    return os.path.join(parts_base(), time.strftime(P.SETTINGS.get("parts_date_folder") or "%d-%m"))


WIN_BAD = str.maketrans({'<': '＜', '>': '＞', ':': '：', '"': '”', '/': '／', '\\': '＼', '|': '｜', '?': '？', '*': '＊'})


def part_out_path(job, n, title1=""):
    """Tên file = title1 đang chọn (tiêu đề tiếng Nhật đã gợi ý / tự gõ) + số part, vd '【実験】アリジゴクを…た結果 1.mp4'.
    Không có title1 thì dùng tiêu đề gốc của video như tool cũ."""
    title = re.sub(r"\s*\n\s*", "", (title1 or "").replace("\\n", "\n")).strip() or job.get("title") or ""
    if not title or (not title1 and (job["kind"] == "local" or re.match(r"https?://", title))):
        title = os.path.splitext(os.path.basename(video_path(job)))[0]
    title = re.sub(r"\s*\[[\w-]{6,}\]$", "", title)          # bỏ mã video YouTube " [uwCYaTYQR68]"
    title = re.sub(r"[\x00-\x1f]", "", title.translate(WIN_BAD)).strip().rstrip(".")[:100] or "video"
    return os.path.join(today_folder(), f"{title} {n}.mp4")


def get_style(body):
    return T.norm_style(body.get("style") or {})


def get_sub_style(body):
    return T.norm_sub(body.get("sub_style") or {})


def global_sub(sub_style):
    """Kiểu phụ đề lưu chung cho video sau: giữ font / màu / cỡ… nhưng KHÔNG mang theo Bật/Tắt —
    video mới luôn bắt đầu ở TẮT, video nào cần nung phụ đề Nhật thì bật riêng video đó."""
    return {**sub_style, "on": T.SUB_DEFAULT["on"]}


def part_clips(raw, s, e, length, removed):
    """Các đoạn ghép của 1 part [[đầu, cuối]…]; None = 1 đoạn liền s–e; [] = nằm trọn trong đoạn đã cắt bỏ."""
    clips = T.norm_clips(raw, s, e) if raw else None
    if clips and length:
        clips = [[a, min(b, length)] for a, b in clips if a < length - 0.2] or None
    if removed:   # đoạn đã CẮT BỎ khỏi video gốc -> bỏ khỏi part (phụ đề đoạn đó mất theo)
        clips = T.cut_removed(clips or [[s, e]], removed)
        if not clips:
            return []
    if clips and len(clips) == 1 and abs(clips[0][0] - s) < 0.05 and abs(clips[0][1] - e) < 0.05:
        return None   # 1 đoạn liền = part thường
    return clips


@app.post("/api/jobs/<jid>/parts")
def create_parts(jid):
    """Xuất các part: {title1, style, cuts: [{n, start, end}]} — part trùng số thứ tự thì xuất lại."""
    job = jobs.get(jid) or abort(404)
    body = request.get_json(force=True)
    title1 = (body.get("title1") or "").strip()
    style = get_style(body)
    sub_style = get_sub_style(body)
    cover = T.norm_cover(body.get("cover"))
    vframe = T.norm_frame(body.get("frame"))
    removed = T.norm_removed(body.get("removed") if "removed" in body else job.get("removed"))
    cuts = body.get("cuts") or []
    if not video_path(job):
        return jsonify(error="Chưa có file video trên máy — chờ tải video xong (hoặc bấm 📎 gắn file) rồi xuất."), 400
    if not cuts:
        return jsonify(error="Chưa có đoạn nào để cắt."), 400
    try:
        _, _, _, length = T.probe(video_path(job))
    except P.UserError as e:
        return jsonify(error=str(e)), 400
    errors = []
    for c in cuts:
        s, e = float(c["start"]), float(c["end"])
        if e <= s:
            errors.append(f"Part {c['n']}: điểm cuối phải sau điểm đầu.")
        elif length and s >= length:
            errors.append(f"Part {c['n']}: bắt đầu sau khi video đã hết ({P._fmt(length)}).")
    if errors:
        return jsonify(error="\n".join(errors)), 400
    with lock:
        parts = job.setdefault("parts", [])
        busy = {p["n"] for p in parts if p["status"] in ("queued", "rendering")}
        done_posted = set(dang.posted_parts(parts))   # part đã đăng mà xuất lại đúng đoạn cũ -> vẫn nhớ là đã đăng
        posted = {p["n"]: p for p in parts if p["n"] in done_posted}
    new = []
    for c in cuts:
        n = int(c["n"])
        if n in busy:
            errors.append(f"Part {n} đang xuất, bỏ qua.")
            continue
        s, e = float(c["start"]), float(c["end"])
        if length:
            e = min(e, length)
        clips = part_clips(c.get("clips"), s, e, length, removed)
        if clips == []:
            errors.append(f"Part {n}: nằm trọn trong đoạn đã cắt bỏ, bỏ qua.")
            continue
        part = {"pid": uuid.uuid4().hex[:10], "n": n, "start": round(s, 2), "end": round(e, 2), "clips": clips,
                "title1": title1, "style": style, "sub_style": sub_style, "cover": cover, "frame": vframe,
                "status": "queued", "progress": 0, "message": "Chờ xuất…",
                "file": part_out_path(job, n, title1), "created": time.time(), "day": time.strftime("%d-%m")}
        old = posted.get(n)
        part["posted"] = bool(old and abs(old["start"] - part["start"]) < 0.05 and abs(old["end"] - part["end"]) < 0.05
                              and (old.get("clips") or None) == (clips or None))
        with lock:
            parts[:] = [p for p in parts if p["n"] != n] + [part]
            parts.sort(key=lambda p: p["n"])
        new.append(part)
    with lock:
        job["tt_title1"] = title1
        job["tt_style"] = style
        job["sub_style"] = sub_style
        job["cover"] = cover
        job["frame"] = vframe
        job["removed"] = removed
        if P.SETTINGS.get("channel"):   # xuất part cho kênh nào thì video thuộc kênh đó
            job["channel"] = P.SETTINGS["channel"]
    save(job)
    P.save_settings(tiktok_style=style, sub_style=global_sub(sub_style))   # lần sau mở video khác dùng luôn kiểu này
    for part in new:
        submit_part(job, part)
    return jsonify(ok=True, queued=len(new), errors=errors)


title_busy = set()   # id video đang được Claude gợi ý tiêu đề


def run_title_ideas(job):
    try:
        ideas = P.suggest_titles(job.get("title"), job.get("lines"))
        with lock:
            job["title_ideas"] = ideas
            job["title_ideas_err"] = ""
    except P.LimitReached:
        with lock:
            job["title_ideas_err"] = "Hết hạn mức Claude tạm thời — bấm ↻ thử lại sau ít phút."
    except Exception as e:
        traceback.print_exc()
        with lock:
            job["title_ideas_err"] = str(e)[:200]
    finally:
        title_busy.discard(job["id"])
    save(job)


@app.post("/api/jobs/<jid>/title-ideas")
def title_ideas(jid):
    """3 gợi ý tiêu đề tiếng Nhật (kèm dịch Việt) cho title1 — Claude tạo 1 lần rồi lưu; ?force=1 để tạo lại."""
    job = jobs.get(jid) or abort(404)
    force = request.args.get("force") == "1"
    with lock:
        ideas, err, busy = job.get("title_ideas"), job.get("title_ideas_err", ""), jid in title_busy
    if (force or (not ideas and not err)) and not busy:
        if not (job.get("lines") or job.get("title")):
            return jsonify(ideas=[], busy=False, error="Chưa có tiêu đề / phụ đề để gợi ý.")
        title_busy.add(jid)
        busy = True
        if force:
            with lock:
                job["title_ideas_err"] = ""
        executor_io.submit(run_title_ideas, job)
    return jsonify(ideas=ideas or [], busy=busy, error="" if busy else err)


@app.post("/api/jobs/<jid>/tiktok-draft")
def tiktok_draft(jid):
    """Ghi nhớ title1, kiểu chữ và danh sách đoạn đang soạn -> mở lại video vẫn còn."""
    job = jobs.get(jid) or abort(404)
    body = request.get_json(force=True)
    with lock:
        job["tt_title1"] = body.get("title1", job.get("tt_title1"))
        job["tt_cuts"] = body.get("cuts", job.get("tt_cuts") or [])
        job["tt_first"] = int(body.get("first") or job.get("tt_first") or 1)
        if body.get("style"):
            job["tt_style"] = get_style(body)
        if body.get("sub_style"):
            job["sub_style"] = get_sub_style(body)
            P.save_settings(sub_style=global_sub(job["sub_style"]))
        if body.get("cover") is not None:
            job["cover"] = T.norm_cover(body["cover"])   # hộp che theo từng video (sub gốc mỗi video một chỗ)
        if body.get("frame") is not None:
            job["frame"] = T.norm_frame(body["frame"])   # khung cắt theo từng video (logo mỗi kênh một chỗ)
        if body.get("removed") is not None:
            job["removed"] = T.norm_removed(body["removed"])   # các đoạn cắt bỏ hẳn khỏi video gốc
        # mở lại video -> tiếp tục đúng lượt đang cắt (phím 1/2/3) và đúng chỗ đang xem
        if body.get("bank") is not None:
            try:
                job["tt_bank"] = max(0, int(body["bank"]))
            except (TypeError, ValueError):
                pass
        if body.get("pos") is not None:
            try:
                job["tt_pos"] = round(max(0.0, float(body["pos"])), 1)
            except (TypeError, ValueError):
                pass
        if job["tt_cuts"] and not job.get("channel") and P.SETTINGS.get("channel"):
            job["channel"] = P.SETTINGS["channel"]   # đang chọn đoạn cắt cho kênh đang làm
    save(job)
    return jsonify(ok=True)


@app.post("/api/jobs/<jid>/parts/<pid>/stop")
def stop_part(jid, pid):
    job = jobs.get(jid) or abort(404)
    part_cancels.setdefault(pid, threading.Event()).set()
    with lock:
        for p in job.get("parts") or []:
            if p["pid"] == pid and p["status"] == "queued":
                p.update(status="stopped", message="Đã dừng")
    save(job)
    return jsonify(ok=True)


@app.delete("/api/jobs/<jid>/parts/<pid>")
def delete_part(jid, pid):
    """Bỏ part khỏi danh sách (không xoá file đã xuất)."""
    job = jobs.get(jid) or abort(404)
    with lock:
        job["parts"] = [p for p in job.get("parts") or [] if p["pid"] != pid or p["status"] in ("queued", "rendering")]
    save(job)
    return jsonify(ok=True)


@app.post("/api/jobs/<jid>/parts/<pid>/reveal")
def reveal_part(jid, pid):
    job = jobs.get(jid) or abort(404)
    p = next((p for p in job.get("parts") or [] if p["pid"] == pid), None)
    target = p and p.get("file")
    if target and os.path.isfile(target):
        subprocess.Popen(["explorer", "/select,", target])
    elif target:
        os.makedirs(os.path.dirname(target), exist_ok=True)
        os.startfile(os.path.dirname(target))
    return jsonify(ok=bool(target))


@app.get("/api/parts-media/<jid>/<pid>")
def part_media(jid, pid):
    job = jobs.get(jid) or abort(404)
    p = next((p for p in job.get("parts") or [] if p["pid"] == pid), None) or abort(404)
    return send_file(p["file"] if os.path.isfile(p.get("file") or "") else abort(404), conditional=True)


_frames = {}   # (file, giây) -> ảnh khung hình cho xem trước


@app.get("/api/tiktok/preview")
def tiktok_preview():
    """Ảnh xem trước bố cục title1 + パートN với khung hình thật của video (không cần xuất)."""
    import io
    a = request.args
    style = T.norm_style({k: a.get(k) for k in T.DEFAULT_STYLE})
    sub_style = T.norm_sub({k: a.get("s_" + k) for k in T.SUB_DEFAULT})
    w, h, frame = 1920, 1080, None
    job = jobs.get(a.get("job", ""))
    src = job and video_path(job)
    t_sub = float(a.get("t") or 0)
    sub_text = T.sub_text_at(job.get("lines") if job else [], t_sub) if sub_style["on"] else ""
    try:
        cover = T.norm_cover(json.loads(a.get("cover") or "{}"))
    except ValueError:
        cover = T.norm_cover({})
    cover_on = bool(cover["on"]) and T.cover_active(cover, job.get("lines") if job else [], t_sub)
    if src:
        try:
            w, h, _, _ = T.probe(src)
            key = (src, round(float(a.get("t") or 0)))
            if key not in _frames:
                if len(_frames) > 30:
                    _frames.clear()
                _frames[key] = T.grab_frame(src, key[1])
            frame = _frames[key]
        except Exception:
            pass
    try:
        try:
            vframe = T.norm_frame(json.loads(a.get("frame") or "{}"))
        except ValueError:
            vframe = None
        data = T.preview_jpg(a.get("title1", ""), int(a.get("n", 1) or 1), style, frame, w, h, sub_style, sub_text,
                             cover, cover_on, vframe)
    except P.UserError as e:
        return jsonify(error=str(e)), 400
    return send_file(io.BytesIO(data), mimetype="image/jpeg")


@app.get("/api/tiktok/lines")
def tiktok_lines():
    """Tiêu đề sẽ được chia dòng thế nào (để người dùng sửa nếu muốn)."""
    a = request.args
    lines, size = T.title_lines(a.get("title1", ""), {k: a.get(k) for k in T.DEFAULT_STYLE})
    return jsonify(lines=lines, size=size)


@app.get("/api/tiktok/info")
def tiktok_info():
    try:
        enc = T.encoder()[0]
    except P.UserError as e:
        enc, err = None, str(e)
    else:
        err = None
    return jsonify(encoder=enc, error=err, parallel=T.parallel_parts(), colors=P.SETTINGS["title_colors"],
                   gpu_note=T.gpu_note() if enc else "", enc_times=T.encoder_times() if enc else {},
                   style=T.norm_style(P.SETTINGS.get("tiktok_style")), default_style=T.DEFAULT_STYLE,
                   limits=T.STYLE_LIMITS,
                   fonts=[{"key": k, "name": v[0], "file": bool(v[1])} for k, v in T.FONTS.items()],
                   sub_style=T.norm_sub(global_sub(P.SETTINGS.get("sub_style") or {})), sub_default=T.SUB_DEFAULT, sub_limits=T.SUB_LIMITS,
                   cover_default=T.COVER_DEFAULT, auto_post=P.SETTINGS.get("auto_post", True) is not False,
                   **folder_info())


@app.post("/api/tiktok/colors")
def tiktok_colors():
    colors = [c.upper() for c in request.get_json(force=True).get("colors", []) if re.fullmatch(r"#[0-9a-fA-F]{6}", c)]
    P.save_settings(title_colors=colors[:24])
    return jsonify(colors=P.SETTINGS["title_colors"])


@app.post("/api/tiktok/pick-folder")
def tiktok_pick_folder():
    os.makedirs(parts_base(), exist_ok=True)
    path = pick_folder("Chọn thư mục chung để lưu các part TikTok", parts_base())
    if path:   # chọn tay thư mục chung -> tên kênh = tên thư mục đó
        P.save_settings(parts_folder=path, channel=os.path.basename(path))
    return jsonify(**folder_info())


@app.post("/api/tiktok/open-folder")
def tiktok_open_folder():
    """Mở thư mục của hôm nay (có rồi) hoặc thư mục chung."""
    folder = today_folder() if os.path.isdir(today_folder()) else parts_base()
    os.makedirs(folder, exist_ok=True)
    os.startfile(folder)
    return jsonify(ok=True)


# ---------------------------------------------------------------- Tìm theo tên kênh
# Mỗi kênh có 1 thư mục chung trùng tên kênh (vd D:\TikTok\KenhA), trong đó là các thư mục ngày (16-11…).
# Các thư mục kênh nằm cạnh nhau trong "thư mục chứa các kênh" (mặc định = thư mục cha của thư mục chung đang dùng).

def norm_name(s):
    """So tên kênh không phân biệt hoa/thường, dấu tiếng Việt, khoảng trắng: 'Kênh Mèo' == 'kenhmeo'."""
    s = unicodedata.normalize("NFD", unicodedata.normalize("NFKC", str(s or "")).casefold())
    out = []
    for c in s:   # bỏ dấu của chữ Latin (tiếng Việt) nhưng giữ dấu ゛ ゜ của chữ Nhật
        if unicodedata.category(c) == "Mn" and out and out[-1] < "\u0250":
            continue
        out.append(c)
    s = unicodedata.normalize("NFC", "".join(out)).replace("đ", "d")
    return re.sub(r"[\s_\-.・·,，、]+", "", s)


def channel_name():
    return P.SETTINGS.get("channel") or ""


def channels_root():
    r = (P.SETTINGS.get("channels_root") or "").strip()
    return os.path.normpath(os.path.expanduser(r)) if r else os.path.dirname(parts_base())


def folder_info():
    return dict(parts_folder=parts_base(), today=today_folder(), channel=channel_name(),
                channels_root=channels_root(), folder_exists=os.path.isdir(parts_base()))


def safe_folder_name(name):
    return re.sub(r"[\x00-\x1f]", "", (name or "").translate(WIN_BAD)).strip().rstrip(".")[:80]


def common_of(part_file):
    """...\\KenhA\\16-11\\tieu-de 1.mp4 -> ...\\KenhA (thư mục chung của part)."""
    return os.path.dirname(os.path.dirname(part_file))


def known_folders():
    """Các thư mục chung có thể là của 1 kênh: thư mục con của thư mục chứa các kênh + các thư mục đã từng xuất part."""
    out = {}
    try:
        for e in os.scandir(channels_root()):
            if e.is_dir() and not e.name.startswith((".", "$")):
                out[os.path.normcase(e.path)] = e.path
    except OSError:
        pass
    with lock:
        used = [common_of(p["file"]) for j in jobs.values() for p in j.get("parts") or [] if p.get("file")]
    for p in [parts_base()] + used:
        if p and os.path.isdir(p):
            out.setdefault(os.path.normcase(p), p)
    return list(out.values())


def find_channel_folder(name, folders=None):
    n = norm_name(name)
    return next((f for f in (folders or known_folders()) if n and norm_name(os.path.basename(f)) == n), None)


@app.get("/api/channels")
def channel_list():
    """Tên các kênh đã biết (tên thư mục chung + tên kênh đã gắn cho video) để gợi ý khi gõ."""
    names = {}
    for f in known_folders():
        names.setdefault(norm_name(os.path.basename(f)), os.path.basename(f))
    with lock:
        tags = [j.get("channel") for j in jobs.values() if j.get("channel")]
    for t in tags:
        names.setdefault(norm_name(t), t)
    return jsonify(names=sorted(names.values(), key=str.casefold), current=channel_name(), root=channels_root())


@app.get("/api/channels/search")
def channel_search():
    """Tìm tên kênh: các video đã/đang edit cho kênh đó + thư mục chung trùng tên kênh (có chưa)."""
    q = (request.args.get("q") or "").strip()
    nq = norm_name(q)
    if not nq:
        return jsonify(q=q, jobs=[], exact=None, similar=[], new_path="", root=channels_root())
    folders = known_folders()
    exact = find_channel_folder(q, folders)
    similar = sorted((f for f in folders if f != exact and nq in norm_name(os.path.basename(f))),
                     key=lambda f: len(os.path.basename(f)))[:8]
    with lock:
        snap = [(j["id"], j.get("channel"), j.get("channel_src"), j.get("created") or 0,
                 [(p.get("file") or "", p.get("finished") or p.get("created") or 0) for p in j.get("parts") or []])
                for j in jobs.values()]
    found = []
    for jid, ch, src, created, parts in snap:
        why = "kênh " + ch if ch and nq in norm_name(ch) else None
        if not why:
            base = next((os.path.basename(common_of(f)) for f, _ in parts
                         if f and nq in norm_name(os.path.basename(common_of(f)))), None)
            if base:
                why = "đã xuất part vào thư mục " + base
        if not why and src and nq in norm_name(src):
            why = "kênh YouTube gốc: " + src
        if why:
            found.append({"id": jid, "why": why, "t": max([created] + [t for _, t in parts])})
    found.sort(key=lambda x: -x["t"])
    return jsonify(q=q, jobs=found, exact=exact, similar=similar, root=channels_root(),
                   new_path=os.path.join(channels_root(), safe_folder_name(q)))


@app.post("/api/channels/use")
def channel_use():
    """Làm kênh X: thư mục chung = thư mục trùng tên kênh (có sẵn), chưa có thì đặt sẵn đường dẫn <thư mục chứa
    các kênh>\\X. create=true -> tạo luôn thư mục X và thư mục ngày hôm nay bên trong."""
    b = request.get_json(force=True) or {}
    name = (b.get("name") or "").strip()
    path = (b.get("path") or "").strip().strip('"')
    if not path:
        if not safe_folder_name(name):
            return jsonify(error="Chưa có tên kênh."), 400
        path = find_channel_folder(name) or os.path.join(channels_root(), safe_folder_name(name))
    path = os.path.normpath(path)
    name = name or os.path.basename(path)
    if not P.SETTINGS.get("channels_root"):   # giữ cố định chỗ chứa các kênh, không chạy theo thư mục chung
        P.save_settings(channels_root=channels_root())
    if b.get("create"):
        try:
            os.makedirs(os.path.join(path, time.strftime(P.SETTINGS.get("parts_date_folder") or "%d-%m")), exist_ok=True)
        except OSError as e:
            return jsonify(error="Không tạo được thư mục: " + str(e)[:150]), 400
    P.save_settings(parts_folder=path, channel=name)
    return jsonify(**folder_info())


@app.post("/api/channels/pick-root")
def channel_pick_root():
    path = pick_folder("Chọn thư mục chứa các thư mục kênh", channels_root())
    if path:
        try:
            dang.set_root(path)   # thẻ Đăng TikTok dùng chung thư mục gốc này
        except RuntimeError as e:
            return jsonify(error=str(e)), 400
        P.save_settings(channels_root=path)
    return jsonify(**folder_info())


@app.post("/api/jobs/<jid>/attach")
def attach_file(jid):
    """Gắn file video đã tải bằng cách khác (khi YouTube chặn tải) để cắt part."""
    job = jobs.get(jid) or abort(404)
    paths = pick_videos("Chọn file video để gắn")
    if not paths:
        return jsonify(ok=False)
    cancel_of(job).set()   # dừng lượt tải đang chạy (nếu có)
    update(job, file=paths[0], dl_status="done", dl_progress=100, dl_message="Đã gắn file video")
    save(job)
    ensure_proxy(job)
    cancels[jid] = threading.Event()
    return jsonify(ok=True, file=job["file"])


@app.get("/api/net-settings")
def net_settings():
    s = P.SETTINGS
    return jsonify(youtube_cookies=s.get("youtube_cookies", ""), proxy=s.get("proxy", ""),
                   whisper_when_blocked=bool(s.get("whisper_when_blocked")))


@app.post("/api/net-settings")
def save_net_settings():
    b = request.get_json(force=True)
    P.save_settings(youtube_cookies=(b.get("youtube_cookies") or "").strip().strip('"'),
                    proxy=(b.get("proxy") or "").strip(), whisper_when_blocked=bool(b.get("whisper_when_blocked")))
    return net_settings()


@app.post("/api/yt-login")
def yt_login():
    """Mở hồ sơ Firefox riêng ở trang đăng nhập YouTube để anh đăng nhập tài khoản phụ."""
    P.open_yt_login()
    return jsonify(ok=True)


@app.get("/api/vpn")
def vpn_status():
    return jsonify(vpn.status())


@app.post("/api/vpn")
def vpn_rotate():
    """Anh bấm "Lấy IP Tokyo mới" -> kết nối lại ExpressVPN ngay (tool không tự đổi VPN khi tải)."""
    if not vpn.available():
        return jsonify(error="Máy này chưa cài ExpressVPN."), 400
    if dang.session.active or dang.session.busy:
        return jsonify(error=f"Đang mở kênh “{dang.session.kenh or ''}” để đăng — đổi IP lúc này sẽ ngắt mạng giữa chừng. "
                             "Bấm Xong kênh trước.", **vpn.status()), 400
    if not vpn.rotate(P.youtube_ok):
        return jsonify(error="Đã thử đổi máy chủ nhưng YouTube vẫn chặn / không kết nối được.", **vpn.status()), 400
    return jsonify(vpn.status())


@app.post("/api/net-test")
def net_test():
    """Thử lấy thông tin 1 video YouTube bằng cài đặt mạng hiện tại."""
    url = (request.get_json(force=True).get("url") or "").strip() or P.TEST_VIDEO
    if not P.youtube_id(url):
        return jsonify(ok=False, message="Link YouTube không hợp lệ")
    t = time.time()
    try:
        title = P.youtube_try(url)
    except Exception as e:
        if P._is_net(e):
            return jsonify(ok=False, message=P.NET_HINT)
        if P._is_block(e):
            return jsonify(ok=False, message="Vẫn bị chặn: " + P.block_hint())
        return jsonify(ok=False, message="Lỗi: " + re.sub(r"\x1b\[[0-9;]*m", "", str(e))[:150])
    return jsonify(ok=True, message=f"OK — YouTube cho lấy video “{title[:60]}” ({time.time() - t:.1f}s)")


@app.post("/api/pick")
def pick():
    return jsonify(paths=pick_videos("Chọn video cần dịch"))


def startup_checks():
    """Máy mới: báo ngay nếu thiếu thứ gì, thay vì để lúc dịch mới lỗi."""
    if not P.find_ffmpeg():
        print("\n  [!] Chua co ffmpeg -> KHONG ghep duoc ban long tieng Nhat, khong cat part duoc.\n"
              "      Cai bang cach mo PowerShell va chay:  winget install Gyan.FFmpeg\n"
              "      roi tat va mo lai start.bat.")
    try:
        claude = P.find_claude()
        env = {k: v for k, v in os.environ.items() if not k.startswith(("CLAUDE", "ANTHROPIC_"))}
        r = subprocess.run([claude, "auth", "status"], capture_output=True, text=True, encoding="utf-8",
                           timeout=30, env=env, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        if '"loggedIn": true' not in (r.stdout or ""):
            print("\n  [!] Claude Code chua dang nhap tren may nay -> chua dich duoc.\n"
                  "      Bam dup file dang-nhap-claude.bat (chi can lam 1 lan).")
    except P.UserError:
        print("\n  [!] May nay chua co Claude Code -> chua dich duoc.\n"
              "      Bam dup file dang-nhap-claude.bat de xem huong dan cai.")
    except Exception:
        pass


def downloading():
    """Đang có việc cần mạng YouTube (tải video, lấy phụ đề, lồng tiếng) -> phần đăng chờ xong mới tắt VPN."""
    with lock:
        return any(j.get("dl_status") in ("queued", "downloading") or j["status"] in ("fetching", "dubbing")
                   for j in jobs.values())


def old_post_tool():
    """Thư mục "Tool tự đăng V2" cũ (để chép cài đặt + sổ đã đăng sang trong lần chạy đầu)."""
    d = (P.SETTINGS.get("post_tool_dir") or "").strip()
    return os.path.normpath(os.path.expanduser(d)) if d else os.path.join(os.path.dirname(P.ROOT), "Tool tự đăng V2")


EXIT_CLOSE = 3   # mã thoát báo cho start.bat: đóng luôn cửa sổ đen, không cần chờ bấm phím


def replace_old(port):
    """Tool đang chạy sẵn ở cổng này. True = đó là bản cũ và đã tắt được -> chạy bản mới thay vào."""
    import urllib.error
    import urllib.request
    base = f"http://127.0.0.1:{port}/api/"

    def call(path, post=False):
        req = urllib.request.Request(base + path, data=b"" if post else None, headers={"X-Start-Bat": "1"})
        try:
            with urllib.request.urlopen(req, timeout=10) as r:
                return r.status, json.loads(r.read() or b"{}")
        except urllib.error.HTTPError as e:
            try:
                return e.code, json.loads(e.read() or b"{}")
            except ValueError:
                return e.code, {}
        except (OSError, ValueError):
            return 0, {}

    if not call("version")[1].get("stale"):
        print("\n  Tool da dang chay roi -> mo lai trang trong trinh duyet.\n")
        return False
    code, r = call("quit", post=True)
    if code == 200:
        print("\n  Dang tat ban cu de chay ban moi...")
        for _ in range(40):
            time.sleep(0.25)
            if not port_open(port):
                return True
    print("\n  [!] Tool vua duoc cap nhat nhung BAN CU van dang chay"
          + (f":\n      {r['busy']}.\n      Cho xong viec roi bam lai start.bat, tool se tu thay ban moi." if r.get("busy") else
             ".\n      Dong het cac cua so den cua tool roi mo lai start.bat.") + "\n")
    return None


def port_open(port):
    import socket
    with socket.socket() as s:
        return s.connect_ex(("127.0.0.1", port)) == 0


def main():
    import logging
    logging.getLogger("werkzeug").setLevel(logging.ERROR)   # không in từng yêu cầu ra cửa sổ
    port = int(sys.argv[sys.argv.index("--port") + 1]) if "--port" in sys.argv else PORT   # --port 8777: chạy bản thứ hai để thử
    if port_open(port):   # bấm start.bat lần 2: tool vừa cập nhật -> thay bản cũ; không thì chỉ mở lại trang
        done = replace_old(port)
        if not done:
            if "--no-browser" not in sys.argv:
                webbrowser.open(f"http://localhost:{port}")
            sys.exit(EXIT_CLOSE if done is False else 0)   # None = còn điều cần đọc -> giữ cửa sổ
    startup_checks()
    load_history()
    dang.start(old_post_tool(), downloading, lambda path: P.save_settings(channels_root=path))
    clean_proxies()
    load_thumbs()
    threading.Thread(target=clean_loop, daemon=True).start()   # tự dọn video gốc / bản xem nhẹ quá hạn
    # đo sẵn GPU / CPU cái nào xuất part nhanh hơn (vài giây, chạy ngầm) -> lúc bấm Xuất không phải chờ
    threading.Thread(target=lambda: (T.encoder() if P.find_ffmpeg() else None), daemon=True).start()
    print(f"\n  Tool cat video + dang TikTok dang chay tai: http://localhost:{port}\n  (Dong cua so nay de tat tool)\n")
    if "--no-browser" not in sys.argv:
        threading.Timer(1.0, lambda: webbrowser.open(f"http://localhost:{port}")).start()
    app.run(host="127.0.0.1", port=port, threaded=True)


if __name__ == "__main__":
    main()
