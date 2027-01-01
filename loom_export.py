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
import argparse, os, sys, json, csv, re, subprocess, tempfile, shutil, time
import urllib.request, urllib.error, unicodedata, sqlite3, glob

GQL = "https://www.loom.com/graphql"
TTY = sys.stdout.isatty()


# ---------- progress output ----------
def log(msg):
    """Print a status line (clears any in-place progress bar first)."""
    if TTY:
        sys.stdout.write("\r\033[K")
    print(msg, flush=True)


def fmt_t(sec):
    sec = int(round(max(sec, 0)))
    h, r = divmod(sec, 3600)
    m, s = divmod(r, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m:02d}:{s:02d}"


class Progress:
    """Renders ffmpeg -progress output. In-place on a terminal, periodic lines otherwise."""
    def __init__(self, total_sec):
        self.total = total_sec
        self.start = time.time()
        self.last = 0.0
        self.interval = 0.5 if TTY else 15.0

    def update(self, p, final=False):
        now = time.time()
        if not final and now - self.last < self.interval:
            return
        self.last = now
        us = p.get("out_time_us") or p.get("out_time_ms") or "0"   # both are microseconds
        try:
            pos = max(int(us), 0) / 1e6
        except ValueError:
            pos = 0.0
        try:
            size = int(p.get("total_size", 0)) / 1e6
        except ValueError:
            size = 0.0
        speed = p.get("speed", "").strip() or "?"
        el = now - self.start
        if self.total:
            pct = min(pos / self.total, 1.0)
            bar = "#" * int(pct * 20)
            eta = fmt_t(el / pct - el) if pct > 0.01 else "--:--"
            line = (f"    [{bar:<20}] {pct*100:5.1f}%  {fmt_t(pos)}/{fmt_t(self.total)}"
                    f"  {size:7.1f}MB  {speed:>6}  ETA {eta}")
        else:
            line = f"    {fmt_t(pos)} muxed  {size:7.1f}MB  {speed:>6}  elapsed {fmt_t(el)}"
        if TTY:
            sys.stdout.write("\r\033[K" + line)
            sys.stdout.flush()
        else:
            print(line, flush=True)

    def done(self):
        if TTY:
            sys.stdout.write("\r\033[K")
            sys.stdout.flush()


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
    """Read Loom's account data-export JSON (Settings -> export). Returns [(id, name, entry)]."""
    d = json.load(open(os.path.expanduser(path)))
    vids = d.get("videos") or d.get("data", {}).get("videos") or []
    return [(v["id"], v.get("name") or v["id"], v) for v in vids if v.get("id")]


def parse_id(s):
    m = re.search(r"([0-9a-f]{32})", s)          # matches a bare id or a share/embed URL
    return m.group(1) if m else s.strip()


def video_length(entry):
    """Playable length in seconds from a data-export entry, or None if unknown."""
    for k in ("playable_duration", "source_duration"):
        try:
            return float((entry or {})[k])
        except (KeyError, TypeError, ValueError):
            pass
    return None


def videos_from_ids(items):
    out = []
    for x in items:
        vid = parse_id(x)
        if vid:
            out.append((vid, vid, None))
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
    duration = sum(float(x) for x in re.findall(r"#EXTINF:([\d.]+)", body))
    return p, duration


def download_video(vid, outfile, cookie, ffmpeg):
    log("  video: resolving stream...")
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

    log(f"  video: fetching playlists ({len(variants)} renditions, using {sorted(variants)[-1][0] // 1000} kbps)")
    # Write to <name>.mp4.part and rename only on success, so an interrupted or failed
    # run never leaves a truncated .mp4 that a later run would mistake for finished.
    part = outfile + ".part"
    tmp = tempfile.mkdtemp(prefix="loom_")
    try:
        _, duration = _localize(hls, vuri, qs, cookie, tmp, "video.m3u8")
        m = ["#EXTM3U", "#EXT-X-VERSION:3"]
        if audio:
            _localize(hls, audio, qs, cookie, tmp, "audio.m3u8")
            m += ['#EXT-X-MEDIA:TYPE=AUDIO,GROUP-ID="a",NAME="a",DEFAULT=YES,URI="audio.m3u8"',
                  '#EXT-X-STREAM-INF:BANDWIDTH=1,AUDIO="a"', "video.m3u8"]
        else:
            m += ["#EXT-X-STREAM-INF:BANDWIDTH=1", "video.m3u8"]
        mp = os.path.join(tmp, "master.m3u8")
        open(mp, "w").write("\n".join(m) + "\n")
        cmd = [ffmpeg, "-y", "-nostats", "-progress", "pipe:1",
               "-protocol_whitelist", "file,https,tls,tcp,crypto",
               "-allowed_extensions", "ALL", "-i", mp, "-c", "copy", "-movflags", "+faststart",
               "-f", "mp4", part]
        log(f"  video: downloading {fmt_t(duration) if duration else 'unknown length'} with ffmpeg...")
        errpath = os.path.join(tmp, "ffmpeg.log")
        prog, state = Progress(duration), {}
        with open(errpath, "w") as errf:
            proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=errf, text=True)
            try:
                for line in proc.stdout:               # key=value lines; each block ends with progress=...
                    k, _, v = line.strip().partition("=")
                    state[k] = v
                    if k == "progress":
                        prog.update(state, final=(v == "end"))
                proc.wait()
            except BaseException:
                proc.kill()
                proc.wait()
                raise
            finally:
                prog.done()
        if proc.returncode != 0 or not os.path.exists(part):
            err = open(errpath, errors="replace").read().strip().splitlines() or ["?"]
            return "ffmpeg error: " + err[-1][:120]
        os.replace(part, outfile)                      # atomic on the same filesystem
        return "ok %.1fMB" % (os.path.getsize(outfile) / 1e6)
    finally:
        if os.path.exists(part):
            try:
                os.remove(part)                        # failed/interrupted: discard the partial file
            except OSError:
                pass
        shutil.rmtree(tmp, ignore_errors=True)


