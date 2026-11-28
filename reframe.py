import ssl
ssl._create_default_https_context = ssl._create_unverified_context
#!/usr/bin/env python3
"""reframe.py - look at a source clip, decide what it is, and plan the 9:16 camera.

  python3 reframe.py video.mp4 --start 0 --duration 20 -o camera.json [--safe irl_vod] [--profile auto|irl|podcast]

Profiles (auto-detected from how many faces stay on screen):
  podcast : 3+ people  -> hard cuts to whoever is talking (mouth motion + audio), wide shot when unclear
  interview: 2 people  -> same logic
  irl     : 1 person   -> smooth face-following 9:16 crop with punch-ins
Output camera.json feeds edit_plan.py (--camera) and render_edl.py. Times are clip-relative.
Face model: YuNet (opencv_zoo), auto-downloaded to ./models/yunet.onnx on first run.
"""
import argparse, json, os, subprocess, sys, urllib.request
import numpy as np
import cv2

HERE = os.path.dirname(os.path.abspath(__file__))
MODEL = os.path.join(HERE, "models", "yunet.onnx")
MODEL_URLS = ["https://media.githubusercontent.com/media/opencv/opencv_zoo/main/models/face_detection_yunet/face_detection_yunet_2023mar.onnx",
              "https://github.com/opencv/opencv_zoo/raw/main/models/face_detection_yunet/face_detection_yunet_2023mar.onnx"]
SAFE = {  # fractions of the source frame that are free of baked-in stream overlays
    "none": {"ymin": 0.0, "ymax": 1.0, "xmax": 1.0},
    "irl_vod": {"ymin": 0.07, "ymax": 0.94, "xmax": 0.86},   # Speed VOD: timestamp row, chat/counter on the right, watermark bottom
}
FPS = 8


def ensure_model():
    if os.path.exists(MODEL) and os.path.getsize(MODEL) > 100000:
        return
    os.makedirs(os.path.dirname(MODEL), exist_ok=True)
    for u in MODEL_URLS:
        try:
            urllib.request.urlretrieve(u, MODEL)
            if os.path.getsize(MODEL) > 100000:
                return
        except Exception as e:
            print("model download failed:", e, file=sys.stderr)
    sys.exit("Could not download the YuNet face model. Download it manually from the opencv_zoo repo to " + MODEL)


def probe(video):
    r = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries", "stream=width,height",
                        "-of", "csv=p=0", video], capture_output=True, text=True).stdout.strip().split(",")
    return int(r[0]), int(r[1])


def frames(video, start, dur, width=960):
    w, h = probe(video)
    sh = int(round(h * width / w / 2) * 2)
    p = subprocess.Popen(["ffmpeg", "-v", "error", "-ss", f"{start:.3f}", "-t", f"{dur:.3f}", "-i", video, "-an",
                          "-vf", f"fps={FPS},scale={width}:{sh}", "-f", "rawvideo", "-pix_fmt", "bgr24", "-"],
                         stdout=subprocess.PIPE)
    n = width * sh * 3
    i = 0
    while True:
        buf = p.stdout.read(n)
        if len(buf) < n:
            break
        yield i / FPS, np.frombuffer(buf, np.uint8).reshape(sh, width, 3)
        i += 1
    p.wait()


def audio_gate(video, start, dur):
    raw = subprocess.run(["ffmpeg", "-v", "error", "-ss", f"{start:.3f}", "-t", f"{dur:.3f}", "-i", video, "-vn",
                          "-ac", "1", "-ar", "16000", "-f", "s16le", "-"], capture_output=True).stdout
    x = np.frombuffer(raw, np.int16).astype(np.float32)
    n = 16000 // FPS
    k = len(x) // n
    rms = np.sqrt(np.mean(x[: k * n].reshape(k, n) ** 2, axis=1)) if k else np.zeros(1)
    thr = max(1.0, 0.25 * np.percentile(rms, 90))
    return rms > thr


