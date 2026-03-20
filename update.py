"""
update.py - Detective Conan index.html sync utility.

This file patches index.html with DoodStream links and StreamP2P links,
and can also do a bulk sync by reading provider APIs.

Added features:
- Local video file upload and processing
- Local subtitle file (srt/ass) upload and matching
- Personal torrent file processing
- Improved error handling and logging
"""

import argparse
import glob
import json
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import requests

from conan_utils import (
    xor_encrypt,
    is_video_file,
    is_subtitle_file,
    is_torrent_file,
    get_file_extension,
)

DOODSTREAM_API_KEY = os.environ.get("DOODSTREAM_API_KEY", "").strip()
STREAMP2P_API_KEY = os.environ.get("STREAMP2P_API_KEY", "").strip()
STREAMP2P_PLAYER_URL = os.environ.get("STREAMP2P_PLAYER_URL", "").strip()
HTML_FILE = os.environ.get("HTML_FILE", "index.html")
XOR_KEY = "DetectiveConan2024"
STREAM_API_BASE = "https://streamp2p.com/api/v1"

# Default folder IDs (can be overridden via environment)
DEFAULT_HARD_SUB_FOLDER_ID = os.environ.get("HARD_SUB_FOLDER_ID", "thzdkzl93o")
DEFAULT_SOFT_SUB_FOLDER_ID = os.environ.get("SOFT_SUB_FOLDER_ID", "5g3dhh9hmi")

# Video/Subtitle extensions
VIDEO_EXTENSIONS = {".mkv", ".mp4", ".avi", ".m4v", ".mov", ".wmv", ".flv", ".webm"}
SUBTITLE_EXTENSIONS = {".srt", ".ass", ".ssa", ".vtt", ".sub", ".sup"}
TORRENT_EXTENSIONS = {".torrent"}

TITLE_RE = re.compile(
    r"Detective Conan\s*(Movie)?\s*[-\u2013]?\s*(\d+)\s+(HS|SS|DUB)",
    re.IGNORECASE,
)


def read_html() -> str:
    with open(HTML_FILE, "r", encoding="utf-8") as handle:
        return handle.read()


def write_html(content: str) -> None:
    with open(HTML_FILE, "w", encoding="utf-8") as handle:
        handle.write(content)
    print(f"  Saved {HTML_FILE}")


def _replace_block_body(html: str, start_pat: str, end_pat: str, transform) -> str:
    pattern = re.compile(start_pat + r"(?P<body>.*?)" + end_pat, re.DOTALL)
    match = pattern.search(html)
    if not match:
        raise ValueError("Could not find target block in index.html")
    body = match.group("body")
    new_body = transform(body)
    return html[: match.start("body")] + new_body + html[match.end("body"):]


def _episode_line_re(ep: int) -> re.Pattern:
    return re.compile(rf"^(?P<indent>\s*)EP_DB\[{ep}\]\s*=\s*(?P<obj>\{{.*?\}});\s*$", re.MULTILINE)


def _insert_episode_line(html: str, ep: int, obj: dict[str, Any]) -> str:
    line = f"    EP_DB[{ep}] = {json.dumps(obj, ensure_ascii=True)};"
    last_ep = None
    for match in re.finditer(r"^\s*EP_DB\[(\d+)\]\s*=\s*\{.*?\};\s*$", html, re.MULTILINE):
        last_ep = match
    if last_ep:
        insert_at = last_ep.end()
        return html[:insert_at] + "\n" + line + html[insert_at:]

    anchor = re.search(r"^\s*function\s+hasEpisodeLink\s*\(", html, re.MULTILINE)
    if anchor:
        return html[: anchor.start()] + line + "\n" + html[anchor.start():]

    return html + "\n" + line + "\n"


def _update_episode_field(html: str, ep: int, mode: str, field: str, url: str) -> str:
    line_re = _episode_line_re(ep)
    match = line_re.search(html)

    if not match:
        obj = {"original": {}, "remastered": {}}
        obj.setdefault(mode, {})[field] = url
        print(f"  [EP {field.upper()}] Inserted episode {ep}")
        return _insert_episode_line(html, ep, obj)

    obj = json.loads(match.group("obj"))
    obj.setdefault("original", {})
    obj.setdefault("remastered", {})
    obj.setdefault(mode, {})
    obj[mode][field] = url

    indent = match.group("indent")
    new_line = f"{indent}EP_DB[{ep}] = {json.dumps(obj, ensure_ascii=True)};"
    print(f"  [EP {field.upper()}] Updated episode {ep}")
    return html[: match.start()] + new_line + html[match.end():]


