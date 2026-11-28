import os, re, subprocess
from pathlib import Path

CAM_CROP = os.environ.get("CAM_CROP", "iw*0.203:ih*0.204:0:ih*0.436")
GAME_CROP = os.environ.get("GAME_CROP", "iw*0.4215:ih*0.888:iw*0.28:ih*0.056")
CAP_FONT = os.environ.get("CAP_FONT", "Arial")
CAP_SIZE = int(os.environ.get("CAP_SIZE", "74"))
CAP_MARGIN = int(os.environ.get("CAP_MARGIN", "260"))   # px from the frame bottom to the caption baseline
CAP_ACTIVE = os.environ.get("CAP_ACTIVE", "00FFFF")     # BBGGRR: 00FFFF yellow, 0000FF red, 00FF00 green
CAP_WORDS = int(os.environ.get("CAP_WORDS", "3"))

def ass_time(t):
    cs = int(round(max(t, 0.0) * 100))
    return f"{cs // 360000}:{cs // 6000 % 60:02d}:{cs // 100 % 60:02d}.{cs % 100:02d}"

def caption_ass(cues, start, end, path):
    act, white = f"&H{CAP_ACTIVE}&", "&HFFFFFF&"
    head = (
        "[Script Info]\nScriptType: v4.00+\nPlayResX: 1080\nPlayResY: 1920\nWrapStyle: 0\nScaledBorderAndShadow: yes\n\n"
        "[V4+ Styles]\n"
        "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding\n"
        f"Style: Cap,{CAP_FONT},{CAP_SIZE},&H00FFFFFF,&H00FFFFFF,&H00000000,&H80000000,-1,0,0,0,100,100,0,0,1,6,2,2,60,60,{CAP_MARGIN},1\n\n"
        "[Events]\nFormat: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n"
    )
    lines = []
    for s, e, text in cues:
        if e <= start or s >= end:
            continue
        s, e = max(s, start), min(e, end)
        words = [re.sub(r"[{}\\]", "", w).upper() for w in text.split()]
        words = [w for w in words if w]
        if not words or e <= s:
            continue
        step = (e - s) / len(words)
        for j in range(len(words)):
            g0 = j // CAP_WORDS * CAP_WORDS
            group = words[g0:g0 + CAP_WORDS]
            k = j - g0
            shown = " ".join(("{\\c" + act + "}" + w + "{\\c" + white + "}") if i == k else w
                             for i, w in enumerate(group))
            t0, t1 = s + j * step - start, s + (j + 1) * step - start
            lines.append(f"Dialogue: 0,{ass_time(t0)},{ass_time(t1)},Cap,,0,0,0,,{shown}")
    Path(path).write_text(head + "\n".join(lines) + "\n", encoding="utf-8")

def render(video, m, idx, outdir, cues, dry):
    slug = re.sub(r"[^a-z0-9]+", "-", str(m.get("title", "clip")).lower()).strip("-")[:40] or "clip"
    name = f"{idx:02d}_{slug}"
    ass = outdir / f"{name}.ass"
    caption_ass(cues, m["start"], m["end"], ass)
    fc = (
        "[0:v]split=2[cam][game];"
        f"[cam]crop={CAM_CROP},hqdn3d=1.5:1.5:4:4,scale=1080:640:force_original_aspect_ratio=increase:flags=lanczos,crop=1080:640,unsharp=5:5:0.7:5:5:0.0[top];"
        f"[game]crop={GAME_CROP},scale=1080:1280:flags=lanczos[bottom];"
        "[top][bottom]vstack=inputs=2,drawbox=x=0:y=636:w=1080:h=8:color=black@0.85:t=fill[stack];"
        f"[stack]ass=filename={ass.name}[out]"
    )
    cmd = ["ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
           "-ss", f"{m['start']:.3f}", "-t", f"{m['end'] - m['start']:.3f}", "-i", str(video.resolve()),
           "-filter_complex", fc, "-map", "[out]", "-map", "0:a?", "-r", "30",
           "-c:v", "h264_videotoolbox", "-b:v", "10M", "-pix_fmt", "yuv420p",
           "-c:a", "aac", "-b:a", "160k", "-movflags", "+faststart", f"{name}.mp4"]
    if dry:
        print(" ".join(f'"{c}"' if " " in c or ";" in c else c for c in cmd))
        return
    subprocess.run(cmd, cwd=outdir, check=True)
    print(f"  wrote {outdir / (name + '.mp4')}")

# --- layout v3: full-bleed game + native-size cam overlay ---
CAM_SCALE = float(os.environ.get("CAM_SCALE", "1.0"))   # 1.0 = original pixels
CAM_BORDER = int(os.environ.get("CAM_BORDER", "4"))
CAM_X = os.environ.get("CAM_X", "30")
CAM_Y = os.environ.get("CAM_Y", "150")
GAME_CX = os.environ.get("GAME_CX", "0.45")             # 0 = far left of the game, 1 = far right

def render(video, m, idx, outdir, cues, dry):
    slug = re.sub(r"[^a-z0-9]+", "-", str(m.get("title", "clip")).lower()).strip("-")[:40] or "clip"
    name = f"{idx:02d}_{slug}"
    ass = outdir / f"{name}.ass"
    caption_ass(cues, m["start"], m["end"], ass)
    b = CAM_BORDER
    fc = (
        "[0:v]split=2[camsrc][gamesrc];"
        f"[camsrc]crop={CAM_CROP},hqdn3d=1.2:1.2:3:3,scale=iw*{CAM_SCALE}:ih*{CAM_SCALE}:flags=lanczos,"
        f"pad=iw+{2*b}:ih+{2*b}:{b}:{b}:color=white[cam];"
        f"[gamesrc]crop=w='trunc(ih*9/16/2)*2':h=ih:x='(iw-ow)*{GAME_CX}':y=0,scale=1080:1920:flags=lanczos[game];"
        f"[game][cam]overlay={CAM_X}:{CAM_Y}[stack];"
        f"[stack]ass=filename={ass.name}[out]"
    )
    cmd = ["ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
           "-ss", f"{m['start']:.3f}", "-t", f"{m['end'] - m['start']:.3f}", "-i", str(video.resolve()),
           "-filter_complex", fc, "-map", "[out]", "-map", "0:a?", "-r", "30",
           "-c:v", "h264_videotoolbox", "-b:v", "10M", "-pix_fmt", "yuv420p",
           "-c:a", "aac", "-b:a", "160k", "-movflags", "+faststart", f"{name}.mp4"]
    if dry:
        print(" ".join(f'"{c}"' if " " in c or ";" in c else c for c in cmd))
        return
    subprocess.run(cmd, cwd=outdir, check=True)
    print(f"  wrote {outdir / (name + '.mp4')}")
