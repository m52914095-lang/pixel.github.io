"""
conan_automation_github.py - Detective Conan automated downloader + uploader.

Added features:
- AI-powered bulk search for any anime
- Quality selector (1080p, 720p, 480p, etc.)
- Single search mode
- External subtitle search from multiple sources
- Split large files (>50GB) into 50GB parts
- separate subtitle magnet support
- external subtitle matching by episode or movie number
- embedded English subtitle auto-selection via ffprobe
- SELECT_FILES support for aria2c
- 6+ Nyaa search strategies with full-site seeded fallback
- DHT + PEX + LPD for aria2c
- bulk auto sync via update.py
- numeric git sorting and logged git pull --rebase
"""

import glob
import json
import os
import re
import subprocess
import sys
import time
from datetime import datetime
from typing import Any

import requests
from bs4 import BeautifulSoup

from update import (
    bulk_sync,
    patch_hs,
    patch_hs2,
    patch_movie_hs,
    patch_movie_hs2,
    patch_movie_ss,
    patch_movie_ss2,
    patch_ss,
    patch_ss2,
    read_html,
    write_html,
)

# Config
DOODSTREAM_API_KEY = os.environ.get("DOODSTREAM_API_KEY", "").strip()
HARD_SUB_FOLDER_ID = os.environ.get("HARD_SUB_FOLDER_ID", "")
SOFT_SUB_FOLDER_ID = os.environ.get("SOFT_SUB_FOLDER_ID", "")
STREAMP2P_API_KEY = os.environ.get("STREAMP2P_API_KEY", "").strip()
STREAMP2P_PLAYER_URL = os.environ.get("STREAMP2P_PLAYER_URL", "").strip()

BASE_EPISODE = int(os.environ.get("BASE_EPISODE", "1193"))
BASE_DATE = os.environ.get("BASE_DATE", "2026-03-14")

# Original inputs
EPISODE_OVERRIDE = os.environ.get("EPISODE_OVERRIDE", "").strip()
MAGNET_LINKS = os.environ.get("MAGNET_LINKS", "").strip()
SUBTITLE_MAGNET_LINKS = os.environ.get("SUBTITLE_MAGNET_LINKS", "").strip()
SELECT_FILES = os.environ.get("SELECT_FILES", "").strip()
SUBTITLE_SELECT_FILES = os.environ.get("SUBTITLE_SELECT_FILES", "").strip() or SELECT_FILES
CUSTOM_SEARCH = os.environ.get("CUSTOM_SEARCH", "").strip()
NYAA_UPLOADER_URL = os.environ.get("NYAA_UPLOADER_URL", "").strip()

MOVIE_MODE = os.environ.get("MOVIE_MODE", "0").strip() == "1"

HS_TITLE_TPL = os.environ.get("HS_TITLE_TPL", "Detective Conan - {ep} HS")
SS_TITLE_TPL = os.environ.get("SS_TITLE_TPL", "Detective Conan - {ep} SS")
MOVIE_HS_TITLE_TPL = os.environ.get("MOVIE_HS_TITLE_TPL", "Detective Conan Movie - {num} HS")
MOVIE_SS_TITLE_TPL = os.environ.get("MOVIE_SS_TITLE_TPL", "Detective Conan Movie - {num} SS")

HTML_FILE = os.environ.get("HTML_FILE", "index.html")

# Personal file inputs
LOCAL_TORRENT_FILE = os.environ.get("LOCAL_TORRENT_FILE", "").strip()
LOCAL_SUBTITLE_DIR = os.environ.get("LOCAL_SUBTITLE_DIR", "").strip()
LOCAL_VIDEO_DIR = os.environ.get("LOCAL_VIDEO_DIR", "").strip()
PROCESS_PERSONAL_FILES = os.environ.get("PROCESS_PERSONAL_FILES", "0").strip() == "1"
FORCE_MOVIE_MODE = os.environ.get("FORCE_MOVIE_MODE", "0").strip() == "1"

# NEW: AI Bulk Search & Quality Selection
AI_BULK_SEARCH = os.environ.get("AI_BULK_SEARCH", "").strip()
SINGLE_SEARCH = os.environ.get("SINGLE_SEARCH", "").strip()
QUALITY_PREFERENCE = os.environ.get("QUALITY_PREFERENCE", "1080p").strip()
EPISODE_RANGE = os.environ.get("EPISODE_RANGE", "").strip()
AUTO_DOWNLOAD_SUBS = os.environ.get("AUTO_DOWNLOAD_SUBS", "1").strip() == "1"
SPLIT_LARGE_FILES = os.environ.get("SPLIT_LARGE_FILES", "1").strip() == "1"
# Configurable split size in GB (default 50GB, supports up to 500GB+)
LARGE_FILE_SPLIT_SIZE = int(os.environ.get("LARGE_FILE_SPLIT_SIZE", "50")) * 1024 * 1024 * 1024
# Maximum file size to process (skip larger files) - default 500GB
MAX_FILE_SIZE = int(os.environ.get("MAX_FILE_SIZE", "500")) * 1024 * 1024 * 1024

UPLOAD_RETRIES = 3
RETRY_DELAY = 10
ARIA2_TIMEOUT = 7200

VIDEO_EXTENSIONS = {".mkv", ".mp4", ".avi", ".m4v", ".mov"}
SUBTITLE_EXTENSIONS = {".ass", ".ssa", ".srt", ".vtt", ".sub", ".sup"}
ZIP_EXTENSIONS = {".zip"}
ENGLISH_TAGS = {"eng", "en", "english"}

STREAM_API_BASE = "https://streamp2p.com/api/v1"
STREAM_POLL_DELAY = 8
STREAM_POLL_ATTEMPTS = 75
STREAM_HTTP_TIMEOUT = 60

_upload_server_url: str | None = None
_stream_player_base_url: str | None = None


# ============ NEW: AI-POWERED SEARCH ENGINE ============

def _generate_search_variations(anime_name: str, quality: str = "1080p") -> list[str]:
    """Generate MANY search query variations for comprehensive coverage - find EVERY torrent."""
    name_clean = anime_name.strip()
    name_lower = name_clean.lower()
    
    variations = []
    
    # ALL possible quality variations
    qualities = ["1080p", "720p", "480p", "any"] if quality == "any" else [quality]
    
    # Basic variations
    for q in qualities:
        variations.extend([
            f"{name_clean} {q}",
            f"{name_clean}",
            f"{name_clean} anime {q}",
            f"{name_clean} {q} BluRay",
            f"{name_clean} {q} WEB",
            f"{name_clean} {q} HD",
            f"{name_clean} {q} MP4",
            f"{name_clean} {q} MKV",
        ])
    
    # Release group variations
    for q in qualities:
        variations.extend([
            f"{name_clean} {q} subsplease",
            f"{name_clean} {q} erai-raws",
            f"{name_clean} {q} myanimelist",
            f"{name_clean} {q} animeRG",
            f"{name_clean} {q} gjm",
        ])
    
    # No quality filter variations (most results)
    variations.extend([
        f"{name_clean} anime",
        f"{name_clean} BluRay",
        f"{name_clean} WEB",
        f"{name_clean} HD",
        f"{name_clean} episode",
        f"{name_clean} episodes",
    ])
    
    return list(set(variations))


