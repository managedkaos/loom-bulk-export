# loom-bulk-export

**Export your entire Loom account — every video as an MP4, plus full transcripts — in one command.**

Loom lets you request a JSON export of your account *metadata*, but there is **no built-in way to bulk-download the actual videos or their transcripts**. If you're leaving Loom, closing an account, or just want a local archive, you're stuck downloading videos one at a time by hand. This tool fixes that.

- 🎞️ **Videos → MP4.** Loom serves videos as adaptive HLS/DASH streams. This tool resolves the signed stream for each video and muxes audio + video into a normal `.mp4` with ffmpeg.
- 📝 **Transcripts → text + VTT.** Pulled straight from Loom's caption endpoint. **No login required** for transcripts.
- 📁 **Whole account or a hand-picked list.** Point it at your Loom data-export JSON to grab everything, or pass a list of share links.
- 🗂️ **Organize by type or by video.** Keep MP4s, transcripts and captions in separate folders, or give each video its own folder with its metadata.
- 📊 **Live progress.** A status line for each step, and a progress bar with percent, MB and ETA while each video downloads.
- 🔁 **Safe to interrupt and resume.** Partial downloads are never mistaken for finished ones, so re-running picks up where it stopped.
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

> Some videos (for example, ones shared only inside a workspace) report `no-transcript` without a login. Pass your cookie (see step 3) and they come through.

### 3. Export videos (needs your session cookie)

```bash
export LOOM_COOKIE='paste-your-cookie-here'   # see "Getting your cookie" below
python3 loom_export.py --data ~/Downloads/my-loom-data.json --what videos
```

Outputs `loom-export/mp4/*.mp4`. Or run `--what all` (the default) to do transcripts **and** videos in one pass. A `manifest.csv` is written with the status of every item.

### One folder per video

```bash
python3 loom_export.py --data my-loom-data.json --cookie-file loom-cookie.txt --layout by-video
```

See [Output layout](#output-layout) below.

### Run from anywhere

The script can live in this repo while your data stays somewhere else. Relative paths (`--data`, `--cookie-file`, `--out`) are resolved from the directory you run it **in**, so keep your data-export JSON and cookie in an archive folder and run:

```bash
cd /path/to/my-loom-archive
python3 ~/path/to/loom-bulk-export/loom_export.py --data my-loom-data.json --cookie-file loom-cookie.txt --layout by-video
```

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
| `--layout by-type\|by-video` | Folder structure (default `by-type`; see [Output layout](#output-layout)) |
| `--out DIR` | Output directory (default `./loom-export`) |
| `--limit N` | Only the first N videos (good for a test run) |
| `--skip-ids ID,ID,...` | Leave out these videos (IDs or share links). They're listed in `manifest.csv` as skipped |
| `--max-length MINUTES` | Leave out videos longer than MINUTES. Needs `--data`, which is where the lengths come from |
| `--cookie-file PATH` | Read the cookie from a file instead of the env var |
| `--get-cookies-from-browser` | Read your Loom login straight from Firefox (see [below](#easiest-read-it-from-firefox)) |
| `--cookie VALUE` | Pass the cookie directly (it will end up in your shell history; prefer `--cookie-file`) |

---

## Output layout

**`--layout by-type`** (default): one folder per kind of file.

```
loom-export/
  manifest.csv
  mp4/          Weekly_Sync_Recap_b7f31857.mp4
  transcripts/  Weekly_Sync_Recap_b7f31857.txt
  vtt/          Weekly_Sync_Recap_b7f31857.vtt
```

**`--layout by-video`**: one folder per video, with everything for that video together.

```
loom-export/
  manifest.csv
  Weekly_Sync_Recap_b7f31857/
    Weekly_Sync_Recap_b7f31857.mp4
    Weekly_Sync_Recap_b7f31857.txt
    Weekly_Sync_Recap_b7f31857.vtt
    metadata.json
```

`metadata.json` has the video's ID, name and share link. With `--data`, it also has the video's full record from your Loom data export (description, created date, duration, folder, privacy and so on). `manifest.csv` gets a `folder` column pointing at each video's folder.

**File names** are built from the video title plus the first 8 characters of its ID. They contain only letters, digits, `-` and `_`:

- Spaces and runs of punctuation become a single `_`.
- Accented letters are folded (`Café` → `Cafe`).
- Apostrophes are dropped (`Let's` → `Lets`).
- Names are cut to 80 characters before the ID is added.

`Q3 Review — Café / Résumé (final)` becomes `Q3_Review_Cafe_Resume_final_<id>`. The ID suffix keeps names unique even when two videos share a title. Don't rename the files yourself: the tool finds finished work by these exact names, and renamed files get downloaded again.

## Progress output

Each video prints a header, a line for each step, and a result with the time taken:

```
[3/120] Weekly sync recap  (b7f31857...)
  transcript: fetching...
  video: resolving stream...
  video: fetching playlists (4 renditions, using 2500 kbps)
  video: downloading 42:17 with ffmpeg...
    [#########           ]  46.4%  19:37/42:17   118.2MB   3.1x  ETA 07:12
  => tx=ok vid=ok 253.4MB  (14:05, total 31:40)
```

In a terminal, the progress bar updates in place. When the output goes to a file or pipe (for example `... 2>&1 | tee export.log`), it prints a progress line every 15 seconds instead.

---

## Getting your Loom cookie (for video download only)

Video download needs to prove you're logged in. You give the tool your browser's Loom **session cookie**. The single cookie that matters is `connect.sid`, but the easiest thing is to copy the whole `cookie:` header.

### Easiest: read it from Firefox

Log in at [loom.com](https://www.loom.com) in **Firefox**, then add `--get-cookies-from-browser`:

```bash
python3 loom_export.py --data my-loom-data.json --get-cookies-from-browser
```

- The tool reads the Loom cookies from Firefox's cookie database each time it runs. It never writes them to disk.
- When your session expires, log in to Loom in Firefox again and re-run. There's no file to update.
- It checks every Firefox profile and uses the one with the most recently used Loom login.
- It works while Firefox is open, on macOS, Linux and Windows.

Only Firefox is supported. Chrome, Edge and Brave encrypt their cookies, and decrypting them would need a third-party package, so for those browsers copy the cookie by hand as shown below.

### By hand, from DevTools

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
- Videos download to `<name>.mp4.part` and are renamed to `.mp4` only when ffmpeg finishes successfully. If a download fails or you press **Ctrl-C**, the partial file is deleted, so a re-run never skips a half-finished video.
- Use the same `--layout` on every run. The tool only looks for finished files in the current layout's folders, so switching layouts downloads everything again.
- Password-protected videos aren't handled.

## License

[MIT](LICENSE) © Cameron Upton. Provided as-is, with no warranty. You are responsible for complying with Loom's Terms of Service.
