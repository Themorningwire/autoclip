import pathlib
import subprocess
from PIL import Image

txt = pathlib.Path("render_edl.py").read_text()
print("--- RENDER_EDL LINES 115-150 ---")
for idx, l in enumerate(txt.splitlines()[114:155], 115):
    print(f"{idx}: {l}")

print("\n--- TESTING 1 FRAME WITH REALESRGAN ---")
pathlib.Path("/tmp/esr_in").mkdir(exist_ok=True)
pathlib.Path("/tmp/esr_out").mkdir(exist_ok=True)
Image.new("RGB", (64, 64), (120, 80, 60)).save("/tmp/esr_in/00001.png")

bin_path = "/Users/mc/Desktop/autoclip/realesrgan/realesrgan-ncnn-vulkan"
mod_path = "/Users/mc/Desktop/autoclip/realesrgan/models"
for model_name, scale in [("realesr-animevideov3", "2"), ("realesrgan-x4plus", "4")]:
    r = subprocess.run(
        [bin_path, "-i", "/tmp/esr_in", "-o", "/tmp/esr_out", "-m", mod_path, "-n", model_name, "-s", scale, "-f", "png"],
        capture_output=True,
        text=True,
    )
    out_count = len(list(pathlib.Path("/tmp/esr_out").glob("*.png")))
    print(f"Model={model_name} Scale={scale} -> ReturnCode={r.returncode} OutputFiles={out_count}")
    if r.stderr:
        print("Stderr:", r.stderr.strip()[:300])

print("\n--- EDIT_PLAN LINES 15-40 ---")
ep = pathlib.Path("edit_plan.py").read_text()
for idx, l in enumerate(ep.splitlines()[14:40], 15):
    print(f"{idx}: {l}")
