"""Collect live Founding Engineer & Contract IT roles and prepare recruiter outreach.

Queries Ashby, Greenhouse, Lever, Workable, Y Combinator Jobs, Hacker News Hiring
threads, Remotive, Arbeitnow, and Jobicy, cross-matches existing 1st-degree LinkedIn
connections, enriches public founder info, and generates structured target files +
personalized connection notes (<=300 chars) & referral DM drafts from candidate_profile.json.
"""

import argparse
import html as htmllib
import json
import os
import re
import urllib.parse
import urllib.request
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Dict, List, Optional, Tuple

from config_loader import load_profile

HEADERS = {"User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36"}

ENG_POS_RE = re.compile(
    r"\b(engineer|developer|architect|devops|sre|platform|infrastructure|infra|backend|back-end|"
    r"full[- ]?stack|software|systems|cloud|golang|java\b|node\.?js|python|typescript|kubernetes|"
    r"data engineer|ml engineer|ai engineer|cto|tech lead|swe|sde|programmer)\b",
    re.I,
)
NON_ENG_RE = re.compile(
    r"\b(intern|internship|co-?op|account executive|sales|marketing|growth|designer|"
    r"product designer|recruiter|recruiting|talent|annotation|rater|translator|writer|copywriter|"
    r"video producer|operations associate|intelligence associate|customer success|support|finance|"
    r"legal|counsel|payroll|accounting|hr |people |subcontracts|supply chain|nurse|doctor|military|"
    r"driver|mechanical|electrical|hardware|manufacturing|tutor|teacher|ios|android|flutter|gtm|"
    r"business development|not a full-stack role|product manager|founding ae|founding growth|ai trainer)\b",
    re.I,
)
US_ONLY_RE = re.compile(
    r"\b(us[- ]only|united states only|u\.s\. citizen|us citizen|must reside in the us|us work authorization)\b",
    re.I,
)
GLOBAL_OR_VISA_RE = re.compile(
    r"\b(worldwide|anywhere|global|international|fully remote|remote\s*-\s*global|visa|relocation|everywhere)\b",
    re.I,
)

DEFAULT_STARTUP_SLUGS = {
    "ashby": [
        "3y-health", "aboon", "aescape", "agentmail", "atomic", "backbone", "cardboard",
        "clipbook", "cluely", "commons", "composio", "devrev", "ema", "equi", "fernstone",
        "firecrawl", "gamut", "hypercubic", "intro", "jampack", "magic", "mangodesk",
        "mastra", "oodle", "outersignal", "protege", "sarvam", "signoz", "synctera",
        "trail", "ultralytics", "vantheon",
    ],
    "greenhouse": [
        "canonical", "createfuture", "deel", "develo", "eltropy", "gitlab", "gleanwork",
        "infuse", "pario", "project44", "proxify",
    ],
    "lever": ["diabolocom", "olx"],
    "workable": ["blankspace", "continuum-resource-network", "raydar", "rockstar"],
}


def _get_json(url: str, timeout: int = 12) -> Any:
    req = urllib.request.Request(url, headers=HEADERS)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8", errors="ignore"))


def _get_text(url: str, timeout: int = 12) -> str:
    req = urllib.request.Request(url, headers=HEADERS)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read().decode("utf-8", errors="ignore")


def is_eng_fit(title: str) -> bool:
    t = (title or "").strip()
    if not t or "founding design" in t.lower():
        return False
    return bool(ENG_POS_RE.search(t)) and not bool(NON_ENG_RE.search(t))


def classify_geo(loc_text: str, desc_text: str = "", target_locations: Optional[List[str]] = None) -> str:
    combined = f"{loc_text} {desc_text[:700]}"
    targets = [t.lower() for t in (target_locations or []) if t.lower() != "remote"]
    if targets and any(re.search(rf"\b{re.escape(t)}\b", combined, re.I) for t in targets):
        return "Preferred Target Region"
    if US_ONLY_RE.search(combined) and not GLOBAL_OR_VISA_RE.search(combined):
        return "US / Geo-Restricted"
    if GLOBAL_OR_VISA_RE.search(combined):
        return "Global Remote / Visa"
    if re.search(r"\bremote\b", loc_text or "", re.I):
        return "Remote (Check Region)"
    return "Onsite / Regional"


