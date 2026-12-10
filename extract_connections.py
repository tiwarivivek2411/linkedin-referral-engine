"""Extract 1st-degree LinkedIn connections via Chrome auto-detection or LinkedIn CSV export.

Modes:
  1. Chrome live extraction (macOS):
     python3 extract_connections.py --profile candidate_profile.json
  2. Official LinkedIn Connections.csv import (macOS / Windows / Linux):
     python3 extract_connections.py --profile candidate_profile.json --import-csv Connections.csv

Strict Guardrail: Read-only collection. Never sends messages or connection requests.
"""

import argparse
import csv
import json
import os
import re
import time
import urllib.parse
from typing import Any, Dict, List

from chrome_bridge import detect_linkedin_tab, run_js_on_tab, set_tab_url
from config_loader import load_profile


DEFAULT_COMPANY_STOPWORDS = [
    "building", "scaling", "helping", "looking", "seeking", "open to",
    "engineer", "developer", "manager", "lead", "intern", "student",
    "years", "yoe", "java", "python", "cloud", "aws", "data", "ai", "ml",
]

ALPHABET_SWEEP = list("aeiousrnmkpdvtbc hlgjfw yzqx".replace(" ", ""))


def parse_company_basic(headline: str, known_companies: List[str]) -> str:
    if not headline:
        return ""
    for comp in known_companies:
        if len(comp) <= 2:
            continue
        pattern = r"(?i)\b" + re.escape(comp) + r"\b"
        if re.search(pattern, headline):
            return comp
    m = re.search(
        r"(?:@|\bat\b|\bwith\b)\s+([A-Za-z0-9&.\- ]+?)(?:\s*\||\s*•|\s*·|\s*—|\s*,|\s*\(|$)",
        headline,
        re.I,
    )
    if m:
        comp = re.sub(r"^(the|a)\s+", "", m.group(1).strip(), flags=re.I)
        if 1 < len(comp) < 40 and not any(w in comp.lower() for w in DEFAULT_COMPANY_STOPWORDS[:5]):
            return comp
    parts = re.split(r"[|•·—]", headline)
    for p in parts[1:]:
        p = p.strip()
        if 1 < len(p) < 30 and not any(w in p.lower() for w in DEFAULT_COMPANY_STOPWORDS):
            return p
    return ""


def normalize_profile_url(url: str) -> str:
    if not url:
        return ""
    clean = url.split("?")[0].strip().rstrip("/")
    return clean


def import_linkedin_csv(csv_path: str, existing: Dict[str, Dict[str, Any]]) -> int:
    """Import official LinkedIn Connections.csv (skips LinkedIn's leading Notes lines)."""
    if not os.path.exists(csv_path):
        raise FileNotFoundError(f"Connections CSV not found: {csv_path}")

    with open(csv_path, "r", encoding="utf-8-sig", errors="replace") as f:
        lines = f.readlines()

    header_idx = None
    for idx, line in enumerate(lines[:15]):
        low = line.lower()
        if "first name" in low and "last name" in low and ("url" in low or "company" in low):
            header_idx = idx
            break

    if header_idx is None:
        raise ValueError(
            f"Could not find LinkedIn CSV header ('First Name,Last Name,...') in {csv_path}"
        )

    reader = csv.DictReader(lines[header_idx:])
    added = 0
    for row in reader:
        first = (row.get("First Name") or "").strip()
        last = (row.get("Last Name") or "").strip()
        name = f"{first} {last}".strip() or (row.get("Name") or "").strip()
        url = normalize_profile_url(row.get("URL") or row.get("Profile URL") or "")
        company = (row.get("Company") or "").strip()
        position = (row.get("Position") or "").strip()
        headline = (row.get("Headline") or "").strip()
        if not headline:
            if position and company:
                headline = f"{position} @ {company}"
            else:
                headline = position or company

        if not url and not name:
            continue
        key = url or f"name:{name.lower()}"
        if key not in existing:
            existing[key] = {
                "name": name,
                "url": url,
                "headline": headline,
                "company": company,
                "location": (row.get("Location") or "").strip(),
            }
            added += 1
        else:
            if company and not existing[key].get("company"):
                existing[key]["company"] = company
            if headline and not existing[key].get("headline"):
                existing[key]["headline"] = headline
    return added


