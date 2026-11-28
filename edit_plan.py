import ssl
ssl._create_default_https_context = ssl._create_unverified_context
#!/usr/bin/env python3
"""edit_plan.py - turn a word-timed transcript into an edit-decision list (EDL).

Usage:
  python3 edit_plan.py words.json --duration 36 --peak 21 --hook "SPEED GETS ROBBED" -o edl.json

words.json: either a flat list [{"word","start","end"}] or whisper-style segments
[{"words":[...]}], all times RELATIVE TO THE CLIP START (seconds).

Needs env GEMINI_API_KEY (free tier). With no key, or if every model fails,
a rule-based plan is used, so the pipeline never blocks.
"""
import argparse, json, os, re, sys, time, urllib.request, urllib.error

MODELS = os.environ.get(
    "GEMINI_MODELS",
    "gemini-2.5-flash,gemini-2.0-flash,gemini-1.5-flash,gemini-3.1-flash-lite").split(",")
LAYOUTS = ("split", "cam_full", "game_full", "follow", "wide")
CLASSES = ("money", "danger", "place", "name")

PROMPT = """You are a short-form video editor cutting a vertical YouTube Short (9:16) from a livestream.
Source: streamer face-cam + GTA game footage. Clip length: {dur:.1f}s. The loudest moment (climax) is at {peak:.1f}s.
Hook title: "{hook}"

Word-timed transcript (seconds, clip-relative):
{transcript}

Return ONLY JSON with this shape:
{{
 "segments":[{{"start":0.0,"end":2.4,"layout":"cam_full|split|game_full","zoom":1.0,"transition":"cut|flash"}}],
 "keywords":[{{"word":"4000","cls":"money|danger|place|name"}}],
 "events":[{{"t":3.1,"text":"DONATES $4000","dur":1.3}}],
 "mood":"hype|wholesome|funny|dramatic",
 "styles":[{{"from":12,"to":14,"color":"lime|yellow|red|white","quote":false}}],
 "stickers":[{{"t":5.0,"emoji":"skull"}}]
}}
Rules:
- segments are contiguous, cover 0..{dur:.1f}, each 1.2-3.5s. Change layout every 1.5-3s; never the same layout twice in a row.
- cam_full when the streamer reacts/talks; game_full when the game action is the story; split as the neutral default.
- zoom 1.0 normally; 1.35-1.5 punch-in on the climax and on punchlines (max 3 zooms total).
- transition "flash" only on 2-4 key cuts (climax, big reveal), else "cut".
- keywords: only words that literally appear in the transcript; money = amounts/dollars, danger = kill/crash/police/shot/die/etc, place = locations, name = people/brands.
- events: 1-3 short ALL-CAPS captions describing what just happened (max 4 words), only for real events (donation, kill, crash, jumpscare).
- styles: caption colouring by WORD INDEX (the number before each word in the transcript, inclusive range, max 5 words per span). 4-8 spans. yellow = emphasis/punchline, red = shock/danger/drama, white = filler or connecting words, lime = normal important speech. quote:true when the words are quoted speech, a sarcastic phrase or a spoken label (rendered in quote marks). Leave other words out.
- stickers: 0-3 emoji reactions on punchlines, chosen ONLY from: laugh, skull, fire, cry, mindblown, shock, eyes, hundred, heart_eyes, money, siren, flushed, pray, wow, clown, trophy, goat.
"""


def load_words(path):
    data = json.load(open(path))
    if data and isinstance(data[0], dict) and "words" in data[0]:
        data = [w for s in data for w in s["words"]]
    out = []
    for w in data:
        t = str(w.get("word", "")).strip()
        if t:
            out.append({"word": t, "start": float(w["start"]), "end": float(w["end"])})
    return out


def transcript_text(words):
    lines, cur, t0 = [], [], None
    for i, w in enumerate(words):
        if t0 is None:
            t0 = w["start"]
        cur.append(f"{i}:{w['word']}")
        if len(cur) >= 8:
            lines.append(f"[{t0:.1f}] " + " ".join(cur))
            cur, t0 = [], None
    if cur:
        lines.append(f"[{t0:.1f}] " + " ".join(cur))
    return "\n".join(lines)


