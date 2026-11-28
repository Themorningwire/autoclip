#!/usr/bin/env python3
"""render_edl.py - render a 1080x1920 Short from a source stream window + EDL.

  python3 render_edl.py --src stream.mp4 --start 1234.5 --edl edl.json --words words.json \
      --hook "SPEED GETS ROBBED" --out short.mp4 [--bgm bgm.mp3] [--enc h264_videotoolbox]

words.json / edl.json times are CLIP-relative (0 = --start in the source).
Pieces: per-segment layout render -> concat -> ASS captions (keyword colours, pop-in,
event captions, stickers, watermark) + SFX + loudnorm -> contact sheet + dead-footage QA.
"""
import argparse, json, os, re, subprocess, sys, tempfile

CAM_CROP = (0.203, 0.204, 0.0, 0.436)      # w, h, x, y as fractions of source
GAME_CROP = (0.4215, 0.888, 0.28, 0.056)
W, H, FPS = 1080, 1920, 30
LIME, LIME_HI = "&H2BF08C&", "&HD8FFE8&"
COL = {"money": "&H40FF40&", "danger": "&H3030FF&", "place": "&H00E5FF&", "name": "&HFFB040&",
       "active": LIME_HI, "white": LIME}
DANGER = {"kill", "killed", "shot", "shoot", "police", "cops", "cop", "die", "died", "dead",
          "crash", "crashed", "bomb", "gun", "arrested", "wanted", "explode", "exploded"}
FONTS_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fonts")
SEAM_Y, LOW_Y, FOLLOW_Y = 600, 1450, 1050   # caption baseline per layout


def run(cmd, **kw):
    r = subprocess.run(cmd, capture_output=True, text=True, **kw)
    if r.returncode:
        sys.exit("FFMPEG FAILED:\n" + " ".join(cmd) + "\n" + r.stderr[-1800:])
    return r


def crop_expr(frac, z=1.0):
    w, h, x, y = frac
    cw, ch = f"iw*{w/z:.5f}", f"ih*{h/z:.5f}"
    cx = f"iw*{x + w*(1-1/z)/2:.5f}"
    cy = f"ih*{y + h*(1-1/z)/2:.5f}"
    return f"crop={cw}:{ch}:{cx}:{cy}"


def fill(w, h):  # scale to cover then crop
    return f"scale={w}:{h}:force_original_aspect_ratio=increase:flags=lanczos,crop={w}:{h}"


def _stream_graph(layout, z):
    cam = f"{crop_expr(CAM_CROP, z)},{fill(1080, 640)},unsharp=5:5:0.9"
    if layout == "split":
        return (f"[0:v]split=2[a][b];[a]{cam}[c];"
                f"[b]{crop_expr(GAME_CROP)},{fill(1080, 1280)}[g];[c][g]vstack=2[v]")
    if layout == "game_full":
        return f"[0:v]{crop_expr(GAME_CROP, z)},{fill(W, H)},unsharp=5:5:0.5[v]"
    # cam_full: blurred game as backdrop, cam at native aspect centred, big and sharpened
    return (f"[0:v]split=2[a][b];"
            f"[a]{crop_expr(GAME_CROP)},{fill(W, H)},boxblur=28:3,eq=brightness=-0.12[bg];"
            f"[b]{crop_expr(CAM_CROP, z)},scale={W}:-2:flags=lanczos,unsharp=5:5:1.0[fg];"
            f"[bg][fg]overlay=(W-w)/2:(H-h)/2[v]")


SRC_WH = (1920, 1080)


def pw_expr(pts, lo, hi):
    """piecewise-linear x(t) through [(t, x_px)] clamped to [lo, hi] - a gliding crop."""
    pts = [(t, min(hi, max(lo, x))) for t, x in pts]
    if len(pts) == 1:
        return f"{pts[0][1]:.1f}"
    e = f"{pts[-1][1]:.1f}"
    for (t0, x0), (t1, x1) in reversed(list(zip(pts, pts[1:]))):
        e = f"if(lt(t,{t1:.2f}),{x0:.1f}+({x1 - x0:.1f})*(t-{t0:.2f})/{max(t1 - t0, 0.01):.2f},{e})"
    return e


