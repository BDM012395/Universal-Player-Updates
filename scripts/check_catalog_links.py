#!/usr/bin/env python3
"""Build and health-check the shared IPTV catalog and its managed side catalogs."""
import json, re, time, urllib.request, urllib.error, hashlib, datetime, urllib.parse
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
STATE_PATH = ROOT / ".link-health-state.json"
SPORTS_PATH = ROOT / "sports.json"
M3U_PATH = ROOT / "extra-iptv.m3u"
IPTV_PATH = ROOT / "iptv.m3u"
MANIFEST_PATH = ROOT / "catalog-version.json"
MAX_FAILURES = 3
TIMEOUT = 15
UA = "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 Chrome/131.0 Safari/537.36"

INDIA_SOURCES = [
    "https://raw.githubusercontent.com/gnaidu05/iptv/main/playlists/india-active.m3u",
    "https://raw.githubusercontent.com/gnaidu05/iptv/main/playlists/india-active-http.m3u",
    "https://raw.githubusercontent.com/gnaidu05/iptv/main/playlists/india-geo.m3u",
    "https://iptv-org.github.io/iptv/countries/in.m3u",
]
GLOBAL_SPORTS = "https://iptv-org.github.io/iptv/categories/sports.m3u"
GLOBAL_MUSIC = "https://iptv-org.github.io/iptv/categories/music.m3u"

def load_json(path, default):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return default

def fetch_text(url, limit=30 * 1024 * 1024):
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "*/*"})
    with urllib.request.urlopen(req, timeout=35) as response:
        data = response.read(limit + 1)
    if len(data) > limit:
        raise ValueError("playlist exceeds safety size limit")
    return data.decode("utf-8-sig", errors="replace")

def parse_m3u(text, mode="all"):
    rows, meta, seen = [], [], set()
    cricket = re.compile(r"cricket|willow", re.I)
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#EXTM3U"):
            continue
        if line.startswith("#"):
            meta.append(line)
            continue
        if not line.startswith(("http://", "https://")):
            meta = []
            continue
        info = next((x for x in meta if x.upper().startswith("#EXTINF")), "")
        title = info.rsplit(",", 1)[-1].strip() if "," in info else line
        if mode == "cricket" and not cricket.search(info + " " + title):
            meta = []
            continue
        if line not in seen:
            seen.add(line)
            rows.append((meta[:], line, title))
        meta = []
    return rows

def build_source_catalog():
    collected, seen, successful = [], set(), 0
    failures = []
    for source in INDIA_SOURCES:
        try:
            rows = parse_m3u(fetch_text(source))
            if rows:
                successful += 1
                for row in rows:
                    if row[1] not in seen:
                        seen.add(row[1]); collected.append(row)
        except Exception as exc:
            failures.append(f"{source}: {exc}")
    for source, mode in ((GLOBAL_SPORTS, "cricket"), (GLOBAL_MUSIC, "all")):
        try:
            rows = parse_m3u(fetch_text(source), mode)
            if rows:
                successful += 1
                for meta, url, title in rows:
                    if url in seen:
                        continue
                    # Keep global cricket streams in the Sports category.
                    if mode == "cricket":
                        found = False
                        updated = []
                        for line in meta:
                            if line.upper().startswith("#EXTINF"):
                                line = re.sub(r'group-title="[^"]*"', 'group-title="Sports"', line, flags=re.I)
                                if 'group-title=' not in line.lower():
                                    line = line.replace(",", ' group-title="Sports",', 1)
                                found = True
                            updated.append(line)
                        if not found:
                            updated.insert(0, f'#EXTINF:-1 group-title="Sports",{title}')
                        meta = updated
                    seen.add(url); collected.append((meta, url, title))
        except Exception as exc:
            failures.append(f"{source}: {exc}")
    if successful == 0 or not collected or failures:
        # Never publish a partial source snapshot: a temporary source outage must not
        # make its otherwise healthy channels disappear from the shared catalog.
        raise RuntimeError(
            f"Only {successful}/6 IPTV sources refreshed successfully; keeping previous catalog."
        )
    print(f"Fetched {len(collected)} unique streams from all {successful} sources.")
    for failure in failures:
        print("SOURCE WARNING:", failure)
    return collected

def expiry_from_url(url):
    decoded = urllib.parse.unquote(url)
    candidates = re.findall(r'(?:^|[?&~=])(?:exp|expires|expiry|expiration)=(\d{9,13})(?=$|[&~])', decoded, re.I)
    for raw in candidates:
        value = int(raw)
        if value > 100_000_000_000: value //= 1000
        if 1_000_000_000 <= value <= 9_999_999_999: return value
    return None

def request_bytes(url, range_header=None):
    headers = {"User-Agent": UA, "Accept": "*/*"}
    if range_header: headers["Range"] = range_header
    req = urllib.request.Request(url, headers=headers)
    with urllib.request.urlopen(req, timeout=TIMEOUT) as response:
        return response.read(1024 * 1024), response.geturl()

def hls_probe(url):
    try:
        body, final_url = request_bytes(url)
        text = body.decode("utf-8-sig", errors="replace")
        if "#EXTM3U" not in text[:4096]: return "dead"
        lines = [x.strip() for x in text.splitlines() if x.strip()]
        variants = [lines[i + 1] for i, x in enumerate(lines[:-1])
                    if x.startswith("#EXT-X-STREAM-INF") and not lines[i + 1].startswith("#")]
        if variants:
            child = urllib.parse.urljoin(final_url, variants[0])
            body, final_url = request_bytes(child)
            text = body.decode("utf-8-sig", errors="replace")
            if "#EXTM3U" not in text[:4096]: return "dead"
            lines = [x.strip() for x in text.splitlines() if x.strip()]
        segments = [x for x in lines if not x.startswith("#")]
        if not segments: return "unknown"
        request_bytes(urllib.parse.urljoin(final_url, segments[0]), "bytes=0-0")
        return "ok"
    except urllib.error.HTTPError as exc:
        return "dead" if exc.code in (401, 403, 404, 410) else "unknown"
    except Exception:
        return "unknown"

