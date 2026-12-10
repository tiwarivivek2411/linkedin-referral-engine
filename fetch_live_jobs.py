"""Fetch live matching job openings across ATS portals and LinkedIn Jobs.

Supported ATS / Career APIs:
  - Greenhouse (`boards-api.greenhouse.io`)
  - Lever (`api.lever.co`)
  - Ashby (`api.ashbyhq.com`)
  - SmartRecruiters (`api.smartrecruiters.com`)
  - Workday CXS (`*.myworkdayjobs.com/wday/cxs/...`)
  - Eightfold PCSX (`*.eightfold.ai/api/pcsx/search`)
  - Amazon.jobs, Google Careers, Microsoft Careers, Oracle HCM, Atlassian Careers
  - LinkedIn Guest Job Search (`jobs-guest/jobs/api/...`) with job-posting verification

All role filters, locations, experience caps, and excluded companies come from
`candidate_profile.json`.
"""

import argparse
import datetime
import json
import os
import re
import time
import urllib.parse
import urllib.request
from typing import Any, Dict, List, Optional, Tuple

from chrome_bridge import detect_linkedin_tab, run_js_on_tab, set_tab_url
from config_loader import load_profile
from generate_referrals import parse_current_company


DEFAULT_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
    )
}


def get_text(url: str, timeout: int = 12, retries: int = 3) -> str:
    for attempt in range(retries):
        try:
            req = urllib.request.Request(url, headers=DEFAULT_HEADERS)
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return resp.read().decode("utf-8", errors="ignore")
        except Exception as exc:
            if "429" in str(exc) and attempt < retries - 1:
                time.sleep(3.5 * (attempt + 1))
            else:
                raise
    return ""


def get_json(url: str, timeout: int = 12) -> Any:
    return json.loads(get_text(url, timeout=timeout))


def post_json(url: str, payload: Dict[str, Any], timeout: int = 12, retries: int = 3) -> Any:
    for attempt in range(retries):
        try:
            req = urllib.request.Request(
                url,
                data=json.dumps(payload).encode("utf-8"),
                headers={**DEFAULT_HEADERS, "Content-Type": "application/json", "Accept": "application/json"},
            )
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return json.loads(resp.read().decode("utf-8", errors="ignore"))
        except Exception as exc:
            if "429" in str(exc) and attempt < retries - 1:
                time.sleep(3.5 * (attempt + 1))
            else:
                raise
    return {}


def _compile_word_pattern(terms: List[str]) -> Optional[re.Pattern]:
    cleaned = [re.escape(t.strip()) for t in terms if t and t.strip()]
    if not cleaned:
        return None
    return re.compile(r"(?:^|[^a-z0-9])(" + "|".join(cleaned) + r")(?:[^a-z0-9]|$)", re.I)


def location_matches(loc: str, title: str, targeting: Dict[str, Any]) -> bool:
    target_locs = [t.strip() for t in targeting.get("target_locations", []) if t.strip()]
    excluded_locs = [t.strip() for t in targeting.get("excluded_locations", []) if t.strip()]
    combined = f"{loc or ''} {title or ''}".strip()
    if not combined:
        return not target_locs

    low = combined.lower()
    if excluded_locs:
        excl_re = _compile_word_pattern(excluded_locs)
        if excl_re and excl_re.search(low) and not (
            target_locs and _compile_word_pattern([t for t in target_locs if t.lower() != "remote"]) and
            _compile_word_pattern([t for t in target_locs if t.lower() != "remote"]).search(low)
        ):
            return False

    if not target_locs:
        return True

    tgt_re = _compile_word_pattern(target_locs)
    if tgt_re and tgt_re.search(low):
        # If matched only on "remote", avoid obviously excluded foreign locations
        if "remote" in low and excluded_locs:
            excl_re = _compile_word_pattern(excluded_locs)
            if excl_re and excl_re.search(low):
                return False
        return True
    return False


