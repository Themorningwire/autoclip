import os, ssl, urllib.request, json, subprocess, sys, math, wave, re, shutil
os.environ["KMP_DUPLICATE_LIB_OK"] = "TRUE"
os.environ["TOKENIZERS_PARALLELISM"] = "false"
ssl._create_default_https_context = ssl._create_unverified_context

from pathlib import Path
from array import array
from PIL import Image, ImageDraw, ImageFont, ImageFilter

# Ensure venv/bin and homebrew bin are on PATH so yt-dlp finds deno / node / ffmpeg
venv_bin = str(Path(sys.executable).parent)
os.environ["PATH"] = f"{venv_bin}:/opt/homebrew/bin:/usr/local/bin:" + os.environ.get("PATH", "")

# Install yt-dlp's required EJS challenge solver + deno JS runtime into venv
print("🔧 Ensuring yt-dlp EJS solver + Deno JS runtime are installed...")
subprocess.run(
    [sys.executable, "-m", "pip", "install", "-q", "-U", "yt-dlp[default]", "yt-dlp-ejs", "deno"],
    check=False,
)

project_root = Path("/Users/mc/Desktop/autoclip")
sys.path.insert(0, str(project_root))

for env_file in [project_root / ".env", project_root / "backend" / ".env"]:
    if env_file.exists():
        for line in env_file.read_text(encoding="utf-8", errors="ignore").splitlines():
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                os.environ.setdefault(k.strip(), v.strip().strip("'\""))

from backend.services.studio.trending_gaming import (
    transcribe_video_Portion,
    create_pill_overlay,
)

assets_dir = project_root / "assets"
assets_dir.mkdir(parents=True, exist_ok=True)
out_dir = project_root / "final_shorts"
out_dir.mkdir(parents=True, exist_ok=True)
work_root = project_root / "stream_picker_work"
work_root.mkdir(parents=True, exist_ok=True)

CAM_CROP = "iw*0.203:ih*0.204:0:ih*0.436"
GAME_CROP = "iw*0.4215:ih*0.888:iw*0.28:ih*0.056"

font_path = assets_dir / "Montserrat-Black.ttf"
if not font_path.exists() or font_path.stat().st_size < 10000:
    try:
        urllib.request.urlretrieve(
            "https://github.com/JulietaUla/Montserrat/raw/master/fonts/ttf/Montserrat-Black.ttf",
            str(font_path),
        )
    except Exception:
        pass

def get_font(size: int):
    for fp in [
        str(font_path),
        "/System/Library/Fonts/Supplemental/Arial Black.ttf",
        "/System/Library/Fonts/Supplemental/Impact.ttf",
    ]:
        if Path(fp).exists():
            try:
                return ImageFont.truetype(fp, size)
            except Exception:
                pass
    return ImageFont.load_default()

SHIFT_TYPO_MAP = str.maketrans({
    ")": "0", "!": "1", "@": "2", "#": "3", "$": "4",
    "%": "5", "^": "6", "&": "7", "*": "8", "(": "9",
    ";": ":",
})

def clean_time_token(tok: str) -> str:
    cleaned = tok.strip().translate(SHIFT_TYPO_MAP)
    cleaned = re.sub(r"[^0-9:.]", "", cleaned)
    return cleaned

def fmt_hms(sec: float) -> str:
    sec = max(0, int(sec))
    h, r = divmod(sec, 3600)
    m, s = divmod(r, 60)
    return f"{h:02d}:{m:02d}:{s:02d}" if h else f"{m:02d}:{s:02d}"

def parse_hms(s: str) -> float:
    s = clean_time_token(s)
    parts = [float(p) for p in s.split(":") if p != ""]
    if len(parts) == 3:
        return parts[0] * 3600 + parts[1] * 60 + parts[2]
    elif len(parts) == 2:
        return parts[0] * 60 + parts[1]
    return parts[0] if parts else 0.0

def get_yt_dlp() -> str:
    for cand in [Path(venv_bin) / "yt-dlp", project_root / "venv/bin/yt-dlp", project_root / ".venv/bin/yt-dlp"]:
        if cand.exists():
            return str(cand)
    return "yt-dlp"