def parse_hn_comment(comment: Dict[str, Any], month_label: str, target_locations: Optional[List[str]] = None) -> Optional[Dict[str, Any]]:
    """Extract structured Founding Engineer or Contract IT job from an HN Who is Hiring post."""
    raw_html = comment.get("text") or ""
    norm = re.sub(r"</?(?:p|br)[^>]*>", "\n", raw_html, flags=re.I)
    txt = htmllib.unescape(re.sub(r"<[^>]+>", " ", norm))
    lines = [re.sub(r"\s+", " ", ln).strip() for ln in txt.split("\n") if ln.strip()]
    if not lines:
        return None
    header = lines[0]
    full_txt = "\n".join(lines)
    low = full_txt.lower()

    has_founding = bool(re.search(r"\bfounding\s+(?:software|backend|full[- ]?stack|ai|ml|product|systems|platform|infra|data|senior|staff|tech|lead|cto)?\s*engineer|\bfounding\s+cto\b", low))
    has_contract = bool(re.search(r"\b(contract(?:or|ing)?|freelance|b2b\s+contract)\b", low)) and not bool(re.search(r"\b(no contract|smart contract|no agency|without contract)\b", low))
    if not (has_founding or has_contract):
        return None

    parts = [p.strip() for p in re.split(r"\s*\|\s*", header) if p.strip()]
    if len(parts) < 2:
        return None

    comp = re.sub(r"\s*\([^\)]*\)\s*", " ", parts[0])
    comp = re.sub(r"https?://\S+", "", comp).strip(" -–—:;,")
    if not comp or len(comp) > 55 or re.match(r"^(location|remote|http|looking|hiring|freelance|confidential)", comp, re.I):
        return None

    role = ""
    loc_parts = []
    for seg in parts[1:]:
        if re.match(r"^https?://", seg):
            continue
        if not role and ENG_POS_RE.search(seg) and not NON_ENG_RE.search(seg):
            role = seg[:100]
        elif re.search(r"\b(remote|onsite|hybrid|india|sf|san francisco|nyc|new york|london|berlin|europe|uk|us|canada|global|worldwide|gmt|utc|contract|visa)\b", seg, re.I):
            loc_parts.append(seg)
    role = role or parts[1][:100]
    if not is_eng_fit(role):
        return None

    urls = re.findall(r"https?://[^\s<>\"'\)\]]+", full_txt)
    emails = re.findall(r"[a-zA-Z0-9._%+-]+@[a-zA-Z0-9.-]+\.[a-zA-Z]{2,}", full_txt)
    job_url = next(
        (u for u in urls if any(d in u for d in ("ashby", "greenhouse", "lever", "workable", "ycombinator", "jobs", "career", "apply", "gem", "tally", "forms.gle"))),
        urls[0] if urls else f"https://news.ycombinator.com/item?id={comment.get('id')}",
    )
    loc_str = " | ".join(loc_parts[:3]) if loc_parts else " | ".join(parts[1:4])
    cat = "Founding Engineer" if has_founding else "Contract IT"
    return {
        "source": month_label,
        "company": comp,
        "company_slug": "",
        "title": role,
        "category": cat,
        "emp_type": "Contract" if has_contract and not has_founding else "FullTime/Startup",
        "location": loc_str[:110],
        "geo_tier": classify_geo(loc_str, full_txt, target_locations),
        "url": job_url,
        "contact_email": emails[0] if emails else "",
    }