def score_job_fit(title: str, loc: str, targeting: Dict[str, Any], desc: str = "") -> int:
    t = (title or "").strip()
    if not t:
        return -100

    neg_re = _compile_word_pattern(targeting.get("excluded_title_keywords", []))
    if neg_re and neg_re.search(t):
        return -100

    pos_re = _compile_word_pattern(targeting.get("target_role_keywords", []))
    if pos_re and not pos_re.search(t):
        return -50

    if not location_matches(loc, t, targeting):
        return -50

    max_yoe = int(targeting.get("max_years_required") or 7)
    too_senior_nums = "|".join(str(n) for n in range(max_yoe + 1, 16))
    ok_nums = "|".join(str(n) for n in range(1, max_yoe + 1))
    if too_senior_nums and re.search(rf"\b({too_senior_nums})\+?\s*(years|yrs|yoe)\b", t, re.I):
        return -50
    if desc and too_senior_nums:
        has_too_senior = re.search(rf"\b({too_senior_nums})\+?\s*years\s+of\b", desc, re.I)
        has_ok = ok_nums and re.search(rf"\b({ok_nums})\+?\s*years", desc, re.I)
        if has_too_senior and not has_ok:
            return -30

    score = 25
    pref_re = _compile_word_pattern(targeting.get("preferred_title_keywords", []))
    if pref_re and pref_re.search(t):
        score += 35

    if re.search(r"\b(sde[- ]?(ii|2|iii|3)|software engineer[- ]?(ii|2|iii|3)|software development engineer[- ]?(ii|2|iii|3)?|mts|smts)\b", t, re.I):
        score += 25
    elif re.search(r"\b(senior software engineer|senior backend|senior software developer)\b", t, re.I):
        score += 20

    primary_locs = [l for l in targeting.get("target_locations", []) if l.lower() not in ("india", "united states", "usa")]
    if primary_locs:
        prim_re = _compile_word_pattern(primary_locs)
        if prim_re and prim_re.search(loc or ""):
            score += 15

    if re.search(r"\bfull[- ]?stack\b", t, re.I):
        score -= 5
    return score


def parse_greenhouse_jobs(company: str, slug: str, payload: Dict[str, Any], targeting: Dict[str, Any], today: str) -> List[Dict[str, Any]]:
    out = []
    for j in payload.get("jobs", []):
        title = (j.get("title") or "").strip()
        loc = ((j.get("location") or {}).get("name") or "").strip()
        s = score_job_fit(title, loc, targeting)
        if s > 0:
            out.append({
                "score": s,
                "role": title,
                "job_id": f"Greenhouse ID: {j.get('id')}",
                "job_url": j.get("absolute_url", ""),
                "location": loc,
                "source": f"Greenhouse ATS ({slug}, {today})",
            })
    return out


def parse_lever_jobs(company: str, slug: str, payload: List[Dict[str, Any]], targeting: Dict[str, Any], today: str) -> List[Dict[str, Any]]:
    out = []
    for j in payload:
        title = (j.get("text") or "").strip()
        loc = ((j.get("categories") or {}).get("location") or "").strip()
        s = score_job_fit(title, loc, targeting)
        if s > 0:
            out.append({
                "score": s,
                "role": title,
                "job_id": f"Lever ID: {str(j.get('id', ''))[:8]}",
                "job_url": j.get("hostedUrl", ""),
                "location": loc,
                "source": f"Lever ATS ({slug}, {today})",
            })
    return out


def parse_ashby_jobs(company: str, slug: str, payload: Dict[str, Any], targeting: Dict[str, Any], today: str) -> List[Dict[str, Any]]:
    out = []
    for j in payload.get("jobs", []):
        title = (j.get("title") or "").strip()
        loc = (j.get("location") or "").strip()
        if j.get("isRemote"):
            loc = f"{loc} / Remote".strip(" /")
        s = score_job_fit(title, loc, targeting)
        if s > 0:
            out.append({
                "score": s,
                "role": title,
                "job_id": f"Ashby ID: {str(j.get('id', ''))[:8]}",
                "job_url": j.get("jobUrl", ""),
                "location": loc,
                "source": f"Ashby ATS ({slug}, {today})",
            })
    return out