def download_youtube_section(url: str, t0_str: str | None, t1_str: str | None, out_path: Path, is_video: bool = False):
    yt = get_yt_dlp()
    sec_args = ["--download-sections", f"*{t0_str}-{t1_str}"] if (t0_str and t1_str) else []
    merge_args = ["--merge-output-format", "mp4"] if is_video else []

    # 1. Prefer HLS (m3u8) streams via web_safari / ios so yt-dlp downloads exact time segments natively without ffmpeg HTTP 403
    hls_fmt = (
        "bv*[height>=1080][protocol*=m3u8]+ba[protocol*=m3u8]/b[height>=1080][protocol*=m3u8]/bv*[height>=1080]+ba/b"
        if is_video
        else "ba[protocol*=m3u8]/ba[ext=m4a]/ba[ext=webm]/ba/b"
    )
    std_fmt = (
        "bv*[height>=1080][ext=mp4]+ba[ext=m4a]/bv*[height>=1080]+ba/b"
        if is_video
        else "ba[ext=m4a]/ba[ext=webm]/ba/b"
    )

    attempts = [
        # Attempt 1: web_safari + ios HLS with Deno EJS solver
        (["--extractor-args", "youtube:player_client=web_safari,ios,web"], hls_fmt),
        # Attempt 2: Chrome cookies + web_safari / web
        (["--cookies-from-browser", "chrome", "--extractor-args", "youtube:player_client=web_safari,web"], hls_fmt),
        # Attempt 3: Standard default clients with Deno EJS solver
        ([], std_fmt),
    ]

    for extra_args, fmt_str in attempts:
        if out_path.exists():
            out_path.unlink()
        cmd = [
            yt, "--no-playlist", "--force-overwrites",
            "--concurrent-fragments", "8",
            "--remote-components", "ejs:github",
            *extra_args,
            "-f", fmt_str,
            *merge_args,
            *sec_args,
            "-o", str(out_path),
            url,
        ]
        res = subprocess.run(cmd)
        if res.returncode == 0 and out_path.exists() and out_path.stat().st_size > 10000:
            return

    # Attempt 4: Native full audio download (bypasses ffmpeg range-seek 403 completely) + local ffmpeg trim
    print("⚡ Downloading stream track natively via yt-dlp chunk downloader + slicing locally...")
    full_tmp = out_path.parent / f"full_tmp_{'vid.mp4' if is_video else 'aud.m4a'}"
    if not full_tmp.exists() or full_tmp.stat().st_size < 100000:
        dl_fmt = "bv*[height>=720]+ba/b" if is_video else "wa/ba"
        cmd_full = [
            yt, "--no-playlist", "--force-overwrites",
            "--concurrent-fragments", "16",
            "--remote-components", "ejs:github",
            "-f", dl_fmt,
            *(["--merge-output-format", "mp4"] if is_video else []),
            "-o", str(full_tmp),
            url,
        ]
        subprocess.run(cmd_full, check=True)

    if t0_str and t1_str:
        ff_cmd = [
            "ffmpeg", "-y", "-v", "error",
            "-ss", t0_str, "-to", t1_str,
            "-i", str(full_tmp),
            *(["-c:v", "libx264", "-crf", "14", "-preset", "veryfast", "-c:a", "aac", "-b:a", "256k"] if is_video else ["-vn", "-c:a", "aac", "-b:a", "128k"]),
            str(out_path),
        ]
        subprocess.run(ff_cmd, check=True)
    else:
        shutil.move(str(full_tmp), str(out_path))