def extract_current_page(filter_url: str) -> List[Dict[str, str]]:
    """Resilient DOM extractor for LinkedIn people search results."""
    js = r"""
    const anchors = Array.from(document.querySelectorAll('a[href*="/in/"]'));
    const seen = new Set();
    const connections = [];

    for (const link of anchors) {
        const card = link.closest('li, div[data-view-name="search-entity-result-universal-template"], div.entity-result, div[role="listitem"]') || link.parentElement?.parentElement?.parentElement;
        if (!card) continue;
        const text = (card.innerText || '').trim();
        if (!/\b1st\b/.test(text)) continue;

        const url = link.href.split('?')[0].replace(/\/+$/, '');
        if (!url.includes('/in/') || seen.has(url)) continue;
        seen.add(url);

        const lines = text.split('\n').map(l => l.trim()).filter(Boolean);
        if (!lines.length) continue;

        const name = lines[0]
            .replace(/[\u2022\u00b7•]\s*1st.*/g, '')
            .replace(/\b1st\b/g, '')
            .trim();
        let headline = '';
        let location = '';

        for (let i = 1; i < lines.length; i++) {
            const line = lines[i];
            if (/\b1st\b|followers?|mutual connection|Message|Connect/i.test(line) && line.length < 40) continue;
            if (!headline) {
                headline = line;
            } else if (!location && (line.includes(',') || /India|States|Area|Remote|Canada|Kingdom|Singapore|Germany|Australia|City/i.test(line))) {
                location = line;
            }
        }

        if (name) {
            connections.push({ name, url, headline, location });
        }
    }
    return connections;
    """
    res = run_js_on_tab(js, filter_url=filter_url)
    return res if isinstance(res, list) else []


def url_matches(target_url: str, current_url: str) -> bool:
    tp = urllib.parse.parse_qs(urllib.parse.urlparse(target_url).query)
    cp = urllib.parse.parse_qs(urllib.parse.urlparse(current_url).query)
    for k, v in tp.items():
        if cp.get(k) != v:
            return False
    return True


def nav_and_wait(target_url: str, filter_url: str, min_wait: float = 1.2, max_wait: float = 6.0) -> bool:
    status = set_tab_url(target_url, filter_url=filter_url)
    if status != "OK":
        return False
    start = time.time()
    time.sleep(min_wait)
    while time.time() - start < max_wait:
        res = run_js_on_tab(
            """
            const text = document.body ? document.body.innerText : "";
            const noResults = text.includes("No results found");
            const cards = document.querySelectorAll('a[href*="/in/"]').length;
            return { url: window.location.href, noResults, cards };
            """,
            filter_url=filter_url,
        )
        if isinstance(res, dict):
            curr = res.get("url", "")
            if url_matches(target_url, curr):
                if res.get("noResults"):
                    return False
                if res.get("cards", 0) > 0:
                    return True
        time.sleep(0.25)
    return False


def extract_connections_tab(filter_url: str) -> List[Dict[str, str]]:
    set_tab_url("https://www.linkedin.com/mynetwork/invite-connect/connections/", filter_url=filter_url)
    time.sleep(2.5)
    js = r"""
    const anchors = Array.from(document.querySelectorAll('a[href*="/in/"]'));
    const seen = new Set();
    const out = [];
    for (const link of anchors) {
        const card = link.closest('li, div.mn-connection-card, div[role="listitem"]') || link.parentElement?.parentElement;
        if (!card) continue;
        const url = link.href.split('?')[0].replace(/\/+$/, '');
        if (!url.includes('/in/') || seen.has(url)) continue;
        seen.add(url);
        const lines = (card.innerText || '').split('\n').map(l => l.trim()).filter(Boolean);
        if (!lines.length) continue;
        const name = lines[0];
        const headline = lines.length > 1 ? lines[1] : '';
        if (name && !/^(Home|My Network|Jobs|Messaging|Notifications)$/i.test(name)) {
            out.push({ name, url, headline, location: '' });
        }
    }
    return out;
    """
    res = run_js_on_tab(js, filter_url=filter_url)
    return res if isinstance(res, list) else []


def save_connections(path: str, connections_map: Dict[str, Dict[str, Any]]) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(list(connections_map.values()), f, indent=2, ensure_ascii=False)