def _patch_encrypted_hs(html: str, ep: int, url: str) -> str:
    encrypted = xor_encrypt(url, XOR_KEY)
    entry_re = re.compile(rf"^(\s*){ep}:\s*\".*?\",?\s*$", re.MULTILINE)

    def transform(body: str) -> str:
        new_line = f"      {ep}: \"{encrypted}\","
        if entry_re.search(body):
            return entry_re.sub(new_line, body)
        if body and not body.endswith("\n"):
            body = body + "\n"
        return body + new_line + "\n"

    return _replace_block_body(
        html,
        r"const ENCRYPTED_REMASTERED_HARD\s*=\s*\{\s*\n",
        r"\s*\};",
        transform,
    )


def patch_hs(html: str, ep: int, url: str) -> str:
    html = _update_episode_field(html, ep, "original", "hard", url)
    return _patch_encrypted_hs(html, ep, url)


def patch_ss(html: str, ep: int, url: str) -> str:
    return _update_episode_field(html, ep, "original", "soft", url)


def patch_hs2(html: str, ep: int, url: str) -> str:
    return _update_episode_field(html, ep, "original", "hard2", url)


def patch_ss2(html: str, ep: int, url: str) -> str:
    return _update_episode_field(html, ep, "original", "soft2", url)


def _movie_pattern(num: int, field: str) -> re.Pattern:
    return re.compile(
        rf'^([ \t]*MOVIE_DB\[{num}\]\.original\.{field}\s*=\s*)"[^"]*"(;.*)?\s*$',
        re.MULTILINE,
    )


def _movie_anchor(html: str) -> int:
    anchor = re.search(r"^\s*const\s+EP_DB\s*=\s*\{\};\s*$", html, re.MULTILINE)
    if anchor:
        return anchor.start()
    match = None
    for match in re.finditer(r"^\s*MOVIE_DB\[\d+\]\.original\.(?:hard|soft|hard2|soft2)\s*=.*$", html, re.MULTILINE):
        pass
    if match:
        return match.end() + 1
    return len(html)


def _patch_movie_line(html: str, num: int, field: str, url: str, label: str) -> str:
    pat = _movie_pattern(num, field)
    new_line = f'    MOVIE_DB[{num}].original.{field} = "{url}"; // Movie {num} {label}'
    if pat.search(html):
        print(f"  [MV {label}] Updated movie {num}")
        return pat.sub(new_line, html)
    print(f"  [MV {label}] Inserted movie {num}")
    anchor = _movie_anchor(html)
    return html[:anchor] + new_line + "\n" + html[anchor:]


def patch_movie_hs(html: str, num: int, url: str) -> str:
    return _patch_movie_line(html, num, "hard", url, "HS")


def patch_movie_ss(html: str, num: int, url: str) -> str:
    return _patch_movie_line(html, num, "soft", url, "SS")


def patch_movie_hs2(html: str, num: int, url: str) -> str:
    return _patch_movie_line(html, num, "hard2", url, "HS S2")


def patch_movie_ss2(html: str, num: int, url: str) -> str:
    return _patch_movie_line(html, num, "soft2", url, "SS S2")


def apply_patch(
    ep: int | None = None,
    movie: int | None = None,
    hs_url: str | None = None,
    ss_url: str | None = None,
    hs2_url: str | None = None,
    ss2_url: str | None = None,
) -> None:
    if not hs_url and not ss_url and not hs2_url and not ss2_url:
        print("Nothing to patch.")
        return

    html = read_html()

    if ep is not None:
        if hs_url:
            html = patch_hs(html, ep, hs_url)
        if ss_url:
            html = patch_ss(html, ep, ss_url)
        if hs2_url:
            html = patch_hs2(html, ep, hs2_url)
        if ss2_url:
            html = patch_ss2(html, ep, ss2_url)
    elif movie is not None:
        if hs_url:
            html = patch_movie_hs(html, movie, hs_url)
        if ss_url:
            html = patch_movie_ss(html, movie, ss_url)
        if hs2_url:
            html = patch_movie_hs2(html, movie, hs2_url)
        if ss2_url:
            html = patch_movie_ss2(html, movie, ss2_url)

    write_html(html)


