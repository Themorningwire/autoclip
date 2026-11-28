import os, ssl, urllib.request, json, subprocess, sys, math, wave, re, shutil
os.environ["KMP_DUPLICATE_LIB_OK"] = "TRUE"
os.environ["TOKENIZERS_PARALLELISM"] = "false"
ssl._create_default_https_context = ssl._create_unverified_context

from pathlib import Path
from array import array
from PIL import Image, ImageDraw, ImageFont, ImageFilter

project_root = Path("/Users/mc/Desktop/autoclip")
sys.path.insert(0, str(project_root))

# Load .env if present so any configured LLM API keys are available for hook generation
for env_file in [project_root / ".env", project_root / "backend" / ".env"]:
    if env_file.exists():
        for line in env_file.read_text(encoding="utf-8", errors="ignore").splitlines():
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                os.environ.setdefault(k.strip(), v.strip().strip("'\""))

import backend.services.studio.trending_gaming as tg
from backend.services.studio.trending_gaming import (
    transcribe_video_Portion,
    create_pill_overlay,
    build_word_synced_ass,
)

assets_dir = project_root / "assets"
assets_dir.mkdir(parents=True, exist_ok=True)
out_dir = project_root / "final_shorts"
out_dir.mkdir(parents=True, exist_ok=True)
work_dir = project_root / "test_preview"
work_dir.mkdir(parents=True, exist_ok=True)

# 1. Select the same highest-quality source video
search_roots = [
    project_root / "streams",
    project_root / "downloads",
    project_root / "backend",
    project_root,
    Path.home() / "Downloads",
    Path.home() / "Desktop",
]

candidates = []
seen = set()
skip_names = {"TEST_APPROVAL.mp4", "lucia_body.mp4", "edited_story_55s.mp4", "cut_master.mp4"}

for root in search_roots:
    if not root.exists():
        continue
    for mp4 in root.rglob("*.mp4"):
        if mp4.name in skip_names or "Short_" in mp4.name or "final_shorts" in str(mp4):
            continue
        try:
            rp = mp4.resolve()
            if rp in seen or mp4.stat().st_size < 3_000_000:
                continue
            seen.add(rp)
            cmd = [
                "ffprobe", "-v", "error", "-select_streams", "v:0",
                "-show_entries", "stream=width,height,bit_rate:format=duration,bit_rate",
                "-of", "json", str(mp4)
            ]
            info = json.loads(subprocess.check_output(cmd, text=True))
            st = info.get("streams", [{}])[0]
            fmt = info.get("format", {})
            w = int(st.get("width", 0))
            h = int(st.get("height", 0))
            dur = float(fmt.get("duration", 0.0))
            br = int(st.get("bit_rate") or fmt.get("bit_rate") or 0)
            if w >= 1280 and w > h and dur >= 20.0:
                candidates.append((w * h, br, mp4.stat().st_mtime, w, h, dur, mp4))
        except Exception:
            pass

if not candidates:
    print("❌ Could not find source video on disk.")
    sys.exit(1)

candidates.sort(key=lambda x: (x[0], x[1], x[2]), reverse=True)
_, best_br, _, src_w, src_h, src_dur, src_mp4 = candidates[0]
print(f"🎬 Source: {src_mp4} ({src_w}x{src_h}, {best_br // 1000} kbps, {src_dur:.1f}s)")

CAM_CROP = "iw*0.203:ih*0.204:0:ih*0.436"
GAME_CROP = "iw*0.4215:ih*0.888:iw*0.28:ih*0.056"