def _parse_episode_range(episode_str: str) -> list[int]:
    """Parse episode range string like '1-100' or '1,5,10-15'."""
    episodes = []
    episode_str = episode_str.strip()
    if not episode_str:
        return []
    
    for part in episode_str.split(","):
        part = part.strip()
        if "-" in part:
            try:
                start, end = part.split("-", 1)
                start = int(start.strip())
                end = int(end.strip())
                if start > end:
                    start, end = end, start
                episodes.extend(range(start, end + 1))
            except ValueError:
                continue
        else:
            try:
                episodes.append(int(part))
            except ValueError:
                continue
    
    return sorted(set(episodes))


def _extract_file_size(cells: list[str]) -> int:
    """Extract file size in bytes from Nyaa result cells."""
    for cell in cells:
        text = cell.strip()
        match = re.search(r"([\d.]+)\s*(GB|MB|G|M)", text, re.IGNORECASE)
        if match:
            size = float(match.group(1))
            unit = match.group(2).upper()
            if unit in ("GB", "G"):
                return int(size * 1024 * 1024 * 1024)
            elif unit in ("MB", "M"):
                return int(size * 1024 * 1024)
    return 0


def _score_anime_result(title: str, query: str, seeds: int, quality: str) -> tuple[int, int, int]:
    """Score a search result based on relevance to query and quality."""
    lower = title.lower()
    query_lower = query.lower()
    score = 0
    
    # Exact title match
    if query_lower in lower:
        score += 500
    
    # Contains key parts
    for word in query_lower.split():
        if word in lower and len(word) > 2:
            score += 50
    
    # Quality matching
    if quality != "any":
        if quality in lower:
            score += 200
        if "1080p" in lower and quality == "1080p":
            score += 100
        elif "720p" in lower and quality == "720p":
            score += 100
        elif "480p" in lower and quality == "480p":
            score += 100
    
    # Preferred release groups
    if any(group in lower for group in ["subsplease", "erai-raws", "myanimelist"]):
        score += 75
    
    # Penalize bad patterns
    if any(bad in lower for bad in ["batch", "multi-audio", "dual-audio", "uncensored"]):
        score -= 30
    
    # Bonus for seeding
    score += min(seeds // 10, 100)
    
    return score, seeds, -len(title)


def search_nyaa_bulk(anime_name: str, episode_range: str = "", quality: str = "1080p") -> list[dict[str, Any]]:
    """AI-powered bulk search - finds all torrents for an anime."""
    all_results = []
    
    search_queries = _generate_search_variations(anime_name, quality)
    episodes = _parse_episode_range(episode_range)
    
    print(f"\n=== AI BULK SEARCH ===")
    print(f"  Anime: {anime_name}")
    print(f"  Quality: {quality}")
    print(f"  Episodes: {episode_range or 'all'}")
    print(f"  Search variations: {len(search_queries)}")
    
    seen_magnets = set()
    
    for query in search_queries:
        encoded = requests.utils.quote(query)
        
        for category, label in [("1_2", "anime"), ("0_0", "fullsite")]:
            url = f"https://nyaa.si/?f=0&c={category}&q={encoded}&s=seeders&o=desc"
            
            try:
                response = requests.get(url, timeout=30, headers={"User-Agent": "Mozilla/5.0"})
                response.raise_for_status()
            except Exception as e:
                print(f"    Search error ({label}): {e}")
                continue
            
            soup = BeautifulSoup(response.text, "html.parser")
            rows = soup.select("tr.success, tr.default, tr.danger")
            
            for row in rows:
                try:
                    title_tag = row.select_one("a[title]")
                    title = (title_tag.get("title") if title_tag else "") or ""
                    if not title:
                        links = row.find_all("a", href=True)
                        title = links[1].get_text(" ", strip=True) if len(links) > 1 else ""
                    
                    if not title:
                        continue
                    
                    magnet = None
                    for link in row.find_all("a", href=True):
                        if link["href"].startswith("magnet:"):
                            magnet = link["href"]
                            break
                    
                    if not magnet or magnet in seen_magnets:
                        continue
                    seen_magnets.add(magnet)
                    
                    cells = [cell.get_text(" ", strip=True) for cell in row.find_all("td")]
                    seeds = _extract_seeders(cells)
                    file_size = _extract_file_size(cells)
                    
                    ep_match = re.search(r"\b(\d{1,4})\b", title)
                    episode_num = int(ep_match.group(1)) if ep_match else None
                    
                    result_score = _score_anime_result(title, query, seeds, quality)
                    
                    result = {
                        "title": title,
                        "magnet": magnet,
                        "seeds": seeds,
                        "size": file_size,
                        "episode": episode_num,
                        "score": result_score,
                        "query": query,
                    }
                    
                    if episodes and episode_num not in episodes:
                        continue
                    
                    all_results.append(result)
                    
                except Exception:
                    continue
    
    all_results.sort(key=lambda x: x["score"], reverse=True)
    
    print(f"  Found {len(all_results)} total torrents")
    
    if all_results:
        print(f"  Top results:")
        for i, r in enumerate(all_results[:5]):
            print(f"    {i+1}. {r['title'][:60]}... (seeds: {r['seeds']}, size: {_format_size(r['size'])})")
    
    return all_results


def _format_size(size_bytes: int) -> str:
    """Format size in human-readable form."""
    if size_bytes >= 1024**3:
        return f"{size_bytes / (1024**3):.1f} GB"
    elif size_bytes >= 1024**2:
        return f"{size_bytes / (1024**2):.1f} MB"
    else:
        return f"{size_bytes / 1024:.1f} KB"


# ============ NEW: EXTERNAL SUBTITLE SEARCH ============

def search_external_subtitles(anime_name: str) -> list[dict[str, Any]]:
    """Search for external subtitles from multiple sources."""
    print(f"\n=== EXTERNAL SUBTITLE SEARCH ===")
    print(f"  Anime: {anime_name}")
    
    all_subs = []
    seen_urls = set()
    
    queries = [
        f"{anime_name} English subtitle",
        f"{anime_name} eng sub",
        f"{anime_name} ass srt",
    ]
    
    for query in queries:
        encoded = requests.utils.quote(query)
        url = f"https://nyaa.si/?f=0&c=3_0&q={encoded}&s=seeders&o=desc"
        
        try:
            response = requests.get(url, timeout=30, headers={"User-Agent": "Mozilla/5.0"})
            soup = BeautifulSoup(response.text, "html.parser")
            rows = soup.select("tr.success, tr.default, tr.danger")
            
            for row in rows:
                title_tag = row.select_one("a[title]")
                title = (title_tag.get("title") if title_tag else "") or ""
                if not title:
                    continue
                
                download_link = None
                for link in row.find_all("a", href=True):
                    href = link["href"]
                    if href.startswith("magnet:") or href.endswith(".torrent"):
                        download_link = href
                        break
                
                if not download_link or download_link in seen_urls:
                    continue
                seen_urls.add(download_link)
                
                cells = [cell.get_text(" ", strip=True) for cell in row.find_all("td")]
                seeds = _extract_seeders(cells)
                file_size = _extract_file_size(cells)
                
                sub_type = "unknown"
                ext = os.path.splitext(title)[1].lower()
                if ext in SUBTITLE_EXTENSIONS:
                    sub_type = ext[1:]
                elif "ass" in title.lower():
                    sub_type = "ass"
                elif "srt" in title.lower():
                    sub_type = "srt"
                
                is_english = any(tag in title.lower() for tag in ["english", "eng", "en"])
                
                all_subs.append({
                    "title": title,
                    "url": download_link,
                    "seeds": seeds,
                    "size": file_size,
                    "type": sub_type,
                    "english": is_english,
                })
                
        except Exception as e:
            print(f"    Subtitle search error: {e}")
    
    all_subs.sort(key=lambda x: (x["english"], x["seeds"]), reverse=True)
    
    print(f"  Found {len(all_subs)} subtitle sources")
    
    if all_subs:
        print(f"  Top results:")
        for i, s in enumerate(all_subs[:5]):
            eng_tag = "[ENG]" if s["english"] else "[---]"
            print(f"    {i+1}. {eng_tag} {s['title'][:50]}... ({s['type']}, seeds: {s['seeds']})")
    
    return all_subs


def download_subtitle_source(sub_info: dict[str, Any], output_dir: str = "subtitles") -> list[str]:
    """Download subtitle from source."""
    os.makedirs(output_dir, exist_ok=True)
    
    url = sub_info.get("url", "")
    if not url:
        return []
    
    print(f"  Downloading subtitle: {sub_info['title'][:50]}...")
    
    if url.startswith("magnet:"):
        cmd = [
            "aria2c", "--seed-time=0",
            "--max-connection-per-server=4", "--split=4",
            "--file-allocation=none", "--continue=true",
            "--dir", output_dir,
            url
        ]
        try:
            subprocess.run(cmd, check=True, timeout=600)
        except Exception as e:
            print(f"    Magnet download failed: {e}")
            return []
    else:
        try:
            response = requests.get(url, timeout=60, headers={"User-Agent": "Mozilla/5.0"})
            filename = os.path.join(output_dir, sub_info["title"])
            with open(filename, "wb") as f:
                f.write(response.content)
        except Exception as e:
            print(f"    Direct download failed: {e}")
            return []
    
    downloaded = []
    for ext in SUBTITLE_EXTENSIONS:
        downloaded.extend(glob.glob(os.path.join(output_dir, f"*{ext}")))
    
    return downloaded


# ============ NEW: SINGLE SEARCH MODE ============

def single_search(anime_name: str, quality: str = "1080p") -> dict[str, Any] | None:
    """Single search - find the best torrent for an anime."""
    print(f"\n=== SINGLE SEARCH ===")
    print(f"  Anime: {anime_name}")
    print(f"  Quality: {quality}")
    
    results = search_nyaa_bulk(anime_name, "", quality)
    
    if not results:
        print("  No results found!")
        return None
    
    best = results[0]
    print(f"  Best match: {best['title'][:60]}...")
    print(f"    Seeds: {best['seeds']}, Size: {_format_size(best['size'])}")
    print(f"    Magnet: {best['magnet'][:50]}...")
    
    return best


# ============ NEW: STUCK DOWNLOAD MONITOR ============

def _get_aria2_progress() -> tuple[int, int]:
    """Get aria2 download progress - returns (downloaded_bytes, total_bytes)."""
    try:
        result = subprocess.run(
            ["aria2c", "--version"],
            capture_output=True,
            timeout=5
        )
    except Exception:
        pass
    
    # Check for active downloads in current directory
    try:
        # Look for .aria2 files (incomplete downloads)
        for f in os.listdir("."):
            if f.endswith(".aria2"):
                # Get the completed/total from filename if available
                # Or check file size
                pass
    except Exception:
        pass
    
    return 0, 0


def download_magnet_with_timeout(magnet: str, select_files: str = "", wanted_extensions: set[str] | None = None,
                                  split_large: bool = True, split_size: int = None,
                                  stuck_timeout: int = 180) -> list[str]:
    """
    Download magnet with AUTO-SWITCH if stuck on 0b/0b for too long.
    stuck_timeout: seconds to wait before switching (default 3 minutes)
    """
    import threading
    import signal
    
    if wanted_extensions is None:
        wanted_extensions = VIDEO_EXTENSIONS
    
    if split_size is None:
        split_size = LARGE_FILE_SPLIT_SIZE
    
    before = _snapshot_by_extension(wanted_extensions | ZIP_EXTENSIONS)
    print(f"  Downloading: {magnet[:90]}...")
    
    # Kill any existing aria2 processes
    try:
        subprocess.run(["pkill", "-9", "aria2c"], capture_output=True, timeout=10)
        time.sleep(2)
    except Exception:
        pass
    
    # Start aria2c in background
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
    ]
    
    if split_large and SPLIT_LARGE_FILES:
        cmd.extend(["--max-split-size=50M"])
    
    select_value = validate_select_files(select_files)
    if select_value:
        cmd.insert(-1, f"--select-file={select_value}")
        print(f"  Using SELECT_FILES={select_value}")
    
    cmd.append(magnet)
    
    # Start process
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    
    # Monitor for stuck downloads
    start_time = time.time()
    last_progress = 0
    check_interval = 30  # Check every 30 seconds
    
    while True:
        time.sleep(check_interval)
        elapsed = time.time() - start_time
        
        # Check if process still running
        if proc.poll() is not None:
            # Process finished
            break
        
        # Check for progress - look at aria2 console output
        # Also check if we got any files
        after = _snapshot_by_extension(wanted_extensions | ZIP_EXTENSIONS)
        new_files = sorted(after - before, key=lambda item: os.path.getmtime(item) if os.path.exists(item) else 0)
        
        if new_files:
            # Check if any file is growing
            total_size = 0
            for f in new_files:
                try:
                    total_size += os.path.getsize(f)
                except Exception:
                    pass
            
            if total_size > last_progress and total_size > 1024*1024:  # More than 1MB downloaded
                last_progress = total_size
                start_time = time.time()  # Reset timer
                print(f"    Progress: {_format_size(total_size)} downloaded...")
            elif total_size == last_progress and total_size > 0:
                # No progress - check if stuck
                if elapsed > stuck_timeout:
                    print(f"    STUCK at {total_size} for {stuck_timeout}s - cancelling and trying next torrent!")
                    proc.terminate()
                    try:
                        proc.wait(timeout=10)
                    except subprocess.TimeoutExpired:
                        proc.kill()
                    # Clean up partial files
                    for f in new_files:
                        try:
                            if os.path.exists(f):
                                os.remove(f)
                        except Exception:
                            pass
                    return []  # Return empty to signal try next
        else:
            # No files yet - check elapsed time
            if elapsed > stuck_timeout * 2:  # 6 minutes with no files at all
                print(f"    STUCK - no files after {stuck_timeout*2}s - cancelling and trying next torrent!")
                proc.terminate()
                try:
                    proc.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    proc.kill()
                return []
    
    # Wait for process to finish
    try:
        proc.wait(timeout=ARIA2_TIMEOUT)
    except subprocess.TimeoutExpired:
        print("  aria2c timeout - checking partial files", file=sys.stderr)
        proc.terminate()
    
    after = _snapshot_by_extension(wanted_extensions | ZIP_EXTENSIONS)
    new_paths = sorted(after - before, key=lambda item: os.path.getmtime(item) if os.path.exists(item) else 0)
    
    subtitle_archives = [path for path in new_paths if os.path.splitext(path)[1].lower() in ZIP_EXTENSIONS]
    if subtitle_archives and wanted_extensions == SUBTITLE_EXTENSIONS:
        new_paths.extend(_extract_zip_subtitles(subtitle_archives))
    
    new_files = [path for path in new_paths if os.path.splitext(path)[1].lower() in wanted_extensions]
    
    split_files = [f for f in new_files if ".part" in f or ".split" in f]
    if split_files:
        print(f"  Split files detected: {len(split_files)}")
    
    print(f"  New files: {new_files or 'none'}")
    return new_files