def fetch_all_dood_files() -> list[dict[str, Any]]:
    if not DOODSTREAM_API_KEY:
        return []
    files: list[dict[str, Any]] = []
    page = 1
    while True:
        try:
            resp = requests.get(
                "https://doodapi.co/api/file/list",
                params={"key": DOODSTREAM_API_KEY, "page": page, "per_page": 200},
                timeout=30,
            ).json()
        except Exception as exc:
            print(f"  DoodStream API error (page {page}): {exc}", file=sys.stderr)
            break

        if resp.get("status") != 200:
            break

        result = resp.get("result") or {}
        rows = result.get("results") or []
        if not rows:
            break

        files.extend(rows)
        if page >= int(result.get("pages", 1)):
            break
        page += 1

    return files


def _stream_headers() -> dict[str, str]:
    return {"Authorization": f"Bearer {STREAMP2P_API_KEY}", "Accept": "application/json"}


def _stream_get(path: str, params: dict[str, Any] | None = None) -> Any | None:
    if not STREAMP2P_API_KEY:
        return None
    try:
        response = requests.get(f"{STREAM_API_BASE}{path}", headers=_stream_headers(), params=params, timeout=30)
        response.raise_for_status()
        return response.json()
    except Exception as exc:
        print(f"  StreamP2P API error ({path}): {exc}", file=sys.stderr)
        return None


def _walk_json(value: Any):
    if isinstance(value, dict):
        yield value
        for item in value.values():
            yield from _walk_json(item)
    elif isinstance(value, list):
        for item in value:
            yield from _walk_json(item)


def _collect_urls(value: Any) -> list[str]:
    urls: list[str] = []
    for item in _walk_json(value):
        if isinstance(item, dict):
            for candidate in item.values():
                if isinstance(candidate, str) and candidate.startswith(("http://", "https://")):
                    urls.append(candidate)
        elif isinstance(item, str) and item.startswith(("http://", "https://")):
            urls.append(item)
    deduped: list[str] = []
    seen: set[str] = set()
    for url in urls:
        if url not in seen:
            seen.add(url)
            deduped.append(url)
    return deduped


def _normalize_player_base(value: str | None) -> str | None:
    if not value:
        return None
    raw = str(value).strip()
    if not raw:
        return None
    if not raw.startswith(("http://", "https://")):
        raw = "https://" + raw.lstrip("/")
    parsed = requests.utils.urlparse(raw)
    if not parsed.netloc:
        return None
    return f"{parsed.scheme}://{parsed.netloc}{parsed.path.rstrip('/')}"


def _get_stream_player_base() -> str | None:
    if STREAMP2P_PLAYER_URL:
        normalized = _normalize_player_base(STREAMP2P_PLAYER_URL)
        if normalized:
            return normalized
    payload = _stream_get("/video/player/default")
    if payload is None:
        return None
    for url in _collect_urls(payload):
        normalized = _normalize_player_base(url)
        if normalized:
            return normalized
    for item in _walk_json(payload):
        if not isinstance(item, dict):
            continue
        for key in ("domain", "hostname", "host", "subdomain"):
            candidate = item.get(key)
            if isinstance(candidate, str) and "." in candidate and " " not in candidate:
                normalized = _normalize_player_base(candidate)
                if normalized:
                    return normalized
    return None


def _build_stream_url(video_id: str) -> str | None:
    base = _get_stream_player_base()
    if not base or not video_id:
        return None
    if "#" in base:
        return base.split("#", 1)[0] + f"#{video_id}"
    return base.rstrip("/") + f"/#{video_id}".replace("/#", "#")


def _extract_stream_video_id(value: Any) -> str | None:
    for item in _walk_json(value):
        if not isinstance(item, dict):
            continue
        for key in ("videoId", "video_id", "id"):
            candidate = item.get(key)
            if candidate is not None:
                return str(candidate)
        videos = item.get("videos")
        if isinstance(videos, list) and videos:
            return str(videos[0])
    return None


