#!/usr/bin/env python3
"""Scheduled health cleanup for every stream in the shared public catalog."""
import json, os, re, time, urllib.request, urllib.error, hashlib, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
STATE_PATH = ROOT / ".link-health-state.json"
SPORTS_PATH = ROOT / "sports.json"
M3U_PATH = ROOT / "extra-iptv.m3u"
MANIFEST_PATH = ROOT / "catalog-version.json"
MAX_FAILURES = 3
TIMEOUT = 12
UA = "Mozilla/5.0 (Linux; Android 15) AppleWebKit/537.36 Chrome/131.0 Mobile Safari/537.36"

def load_json(path, default):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return default

def expiry_from_url(url):
    # Handles signed URL forms such as ?hdntl=exp=...~hmac=... and ?expires=...
    decoded = urllib.parse.unquote(url)
    candidates = re.findall(r'(?:^|[?&~=])(?:exp|expires|expiry|expiration)=(\d{9,13})(?=$|[&~])', decoded, re.I)
    for raw in candidates:
        value = int(raw)
        if value > 100_000_000_000:
            value //= 1000
        if 1_000_000_000 <= value <= 9_999_999_999:
            return value
    return None

def request_bytes(url, range_header=None):
    headers = {"User-Agent": UA, "Accept": "*/*"}
    if range_header:
        headers["Range"] = range_header
    req = urllib.request.Request(url, headers=headers)
    with urllib.request.urlopen(req, timeout=TIMEOUT) as response:
        code = response.getcode()
        if not 200 <= code < 400:
            raise urllib.error.HTTPError(url, code, "Bad HTTP status", response.headers, None)
        return response.read(1024 * 1024), response.geturl()

def hls_probe(url):
    """Validate HLS syntax and at least one child playlist/media segment."""
    try:
        body, final_url = request_bytes(url)
        text = body.decode("utf-8-sig", errors="replace")
        if "#EXTM3U" not in text[:4096]:
            return "dead"
        lines = [line.strip() for line in text.splitlines() if line.strip()]
        variants = [lines[i + 1] for i, line in enumerate(lines[:-1])
                    if line.startswith("#EXT-X-STREAM-INF") and not lines[i + 1].startswith("#")]
        if variants:
            child_url = urllib.parse.urljoin(final_url, variants[0])
            child_body, final_url = request_bytes(child_url)
            child_text = child_body.decode("utf-8-sig", errors="replace")
            if "#EXTM3U" not in child_text[:4096]:
                return "dead"
            lines = [line.strip() for line in child_text.splitlines() if line.strip()]
        segments = [line for line in lines if not line.startswith("#")]
        if not segments:
            return "unknown"
        segment_url = urllib.parse.urljoin(final_url, segments[0])
        request_bytes(segment_url, "bytes=0-0")
        return "ok"
    except urllib.error.HTTPError as exc:
        return "dead" if exc.code in (401, 403, 404, 410) else "unknown"
    except Exception:
        return "unknown"

def probe(url):
    if ".m3u8" in urllib.parse.urlparse(url).path.lower():
        return hls_probe(url)
    try:
        request_bytes(url, "bytes=0-0")
        return "ok"
    except urllib.error.HTTPError as exc:
        return "dead" if exc.code in (401, 403, 404, 410) else "unknown"
    except Exception:
        return "unknown"

def check(url, state):
    exp = expiry_from_url(url)
    if exp is not None and exp <= int(time.time()):
        state.pop(hashlib.sha256(url.encode()).hexdigest(), None)
        return "expired"
    key = hashlib.sha256(url.encode()).hexdigest()
    result = probe(url)
    if result == "ok":
        state.pop(key, None)
        return "keep"
    if result == "dead":
        count = int(state.get(key, 0)) + 1
        if count >= MAX_FAILURES:
            state.pop(key, None)
            return "dead"
        state[key] = count
        print(f"UNHEALTHY CHECK {count}/{MAX_FAILURES}: {url}")
    return "keep"

def main():
    state = load_json(STATE_PATH, {})
    removed = []
    changed_sports = False
    sports = load_json(SPORTS_PATH, {"version": 1, "items": []})
    kept_items = []
    for item in sports.get("items", []):
        url = str(item.get("url", "")).strip()
        if not url:
            removed.append(item.get("title", "Untitled stream"))
            changed_sports = True
            continue
        result = check(url, state)
        if result in ("expired", "dead"):
            removed.append(item.get("title") or url)
            changed_sports = True
        else:
            kept_items.append(item)
    if changed_sports:
        sports["items"] = kept_items
        sports["updatedAt"] = datetime.datetime.now(datetime.timezone.utc).date().isoformat()
        SPORTS_PATH.write_text(json.dumps(sports, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    changed_m3u = False
    if M3U_PATH.exists():
        lines = M3U_PATH.read_text(encoding="utf-8", errors="replace").splitlines()
        output, pending_meta = [], []
        for line in lines:
            stripped = line.strip()
            if not stripped:
                if not pending_meta:
                    output.append(line)
                continue
            if stripped.startswith("#"):
                pending_meta.append(line)
                continue
            result = check(stripped, state)
            if result in ("expired", "dead"):
                title = next((re.search(r'tvg-name="([^"]+)"', x).group(1)
                              for x in pending_meta if 'tvg-name="' in x), stripped)
                removed.append(title)
                changed_m3u = True
                pending_meta = []
            else:
                output.extend(pending_meta)
                output.append(line)
                pending_meta = []
        # Preserve trailing non-entry metadata only when no URL was removed after it.
        if pending_meta:
            output.extend(pending_meta)
        if changed_m3u:
            M3U_PATH.write_text("\n".join(output).rstrip() + "\n", encoding="utf-8")

    manifest = load_json(MANIFEST_PATH, {"sportsVersion": 1, "extraIptvVersion": 1})
    if changed_sports:
        manifest["sportsVersion"] = int(manifest.get("sportsVersion", 0)) + 1
    if changed_m3u:
        manifest["extraIptvVersion"] = int(manifest.get("extraIptvVersion", 0)) + 1
    if changed_sports or changed_m3u:
        manifest["updatedAt"] = datetime.datetime.now(datetime.timezone.utc).date().isoformat()
        MANIFEST_PATH.write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    STATE_PATH.write_text(json.dumps(state, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"Removed {len(removed)} expired/dead catalog link(s).")
    for title in removed:
        print(f"REMOVED: {title}")
    if not removed:
        print("No expired/dead links found.")

if __name__ == "__main__":
    import urllib.parse
    main()