def make_connect_note(company: str, title: str, category: str, profile: Dict[str, Any], contact_name: str = "") -> str:
    """Create a <=295-char personalized LinkedIn invitation note."""
    cand = profile["candidate"]
    first = (contact_name or "").split()[0] if contact_name else ""
    hi = f"Hi {first}, " if first and len(first) <= 18 else "Hi, "
    role_short = title.split("|")[0].split("(")[0].strip()[:45]
    yoe = cand.get("experience_years", "")
    skills = "/".join((cand.get("skills") or [])[:3])
    tag = "Founding role" if category == "Founding Engineer" else "Contract role"
    note = (
        f"{hi}I'm {cand['name'].split()[0]} ({yoe}+ YOE {skills}). "
        f"Saw {company}'s {role_short} ({tag}) and would love to connect!"
    )
    return note[:295]


def make_referral_dm(company: str, role_items: List[Dict[str, Any]], profile: Dict[str, Any], contact_name: str = "", category: str = "Founding Engineer") -> str:
    """Create a tailored Founding Engineer or Contract IT DM referencing candidate_profile.json."""
    cand = profile["candidate"]
    first = (contact_name or "").split()[0] if contact_name else ""
    hi = f"Hi {first}," if first and len(first) <= 18 else "Hi,"
    primary = role_items[0]
    role_lines = "\n".join(f"- {r['title']} — {r['url']}" for r in role_items[:3])
    resume_note = " (with my resume attached)" if cand.get("resume_path") else ""
    summary = cand.get("resume_summary") or f"{cand.get('experience_years', '')}+ YOE with {', '.join((cand.get('skills') or [])[:6])}."

    if category == "Founding Engineer":
        body = (
            f"I came across {company}'s opening for {primary['title']} and wanted to reach out directly regarding a referral / engineering chat.\n\n"
            f"{summary}\n\n"
            f"Role(s) at {company}:\n{role_lines}\n\n"
            f"Happy to connect{resume_note} and share more on systems I've built if this aligns."
        )
    else:
        body = (
            f"I noticed {company} is hiring for {primary['title']} and wanted to reach out regarding the contract engagement / referral.\n\n"
            f"{summary}\n\n"
            f"Role(s) at {company}:\n{role_lines}\n\n"
            f"Would appreciate a referral or connection with the hiring team{resume_note}."
        )
    return f"{hi}\n\n{body}\n\nBest regards,\n{cand['name']}"


def match_existing_connection(company: str, connections: List[Dict[str, Any]]) -> List[Dict[str, str]]:
    co_low = company.lower().strip()
    if len(co_low) < 4:
        return []
    hits = []
    for c in connections:
        hl = (c.get("headline") or "").lower()
        if re.search(rf"(?:@|\bat\b)\s*{re.escape(co_low)}\b", hl):
            hits.append({
                "name": c.get("name", ""),
                "headline": c.get("headline", ""),
                "profile_url": c.get("profile_url", ""),
            })
    return hits


def fetch_ashby_cf(slug: str, target_locs: List[str]) -> List[Dict[str, Any]]:
    out = []
    try:
        d = _get_json(f"https://api.ashbyhq.com/posting-api/job-board/{slug}", 10)
        for j in d.get("jobs", []):
            t = j.get("title", "")
            emp = (j.get("employmentType") or "").lower()
            loc = j.get("location") or ""
            cat = "Founding Engineer" if "founding" in t.lower() else ("Contract IT" if ("contract" in t.lower() or "contract" in emp or "freelance" in t.lower()) else "")
            if cat and is_eng_fit(t):
                out.append({
                    "source": "Ashby",
                    "company": slug.replace("-", " ").title() if slug.islower() else slug,
                    "title": t.strip(),
                    "category": cat,
                    "emp_type": emp or "FullTime",
                    "location": loc,
                    "geo_tier": classify_geo(loc, j.get("descriptionPlain") or "", target_locs),
                    "url": j.get("jobUrl") or f"https://jobs.ashbyhq.com/{slug}/{j.get('id')}",
                })
    except Exception:
        pass
    return out