def main():
    parser = argparse.ArgumentParser(description="Extract 1st-degree LinkedIn connections.")
    parser.add_argument("--profile", default=None, help="Path to candidate_profile.json")
    parser.add_argument("--import-csv", default=None, help="Import official LinkedIn Connections.csv instead of Chrome scraping")
    parser.add_argument("--max-pages", type=int, default=40, help="Max default search pages to scan (default: 40)")
    parser.add_argument("--target-count", type=int, default=2000, help="Stop sweeping once this many unique connections are collected")
    parser.add_argument("--skip-geo", action="store_true", help="Skip geoUrn faceted sweeps")
    parser.add_argument("--skip-keywords", action="store_true", help="Skip keyword faceted sweeps")
    args = parser.parse_args()

    profile = load_profile(args.profile)
    out_file = profile["_resolved_paths"]["connections_file"]
    filter_url = profile.get("browser", {}).get("chrome_url_filter", "linkedin.com")
    known_companies = sorted(set(profile["networking"]["company_aliases"].values()))

    all_connections: Dict[str, Dict[str, Any]] = {}
    if os.path.exists(out_file):
        with open(out_file, "r", encoding="utf-8") as f:
            for item in json.load(f):
                url = normalize_profile_url(item.get("url", ""))
                key = url or f"name:{(item.get('name') or '').lower()}"
                item["url"] = url
                all_connections[key] = item
        print(f"Loaded {len(all_connections)} existing connections from {out_file}.")

    if args.import_csv:
        added = import_linkedin_csv(args.import_csv, all_connections)
        save_connections(out_file, all_connections)
        print(f"Imported {added} new connections from {args.import_csv}. Total: {len(all_connections)} -> {out_file}")
        return

    active_url = detect_linkedin_tab(filter_url=filter_url)
    if not active_url:
        raise SystemExit(
            f"No active Chrome tab matching '{filter_url}' detected.\n"
            f"Either open LinkedIn in Google Chrome (logged in) on macOS, or export Connections.csv from\n"
            f"LinkedIn Settings -> Data Privacy -> Get a copy of your data, and run:\n"
            f"  python3 extract_connections.py --import-csv Connections.csv"
        )
    print(f"Auto-detected LinkedIn tab: {active_url}")

    # 1. Connections tab
    for c in extract_connections_tab(filter_url):
        c["company"] = parse_company_basic(c.get("headline", ""), known_companies)
        all_connections.setdefault(c["url"], c)
    print(f"After connections tab: {len(all_connections)} unique connections.")

    # 2. Default 1st-degree search pages
    for page in range(1, args.max_pages + 1):
        if len(all_connections) >= args.target_count:
            break
        url = f"https://www.linkedin.com/search/results/people/?origin=MEMBER_PROFILE_CANNED_SEARCH&network=%5B%22F%22%5D&page={page}"
        if not nav_and_wait(url, filter_url):
            break
        time.sleep(0.25)
        page_conns = extract_current_page(filter_url)
        if not page_conns:
            break
        new_cnt = 0
        for c in page_conns:
            c["company"] = parse_company_basic(c.get("headline", ""), known_companies)
            if c["url"] not in all_connections:
                all_connections[c["url"]] = c
                new_cnt += 1
        print(f"Page {page:3d}: +{new_cnt:2d} new | Total: {len(all_connections)}", flush=True)
        if page % 5 == 0:
            save_connections(out_file, all_connections)

    # 3. Geo facet sweep
    if not args.skip_geo and len(all_connections) < args.target_count:
        geo_urns = profile["networking"].get("geo_urns") or {}
        for label, urn in geo_urns.items():
            for page in range(1, 8):
                if len(all_connections) >= args.target_count:
                    break
                url = f"https://www.linkedin.com/search/results/people/?origin=FACETED_SEARCH&network=%5B%22F%22%5D&geoUrn=%5B%22{urn}%22%5D&page={page}"
                if not nav_and_wait(url, filter_url):
                    break
                page_conns = extract_current_page(filter_url)
                if not page_conns:
                    break
                new_cnt = 0
                for c in page_conns:
                    c["company"] = parse_company_basic(c.get("headline", ""), known_companies)
                    if c["url"] not in all_connections:
                        all_connections[c["url"]] = c
                        new_cnt += 1
                print(f"Geo {label:15s} P{page:02d}: +{new_cnt:2d} | Total: {len(all_connections)}", flush=True)
                if new_cnt == 0 and page >= 3:
                    break
            save_connections(out_file, all_connections)

    # 4. Keyword sweep (configured extra keywords + target companies + alphabet)
    if not args.skip_keywords and len(all_connections) < args.target_count:
        keywords: List[str] = []
        for kw in profile["networking"].get("extra_sweep_keywords", []):
            if kw not in keywords:
                keywords.append(kw)
        for school in profile["networking"].get("alumni_schools", []):
            lbl = school.get("label")
            if lbl and lbl not in keywords:
                keywords.append(lbl)
        for comp in sorted(set(profile["networking"]["company_aliases"].values()))[:30]:
            if comp not in keywords:
                keywords.append(comp)
        for ch in ALPHABET_SWEEP:
            if ch not in keywords:
                keywords.append(ch)

        for kw in keywords:
            if len(all_connections) >= args.target_count:
                break
            for page in range(1, 6):
                url = (
                    "https://www.linkedin.com/search/results/people/"
                    f"?origin=FACETED_SEARCH&network=%5B%22F%22%5D&keywords={urllib.parse.quote(kw)}&page={page}"
                )
                if not nav_and_wait(url, filter_url):
                    break
                page_conns = extract_current_page(filter_url)
                if not page_conns:
                    break
                new_cnt = 0
                for c in page_conns:
                    c["company"] = parse_company_basic(c.get("headline", ""), known_companies)
                    if c["url"] not in all_connections:
                        all_connections[c["url"]] = c
                        new_cnt += 1
                print(f"KW '{kw:18s}' P{page:02d}: +{new_cnt:2d} | Total: {len(all_connections)}", flush=True)
                if new_cnt == 0 and page >= 2:
                    break
            save_connections(out_file, all_connections)

    save_connections(out_file, all_connections)
    print(f"Saved {len(all_connections)} unique connections to {out_file}.")


if __name__ == "__main__":
    main()