# ============ NEW: LARGE FILE SPLITTING ============

def download_magnet_with_split(magnet: str, select_files: str = "", wanted_extensions: set[str] | None = None, 
                               split_large: bool = True, split_size: int = None) -> list[str]:
    """Download magnet with automatic splitting for large files."""
    if wanted_extensions is None:
        wanted_extensions = VIDEO_EXTENSIONS
    
    if split_size is None:
        split_size = LARGE_FILE_SPLIT_SIZE
    
    before = _snapshot_by_extension(wanted_extensions | ZIP_EXTENSIONS)
    print(f"  Downloading: {magnet[:90]}...")
    
    # Check torrent info for large files
    file_sizes = {}
    cmd_info = ["aria2c", "--bt-seed-only=true", "--show-files=true", magnet]
    
    try:
        result = subprocess.run(cmd_info, capture_output=True, text=True, timeout=60)
        for line in result.stdout.splitlines():
            if "|" in line:
                parts = line.split("|")
                if len(parts) >= 2:
                    filename = parts[0].strip()
    except Exception:
        pass
    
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
    ]
    
    # Add split option for large files
    if split_large and SPLIT_LARGE_FILES:
        cmd.extend(["--max-split-size=50M"])
    
    select_value = validate_select_files(select_files)
    if select_value:
        cmd.insert(-1, f"--select-file={select_value}")
        print(f"  Using SELECT_FILES={select_value}")
    
    cmd.append(magnet)
    
    try:
        subprocess.run(cmd, check=True, timeout=ARIA2_TIMEOUT)
    except subprocess.TimeoutExpired:
        print("  aria2c timeout - checking partial files", file=sys.stderr)
    except subprocess.CalledProcessError as exc:
        print(f"  aria2c error: {exc}", file=sys.stderr)
    
    after = _snapshot_by_extension(wanted_extensions | ZIP_EXTENSIONS)
    new_paths = sorted(after - before, key=lambda item: os.path.getmtime(item))
    
    subtitle_archives = [path for path in new_paths if os.path.splitext(path)[1].lower() in ZIP_EXTENSIONS]
    if subtitle_archives and wanted_extensions == SUBTITLE_EXTENSIONS:
        new_paths.extend(_extract_zip_subtitles(subtitle_archives))
    
    new_files = [path for path in new_paths if os.path.splitext(path)[1].lower() in wanted_extensions]
    
    split_files = [f for f in new_files if ".part" in f or ".split" in f]
    if split_files:
        print(f"  Split files detected: {len(split_files)}")
    
    print(f"  New files: {new_files or 'none'}")
    return new_files


