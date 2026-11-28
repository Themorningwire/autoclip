import os
import json
import pathlib
import urllib.request
import ssl

# 1. Fix line 116 in render_edl.py to pass -m models and the exact working model/scale
p = pathlib.Path("render_edl.py")
txt = p.read_text()
old_call = 'r = subprocess.run([a.upscale, "-i", fin, "-o", fout, "-n", a.up_model, "-s", str(a.up_scale), "-f", "png"],'
new_call = 'r = subprocess.run([a.upscale, "-i", fin, "-o", fout, "-m", os.path.join(os.path.dirname(os.path.abspath(a.upscale)), "models"), "-n", "realesr-animevideov3", "-s", "2", "-f", "png"],'

if old_call in txt:
    txt = txt.replace(old_call, new_call)
    p.write_text(txt)
    print("✅ Fixed Real-ESRGAN command in render_edl.py!")
else:
    print("ℹ️ Checking render_edl.py upscale call...")

# 2. Inspect edit_plan.py lines 65-115 to see why Gemini returned HTTP 404
ep = pathlib.Path("edit_plan.py").read_text()
print("\n--- EDIT_PLAN LINES 65-115 ---")
for idx, l in enumerate(ep.splitlines()[64:115], 65):
    print(f"{idx}: {l}")