def get_energy_profile(media_path: Path) -> list[float]:
    cmd = ["ffmpeg", "-v", "error", "-i", str(media_path), "-vn", "-ac", "1", "-ar", "8000", "-f", "s16le", "-"]
    res = subprocess.run(cmd, capture_output=True)
    samples = array("h")
    samples.frombytes(res.stdout[:len(res.stdout) - (len(res.stdout) % 2)])
    sr = 8000
    n_sec = max(1, len(samples) // sr)
    return [
        (sum(abs(x) for x in samples[s * sr:(s + 1) * sr]) / sr) if samples[s * sr:(s + 1) * sr] else 0.0
        for s in range(n_sec)
    ]

def find_top_moments(energy: list[float], top_k: int = 5, min_gap_sec: int = 45) -> list[int]:
    total = len(energy)
    if total < 30:
        return [max(5, total // 2)]
    scores = []
    for s in range(15, max(16, total - 15)):
        burst = sum(energy[max(0, s - 1):min(total, s + 4)]) / 5.0
        scores.append((burst, s))
    scores.sort(reverse=True)
    picked = []
    for sc, sec in scores:
        if all(abs(sec - p) >= min_gap_sec for p in picked):
            picked.append(sec)
            if len(picked) >= top_k:
                break
    return sorted(picked)

def generate_hook_from_segments(segments: list[dict], climax_rel: float) -> tuple[str, str, str]:
    full_txt = " ".join(s["text"] for s in segments).strip()
    FILLER = {"UM", "UH", "LIKE", "OKAY", "YEAH", "OH", "AH", "HUH"}
    best_quote = ""
    best_score = -1.0
    for seg in segments:
        raw = re.sub(r"[^\w\s'?!]", "", seg["text"]).upper().strip()
        words = [w for w in raw.split() if w not in FILLER]
        if len(words) < 2:
            continue
        dist_penalty = abs(float(seg["start"]) - climax_rel) * 0.08
        has_q = 2.5 if "?" in seg["text"] else 0.0
        has_ex = 1.5 if "!" in seg["text"] else 0.0
        trimmed = words[:4]
        cand = " ".join(trimmed)
        if 6 <= len(cand) <= 22:
            score = len(trimmed) * 1.5 + has_q + has_ex - dist_penalty
            if score > best_score:
                best_score = score
                best_quote = f"'{cand}'" if has_q else cand
    if not best_quote:
        best_quote = "WATCH WHAT HAPPENS"

    up_all = full_txt.upper()
    if "?" in up_all or any(w in up_all for w in ["WHY", "WHAT", "HOW", "CONFUSED", "WAIT"]):
        line2 = "(SPEED WAS SO CONFUSED)"
    elif any(w in up_all for w in ["SHOT", "DIED", "DEAD", "KILL", "BLOOD", "LUCIA"]):
        line2 = "(SPEED COULD NOT BELIEVE IT)"
    elif any(w in up_all for w in ["RECORD", "BAD", "ENDING", "LATE", "REGRET", "WRONG"]):
        line2 = "(HE REALIZED TOO LATE)"
    else:
        line2 = "(WAIT FOR HIS REACTION)"

    clean_title = best_quote.strip("'").title()
    return best_quote, line2, f"Speed Reacts To {clean_title}"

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

# --- STEP 1: SELECT STREAM URL OR LOCAL VIDEO ---
print("\n========================================================")
print("🎬 AUTOCLIP STUDIO — BEST MOMENTS FINDER & SHORT BUILDER")
print("========================================================")
src_input = sys.argv[1].strip() if len(sys.argv) >= 2 else input("\n👉 Paste YouTube URL or local .mp4 path: ").strip()

is_url = src_input.startswith("http://") or src_input.startswith("https://")
local_video = None
scan_audio_path = None
url_offset_sec = 0.0

if is_url:
    clean_url = re.sub(r"[&?]t=\d+s?", "", src_input)
    src_input = clean_url
    time_range = sys.argv[2].strip() if len(sys.argv) >= 3 else input("⏱️  Time window to scan (e.g. 05:08:00-06:13:00) or Enter for full video: ").strip()
    scan_audio_path = work_root / "scan_audio.m4a"

    t0, t1 = None, None
    if time_range and "-" in time_range:
        raw_t0, raw_t1 = time_range.split("-", 1)
        t0 = clean_time_token(raw_t0)
        t1 = clean_time_token(raw_t1)
        url_offset_sec = parse_hms(t0)
        print(f"⏱️  Scan window: {t0} -> {t1}")

    print("⬇️  Fetching audio track to scan for the loudest / most hype moments...")
    download_youtube_section(src_input, t0, t1, scan_audio_path, is_video=False)
else:
    local_video = Path(src_input).expanduser().resolve()
    scan_audio_path = local_video

# --- STEP 2: SCAN & RANK TOP 5 BEST MOMENTS ---
print("\n🔍 Scanning audio energy profile for peak reactions...")
energy = get_energy_profile(scan_audio_path)
total_dur = len(energy)
peak_secs = find_top_moments(energy, top_k=5, min_gap_sec=45)

moments_meta = []
print(f"\n🔥 FOUND {len(peak_secs)} BEST MOMENTS (In {fmt_hms(url_offset_sec)} -> {fmt_hms(url_offset_sec + total_dur)}):")
print("-" * 76)

for idx, p_sec in enumerate(peak_secs, 1):
    w_start = max(0.0, float(p_sec - 21.0))
    w_end = min(float(total_dur), float(p_sec + 24.0))
    dur = round(w_end - w_start, 2)
    climax_rel = round(p_sec - w_start, 2)

    snippet_wav = work_root / f"peak_{idx}.wav"
    subprocess.run([
        "ffmpeg", "-y", "-v", "error",
        "-ss", str(w_start), "-to", str(w_end),
        "-i", str(scan_audio_path),
        "-vn", "-ac", "1", "-ar", "16000", str(snippet_wav)
    ], check=True)
    segs = transcribe_video_Portion(snippet_wav, 0.0, dur) or []
    l1, l2, title = generate_hook_from_segments(segs, climax_rel)
    preview_txt = " ".join(s["text"] for s in segs).strip()
    if len(preview_txt) > 95:
        preview_txt = preview_txt[:92] + "..."

    abs_start = w_start + url_offset_sec
    abs_end = w_end + url_offset_sec
    abs_peak = p_sec + url_offset_sec

    moments_meta.append({
        "idx": idx,
        "w_start": w_start,
        "w_end": w_end,
        "abs_start": abs_start,
        "abs_end": abs_end,
        "dur": dur,
        "climax_rel": climax_rel,
        "segs": segs,
        "line1": l1,
        "line2": l2,
        "title": title,
    })
    print(f"  [{idx}] ⏱️  {fmt_hms(abs_start)} -> {fmt_hms(abs_end)} (Peak at {fmt_hms(abs_peak)})")
    print(f"      🏷️  Pill Hook: {l1}  {l2}")
    print(f"      💬 Speech:    \"{preview_txt or '(Loud reaction / gameplay climax)'}\"")
    print("-" * 76)

pick_str = input("\n👉 Which moment(s) do you want to turn into Shorts? (e.g. 1, 1,3, or all) [default=1]: ").strip() or "1"
if pick_str.lower() == "all":
    selected = moments_meta
else:
    chosen_ids = {int(x.strip()) for x in pick_str.split(",") if x.strip().isdigit()}
    selected = [m for m in moments_meta if m["idx"] in chosen_ids] or [moments_meta[0]]

# --- STEP 3: RENDER EACH SELECTED MOMENT AT 1080p60 ---
for m in selected:
    idx = m["idx"]
    print(f"\n🎬 Preparing Moment #{idx} ({fmt_hms(m['abs_start'])} -> {fmt_hms(m['abs_end'])})...")
    custom_l1 = input(f"   📌 Press Enter to keep Line 1 [{m['line1']}] or type custom Line 1: ").strip()
    if custom_l1:
        m["line1"] = custom_l1.upper()
    custom_l2 = input(f"   📌 Press Enter to keep Line 2 [{m['line2']}] or type custom Line 2: ").strip()
    if custom_l2:
        l2_clean = custom_l2.upper().strip("()")
        m["line2"] = f"({l2_clean})"

    cut_master = work_root / f"cut_master_{idx}.mp4"
    if cut_master.exists():
        cut_master.unlink()

    if is_url:
        print("⬇️  Downloading 1080p60 slice from YouTube for this exact moment...")
        download_youtube_section(
            src_input,
            fmt_hms(m["abs_start"]),
            fmt_hms(m["abs_end"]),
            cut_master,
            is_video=True,
        )
    else:
        subprocess.run([
            "ffmpeg", "-y", "-v", "error",
            "-ss", str(m["w_start"]), "-to", str(m["w_end"]),
            "-i", str(local_video),
            "-c:v", "libx264", "-crf", "12", "-preset", "veryfast",
            "-c:a", "aac", "-b:a", "256k",
            str(cut_master)
        ], check=True)

    cursor = m["dur"]
    climax_in_edit = m["climax_rel"]
    remapped_segments = transcribe_video_Portion(cut_master, 0.0, float(cursor)) or m["segs"]

    subs_dir = work_root / f"subs_{idx}"
    if subs_dir.exists():
        shutil.rmtree(subs_dir)
    subs_dir.mkdir(parents=True, exist_ok=True)

    blank_png = subs_dir / "blank.png"
    Image.new("RGBA", (1080, 260), (0, 0, 0, 0)).save(blank_png, "PNG")

    render_states = []
    for seg in remapped_segments:
        s_t, e_t = max(0.0, float(seg["start"])), min(cursor, float(seg["end"]))
        words = [re.sub(r"[^\x00-\x7F]+", "", w).strip() for w in seg["text"].split() if re.sub(r"[^\x00-\x7F]+", "", w).strip()]
        if not words or e_t <= s_t:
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
    for s_i, (s_t, e_t, w_list, act_i) in enumerate(render_states):
        s_t = max(t_cursor, s_t)
        if s_i < len(render_states) - 1:
            next_s = render_states[s_i + 1][0]
            if next_s > e_t and (next_s - e_t) < 0.18:
                e_t = next_s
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

    concat_file = subs_dir / "subs_concat.txt"
    concat_lines = ["ffconcat version 1.0"]
    for p_png, d_sec in timeline_events:
        concat_lines.append(f"file '{p_png.as_posix()}'")
        concat_lines.append(f"duration {d_sec:.3f}")
    concat_lines.append(f"file '{blank_png.as_posix()}'")
    concat_file.write_text("\n".join(concat_lines) + "\n", encoding="utf-8")

    pill_png = work_root / f"pill_{idx}.png"
    create_pill_overlay(m["line1"], m["line2"], pill_png)

    user_bgm = assets_dir / "bgm.mp3"
    cc0_bgm = assets_dir / "dark_suspense_cc0.mp3"
    synth_wav = work_root / "ambient_bgm.wav"
    if not user_bgm.exists() and not cc0_bgm.exists() and not synth_wav.exists():
        sr = 44100
        dur_s = int(cursor) + 15
        with wave.open(str(synth_wav), "w") as wf:
            wf.setnchannels(1)
            wf.setsampwidth(2)
            wf.setframerate(sr)
            freqs = [73.42, 110.0, 174.61, 164.81]
            buf = array("h")
            for n in range(sr * dur_s):
                t = n / sr
                lfo = 0.65 + 0.35 * math.sin(2 * math.pi * 0.25 * t)
                beat = math.exp(-((t % 0.85) * 14.0)) * math.sin(2 * math.pi * 52.0 * (t % 0.85))
                pad = sum(math.sin(2 * math.pi * f * t) for f in freqs) / len(freqs)
                buf.append(int(max(-1.0, min(1.0, (0.55 * pad * lfo + 0.45 * beat))) * 11000))
            wf.writeframes(buf.tobytes())
    bgm_input = user_bgm if user_bgm.exists() else (cc0_bgm if cc0_bgm.exists() else synth_wav)

    slow_start = max(2.0, round(climax_in_edit - 1.5, 2))
    safe_slug = re.sub(r"[^A-Za-z0-9_]+", "_", m["line1"]).strip("_")
    out_mp4 = out_dir / f"Short_Moment_{idx}_{safe_slug}.mp4"
    out_jpg = out_dir / f"Short_Moment_{idx}_{safe_slug}_Thumbnail.jpg"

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

    print(f"🚀 Rendering Short #{idx} -> {out_mp4.name}...")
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

    print(f"✅ Finished Moment #{idx}: {out_mp4}")
    subprocess.run(["open", str(out_mp4)])