def parse_smartrecruiters_jobs(company: str, slug: str, payload: Dict[str, Any], targeting: Dict[str, Any], today: str) -> List[Dict[str, Any]]:
    out = []
    for j in payload.get("content", []):
        title = (j.get("name") or "").strip()
        loc_obj = j.get("location") or {}
        loc_parts = [loc_obj.get("city", ""), loc_obj.get("region", ""), loc_obj.get("country", "")]
        loc = ", ".join(p for p in loc_parts if p).strip()
        if loc_obj.get("remote"):
            loc = f"{loc} / Remote".strip(" /")
        s = score_job_fit(title, loc, targeting)
        if s > 0:
            jid = j.get("id") or j.get("uuid") or ""
            job_url = f"https://jobs.smartrecruiters.com/{slug}/{jid}" if jid else ""
            out.append({
                "score": s,
                "role": title,
                "job_id": f"SmartRecruiters ID: {jid}",
                "job_url": job_url,
                "location": loc,
                "source": f"SmartRecruiters ATS ({slug}, {today})",
            })
    return out


def parse_workday_jobs(company: str, base_url: str, payload: Dict[str, Any], targeting: Dict[str, Any], today: str) -> List[Dict[str, Any]]:
    out = []
    for j in payload.get("jobPostings", []):
        title = (j.get("title") or "").strip()
        bullets = j.get("bulletFields") or []
        loc = j.get("locationsText") or (bullets[0] if bullets else "")
        req_id = next((b for b in bullets if re.match(r"^(JR|REF|R|JREQ)\d+", str(b), re.I)), bullets[-1] if bullets else "Req")
        s = score_job_fit(title, loc, targeting)
        if s > 0:
            ext = j.get("externalPath", "")
            job_url = base_url.rstrip("/") + "/" + ext.lstrip("/") if ext else base_url.rstrip("/")
            out.append({
                "score": s,
                "role": title,
                "job_id": f"Req ID: {req_id}",
                "job_url": job_url,
                "location": loc,
                "source": f"{company} Workday ({today})",
            })
    return out


