from pathlib import Path
from array import array
import subprocess, sys

BASE = Path("/Users/mc/Desktop/autoclip")
JOB_NAME = "job_20261122_163935"
TEASER_LEN = 0.85

jobs = [p for p in BASE.rglob(JOB_NAME) if p.is_dir()]
if not jobs:
    print(f"Could not find {JOB_NAME} under {BASE}")
    sys.exit(1)

JOB = jobs[0]
SHORTS = JOB / "shorts" if (JOB / "shorts").exists() else JOB
OUT = SHORTS / "cold_open_redo"
OUT.mkdir(exist_ok=True)

def find_climax_second(video_path: Path) -> float:
    """Find the loudest 0.85s scream/crash window in the Short using 8kHz PCM RMS."""
    cmd = [
        "ffmpeg", "-v", "error", "-i", str(video_path),
        "-vn", "-ac", "1", "-ar", "8000", "-f", "s16le", "-"
    ]
    res = subprocess.run(cmd, capture_output=True)
    if res.returncode != 0 or not res.stdout:
        return 4.5
    samples = array("h")
    samples.frombytes(res.stdout[:len(res.stdout) - (len(res.stdout) % 2)])
    sr = 8000
    total_sec = len(samples) / sr
    if total_sec <= 4.0:
        return max(0.5, total_sec * 0.5)

    win = int(0.5 * sr)
    step = int(0.1 * sr)
    start_i = int(1.8 * sr)
    end_i = int(max(start_i + win, (total_sec - 1.2) * sr))

    best_idx = start_i
    best_energy = -1
    for i in range(start_i, max(start_i + 1, end_i - win), step):
        chunk = samples[i:i + win]
        if not chunk:
            continue
        # Mean absolute amplitude (fast & accurate for screams/explosions)
        energy = sum(abs(x) for x in chunk) / len(chunk)
        if energy > best_energy:
            best_energy = energy
            best_idx = i

    peak_t = max(1.5, (best_idx / sr) - 0.15)
    return round(min(peak_t, max(1.5, total_sec - TEASER_LEN - 0.5)), 2)

videos = sorted([
    p for p in SHORTS.glob("*.mp4")
    if not p.name.startswith(("buf_", "source", "input"))
])

if not videos:
    print(f"No .mp4 files found in {SHORTS}")
    sys.exit(1)

print(f"Found {len(videos)} Shorts in {SHORTS}\n")

for v in videos:
    peak_t = find_climax_second(v)
    out_mp4 = OUT / v.name
    out_jpg = OUT / f"{v.stem}_Thumbnail.jpg"
    print(f"🔥 {v.name}: Climax detected at {peak_t:.2f}s -> building {TEASER_LEN}s Cold-Open + Peak Thumbnail...")

    # 1. Build 0.85s Cold-Open Teaser (with 1.05x punch zoom + 0.06s white flash at the cut) + full Short
    flash_start = round(TEASER_LEN - 0.06, 2)
    vf = (
        f"[0:v]trim=start={peak_t}:duration={TEASER_LEN},setpts=PTS-STARTPTS,"
        f"scale=1134:2016,crop=1080:1920:27:48,"
        f"eq=contrast=1.12:saturation=1.25,"
        f"eq=brightness=0.45:enable='between(t,{flash_start},{TEASER_LEN})'[v_tease];"
        f"[0:a]atrim=start={peak_t}:duration={TEASER_LEN},asetpts=PTS-STARTPTS[a_tease];"
        f"[0:v]setpts=PTS-STARTPTS[v_main];"
        f"[0:a]asetpts=PTS-STARTPTS[a_main];"
        f"[v_tease][a_tease][v_main][a_main]concat=n=2:v=1:a=1[v][a]"
    )

    subprocess.run([
        "ffmpeg", "-y", "-v", "error", "-i", str(v),
        "-filter_complex", vf,
        "-map", "[v]", "-map", "[a]",
        "-c:v", "libx264", "-crf", "18", "-preset", "fast",
        "-c:a", "aac", "-b:a", "192k", "-movflags", "+faststart",
        str(out_mp4)
    ], check=True)

    # 2. Extract High-Contrast Clickbait Thumbnail right at the peak frame (peak_t + 0.25s)
    thumb_t = round(peak_t + 0.25, 2)
    tf = "eq=contrast=1.20:saturation=1.45:brightness=0.02,unsharp=5:5:1.1:5:5:0.0"
    subprocess.run([
        "ffmpeg", "-y", "-v", "error",
        "-ss", str(thumb_t), "-i", str(v),
        "-vf", tf, "-frames:v", "1", "-q:v", "2",
        str(out_jpg)
    ], check=True)

print(f"\n✅ Done! Open folder:\n{OUT}")