def _extract_stream_url(value: Any) -> str | None:
    for url in _collect_urls(value):
        lower = url.lower()
        if any(token in lower for token in ("playerp2p.com", "streamp2p.com/e/", "embed", "/play", "#")):
            return url
    return None


def fetch_all_streamp2p_files() -> list[dict[str, Any]]:
    if not STREAMP2P_API_KEY:
        return []
    rows: list[dict[str, Any]] = []
    page = 1
    while True:
        payload = _stream_get("/video/manage", params={"page": page, "perPage": 100})
        if payload is None:
            break
        data = payload.get("data") if isinstance(payload, dict) else None
        if data is None and isinstance(payload, list):
            data = payload
        if not data:
            break
        rows.extend(data)
        metadata = payload.get("metadata") if isinstance(payload, dict) else {}
        max_page = int(metadata.get("maxPage") or metadata.get("pages") or page)
        if page >= max_page:
            break
        page += 1
    return rows


def _sync_sort_key(item: tuple[Any, ...]) -> tuple[int, int, int, str]:
    is_movie, num, kind, _title, _url, server = item
    kind_order = {"HS": 0, "SS": 1, "DUB": 2}.get(kind, 9)
    server_order = 0 if server == "dood" else 1
    return (1 if is_movie else 0, int(num), kind_order * 10 + server_order, str(_title).lower())


def bulk_sync() -> int:
    parsed: list[tuple[Any, ...]] = []

    print("Fetching all DoodStream files...")
    dood_files = fetch_all_dood_files()
    print(f"  Found {len(dood_files)} DoodStream files")
    for row in dood_files:
        title = (row.get("title") or "").strip()
        match = TITLE_RE.search(title)
        if not match:
            continue
        is_movie = bool(match.group(1))
        num = int(match.group(2))
        kind = match.group(3).upper()
        url = row.get("download_url") or row.get("embed_url") or row.get("protected_embed") or ""
        if url:
            parsed.append((is_movie, num, kind, title, url, "dood"))

    if STREAMP2P_API_KEY:
        print("Fetching all StreamP2P files...")
        stream_files = fetch_all_streamp2p_files()
        print(f"  Found {len(stream_files)} StreamP2P files")
        for row in stream_files:
            title = (row.get("name") or row.get("title") or "").strip()
            match = TITLE_RE.search(title)
            if not match:
                continue
            is_movie = bool(match.group(1))
            num = int(match.group(2))
            kind = match.group(3).upper()
            video_id = _extract_stream_video_id(row) or ""
            url = _extract_stream_url(row) or _build_stream_url(video_id) or ""
            if url:
                parsed.append((is_movie, num, kind, title, url, "s2"))

    parsed.sort(key=_sync_sort_key)

    html = read_html()
    patched = 0
    for is_movie, num, kind, title, url, server in parsed:
        if is_movie:
            if kind == "HS":
                html = patch_movie_hs2(html, num, url) if server == "s2" else patch_movie_hs(html, num, url)
            elif kind in ("SS", "DUB"):
                html = patch_movie_ss2(html, num, url) if server == "s2" else patch_movie_ss(html, num, url)
        else:
            if kind == "HS":
                html = patch_hs2(html, num, url) if server == "s2" else patch_hs(html, num, url)
            elif kind in ("SS", "DUB"):
                html = patch_ss2(html, num, url) if server == "s2" else patch_ss(html, num, url)
        patched += 1

    if patched:
        write_html(html)
        print(f"  Bulk sync complete - {patched} entries updated")
    else:
        print("  No matching files found")

    return patched


# ============================================================
# LOCAL FILE PROCESSING - Personal Torrent & Subtitle Support
# ============================================================

def scan_directory_for_files(directory: str) -> tuple[list[str], list[str], list[str]]:
    """
    Scan a directory for video, subtitle, and torrent files.
    Returns: (videos, subtitles, torrents)
    """
    videos = []
    subtitles = []
    torrents = []

    try:
        for root, _, files in os.walk(directory):
            for filename in files:
                filepath = os.path.join(root, filename)
                if is_video_file(filename):
                    videos.append(filepath)
                elif is_subtitle_file(filename):
                    subtitles.append(filepath)
                elif is_torrent_file(filename):
                    torrents.append(filepath)
    except Exception as e:
        print(f"  Error scanning directory: {e}", file=sys.stderr)

    return sorted(videos), sorted(subtitles), sorted(torrents)