def fetch_ats_boards(profile: Dict[str, Any], today: str) -> Dict[str, List[Dict[str, Any]]]:
    results: Dict[str, List[Dict[str, Any]]] = {}
    targeting = profile["targeting"]
    excluded = {c.strip().lower() for c in targeting.get("excluded_companies", [])}
    boards = profile.get("ats_boards", {})

    def add_all(comp: str, jobs: List[Dict[str, Any]]):
        if comp.strip().lower() in excluded or not jobs:
            return
        results.setdefault(comp, []).extend(jobs)

    # 1. Greenhouse
    for comp, slug in (boards.get("greenhouse") or {}).items():
        if comp.lower() in excluded:
            continue
        try:
            d = get_json(f"https://boards-api.greenhouse.io/v1/boards/{slug}/jobs")
            add_all(comp, parse_greenhouse_jobs(comp, slug, d, targeting, today))
        except Exception as exc:
            print(f"[GH ERR] {comp}: {exc}")

    # 2. Lever
    for comp, slug in (boards.get("lever") or {}).items():
        if comp.lower() in excluded:
            continue
        try:
            d = get_json(f"https://api.lever.co/v0/postings/{slug}?mode=json")
            add_all(comp, parse_lever_jobs(comp, slug, d, targeting, today))
        except Exception as exc:
            print(f"[LV ERR] {comp}: {exc}")

    # 3. Ashby
    for comp, slug in (boards.get("ashby") or {}).items():
        if comp.lower() in excluded:
            continue
        try:
            d = get_json(f"https://api.ashbyhq.com/posting-api/job-board/{slug}")
            add_all(comp, parse_ashby_jobs(comp, slug, d, targeting, today))
        except Exception as exc:
            print(f"[AS ERR] {comp}: {exc}")

    # 4. SmartRecruiters
    for comp, slug in (boards.get("smartrecruiters") or {}).items():
        if comp.lower() in excluded:
            continue
        try:
            d = get_json(f"https://api.smartrecruiters.com/v1/companies/{slug}/postings?limit=100")
            add_all(comp, parse_smartrecruiters_jobs(comp, slug, d, targeting, today))
        except Exception as exc:
            print(f"[SR ERR] {comp}: {exc}")

    # 5. Workday
    for wd in boards.get("workday") or []:
        comp = wd.get("company", "")
        if not comp or comp.lower() in excluded:
            continue
        for q in wd.get("queries") or ["Software Engineer"]:
            try:
                time.sleep(1.5)
                d = post_json(wd["api_url"], {"appliedFacets": {}, "limit": 20, "offset": 0, "searchText": q})
                add_all(comp, parse_workday_jobs(comp, wd["base_url"], d, targeting, today))
            except Exception as exc:
                print(f"[WD ERR] {comp}: {exc}")

    # 6. Eightfold PCSX
    for ef in boards.get("eightfold") or []:
        comp = ef.get("company", "")
        if not comp or comp.lower() in excluded:
            continue
        try:
            loc_param = urllib.parse.quote(targeting.get("linkedin_job_search_location") or "")
            q_param = urllib.parse.quote(ef.get("query") or "Software Engineer")
            url = f"{ef['base_url'].rstrip('/')}/api/pcsx/search?domain={ef['domain']}&query={q_param}&location={loc_param}&start=0"
            d = get_json(url)
            jobs = []
            for p in d.get("data", {}).get("positions", []):
                title = (p.get("name") or "").strip()
                locs = ", ".join(p.get("locations") or [])
                s = score_job_fit(title, locs, targeting)
                if s > 0:
                    jobs.append({
                        "score": s,
                        "role": title,
                        "job_id": f"Req ID: {p.get('displayJobId') or p.get('id')}",
                        "job_url": ef["base_url"].rstrip("/") + p.get("positionUrl", ""),
                        "location": locs,
                        "source": f"{comp} Careers ({today})",
                    })
            add_all(comp, jobs)
        except Exception as exc:
            print(f"[EF ERR] {comp}: {exc}")

    # 7. Custom career portals (Amazon, Microsoft, Oracle, Google, Atlassian)
    custom = boards.get("custom") or {}
    if custom.get("amazon_jobs", {}).get("enabled") and "amazon" not in excluded:
        cfg = custom["amazon_jobs"]
        for q in cfg.get("queries") or ["Software Development Engineer II"]:
            try:
                url = (
                    f"https://www.amazon.jobs/en/search.json?base_query={urllib.parse.quote(q)}"
                    f"&loc_query={urllib.parse.quote(cfg.get('loc_query', ''))}"
                    f"&country={urllib.parse.quote(cfg.get('country', ''))}&result_limit=25"
                )
                d = get_json(url)
                jobs = []
                for j in d.get("jobs", []):
                    title, loc = j.get("title", ""), j.get("location", "")
                    s = score_job_fit(title, loc, targeting, j.get("basic_qualifications", ""))
                    if s > 0:
                        jobs.append({
                            "score": s, "role": title,
                            "job_id": f"Amazon Job ID: {j.get('id_icims')}",
                            "job_url": "https://www.amazon.jobs" + j.get("job_path", ""),
                            "location": loc, "source": f"Amazon.jobs ({today})",
                        })
                add_all("Amazon", jobs)
            except Exception as exc:
                print(f"[Amazon ERR] {exc}")

    if custom.get("microsoft_careers", {}).get("enabled") and "microsoft" not in excluded:
        cfg = custom["microsoft_careers"]
        for q in cfg.get("queries") or ["Software Engineer II"]:
            try:
                url = (
                    f"https://apply.careers.microsoft.com/api/pcsx/search?domain=microsoft.com"
                    f"&query={urllib.parse.quote(q)}&location={urllib.parse.quote(cfg.get('location', ''))}&start=0&sort_by=relevance"
                )
                d = get_json(url)
                jobs = []
                for p in d.get("data", {}).get("positions", []):
                    title = p.get("name", "")
                    locs = ", ".join(p.get("locations") or [cfg.get("location", "")])
                    s = score_job_fit(title, locs, targeting)
                    if s > 0:
                        jobs.append({
                            "score": s, "role": title,
                            "job_id": f"Microsoft Job ID: {p.get('id')}",
                            "job_url": "https://apply.careers.microsoft.com" + p.get("positionUrl", ""),
                            "location": locs, "source": f"Microsoft Careers ({today})",
                        })
                add_all("Microsoft", jobs)
            except Exception as exc:
                print(f"[Microsoft ERR] {exc}")

    if custom.get("oracle_careers", {}).get("enabled") and "oracle" not in excluded:
        cfg = custom["oracle_careers"]
        loc_id = cfg.get("location_id", "")
        for kw in cfg.get("queries") or ["Software Developer"]:
            try:
                loc_clause = f",locationId={loc_id}" if loc_id else ""
                url = (
                    "https://eeho.fa.us2.oraclecloud.com/hcmRestApi/resources/latest/recruitingCEJobRequisitions"
                    f"?onlyData=true&expand=requisitionList.secondaryLocations&finder=findReqs;siteNumber=CX_1,limit=25,keyword={urllib.parse.quote(kw)}{loc_clause}"
                )
                d = get_json(url)
                jobs = []
                for item in d.get("items", []):
                    for r in item.get("requisitionList", []):
                        title, loc = r.get("Title", ""), r.get("PrimaryLocation", "")
                        s = score_job_fit(title, loc, targeting)
                        if s > 0:
                            jobs.append({
                                "score": s, "role": title,
                                "job_id": f"Oracle Req ID: {r.get('Id')}",
                                "job_url": f"https://eeho.fa.us2.oraclecloud.com/hcmUI/CandidateExperience/en/sites/CX_1/job/{r.get('Id')}",
                                "location": loc, "source": f"Oracle Careers ({today})",
                            })
                add_all("Oracle", jobs)
            except Exception as exc:
                print(f"[Oracle ERR] {exc}")

    if custom.get("google_careers", {}).get("enabled") and "google" not in excluded:
        cfg = custom["google_careers"]
        loc_label = cfg.get("location", "")
        for q in cfg.get("queries") or ["Software Engineer Backend"]:
            try:
                url = f"https://www.google.com/about/careers/applications/jobs/results/?location={urllib.parse.quote(loc_label)}&q={urllib.parse.quote(q)}"
                html = get_text(url)
                jobs = []
                for _, jid, slug in re.findall(r'"(jobs/results/(\d+)-([^"?]+)\?[^"]*)"', html):
                    title_guess = slug.replace("-", " ").title()
                    title_guess = re.sub(r"\bIii\b", "III", re.sub(r"\bIi\b", "II", title_guess))
                    title_guess = re.sub(r"\bSecurityprivacy\b", "Security & Privacy", title_guess)
                    title_guess = re.sub(r"\bGtech\b", "gTech", title_guess)
                    title_guess = re.sub(r"\b(Ai|Ml|Api|Sde)\b", lambda m: m.group(1).upper(), title_guess)
                    s = score_job_fit(title_guess, loc_label, targeting)
                    if s > 0:
                        jobs.append({
                            "score": s, "role": title_guess,
                            "job_id": f"Google Job ID: {jid}",
                            "job_url": f"https://www.google.com/about/careers/applications/jobs/results/{jid}-{slug}",
                            "location": loc_label or "Multiple Locations",
                            "source": f"Google Careers ({today})",
                        })
                add_all("Google", jobs)
            except Exception as exc:
                print(f"[Google ERR] {exc}")

    if custom.get("atlassian_careers", {}).get("enabled") and "atlassian" not in excluded:
        try:
            d = get_json("https://www.atlassian.com/endpoint/careers/listings")
            jobs = []
            for j in d:
                title, locs = j.get("title", ""), ", ".join(j.get("locations") or [])
                s = score_job_fit(title, locs, targeting)
                if s > 0:
                    jobs.append({
                        "score": s, "role": title,
                        "job_id": f"Atlassian Job ID: {j.get('id')}",
                        "job_url": j.get("applyUrl") or f"https://www.atlassian.com/company/careers/details/{j.get('id')}",
                        "location": locs, "source": f"Atlassian Careers ({today})",
                    })
            add_all("Atlassian", jobs)
        except Exception as exc:
            print(f"[Atlassian ERR] {exc}")

    return results


