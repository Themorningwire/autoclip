from pathlib import Path
import subprocess, sys

BASE = Path("/Users/mc/Desktop/autoclip")
JOB_NAME = "job_20261122_163935"
SPLIT = 0.50
BLUR_SECS = 0.65

# Auto-find the job, then use its /shorts folder
jobs = [p for p in BASE.rglob(JOB_NAME) if p.is_dir()]
if not jobs:
    print(f"Could not find {JOB_NAME} under {BASE}")
    sys.exit(1)

JOB = jobs[0]
SHORTS = JOB / "shorts"
if not SHORTS.exists():
    # fallback: find any shorts folder inside the job
    found = [p for p in JOB.rglob("shorts") if p.is_dir()]
    if not found:
        print(f"Found job at {JOB} but no shorts folder inside it")
        print("Contents:", [p.name for p in JOB.iterdir()])
        sys.exit(1)
    SHORTS = found[0]

OUT = SHORTS / "blurred_redo"
OUT.mkdir(exist_ok=True)

print(f"Job:    {JOB}")
print(f"Shorts: {SHORTS}")
print(f"Output: {OUT}")

def run(cmd):
    print(" ".join(cmd))
    subprocess.run(cmd, check=True)

videos = sorted([
    p for p in SHORTS.glob("*.mp4")
    if not p.name.startswith(("buf_", "source", "input"))
])

if not videos:
    print(f"No finished Shorts found in {SHORTS}")
    print("Files there are:", [p.name for p in SHORTS.iterdir()])
    sys.exit(1)

print(f"Found {len(videos)} Shorts to redo")

for v in videos:
    out_mp4 = OUT / v.name

    # VIDEO: bottom blurred for first 0.65s, then snaps sharp
    vf = (
        f"[0:v]split=2[a][b];"
        f"[a]crop=iw:ih*{SPLIT}:0:0[top];"
        f"[b]crop=iw:ih*{1-SPLIT}:0:ih*{SPLIT},"
        f"boxblur=24:4:enable='between(t,0,{BLUR_SECS})'[bot];"
        f"[top][bot]vstack=inputs=2,format=yuv420p[v]"
    )
    run([
        "ffmpeg", "-y", "-i", str(v),
        "-filter_complex", vf,
        "-map", "[v]", "-map", "0:a?",
        "-c:v", "libx264", "-crf", "18", "-preset", "medium",
        "-c:a", "copy", "-movflags", "+faststart",
        str(out_mp4)
    ])

    # THUMBNAIL: bottom blurred permanently
    thumb = None
    for cand in SHORTS.glob(f"{v.stem}_Thumbnail.*"):
        thumb = cand
        break

    out_jpg = OUT / f"{v.stem}_Thumbnail.jpg"
    tf = (
        f"[0:v]split=2[a][b];"
        f"[a]crop=iw:ih*{SPLIT}:0:0[top];"
        f"[b]crop=iw:ih*{1-SPLIT}:0:ih*{SPLIT},boxblur=26:4[bot];"
        f"[top][bot]vstack=inputs=2[v]"
    )

    if thumb:
        run(["ffmpeg", "-y", "-i", str(thumb), "-filter_complex", tf,
             "-map", "[v]", "-q:v", "2", str(out_jpg)])
    else:
        run(["ffmpeg", "-y", "-ss", "0.3", "-i", str(v), "-filter_complex", tf,
             "-map", "[v]", "-frames:v", "1", "-q:v", "2", str(out_jpg)])

print(f"\nDone. Blurred redos are in:\n{OUT}")