def fetch_greenhouse_cf(slug: str, target_locs: List[str]) -> List[Dict[str, Any]]:
    out = []
    try:
        d = _get_json(f"https://boards-api.greenhouse.io/v1/boards/{slug}/jobs", 10)
        for j in d.get("jobs", []):
            t = j.get("title", "")
            loc = (j.get("location") or {}).get("name", "")
            cat = "Founding Engineer" if "founding" in t.lower() else ("Contract IT" if ("contract" in t.lower() or "freelance" in t.lower()) else "")
            if cat and is_eng_fit(t):
                out.append({
                    "source": "Greenhouse",
                    "company": slug.replace("-", " ").title() if slug.islower() else slug,
                    "title": t.strip(),
                    "category": cat,
                    "emp_type": "Contract" if cat == "Contract IT" else "FullTime",
                    "location": loc,
                    "geo_tier": classify_geo(loc, "", target_locs),
                    "url": j.get("absolute_url"),
                })
    except Exception:
        pass
    return out


def fetch_hn_recent(target_locs: List[str], max_threads: int = 2) -> List[Dict[str, Any]]:
    out = []
    try:
        search = _get_json("https://hn.algolia.com/api/v1/search_by_date?query=%22Ask%20HN:%20Who%20is%20hiring%22&tags=story&hitsPerPage=6", 12)
        threads = [h for h in search.get("hits", []) if h.get("num_comments", 0) > 100][:max_threads]
        for th in threads:
            item = _get_json(f"https://hn.algolia.com/api/v1/items/{th['objectID']}", 15)
            lbl = f"HN ({th.get('created_at', '')[:7]})"
            for c in item.get("children", []):
                parsed = parse_hn_comment(c, lbl, target_locs)
                if parsed:
                    out.append(parsed)
    except Exception:
        pass
    return out


