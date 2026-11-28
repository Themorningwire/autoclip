import pathlib
import subprocess

music_dir = pathlib.Path("music")
music_dir.mkdir(exist_ok=True)

# Check how make_shorts.py and render_edl.py handle bgm
ms_txt = pathlib.Path("make_shorts.py").read_text()
for idx, line in enumerate(ms_txt.splitlines(), 1):
    if "bgm" in line.lower() or "music" in line.lower():
        print(f"make_shorts.py:{idx}: {line}")

re_txt = pathlib.Path("render_edl.py").read_text()
for idx, line in enumerate(re_txt.splitlines(), 1):
    if "bgm" in line.lower() or "sidechain" in line.lower() or "duck" in line.lower():
        print(f"render_edl.py:{idx}: {line}")

# Create audible, normalized .mp3 tracks for every mood in music/
bgm_src = pathlib.Path("stream_picker_work/ambient_bgm.wav")
for mood in ("hype", "dramatic", "funny", "wholesome", "neutral", "chill"):
    out_mp3 = music_dir / f"{mood}_track.mp3"
    if bgm_src.exists():
        # Boost & normalize the existing BGM into a proper MP3 so it's clearly audible under speech
        subprocess.run([
            "ffmpeg", "-y", "-v", "error",
            "-i", str(bgm_src),
            "-af", "loudnorm=I=-16:TP=-1.5:LRA=11,volume=1.8",
            "-c:a", "libmp3lame", "-b:a", "192k",
            str(out_mp3)
        ], check=True)

print("✅ Created boosted .mp3 mood tracks in music/:", [p.name for p in music_dir.glob("*.mp3")])