def get_energy_profile(video_path: Path) -> list[float]:
    cmd = ["ffmpeg", "-v", "error", "-i", str(video_path), "-vn", "-ac", "1", "-ar", "8000", "-f", "s16le", "-"]
    res = subprocess.run(cmd, capture_output=True)
    samples = array("h")
    samples.frombytes(res.stdout[:len(res.stdout) - (len(res.stdout) % 2)])
    sr = 8000
    n_sec = max(1, len(samples) // sr)
    return [
        (sum(abs(x) for x in samples[s * sr:(s + 1) * sr]) / sr) if samples[s * sr:(s + 1) * sr] else 0.0
        for s in range(n_sec)
    ]

energy = get_energy_profile(src_mp4)
total_dur = len(energy)

if total_dur >= 130:
    win_lo, win_hi = 105, min(total_dur - 15, 125)
else:
    win_lo, win_hi = max(5, int(total_dur * 0.35)), max(10, int(total_dur * 0.75))

scene_moment_sec = max(
    range(win_lo, max(win_lo + 1, win_hi)),
    key=lambda s: sum(energy[max(0, s - 1):min(total_dur, s + 3)])
)

BEFORE_SCENE_SEC = 21.0
AFTER_SCENE_SEC = 24.0

scene_start = max(0.0, round(float(scene_moment_sec - BEFORE_SCENE_SEC), 2))
scene_end = min(float(total_dur), round(float(scene_moment_sec + AFTER_SCENE_SEC), 2))
cursor = round(scene_end - scene_start, 2)
climax_in_edit = round(scene_moment_sec - scene_start, 2)

cut_master = work_dir / "cut_master.mp4"
if not cut_master.exists():
    subprocess.run([
        "ffmpeg", "-y", "-v", "error",
        "-ss", str(scene_start), "-to", str(scene_end),
        "-i", str(src_mp4),
        "-c:v", "libx264", "-crf", "12", "-preset", "veryfast",
        "-c:a", "aac", "-b:a", "256k",
        str(cut_master)
    ], check=True)

# 2. Transcribe clip & generate a 100% matching Hook for the White Pill Box
remapped_segments = []
try:
    segs_direct = transcribe_video_Portion(cut_master, 0.0, float(cursor)) or []
    for seg in segs_direct:
        ns, ne = max(0.0, float(seg["start"])), min(cursor, float(seg["end"]))
        txt = str(seg.get("text", "")).strip()
        if ne - ns > 0.12 and txt:
            item = {"start": round(ns, 2), "end": round(ne, 2), "text": txt}
            if "words" in seg and seg["words"]:
                item["words"] = seg["words"]
            remapped_segments.append(item)
except Exception:
    pass

if not remapped_segments:
    segs_full = transcribe_video_Portion(src_mp4, 0.0, float(total_dur)) or []
    for seg in segs_full:
        if float(seg["end"]) > scene_start and float(seg["start"]) < scene_end:
            ns = max(0.0, float(seg["start"]) - scene_start)
            ne = min(cursor, float(seg["end"]) - scene_start)
            txt = str(seg.get("text", "")).strip()
            if ne - ns > 0.12 and txt:
                remapped_segments.append({"start": round(ns, 2), "end": round(ne, 2), "text": txt})

full_transcript = " ".join(s["text"] for s in remapped_segments).strip()
print(f"\n📝 Clip Transcript:\n   \"{full_transcript[:350]}...\"\n")

def generate_matching_pill_hook(segments: list[dict], climax_t: float) -> tuple[str, str, str]:
    """
    Generates (LINE1, LINE2, VIDEO_TITLE) directly from the actual video transcript.
    1. Checks if CLI override was passed.
    2. Tries OpenAI / Groq / Gemini API if configured in .env.
    3. Extracts the punchiest 3-5 word quote/moment from the transcript near the climax.
    """
    if len(sys.argv) >= 3:
        return sys.argv[1].upper(), f"({sys.argv[2].upper().strip('()')})", f"Speed Reacts: {sys.argv[1]}"

    transcript_lines = "\n".join(f"[{s['start']:.1f}s] {s['text']}" for s in segments)

    # Try OpenAI / Groq if API key exists in environment
    api_key = os.environ.get("OPENAI_API_KEY") or os.environ.get("GROQ_API_KEY")
    if api_key and transcript_lines:
        base_url = "https://api.groq.com/openai/v1/chat/completions" if os.environ.get("GROQ_API_KEY") and not os.environ.get("OPENAI_API_KEY") else "https://api.openai.com/v1/chat/completions"
        model_name = "llama-3.3-70b-versatile" if "groq" in base_url else "gpt-4o-mini"
        prompt = (
            "You write viral YouTube Shorts hooks for an IShowSpeed gaming clip based strictly on its transcript.\n"
            "Return ONLY valid JSON with keys: \"line1\" (2 to 4 ALL-CAPS words summarizing the exact quote or moment, max 22 chars), "
            "\"line2\" (3 to 5 ALL-CAPS words inside parentheses like '(HE REALIZED TOO LATE)' or '(SPEED WAS SPEECHLESS)', max 28 chars), "
            "\"title\" (viral YouTube Short title).\n\n"
            f"Transcript:\n{transcript_lines}"
        )
        try:
            req = urllib.request.Request(
                base_url,
                data=json.dumps({
                    "model": model_name,
                    "messages": [{"role": "user", "content": prompt}],
                    "temperature": 0.4,
                    "response_format": {"type": "json_object"},
                }).encode("utf-8"),
                headers={"Content-Type": "application/json", "Authorization": f"Bearer {api_key}"},
            )
            with urllib.request.urlopen(req, timeout=10) as resp:
                data = json.loads(resp.read().decode("utf-8"))
                parsed = json.loads(data["choices"][0]["message"]["content"])
                l1 = str(parsed.get("line1", "")).upper().strip()
                l2 = str(parsed.get("line2", "")).upper().strip()
                if l1 and l2:
                    if not l2.startswith("("):
                        l2 = f"({l2.strip('()')})"
                    return l1, l2, str(parsed.get("title", f"Speed Reacts To {l1.title()}"))
        except Exception as e:
            print(f"ℹ️ API hook note: {e}")

    # Smart Local Transcript Analyzer: pick the most impactful spoken phrase near the climax
    FILLER = {"UM", "UH", "LIKE", "OKAY", "YEAH", "OH", "AH", "HUH"}
    best_quote = ""
    best_score = -1.0

    for seg in segments:
        raw = re.sub(r"[^\w\s'?!]", "", seg["text"]).upper().strip()
        words = [w for w in raw.split() if w not in FILLER]
        if len(words) < 2:
            continue
        # Prefer punchy 2-5 word clauses near the climax or with strong punctuation/questions
        dist_penalty = abs(float(seg["start"]) - climax_t) * 0.08
        has_q = 2.5 if "?" in seg["text"] else 0.0
        has_ex = 1.5 if "!" in seg["text"] else 0.0
        trimmed = words[:4]
        candidate = " ".join(trimmed)
        if 6 <= len(candidate) <= 22:
            score = len(trimmed) * 1.5 + has_q + has_ex - dist_penalty
            if score > best_score:
                best_score = score
                best_quote = f"'{candidate}'" if has_q else candidate

    if not best_quote:
        best_quote = "WATCH WHAT HAPPENS"

    # Match LINE2 reaction subtext to the tone of the transcript
    up_all = full_transcript.upper()
    if "?" in up_all or any(w in up_all for w in ["WHY", "WHAT", "HOW", "CONFUSED", "WAIT"]):
        line2 = "(SPEED WAS SO CONFUSED)"
    elif any(w in up_all for w in ["RECORD", "BAD", "ENDING", "LATE", "REGRET", "WRONG"]):
        line2 = "(HE REALIZED TOO LATE)"
    elif any(w in up_all for w in ["NO WAY", "CRAZY", "INSANE", "WTF", "BRO"]):
        line2 = "(HE COULD NOT BELIEVE IT)"
    else:
        line2 = "(WAIT FOR HIS REACTION)"

    clean_title = best_quote.strip("'").title()
    return best_quote, line2, f"Speed Realizes {clean_title}"

LINE1, LINE2, AUTO_TITLE = generate_matching_pill_hook(remapped_segments, climax_in_edit)
print(f"🏷️ Generated Matching White Pill Hook:")
print(f"   📌 LINE 1: {LINE1}")
print(f"   📌 LINE 2: {LINE2}")
print(f"   📌 TITLE:  {AUTO_TITLE}")

pill_png = work_dir / "matching_pill.png"
create_pill_overlay(LINE1, LINE2, pill_png)

# 3. Reuse already-rendered Green & White subtitle frames if present, otherwise build them
subs_dir = work_dir / "subs_frames"
concat_file = subs_dir / "subs_concat.txt"

if not concat_file.exists():
    print("💬 Building word-synced subtitle frames...")
    ass_path = work_dir / "synced_words.ass"
    try:
        build_word_synced_ass(cut_master, 0.0, cursor, ass_path, pre_segments=remapped_segments)
    except Exception:
        pass

    font_path = assets_dir / "Montserrat-Black.ttf"
    def get_font(size: int):
        for fp in [str(font_path), "/System/Library/Fonts/Supplemental/Arial Black.ttf", "/System/Library/Fonts/Supplemental/Impact.ttf"]:
            if Path(fp).exists():
                try:
                    return ImageFont.truetype(fp, size)
                except Exception:
                    pass
        return ImageFont.load_default()

    SAFE_MAX_W = 860
    NEON_GREEN = (0, 255, 76, 255)
    PURE_WHITE = (255, 255, 255, 255)

    def render_safe_sub(words_list: list[str], active_idx: int, out_path: Path):
        W, H = 1080, 260
        img = Image.new("RGBA", (W, H), (0, 0, 0, 0))
        shadow = Image.new("RGBA", (W, H), (0, 0, 0, 0))
        s_draw = ImageDraw.Draw(shadow)
        draw = ImageDraw.Draw(img)
        base_size = 72
        while base_size >= 34:
            f_white = get_font(base_size)
            f_green = get_font(int(base_size * 1.10))
            space_w = max(14, int(base_size * 0.30))
            stroke_w = max(8, int(base_size * 0.16))
            measured = []
            for idx, w_str in enumerate(words_list):
                up_w = w_str.upper()
                fnt = f_green if idx == active_idx else f_white
                bbox = draw.textbbox((0, 0), up_w, font=fnt, stroke_width=stroke_w)
                measured.append((up_w, fnt, bbox[2] - bbox[0], bbox[3] - bbox[1], bbox[0], bbox[1]))
            total_w = sum(m[2] for m in measured) + space_w * max(0, len(measured) - 1)
            if total_w <= SAFE_MAX_W:
                break
            base_size -= 4
        x_cur = max(110, (W - total_w) // 2)
        y_center = H // 2
        for idx, (up_w, fnt, w_px, h_px, bx0, by0) in enumerate(measured):
            is_active = (idx == active_idx)
            fill_col = NEON_GREEN if is_active else PURE_WHITE
            y_pos = (y_center - h_px // 2 - 4 - by0) if is_active else (y_center - h_px // 2 - by0)
            draw_x = x_cur - bx0
            s_draw.text((draw_x + 5, y_pos + 8), up_w, font=fnt, fill=(0, 0, 0, 230), stroke_width=stroke_w + 4, stroke_fill=(0, 0, 0, 230))
            draw.text((draw_x, y_pos), up_w, font=fnt, fill=fill_col, stroke_width=stroke_w, stroke_fill=(0, 0, 0, 255))
            x_cur += w_px + space_w
        shadow = shadow.filter(ImageFilter.GaussianBlur(radius=6))
        Image.alpha_composite(shadow, img).save(out_path, "PNG")

    subs_dir.mkdir(parents=True, exist_ok=True)
    blank_png = subs_dir / "blank.png"
    Image.new("RGBA", (1080, 260), (0, 0, 0, 0)).save(blank_png, "PNG")
    render_states = []
    for seg in remapped_segments:
        s_t, e_t = float(seg["start"]), float(seg["end"])
        words = [re.sub(r"[^\x00-\x7F]+", "", w).strip() for w in seg["text"].split() if re.sub(r"[^\x00-\x7F]+", "", w).strip()]
        if not words:
            continue
        dur_per_w = max(0.14, (e_t - s_t) / len(words))
        for g_start in range(0, len(words), 2):
            group = words[g_start:g_start + 2]
            for local_i in range(len(group)):
                w_idx = g_start + local_i
                ws = s_t + w_idx * dur_per_w
                we = min(e_t, s_t + (w_idx + 1) * dur_per_w)
                if we > ws:
                    render_states.append((round(ws, 3), round(we, 3), group, local_i))
    timeline_events = []
    t_cursor = 0.0
    frame_count = 0
    for idx, (s_t, e_t, w_list, act_i) in enumerate(render_states):
        s_t = max(t_cursor, s_t)
        if e_t - s_t < 0.08:
            continue
        if s_t > t_cursor + 0.02:
            timeline_events.append((blank_png, round(s_t - t_cursor, 3)))
            t_cursor = s_t
        dur = round(e_t - t_cursor, 3)
        frame_count += 1
        png_path = subs_dir / f"sub_{frame_count:04d}.png"
        render_safe_sub(w_list, act_i, png_path)
        timeline_events.append((png_path, dur))
        t_cursor = round(t_cursor + dur, 3)
    if t_cursor < cursor:
        timeline_events.append((blank_png, round(cursor - t_cursor + 1.0, 3)))
    concat_lines = ["ffconcat version 1.0"]
    for p_png, d_sec in timeline_events:
        concat_lines.append(f"file '{p_png.as_posix()}'")
        concat_lines.append(f"duration {d_sec:.3f}")
    concat_lines.append(f"file '{blank_png.as_posix()}'")
    concat_file.write_text("\n".join(concat_lines) + "\n", encoding="utf-8")
else:
    print("⚡ Reusing already-rendered word-synced Green & White subtitle frames!")

# 4. BGM setup
user_bgm = assets_dir / "bgm.mp3"
cc0_bgm = assets_dir / "dark_suspense_cc0.mp3"
synth_wav = work_dir / "ambient_bgm.wav"
bgm_input = user_bgm if user_bgm.exists() else (cc0_bgm if cc0_bgm.exists() and cc0_bgm.stat().st_size > 50000 else synth_wav)

slow_start = max(2.0, round(climax_in_edit - 1.5, 2))
safe_slug = re.sub(r"[^A-Za-z0-9_]+", "_", AUTO_TITLE).strip("_")
out_mp4 = out_dir / f"Short_{safe_slug}.mp4"
out_jpg = out_dir / f"Short_{safe_slug}_Thumbnail.jpg"

fc = (
    f"[0:v]setpts=PTS-STARTPTS,crop={CAM_CROP},"
    f"scale=1080:680:flags=lanczos+accurate_rnd+full_chroma_int:force_original_aspect_ratio=increase,"
    f"crop=1080:680,"
    f"drawbox=x=0:y=674:w=1080:h=6:color=black@0.9:t=fill[top];"
    f"[0:v]setpts=PTS-STARTPTS,crop={GAME_CROP},"
    f"scale=1080:1240:flags=lanczos+accurate_rnd+full_chroma_int:force_original_aspect_ratio=increase,"
    f"crop=1080:1240,"
    f"gblur=sigma=30:steps=3:enable='between(t,0,1.05)'[bottom];"
    f"[top][bottom]vstack=inputs=2[stacked];"
    f"[stacked][1:v]overlay=0:0:enable='between(t,0,3.20)'[with_pill];"
    f"[3:v]fps=30,setpts=PTS-STARTPTS[subs];"
    f"[with_pill][subs]overlay=0:550:enable='gte(t,3.20)':format=auto[v_out];"
    f"[2:a]aresample=44100,asplit=2[bgm_a][bgm_b];"
    f"[bgm_a]atrim=0:{slow_start},asetpts=PTS-STARTPTS,volume=0.15[bgm_pre];"
    f"[bgm_b]atrim={slow_start}:{slow_start + 45.0},asetpts=PTS-STARTPTS,"
    f"asetrate=44100*0.74,aresample=44100,aecho=0.8:0.88:60:0.35,volume=0.24[bgm_slow];"
    f"[bgm_pre][bgm_slow]concat=n=2:v=0:a=1,atrim=0:{cursor},asetpts=PTS-STARTPTS[bgm_full];"
    f"[0:a]asetpts=PTS-STARTPTS,volume=1.08[voice];"
    f"[voice][bgm_full]amix=inputs=2:duration=first:dropout_transition=2:normalize=0[a_out]"
)

print("🚀 Updating Short with matching White Pill Hook...")
subprocess.run([
    "ffmpeg", "-y", "-v", "error",
    "-i", str(cut_master),
    "-i", str(pill_png),
    "-stream_loop", "-1", "-i", str(bgm_input),
    "-f", "concat", "-safe", "0", "-i", str(concat_file),
    "-filter_complex", fc,
    "-map", "[v_out]", "-map", "[a_out]",
    "-t", str(cursor),
    "-c:v", "libx264", "-crf", "14", "-preset", "fast", "-pix_fmt", "yuv420p",
    "-c:a", "aac", "-b:a", "256k", "-movflags", "+faststart",
    str(out_mp4)
], check=True)

subprocess.run([
    "ffmpeg", "-y", "-v", "error",
    "-ss", str(min(cursor - 1.0, climax_in_edit + 3.0)),
    "-i", str(out_mp4),
    "-frames:v", "1", "-q:v", "2",
    str(out_jpg)
], check=True)

print(f"\n✅ Done! Matching Pill Hook + Full Short Ready:")
print(f"🎬 Video:     {out_mp4}")
print(f"🖼️ Thumbnail: {out_jpg}")
subprocess.run(["open", str(out_mp4)])
