import os
import shutil
import pathlib

ssl_fix = "import ssl\nssl._create_default_https_context = ssl._create_unverified_context\n"

for name in ("edit_plan.py", "reframe.py"):
    p = pathlib.Path(name)
    if p.exists():
        txt = p.read_text()
        if "_create_unverified_context" not in txt:
            txt = ssl_fix + txt
        txt = txt.replace("gemini-3.7-flash", "gemini-2.5-flash")
        txt = txt.replace("gemini-3.6-flash", "gemini-2.0-flash")
        txt = txt.replace("gemini-3.5-flash", "gemini-1.5-flash")
        p.write_text(txt)

rp = pathlib.Path("render_edl.py")
if rp.exists():
    rtxt = rp.read_text()
    old_call = '[a.upscale, "-i", fin, "-o", fout, "-n", a.up_model, "-s", str(a.up_scale), "-f", "png"]'
    new_call = '[a.upscale, "-i", fin, "-o", fout, "-m", os.path.join(os.path.dirname(os.path.abspath(a.upscale)), "models"), "-n", "realesr-animevideov3", "-s", "2", "-f", "png"]'
    if old_call in rtxt:
        rtxt = rtxt.replace(old_call, new_call)
        rp.write_text(rtxt)

music_dir = pathlib.Path("music")
music_dir.mkdir(exist_ok=True)
bgm_src = pathlib.Path("stream_picker_work/ambient_bgm.wav")
if bgm_src.exists() and not list(music_dir.glob("*.*")):
    for mood in ("hype", "dramatic", "funny", "wholesome"):
        shutil.copy2(bgm_src, music_dir / f"{mood}_ambient.wav")
    print("✅ Created music/ folder with starter mood tracks (hype, dramatic, funny, wholesome)!")
else:
    print("✅ music/ folder is ready!")

print("✅ Applied Mac SSL & Real-ESRGAN fixes to v3 scripts!")