def follow_dims(seg, safe):
    """9:16 window that tracks the speaker inside the overlay-free band -> (cw, ch, y, x_expr)"""
    iw, ih = SRC_WH
    ymin, ymax, xmax = safe["ymin"] * ih, safe["ymax"] * ih, safe["xmax"] * iw
    z = seg.get("zoom", 1.0)
    chh = int((ymax - ymin) / z) // 2 * 2
    cw = int(chh * 9 / 16) // 2 * 2
    if cw > xmax:
        cw = int(xmax) // 2 * 2; chh = int(cw * 16 / 9) // 2 * 2
    cy = seg.get("cy", 0.4) * ih
    y = min(max(cy - 0.38 * chh, ymin), ymax - chh)
    pts = [(t, c * iw - cw / 2) for t, c in seg["path"]] if seg.get("path") else [(0, seg.get("cx", 0.5) * iw - cw / 2)]
    return cw, chh, y, pw_expr(pts, 0, xmax - cw)


def layout_graph(seg, safe, native=False):
    lay, z = seg["layout"], seg.get("zoom", 1.0)
    if lay in ("split", "cam_full", "game_full"):
        return _stream_graph(lay, z)
    iw, ih = SRC_WH
    ymin, ymax, xmax = safe["ymin"] * ih, safe["ymax"] * ih, safe["xmax"] * iw
    if lay == "wide":
        band = f"crop={int(xmax)//2*2}:{int(ymax - ymin)//2*2}:0:{int(ymin)}"
        return (f"[0:v]split=2[a][b];[a]{band},{fill(W, H)},boxblur=28:3,eq=brightness=-0.15[bg];"
                f"[b]{band},scale={W}:-2:flags=lanczos[fg];[bg][fg]overlay=(W-w)/2:(H-h)/2[v]")
    cw, chh, y, xe = follow_dims(seg, safe)
    if native:
        return f"[0:v]crop={cw}:{chh}:x='{xe}':y={y:.0f}[v]"
    return (f"[0:v]crop={cw}:{chh}:x='{xe}':y={y:.0f},scale={W}:{H}:flags=lanczos,unsharp=5:5:0.6[v]")


SAFE_BAND = {"ymin": 0.0, "ymax": 1.0, "xmax": 1.0}


def upscale_segment(a, s, i, d, post, tmp, out):
    """crop at native res -> Real-ESRGAN -> lanczos to 1080x1920. Returns False to fall back to the normal path."""
    fin, fout = os.path.join(tmp, f"u{i}in"), os.path.join(tmp, f"u{i}out")
    os.makedirs(fin); os.makedirs(fout)
    g = layout_graph(s, SAFE_BAND, native=True)
    r = subprocess.run(["ffmpeg", "-y", "-v", "error", "-ss", f"{a.start + s['start']:.3f}", "-t", f"{d + 0.2:.3f}",
                        "-i", a.src, "-filter_complex", g, "-map", "[v]", "-r", str(FPS), "-frames:v", str(s["nf"]),
                        os.path.join(fin, "%05d.png")], capture_output=True, text=True)
    if r.returncode:
        print("[upscale] frame export failed, using normal path", file=sys.stderr); return False
    r = subprocess.run([a.upscale, "-i", fin, "-o", fout, "-m", os.path.join(os.path.dirname(os.path.abspath(a.upscale)), "models"), "-n", "realesr-animevideov3", "-s", "2", "-f", "png"],
                       capture_output=True, text=True)
    if r.returncode or not os.listdir(fout):
        print("[upscale] Real-ESRGAN failed, using normal path:", r.stderr[-300:], file=sys.stderr); return False
    g2 = f"[0:v]scale={W}:{H}:flags=lanczos,unsharp=5:5:0.35[v0];[v0]{post}[v]"
    run(["ffmpeg", "-y", "-v", "error", "-framerate", str(FPS), "-i", os.path.join(fout, "%05d.png"),
         "-filter_complex", g2, "-map", "[v]", "-an", "-frames:v", str(s["nf"]), "-c:v", "libx264",
         "-preset", "veryfast", "-crf", "16", "-pix_fmt", "yuv420p", out])
    return True