def parse_episode_from_filename(filename: str) -> tuple[int | None, bool]:
    """
    Parse episode/movie number from filename.
    Returns: (number, is_movie)
    """
    base = os.path.basename(filename)
    lower = base.lower()

    # Check for movie
    if re.search(r"\b(movie|film)\b", lower):
        match = re.search(r"\b(?:movie|film)\s*[-\u2013]?\s*(\d{1,3})\b", base, re.IGNORECASE)
        if not match:
            match = re.search(r"\b(\d{1,3})\b", base)
        if match:
            return int(match.group(1)), True

    # Check for OVA/Special
    if re.search(r"\b(ova|special)\b", lower):
        match = re.search(r"\b(?:ova|special)\s*[-\u2013]?\s*(\d{1,3})\b", base, re.IGNORECASE)
        if not match:
            match = re.search(r"\b(\d{1,3})\b", base)
        if match:
            return int(match.group(1)), True

    # Check for episode patterns
    patterns = [
        r"Detective Conan\s*[-\u2013]\s*(\d{3,4})\b",
        r"Case Closed\s*[-\u2013]?\s*(\d{3,4})\b",
        r"\b(?:ep|episode|e)\s*(\d{3,4})\b",
        r"\[(\d{3,4})\]",
        r"\b(\d{3,4})\b",
    ]

    for pattern in patterns:
        match = re.search(pattern, base, re.IGNORECASE)
        if match:
            return int(match.group(1)), False

    return None, False


def find_matching_subtitle(video_path: str, subtitle_files: list[str]) -> str | None:
    """
    Find the best matching subtitle file for a video file.
    """
    video_num, video_is_movie = parse_episode_from_filename(video_path)
    if video_num is None:
        return None

    best_match = None
    best_score = -1

    for sub_path in subtitle_files:
        sub_num, sub_is_movie = parse_episode_from_filename(sub_path)
        if sub_num != video_num:
            continue

        score = 0
        # Prefer same type (movie vs episode)
        if sub_is_movie == video_is_movie:
            score += 50
        # Prefer ASS over SRT
        if get_file_extension(sub_path) == 'ass':
            score += 10
        # Prefer English subtitles
        base_lower = os.path.basename(sub_path).lower()
        if 'eng' in base_lower or 'english' in base_lower:
            score += 20

        if score > best_score:
            best_score = score
            best_match = sub_path

    return best_match


def download_torrent_file(torrent_path: str, output_dir: str = ".", select_files: str = "") -> list[str]:
    """
    Download files from a local torrent file using aria2c.
    Returns list of downloaded file paths.
    """
    if not os.path.exists(torrent_path):
        print(f"  Torrent file not found: {torrent_path}", file=sys.stderr)
        return []

    print(f"  Processing torrent: {os.path.basename(torrent_path)}")

    # Create output directory
    os.makedirs(output_dir, exist_ok=True)

    # Get current files before download
    before = set()
    for ext in VIDEO_EXTENSIONS | SUBTITLE_EXTENSIONS:
        before.update(glob.glob(os.path.join(output_dir, f"*{ext}")))

    cmd = [
        "aria2c",
        "--seed-time=0",
        "--max-connection-per-server=4",
        "--split=4",
        "--file-allocation=none",
        "--bt-stop-timeout=300",
        "--enable-dht=true",
        "--enable-peer-exchange=true",
        "--bt-enable-lpd=true",
        "--continue=true",
        "--follow-torrent=true",
        "--dir", output_dir,
        torrent_path,
    ]

    if select_files:
        cmd.insert(-1, f"--select-file={select_files}")
        print(f"  Using SELECT_FILES={select_files}")

    try:
        result = subprocess.run(cmd, capture_output=True, text=True, timeout=7200)
        if result.returncode != 0:
            print(f"  aria2c error: {result.stderr[:500]}", file=sys.stderr)
    except subprocess.TimeoutExpired:
        print("  aria2c timeout", file=sys.stderr)
    except FileNotFoundError:
        print("  aria2c not found - please install aria2", file=sys.stderr)
        return []

    # Find new files
    after = set()
    for ext in VIDEO_EXTENSIONS | SUBTITLE_EXTENSIONS:
        after.update(glob.glob(os.path.join(output_dir, f"*{ext}")))

    new_files = list(after - before)
    print(f"  Downloaded {len(new_files)} file(s)")
    return new_files


