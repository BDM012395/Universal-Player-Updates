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

def probe(url):
    headers = {"User-Agent": UA, "Accept": "*/*"}
    for method in ("HEAD", "GET"):
        req_headers = dict(headers)
        if method == "GET":
            req_headers["Range"] = "bytes=0-0"
        req = urllib.request.Request(url, headers=req_headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=TIMEOUT) as response:
                code = response.getcode()
                return "ok" if 200 <= code < 400 else ("dead" if code in (401,403,404,410) else "unknown")
        except urllib.error.HTTPError as exc:
            if method == "HEAD" and exc.code in (405, 501):
                continue
            if exc.code in (401, 403, 404, 410):
                return "dead"
            return "unknown"
        except Exception:
            return "unknown"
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