def render_segments(a, segs, tmp):
    files, up_used = [], 0.0
    for i, s in enumerate(segs):
        d = s["end"] - s["start"]
        post = f"fps={FPS},format=yuv420p"
        if s["transition"] == "flash":
            post += ",fade=t=in:st=0:d=0.07:color=white,rgbashift=rh=-18:bh=18:enable='lt(t,0.2)'" if a.style == "pro" else ",fade=t=in:st=0:d=0.12:color=white"
        out = os.path.join(tmp, f"seg{i:02d}.mp4")
        if a.upscale and s["layout"] == "follow" and up_used + d <= a.up_max and W / follow_dims(s, SAFE_BAND)[0] >= 1.25:
            if upscale_segment(a, s, i, d, post, tmp, out):
                up_used += d; files.append(out); continue
        g = layout_graph(s, SAFE_BAND).replace("[v]", "[v0]") + f";[v0]{post}[v]"
        run(["ffmpeg", "-y", "-v", "error", "-ss", f"{a.start + s['start']:.3f}", "-t", f"{d + 0.2:.3f}",
             "-i", a.src, "-filter_complex", g, "-map", "[v]", "-an", "-frames:v", str(s["nf"]), "-c:v", "libx264", "-preset", "veryfast",
             "-crf", "16", "-pix_fmt", "yuv420p", out])
        files.append(out)
    if up_used:
        print(f"[upscale] {up_used:.1f}s of footage upscaled", file=sys.stderr)
    lst = os.path.join(tmp, "list.txt")
    open(lst, "w").write("".join(f"file '{f}'\n" for f in files))
    cat = os.path.join(tmp, "cat.mp4")
    run(["ffmpeg", "-y", "-v", "error", "-f", "concat", "-safe", "0", "-i", lst, "-c", "copy", cat])
    return cat


# ---------- timeline mapping ----------
def snap_segments(segs):
    """Put every cut on the 30 fps grid and give each segment an exact frame count, so video, audio and
    captions all share one timeline (un-snapped cuts made the video drift ~20 ms per cut)."""
    prev = 0
    for s in segs:
        ef = max(round(s["end"] * FPS), prev + 1)
        s["start"], s["end"], s["nf"] = prev / FPS, ef / FPS, ef - prev
        prev = ef
    return segs


def build_map(segs):
    out, t = [], 0.0
    for s in segs:
        d = s["end"] - s["start"]
        out.append((s["start"], s["end"], t, s["layout"]))
        t += d
    return out, t


def to_out(tm, t):
    for s, e, o, lay in tm:
        if s <= t < e:
            return o + (t - s), lay
    return None, None


# ---------- ASS ----------
def ts(t):
    t = max(0, t)
    return f"{int(t//3600)}:{int(t%3600//60):02d}:{t%60:05.2f}"


def norm(w):
    return re.sub(r"\W", "", w).lower()


def classify(word, kwmap):
    n = norm(word)
    if "$" in word or n in kwmap and kwmap[n] == "money":
        return "money"
    if n in kwmap:
        return kwmap[n]
    if n in DANGER:
        return "danger"
    if re.fullmatch(r"\d{3,}", n):
        return "money"
    return None


def esc(s):
    return s.replace("{", "(").replace("}", ")").replace("\\", "")


