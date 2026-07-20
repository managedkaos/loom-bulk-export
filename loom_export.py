#!/usr/bin/env python3
"""
loom-bulk-export — export your entire Loom account: transcripts + MP4 videos.

Loom lets you request a JSON export of your account *metadata*, but gives you no
way to bulk-download the actual videos or transcripts. This tool closes that gap.

- Transcripts: pulled from Loom's public caption endpoint. No login required.
- Videos: Loom serves them as adaptive HLS/DASH streams. This tool resolves the
  signed stream for each video (using your logged-in session cookie), then muxes
  the audio + video into a normal .mp4 with ffmpeg.

USE ON YOUR OWN ACCOUNT. It only accesses videos your session can already see.
Respect Loom's Terms of Service. See README.md.

Requires: Python 3.8+ (standard library only) and ffmpeg on your PATH.
"""
import argparse, os, sys, json, csv, re, subprocess, tempfile, shutil
import urllib.request, urllib.error

GQL = "https://www.loom.com/graphql"


# ---------- http helpers ----------
def _req(url, data=None, cookie=None, timeout=180):
    headers = {}
    if data is not None:
        headers["content-type"] = "application/json"
        data = json.dumps(data).encode()
    if cookie:
        headers["cookie"] = cookie
    return urllib.request.urlopen(urllib.request.Request(url, data=data, headers=headers), timeout=timeout)


def gql(query, cookie=None):
    return json.load(_req(GQL, {"query": query}, cookie, timeout=60))


# ---------- enumerate videos ----------
def videos_from_data(path):
    """Read Loom's account data-export JSON (Settings -> export). Returns [(id, name)]."""
    d = json.load(open(os.path.expanduser(path)))
    vids = d.get("videos") or d.get("data", {}).get("videos") or []
    return [(v["id"], v.get("name") or v["id"]) for v in vids if v.get("id")]


def parse_id(s):
    m = re.search(r"([0-9a-f]{32})", s)          # matches a bare id or a share/embed URL
    return m.group(1) if m else s.strip()


def videos_from_ids(items):
    out = []
    for x in items:
        vid = parse_id(x)
        if vid:
            out.append((vid, vid))
    return out


# ---------- transcripts (no login required) ----------
Q_TRANSCRIPT = ('query FetchVideoTranscript($videoId: ID!){fetchVideoTranscript(videoId:$videoId){'
                '__typename ... on VideoTranscriptDetails{captions_source_url}}}')


def transcript_captions_url(vid, cookie=None):
    body = {"operationName": "FetchVideoTranscript", "variables": {"videoId": vid}, "query": Q_TRANSCRIPT}
    d = json.load(_req(GQL, body, cookie, timeout=60))
    node = d.get("data", {}).get("fetchVideoTranscript") or {}
    return node.get("captions_source_url")


def vtt_to_text(vtt):
    out = []
    for ln in vtt.splitlines():
        ln = ln.strip()
        if not ln or ln == "WEBVTT" or ln.isdigit() or "-->" in ln:
            continue
        out.append(re.sub(r"</?v[^>]*>", "", ln))   # strip <v speaker> tags
    return " ".join(out)


# ---------- video (login required) ----------
def raw_cdn_url(vid, cookie):
    d = gql('query{getVideo(id:"%s"){... on RegularUserVideo{rawCdnUrl{url}}}}' % vid, cookie)
    node = (d.get("data", {}).get("getVideo") or {}).get("rawCdnUrl") or {}
    return node.get("url")


def _localize(baseurl, name, qs, cookie, tmp, fn):
    """Fetch an HLS media playlist and rewrite each segment line to an absolute, signed URL."""
    body = _req(f"{baseurl}/{name}?{qs}", cookie=cookie).read().decode("utf-8", "replace")
    out = [f"{baseurl}/{s.strip()}?{qs}" if s.strip() and not s.startswith("#") else s
           for s in body.splitlines()]
    p = os.path.join(tmp, fn)
    open(p, "w").write("\n".join(out))
    return p


def download_video(vid, outfile, cookie, ffmpeg):
    murl = raw_cdn_url(vid, cookie)
    if not murl:
        return "no access (check your cookie, or the video may be deleted)"
    path, qs = murl.split("?", 1)
    # Every video (HLS or DASH) exposes an HLS playlist under /resource/hls/,
    # and the CloudFront policy is a wildcard over /resource/* so one signature
    # covers the master, the media playlists and every segment.
    hls = path.split("/resource/")[0] + "/resource/hls"
    master = _req(f"{hls}/playlist.m3u8?{qs}", cookie=cookie).read().decode("utf-8", "replace")

    variants, audio, lines = [], None, master.splitlines()
    for i, ln in enumerate(lines):
        if ln.startswith("#EXT-X-MEDIA") and "TYPE=AUDIO" in ln:
            m = re.search(r'URI="([^"]+)"', ln)
            audio = m.group(1) if m else audio
        if ln.startswith("#EXT-X-STREAM-INF"):
            bw = int(re.search(r"BANDWIDTH=(\d+)", ln).group(1))
            variants.append((bw, lines[i + 1].strip()))
    if not variants:
        return "no video renditions found"
    vuri = sorted(variants)[-1][1]                    # highest bitrate

    tmp = tempfile.mkdtemp(prefix="loom_")
    try:
        _localize(hls, vuri, qs, cookie, tmp, "video.m3u8")
        m = ["#EXTM3U", "#EXT-X-VERSION:3"]
        if audio:
            _localize(hls, audio, qs, cookie, tmp, "audio.m3u8")
            m += ['#EXT-X-MEDIA:TYPE=AUDIO,GROUP-ID="a",NAME="a",DEFAULT=YES,URI="audio.m3u8"',
                  '#EXT-X-STREAM-INF:BANDWIDTH=1,AUDIO="a"', "video.m3u8"]
        else:
            m += ["#EXT-X-STREAM-INF:BANDWIDTH=1", "video.m3u8"]
        mp = os.path.join(tmp, "master.m3u8")
        open(mp, "w").write("\n".join(m) + "\n")
        cmd = [ffmpeg, "-y", "-protocol_whitelist", "file,https,tls,tcp,crypto",
               "-allowed_extensions", "ALL", "-i", mp, "-c", "copy", "-movflags", "+faststart", outfile]
        r = subprocess.run(cmd, capture_output=True, text=True)
        if r.returncode != 0 or not os.path.exists(outfile):
            return "ffmpeg error: " + ((r.stderr.strip().splitlines() or ["?"])[-1][:120])
        return "ok %.1fMB" % (os.path.getsize(outfile) / 1e6)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