def verify_linkedin_job(jid: str) -> Optional[Dict[str, Any]]:
    url = f"https://www.linkedin.com/jobs-guest/jobs/api/jobPosting/{jid}"
    try:
        html = get_text(url, timeout=8, retries=2)
        if "No longer accepting applications" in html:
            return None
        desc_m = re.search(r'<div[^>]*class="[^"]*show-more-less-html__markup[^"]*"[^>]*>(.*?)</div>', html, re.S)
        desc = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", desc_m.group(1))).strip() if desc_m else ""
        ext_m = re.search(r'data-apply-url="([^"]+)"|href="([^"]*?/safety/go/\?url=[^"]+)"', html)
        ext_url = ""
        if ext_m:
            raw_u = ext_m.group(1) or ext_m.group(2) or ""
            if "/safety/go/?url=" in raw_u:
                qs = urllib.parse.parse_qs(urllib.parse.urlparse(raw_u).query)
                ext_url = qs.get("url", [""])[0]
            else:
                ext_url = raw_u
        return {"desc": desc, "ext_url": ext_url, "verified": True}
    except Exception:
        return {"desc": "", "ext_url": "", "verified": False}


def search_linkedin_guest(company: str, targeting: Dict[str, Any], today: str) -> List[Dict[str, Any]]:
    loc = targeting.get("linkedin_job_search_location") or ""
    queries = targeting.get("linkedin_job_search_queries") or ["Software Engineer"]
    cands: List[Tuple[int, str, str, str]] = []
    seen_jids = set()

    for base_q in queries[:2]:
        full_q = f"{company} {base_q}".strip()
        url = (
            "https://www.linkedin.com/jobs-guest/jobs/api/seeMoreJobPostings/search"
            f"?keywords={urllib.parse.quote(full_q)}&location={urllib.parse.quote(loc)}&f_TPR=r2592000&start=0"
        )
        try:
            time.sleep(2.0)
            html = get_text(url, timeout=10, retries=3)
        except Exception as exc:
            print(f"[LI ERR] {company}: {exc}")
            continue

        cards = re.findall(
            r'data-entity-urn="urn:li:jobPosting:(\d+)".*?<h3[^>]*>(.*?)</h3>.*?<h4[^>]*>(.*?)</h4>.*?<span class="job-search-card__location">(.*?)</span>',
            html,
            re.S,
        )
        for jid, raw_t, raw_c, raw_l in cards:
            if jid in seen_jids:
                continue
            clean = lambda s: re.sub(r"\s+", " ", re.sub(r"<[^>]+>", "", s)).strip()
            title, comp_found, job_loc = clean(raw_t), clean(raw_c), clean(raw_l)
            if company.lower() not in comp_found.lower():
                continue
            s = score_job_fit(title, job_loc, targeting)
            if s > 0:
                seen_jids.add(jid)
                cands.append((s, jid, title, job_loc))

    cands.sort(key=lambda x: x[0], reverse=True)
    out = []
    for s, jid, title, job_loc in cands[:3]:
        time.sleep(1.2)
        info = verify_linkedin_job(jid)
        if info is None:
            continue
        s2 = score_job_fit(title, job_loc, targeting, info["desc"])
        if s2 <= 0:
            continue
        ext = info["ext_url"]
        out.append({
            "score": s2,
            "role": title,
            "job_id": f"LinkedIn Job ID: {jid}",
            "job_url": f"https://www.linkedin.com/jobs/view/{jid}/",
            "apply_url": ext if (ext and "linkedin.com" not in ext) else "",
            "location": job_loc,
            "source": f"LinkedIn Live Jobs ({'Verified ' if info['verified'] else ''}{today})",
        })
    return out


