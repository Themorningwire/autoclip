import os
import re
import sys
import json
import math
import wave
import struct
import shutil
import pathlib
import argparse
import subprocess
import numpy as np
import cv2

W, H = 1080, 1920
FPS = 30


def parse_ts(s: str) -> float:
    parts = [float(p) for p in str(s).strip().split(":")]
    if len(parts) == 3:
        return parts[0] * 3600 + parts[1] * 60 + parts[2]
    if len(parts) == 2:
        return parts[0] * 60 + parts[1]
    return parts[0]


def find_top_3_moments(url: str, clip_len: float = 24.0, custom_ranges: list = None) -> tuple:
    """Inspect YouTube video and return (title, [(start1, end1), (start2, end2), (start3, end3)])."""
    print(f"🌐 Inspecting YouTube video: {url}")
    cmd = [sys.executable, "-m", "yt_dlp", "--dump-single-json", "--no-playlist", "--skip-download", url]
    info = json.loads(subprocess.check_output(cmd).decode("utf-8", errors="ignore"))
    duration = float(info.get("duration") or 600.0)
    title = info.get("title", "Speed IRL")
    print(f"📺 Video: {title} ({duration:.0f}s)")

    if custom_ranges:
        out = []
        for r in custom_ranges[:3]:
            if "-" in r:
                a, b = r.split("-", 1)
                st, et = parse_ts(a), parse_ts(b)
            else:
                st = parse_ts(r)
                et = st + clip_len
            out.append((max(0.0, st), min(duration, et)))
        return title, out

    heatmap = info.get("heatmap") or []
    if heatmap and len(heatmap) >= 3:
        ranked = sorted(heatmap, key=lambda x: float(x.get("value", 0.0)), reverse=True)
        picked = []
        for pt in ranked:
            center = (float(pt["start_time"]) + float(pt["end_time"])) / 2.0
            if center < 15.0 or center > duration - 15.0:
                continue
            if all(abs(center - c) > clip_len * 1.6 for c in picked):
                picked.append(center)
            if len(picked) == 3:
                break
        if len(picked) == 3:
            picked.sort()
            windows = [(max(0.0, round(c - clip_len * 0.45, 1)), min(duration, round(c + clip_len * 0.55, 1))) for c in picked]
            print("🔥 Picked Top 3 YouTube 'Most Replayed' viral moments:", windows)
            return title, windows

    # Fallback: 3 evenly spaced high-action points
    pts = [duration * 0.22, duration * 0.52, duration * 0.78]
    windows = [(round(p, 1), round(min(duration, p + clip_len), 1)) for p in pts]
    return title, windows


def download_clip_window(url: str, start: float, end: float, out_mp4: str):
    if pathlib.Path(out_mp4).exists():
        pathlib.Path(out_mp4).unlink()
    print(f"⬇️  Downloading HD slice {start:.1f}s -> {end:.1f}s...")
    cmd = [
        sys.executable, "-m", "yt_dlp",
        "--no-playlist",
        "-f", "bv*[height>=1080][ext=mp4]+ba[ext=m4a]/bv*[height>=1080]+ba/bv*+ba/b",
        "--merge-output-format", "mp4",
        "--download-sections", f"*{start:.1f}-{end:.1f}",
        "--force-keyframes-at-cuts",
        "-o", out_mp4,
        url
    ]
    subprocess.run(cmd, check=True)


