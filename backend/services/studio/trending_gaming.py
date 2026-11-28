import json
import os
import re
import subprocess
import tempfile
from pathlib import Path
from PIL import Image, ImageDraw, ImageFont

IMPACT_PATH = "/System/Library/Fonts/Supplemental/Impact.ttf"
ARIAL_BLACK_PATH = "/System/Library/Fonts/Supplemental/Arial Black.ttf"

RED = (255, 40, 40)
WHITE = (255, 255, 255)
GREEN = (65, 255, 65)
YELLOW = (255, 230, 0)
CYAN = (0, 240, 255)

_WHISPER_MODEL = None
_USED_HOOKS = []


def get_whisper_model():
    global _WHISPER_MODEL
    if _WHISPER_MODEL is None:
        from faster_whisper import WhisperModel
        from backend.services.whisper_model_manager import get_model_manager
        model_path = get_model_manager().ensure_downloaded("base")
        _WHISPER_MODEL = WhisperModel(str(model_path), device="cpu", compute_type="int8")
    return _WHISPER_MODEL


def get_font(path: str, size: int):
    p = path if Path(path).exists() else IMPACT_PATH
    return ImageFont.truetype(p, size)


def draw_outlined(draw: ImageDraw.ImageDraw, x: float, y: float, text: str, font, fill, stroke: int = 6):
    draw.text((x, y + 3), text, font=font, fill=(0, 0, 0, 235), stroke_width=stroke, stroke_fill=(0, 0, 0, 235))
    draw.text((x, y), text, font=font, fill=fill, stroke_width=stroke, stroke_fill=(0, 0, 0, 255))


def parse_srt_time(ts: str) -> float:
    ts = str(ts).strip().replace(",", ".")
    parts = ts.split(":")
    if len(parts) == 3:
        return int(parts[0]) * 3600 + int(parts[1]) * 60 + float(parts[2])
    if len(parts) == 2:
        return int(parts[0]) * 60 + float(parts[1])
    return float(parts[0])