def search_linkedin_browser(
    company: str,
    targeting: Dict[str, Any],
    today: str,
    filter_url: str = "linkedin.com",
) -> List[Dict[str, Any]]:
    """Read-only Chrome browser fallback for LinkedIn Jobs search (macOS)."""
    loc = targeting.get("linkedin_job_search_location") or ""
    queries = targeting.get("linkedin_job_search_queries") or ["Software Engineer"]
    seen_jids = set()
    cands: List[Tuple[int, str, str, str]] = []

    for base_q in queries[:2]:
        full_q = f"{company} {base_q}".strip()
        url = (
            "https://www.linkedin.com/jobs/search/"
            f"?keywords={urllib.parse.quote(full_q)}&location={urllib.parse.quote(loc)}&f_TPR=r2592000"
        )
        if set_tab_url(url, filter_url=filter_url) != "OK":
            break
        time.sleep(2.5)
        js = r"""
        const cards = Array.from(document.querySelectorAll('li[data-occludable-job-id], div.job-card-container, a[href*="/jobs/view/"]'));
        const seen = new Set();
        const out = [];
        for (const el of cards) {
            const link = el.tagName === 'A' ? el : el.querySelector('a[href*="/jobs/view/"]');
            if (!link) continue;
            const m = (link.href || '').match(/\/jobs\/view\/(\d+)/);
            if (!m || seen.has(m[1])) continue;
            seen.add(m[1]);
            const card = el.closest('li, div.job-card-container') || el;
            const lines = (card.innerText || '').split('\n').map(s => s.trim()).filter(Boolean);
            const title = (link.innerText || lines[0] || '').trim();
            const company = lines[1] || '';
            const location = lines[2] || '';
            if (title) out.push({ jid: m[1], title, company, location });
        }
        return out;
        """
        rows = run_js_on_tab(js, filter_url=filter_url)
        if not isinstance(rows, list):
            continue
        for row in rows:
            jid = str(row.get("jid") or "")
            title = (row.get("title") or "").strip()
            comp_found = (row.get("company") or "").strip()
            job_loc = (row.get("location") or "").strip()
            if not jid or jid in seen_jids:
                continue
            if comp_found and company.lower() not in comp_found.lower():
                continue
            s = score_job_fit(title, job_loc, targeting)
            if s > 0:
                seen_jids.add(jid)
                cands.append((s, jid, title, job_loc))

    cands.sort(key=lambda x: x[0], reverse=True)
    return [
        {
            "score": s,
            "role": title,
            "job_id": f"LinkedIn Job ID: {jid}",
            "job_url": f"https://www.linkedin.com/jobs/view/{jid}/",
            "apply_url": "",
            "location": job_loc,
            "source": f"LinkedIn Browser Jobs ({today})",
        }
        for s, jid, title, job_loc in cands[:3]
    ]