def probe(url):
    if ".m3u8" in urllib.parse.urlparse(url).path.lower():
        return hls_probe(url)
    try:
        request_bytes(url, "bytes=0-0"); return "ok"
    except urllib.error.HTTPError as exc:
        return "dead" if exc.code in (401, 403, 404, 410) else "unknown"
    except Exception:
        return "unknown"

def check(url, state, known_result=None):
    key = hashlib.sha256(url.encode()).hexdigest()
    exp = expiry_from_url(url)
    if exp is not None and exp <= int(time.time()):
        state.pop(key, None); return "expired"
    result = known_result if known_result is not None else probe(url)
    if result == "ok":
        state.pop(key, None); return "keep"
    if result == "dead":
        count = int(state.get(key, 0)) + 1
        if count >= MAX_FAILURES:
            state.pop(key, None); return "dead"
        state[key] = count
        print(f"UNHEALTHY CHECK {count}/{MAX_FAILURES}: {url}")
    return "keep"

def check_json_sports(state):
    sports = load_json(SPORTS_PATH, {"version": 1, "items": []})
    kept, removed, changed = [], [], False
    for item in sports.get("items", []):
        url = str(item.get("url", "")).strip()
        result = check(url, state) if url else "expired"
        if result in ("expired", "dead"):
            removed.append(item.get("title") or url); changed = True
        else: kept.append(item)
    if changed:
        sports["items"] = kept
        sports["updatedAt"] = datetime.datetime.now(datetime.timezone.utc).date().isoformat()
        SPORTS_PATH.write_text(json.dumps(sports, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return changed, removed

def check_m3u_file(path, state):
    if not path.exists(): return False, []
    lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    output, pending, removed, changed = [], [], [], False
    for line in lines:
        value = line.strip()
        if not value:
            if not pending: output.append(line)
            continue
        if value.startswith("#"):
            pending.append(line); continue
        if value.startswith(("http://", "https://")):
            result = check(value, state)
            if result in ("expired", "dead"):
                title_line = next((x for x in pending if x.upper().startswith("#EXTINF")), "")
                removed.append(title_line.rsplit(",", 1)[-1].strip() if "," in title_line else value)
                changed = True
            else:
                output.extend(pending); output.append(line)
            pending = []
        else:
            output.extend(pending); output.append(line); pending = []
    output.extend(pending)
    if changed: path.write_text("\n".join(output).rstrip() + "\n", encoding="utf-8")
    return changed, removed

def check_source_catalog(state):
    # A source-fetch failure never replaces the last known good online catalog.
    source_rows = build_source_catalog()
    previous = IPTV_PATH.read_text(encoding="utf-8", errors="replace") if IPTV_PATH.exists() else ""
    # Probe independent streams concurrently; apply failure counters serially.
    from concurrent.futures import ThreadPoolExecutor
    now = int(time.time())
    urls = [url for _, url, _ in source_rows]
    results = {}
    with ThreadPoolExecutor(max_workers=24) as pool:
        futures = {}
        for url in urls:
            exp = expiry_from_url(url)
            if exp is None or exp > now:
                futures[url] = pool.submit(probe, url)
        for url, future in futures.items():
            try:
                results[url] = future.result()
            except Exception:
                results[url] = "unknown"
    output = ["#EXTM3U"]
    kept, removed, changed = [], [], False
    for meta, url, title in source_rows:
        exp = expiry_from_url(url)
        if exp is not None and exp <= now:
            state.pop(hashlib.sha256(url.encode()).hexdigest(), None)
            result = "expired"
        else:
            result = check(url, state, results.get(url, "unknown"))
        if result in ("expired", "dead"):
            removed.append(title); changed = True
            continue
        output.extend(meta)
        output.append(url)
        kept.append(url)
    content = "\\n".join(output) + "\\n"
    if content != previous:
        IPTV_PATH.write_text(content, encoding="utf-8")
        changed = True
    print(f"Online IPTV catalog: {len(kept)} kept, {len(removed)} removed in this run.")
    return changed, removed

def main():
    state = load_json(STATE_PATH, {})
    removed = []
    changed_iptv, gone = check_source_catalog(state); removed.extend(gone)
    changed_sports, gone = check_json_sports(state); removed.extend(gone)
    changed_extra, gone = check_m3u_file(M3U_PATH, state); removed.extend(gone)
    manifest = load_json(MANIFEST_PATH, {"sportsVersion": 1, "extraIptvVersion": 1, "iptvVersion": 0})
    if changed_iptv: manifest["iptvVersion"] = int(manifest.get("iptvVersion", 0)) + 1
    if changed_sports: manifest["sportsVersion"] = int(manifest.get("sportsVersion", 0)) + 1
    if changed_extra: manifest["extraIptvVersion"] = int(manifest.get("extraIptvVersion", 0)) + 1
    if changed_iptv or changed_sports or changed_extra:
        manifest["updatedAt"] = datetime.datetime.now(datetime.timezone.utc).date().isoformat()
        MANIFEST_PATH.write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    STATE_PATH.write_text(json.dumps(state, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"Removed {len(removed)} expired/dead catalog link(s).")
    for title in removed: print("REMOVED:", title)
    if not removed: print("No expired/dead links found.")

if __name__ == "__main__":
    main()