def call_gemini(prompt, key, timeout=90):
    last = None
    for m in MODELS:
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{m}:generateContent"
        body = json.dumps({
            "contents": [{"parts": [{"text": prompt}]}],
            "generationConfig": {"responseMimeType": "application/json", "temperature": 0.6},
        }).encode()
        req = urllib.request.Request(url, body, {"Content-Type": "application/json", "x-goog-api-key": key})
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                j = json.load(r)
            txt = j["candidates"][0]["content"]["parts"][0]["text"]
            return json.loads(txt)
        except urllib.error.HTTPError as e:
            last = f"{m}: HTTP {e.code}"
        except Exception as e:  # timeout, bad json, etc.
            last = f"{m}: {type(e).__name__} {e}"
        print(f"[edit_plan] {last} -> next model", file=sys.stderr)
        time.sleep(1)
    print(f"[edit_plan] all models failed ({last}); using rule-based plan", file=sys.stderr)
    return None


# ---------- fallback ----------
def heuristic(words, dur, peak):
    segs, t, i = [], 0.0, 0
    pattern = ["split", "cam_full", "split", "game_full"]
    pre = max(0.0, peak - 2.2)
    while t < pre - 1.2:
        d = min(2.6, pre - t)
        segs.append({"start": t, "end": t + d, "layout": pattern[i % 4], "zoom": 1.0, "transition": "cut"})
        t += d; i += 1
    if t < dur:
        e = min(dur, max(t + 1.8, peak + 0.4))
        segs.append({"start": t, "end": e, "layout": "cam_full", "zoom": 1.45, "transition": "flash"})
        t = e
    nxt = ["game_full", "split"]
    j = 0
    while t < dur:
        d = min(2.6, dur - t)
        segs.append({"start": t, "end": t + d, "layout": nxt[j % 2], "zoom": 1.0, "transition": "cut"})
        t += d; j += 1
    return {"segments": segs, "keywords": [], "events": [], "stickers": []}


# ---------- validation ----------
def snap(t, starts, tol=0.25):
    best = min(starts, key=lambda s: abs(s - t), default=None)
    return best if best is not None and abs(best - t) <= tol else t