def dedupe_and_cap(jobs_dict: Dict[str, List[Dict[str, Any]]], max_per_company: int) -> Dict[str, List[Dict[str, Any]]]:
    final: Dict[str, List[Dict[str, Any]]] = {}
    for comp, jobs in jobs_dict.items():
        seen = set()
        clean = []
        for j in sorted(jobs, key=lambda x: x.get("score", 0), reverse=True):
            key = (j.get("job_url", ""), j.get("role", "").lower())
            if key not in seen:
                seen.add(key)
                clean.append(j)
        if clean:
            final[comp] = clean[:max_per_company]
    return final


def discover_network_companies(profile: Dict[str, Any]) -> List[str]:
    conn_file = profile["_resolved_paths"]["connections_file"]
    if not os.path.exists(conn_file):
        return []
    with open(conn_file, "r", encoding="utf-8") as f:
        connections = json.load(f)

    aliases = profile["networking"]["company_aliases"]
    skip_tokens = set(profile["networking"].get("step2_skip_tokens", []))
    excluded = {c.strip().lower() for c in profile["targeting"].get("excluded_companies", [])}
    counts: Dict[str, int] = {}
    for c in connections:
        comp = parse_current_company(c.get("headline", ""), aliases, skip_tokens) or (c.get("company") or "").strip()
        if comp and comp.lower() not in excluded:
            counts[comp] = counts.get(comp, 0) + 1
    return [comp for comp, _ in sorted(counts.items(), key=lambda x: -x[1])]


