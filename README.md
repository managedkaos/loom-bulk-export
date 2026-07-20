# loom-bulk-export

**Export your entire Loom account — every video as an MP4, plus full transcripts — in one command.**

Loom lets you request a JSON export of your account *metadata*, but there is **no built-in way to bulk-download the actual videos or their transcripts**. If you're leaving Loom, closing an account, or just want a local archive, you're stuck downloading videos one at a time by hand. This tool fixes that.

- 🎞️ **Videos → MP4.** Loom serves videos as adaptive HLS/DASH streams. This tool resolves the signed stream for each video and muxes audio + video into a normal `.mp4` with ffmpeg.
- 📝 **Transcripts → text + VTT.** Pulled straight from Loom's caption endpoint. **No login required** for transcripts.
- 📁 **Whole account or a hand-picked list.** Point it at your Loom data-export JSON to grab everything, or pass a list of share links.
- 🐍 **No dependencies.** Pure Python standard library + ffmpeg. One file.

> **Use it on your own account.** It only accesses videos your own logged-in session can already see. Please respect [Loom's Terms of Service](https://www.loom.com/terms) — this is a personal data-portability / backup tool, not a way to scrape other people's videos.

---

## Requirements

- **Python 3.8+**
- **ffmpeg** (only needed for video download; transcripts work without it)
  - macOS: `brew install ffmpeg`
  - Debian/Ubuntu: `sudo apt install ffmpeg`
  - Windows: `winget install Gyan.FFmpeg` (or download from [ffmpeg.org](https://ffmpeg.org/download.html))

## Install

```bash
git clone https://github.com/camupton/loom-bulk-export.git
cd loom-bulk-export
```

That's it — `loom_export.py` has no pip dependencies.

---

## Quick start

### 1. Get the list of your videos (a Loom data export)

You don't strictly need this — you can pass share links directly (see below) — but it's the easy way to grab your **whole account**.

1. In Loom, go to **Settings → account/privacy** and request a **data export** (Loom emails you a `.json` file, often named `my-loom-data.json`).
2. Save it somewhere handy.

### 2. Export transcripts (no login needed)

```bash
python3 loom_export.py --data ~/Downloads/my-loom-data.json --what transcripts
```

Outputs `loom-export/transcripts/*.txt` (title + link + full text) and `loom-export/vtt/*.vtt` (timestamped captions).

### 3. Export videos (needs your session cookie)

```bash
export LOOM_COOKIE='paste-your-cookie-here'   # see "Getting your cookie" below
python3 loom_export.py --data ~/Downloads/my-loom-data.json --what videos
```

Outputs `loom-export/mp4/*.mp4`. Or run `--what all` (the default) to do transcripts **and** videos in one pass. A `manifest.csv` is written with the status of every item.

### Without a data export — just some links

```bash
python3 loom_export.py --ids "https://www.loom.com/share/abc...,https://www.loom.com/share/def..."
# or one per line in a file:
python3 loom_export.py --ids-file my-links.txt
```

### Handy flags

| Flag | Meaning |
|---|---|
| `--what all\|transcripts\|videos` | What to export (default `all`) |
| `--out DIR` | Output directory (default `./loom-export`) |
| `--limit N` | Only the first N videos (good for a test run) |
| `--cookie-file PATH` | Read the cookie from a file instead of the env var |

---

## Getting your Loom cookie (for video download only)

Video download needs to prove you're logged in. You give the tool your browser's Loom **session cookie**. The single cookie that matters is `connect.sid`, but the easiest thing is to copy the whole `cookie:` header.

> ⚠️ **Your cookie is a live login to your Loom account.** Treat it like a password. Don't paste it into random websites or share it. This tool only sends it to `loom.com`. When you're done, **log out of Loom** to invalidate the session.

**Chrome / Edge / Brave:**

1. Log in at [loom.com](https://www.loom.com) and open your video library.
2. Open DevTools: **F12** (or `Cmd+Option+I` on Mac).
3. Click the **Network** tab, then reload the page (`Cmd/Ctrl+R`).
4. Tick **Disable cache** (so full headers show).
5. In the filter box type `graphql`, and click any request to **www.loom.com**.
   (If none appear, click the **Doc** filter and pick the top `www.loom.com` request.)
6. Scroll to **Request Headers** → copy the whole value after **`cookie:`**.

**Firefox** is the same idea: Network tab → a `www.loom.com` request → Headers → Request Headers → `Cookie`.

Then either:

```bash
export LOOM_COOKIE='connect.sid=...; other=...'      # the value you copied
```

or save it to a file and use `--cookie-file`:

```bash
echo 'connect.sid=...; other=...' > loom-cookie.txt
python3 loom_export.py --data my-loom-data.json --cookie-file loom-cookie.txt
```

(`loom-cookie.txt` is git-ignored by default — don't commit it.)

---

## How it works

- **Transcripts:** Loom's public GraphQL `fetchVideoTranscript` returns a signed CloudFront URL to a `.vtt` caption file. The tool downloads it and also writes a clean plain-text version. No auth needed.
- **Videos:** the authenticated GraphQL `getVideo { rawCdnUrl { url } }` returns a signed manifest. Every video — whether Loom stored it as HLS or DASH — also exposes an **HLS** playlist under `…/resource/hls/`, and the CloudFront policy is a **wildcard over `…/resource/*`**, so one signature covers the master playlist, the media playlists and every segment. The tool rewrites the media playlists to use absolute, signed segment URLs, builds a local HLS master, and hands it to **ffmpeg** to mux into a single `.mp4`.

## Notes & limits

- It uses Loom's **undocumented internal endpoints**. They can change without notice — if a step breaks, open an issue.
- It only downloads what **your** session can access. It can't reach other people's private videos.
- Large libraries take a while (each video is fetched then muxed). Re-running **skips** anything already downloaded, so it's safe to resume.
- Password-protected videos aren't handled.

## License

[MIT](LICENSE) © Cameron Upton. Provided as-is, with no warranty. You are responsible for complying with Loom's Terms of Service.