def mouth_patch(gray, f):
    pts = f[4:14].reshape(5, 2)
    mc = (pts[3] + pts[4]) / 2
    mw = max(8.0, np.linalg.norm(pts[3] - pts[4]) * 1.5)
    x0, x1 = int(mc[0] - mw / 2), int(mc[0] + mw / 2)
    y0, y1 = int(mc[1] - mw * 0.35), int(mc[1] + mw * 0.35)
    H, W = gray.shape
    if x0 < 0 or y0 < 0 or x1 >= W or y1 >= H or x1 - x0 < 6 or y1 - y0 < 4:
        return None
    p = cv2.resize(gray[y0:y1, x0:x1], (32, 20)).astype(np.float32)
    return p - p.mean()


def track_faces(video, start, dur):
    ensure_model()
    det = None
    tracks, T = [], []          # track: dict(pts=[(i,cx,cy,fw)], mot={i:val}, last=patch)
    for i, (t, fr) in enumerate(frames(video, start, dur)):
        if det is None:
            det = cv2.FaceDetectorYN.create(MODEL, "", (fr.shape[1], fr.shape[0]), 0.7, 0.3, 50)
        _, faces = det.detect(fr)
        gray = cv2.cvtColor(fr, cv2.COLOR_BGR2GRAY)
        H, W = gray.shape
        T.append(t)
        used = set()
        for f in (faces if faces is not None else []):
            cx, cy, fw = (f[0] + f[2] / 2) / W, (f[1] + f[3] / 2) / H, f[2] / W
            if fw < 0.025:
                continue
            best, bd = None, 0.09
            for k, tr in enumerate(tracks):
                if k in used:
                    continue
                li, lx, ly, lw = tr["pts"][-1]
                if i - li > FPS * 2:
                    continue
                d = abs(cx - lx) + abs(cy - ly) * 0.5
                if d < bd:
                    best, bd = k, d
            if best is None:
                tracks.append({"pts": [], "mot": {}, "last": None}); best = len(tracks) - 1
            tr = tracks[best]; used.add(best)
            tr["pts"].append((i, cx, cy, fw))
            p = mouth_patch(gray, f)
            if p is not None and tr["last"] is not None:
                tr["mot"][i] = float(np.mean(np.abs(p - tr["last"])))
            tr["last"] = p
    return tracks, np.array(T)


def speaker_timeline(tracks, n, gate):
    A = np.zeros((len(tracks), n))
    for k, tr in enumerate(tracks):
        v = np.array(list(tr["mot"].values())) if tr["mot"] else np.array([1.0])
        base = np.median(v) + 1e-3
        for i, m in tr["mot"].items():
            if i < n:
                A[k, i] = m / base
        A[k] = np.convolve(A[k], np.ones(FPS) / FPS, mode="same")      # 1 s smoothing
    cur, last_switch, out = -1, -99, []
    for i in range(n):
        speaking = gate[i] if i < len(gate) else True
        best = int(np.argmax(A[:, i])) if len(tracks) else -1
        if cur == -1:
            cur, last_switch = best, i
        elif speaking and best != cur and A[best, i] > 1.35 * A[cur, i] and i - last_switch >= FPS * 2.0:
            cur, last_switch = best, i
        out.append(cur if speaking or cur >= 0 else -1)
    return out


def track_pos(tr, i0, i1):
    pts = [p for p in tr["pts"] if i0 <= p[0] < i1] or tr["pts"][-1:]
    return float(np.mean([p[1] for p in pts])), float(np.mean([p[2] for p in pts])), float(np.mean([p[3] for p in pts]))


def smooth_path(tr, i0, i1, t0):
    """face-follow keyframes [(t_rel, cx)] with a deadband so the crop glides, not jitters."""
    pts = [p for p in tr["pts"] if i0 <= p[0] < i1]
    if not pts:
        return [[0.0, track_pos(tr, i0, i1)[0]]]
    xs = np.array([p[1] for p in pts]); ts = np.array([p[0] / FPS - t0 for p in pts])
    cur, path = float(xs[0]), []
    for k in range(0, int(((i1 - i0) / FPS) * 2) + 1):
        t = k * 0.5
        sel = (ts > t - 0.5) & (ts <= t + 0.5)
        tgt = float(np.mean(xs[sel])) if sel.any() else cur
        if abs(tgt - cur) > 0.015:
            cur = cur + (tgt - cur) * 0.6
        path.append([round(t, 2), round(float(cur), 4)])
    return path


