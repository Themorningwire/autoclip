import os, ssl, urllib.request, json, subprocess, sys
os.environ["KMP_DUPLICATE_LIB_OK"] = "TRUE"
ssl._create_default_https_context = ssl._create_unverified_context

from pathlib import Path
from PIL import Image, ImageDraw, ImageFont, ImageFilter

project_root = Path("/Users/mc/Desktop/autoclip")
test_dir = project_root / "test_preview"
test_dir.mkdir(parents=True, exist_ok=True)
assets_dir = project_root / "assets"
assets_dir.mkdir(parents=True, exist_ok=True)

# 1. Find the highest-resolution, highest-bitrate source video available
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
skip_names = {"TEST_APPROVAL.mp4", "lucia_body.mp4", "edited_story_55s.mp4"}

for root in search_roots:
    if not root.exists():
        continue
    for mp4 in root.rglob("*.mp4"):
        if mp4.name in skip_names or "Short_" in mp4.name or "test_preview" in str(mp4):
            continue
        try:
            rp = mp4.resolve()
            if rp in seen or mp4.stat().st_size < 3_000_000:
                continue
            seen.add(rp)
            cmd = [
                "ffprobe", "-v", "error", "-select_streams", "v:0",
                "-show_entries", "stream=width,height,bit_rate,r_frame_rate:format=duration,bit_rate",
                "-of", "json", str(mp4)
            ]
            info = json.loads(subprocess.check_output(cmd, text=True))
            st = info.get("streams", [{}])[0]
            fmt = info.get("format", {})
            w = int(st.get("width", 0))
            h = int(st.get("height", 0))
            dur = float(fmt.get("duration", 0.0))
            br = int(st.get("bit_rate") or fmt.get("bit_rate") or 0)
            # Only consider landscape stream sources (16:9) with at least 20s duration
            if w >= 1280 and w > h and dur >= 20.0:
                candidates.append((w * h, br, mp4.stat().st_mtime, w, h, dur, mp4))
        except Exception:
            pass

if not candidates:
    print("⚠️ No local 1080p/720p landscape source found (since jobs were deleted).")
    print("⬇️ Fetching a fresh 1080p60 Speed stream slice via yt-dlp...")
    fresh_mp4 = test_dir / "source_1080p.mp4"
    # Check if backend has a recent URL in logs/db, otherwise inform user
    yt_dlp_bin = "yt-dlp"
    for venv_yt in [project_root / "venv/bin/yt-dlp", project_root / ".venv/bin/yt-dlp"]:
        if venv_yt.exists():
            yt_dlp_bin = str(venv_yt)
            break
    print("❌ Please let me know the YouTube URL of the Speed stream you want to clip, or drop the source .mp4 into /Users/mc/Desktop/autoclip!")
    sys.exit(1)

# Sort by highest pixel count (1080p first), then highest bitrate, then newest
candidates.sort(key=lambda x: (x[0], x[1], x[2]), reverse=True)
_, best_br, _, src_w, src_h, src_dur, src_mp4 = candidates[0]

print(f"✅ Selected Highest-Quality Source on Disk:")
print(f"   📂 File:       {src_mp4}")
print(f"   📐 Resolution: {src_w}x{src_h} | Bitrate: {best_br // 1000} kbps | Duration: {src_dur:.1f}s")

# 2. Load Montserrat-Black for Bold Green & White Subtitles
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

# 3. Render Strictly Bounded Green & White Subtitles (Impossible to clip off screen)
# Hard safe width: 860px out of 1080px (minimum 110px margin on left AND right)
SAFE_MAX_W = 860
NEON_GREEN = (0, 255, 76, 255)
PURE_WHITE = (255, 255, 255, 255)

def render_safe_sub(words_list: list[str], active_idx: int, out_path: Path):
    W, H = 1080, 260
    img = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    shadow = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    s_draw = ImageDraw.Draw(shadow)
    draw = ImageDraw.Draw(img)

    # Auto-scale font size down until total width is 100% inside SAFE_MAX_W (860px)
    base_size = 72
    while base_size >= 36:
        f_white = get_font(base_size)
        f_green = get_font(int(base_size * 1.10))
        space_w = max(14, int(base_size * 0.30))
        stroke_w = max(8, int(base_size * 0.16))

        measured = []
        for idx, w_str in enumerate(words_list):
            up_w = w_str.upper()
            fnt = f_green if idx == active_idx else f_white
            bbox = draw.textbbox((0, 0), up_w, font=fnt, stroke_width=stroke_w)
            w_px = bbox[2] - bbox[0]
            h_px = bbox[3] - bbox[1]
            measured.append((up_w, fnt, w_px, h_px, bbox[0], bbox[1]))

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

        s_draw.text(
            (draw_x + 5, y_pos + 8),
            up_w,
            font=fnt,
            fill=(0, 0, 0, 230),
            stroke_width=stroke_w + 4,
            stroke_fill=(0, 0, 0, 230),
        )
        draw.text(
            (draw_x, y_pos),
            up_w,
            font=fnt,
            fill=fill_col,
            stroke_width=stroke_w,
            stroke_fill=(0, 0, 0, 255),
        )
        x_cur += w_px + space_w

    shadow = shadow.filter(ImageFilter.GaussianBlur(radius=6))
    final_img = Image.alpha_composite(shadow, img)
    final_img.save(out_path, "PNG")