def process_local_directory(
    directory: str,
    upload: bool = True,
    hard_sub: bool = True,
    soft_sub: bool = True,
    select_files: str = "",
) -> list[dict[str, Any]]:
    """
    Process local directory containing video/torrent/subtitle files.
    Returns list of processed results.
    """
    print(f"\n=== Processing Local Directory: {directory} ===")

    videos, subtitles, torrents = scan_directory_for_files(directory)
    print(f"  Found {len(videos)} videos, {len(subtitles)} subtitles, {len(torrents)} torrents")

    # Process torrents first
    for torrent in torrents:
        print(f"\n  Processing torrent: {os.path.basename(torrent)}")
        downloaded = download_torrent_file(torrent, directory, select_files)
        for dl in downloaded:
            if is_video_file(dl):
                videos.append(dl)
            elif is_subtitle_file(dl):
                subtitles.append(dl)

    # Deduplicate
    videos = list(set(videos))
    subtitles = list(set(subtitles))

    if not videos:
        print("  No video files found!")
        return []

    results = []
    for video in videos:
        print(f"\n  Processing: {os.path.basename(video)}")
        matched_sub = find_matching_subtitle(video, subtitles)

        result = {
            "file": video,
            "number": None,
            "is_movie": False,
            "subtitle": matched_sub,
            "hs_url": None,
            "ss_url": None,
        }

        # Parse episode number
        num, is_movie = parse_episode_from_filename(video)
        result["number"] = num
        result["is_movie"] = is_movie

        print(f"    Detected: {'Movie' if is_movie else 'Episode'} {num}")

        if matched_sub:
            print(f"    Matched subtitle: {os.path.basename(matched_sub)}")

        results.append(result)

    return results


def upload_local_file(
    file_path: str,
    title: str,
    folder_id: str = "",
    folder_type: str = "soft",
) -> str | None:
    """
    Upload a local video file to DoodStream.
    """
    if not os.path.exists(file_path):
        print(f"  File not found: {file_path}", file=sys.stderr)
        return None

    if not DOODSTREAM_API_KEY:
        print("  DOODSTREAM_API_KEY not set - skipping upload", file=sys.stderr)
        return None

    size_mb = os.path.getsize(file_path) // (1024 * 1024)
    print(f"  Uploading '{title}' ({size_mb} MB) to DoodStream...")

    try:
        # Get upload server
        server_resp = requests.get(
            "https://doodapi.co/api/upload/server",
            params={"key": DOODSTREAM_API_KEY},
            timeout=20,
        ).json()

        if server_resp.get("status") != 200:
            print(f"  Failed to get upload server: {server_resp}", file=sys.stderr)
            return None

        server = server_resp["result"]

        # Upload file
        with open(file_path, "rb") as f:
            data = {"api_key": DOODSTREAM_API_KEY}
            if folder_id:
                data["fld_id"] = folder_id

            resp = requests.post(
                server,
                files={"file": (os.path.basename(file_path), f, "video/mp4")},
                data=data,
                timeout=7200,
            ).json()

        if resp.get("status") == 200:
            result = resp["result"][0]
            file_code = result.get("file_code") or result.get("filecode") or ""
            url = result.get("download_url") or result.get("embed_url") or ""

            # Rename file
            if file_code:
                requests.get(
                    "https://doodapi.co/api/file/rename",
                    params={"key": DOODSTREAM_API_KEY, "file_code": file_code, "title": title},
                    timeout=15,
                )

            print(f"  Uploaded: {url}")
            return url
        else:
            print(f"  Upload failed: {resp}", file=sys.stderr)

    except Exception as e:
        print(f"  Upload error: {e}", file=sys.stderr)

    return None