def main():
    parser = argparse.ArgumentParser(description="Fetch live multi-job openings across ATS portals and LinkedIn Jobs.")
    parser.add_argument("--profile", default=None, help="Path to candidate_profile.json")
    parser.add_argument("--skip-linkedin", action="store_true", help="Only query direct ATS/career portals (skip LinkedIn search)")
    parser.add_argument("--use-browser", action="store_true", help="Use open Chrome LinkedIn tab (macOS) instead of guest API for Phase 2")
    parser.add_argument("--max-li-companies", type=int, default=35, help="Max network companies to query via LinkedIn search")
    args = parser.parse_args()

    profile = load_profile(args.profile)
    today = datetime.date.today().isoformat()
    out_file = profile["_resolved_paths"]["live_jobs_file"]
    max_per_company = int(profile["targeting"].get("max_jobs_per_company") or 4)
    filter_url = profile.get("browser", {}).get("chrome_url_filter", "linkedin.com")

    print("Phase 1: Querying direct ATS & company career APIs...")
    jobs_dict = fetch_ats_boards(profile, today)
    jobs_dict = dedupe_and_cap(jobs_dict, max_per_company)
    print(f"Phase 1 complete: {len(jobs_dict)} companies with matching openings.")

    if not args.skip_linkedin:
        use_browser = args.use_browser
        if use_browser and not detect_linkedin_tab(filter_url=filter_url):
            print("[WARN] --use-browser requested, but no Chrome LinkedIn tab was detected. Falling back to LinkedIn Guest API.")
            use_browser = False

        network_companies = discover_network_companies(profile)
        if not network_companies:
            network_companies = sorted(set(profile["networking"]["company_aliases"].values()))
        mode_label = "Chrome Browser" if use_browser else "LinkedIn Guest API"
        print(f"Phase 2: Querying {mode_label} for up to {args.max_li_companies} network companies...")
        checked = 0
        for comp in network_companies:
            if len(jobs_dict.get(comp, [])) >= 2:
                continue
            if checked >= args.max_li_companies:
                break
            checked += 1
            if use_browser:
                hits = search_linkedin_browser(comp, profile["targeting"], today, filter_url=filter_url)
            else:
                hits = search_linkedin_guest(comp, profile["targeting"], today)
            if hits:
                jobs_dict.setdefault(comp, []).extend(hits)
                jobs_dict = dedupe_and_cap(jobs_dict, max_per_company)
                print(f"  [LI] {comp:20s}: +{len(hits)} jobs")

    os.makedirs(os.path.dirname(out_file), exist_ok=True)
    with open(out_file, "w", encoding="utf-8") as f:
        json.dump(jobs_dict, f, indent=2, ensure_ascii=False)
    total_jobs = sum(len(v) for v in jobs_dict.values())
    print(f"Saved {total_jobs} verified openings across {len(jobs_dict)} companies to {out_file}.")


if __name__ == "__main__":
    main()
