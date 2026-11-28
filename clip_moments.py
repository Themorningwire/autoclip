import argparse, json, os, re, subprocess, sys, time
from pathlib import Path

CAM_CROP = os.environ.get("CAM_CROP", "iw*0.203:ih*0.204:0:ih*0.436")
GAME_CROP = os.environ.get("GAME_CROP", "iw*0.4215:ih*0.888:iw*0.28:ih*0.056")
MODELS = ["gemini-3.7-flash", "gemini-3.6-flash", "gemini-3.5-flash", "gemini-3.1-flash-lite"]
STYLE = ("FontName=Arial,Bold=1,FontSize=11,PrimaryColour=&H00FFFFFF&,OutlineColour=&H00000000&,"
         "BorderStyle=1,Outline=3,Shadow=0,Alignment=2,MarginV=95")

def ts(t):
    h, m, rest = t.strip().split(":")
    s, ms = rest.replace(".", ",").split(",")
    return int(h) * 3600 + int(m) * 60 + int(s) + int(ms) / 1000

def fmt(t):
    t = max(t, 0.0)
    return f"{int(t // 3600):02d}:{int(t % 3600 // 60):02d}:{t % 60:06.3f}".replace(".", ",")

def parse_srt(path):
    text = Path(path).read_text(encoding="utf-8", errors="ignore")
    cues = []
    for block in re.split(r"\n\s*\n", text.strip()):
        lines = [l.strip() for l in block.splitlines() if l.strip()]
        for i, l in enumerate(lines):
            if "-->" in l:
                a, b = l.split("-->")
                body = re.sub(r"<[^>]+>", "", " ".join(lines[i + 1:])).strip()
                if body:
                    cues.append((ts(a), ts(b.split()[0]), body))
                break
    return cues

def ask_gemini(cues, n, context):
    from google import genai
    from google.genai import types
    key = os.environ.get("AUTOCLIP_API_KEY") or os.environ.get("GEMINI_API_KEY")
    if not key:
        sys.exit("Set AUTOCLIP_API_KEY first")
    client = genai.Client(api_key=key)
    transcript = "\n".join(f"[{int(s)}] {t}" for s, _, t in cues)
    prompt = (
        "You are a YouTube Shorts editor. Source: " + context + ". The transcript mixes the streamer's speech "
        "and game audio. Each line starts with its start time in seconds.\n"
        f"Pick up to {n} moments that would work as standalone vertical shorts. Rules:\n"
        "- 20 to 50 seconds each, never more than 60.\n"
        "- Prefer the STREAMER reacting: shouting, jokes, panic, funny failures, hype, surprising lines.\n"
        "- Avoid long scripted cutscene or NPC dialogue unless the streamer is clearly reacting to it.\n"
        "- A strong hook in the first 3 seconds, a clear payoff, and end on a finished sentence.\n"
        "- No overlapping moments. Rank by viral potential.\n"
        "Return ONLY a JSON array of objects with keys: start (seconds, number), end (seconds, number), "
        "title (max 70 chars, leads with the moment), description (1-2 sentences), "
        "hashtags (array of 3 strings).\n\nTRANSCRIPT:\n" + transcript
    )
    last = None
    for model in MODELS:
        for _ in range(2):
            try:
                r = client.models.generate_content(
                    model=model, contents=prompt,
                    config=types.GenerateContentConfig(response_mime_type="application/json"))
                data = json.loads(r.text)
                print(f"Gemini OK ({model})", file=sys.stderr)
                return data
            except Exception as e:
                last = e
                print(f"  {model} failed: {str(e)[:120]}", file=sys.stderr)
                time.sleep(3)
    sys.exit(f"All models failed: {last}")

def snap(moments, cues):
    starts = [c[0] for c in cues]
    ends = [c[1] for c in cues]
    out, prev_end = [], -1
    for m in sorted(moments, key=lambda x: float(x.get("start", 0))):
        try:
            s, e = float(m["start"]), float(m["end"])
        except Exception:
            continue
        s2 = max([x for x in starts if x <= s], default=s)
        e2 = min([x for x in ends if x >= e], default=e)
        s = s2 if abs(s2 - s) <= 6 else s
        e = e2 if abs(e2 - e) <= 6 else e
        s, e = max(s - 0.3, 0), e + 0.4
        if not (10 <= e - s <= 75) or s < prev_end:
            continue
        out.append({**m, "start": round(s, 3), "end": round(e, 3)})
        prev_end = e
    return out

from caps import render


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("video")
    ap.add_argument("srt")
    ap.add_argument("-n", type=int, default=8)
    ap.add_argument("--context", default="a livestream of a streamer playing a video game")
    ap.add_argument("--out", default=None)
    ap.add_argument("--reuse", action="store_true", help="reuse moments.json, no Gemini call")
    ap.add_argument("--only", default="", help="render only these numbers, e.g. 1,3")
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args()

    video = Path(a.video)
    outdir = Path(a.out) if a.out else video.parent / "shorts"
    outdir.mkdir(parents=True, exist_ok=True)
    cues = parse_srt(a.srt)
    mfile = outdir / "moments.json"
    if a.reuse and mfile.exists():
        moments = json.loads(mfile.read_text())
    else:
        moments = snap(ask_gemini(cues, a.n, a.context), cues)
        mfile.write_text(json.dumps(moments, indent=1, ensure_ascii=False))
    print(f"\n{len(moments)} moments:")
    for i, m in enumerate(moments, 1):
        print(f"{i:2d}. {fmt(m['start'])[:8]} -> {fmt(m['end'])[:8]} ({m['end'] - m['start']:.0f}s)  {m.get('title', '')}")
    only = {int(x) for x in a.only.split(",") if x.strip()}
    posts = []
    for i, m in enumerate(moments, 1):
        if only and i not in only:
            continue
        render(video, m, i, outdir, cues, a.dry_run)
        posts.append(f"#{i}\nTITLE: {m.get('title', '')}\nDESC: {m.get('description', '')}\n"
                     f"TAGS: {' '.join('#' + str(h).lstrip('#') for h in m.get('hashtags', []))}\n")
    if not a.dry_run:
        (outdir / "posts.txt").write_text("\n".join(posts), encoding="utf-8")
        print(f"\nDone. Output folder: {outdir}")

if __name__ == "__main__":
    main()