def process_video_ffmpeg(
    input_file: str,
    output_label: str,
    hard_sub_file: str | None = None,
) -> str | None:
    """
    Process video file with ffmpeg (remux or hard-sub).
    Returns output file path or None on failure.
    """
    if not os.path.exists(input_file):
        return None

    output_ext = ".mp4"
    output_file = f"conan_{output_label}{output_ext}"

    if os.path.exists(output_file):
        os.remove(output_file)

    if hard_sub_file:
        # Hard-sub with external subtitle
        print(f"    Hard-subbing with: {os.path.basename(hard_sub_file)}")

        # Escape special characters
        esc_sub = hard_sub_file.replace("'", "'\\''").replace(":", "\\:").replace("[", "\\[").replace("]", "\\]")

        cmd = [
            "ffmpeg", "-y", "-i", input_file,
            "-vf", f"subtitles='{esc_sub}'",
            "-c:v", "libx264", "-preset", "veryfast", "-crf", "22",
            "-c:a", "aac", "-b:a", "192k",
            output_file,
        ]
    else:
        # Remux to MP4
        print(f"    Remuxing to MP4")

        cmd = [
            "ffmpeg", "-y", "-i", input_file,
            "-c:v", "copy", "-c:a", "copy",
            "-sn",
            "-movflags", "+faststart",
            output_file,
        ]

    try:
        result = subprocess.run(cmd, capture_output=True, text=True, timeout=7200)
        if result.returncode == 0 and os.path.exists(output_file):
            size_mb = os.path.getsize(output_file) // (1024 * 1024)
            print(f"    Processed: {output_file} ({size_mb} MB)")
            return output_file
        else:
            print(f"    ffmpeg error: {result.stderr[:300]}", file=sys.stderr)
    except subprocess.TimeoutExpired:
        print("    ffmpeg timeout", file=sys.stderr)
    except FileNotFoundError:
        print("    ffmpeg not found", file=sys.stderr)

    return None


def process_local_upload(
    directory: str,
    episode_override: int | None = None,
    movie_override: int | None = None,
    movie_mode: bool = False,
    hard_sub_folder: str = "",
    soft_sub_folder: str = "",
) -> list[dict[str, Any]]:
    """
    Main function to process local files and upload to DoodStream.
    """
    hard_sub_folder = hard_sub_folder or DEFAULT_HARD_SUB_FOLDER_ID
    soft_sub_folder = soft_sub_folder or DEFAULT_SOFT_SUB_FOLDER_ID

    results = process_local_directory(directory, upload=True)

    for result in results:
        video_file = result["file"]
        number = result["number"]
        is_movie = result["is_movie"]

        # Override episode/movie number if specified
        if episode_override:
            number = episode_override
            is_movie = False
        elif movie_override:
            number = movie_override
            is_movie = True
        elif movie_mode:
            is_movie = True

        if number is None:
            print(f"  Could not determine episode number for {os.path.basename(video_file)}")
            continue

        label = f"m{number}" if is_movie else str(number)

        # Process soft-sub (remux)
        ss_file = process_video_ffmpeg(video_file, f"{label}_ss")
        if ss_file:
            title = f"Detective Conan Movie - {number} SS" if is_movie else f"Detective Conan - {number} SS"
            result["ss_url"] = upload_local_file(ss_file, title, soft_sub_folder, "soft")
            # Clean up
            if os.path.exists(ss_file):
                os.remove(ss_file)

        # Process hard-sub
        hs_file = process_video_ffmpeg(video_file, f"{label}_hs", result["subtitle"])
        if hs_file:
            title = f"Detective Conan Movie - {number} HS" if is_movie else f"Detective Conan - {number} HS"
            result["hs_url"] = upload_local_file(hs_file, title, hard_sub_folder, "hard")
            # Clean up
            if os.path.exists(hs_file):
                os.remove(hs_file)

        # Patch HTML
        if result["hs_url"] or result["ss_url"]:
            html = read_html()
            if is_movie:
                if result["hs_url"]:
                    html = patch_movie_hs(html, number, result["hs_url"])
                if result["ss_url"]:
                    html = patch_movie_ss(html, number, result["ss_url"])
            else:
                if result["hs_url"]:
                    html = patch_hs(html, number, result["hs_url"])
                if result["ss_url"]:
                    html = patch_ss(html, number, result["ss_url"])
            write_html(html)

    return results


