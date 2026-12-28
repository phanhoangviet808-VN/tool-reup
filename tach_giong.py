"""Tách giọng nói khỏi nhạc nền + tiếng động bằng Demucs (htdemucs). Chạy riêng 1 tiến trình để bấm Dừng là tắt ngay.

python tach_giong.py <video> <file_ra.f32> <ffmpeg>
  -> file_ra.f32: âm thanh KHÔNG có giọng nói, float32 stereo 44100 Hz
  In ra "PROG <phần trăm>" để tool hiện tiến độ; "DEVICE cuda/cpu" cho biết đang dùng card NVIDIA hay CPU.
"""
import os
import subprocess
import sys

import numpy as np
import torch
from demucs.apply import apply_model
from demucs.pretrained import get_model

SR = 44100
PIECE = 120   # giây mỗi khúc (để báo tiến độ), 2 khúc nối nhau chồng 2 giây rồi trộn mờ dần
OVERLAP = 2


def main(src, dst, ffmpeg):
    device = "cuda" if torch.cuda.is_available() else "cpu"
    if device == "cpu":
        torch.set_num_threads(os.cpu_count() or 4)
    print("DEVICE", device, torch.cuda.get_device_name(0) if device == "cuda" else "", flush=True)
    raw = subprocess.run([ffmpeg, "-v", "error", "-i", src, "-vn", "-f", "f32le", "-ac", "2", "-ar", str(SR), "pipe:1"],
                         capture_output=True, check=True, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)).stdout
    wav = torch.from_numpy(np.frombuffer(raw, dtype=np.float32).reshape(-1, 2).T.copy())
    n = wav.shape[1]
    model = get_model("htdemucs")
    model.eval().to(device)
    ref = wav.mean(0)
    mean, std = ref.mean(), ref.std() + 1e-8
    keep = [i for i, name in enumerate(model.sources) if name != "vocals"]
    out = np.zeros((n, 2), np.float32)
    step, ov = PIECE * SR, OVERLAP * SR
    starts = list(range(0, n, step))
    fade = np.linspace(0, 1, ov, dtype=np.float32)[:, None]
    for k, s in enumerate(starts):
        a, b = max(0, s - ov), min(n, s + step)
        x = ((wav[:, a:b] - mean) / std)[None].to(device)
        with torch.no_grad():
            y = apply_model(model, x, device=device, split=True, overlap=0.1, progress=False)[0]
        y = (y[keep].sum(0) * std + mean).cpu().numpy().T   # [len, 2]
        if a < s:   # phần chồng với khúc trước: trộn mờ dần cho khỏi nghe chỗ nối
            out[a:s] = out[a:s] * (1 - fade[: s - a]) + y[: s - a] * fade[: s - a]
            out[s:b] = y[s - a:]
        else:
            out[a:b] = y
        print("PROG", round((k + 1) / len(starts) * 100, 1), flush=True)
    tmp = dst + ".tmp"
    out.tofile(tmp)
    os.replace(tmp, dst)
    print("DONE", flush=True)


if __name__ == "__main__":
    main(*sys.argv[1:4])