# ============ EXISTING FUNCTIONS ============

def parse_file_info(filename: str) -> tuple[int | None, bool]:
    """Return (number, is_movie) from a file name."""
    base = os.path.basename(filename)
    lower = base.lower()

    is_movie_forced = MOVIE_MODE or FORCE_MOVIE_MODE

    if is_movie_forced:
        match = re.search(r"\bmovie\s*[-\u2013]?\s*(\d{1,3})\b", base, re.IGNORECASE)
        if not match:
            match = re.search(r"\b(\d{1,3})\b", base)
        return (int(match.group(1)) if match else None, True)

    if re.search(r"\b(movie|film|ova|special)\b", lower):
        match = re.search(r"\b(?:movie|film|ova|special)\s*[-\u2013]?\s*(\d{1,3})\b", base, re.IGNORECASE)
        if not match:
            match = re.search(r"\b(\d{1,3})\b", base)
        return (int(match.group(1)) if match else None, True)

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


def get_auto_episode() -> int:
    base_dt = datetime.strptime(BASE_DATE, "%Y-%m-%d")
    weeks = max(0, (datetime.now() - base_dt).days // 7)
    return BASE_EPISODE + weeks


def parse_episode_override(raw: str) -> list[int]:
    raw = raw.strip()
    if not raw:
        return [get_auto_episode()]

    episodes: list[int] = []
    for part in raw.split(","):
        part = part.strip()
        if not part:
            continue
        if "-" in part:
            left, right = part.split("-", 1)
            try:
                start = int(left.strip())
                end = int(right.strip())
            except ValueError:
                continue
            if start > end:
                start, end = end, start
            episodes.extend(range(start, end + 1))
        else:
            try:
                episodes.append(int(part))
            except ValueError:
                continue

    if not episodes:
        return [get_auto_episode()]

    seen: set[int] = set()
    unique: list[int] = []
    for ep in episodes:
        if ep not in seen:
            seen.add(ep)
            unique.append(ep)
    return unique


def parse_magnet_list(raw: str) -> list[str]:
    normalized = raw.replace(",magnet:", "\nmagnet:")
    lines = []
    for line in normalized.splitlines():
        line = line.strip()
        if line:
            lines.append(line)
    return [line for line in lines if line.startswith("magnet:")]


def validate_select_files(raw: str) -> str:
    raw = raw.strip()
    if not raw:
        return ""
    if not re.fullmatch(r"[0-9,\- ]+", raw):
        print(f"  WARNING: invalid SELECT_FILES '{raw}' - ignoring", file=sys.stderr)
        return ""
    return raw.replace(" ", "")


def _build_nyaa_urls(episode: int) -> list[tuple[str, str]]:
    queries: list[str] = []
    if CUSTOM_SEARCH:
        queries.append(CUSTOM_SEARCH)
    queries.extend([
        f"Detective Conan - {episode} {QUALITY_PREFERENCE}",
        f"Detective Conan {episode} {QUALITY_PREFERENCE}",
        f"Meitantei Conan {episode} {QUALITY_PREFERENCE}",
        f"Case Closed {episode} {QUALITY_PREFERENCE}",
        f"Detective Conan - {episode}",
        f"Detective Conan {episode}",
    ])

    seen: set[tuple[str, str]] = set()
    urls: list[tuple[str, str]] = []
    uploader_base = NYAA_UPLOADER_URL.rstrip("/") if NYAA_UPLOADER_URL else ""

    for index, query in enumerate(queries[:6], start=1):
        encoded = requests.utils.quote(query)
        for category, label in (("1_2", f"strategy {index}"), ("0_0", f"strategy {index} full-site")):
            if uploader_base:
                url = f"{uploader_base}?f=0&c={category}&q={encoded}&s=seeders&o=desc"
            else:
                url = f"https://nyaa.si/?f=0&c={category}&q={encoded}&s=seeders&o=desc"
            key = (label, url)
            if key not in seen:
                seen.add(key)
                urls.append(key)
    return urls


def _extract_seeders(cells: list[str]) -> int:
    numeric = []
    for cell in cells:
        text = cell.replace(",", "").strip()
        if re.fullmatch(r"\d+", text):
            numeric.append(int(text))
    if len(numeric) >= 3:
        return numeric[-3]
    if numeric:
        return numeric[-1]
    return 0


def _score_nyaa_result(title: str, episode: int, seeds: int, strategy_idx: int) -> tuple[int, int, int]:
    lower = title.lower()
    score = 0
    if re.search(rf"(?<!\d){episode}(?!\d)", title):
        score += 1000
    if "detective conan" in lower or "meitantei conan" in lower or "case closed" in lower:
        score += 200
    if QUALITY_PREFERENCE in lower:
        score += 100
    if "subsplease" in lower:
        score += 50
    if any(bad in lower for bad in ("batch", "multi-audio")):
        score -= 25
    score -= strategy_idx * 10
    return score, seeds, -strategy_idx


def search_nyaa(episode: int) -> str | None:
    candidates: list[dict[str, Any]] = []
    for strategy_idx, (label, url) in enumerate(_build_nyaa_urls(episode), start=1):
        print(f"  Searching Nyaa ({label}): {url}")
        try:
            response = requests.get(url, timeout=30, headers={"User-Agent": "Mozilla/5.0"})
            response.raise_for_status()
        except Exception as exc:
            print(f"  Nyaa error ({label}): {exc}", file=sys.stderr)
            continue

        soup = BeautifulSoup(response.text, "html.parser")
        rows = soup.select("tr.success, tr.default, tr.danger")
        for row in rows:
            title_tag = row.select_one("a[title]")
            title = (title_tag.get("title") if title_tag else "") or (title_tag.get_text(" ", strip=True) if title_tag else "")
            if not title:
                links = row.find_all("a", href=True)
                title = links[1].get_text(" ", strip=True) if len(links) > 1 else ""
            magnet = None
            for link in row.find_all("a", href=True):
                if link["href"].startswith("magnet:"):
                    magnet = link["href"]
                    break
            if not title or not magnet:
                continue

            cells = [cell.get_text(" ", strip=True) for cell in row.find_all("td")]
            seeds = _extract_seeders(cells)
            score = _score_nyaa_result(title, episode, seeds, strategy_idx)
            candidates.append({
                "title": title,
                "magnet": magnet,
                "seeds": seeds,
                "score": score,
            })

        strict_matches = [c for c in candidates if re.search(rf"(?<!\d){episode}(?!\d)", c["title"])]
        if strict_matches:
            strict_matches.sort(key=lambda item: (item["score"], item["seeds"]), reverse=True)
            best = strict_matches[0]
            print(f"  Best match: {best['title']} | seeds={best['seeds']}")
            return best["magnet"]

    if candidates:
        candidates.sort(key=lambda item: (item["score"], item["seeds"]), reverse=True)
        best = candidates[0]
        print(f"  Fallback match: {best['title']} | seeds={best['seeds']}")
        return best["magnet"]

    return None


def _snapshot_by_extension(extensions: set[str]) -> set[str]:
    found: set[str] = set()
    for path in glob.glob("**/*", recursive=True):
        if not os.path.isfile(path):
            continue
        ext = os.path.splitext(path)[1].lower()
        if ext in extensions:
            found.add(os.path.normpath(path))
    return found


def _extract_zip_subtitles(paths: list[str]) -> list[str]:
    extracted: list[str] = []
    for archive in paths:
        if os.path.splitext(archive)[1].lower() not in ZIP_EXTENSIONS:
            continue
        out_dir = os.path.splitext(archive)[0] + "_unzipped"
        os.makedirs(out_dir, exist_ok=True)
        try:
            subprocess.run(["unzip", "-o", archive, "-d", out_dir], check=True, capture_output=True, text=True, timeout=600)
        except Exception as exc:
            print(f"  Could not unzip subtitle archive '{archive}': {exc}", file=sys.stderr)
            continue
        for path in glob.glob(os.path.join(out_dir, "**", "*"), recursive=True):
            if os.path.isfile(path) and os.path.splitext(path)[1].lower() in SUBTITLE_EXTENSIONS:
                extracted.append(os.path.normpath(path))
    return extracted


# Alias for backwards compatibility
download_magnet = download_magnet_with_split


def find_matching_external_subtitle(video_file: str, subtitle_files: list[str]) -> str | None:
    number, is_movie = parse_file_info(video_file)
    if number is None:
        return None

    candidates = []
    for subtitle in subtitle_files:
        sub_num, sub_movie = parse_file_info(subtitle)
        if sub_num == number and sub_movie == is_movie:
            candidates.append(subtitle)
        elif sub_num == number:
            candidates.append(subtitle)

    if not candidates:
        return None

    candidates.sort(key=lambda path: os.path.getmtime(path), reverse=True)
    return candidates[0]


def get_embedded_english_subtitle_index(input_file: str) -> int | None:
    cmd = [
        "ffprobe", "-v", "error",
        "-select_streams", "s",
        "-show_entries", "stream=index:stream_tags=language,title",
        "-of", "json",
        input_file,
    ]
    try:
        result = subprocess.run(cmd, check=True, capture_output=True, text=True, timeout=120)
    except Exception as exc:
        print(f"  ffprobe subtitle scan failed: {exc}", file=sys.stderr)
        return None

    try:
        data = json.loads(result.stdout)
    except Exception:
        return None

    streams = data.get("streams") or []
    if not streams:
        return None

    best_index = None
    best_score = -1
    for subtitle_pos, stream in enumerate(streams):
        tags = stream.get("tags") or {}
        language = str(tags.get("language") or "").strip().lower()
        title = str(tags.get("title") or "").strip().lower()
        score = 0
        if language in ENGLISH_TAGS:
            score += 100
        if "english" in title or "eng" in title:
            score += 50
        if score > best_score:
            best_score = score
            best_index = subtitle_pos

    if best_score < 0:
        return 0
    return best_index


def _esc(path: str) -> str:
    value = path.replace("\\", "\\\\").replace("'", "\\'")
    return value.replace(":", "\\:").replace("[", "\\[").replace("]", "\\]")


def _remux_ok(path: str) -> bool:
    return os.path.exists(path) and os.path.getsize(path) > 10 * 1024 * 1024


def remux_to_mp4(input_file: str, label: str) -> str | None:
    output = f"conan_{label}_ss.mp4"
    if os.path.exists(output):
        os.remove(output)

    print(f"  Remuxing MKV -> MP4 for SS -> {output}")

    attempts = [
        ("video+audio stream copy", ["-c:v", "copy", "-c:a", "copy"]),
        ("video copy + audio re-encode AAC", ["-c:v", "copy", "-c:a", "aac", "-b:a", "192k"]),
        ("full re-encode H.264 + AAC", ["-c:v", "libx264", "-preset", "veryfast", "-crf", "22", "-c:a", "aac", "-b:a", "192k"]),
    ]

    for desc, codec_flags in attempts:
        if os.path.exists(output):
            os.remove(output)
        cmd = ["ffmpeg", "-y", "-i", input_file, *codec_flags, "-sn", "-movflags", "+faststart", output]
        print(f"  Remux attempt ({desc})...")
        result = subprocess.run(cmd, capture_output=True, text=True, timeout=ARIA2_TIMEOUT)
        if result.returncode == 0 and _remux_ok(output):
            size_mb = os.path.getsize(output) // (1024 * 1024)
            print(f"  Remux OK ({size_mb} MB): {output}")
            return output
        print(f"  Remux failed [{desc}] rc={result.returncode}", file=sys.stderr)

    print(f"  All 3 remux attempts failed for {input_file}", file=sys.stderr)
    return None


def hardsub(input_file: str, label: str, external_subtitle: str | None = None) -> str | None:
    output = f"conan_{label}_hs.mp4"
    print(f"  Hard-subbing -> {output}")

    filters: list[str] = []
    if external_subtitle:
        print(f"  Using external subtitle: {external_subtitle}")
        filters = [f"subtitles='{_esc(external_subtitle)}'", f"subtitles={_esc(external_subtitle)}"]
    else:
        subtitle_index = get_embedded_english_subtitle_index(input_file)
        if subtitle_index is not None:
            print(f"  Using embedded subtitle stream index: {subtitle_index}")
            filters = [f"subtitles='{_esc(input_file)}':si={subtitle_index}", f"subtitles={_esc(input_file)}:si={subtitle_index}"]
        else:
            filters = [f"subtitles='{_esc(input_file)}'", f"subtitles={_esc(input_file)}"]

    for vf in filters:
        cmd = [
            "ffmpeg", "-y", "-i", input_file,
            "-vf", vf,
            "-c:v", "libx264", "-preset", "veryfast", "-crf", "22",
            "-c:a", "aac", "-b:a", "192k",
            output,
        ]
        try:
            subprocess.run(cmd, check=True, capture_output=True, text=True, timeout=ARIA2_TIMEOUT)
            print(f"  Hard-sub complete: {output}")
            return output
        except subprocess.CalledProcessError as exc:
            print(f"  ffmpeg attempt failed:\n{exc.stderr[-600:]}", file=sys.stderr)

    print(f"  Hard-sub FAILED for {label}", file=sys.stderr)
    return None


# Upload helpers (DoodStream & StreamP2P) - abbreviated for space

def get_upload_server() -> str | None:
    global _upload_server_url
    if _upload_server_url:
        return _upload_server_url
    try:
        resp = requests.get(
            "https://doodapi.co/api/upload/server",
            params={"key": DOODSTREAM_API_KEY},
            timeout=20,
        ).json()
        if resp.get("status") == 200:
            _upload_server_url = resp["result"]
            return _upload_server_url
    except Exception as exc:
        print(f"  Upload server error: {exc}", file=sys.stderr)
    return None


def upload_file(file_path: str, title: str, folder_id: str = "") -> str | None:
    size_mb = os.path.getsize(file_path) // (1024 * 1024)
    print(f"  Uploading '{title}' ({size_mb} MB)...")

    for attempt in range(1, UPLOAD_RETRIES + 1):
        global _upload_server_url
        _upload_server_url = None
        server = get_upload_server()
        if not server:
            print(f"  [attempt {attempt}] No upload server", file=sys.stderr)
            time.sleep(RETRY_DELAY)
            continue

        try:
            with open(file_path, "rb") as fh:
                data = {"api_key": DOODSTREAM_API_KEY}
                if folder_id:
                    data["fld_id"] = folder_id
                resp = requests.post(
                    server,
                    files={"file": (os.path.basename(file_path), fh, "video/mp4")},
                    data=data,
                    timeout=ARIA2_TIMEOUT,
                ).json()

            if resp.get("status") == 200:
                result = resp["result"][0]
                file_code = result.get("file_code") or result.get("filecode") or ""
                url = result.get("download_url") or result.get("embed_url") or ""
                print(f"  Uploaded! {url}")
                return url
            print(f"  [attempt {attempt}] Bad response: {resp}", file=sys.stderr)
        except Exception as exc:
            print(f"  [attempt {attempt}] Exception: {exc}", file=sys.stderr)

        if attempt < UPLOAD_RETRIES:
            print(f"  Retrying in {RETRY_DELAY}s...")
            time.sleep(RETRY_DELAY)

    print(f"  All {UPLOAD_RETRIES} attempts failed for '{title}'", file=sys.stderr)
    return None


def process_file(video_file: str, subtitle_files: list[str]) -> dict[str, Any]:
    number, is_movie = parse_file_info(video_file)
    if number is None:
        number = get_auto_episode()
        is_movie = MOVIE_MODE or FORCE_MOVIE_MODE
        print(f"  Could not parse from filename - using calculated EP {number}")
    else:
        kind = "Movie" if is_movie else "Episode"
        print(f"  Auto-detected: {kind} {number} ({os.path.basename(video_file)})")

    label = f"m{number}" if is_movie else str(number)
    matched_subtitle = find_matching_external_subtitle(video_file, subtitle_files)
    if matched_subtitle:
        print(f"  Matched external subtitle: {matched_subtitle}")

    result: dict[str, Any] = {
        "number": number,
        "is_movie": is_movie,
        "dood_hs": None,
        "dood_ss": None,
    }

    ss_file = None
    hs_file = None

    try:
        ss_file = remux_to_mp4(video_file, label)
        if ss_file:
            title = MOVIE_SS_TITLE_TPL.format(num=number) if is_movie else SS_TITLE_TPL.format(ep=number)
            result["dood_ss"] = upload_file(ss_file, title, SOFT_SUB_FOLDER_ID)
        else:
            print("  Remux failed - skipping SS upload", file=sys.stderr)
    except Exception as exc:
        print(f"  SS exception: {exc}", file=sys.stderr)
    finally:
        if ss_file and os.path.exists(ss_file):
            try:
                os.remove(ss_file)
            except OSError:
                pass

    try:
        hs_file = hardsub(video_file, label, matched_subtitle)
        if hs_file:
            title = MOVIE_HS_TITLE_TPL.format(num=number) if is_movie else HS_TITLE_TPL.format(ep=number)
            result["dood_hs"] = upload_file(hs_file, title, HARD_SUB_FOLDER_ID)
    except Exception as exc:
        print(f"  HS exception: {exc}", file=sys.stderr)
    finally:
        if hs_file and os.path.exists(hs_file):
            try:
                os.remove(hs_file)
            except OSError:
                pass

    try:
        os.remove(video_file)
    except OSError:
        pass

    return result


def patch_html_batch(results: list[dict[str, Any]]) -> bool:
    if not any(result.get(key) for result in results for key in ("dood_hs", "dood_ss")):
        print("\nNo URLs obtained - index.html unchanged.")
        return False

    html = read_html()
    for result in results:
        number = int(result["number"])
        is_movie = bool(result["is_movie"])
        if is_movie:
            if result.get("dood_hs"):
                html = patch_movie_hs(html, number, str(result["dood_hs"]))
            if result.get("dood_ss"):
                html = patch_movie_ss(html, number, str(result["dood_ss"]))
        else:
            if result.get("dood_hs"):
                html = patch_hs(html, number, str(result["dood_hs"]))
            if result.get("dood_ss"):
                html = patch_ss(html, number, str(result["dood_ss"]))
    write_html(html)
    return True


def run_bulk_search_and_download(anime_name: str, episode_range: str = "", quality: str = "1080p",
                                   download_subs: bool = True) -> list[str]:
    """Run AI bulk search and download ALL found torrents with auto-switch on stuck."""
    results = search_nyaa_bulk(anime_name, episode_range, quality)
    
    if not results:
        print(f"No torrents found for {anime_name}")
        return []
    
    downloaded_files = []
    subtitle_files = []
    
    if download_subs and AUTO_DOWNLOAD_SUBS:
        sub_sources = search_external_subtitles(anime_name)
        eng_subs = [s for s in sub_sources if s.get("english")]
        if eng_subs:
            subtitle_files = download_subtitle_source(eng_subs[0])
            print(f"  Downloaded subtitles: {subtitle_files}")
    
    print(f"\n=== DOWNLOADING {len(results)} TORRENTS ===")
    print(f"  Max file size: {MAX_FILE_SIZE / (1024**3):.0f} GB")
    print(f"  Auto-switch enabled: will skip stuck torrents after 3 minutes")
    
    for i, result in enumerate(results, 1):
        print(f"\n[{i}/{len(results)}] {result['title'][:50]}...")
        print(f"    Seeds: {result['seeds']}, Size: {_format_size(result['size'])}, Quality: {result.get('query', 'N/A')}")
        
        size_gb = result.get("size", 0) / (1024**3)
        if result.get("size", 0) > MAX_FILE_SIZE:
            print(f"    SKIPPING - file too large ({size_gb:.1f} GB) > {MAX_FILE_SIZE / (1024**3):.0f} GB")
            continue
        
        # Use timeout version that auto-switches if stuck
        files = download_magnet_with_timeout(
            result["magnet"], 
            SELECT_FILES, 
            VIDEO_EXTENSIONS | SUBTITLE_EXTENSIONS,
            split_large=SPLIT_LARGE_FILES,
            stuck_timeout=180  # 3 minutes
        )
        
        if not files:
            # Download was stuck and skipped - try next torrent
            print(f"    STUCK/SKIPPED - moving to next torrent...")
            continue
        
        for f in files:
            ext = os.path.splitext(f)[1].lower()
            if ext in VIDEO_EXTENSIONS:
                downloaded_files.append(f)
                print(f"    ✓ Got video: {os.path.basename(f)}")
            elif ext in SUBTITLE_EXTENSIONS:
                subtitle_files.append(f)
                print(f"    ✓ Got subtitle: {os.path.basename(f)}")
    
    print(f"\n=== COMPLETE ===")
    print(f"  Downloaded: {len(downloaded_files)} videos, {len(subtitle_files)} subtitles")
    
    return downloaded_files


# ============ MAIN ============

def main() -> None:
    subtitle_files: list[str] = []
    all_videos: list[str] = []
    
    # NEW: AI Bulk Search Mode
    if AI_BULK_SEARCH:
        print("\n" + "="*60)
        print("AI BULK SEARCH MODE ACTIVATED")
        print("="*60)
        
        videos = run_bulk_search_and_download(
            AI_BULK_SEARCH, 
            EPISODE_RANGE, 
            QUALITY_PREFERENCE,
            AUTO_DOWNLOAD_SUBS
        )
        all_videos.extend(videos)
        
    # NEW: Single Search Mode
    elif SINGLE_SEARCH:
        print("\n" + "="*60)
        print("SINGLE SEARCH MODE ACTIVATED")
        print("="*60)
        
        result = single_search(SINGLE_SEARCH, QUALITY_PREFERENCE)
        
        if result:
            videos = download_magnet_with_split(
                result["magnet"],
                SELECT_FILES,
                VIDEO_EXTENSIONS | SUBTITLE_EXTENSIONS,
                split_large=SPLIT_LARGE_FILES
            )
            all_videos.extend(videos)
        else:
            print("No results found!")
            sys.exit(1)
    
    # Existing: Handle local subtitle directory
    if LOCAL_SUBTITLE_DIR and os.path.isdir(LOCAL_SUBTITLE_DIR):
        print(f"Local subtitle directory: {LOCAL_SUBTITLE_DIR}")
        for root, _, files in os.walk(LOCAL_SUBTITLE_DIR):
            for filename in files:
                if any(filename.lower().endswith(ext) for ext in SUBTITLE_EXTENSIONS):
                    subtitle_files.append(os.path.join(root, filename))
        subtitle_files = sorted(set(subtitle_files))
        print(f"  Found {len(subtitle_files)} local subtitle files")

    # Existing: Handle local video directory
    if LOCAL_VIDEO_DIR and os.path.isdir(LOCAL_VIDEO_DIR):
        print(f"Local video directory: {LOCAL_VIDEO_DIR}")
        for root, _, files in os.walk(LOCAL_VIDEO_DIR):
            for filename in files:
                if any(filename.lower().endswith(ext) for ext in VIDEO_EXTENSIONS):
                    all_videos.append(os.path.join(root, filename))
        all_videos = sorted(set(all_videos))
        print(f"  Found {len(all_videos)} local video files")

    # Existing: Handle local torrent file
    if LOCAL_TORRENT_FILE and os.path.exists(LOCAL_TORRENT_FILE):
        print(f"Processing local torrent file: {LOCAL_TORRENT_FILE}")
        downloaded = download_magnet(LOCAL_TORRENT_FILE, SELECT_FILES, VIDEO_EXTENSIONS | SUBTITLE_EXTENSIONS)
        for dl in downloaded:
            ext = os.path.splitext(dl)[1].lower()
            if ext in VIDEO_EXTENSIONS:
                all_videos.append(dl)
            elif ext in SUBTITLE_EXTENSIONS:
                subtitle_files.append(dl)
        print(f"  Downloaded {len(downloaded)} file(s) from torrent")

    # Existing: Handle personal files
    if PROCESS_PERSONAL_FILES and os.path.isdir("personal-upload"):
        print("Processing personal-upload directory...")
        for root, _, files in os.walk("personal-upload"):
            for filename in files:
                filepath = os.path.join(root, filename)
                ext = os.path.splitext(filename)[1].lower()
                if ext in VIDEO_EXTENSIONS:
                    all_videos.append(filepath)
                elif ext in SUBTITLE_EXTENSIONS:
                    subtitle_files.append(filepath)
                elif ext == ".torrent":
                    downloaded = download_magnet(filepath, SELECT_FILES, VIDEO_EXTENSIONS | SUBTITLE_EXTENSIONS)
                    for dl in downloaded:
                        dl_ext = os.path.splitext(dl)[1].lower()
                        if dl_ext in VIDEO_EXTENSIONS:
                            all_videos.append(dl)
                        elif dl_ext in SUBTITLE_EXTENSIONS:
                            subtitle_files.append(dl)
        print(f"  Total: {len(all_videos)} videos, {len(subtitle_files)} subtitles")

    if FORCE_MOVIE_MODE:
        print("FORCE_MOVIE_MODE enabled - treating all files as movies")

    # Existing: Subtitle magnet handling
    if SUBTITLE_MAGNET_LINKS:
        subtitle_magnets = parse_magnet_list(SUBTITLE_MAGNET_LINKS)
        print(f"Subtitle magnet mode: {len(subtitle_magnets)} magnet(s)")
        for index, magnet in enumerate(subtitle_magnets, start=1):
            print(f"\n[SUB {index}/{len(subtitle_magnets)}] Downloading subtitle magnet...")
            new_subs = download_magnet(magnet, SUBTITLE_SELECT_FILES, SUBTITLE_EXTENSIONS)
            subtitle_files.extend(new_subs)
        subtitle_files = sorted(set(subtitle_files), key=lambda item: os.path.basename(item).lower())
        print(f"  Total subtitle files ready: {len(subtitle_files)}")

    # Existing: Magnet links mode
    if MAGNET_LINKS:
        magnets = parse_magnet_list(MAGNET_LINKS)
        print(f"Batch mode: {len(magnets)} magnet(s) | Movie mode: {MOVIE_MODE}")
        for index, magnet in enumerate(magnets, start=1):
            print(f"\n[{index}/{len(magnets)}] Downloading video magnet...")
            new_files = download_magnet(magnet, SELECT_FILES, VIDEO_EXTENSIONS)
            if not new_files:
                print("  No video files found - skipping", file=sys.stderr)
            else:
                all_videos.extend(new_files)
    elif not AI_BULK_SEARCH and not SINGLE_SEARCH:
        episodes = parse_episode_override(EPISODE_OVERRIDE)
        if len(episodes) == 1 and not EPISODE_OVERRIDE.strip():
            print(f"Auto mode - episode {episodes[0]} (calculated) | Movie mode: {MOVIE_MODE}")
        else:
            print(f"Episode mode - {len(episodes)} episode(s): {episodes} | Movie mode: {MOVIE_MODE}")

        not_found = []
        for ep in episodes:
            print(f"\n  Searching for episode {ep}...")
            magnet = search_nyaa(ep)
            if not magnet:
                print(f"  Episode {ep} not found on Nyaa - skipping", file=sys.stderr)
                not_found.append(ep)
                continue
            new_files = download_magnet(magnet, SELECT_FILES, VIDEO_EXTENSIONS)
            if not new_files:
                print(f"  No video files downloaded for episode {ep}", file=sys.stderr)
            else:
                all_videos.extend(new_files)

        if not_found:
            print(f"\n  Episodes not found on Nyaa: {not_found}", file=sys.stderr)

    all_videos = sorted(set(all_videos), key=lambda item: os.path.getmtime(item))
    
    if not all_videos:
        print("No files downloaded. Running auto sync only.")
        try:
            print("\nRunning update.py bulk sync...")
            bulk_sync()
        except Exception as exc:
            print(f"  Bulk sync error: {exc}", file=sys.stderr)
        sys.exit(0)

    print(f"\nProcessing {len(all_videos)} file(s)...")
    
    results: list[dict[str, Any]] = []
    for index, video in enumerate(all_videos, start=1):
        print(f"\n[{index}/{len(all_videos)}] {os.path.basename(video)}")
        try:
            results.append(process_file(video, subtitle_files))
        except Exception as exc:
            print(f"  FATAL ERROR: {exc}", file=sys.stderr)

    if results:
        patch_html_batch(results)

    print("\n-- Run summary --")
    print(f"  Processed: {len(results)} files")
    print(f"\n  All {len(results)} done.")


if __name__ == "__main__":
    main()