def fmt_ass_time(sec: float) -> str:
    sec = max(0.0, sec)
    h = int(sec // 3600)
    m = int((sec % 3600) // 60)
    s = sec % 60
    return f"{h}:{m:02d}:{s:05.2f}"


def transcribe_video_Portion(video_path: Path, start_sec: float = 0.0, duration: float = 0.0) -> list[dict]:
    """Run faster-whisper on the video buffer and return word-timestamped segments."""
    with tempfile.TemporaryDirectory() as tmp:
        wav_path = Path(tmp) / "buf.wav"
        cmd = ["ffmpeg", "-y"]
        if start_sec > 0:
            cmd += ["-ss", f"{start_sec:.3f}"]
        if duration > 0:
            cmd += ["-t", f"{duration:.3f}"]
        cmd += ["-i", str(video_path), "-vn", "-ac", "1", "-ar", "16000", str(wav_path)]
        subprocess.run(cmd, check=True, capture_output=True)

        model = get_whisper_model()
        import wave, numpy as np
        with wave.open(str(wav_path), "rb") as wf:
            pcm = np.frombuffer(wf.readframes(wf.getnframes()), dtype=np.int16).astype(np.float32) / 32768.0
        segments, _ = model.transcribe(pcm, language="en", word_timestamps=True, vad_filter=True)

        out = []
        for seg in segments:
            words = []
            for w in (seg.words or []):
                cw = w.word.strip()
                if cw:
                    words.append({"word": cw, "start": max(0.0, float(w.start)), "end": max(float(w.start) + 0.08, float(w.end))})
            txt = (seg.text or "").strip()
            if txt:
                out.append({
                    "start": max(0.0, float(seg.start)),
                    "end": max(float(seg.start) + 0.1, float(seg.end)),
                    "text": txt,
                    "words": words,
                })
        return out


def direct_clip_from_transcript(
    segments: list[dict],
    streamer: str = "SPEED",
    buffer_duration: float = 180.0,
) -> dict:
    """
    Use ONLY this clip's Whisper transcript to generate:
      - line1 (max 6 words): a real quote from the clip or concrete specific event
      - line2 (max 6 words): a curiosity gap or stake, in parentheses
      - peak_second: where the payoff lands in the buffer
      - skip: True if there is no clear payoff (e.g. calm map screen / menu / filler)
    """
    global _USED_HOOKS
    timed_lines = [f"[{s['start']:.1f}s - {s['end']:.1f}s] {s['text']}" for s in segments if s.get("text")]
    full_text = " ".join(s.get("text", "") for s in segments).strip()

    quote_candidates = [
        s["text"].strip() for s in segments
        if 2 <= len(s.get("text", "").split()) <= 6
    ]
    best_q = (quote_candidates[0] if quote_candidates else " ".join(full_text.split()[:5])).upper().strip(".,!?\"'")
    if not best_q:
        best_q = "WAIT FOR THIS MOMENT"
    fb_l1 = f"'{best_q}'"
    fb_l2 = "(WAIT FOR THE TWIST)"

    if len(full_text.split()) < 6:
        return {
            "line1": fb_l1,
            "line2": fb_l2,
            "viral_title": f'{streamer}: "{best_q.title()}"',
            "peak_second": buffer_duration * 0.5,
            "skip": True,
        }

    used_str = " | ".join(_USED_HOOKS[-12:]) if _USED_HOOKS else "None"
    transcript_block = "\n".join(timed_lines[:45])

    prompt = f"""For this clip of {streamer}, write a two-line hook using ONLY this clip's transcript.

CLIP TRANSCRIPT (with timestamps in seconds):
{transcript_block}

ALREADY USED HOOKS (do not repeat): {used_str}

RULES:
- Line 1 (max 6 words, ALL CAPS): a real quote from the transcript in single quotes (e.g. 'I CANT, MY LEG IS BROKEN', 'DADDYS BACK') or a concrete specific event (e.g. THEY MADE ME PULL THE TRIGGER, THE CRAZIEST ENTRANCE IN GTA 6).
- Line 2 (max 6 words, ALL CAPS): a curiosity gap or stake, in parentheses — e.g. (THEN THE TWIST), (HES IN A TOWEL), (GTA 6 GOT DARK), (WATCH THE LAST SHOT).
- Name the specific thing, NEVER a bare category like lawyer, argument, physics, execution, or mission.
- Do NOT use loses it, panics, or breaks down unless he clearly screams in panic in the transcript.
- Do NOT use (DONT MISS THE ENDING) unless the twist is literally in the final seconds.
- Also return peak_second (number: the timestamp in seconds where the payoff or funniest quote lands in the clip).
- If there is no clear payoff, funny quote, or concrete event in the transcript (e.g. calm filler, menu/map wandering), return "skip": true.

Return ONLY valid JSON:
{{"line1": "...", "line2": "(...)", "viral_title": "...", "peak_second": 18.5, "skip": false}}"""

    try:
        os.environ.setdefault("AUTOCLIP_DATA_DIR", str(Path.home() / "Library/Application Support/AutoClip"))
        from backend.core.llm_manager import get_llm_manager
        mgr = get_llm_manager()
        fn = getattr(mgr, "generate_response", None) or getattr(mgr, "call", None)
        if fn:
            resp = fn(prompt)
            m = re.search(r"\{[\s\S]*?\}", str(resp))
            if m:
                data = json.loads(m.group(0))
                l1 = str(data.get("line1", "")).upper().strip()
                l2 = str(data.get("line2", "")).upper().strip()
                if l2 and not l2.startswith("("):
                    l2 = f"({l2.strip('()')})"
                l1 = " ".join(l1.split()[:6])
                if ("'" in l1 or '"' in l1):
                    l1_inner = l1.strip("'\" ")
                    if l1.endswith("'") or l1.startswith("'"):
                        l1 = f"'{l1_inner}'"
                l2 = " ".join(l2.split()[:6])
                if l2 and not l2.endswith(")"):
                    l2 += ")"
                vt = str(data.get("viral_title", "")).strip() or f"{l1.title()} {l2.title()}"
                peak_sec = float(data.get("peak_second") or (buffer_duration * 0.45))
                skip_flag = bool(data.get("skip", False))

                banned = ("LOSES IT", "PANICS DURING", "BREAKS DOWN AT")
                if l1 and l2 and not any(b in l1 for b in banned):
                    _USED_HOOKS.append(f"{l1} {l2}")
                    return {
                        "line1": l1,
                        "line2": l2,
                        "viral_title": vt,
                        "peak_second": peak_sec,
                        "skip": skip_flag,
                    }
    except Exception as e:
        print("[trending] Hook LLM error:", e)

    _USED_HOOKS.append(f"{fb_l1} {fb_l2}")
    return {
        "line1": fb_l1,
        "line2": fb_l2,
        "viral_title": f'{streamer}: "{best_q.title()}"',
        "peak_second": float(segments[len(segments) // 2]["start"]) if segments else (buffer_duration * 0.4),
        "skip": False,
    }


def generate_viral_hook(transcript_snippet: str, raw_title: str, streamer: str = "SPEED") -> tuple[str, str]:
    """Backwards-compatible wrapper that uses the new transcript-only hook rules."""
    fake_segs = [{"start": 0.0, "end": 30.0, "text": transcript_snippet, "words": []}] if transcript_snippet else []
    res = direct_clip_from_transcript(fake_segs, streamer=streamer, buffer_duration=45.0)
    return res["line1"], res["line2"]


def colorize_hook_lines(l1_str: str, l2_str: str):
    w1 = l1_str.split()
    w2 = l2_str.split()
    t1 = []
    is_quote = "'" in l1_str or '"' in l1_str
    for i, w in enumerate(w1):
        if is_quote:
            col = YELLOW if i in (0, len(w1) - 1) else WHITE
        else:
            col = RED if i == 0 else (GREEN if i == len(w1) - 1 and len(w1) > 1 else WHITE)
        t1.append((w + (" " if i < len(w1) - 1 else ""), col))

    t2 = []
    for i, w in enumerate(w2):
        col = YELLOW if i == len(w2) - 1 else GREEN
        t2.append((w + (" " if i < len(w2) - 1 else ""), col))
    return t1, t2


def create_pill_overlay(line1_str: str, line2_str: str, out_png: Path, quote_text: str | None = None):
    ov = Image.new("RGBA", (1080, 1920), (0, 0, 0, 0))
    d = ImageDraw.Draw(ov)

    if quote_text:
        f_sub = get_font(IMPACT_PATH, 54)
        sw = d.textlength(quote_text, font=f_sub)
        if sw > 980:
            f_sub = get_font(IMPACT_PATH, int(54 * 980 / sw))
            sw = d.textlength(quote_text, font=f_sub)
        draw_outlined(d, (1080 - sw) / 2, 504, quote_text, f_sub, WHITE, stroke=7)

    box_w, box_h = 940, 154
    bx0, by0 = (1080 - box_w) // 2, 580
    d.rounded_rectangle([bx0, by0 + 6, bx0 + box_w, by0 + box_h + 6], radius=28, fill=(0, 0, 0, 150))
    d.rounded_rectangle([bx0, by0, bx0 + box_w, by0 + box_h], radius=28, fill=(255, 255, 255, 248))

    line1, line2 = colorize_hook_lines(line1_str, line2_str)

    font_size = 54
    while font_size > 30:
        f_box = get_font(IMPACT_PATH, font_size)
        w1 = sum(d.textlength(t, font=f_box) for t, _ in line1)
        w2 = sum(d.textlength(t, font=f_box) for t, _ in line2)
        if max(w1, w2) <= box_w - 48:
            break
        font_size -= 2

    w1 = sum(d.textlength(t, font=f_box) for t, _ in line1)
    cx = (1080 - w1) / 2
    y1 = by0 + (75 - font_size) // 2
    for t, col in line1:
        draw_outlined(d, cx, y1, t, f_box, col, stroke=6)
        cx += d.textlength(t, font=f_box)

    w2 = sum(d.textlength(t, font=f_box) for t, _ in line2)
    cx = (1080 - w2) / 2
    y2 = by0 + 75 + (75 - font_size) // 2
    for t, col in line2:
        draw_outlined(d, cx, y2, t, f_box, col, stroke=6)
        cx += d.textlength(t, font=f_box)

    ov.save(out_png)


def build_word_synced_ass(source_video: Path, start_sec: float, duration: float, out_ass: Path, pre_segments: list[dict] | None = None) -> str:
    header = """[Script Info]
ScriptType: v4.00+
PlayResX: 1080
PlayResY: 1920
WrapStyle: 2
ScaledBorderAndShadow: yes

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: KaraokeSub,Impact,62,&H00FFFFFF,&H0000FFFF,&H00000000,&HC8000000,-1,0,0,0,100,100,1,0,1,7,4,2,40,40,1355,1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""
    if pre_segments is None:
        pre_segments = transcribe_video_Portion(source_video, start_sec=start_sec, duration=duration)

    all_words = []
    for seg in pre_segments:
        for w in seg.get("words", []):
            all_words.append(w)

    events = []
    best_quote = "WAIT FOR THIS..."

    phrases = []
    cur_phrase = []
    for w in all_words:
        if cur_phrase and (len(cur_phrase) >= 3 or (w["start"] - cur_phrase[-1]["end"]) > 0.35):
            phrases.append(cur_phrase)
            cur_phrase = []
        cur_phrase.append(w)
        if w["word"].endswith((".", "!", "?", ",")) and len(cur_phrase) >= 2:
            phrases.append(cur_phrase)
            cur_phrase = []
    if cur_phrase:
        phrases.append(cur_phrase)

    for p in phrases:
        if len(p) == 3 and best_quote == "WAIT FOR THIS...":
            best_quote = " ".join(x["word"] for x in p)
        for active_idx, active_w in enumerate(p):
            t0 = active_w["start"]
            t1 = p[active_idx + 1]["start"] if active_idx + 1 < len(p) else min(active_w["end"] + 0.12, duration)
            if t1 <= t0:
                t1 = t0 + 0.08
            rendered_tokens = []
            for idx, item in enumerate(p):
                tok = item["word"].upper().replace("{", "").replace("}", "")
                if idx == active_idx:
                    col = "&H00E5FF&" if active_idx % 2 == 0 else "&H40FF40&"
                    rendered_tokens.append(f"{{\\c{col}\\fscx112\\fscy112}}{tok}{{\\c&HFFFFFF&\\fscx100\\fscy100}}")
                else:
                    rendered_tokens.append(tok)
            line_str = " ".join(rendered_tokens)
            events.append(
                f"Dialogue: 0,{fmt_ass_time(t0)},{fmt_ass_time(t1)},KaraokeSub,,0,0,0,,{{\\an2\\pos(540,562)}}{line_str}"
            )

    out_ass.write_text(header + "\n".join(events) + "\n", encoding="utf-8")
    return best_quote



def _find_climax_offset(video_path: Path, teaser_len: float = 0.85) -> float:
    from array import array
    cmd = [
        "ffmpeg", "-v", "error", "-i", str(video_path),
        "-vn", "-ac", "1", "-ar", "8000", "-f", "s16le", "-"
    ]
    res = subprocess.run(cmd, capture_output=True)
    if res.returncode != 0 or not res.stdout:
        return 4.5
    samples = array("h")
    samples.frombytes(res.stdout[:len(res.stdout) - (len(res.stdout) % 2)])
    sr = 8000
    total_sec = len(samples) / sr
    if total_sec <= 4.0:
        return max(0.5, total_sec * 0.5)
    win = int(0.5 * sr)
    step = int(0.1 * sr)
    start_i = int(1.8 * sr)
    end_i = int(max(start_i + win, (total_sec - 1.2) * sr))
    best_idx = start_i
    best_energy = -1
    for i in range(start_i, max(start_i + 1, end_i - win), step):
        chunk = samples[i:i + win]
        if not chunk:
            continue
        energy = sum(abs(x) for x in chunk) / len(chunk)
        if energy > best_energy:
            best_energy = energy
            best_idx = i
    peak_t = max(1.5, (best_idx / sr) - 0.15)
    return round(min(peak_t, max(1.5, total_sec - teaser_len - 0.5)), 2)

def render_trending_short(
    source_video: Path,
    srt_path: Path,
    start_sec: float,
    end_sec: float,
    title: str,
    out_mp4: Path,
    out_jpg: Path,
    cam_crop: str = "iw*0.203:ih*0.204:0:ih*0.436",
    game_crop: str = "iw*0.4215:ih*0.888:iw*0.28:ih*0.056",
    streamer: str = "SPEED",
    max_duration: float = 179.0,
    hook_lines: tuple[str, str] | None = None,
    pre_segments: list[dict] | None = None,
):
    out_mp4.parent.mkdir(parents=True, exist_ok=True)
    out_jpg.parent.mkdir(parents=True, exist_ok=True)

    duration = max(10.0, min(max_duration, end_sec - start_sec))
    if pre_segments is None:
        print("[trending] Transcribing clip audio with faster-whisper...")
        pre_segments = transcribe_video_Portion(source_video, start_sec=start_sec, duration=duration)

    if hook_lines and hook_lines[0] and hook_lines[1]:
        line1_str, line2_str = hook_lines
    else:
        res = direct_clip_from_transcript(pre_segments, streamer=streamer, buffer_duration=duration)
        line1_str, line2_str = res["line1"], res["line2"]

    print(f"[trending] Rendering ({duration:.1f}s) | Hook: {line1_str} / {line2_str}")

    with tempfile.TemporaryDirectory() as tmp:
        tmp_dir = Path(tmp)
        overlay_vid_png = tmp_dir / "pill_video.png"
        overlay_thumb_png = tmp_dir / "pill_thumb.png"
        ass_file = tmp_dir / "subs.ass"
        thumb_base = tmp_dir / "thumb_base.jpg"

        best_quote = build_word_synced_ass(source_video, start_sec, duration, ass_file, pre_segments=pre_segments)

        create_pill_overlay(line1_str, line2_str, overlay_vid_png, quote_text=None)
        create_pill_overlay(line1_str, line2_str, overlay_thumb_png, quote_text=best_quote)

        ass_escaped = str(ass_file).replace("\\", "/").replace(":", "\\:")

        split_hdr_graph = (
            f"[0:v]split=2[cam][game];"
            f"[cam]crop={cam_crop},scale=1080:640:force_original_aspect_ratio=increase,crop=1080:640,"
            f"unsharp=5:5:1.1:5:5:0.0,eq=contrast=1.12:saturation=1.30:brightness=0.02[top];"
            f"[game]crop={game_crop},scale=1080:1280,"
            f"unsharp=5:5:1.0:5:5:0.0,eq=contrast=1.12:saturation=1.30:brightness=0.01,"
            f"boxblur=24:4:enable='between(t,0,0.65)'[bottom];"
            f"[top][bottom]vstack=inputs=2,drawbox=x=0:y=637:w=1080:h=6:color=white@0.9:t=fill[bg];"
            f"[bg][1:v]overlay=0:0,ass='{ass_escaped}'[outv]"
        )

        subprocess.run([
            "ffmpeg", "-y",
            "-ss", f"{start_sec:.3f}", "-t", f"{duration:.3f}",
            "-i", str(source_video),
            "-i", str(overlay_vid_png),
            "-filter_complex", split_hdr_graph,
            "-map", "[outv]", "-map", "0:a?",
            "-c:v", "h264_videotoolbox", "-b:v", "6M",
            "-c:a", "aac", "-b:a", "192k",
            "-movflags", "+faststart",
            str(out_mp4)
        ], check=True, capture_output=True)

        thumb_t = start_sec + min(duration * 0.25, 6.0)
        thumb_graph = (
            f"[0:v]split=2[cam][game];"
            f"[cam]crop={cam_crop},scale=1080:640:force_original_aspect_ratio=increase,crop=1080:640,"
            f"unsharp=5:5:1.1:5:5:0.0,eq=contrast=1.12:saturation=1.30:brightness=0.02[top];"
            f"[game]crop={game_crop},scale=1080:1280,"
            f"eq=contrast=1.15:saturation=1.45:brightness=0.02,boxblur=26:4[bottom];"
            f"[top][bottom]vstack=inputs=2,drawbox=x=0:y=637:w=1080:h=6:color=white@0.9:t=fill[out]"
        )
        subprocess.run([
            "ffmpeg", "-y", "-ss", f"{thumb_t:.3f}", "-i", str(source_video),
            "-filter_complex", thumb_graph, "-map", "[out]",
            "-frames:v", "1", "-q:v", "2", str(thumb_base)
        ], check=True, capture_output=True)

        base_img = Image.open(thumb_base).convert("RGBA")
        ov_img = Image.open(overlay_thumb_png).convert("RGBA")
        Image.alpha_composite(base_img, ov_img).convert("RGB").save(out_jpg, quality=96)