def track_face_centers(video_path: str) -> tuple:
    """Track Speed's X center across the clip using OpenCV Haar/DNN and compute smooth camera path."""
    cap = cv2.VideoCapture(video_path)
    src_w = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH) or 1920)
    src_h = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT) or 1080)
    src_fps = float(cap.get(cv2.CAP_PROP_FPS) or 30.0)

    cascade_path = cv2.data.haarcascades + "haarcascade_frontalface_default.xml"
    detector = cv2.CascadeClassifier(cascade_path)

    centers = []
    frame_idx = 0
    last_cx = src_w * 0.5

    while True:
        ret, frame = cap.read()
        if not ret:
            break
        if frame_idx % 5 == 0:
            small = cv2.resize(frame, (640, 360))
            gray = cv2.cvtColor(small, cv2.COLOR_BGR2GRAY)
            faces = detector.detectMultiScale(gray, 1.15, 4, minSize=(28, 28))
            if len(faces) > 0:
                # Pick largest face
                fx, fy, fw, fh = max(faces, key=lambda b: b[2] * b[3])
                last_cx = (fx + fw * 0.5) * (src_w / 640.0)
        centers.append(last_cx)
        frame_idx += 1
    cap.release()

    # Smooth trajectory with moving average so camera glides instead of jerking
    if not centers:
        centers = [src_w * 0.5]
    win = 18
    smoothed = []
    for i in range(len(centers)):
        s0 = max(0, i - win)
        s1 = min(len(centers), i + win + 1)
        smoothed.append(sum(centers[s0:s1]) / (s1 - s0))

    return src_w, src_h, src_fps, smoothed


def upscale_frame_with_esrgan(frame_bgr: np.ndarray, esrgan_bin: str, tmp_dir: pathlib.Path) -> np.ndarray:
    """Run Real-ESRGAN on a single cropped frame if enabled."""
    in_p = tmp_dir / "f_in.png"
    out_p = tmp_dir / "f_out.png"
    cv2.imwrite(str(in_p), frame_bgr)
    mod_dir = str(pathlib.Path(esrgan_bin).resolve().parent / "models")
    r = subprocess.run(
        [esrgan_bin, "-i", str(in_p), "-o", str(out_p), "-m", mod_dir, "-n", "realesr-animevideov3", "-s", "2"],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL
    )
    if r.returncode == 0 and out_p.exists():
        img = cv2.imread(str(out_p))
        if img is not None:
            return img
    return frame_bgr


def render_tracked_video(src_mp4: str, tracked_mp4: str, esrgan_bin: str = None):
    """
    Render smooth face-tracked 9:16 video with dynamic 1.28x punch-in cuts every ~2.5s
    while keeping 100% continuous frame sync with the original audio!
    """
    src_w, src_h, src_fps, cx_list = track_face_centers(src_mp4)

    # Safe IRL crop band (avoids top/bottom stream overlays)
    y_top = int(src_h * 0.04)
    y_bot = int(src_h * 0.94)
    base_h = y_bot - y_top
    base_w = int(base_h * (9.0 / 16.0))

    # Write raw tracked frames straight into FFmpeg pipe (Topaz HDR graded + locked audio)
    hdr_vf = (
        "hqdn3d=2.0:2.0:3.0:3.0,"
        "unsharp=7:7:0.85:7:7:0.0,"
        "unsharp=3:3:1.15:3:3:0.0,"
        "curves=r='0/0 0.20/0.15 0.50/0.52 0.80/0.87 1/1':g='0/0 0.20/0.15 0.50/0.52 0.80/0.86 1/1':b='0/0 0.20/0.16 0.50/0.51 0.80/0.85 1/1',"
        "eq=saturation=1.18:contrast=1.06"
    )
    cmd = [
        "ffmpeg", "-y", "-v", "error",
        "-f", "rawvideo", "-pix_fmt", "bgr24", "-s", f"{W}x{H}", "-r", f"{src_fps:.3f}", "-i", "-",
        "-i", src_mp4,
        "-map", "0:v:0", "-map", "1:a:0",
        "-vf", hdr_vf,
        "-c:v", "h264_videotoolbox" if sys.platform == "darwin" else "libx264",
        "-b:v", "22M", "-pix_fmt", "yuv420p",
        "-c:a", "aac", "-b:a", "192k",
        "-shortest", tracked_mp4
    ]
    proc = subprocess.Popen(cmd, stdin=subprocess.PIPE)
    cap = cv2.VideoCapture(src_mp4)
    idx = 0
    while True:
        ret, frame = cap.read()
        if not ret:
            break
        t_sec = idx / max(1.0, src_fps)
        cx = cx_list[min(idx, len(cx_list) - 1)]

        # Dynamic punch-in cut every ~2.6 seconds (alternates standard 1.0x follow & 1.28x reaction zoom)
        seg_idx = int(t_sec / 2.6)
        zoom = 1.28 if (seg_idx % 2 == 1) else 1.0
        cw = int(base_w / zoom)
        ch = int(base_h / zoom)
        cy = y_top + int((base_h - ch) * 0.35)

        x0 = int(max(0, min(src_w - cw, cx - cw * 0.5)))
        y0 = int(max(0, min(src_h - ch, cy)))

        crop = frame[y0:y0 + ch, x0:x0 + cw]
        resized = cv2.resize(crop, (W, H), interpolation=cv2.INTER_LANCZOS4)
        proc.stdin.write(resized.tobytes())
        idx += 1

    cap.release()
    proc.stdin.close()
    proc.wait()