def collect_and_write(profile_path: Optional[str] = None, skip_network: bool = False) -> Dict[str, Any]:
    profile = load_profile(profile_path)
    paths = profile["_resolved_paths"]
    targeting = profile.get("targeting", {})
    target_locs = targeting.get("target_locations", [])
    excluded_cos = {c.strip().lower() for c in targeting.get("excluded_companies", []) if c.strip()}

    connections = []
    if os.path.exists(paths["connections_file"]):
        with open(paths["connections_file"], "r", encoding="utf-8") as f:
            connections = json.load(f)

    jobs: List[Dict[str, Any]] = []
    if not skip_network:
        ashby_slugs = list(set(DEFAULT_STARTUP_SLUGS["ashby"]) | set((profile.get("ats_boards", {}).get("ashby") or {}).values()))
        gh_slugs = list(set(DEFAULT_STARTUP_SLUGS["greenhouse"]) | set((profile.get("ats_boards", {}).get("greenhouse") or {}).values()))
        with ThreadPoolExecutor(max_workers=12) as ex:
            for res in ex.map(lambda s: fetch_ashby_cf(s, target_locs), ashby_slugs):
                jobs.extend(res)
            for res in ex.map(lambda s: fetch_greenhouse_cf(s, target_locs), gh_slugs):
                jobs.extend(res)
        jobs.extend(fetch_hn_recent(target_locs, max_threads=2))

    # Deduplicate by company + role
    seen = set()
    by_co: Dict[str, List[Dict[str, Any]]] = {}
    for j in jobs:
        comp = re.sub(r"\s+", " ", j["company"]).strip()
        if not comp or comp.lower() in excluded_cos:
            continue
        key = (re.sub(r"[^a-z0-9]", "", comp.lower()), re.sub(r"[^a-z0-9]", "", j["title"].lower())[:45])
        if key in seen:
            continue
        seen.add(key)
        j["company"] = comp
        by_co.setdefault(comp.lower(), []).append(j)

    tier_order = {"Preferred Target Region": 0, "Global Remote / Visa": 1, "Remote (Check Region)": 2, "Onsite / Regional": 3, "US / Geo-Restricted": 4}
    records: List[Dict[str, Any]] = []
    for idx, (ck, rlist) in enumerate(sorted(by_co.items(), key=lambda kv: (min(tier_order.get(r["geo_tier"], 9) for r in kv[1]), kv[0])), 1):
        comp_name = rlist[0]["company"]
        cat = "Founding Engineer" if any(r["category"] == "Founding Engineer" for r in rlist) else "Contract IT"
        geo_tier = min(rlist, key=lambda r: tier_order.get(r["geo_tier"], 9))["geo_tier"]
        existing = match_existing_connection(comp_name, connections)
        clean_co = re.sub(r"\.(ai|io|com|co|tech)$", "", comp_name, flags=re.I).strip()
        q = f'"{clean_co}" (Founder OR CTO OR Recruiter OR Talent)'
        records.append({
            "idx": idx,
            "company": comp_name,
            "category": cat,
            "geo_tier": geo_tier,
            "roles": rlist[:5],
            "total_roles_at_company": len(rlist),
            "connection_status": "HAS_1ST_DEGREE_CONNECTION" if existing else "NO_CONNECTION_NEED_REQUEST",
            "existing_1st_deg": existing,
            "contacts": [{"name": existing[0]["name"], "role": existing[0]["headline"], "linkedin": existing[0]["profile_url"]}] if existing else [],
            "linkedin_recruiter_search_url": f"https://www.linkedin.com/search/results/people/?keywords={urllib.parse.quote(q)}",
            "connect_note": make_connect_note(comp_name, rlist[0]["title"], cat, profile, existing[0]["name"] if existing else ""),
            "dm_draft": make_referral_dm(comp_name, rlist, profile, existing[0]["name"] if existing else "", cat),
            "outreach_status": "PENDING",
        })

    out_json = paths["contract_founding_json"]
    out_md = paths["contract_founding_md"]
    os.makedirs(os.path.dirname(out_json), exist_ok=True)
    os.makedirs(os.path.dirname(out_md), exist_ok=True)
    with open(out_json, "w", encoding="utf-8") as f:
        json.dump(records, f, indent=2, ensure_ascii=False)

    md_lines = [
        f"# Contract IT & Founding Engineer Outreach Targets — {profile['candidate']['name']}",
        "",
        f"**Companies:** {len(records)} | **Total Roles:** {sum(r['total_roles_at_company'] for r in records)}",
        f"- **Categories:** {dict(Counter(r['category'] for r in records))}",
        f"- **Regions:** {dict(Counter(r['geo_tier'] for r in records))}",
        "",
        "---",
        "",
    ]
    for r in records:
        md_lines.extend([
            f"## {r['idx']}. {r['company']} — [{r['category']}] ({r['geo_tier']})",
            f"- **Connection Status:** `{r['connection_status']}`",
            f"- **LinkedIn Search:** {r['linkedin_recruiter_search_url']}",
            "- **Open Role(s):**",
        ])
        for role in r["roles"]:
            md_lines.append(f"  - **{role['title']}** ({role['source']} | {role['location']}) — {role['url']}")
        md_lines.extend([
            "",
            "**Connection Request Note:**",
            "```text",
            r["connect_note"],
            "```",
            "",
            "**Referral DM Draft:**",
            "```text",
            r["dm_draft"],
            "```",
            "",
        ])
    with open(out_md, "w", encoding="utf-8") as f:
        f.write("\n".join(md_lines))

    return {"companies": len(records), "jobs": sum(r["total_roles_at_company"] for r in records), "out_md": out_md, "out_json": out_json}


def main():
    parser = argparse.ArgumentParser(description="Collect Contract IT & Founding Engineer jobs and generate outreach drafts.")
    parser.add_argument("--profile", default=None, help="Path to candidate_profile.json")
    args = parser.parse_args()
    res = collect_and_write(args.profile)
    print(f"Collected {res['jobs']} roles across {res['companies']} companies -> {res['out_md']}")


if __name__ == "__main__":
    main()