# ---------- driver ----------
def safe(n):
    return re.sub(r"[^\w\- ]", "", n).strip()[:80] or "video"


def get_cookie(args):
    if args.cookie:
        return args.cookie
    if args.cookie_file:
        return open(os.path.expanduser(args.cookie_file)).read().strip()
    return os.environ.get("LOOM_COOKIE")


def main():
    ap = argparse.ArgumentParser(description="Export your Loom account: transcripts + MP4s.")
    src = ap.add_mutually_exclusive_group(required=True)
    src.add_argument("--data", help="Path to your Loom data-export JSON (enumerates all videos)")
    src.add_argument("--ids", help="Comma-separated video IDs or share URLs")
    src.add_argument("--ids-file", help="File with one video ID or share URL per line")
    ap.add_argument("--out", default="./loom-export", help="Output directory (default ./loom-export)")
    ap.add_argument("--what", choices=["all", "transcripts", "videos"], default="all",
                    help="What to export (default: all)")
    ap.add_argument("--cookie", help="Loom cookie header value (or set LOOM_COOKIE env)")
    ap.add_argument("--cookie-file", help="File containing the cookie header value")
    ap.add_argument("--limit", type=int, help="Only process the first N videos (for testing)")
    args = ap.parse_args()

    if args.data:
        vids = videos_from_data(args.data)
    elif args.ids:
        vids = videos_from_ids(args.ids.split(","))
    else:
        vids = videos_from_ids([l for l in open(os.path.expanduser(args.ids_file)) if l.strip()])
    if args.limit:
        vids = vids[: args.limit]
    if not vids:
        sys.exit("No videos found in the given source.")

    out = os.path.expanduser(args.out)
    tdir, vdir, mdir = (os.path.join(out, d) for d in ("transcripts", "vtt", "mp4"))
    for d in (out, tdir, vdir, mdir):
        os.makedirs(d, exist_ok=True)

    do_tx = args.what in ("all", "transcripts")
    do_vid = args.what in ("all", "videos")

    cookie = get_cookie(args)
    ffmpeg = shutil.which("ffmpeg")
    if do_vid:
        if not cookie:
            sys.exit("Downloading videos needs your Loom cookie. Pass --cookie / --cookie-file "
                     "or set LOOM_COOKIE. (Transcripts work without it: use --what transcripts.)")
        if not ffmpeg:
            sys.exit("ffmpeg not found on PATH. Install it (see README) or use --what transcripts.")

    print(f"{len(vids)} videos -> {out}  (transcripts={do_tx}, videos={do_vid})", flush=True)
    rows = []
    for i, (vid, name) in enumerate(vids, 1):
        fn = f"{safe(name)}__{vid[:8]}"
        share = f"https://www.loom.com/share/{vid}"
        tx_status = vid_status = ""
        if do_tx:
            tp = os.path.join(tdir, fn + ".txt")
            if os.path.exists(tp):
                tx_status = "skip"
            else:
                try:
                    curl = transcript_captions_url(vid, cookie)
                    if curl:
                        vtt = _req(curl, cookie=cookie, timeout=120).read().decode("utf-8", "replace")
                        open(os.path.join(vdir, fn + ".vtt"), "w").write(vtt)
                        open(tp, "w").write(f"{name}\n{share}\n\n{vtt_to_text(vtt)}")
                        tx_status = "ok"
                    else:
                        tx_status = "no-transcript"
                except Exception as e:
                    tx_status = "err:" + str(e)[:60]
        if do_vid:
            vp = os.path.join(mdir, fn + ".mp4")
            if os.path.exists(vp) and os.path.getsize(vp) > 50000:
                vid_status = "skip"
            else:
                try:
                    vid_status = download_video(vid, vp, cookie, ffmpeg)
                except Exception as e:
                    vid_status = "err:" + str(e)[:60]
        rows.append([vid, share, name, tx_status, vid_status])
        print(f"[{i}/{len(vids)}] tx={tx_status or '-'} vid={vid_status or '-'}  {name[:60]}", flush=True)

    with open(os.path.join(out, "manifest.csv"), "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["id", "share_url", "name", "transcript", "video"])
        w.writerows(rows)
    print(f"Done. Manifest: {os.path.join(out, 'manifest.csv')}", flush=True)


if __name__ == "__main__":
    main()