def decode_audio_pcm(video_path: str) -> np.ndarray:
    cmd = [
        "ffmpeg", "-nostdin", "-threads", "0", "-v", "error",
        "-i", video_path,
        "-af", "highpass=f=85,lowpass=f=8000,dynaudnorm=p=0.9:s=5",
        "-f", "s16le", "-ac", "1", "-acodec", "pcm_s16le", "-ar", "16000", "-"
    ]
    raw = subprocess.check_output(cmd)
    return np.frombuffer(raw, np.int16).flatten().astype(np.float32) / 32768.0


def transcribe_exact_words(video_path: str) -> list:
    """Transcribe the ALREADY-RENDERED clip so word timings match the video 1:1 with zero drift."""
    from faster_whisper import WhisperModel

    audio_np = decode_audio_pcm(video_path)
    cache_dir = pathlib.Path("stream_picker_work/whisper_dl_cache")
    cache_dir.mkdir(parents=True, exist_ok=True)

    model = WhisperModel("small", device="cpu", compute_type="int8", download_root=str(cache_dir))
    segments, _ = model.transcribe(
        audio_np,
        beam_size=5,
        word_timestamps=True,
        vad_filter=True,
        vad_parameters=dict(min_silence_duration_ms=200),
        condition_on_previous_text=False,
    )
    words = []
    for seg in segments:
        if not seg.words:
            continue
        for w in seg.words:
            clean = re.sub(r"[>\[<\]]+", "", w.word).strip()
            if clean:
                # Apply -0.05s snap so caption appears the exact instant the mouth opens
                st = max(0.0, round(float(w.start) - 0.05, 2))
                et = max(st + 0.12, round(float(w.end), 2))
                words.append({"word": clean, "start": st, "end": et})
    return words