def plan(video, start, dur, profile, safe):
    tracks, T = track_faces(video, start, dur)
    n = len(T)
    major = [tr for tr in tracks if len(tr["pts"]) >= 0.35 * n]
    major.sort(key=lambda tr: np.mean([p[1] for p in tr["pts"]]))
    if profile == "auto":
        profile = "podcast" if len(major) >= 3 else "interview" if len(major) == 2 else "irl"
    print(f"[reframe] {len(major)} persistent faces -> profile={profile}", file=sys.stderr)
    segs = []
    if profile in ("podcast", "interview") and major:
        gate = audio_gate(video, start, dur)
        spk = speaker_timeline(major, n, gate)
        i0 = 0
        for i in range(1, n + 1):
            if i == n or spk[i] != spk[i0] or (i - i0) / FPS >= 5.0:
                s_, e_ = i0 / FPS, min(i / FPS, dur)
                if spk[i0] >= 0 and e_ - s_ > 0.1:
                    cx, cy, fw = track_pos(major[spk[i0]], i0, i)
                    segs.append({"start": round(s_, 2), "end": round(e_, 2), "layout": "follow", "cx": round(cx, 4),
                                 "cy": round(cy, 4), "zoom": 1.45, "speaker": spk[i0]})
                i0 = i
    else:
        tr = major[0] if major else (max(tracks, key=lambda t: len(t["pts"])) if tracks else None)
        step = 3.5
        t = 0.0
        k = 0
        while t < dur - 0.05:
            e = min(dur, t + step)
            if dur - e < 1.5:
                e = dur
            sg = {"start": round(t, 2), "end": round(e, 2), "layout": "follow", "zoom": 1.0 if k % 2 == 0 else 1.3}
            if tr:
                sg["path"] = smooth_path(tr, int(t * FPS), int(e * FPS), t)
                sg["cy"] = round(track_pos(tr, int(t * FPS), int(e * FPS))[1], 4)
            else:
                sg["cx"], sg["cy"] = 0.5, 0.4
            segs.append(sg); t = e; k += 1
    # fill gaps/overlaps: contiguous 0..dur, merge short segments, tidy
    out, t = [], 0.0
    for s in segs:
        if s["start"] > t + 0.05 and out:
            out[-1]["end"] = s["start"]
        elif s["start"] > t + 0.05:
            out.append({"start": 0.0, "end": s["start"], "layout": "wide", "zoom": 1.0})
        s["start"] = round(max(s["start"], t), 2)
        if s["end"] - s["start"] < 0.9 and out:
            out[-1]["end"] = s["end"]
        else:
            out.append(s)
        t = out[-1]["end"]
    if not out:
        out = [{"start": 0.0, "end": dur, "layout": "wide", "zoom": 1.0}]
    out[-1]["end"] = round(dur, 2)
    # merge adjacent same-speaker segments, then flash on every 3rd cut
    merged = []
    for s in out:
        if merged and s.get("speaker") is not None and merged[-1].get("speaker") == s["speaker"] and merged[-1]["layout"] == "follow":
            merged[-1]["end"] = s["end"]
        else:
            merged.append(s)
    for k, s in enumerate(merged):
        s["transition"] = "flash" if k and k % 3 == 0 else "cut"
        s.setdefault("zoom", 1.0)
    return {"profile": profile, "duration": round(dur, 2), "faces": len(major), "safe": safe, "segments": merged}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("video")
    ap.add_argument("--start", type=float, default=0.0)
    ap.add_argument("--duration", type=float, required=True)
    ap.add_argument("--profile", default="auto", choices=["auto", "irl", "podcast", "interview"])
    ap.add_argument("--safe", default="none", choices=list(SAFE))
    ap.add_argument("-o", "--out", default="camera.json")
    a = ap.parse_args()
    cam = plan(a.video, a.start, a.duration, a.profile, SAFE[a.safe])
    json.dump(cam, open(a.out, "w"), indent=1)
    print(f"[reframe] {cam['profile']}: {len(cam['segments'])} camera segments -> {a.out}")


if __name__ == "__main__":
    main()