def build_ass(words, edl, tm, total, hook, watermark, skip_events=False):
    kw = {k["word"]: k["cls"] for k in edl.get("keywords", [])}
    L = [f"""[Script Info]
ScriptType: v4.00+
PlayResX: {W}
PlayResY: {H}
WrapStyle: 2

[V4+ Styles]
Format: Name,Fontname,Fontsize,PrimaryColour,SecondaryColour,OutlineColour,BackColour,Bold,Italic,Underline,StrikeOut,ScaleX,ScaleY,Spacing,Angle,BorderStyle,Outline,Shadow,Alignment,MarginL,MarginR,MarginV,Encoding
Style: Cap,Poppins,70,&H00FFFFFF,&H000000FF,&H00101010,&H80000000,-1,-1,0,0,100,100,2,0,1,3,3,2,40,40,0,1
Style: Event,Impact,104,&H00FFFFFF,&H000000FF,&H00000000,&H80000000,0,0,0,0,100,100,0,0,1,7,3,5,40,40,0,1
Style: Sticker,Impact,120,&H0000E5FF,&H000000FF,&H00000000,&H80000000,0,0,0,0,100,100,0,0,1,7,3,5,40,40,0,1
Style: Hook,Impact,58,&H00000000,&H000000FF,&H00FFFFFF,&H00FFFFFF,0,0,0,0,100,100,0,0,3,16,0,5,60,60,0,1
Style: WM,Arial,34,&H00FFFFFF,&H000000FF,&H00000000,&H00000000,1,0,0,0,100,100,0,0,1,2,0,9,0,30,40,1

[Events]
Format: Layer,Start,End,Style,Name,MarginL,MarginR,MarginV,Effect,Text"""]

    def ev(a, b, style, text, layer=0):
        L.append(f"Dialogue: {layer},{ts(a)},{ts(b)},{style},,0,0,0,,{text}")

    # hook box at the seam for 2.8s
    if hook:
        ev(0.0, min(2.8, total), "Hook",
           "{\\pos(540,640)\\fad(0,200)}" + esc(hook.upper()), layer=2)
    # word-synced captions. Gemini "styles" spans give per-phrase colour + quote marks;
    # phrases break at span edges, 4-word phrases stack on two lines.
    STY = {"lime": LIME, "yellow": "&H00E5FF&", "red": "&H3030FF&", "white": "&HFFFFFF&"}
    sm = {}
    for sid, st in enumerate(edl.get("styles", [])):
        for wi in range(st["from"], st["to"] + 1):
            q = bool(st.get("quote"))
            sm[wi] = (sid, STY.get(st.get("color"), LIME), q and wi == st["from"], q and wi == st["to"])
    mapped = []
    for wi, w in enumerate(words):
        o, lay = to_out(tm, w["start"])
        if o is not None:
            mapped.append({"i": wi, "word": esc(w["word"].upper().strip(".,!?;:\"")), "raw": w["word"], "o": o,
                           "lay": lay, "e": min(total, o + max(0.12, w["end"] - w["start"]))})
    phrases, cur_ph = [], []
    for m in mapped:
        if cur_ph:
            pv = cur_ph[-1]
            sid_m, sid_p = sm.get(m["i"], (None,))[0], sm.get(pv["i"], (None,))[0]
            lim = 4 if sid_m is not None else 3
            if len(cur_ph) >= lim or sid_m != sid_p or m["o"] - pv["e"] > 0.9 or pv["raw"].rstrip()[-1:] in ".?!":
                phrases.append(cur_ph); cur_ph = []
        cur_ph.append(m)
    if cur_ph:
        phrases.append(cur_ph)
    for ph in phrases:
        for k, cur in enumerate(ph):
            start = cur["o"]
            end = ph[k + 1]["o"] if k + 1 < len(ph) else max(cur["e"], start + 0.25)
            end = min(max(end, start + 0.08), start + 0.8)           # never let a word hang on screen
            y = SEAM_Y if cur["lay"] == "split" else FOLLOW_Y if cur["lay"] in ("follow", "wide") else LOW_Y
            parts, plain, gcol = [], "", None
            for j, wd in enumerate(ph):
                st = sm.get(wd["i"])
                cls = classify(wd["raw"], kw)
                col = st[1] if st else COL[cls] if cls else (COL["active"] if j == k else COL["white"])
                gcol = gcol or col
                txt = ('"' if st and st[2] else "") + wd["word"] + ('"' if st and st[3] else "")
                sep = "" if j == 0 else ("\\N" if len(ph) == 4 and j == 2 else " ")
                plain += sep + txt
                tag = f"{{\\c{col}\\fscx85\\fscy85\\t(0,90,\\fscx118\\fscy118)}}" if j == k else f"{{\\c{col}}}"
                parts.append(sep + tag + txt + "{\\r}")
            longest = max(len(x) for x in plain.split("\\N"))
            fs = max(46, min(72, int(980 / (max(longest, 1) * 0.66))))
            ev(start, end, "Cap", f"{{\\pos(540,{y})\\fs{fs}\\blur14\\bord12\\3c{gcol}\\1a&HFF&\\3a&H78&}}" + plain, layer=0)
            ev(start, end, "Cap", f"{{\\pos(540,{y})\\fs{fs}}}" + "".join(parts), layer=1)
    for e in ([] if skip_events else edl.get("events", [])):
        o, _ = to_out(tm, e["t"])
        if o is None:
            continue
        col = COL["money"] if "$" in e["text"] else COL["danger"]
        ev(o, min(total, o + e["dur"]), "Event",
           f"{{\\pos(540,430)\\c{col}\\fscx60\\fscy60\\t(0,110,\\fscx112\\fscy112)\\t(110,190,\\fscx100\\fscy100)\\fad(0,160)}}"
           + esc(e["text"]), layer=1)
    for s in edl.get("stickers", []):
        o, _ = to_out(tm, s["t"])
        if o is None or s.get("emoji") or not s.get("text"):
            continue
        ev(o, min(total, o + 0.9), "Sticker",
           "{\\pos(820,980)\\frz-10\\fscx50\\fscy50\\t(0,100,\\fscx115\\fscy115)\\t(100,170,\\fscx100\\fscy100)\\fad(0,120)}"
           + esc(s["text"]), layer=1)
    if watermark:
        ev(0, total, "WM", "{\\alpha&H70&}" + esc(watermark), layer=3)
    return "\n".join(L) + "\n"