def sanitize(edl, words, dur):
    starts = [w["start"] for w in words]
    raw = [s for s in (edl.get("segments") or []) if isinstance(s, dict)]
    raw.sort(key=lambda s: float(s.get("start", 0) or 0))
    segs = []
    for s in raw:
        try:
            e = float(s["end"])
        except Exception:
            continue
        layout = s.get("layout") if s.get("layout") in LAYOUTS else "split"
        z = min(1.6, max(1.0, float(s.get("zoom", 1.0) or 1.0)))
        tr = "flash" if s.get("transition") == "flash" else "cut"
        segs.append({"end": min(e, dur), "layout": layout, "zoom": z, "transition": tr})
    if not segs:
        return heuristic(words, dur, dur * 0.6)
    # contiguous cover of 0..dur, boundaries snapped to word starts
    t = 0.0
    out = []
    for k, s in enumerate(segs):
        end = dur if k == len(segs) - 1 else snap(s["end"], starts)
        end = max(end, t)
        if end - t >= 0.05:
            out.append({"start": round(t, 3), "end": round(end, 3), "layout": s["layout"],
                        "zoom": s["zoom"], "transition": s["transition"]})
            t = end
    if out and out[-1]["end"] < dur:
        out[-1]["end"] = round(dur, 3)
    # merge segments shorter than 1.0s into the previous one
    merged = []
    for s in out:
        if merged and (s["end"] - s["start"] < 1.0):
            merged[-1]["end"] = s["end"]
        else:
            merged.append(s)
    # no identical neighbours
    for a, b in zip(merged, merged[1:]):
        if a["layout"] == b["layout"] and a["zoom"] == b["zoom"]:
            b["layout"] = "split" if a["layout"] != "split" else "cam_full"
    merged[0]["transition"] = "cut"
    for s in merged:
        s["start"] = round(s["start"], 3); s["end"] = round(s["end"], 3)
    wordset = {re.sub(r"\W", "", w["word"]).lower() for w in words}
    kws = []
    for k in edl.get("keywords") or []:
        w = re.sub(r"\W", "", str(k.get("word", ""))).lower()
        if w in wordset and k.get("cls") in CLASSES:
            kws.append({"word": w, "cls": k["cls"]})
    ascii_only = lambda s: re.sub(r"[^\x20-\x7e]", "", str(s)).strip().upper()
    events = []
    for e in (edl.get("events") or [])[:3]:
        txt = ascii_only(e.get("text", ""))
        if txt and 0 <= float(e.get("t", -1)) < dur:
            events.append({"t": float(e["t"]), "text": txt[:28], "dur": min(2.0, max(0.8, float(e.get("dur", 1.3))))})
    stickers = []
    names = {"laugh", "skull", "fire", "cry", "mindblown", "shock", "eyes", "hundred", "heart_eyes", "money",
             "siren", "flushed", "pray", "wow", "clown", "trophy", "goat"}
    for s in (edl.get("stickers") or [])[:3]:
        try:
            t = float(s.get("t", -1))
        except Exception:
            continue
        if not 0 <= t < dur:
            continue
        if s.get("emoji") in names:
            stickers.append({"t": t, "emoji": s["emoji"]})
        elif ascii_only(s.get("text", "")):
            stickers.append({"t": t, "text": ascii_only(s["text"])[:10]})
    styles = []
    for st in (edl.get("styles") or [])[:12]:
        try:
            a_, b_ = int(st["from"]), int(st["to"])
        except Exception:
            continue
        if 0 <= a_ <= b_ < len(words) and b_ - a_ < 5 and st.get("color") in ("lime", "yellow", "red", "white"):
            styles.append({"from": a_, "to": b_, "color": st["color"], "quote": bool(st.get("quote"))})
    styles.sort(key=lambda x: x["from"])
    keep, end_ = [], -1
    for st in styles:                                   # no overlapping spans
        if st["from"] > end_:
            keep.append(st); end_ = st["to"]
    mood = edl.get("mood") if edl.get("mood") in ("hype", "wholesome", "funny", "dramatic") else ""
    return {"duration": dur, "mood": mood, "segments": merged, "keywords": kws, "events": events, "styles": keep, "stickers": stickers}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("words")
    ap.add_argument("--duration", type=float, required=True)
    ap.add_argument("--peak", type=float, default=None, help="climax second (clip-relative)")
    ap.add_argument("--hook", default="")
    ap.add_argument("--camera", default="", help="camera.json from reframe.py: its segments replace the layout plan")
    ap.add_argument("-o", "--out", default="edl.json")
    a = ap.parse_args()
    words = load_words(a.words)
    peak = a.peak if a.peak is not None else a.duration * 0.6
    key = os.environ.get("GEMINI_API_KEY") or os.environ.get("AUTOCLIP_API_KEY")
    edl = None
    if key and words:
        edl = call_gemini(PROMPT.format(dur=a.duration, peak=peak, hook=a.hook,
                                        transcript=transcript_text(words)), key)
    if not edl:
        edl = heuristic(words, a.duration, peak)
    edl = sanitize(edl, words, a.duration)
    edl["peak"] = peak
    if a.camera:
        cam = json.load(open(a.camera))
        edl["segments"], edl["safe"], edl["profile"] = cam["segments"], cam["safe"], cam["profile"]
    json.dump(edl, open(a.out, "w"), indent=1)
    print(f"[edit_plan] {len(edl['segments'])} segments, {len(edl['events'])} events -> {a.out}")


if __name__ == "__main__":
    main()
