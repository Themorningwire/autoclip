#!/usr/bin/env python3
"""make_shorts.py - glue: moments.json (from clip_moments.py) -> finished pro Shorts.

  python3 make_shorts.py stream.mp4 path/to/moments.json [--only 1,3] [--bgm bgm.mp3]

For each moment: transcribe that window (faster-whisper, word timestamps) -> find the loudest
second -> Gemini edit plan (rule-based fallback) -> render_edl.py -> <out>/short_NN.mp4
"""
import argparse, json, os, re, subprocess, sys
import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)


def loudest_second(video, start, dur):
    raw = subprocess.run(["ffmpeg", "-v", "error", "-ss", f"{start:.2f}", "-t", f"{dur:.2f}", "-i", video,
                          "-vn", "-ac", "1", "-ar", "16000", "-f", "s16le", "-"],
                         capture_output=True).stdout
    x = np.frombuffer(raw, dtype=np.int16).astype(np.float32)
    n = 8000  # 0.5s
    if len(x) < n * 4:
        return dur * 0.6
    rms = np.sqrt(np.mean(x[: len(x) // n * n].reshape(-1, n) ** 2, axis=1))
    i = int(np.argmax(rms[2:-2])) + 2          # ignore the very first/last second
    return i * 0.5


def transcribe(video, start, dur, model):
    segs, _ = model.transcribe(extract_wav(video, start, dur), word_timestamps=True,
                               vad_filter=True, language=None,
                               condition_on_previous_text=False, beam_size=5)
    words = []
    for s in segs:
        for w in (s.words or []):
            words.append({"word": w.word.strip(), "start": float(w.start), "end": float(w.end)})
    return words


def extract_wav(video, start, dur):
    out = os.path.join(HERE, "_tmp_clip.wav")
    subprocess.run(["ffmpeg", "-y", "-v", "error", "-ss", f"{start:.2f}", "-t", f"{dur:.2f}", "-i", video,
                    "-vn", "-ac", "1", "-ar", "16000", out], check=True)
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("video")
    ap.add_argument("moments")
    ap.add_argument("--only", default="")
    ap.add_argument("--bgm", default="")
    ap.add_argument("--bgm-dir", default="", help="folder of royalty-free tracks named hype_*.mp3, wholesome_*.mp3 ...")
    ap.add_argument("--out", default="")
    ap.add_argument("--enc", default=os.environ.get("AUTOCLIP_ENC", "h264_videotoolbox"))
    ap.add_argument("--model", default="base")
    ap.add_argument("--upscale", default="", help="path to realesrgan-ncnn-vulkan (optional, sharpens zoomed IRL/podcast crops)")
    ap.add_argument("--up-max", default="10")
    ap.add_argument("--type", default="stream", choices=["stream", "irl", "podcast"],
                    help="stream = GTA split layouts; irl = follow one person; podcast = cut to whoever talks")
    ap.add_argument("--safe", default="none", help="none or irl_vod (crops out Speed VOD timestamp/chat/watermark)")
    a = ap.parse_args()

    from faster_whisper import WhisperModel
    from edit_plan import PROMPT, transcript_text, call_gemini, heuristic, sanitize

    moments = json.load(open(a.moments))
    outdir = a.out or os.path.join(os.path.dirname(os.path.abspath(a.moments)), "pro_shorts")
    os.makedirs(outdir, exist_ok=True)
    only = {int(x) for x in a.only.split(",") if x.strip()}
    model = WhisperModel(a.model, device="cpu", compute_type="int8")
    key = os.environ.get("GEMINI_API_KEY") or os.environ.get("AUTOCLIP_API_KEY")

    for i, m in enumerate(moments, 1):
        if only and i not in only:
            continue
        start, dur = float(m["start"]), float(m["end"]) - float(m["start"])
        tag = f"short_{i:02d}"
        print(f"\n=== {tag}: {m.get('title','')} ({dur:.0f}s) ===")
        words = transcribe(a.video, start, dur, model)
        peak = loudest_second(a.video, start, dur)
        hook = " ".join(re.sub(r"[^\w$' ]", "", m.get("title", "")).upper().split()[:6])
        edl = None
        if key and words:
            edl = call_gemini(PROMPT.format(dur=dur, peak=peak, hook=hook, transcript=transcript_text(words)), key)
        edl = sanitize(edl or heuristic(words, dur, peak), words, dur)
        edl["peak"] = peak
        if a.type != "stream":
            import reframe
            cam = reframe.plan(a.video, start, dur, "auto" if a.type == "podcast" else "irl", reframe.SAFE[a.safe])
            edl["segments"], edl["safe"], edl["profile"] = cam["segments"], cam["safe"], cam["profile"]
        wpath, epath = (os.path.join(outdir, f"{tag}_words.json"), os.path.join(outdir, f"{tag}_edl.json"))
        json.dump(words, open(wpath, "w")); json.dump(edl, open(epath, "w"), indent=1)
        cmd = [sys.executable, os.path.join(HERE, "render_edl.py"), "--src", a.video, "--start", f"{start:.3f}",
               "--edl", epath, "--words", wpath, "--hook", hook, "--enc", a.enc,
               "--out", os.path.join(outdir, tag + ".mp4")]
        if a.bgm:
            cmd += ["--bgm", a.bgm]
        if a.bgm_dir:
            cmd += ["--bgm-dir", a.bgm_dir]
        if a.upscale:
            cmd += ["--upscale", a.upscale, "--up-max", a.up_max]
        subprocess.run(cmd, check=False)
    print(f"\nDone -> {outdir}  (open the *_sheet.jpg files to review quickly)")


if __name__ == "__main__":
    main()