# ---------- pro style: 3D title cards + grade ----------
GRADE = ("eq=contrast=1.16:saturation=0.92:gamma=0.96,colorbalance=rs=-0.04:bs=0.06:rm=-0.02:bm=0.04,"
         "unsharp=5:5:0.55,vignette=PI/5.5")
FONTS = ["/System/Library/Fonts/Supplemental/Impact.ttf", "/Library/Fonts/Impact.ttf",
         "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"]
TINT = {"money": ((140, 255, 140), (20, 130, 40)), "danger": ((255, 120, 110), (150, 10, 10)),
        None: ((255, 255, 255), (60, 110, 200))}


def title_png(text, cls, path, maxw=960):
    from PIL import Image, ImageDraw, ImageFont, ImageChops
    fp = next(f for f in FONTS if os.path.exists(f))
    words, size = text.split(), 150
    def wrap(sz):
        f = ImageFont.truetype(fp, sz)
        lines, cur = [], ""
        for w in words:
            t = (cur + " " + w).strip()
            if f.getlength(t) <= maxw or not cur:
                cur = t
            else:
                lines.append(cur); cur = w
        lines.append(cur)
        return f, lines
    f, lines = wrap(size)
    while (max(f.getlength(l) for l in lines) > maxw or len(lines) > 2) and size > 50:
        size -= 6; f, lines = wrap(size)
    lh = int(size * 1.05)
    cw, ch = 1080, lh * len(lines) + 80
    top, side = TINT.get(cls, TINT[None])
    def mask(dx=0, dy=0, stroke=0):
        m = Image.new("L", (cw, ch), 0); d = ImageDraw.Draw(m)
        for i, l in enumerate(lines):
            d.text(((cw - f.getlength(l)) / 2 + dx, 30 + i * lh + dy), l, font=f, fill=255,
                   stroke_width=stroke, stroke_fill=255)
        return m
    img = Image.new("RGBA", (cw, ch), (0, 0, 0, 0))
    for i in range(18, 0, -1):                       # extrusion (the "3D" depth)
        shade = tuple(int(c * (0.35 + 0.65 * i / 18)) for c in side)
        img.paste(Image.new("RGBA", (cw, ch), shade + (255,)), (0, 0), mask(i * 0.8, i, 7))
    img.paste(Image.new("RGBA", (cw, ch), (0, 0, 0, 255)), (0, 0), mask(0, 0, 8))   # black outline
    for dx, col in ((-5, (255, 40, 40)), (5, (40, 220, 255))):                      # RGB-split edge
        img.paste(Image.new("RGBA", (cw, ch), col + (170,)), (0, 0), mask(dx, 0, 0))
    grad = Image.new("RGBA", (cw, ch))
    gd = ImageDraw.Draw(grad)
    for y in range(ch):
        k = min(1, max(0, (y - 20) / (ch - 40)))
        gd.line([(0, y), (cw, y)], fill=tuple(int(top[j] * (1 - 0.15 * k)) for j in range(3)) + (255,))
    img.paste(grad, (0, 0), mask())
    img.save(path)


# ---------- emoji stickers (Twemoji, CC-BY 4.0, downloaded once into ./stickers) ----------
EMOJI = {"laugh": "1f602", "skull": "1f480", "fire": "1f525", "cry": "1f62d", "mindblown": "1f92f", "shock": "1f631",
         "eyes": "1f440", "hundred": "1f4af", "heart_eyes": "1f60d", "money": "1f911", "siren": "1f6a8",
         "flushed": "1f633", "pray": "1f64f", "wow": "1f62e", "clown": "1f921", "trophy": "1f3c6", "goat": "1f410"}


def ensure_emoji(name):
    code = EMOJI.get(name)
    if not code:
        return None
    d = os.path.join(os.path.dirname(os.path.abspath(__file__)), "stickers")
    os.makedirs(d, exist_ok=True)
    big = os.path.join(d, f"{code}_256.png")
    if os.path.exists(big):
        return big
    raw = os.path.join(d, f"{code}.png")
    try:
        if not os.path.exists(raw):
            import urllib.request
            urllib.request.urlretrieve(f"https://raw.githubusercontent.com/jdecked/twemoji/main/assets/72x72/{code}.png", raw)
        from PIL import Image
        Image.open(raw).convert("RGBA").resize((256, 256), Image.LANCZOS).save(big)
        return big
    except Exception as e:
        print(f"[emoji] could not fetch {name}: {e}", file=sys.stderr)
        return None