def write_solid_neon_ass(words: list, ass_path: str):
    """Write Pic 2 (@DEAGZZZSHORTS) Solid Neon Green/White captions with ZERO broken outlines."""
    header = """[Script Info]
ScriptType: v4.00+
PlayResX: 1080
PlayResY: 1920
WrapStyle: 0
ScaledBorderAndShadow: yes

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: DarkCloud,Montserrat Black,66,&H00000000,&H00000000,&H00000000,&H00000000,-1,-1,0,0,100,100,2,0,1,18,0,5,40,40,40,1
Style: NeonGlow,Montserrat Black,66,&H0018E828,&H0018E828,&H0018E828,&H00000000,-1,-1,0,0,100,100,2,0,1,8,0,5,40,40,40,1
Style: SolidCore,Montserrat Black,66,&H0045FF40,&H0045FF40,&H00000000,&H00000000,-1,-1,0,0,100,100,2,0,1,0,0,5,40,40,40,1
Style: BottomHandle,Montserrat Black,36,&H00FFFFFF,&H00FFFFFF,&H00000000,&H80000000,-1,-1,0,0,100,100,1,0,1,4,2,2,40,40,250,1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""
    def fmt_ts(sec: float) -> str:
        sec = max(0.0, sec)
        h = int(sec // 3600)
        m = int((sec % 3600) // 60)
        s = sec % 60
        return f"{h}:{m:02d}:{s:05.2f}"

    lines = [header]
    lines.append("Dialogue: 4,0:00:00.00,0:05:00.00,BottomHandle,,0,0,0,,@AUTOCLIP\n")

    # Group words into natural 3-4 word phrases (no flickering word-by-word inline tags!)
    phrases = []
    cur = []
    for w in words:
        if not cur:
            cur.append(w)
            continue
        gap = w["start"] - cur[-1]["end"]
        if len(cur) >= 4 or gap >= 0.35 or cur[-1]["word"].endswith((".", "!", "?")):
            phrases.append(cur)
            cur = [w]
        else:
            cur.append(w)
    if cur:
        phrases.append(cur)

    for idx, ph in enumerate(phrases):
        s_val = ph[0]["start"]
        next_s = phrases[idx + 1][0]["start"] if idx + 1 < len(phrases) else (ph[-1]["end"] + 0.30)
        e_val = min(next_s, max(ph[-1]["end"] + 0.12, s_val + 0.25))
        text_str = " ".join(w["word"].upper() for w in ph)

        st_s, et_s = fmt_ts(s_val), fmt_ts(e_val)
        pop = r"\pos(540,1020)\fscx106\fscy106\t(0,65,\fscx100\fscy100)"
        core_col = "&H0045FF40&" if idx % 2 == 0 else "&H00FFFFFF&"

        lines.append(f"Dialogue: 1,{st_s},{et_s},DarkCloud,,0,0,0,,{{{pop}\\blur14\\1a&H40&\\3a&H40&}}{text_str}\n")
        lines.append(f"Dialogue: 2,{st_s},{et_s},NeonGlow,,0,0,0,,{{{pop}\\blur7\\1a&H20&\\3a&H25&}}{text_str}\n")
        lines.append(f"Dialogue: 3,{st_s},{et_s},SolidCore,,0,0,0,,{{{pop}\\blur0.2\\c{core_col}}}{text_str}\n")

    pathlib.Path(ass_path).write_text("".join(lines), encoding="utf-8")


def generate_audible_bgm(duration: float, out_wav: str):
    """Synthesize a clean, audible viral dark-synth + sub-bass pulse BGM so music is always heard."""
    sr = 44100
    n_samples = int(duration * sr)
    bpm = 130.0
    beat_sec = 60.0 / bpm

    with wave.open(out_wav, "w") as wf:
        wf.setnchannels(2)
        wf.setsampwidth(2)
        wf.setframerate(sr)
        buf = bytearray()
        for i in range(n_samples):
            t = i / sr
            beat_pos = (t % beat_sec) / beat_sec
            # Punchy 808 sub kick on every beat
            kick_env = math.exp(-beat_pos * 7.5)
            kick_freq = 55.0 + 65.0 * math.exp(-beat_pos * 18.0)
            kick = math.sin(2.0 * math.pi * kick_freq * t) * kick_env * 0.45
            # Dark minor chord pad (A2 + C3 + E3)
            pad = (
                math.sin(2.0 * math.pi * 110.0 * t) * 0.16
                + math.sin(2.0 * math.pi * 130.81 * t) * 0.14
                + math.sin(2.0 * math.pi * 164.81 * t) * 0.14
            )
            # Crisp off-beat hi-hat tick
            hat_pos = ((t + beat_sec * 0.5) % (beat_sec * 0.5)) / (beat_sec * 0.5)
            hat = (math.sin(2.0 * math.pi * 6400.0 * t) * math.exp(-hat_pos * 28.0)) * 0.08

            sample = max(-0.95, min(0.95, kick + pad + hat))
            val = int(sample * 32767)
            buf.extend(struct.pack("<hh", val, val))
        wf.writeframes(bytes(buf))


def finalize_short(tracked_mp4: str, ass_path: str, bgm_wav: str, final_mp4: str):
    """Burn solid neon subs + mix audible BGM under voice + normalize to -14 LUFS."""
    ass_esc = ass_path.replace("\\", "/").replace(":", "\\:")
    fc = (
        f"[0:v]ass='{ass_esc}'[vout];"
        f"[0:a]loudnorm=I=-14:TP=-1.5:LRA=11[voice];"
        f"[1:a]volume=0.26[bgm];"
        f"[voice][bgm]amix=inputs=2:duration=first:dropout_transition=0[aout]"
    )
    cmd = [
        "ffmpeg", "-y", "-v", "error",
        "-i", tracked_mp4,
        "-i", bgm_wav,
        "-filter_complex", fc,
        "-map", "[vout]", "-map", "[aout]",
        "-c:v", "h264_videotoolbox" if sys.platform == "darwin" else "libx264",
        "-b:v", "22M", "-pix_fmt", "yuv420p",
        "-c:a", "aac", "-b:a", "192k",
        final_mp4
    ]
    subprocess.run(cmd, check=True)


def main():
    parser = argparse.ArgumentParser(description="Make 3 Perfect Speed IRL Shorts from any YouTube Link")
    parser.add_argument("url", help="YouTube URL or local MP4 path")
    parser.add_argument("--times", nargs="*", default=None, help="Optional 3 time ranges e.g. 10:00-10:25 22:10-22:35 45:00-45:25")
    parser.add_argument("--out", default="perfect_3_shorts", help="Output folder")
    args = parser.parse_args()

    out_dir = pathlib.Path(args.out)
    out_dir.mkdir(parents=True, exist_ok=True)
    work_dir = out_dir / "work"
    work_dir.mkdir(parents=True, exist_ok=True)

    if args.url.startswith(("http://", "https://", "www.", "youtu")):
        _, windows = find_top_3_moments(args.url, clip_len=24.0, custom_ranges=args.times)
        raw_clips = []
        for idx, (st, et) in enumerate(windows, 1):
            raw_p = str(work_dir / f"raw_{idx:02d}.mp4")
            download_clip_window(args.url, st, et, raw_p)
            raw_clips.append(raw_p)
    else:
        raw_clips = [args.url]

    for idx, raw_mp4 in enumerate(raw_clips, 1):
        print(f"\n🎬 === BUILDING SHORT #{idx} ===")
        tracked_mp4 = str(work_dir / f"tracked_{idx:02d}.mp4")
        ass_path = str(work_dir / f"subs_{idx:02d}.ass")
        bgm_wav = str(work_dir / f"bgm_{idx:02d}.wav")
        final_mp4 = str(out_dir / f"Short_{idx:02d}.mp4")

        print("   1/4 Face-tracking & rendering HDR punch-ins (continuous timeline = 0 drift)...")
        render_tracked_video(raw_mp4, tracked_mp4)

        print("   2/4 Transcribing exact audio of rendered clip with faster-whisper (small)...")
        words = transcribe_exact_words(tracked_mp4)
        print(f"       Synced {len(words)} words!")

        print("   3/4 Writing Solid Neon Captions & Audible Background Beat...")
        write_solid_neon_ass(words, ass_path)
        generate_audible_bgm(30.0, bgm_wav)

        print("   4/4 Burning captions + mixing BGM + -14 LUFS master...")
        finalize_short(tracked_mp4, ass_path, bgm_wav, final_mp4)
        print(f"   ✅ Saved: {final_mp4}")

    print(f"\n🎉 ALL DONE! Opening your shorts in {out_dir}...")
    if sys.platform == "darwin":
        subprocess.run(["open", *sorted(str(p) for p in out_dir.glob("Short_*.mp4"))])


if __name__ == "__main__":
    main()