def main() -> None:
    parser = argparse.ArgumentParser(description="Patch index.html with provider links")
    parser.add_argument("--ep", type=int, help="Episode number")
    parser.add_argument("--movie", type=int, help="Movie number")
    parser.add_argument("--hs", metavar="URL", help="Hard-sub DoodStream URL")
    parser.add_argument("--ss", metavar="URL", help="Soft-sub DoodStream URL")
    parser.add_argument("--hs2", metavar="URL", help="Hard-sub StreamP2P URL")
    parser.add_argument("--ss2", metavar="URL", help="Soft-sub StreamP2P URL")
    parser.add_argument("--bulk-sync", action="store_true", help="Sync all files from provider APIs")

    # Local file processing options
    parser.add_argument("--local-dir", type=str, help="Process local directory (videos, torrents, subtitles)")
    parser.add_argument("--local-episode", type=int, help="Override episode number for local files")
    parser.add_argument("--local-movie", type=int, help="Override movie number for local files")
    parser.add_argument("--local-movie-mode", action="store_true", help="Treat all local files as movies")
    parser.add_argument("--local-hard-folder", type=str, default="", help="DoodStream folder ID for hard-sub uploads")
    parser.add_argument("--local-soft-folder", type=str, default="", help="DoodStream folder ID for soft-sub uploads")

    # Personal torrent file processing
    parser.add_argument("--torrent-file", type=str, help="Process a local .torrent file")
    parser.add_argument("--torrent-select", type=str, help="Aria2 select-file option for torrent")

    # Personal subtitle file processing
    parser.add_argument("--subtitle-dir", type=str, help="Directory containing subtitle files (.srt, .ass)")
    parser.add_argument("--match-subtitles", action="store_true", help="Match subtitles to videos in directory")

    args = parser.parse_args()

    # Handle local file processing
    if args.local_dir:
        results = process_local_upload(
            args.local_dir,
            episode_override=args.local_episode,
            movie_override=args.local_movie,
            movie_mode=args.local_movie_mode,
            hard_sub_folder=args.local_hard_folder,
            soft_sub_folder=args.local_soft_folder,
        )
        print(f"\nProcessed {len(results)} video(s)")
        for r in results:
            print(f"  {os.path.basename(r['file'])}: HS={r.get('hs_url', 'N/A')[:50] if r.get('hs_url') else 'N/A'} SS={r.get('ss_url', 'N/A')[:50] if r.get('ss_url') else 'N/A'}")
        return

    # Handle single torrent file
    if args.torrent_file:
        output_dir = os.path.dirname(args.torrent_file) or "."
        downloaded = download_torrent_file(args.torrent_file, output_dir, args.torrent_select or "")
        print(f"Downloaded {len(downloaded)} file(s) from torrent")
        for f in downloaded:
            print(f"  {f}")
        return

    # Handle subtitle matching
    if args.subtitle_dir and args.match_subtitles:
        videos, subtitles, _ = scan_directory_for_files(args.subtitle_dir)
        print(f"Found {len(videos)} videos and {len(subtitles)} subtitles")

        for video in videos:
            matched = find_matching_subtitle(video, subtitles)
            if matched:
                print(f"  {os.path.basename(video)} -> {os.path.basename(matched)}")
            else:
                print(f"  {os.path.basename(video)} -> NO MATCH")
        return

    # Original functionality
    if args.bulk_sync:
        bulk_sync()
    elif args.ep is not None or args.movie is not None:
        apply_patch(ep=args.ep, movie=args.movie, hs_url=args.hs, ss_url=args.ss, hs2_url=args.hs2, ss2_url=args.ss2)
    else:
        parser.print_help()
        print("\n=== New Local File Processing Options ===")
        print("  --local-dir DIR         Process local video/torrent/subtitle directory")
        print("  --local-episode NUM     Override episode number")
        print("  --local-movie NUM       Override movie number")
        print("  --local-movie-mode      Treat all files as movies")
        print("  --torrent-file FILE     Download a local .torrent file")
        print("  --subtitle-dir DIR     Directory containing subtitle files")
        print("  --match-subtitles      Match subtitles to videos in directory")
        sys.exit(1)


if __name__ == "__main__":
    main()