# ---------- audio helpers ----------
def make_sfx(tmp):
    wh = os.path.join(tmp, "whoosh.wav")
    run(["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", "anoisesrc=d=0.3:c=pink:a=0.6",
         "-af", "highpass=f=700,lowpass=f=7000,afade=t=in:d=0.13,afade=t=out:st=0.13:d=0.17,volume=0.7", wh])
    hit = os.path.join(tmp, "hit.wav")
    run(["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i",
         "aevalsrc=0.9*sin(2*PI*65*t)*exp(-11*t):d=0.4:s=48000", hit])
    return wh, hit


def find_drop(path):
    """time (s) of the biggest energy rise in the first 90 s of a track = its 'drop'"""
    import numpy as np
    raw = subprocess.run(["ffmpeg", "-v", "error", "-t", "90", "-i", path, "-vn", "-ac", "1", "-ar", "8000",
                          "-f", "s16le", "-"], capture_output=True).stdout
    x = np.frombuffer(raw, np.int16).astype(np.float32)
    n = 800
    k = len(x) // n
    w = 20
    if k < 3 * w:
        return 0.0
    e = np.sqrt(np.mean(x[: k * n].reshape(k, n) ** 2, axis=1))
    c = np.concatenate([[0.0], np.cumsum(e)])
    i = np.arange(w, k - w)
    score = (c[i + w] - c[i]) / w - (c[i] - c[i - w]) / w
    return float(i[int(np.argmax(score))] * 0.1)


def pick_bgm(a, edl):
    if a.bgm:
        return a.bgm
    if a.bgm_dir and os.path.isdir(a.bgm_dir):
        import random
        files = [os.path.join(a.bgm_dir, f) for f in sorted(os.listdir(a.bgm_dir))
                 if f.lower().endswith((".mp3", ".wav", ".m4a", ".ogg", ".flac"))]
        mood = (edl.get("mood") or "").lower()
        pool = [f for f in files if mood and mood in os.path.basename(f).lower()] or files
        if pool:
            return random.choice(pool)
    return ""


def build_audio(a, edl, tm, total, tmp, sfx):
    segs_ = edl["segments"]
    inputs = ["-ss", f"{a.start:.3f}", "-t", f"{segs_[-1]['end']:.3f}", "-i", a.src]
    for f, _, _ in sfx:
        inputs += ["-i", f]
    bgm = pick_bgm(a, edl)
    bgm_idx = None
    delay_ms = 0
    if bgm:
        peak_o = to_out(tm, edl.get("peak", total * 0.6))[0]
        peak_o = total * 0.6 if peak_o is None else peak_o
        off = find_drop(bgm) - peak_o           # land the track's drop on the climax
        print(f"[music] {os.path.basename(bgm)}  drop at {find_drop(bgm):.1f}s -> aligned to {peak_o:.1f}s", file=sys.stderr)
        bgm_idx = 1 + len(sfx)
        inputs += ["-stream_loop", "-1"] + (["-ss", f"{off:.2f}"] if off > 0 else []) + ["-i", bgm]
        delay_ms = int(-off * 1000) if off < 0 else 0
    fc = [f"[0:a]aresample=48000,asplit={len(segs_)}" + "".join(f"[r{k}]" for k in range(len(segs_)))]
    for k, sg in enumerate(segs_):
        fc.append(f"[r{k}]atrim={sg['start']:.4f}:{sg['end']:.4f},asetpts=PTS-STARTPTS[q{k}]")
    fc.append("".join(f"[q{k}]" for k in range(len(segs_))) + f"concat=n={len(segs_)}:v=0:a=1[voice]")
    labels = []
    if bgm_idx is not None:
        fc.append("[voice]asplit=2[v1][v2]")
        fc.append(f"[{bgm_idx}:a]aresample=48000,volume=0.55,adelay={delay_ms}|{delay_ms},atrim=0:{total:.3f},asetpts=PTS-STARTPTS[bg]")
        fc.append("[bg][v2]sidechaincompress=threshold=0.03:ratio=10:attack=15:release=350[bgd]")
        labels += ["[v1]", "[bgd]"]
    else:
        labels += ["[voice]"]
    for i, (_, o, vol) in enumerate(sfx):
        ms = int(o * 1000)
        fc.append(f"[{i+1}:a]adelay={ms}|{ms},volume={vol}[s{i}]")
        labels.append(f"[s{i}]")
    fc.append("".join(labels) + f"amix=inputs={len(labels)}:duration=first:normalize=0,alimiter=limit=0.9[mix]")
    mix = os.path.join(tmp, "mix.wav")
    run(["ffmpeg", "-y", "-v", "error", *inputs, "-filter_complex", ";".join(fc), "-map", "[mix]", "-t", f"{total:.3f}",
         "-ac", "2", "-ar", "48000", mix])
    # two-pass, linear loudnorm: hits -14 LUFS without the pumping a one-pass run can cause
    r = subprocess.run(["ffmpeg", "-v", "info", "-i", mix, "-af", "loudnorm=I=-14:TP=-1.5:LRA=11:print_format=json",
                        "-f", "null", "-"], capture_output=True, text=True)
    m = re.search(r'\{[^{}]*"input_i"[^{}]*\}', r.stderr, re.S)
    norm = os.path.join(tmp, "norm.wav")
    try:
        j = json.loads(m.group(0))
        af = (f"loudnorm=I=-14:TP=-1.5:LRA=11:measured_I={j['input_i']}:measured_TP={j['input_tp']}:"
              f"measured_LRA={j['input_lra']}:measured_thresh={j['input_thresh']}:offset={j['target_offset']}:linear=true")
    except Exception:
        af = "loudnorm=I=-14:TP=-1.5:LRA=11"
    run(["ffmpeg", "-y", "-v", "error", "-i", mix, "-af", af, "-ar", "48000", norm])
    return norm