# ---------- driver ----------
def safe(n):
    """Filesystem-safe name: ASCII letters, digits, '-' and '_' only.

    Accents are folded (cafe from café), apostrophes dropped (Lets from Let's), and every
    other run of spaces/punctuation becomes one '_'. Deterministic, so reruns find and
    skip files they already wrote.
    """
    n = unicodedata.normalize("NFKD", n).encode("ascii", "ignore").decode()
    n = re.sub(r"['\u2019`]", "", n)
    n = re.sub(r"[^A-Za-z0-9-]+", "_", n)
    n = re.sub(r"_*-_*", "-", n)                      # "a - b" -> "a-b", not "a_-_b"
    return n[:80].strip("_-") or "video"


def firefox_profile_dirs():
    """Candidate Firefox profile directories on macOS, Linux (incl. snap/flatpak) and Windows."""
    home = os.path.expanduser("~")
    roots = [
        os.path.join(home, "Library", "Application Support", "Firefox", "Profiles"),
        os.path.join(home, ".mozilla", "firefox"),
        os.path.join(home, "snap", "firefox", "common", ".mozilla", "firefox"),
        os.path.join(home, ".var", "app", "org.mozilla.firefox", ".mozilla", "firefox"),
    ]
    if os.environ.get("APPDATA"):
        roots.append(os.path.join(os.environ["APPDATA"], "Mozilla", "Firefox", "Profiles"))
    return [os.path.dirname(db) for r in roots for db in glob.glob(os.path.join(r, "*", "cookies.sqlite"))]


# Cookies the browser would send to https://www.loom.com (where the GraphQL API lives).
LOOM_COOKIE_HOSTS = ("loom.com", ".loom.com", "www.loom.com", ".www.loom.com")


def firefox_loom_cookie():
    """Build a Loom cookie header from your logged-in Firefox session. Returns (header, profile_dir).

    Firefox keeps cookies.sqlite locked and holds recent writes in cookies.sqlite-wal, so copy
    both to a temp dir and read the copy. Picks the profile with the most recently used Loom login.
    """
    profiles = firefox_profile_dirs()
    if not profiles:
        sys.exit("--get-cookies-from-browser: no Firefox profile found. Is Firefox installed?")
    now = time.time()
    best = None                                        # (last_accessed, header, profile)
    for prof in profiles:
        tmp = tempfile.mkdtemp(prefix="loom_ff_")
        try:
            for suffix in ("", "-wal"):
                src = os.path.join(prof, "cookies.sqlite" + suffix)
                if os.path.exists(src):
                    shutil.copy2(src, os.path.join(tmp, "cookies.sqlite" + suffix))
            con = sqlite3.connect(os.path.join(tmp, "cookies.sqlite"))
            try:
                q = "SELECT host, name, value, expiry, lastAccessed FROM moz_cookies WHERE host IN (%s)"
                rows = con.execute(q % ",".join("?" * len(LOOM_COOKIE_HOSTS)), LOOM_COOKIE_HOSTS).fetchall()
            finally:
                con.close()
        except sqlite3.Error:
            continue
        finally:
            shutil.rmtree(tmp, ignore_errors=True)
        jar, last = {}, 0
        # Less specific hosts first so www.loom.com values win on a name clash.
        for host, name, value, expiry, accessed in sorted(rows, key=lambda r: "www" in r[0]):
            exp = expiry / 1000 if expiry > 1e11 else expiry   # newer Firefox stores ms
            if exp and exp < now:
                continue
            jar[name] = value
            if name == "connect.sid":
                last = max(last, accessed or 0)
        if "connect.sid" in jar and (best is None or last > best[0]):
            best = (last, "; ".join(f"{k}={v}" for k, v in jar.items()), prof)
    if not best:
        sys.exit("--get-cookies-from-browser: no Loom login found in Firefox. Log in at "
                 "https://www.loom.com in Firefox, then run this again.")
    return best[1], best[2]