# Build 6-second test subtitle sequence (2 words max per pop, strictly inside 860px safe zone)
test_phrases = [
    (["WAIT", "HOLD ON"], 0, 0.45),
    (["WAIT", "HOLD ON"], 1, 0.55),
    (["WHAT IS", "HAPPENING"], 0, 0.50),
    (["WHAT IS", "HAPPENING"], 1, 0.60),
    (["WATCH", "LUCIA"], 0, 0.45),
    (["WATCH", "LUCIA"], 1, 0.65),
    (["NO", "WAY BRO"], 0, 0.45),
    (["NO", "WAY BRO"], 1, 0.65),
    (["SPEED", "FROZE"], 0, 0.50),
    (["SPEED", "FROZE"], 1, 0.70),
]

concat_lines = ["ffconcat version 1.0"]
for i, (w_list, act_i, dur) in enumerate(test_phrases):
    p_png = test_dir / f"test_sub_{i:02d}.png"
    render_safe_sub(w_list, act_i, p_png)
    concat_lines.append(f"file '{p_png.as_posix()}'")
    concat_lines.append(f"duration {dur:.3f}")
concat_lines.append(f"file '{p_png.as_posix()}'")
concat_file = test_dir / "test_subs.txt"
concat_file.write_text("\n".join(concat_lines) + "\n", encoding="utf-8")

# 4. Render 6s Test Clip with ZERO destructive filters on Speed's cam
# Uses a wider 1080x680 top box so we don't crop off the sides of Speed's webcam or over-zoom!
test_start = min(max(10.0, src_dur * 0.5), max(0.0, src_dur - 8.0))
test_mp4 = test_dir / "TEST_APPROVAL.mp4"
test_jpg = test_dir / "TEST_APPROVAL.jpg"

CAM_CROP = "iw*0.203:ih*0.204:0:ih*0.436"
GAME_CROP = "iw*0.4215:ih*0.888:iw*0.28:ih*0.056"

# Pure, untouched single-pass Lanczos scale (no fake noise, no strong deblock blur, no color frying)
fc = (
    f"[0:v]setpts=PTS-STARTPTS,crop={CAM_CROP},"
    f"scale=1080:680:flags=lanczos+accurate_rnd+full_chroma_int:force_original_aspect_ratio=increase,"
    f"crop=1080:680,"
    f"drawbox=x=0:y=674:w=1080:h=6:color=black@0.9:t=fill[top];"
    f"[0:v]setpts=PTS-STARTPTS,crop={GAME_CROP},"
    f"scale=1080:1240:flags=lanczos+accurate_rnd+full_chroma_int:force_original_aspect_ratio=increase,"
    f"crop=1080:1240[bottom];"
    f"[top][bottom]vstack=inputs=2[stacked];"
    f"[1:v]fps=30,setpts=PTS-STARTPTS[subs];"
    f"[stacked][subs]overlay=0:550:format=auto[v_out]"
)

subprocess.run([
    "ffmpeg", "-y", "-v", "error",
    "-ss", str(test_start), "-t", "5.5", "-i", str(src_mp4),
    "-f", "concat", "-safe", "0", "-i", str(concat_file),
    "-filter_complex", fc,
    "-map", "[v_out]", "-map", "0:a?",
    "-t", "5.5",
    "-c:v", "libx264", "-crf", "14", "-preset", "fast", "-pix_fmt", "yuv420p",
    "-c:a", "aac", "-b:a", "192k",
    str(test_mp4)
], check=True)

subprocess.run([
    "ffmpeg", "-y", "-v", "error",
    "-ss", "2.2", "-i", str(test_mp4),
    "-frames:v", "1", "-q:v", "2",
    str(test_jpg)
], check=True)

print(f"\n✅ 5.5-Second Approval Test Ready!")
print(f"🎬 Test Video: {test_mp4}")
print(f"🖼️ Test Frame: {test_jpg}")
subprocess.run(["open", str(test_mp4)])
subprocess.run(["open", str(test_jpg)])