def final_pass(a, cat, ass, tm, edl, total, tmp, titles=(), emojis=()):
    wh, hit = make_sfx(tmp)
    sfx = []  # (file, out_time, vol)
    for seg, (_, _, o, _) in zip(edl["segments"], tm):
        if seg["transition"] == "flash":
            sfx.append((wh, max(0, o - 0.05), 0.35))
    for e in edl.get("events", []):
        o, _ = to_out(tm, e["t"])
        if o is not None:
            sfx.append((hit, o, 0.5))
    norm = build_audio(a, edl, tm, total, tmp, sfx)
    inputs = ["-i", cat, "-i", norm]
    base = (GRADE + ",") if a.style == "pro" else ""
    n_in = 2
    for png, _, _ in titles:
        inputs += ["-loop", "1", "-framerate", str(FPS), "-t", f"{total:.2f}", "-i", png]
    for png, _, _ in emojis:
        inputs += ["-loop", "1", "-framerate", str(FPS), "-t", f"{total:.2f}", "-i", png]
    fc = [f"[0:v]{base}ass='{ass.replace(':', chr(92) + ':')}':fontsdir='{FONTS_DIR.replace(':', chr(92) + ':')}'[v1]"]
    last = "v1"
    for i, (_, o, d) in enumerate(titles):
        idx = n_in + i
        fc.append(f"[{idx}:v]format=rgba,fade=t=in:st={o:.2f}:d=0.10:alpha=1,fade=t=out:st={o+d-0.15:.2f}:d=0.15:alpha=1[t{i}]")
        fc.append(f"[{last}][t{i}]overlay=0:H*0.14:enable='between(t,{o:.2f},{o+d:.2f})'[v{i+2}]")
        last = f"v{i+2}"
    for j, (png, o, d) in enumerate(emojis):
        idx = n_in + len(titles) + j
        fc.append(f"[{idx}:v]format=rgba,fade=t=in:st={o:.2f}:d=0.08:alpha=1,fade=t=out:st={o+d-0.12:.2f}:d=0.12:alpha=1,"
                  f"scale=w='max(40,230*(0.55+0.45*min(1,(t-{o:.2f})/0.12)))':h=-1:eval=frame[e{j}]")
        fc.append(f"[{last}][e{j}]overlay=x=W-w-60:y=H*0.30:enable='between(t,{o:.2f},{o+d:.2f})'[w{j}]")
        last = f"w{j}"
    fc.append(f"[{last}]null[v]")
    enc = ["-c:v", "libx264", "-preset", "medium", "-crf", "17"] if a.enc == "libx264" else \
          ["-c:v", a.enc, "-b:v", "8M"]
    run(["ffmpeg", "-y", "-v", "error", *inputs, "-filter_complex", ";".join(fc), "-map", "[v]", "-map", "1:a",
         *enc, "-pix_fmt", "yuv420p", "-r", str(FPS), "-c:a", "aac", "-b:a", "192k", "-t", f"{total:.3f}",
         "-movflags", "+faststart", a.out])


