import re
import pathlib


def upgrade_ass_file(ass_path: str):
    p = pathlib.Path(ass_path)
    if not p.exists():
        return

    raw = p.read_text(encoding="utf-8", errors="ignore")
    dialogues = re.findall(
        r"^Dialogue:\s*\d+,([^,]+),([^,]+),([^,]+),[^,]*,[^,]*,[^,]*,[^,]*,[^,]*,(.*)$",
        raw,
        flags=re.M,
    )
    if not dialogues:
        return

    def to_sec(ts: str) -> float:
        h, m, s = ts.strip().split(":")
        return int(h) * 3600 + int(m) * 60 + float(s)

    def fmt_ts(sec: float) -> str:
        sec = max(0.0, sec)
        h = int(sec // 3600)
        m = int((sec % 3600) // 60)
        s = sec % 60
        return f"{h}:{m:02d}:{s:05.2f}"

    raw_items = []
    handle_text = "@ishowgta6k"

    for st, et, style, text in dialogues:
        # Replace every {...} tag with a space so words NEVER smash together like WILLIAMSOHOH
        clean = re.sub(r"\{[^}]*\}", " ", text)
        clean = re.sub(r"\\[Nn]", " ", clean)
        clean = re.sub(r"\s+", " ", clean).strip()
        if not clean:
            continue

        style_low = style.strip().lower()
        if clean.startswith("@") or "watermark" in style_low or "handle" in style_low:
            handle_text = clean
            continue
        if "pill" in style_low or "event" in style_low:
            continue

        s_val, e_val = to_sec(st), to_sec(et)
        if e_val > s_val:
            raw_items.append((s_val, e_val, clean.upper()))

    raw_items.sort(key=lambda x: (x[0], x[1]))

    # Merge duplicate glow/text layers and consecutive word-slices of the same phrase into ONE solid phrase
    phrases = []
    for s_val, e_val, txt_val in raw_items:
        if phrases and phrases[-1][2] == txt_val and (s_val - phrases[-1][1]) <= 0.25:
            phrases[-1][1] = max(phrases[-1][1], e_val)
        else:
            phrases.append([s_val, max(s_val + 0.30, e_val), txt_val])

    for i in range(len(phrases) - 1):
        if phrases[i][1] > phrases[i + 1][0]:
            phrases[i][1] = phrases[i + 1][0]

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
    out_lines = [header]
    out_lines.append(f"Dialogue: 4,0:00:00.00,0:05:00.00,BottomHandle,,0,0,0,,{handle_text}\n")

    for s_val, e_val, text_str in phrases:
        st_s, et_s = fmt_ts(s_val), fmt_ts(e_val)
        pop = r"\pos(540,980)\fscx106\fscy106\t(0,65,\fscx100\fscy100)"
        # Layer 1: Soft dark contrast cloud behind the phrase
        out_lines.append(
            f"Dialogue: 1,{st_s},{et_s},DarkCloud,,0,0,0,,{{{pop}\\blur14\\1a&H40&\\3a&H40&}}{text_str}\n"
        )
        # Layer 2: Soft neon green outer bloom
        out_lines.append(
            f"Dialogue: 2,{st_s},{et_s},NeonGlow,,0,0,0,,{{{pop}\\blur7\\1a&H20&\\3a&H25&}}{text_str}\n"
        )
        # Layer 3: 100% Solid Neon Green letters with ZERO black outline (exact Pic 2 look)
        out_lines.append(
            f"Dialogue: 3,{st_s},{et_s},SolidCore,,0,0,0,,{{{pop}\\blur0.2}}{text_str}\n"
        )

    p.write_text("".join(out_lines), encoding="utf-8")


def hook_render_edl():
    target = pathlib.Path("render_edl.py")
    txt = target.read_text(encoding="utf-8")
    hook_block = """
import subprocess as _orig_sp
import solid_subs as _ss
_real_run = _orig_sp.run
def _patched_run(cmd, *args, **kwargs):
    if isinstance(cmd, (list, tuple)):
        for p in pathlib.Path(".").rglob("*.ass"):
            try:
                _ss.upgrade_ass_file(str(p))
            except Exception:
                pass
        for p in pathlib.Path("/tmp").glob("*.ass"):
            try:
                _ss.upgrade_ass_file(str(p))
            except Exception:
                pass
    return _real_run(cmd, *args, **kwargs)
_orig_sp.run = _patched_run
"""
    if "import solid_subs as _ss" not in txt:
        txt = txt + "\n" + hook_block
        target.write_text(txt, encoding="utf-8")
        print("✅ Installed Pic 2 Solid Neon Subtitle Engine into render_edl.py!")
    else:
        print("✅ Solid Neon Subtitle Engine already active!")


if __name__ == "__main__":
    hook_render_edl()