def get_cookie(args):
    if args.get_cookies_from_browser:
        cookie, prof = firefox_loom_cookie()
        print(f"Using Loom login from Firefox profile: {os.path.basename(prof)}", flush=True)
        return cookie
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
    ck = ap.add_mutually_exclusive_group()
    ck.add_argument("--cookie", help="Loom cookie header value (or set LOOM_COOKIE env)")
    ck.add_argument("--cookie-file", help="File containing the cookie header value")
    ck.add_argument("--get-cookies-from-browser", action="store_true",
                    help="Read your Loom login from Firefox (log in at loom.com in Firefox first)")
    ap.add_argument("--limit", type=int, help="Only process the first N videos (for testing)")
    ap.add_argument("--skip-ids", help="Comma-separated video IDs or share URLs to leave out")
    ap.add_argument("--max-length", type=float, metavar="MINUTES",
                    help="Leave out videos longer than MINUTES (uses lengths from --data)")
    ap.add_argument("--layout", choices=["by-type", "by-video"], default="by-type",
                    help="by-type (default): OUT/mp4, OUT/transcripts, OUT/vtt. "
                         "by-video: one folder per video, OUT/<name>_<id>/, holding its .mp4, "
                         ".txt, .vtt and metadata.json")
    args = ap.parse_args()

    if args.data:
        vids = videos_from_data(args.data)
    elif args.ids:
        vids = videos_from_ids(args.ids.split(","))
    else:
        vids = videos_from_ids([l for l in open(os.path.expanduser(args.ids_file)) if l.strip()])
    skipped = []                                        # (vid, name, reason)
    if args.skip_ids or args.max_length is not None:
        skip = {parse_id(x) for x in (args.skip_ids or "").split(",") if x.strip()}
        keep, unknown = [], 0
        for vid, name, entry in vids:
            length = video_length(entry)
            if vid in skip:
                skipped.append((vid, name, "skipped: --skip-ids"))
            elif args.max_length is not None and length and length > args.max_length * 60:
                skipped.append((vid, name, f"skipped: {fmt_t(length)} > --max-length {args.max_length:g}m"))
            else:
                keep.append((vid, name, entry))
                unknown += args.max_length is not None and not length
        vids = keep
        for vid, name, why in skipped:
            print(f"{why}: {name[:60]}  ({vid})", flush=True)
        if unknown:
            print(f"Note: --max-length can't check {unknown} video(s) with no length "
                  "(only --data provides lengths); they will be downloaded.", flush=True)
    if args.limit:
        vids = vids[: args.limit]
    if not vids:
        sys.exit("No videos left to process.")

    out = os.path.expanduser(args.out)
    by_video = args.layout == "by-video"
    os.makedirs(out, exist_ok=True)
    if not by_video:
        tdir, vdir, mdir = (os.path.join(out, d) for d in ("transcripts", "vtt", "mp4"))
        for d in (tdir, vdir, mdir):
            os.makedirs(d, exist_ok=True)

    do_tx = args.what in ("all", "transcripts")
    do_vid = args.what in ("all", "videos")

    cookie = get_cookie(args)
    ffmpeg = shutil.which("ffmpeg")
    if do_vid:
        if not cookie:
            sys.exit("Downloading videos needs your Loom cookie. Pass --get-cookies-from-browser "
                     "(Firefox), --cookie / --cookie-file, or set LOOM_COOKIE. "
                     "(Transcripts work without it: use --what transcripts.)")
        if not ffmpeg:
            sys.exit("ffmpeg not found on PATH. Install it (see README) or use --what transcripts.")

    print(f"{len(vids)} videos -> {out}  (transcripts={do_tx}, videos={do_vid}, layout={args.layout})",
          flush=True)
    rows = [[vid, f"https://www.loom.com/share/{vid}", name, why, why, ""] for vid, name, why in skipped]
    t_all = time.time()
    for i, (vid, name, entry) in enumerate(vids, 1):
        t_vid = time.time()
        log(f"[{i}/{len(vids)}] {name[:70]}  ({vid})")
        fn = f"{safe(name)}_{vid[:8]}"
        share = f"https://www.loom.com/share/{vid}"
        if by_video:
            tdir = vdir = mdir = os.path.join(out, fn)
            os.makedirs(tdir, exist_ok=True)
            meta = {"id": vid, "name": name, "share_url": share}
            if entry:
                meta["loom_export"] = entry             # full record from the data-export JSON
            with open(os.path.join(tdir, "metadata.json"), "w") as f:
                json.dump(meta, f, indent=2, ensure_ascii=False)
        tx_status = vid_status = ""
        if do_tx:
            tp = os.path.join(tdir, fn + ".txt")
            if os.path.exists(tp):
                tx_status = "skip"
            else:
                log("  transcript: fetching...")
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
        rows.append([vid, share, name, tx_status, vid_status, fn if by_video else ""])
        log(f"  => tx={tx_status or '-'} vid={vid_status or '-'}  ({fmt_t(time.time() - t_vid)}, "
            f"total {fmt_t(time.time() - t_all)})")

    with open(os.path.join(out, "manifest.csv"), "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["id", "share_url", "name", "transcript", "video", "folder"])
        w.writerows(rows)
    print(f"Done. Manifest: {os.path.join(out, 'manifest.csv')}", flush=True)


if __name__ == "__main__":
    main()