def qa_dead(a, dur):
    """Flag frozen / black game footage in the source window."""
    gc = crop_expr(GAME_CROP)
    r = subprocess.run(["ffmpeg", "-v", "info", "-ss", f"{a.start:.2f}", "-t", f"{dur:.2f}", "-i", a.src,
                        "-vf", f"{gc},scale=320:-2,freezedetect=n=0.003:d=2,blackdetect=d=1:pix_th=0.12",
                        "-an", "-f", "null", "-"], capture_output=True, text=True)
    frozen = sum(float(x) for x in re.findall(r"freeze_duration: ([\d.]+)", r.stderr))
    black = sum(float(x) for x in re.findall(r"black_duration:([\d.]+)", r.stderr))
    bad = (frozen + black) / max(dur, 1)
    return {"frozen_s": round(frozen, 1), "black_s": round(black, 1), "dead_ratio": round(bad, 2),
            "ok": bad < 0.5}


def contact_sheet(video, out_jpg):
    run(["ffmpeg", "-y", "-v", "error", "-i", video, "-vf",
         "fps=1/2.5,scale=270:480,tile=8x1", "-frames:v", "1", "-q:v", "3", out_jpg])


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--src", required=True)
    ap.add_argument("--start", type=float, default=0.0)
    ap.add_argument("--edl", required=True)
    ap.add_argument("--words", required=True)
    ap.add_argument("--hook", default="")
    ap.add_argument("--watermark", default="@ishowgta6k")
    ap.add_argument("--bgm", default="", help="one music file")
    ap.add_argument("--bgm-dir", default="", help="folder of royalty-free tracks; name them hype_*.mp3, wholesome_*.mp3 ...")
    ap.add_argument("--enc", default=os.environ.get("AUTOCLIP_ENC", "libx264"),
                    help="libx264 (default) or h264_videotoolbox on your Mac")
    ap.add_argument("--style", default="pro", choices=["pro", "basic"])
    ap.add_argument("--upscale", default="", help="path to realesrgan-ncnn-vulkan; used on zoomed follow-crops only")
    ap.add_argument("--up-model", default="realesr-animevideov3")
    ap.add_argument("--up-scale", type=int, default=2, choices=[2, 3, 4])
    ap.add_argument("--up-max", type=float, default=10.0, help="max seconds of footage to upscale per short")
    ap.add_argument("--out", required=True)
    a = ap.parse_args()

    edl = json.load(open(a.edl))
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    from edit_plan import load_words
    words = load_words(a.words)
    global SRC_WH, SAFE_BAND
    SRC_WH = tuple(int(x) for x in subprocess.run(
        ["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries", "stream=width,height", "-of", "csv=p=0",
         a.src], capture_output=True, text=True).stdout.strip().split(","))
    SAFE_BAND = edl.get("safe") or SAFE_BAND
    segs = snap_segments(edl["segments"])
    tm, total = build_map(segs)
    qa = qa_dead(a, edl.get("duration", segs[-1]["end"])) if any(sg["layout"] in ("split", "game_full", "cam_full") for sg in segs) else {"ok": True, "note": "qa skipped (non-stream)"}
    if not qa["ok"]:
        print(f"[QA] WARNING dead footage: {qa}", file=sys.stderr)
    with tempfile.TemporaryDirectory() as tmp:
        cat = render_segments(a, segs, tmp)
        ass = os.path.join(tmp, "caps.ass")
        titles = []
        if a.style == "pro":
            for i, e in enumerate(edl.get("events", [])):
                o, _ = to_out(tm, e["t"])
                if o is not None:
                    png = os.path.join(tmp, f"title{i}.png")
                    title_png(e["text"], "money" if "$" in e["text"] else "danger", png)
                    titles.append((png, o, e["dur"]))
        emojis = []
        for st in edl.get("stickers", []):
            if st.get("emoji"):
                o, _ = to_out(tm, st["t"])
                png = ensure_emoji(st["emoji"])
                if o is not None and png:
                    emojis.append((png, o, 1.0))
        open(ass, "w", encoding="utf-8").write(
            build_ass(words, edl, tm, total, a.hook, a.watermark, skip_events=a.style == "pro"))
        final_pass(a, cat, ass, tm, edl, total, tmp, titles, emojis)
    sheet = os.path.splitext(a.out)[0] + "_sheet.jpg"
    contact_sheet(a.out, sheet)
    json.dump(qa, open(os.path.splitext(a.out)[0] + "_qa.json", "w"))
    print(f"[render] {a.out} ({total:.1f}s) sheet={sheet} qa={qa}")


if __name__ == "__main__":
    main()
