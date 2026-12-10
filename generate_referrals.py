"""Generate personalized multi-job LinkedIn referral drafts in Markdown and TXT.

All candidate details, alumni networks, excluded companies, and message templates
are driven by `candidate_profile.json`.

Strict Guardrail: Generates drafts for manual review ONLY. Never sends messages.
"""

import argparse
import csv
import datetime
import json
import os
import re
from collections import defaultdict
from typing import Any, Dict, List, Optional, Tuple

from company_registry import DEFAULT_ALIASES_EXACT, DEFAULT_STEP2_SKIP
from config_loader import load_profile


def strip_ex_clauses(headline: str) -> str:
    if not headline:
        return ""
    parts = re.split(r"[|•·—\n]|/{2,}", headline)
    kept = []
    for p in parts:
        ps = p.strip()
        if not ps:
            continue
        if re.match(r"^(?:x|ex|exp|former|formerly|prev|previous|previously|past)\b", ps, re.I) or re.match(r"^x[-:@\s]", ps, re.I):
            continue
        ps = re.sub(r"[\(\[]?\b(?:ex|exp|former|formerly|prev|previous|previously|past)\b.*$", "", ps, flags=re.I).strip()
        if ps:
            kept.append(ps)
    return " | ".join(kept)


def normalize_comp(raw: str, aliases: Dict[str, str]) -> str:
    if not raw:
        return ""
    s = raw.strip()
    s = re.sub(r"^(the|a)\s+", "", s, flags=re.I).strip()
    s = re.sub(r"[\.,;:|•·—\-]+$", "", s).strip()
    s_noparen = re.sub(r"\([^)]*\)", "", s).strip()
    for cand in (s, s_noparen):
        cl = cand.lower().strip()
        if cl in aliases:
            return aliases[cl]
    for cand in (s, s_noparen):
        cl = cand.lower().strip()
        for k, v in sorted(aliases.items(), key=lambda x: -len(x[0])):
            if cl == k or cl.startswith(k + " ") or cl.startswith(k + "."):
                return v
    return s_noparen or s


def parse_current_company(
    headline: str,
    aliases: Optional[Dict[str, str]] = None,
    step2_skip: Optional[set] = None,
) -> str:
    aliases_map = aliases if aliases is not None else DEFAULT_ALIASES_EXACT
    skip_tokens = step2_skip if step2_skip is not None else DEFAULT_STEP2_SKIP

    sh = strip_ex_clauses(headline)
    if not sh:
        return ""

    # 1. Explicit @ / at / with
    for m in re.finditer(
        r"(?:@|\bat\b|\bwith\b)\s*([A-Za-z0-9&.\- ]+?)(?:\.\s|\s*\||\s*\(|\s*,|\s*-|\s*!|\s*[^\x00-\x7F]|\s*\n|$)",
        sh,
        re.I,
    ):
        cand = m.group(1).strip()
        if cand.lower() in ("leetcode", "codechef", "codeforces", "github", "topmate.io"):
            continue
        if cand.lower() == "linkedin":
            prefix = sh[max(0, m.start() - 25):m.start()]
            if re.search(r"(\d+k?\+?|followers?|family)\s*$", prefix, re.I):
                continue
        cand_no_in = re.sub(r"\s+india$", "", cand, flags=re.I).strip()
        norm = normalize_comp(cand_no_in, aliases_map) if cand_no_in.lower() in aliases_map else normalize_comp(cand, aliases_map)
        if norm and len(norm) >= 2:
            if any(w in norm.lower() for w in ["university", "college", "school", "institute", "bits", "pilani", "iit", "nit", "iiit", "stanford", "mit", "berkeley"]):
                continue
            return norm

    # 2. Segment-level match on non-ex segments
    segments = [s.strip() for s in re.split(r"[|•·—\n]|/{2,}", sh) if s.strip()]
    for seg in segments:
        seg_clean = re.sub(r"[^\x00-\x7F]+", "", seg).strip()
        seg_clean = re.sub(r"[!]+$", "", seg_clean).strip()
        if not seg_clean:
            continue
        seg_low = seg_clean.lower()
        if re.search(r"\b(certified|co-?pilot|copilot|oracle sql|recommended|specialists|aspiring|open to|looking for)\b", seg_low):
            continue
        seg_no_in = re.sub(r"\s+india$", "", seg_clean, flags=re.I).strip()
        for cand in (seg_clean, seg_no_in):
            cl = cand.lower()
            if cl in aliases_map and cl not in skip_tokens:
                return aliases_map[cl]
        for alias, canonical in sorted(aliases_map.items(), key=lambda x: -len(x[0])):
            if alias in skip_tokens or len(alias) <= 2:
                continue
            if re.match(
                r"^(?:[a-z0-9./+\- ]{2,40}?(?:,\s*|\s+-\s+|\s+)|building\s+)" + re.escape(alias) + r"(?:\s+india|\.\w+)?(?:'s.*)?$",
                seg_low,
            ):
                return canonical
    return ""


def _match_rule(headline: str, rules: List[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    low = headline.lower()
    for rule in rules:
        patterns = rule.get("patterns") or []
        for pat in patterns:
            if re.search(r"\b" + re.escape(pat.lower()) + r"\b", low):
                return rule
    return None


def classify_connection(conn: Dict[str, Any], profile: Dict[str, Any]) -> Dict[str, Any]:
    headline = conn.get("headline", "") or ""
    sh = strip_ex_clauses(headline)
    segments = [s.strip() for s in re.split(r"[|•·—\n]|/{2,}", sh) if s.strip()]
    primary_seg = segments[0] if segments else sh
    net_cfg = profile.get("networking", {})

    school_match = _match_rule(headline, net_cfg.get("alumni_schools", []))
    comp_match = _match_rule(headline, net_cfg.get("alumni_companies", []))

    recruiter_re = r"recruiter|talent|hiring|hr\b|people operations|sourcing"
    lead_re = r"director|vp\b|vice president|head of|manager|principal|founder|cto|leader"
    eng_re = r"\b(sde|swe|software|backend|developer|engineer|mts|smts|architect|ai|ml)\b"
    intern_re = r"\b(intern|incoming|student|undergrad|pre-final|final year|class of)\b"

    is_recruiter = bool(re.search(recruiter_re, sh, re.I))
    is_lead = bool(re.search(lead_re, sh, re.I)) and not is_recruiter
    is_eng = bool(re.search(eng_re, sh, re.I)) and not is_recruiter

    has_fulltime_primary = bool(
        re.search(f"(?:{eng_re}|{lead_re}|{recruiter_re})", primary_seg, re.I)
        and not re.search(intern_re, primary_seg, re.I)
    )
    if re.search(intern_re, primary_seg, re.I) or re.search(r"\b(incoming|pre-final|final year)\b", sh, re.I):
        is_intern = True
    elif has_fulltime_primary:
        is_intern = False
    else:
        is_intern = bool(re.search(intern_re, sh, re.I))

    prio = 0
    if not is_intern:
        prio += 100
    if school_match:
        prio += int(school_match.get("priority_boost", 40))
    if comp_match:
        prio += int(comp_match.get("priority_boost", 30))
    if is_eng or is_lead:
        prio += 25
    elif is_recruiter:
        prio += 15

    return {
        "school_match": school_match,
        "comp_match": comp_match,
        "is_intern": is_intern,
        "is_recruiter": is_recruiter,
        "is_lead": is_lead,
        "is_eng": is_eng,
        "prio": prio,
    }


def analyze_synergy(conn: Dict[str, Any], meta: Dict[str, Any]) -> str:
    headline = conn.get("headline", "") or ""
    synergies = []
    if meta.get("school_match"):
        synergies.append(meta["school_match"].get("synergy_label") or f"{meta['school_match'].get('label')} Alumni Network")
    if meta.get("comp_match"):
        synergies.append(meta["comp_match"].get("synergy_label") or f"Ex-{meta['comp_match'].get('label')} Network")

    if meta["is_intern"]:
        synergies.append("Intern / Incoming / Student Connection")
    elif meta["is_lead"]:
        synergies.append("Engineering Leadership Connection")
    elif meta["is_recruiter"]:
        synergies.append("Technical Recruiting & Talent Acquisition")
    elif re.search(r"staff|sde-?3|sde-?iii|senior|sr\.|smts|mts-?3", headline, re.I):
        synergies.append("Senior Engineering Peer")
    elif meta["is_eng"]:
        synergies.append("Engineering Peer")
    else:
        synergies.append("Industry Network Connection")
    return "; ".join(synergies)


def generate_draft(
    conn: Dict[str, Any],
    company: str,
    jobs_list: List[Dict[str, Any]],
    meta: Dict[str, Any],
    profile: Dict[str, Any],
) -> str:
    cand = profile["candidate"]
    targeting = profile["targeting"]
    outreach = profile.get("outreach", {})

    raw_name = (conn.get("name") or "").strip()
    first_name = re.sub(r"[^\w\s]", "", raw_name.split()[0]).strip() if raw_name else "there"
    if not first_name:
        first_name = "there"

    school_match = meta.get("school_match")
    comp_match = meta.get("comp_match")

    if meta["is_intern"]:
        if school_match:
            school_label = school_match.get("label", "alumni")
            greeting = f"Hey {first_name}, hope you're doing great!\n\nReaching out from the {school_label} network—congrats on your stint at {company}!"
        else:
            greeting = f"Hi {first_name}, hope you're doing well!\n\nCongrats on your role at {company}!"
    elif school_match:
        tpl = school_match.get("greeting") or f"Reaching out from the {school_match.get('label', 'alumni')} network—awesome to see your work at {{company}}!"
        greeting = f"Hey {first_name}, hope you're having a great week!\n\n{tpl.format(company=company)}"
    elif comp_match:
        tpl = comp_match.get("greeting") or f"Connecting as a fellow {comp_match.get('label', '')} alumnus—great seeing what you're building at {{company}}."
        greeting = f"Hi {first_name}, hope everything is going well with you!\n\n{tpl.format(company=company)}"
    elif meta["is_lead"]:
        greeting = f"Hi {first_name}, hope you're doing well.\n\nI've been following the engineering scale and platform work your team is driving at {company}."
    elif meta["is_recruiter"]:
        greeting = f"Hi {first_name}, hope you're having a productive week!\n\nI noticed you lead engineering hiring at {company}."
    else:
        greeting = f"Hi {first_name}, hope you're doing well!\n\nReaching out as a fellow software engineer—I've been following the engineering work at {company} with great interest."

    max_draft_jobs = int(targeting.get("max_jobs_in_draft") or 3)
    top_jobs = jobs_list[:max_draft_jobs]
    focus = outreach.get("role_focus_phrase") or "software engineering"

    if len(top_jobs) == 1:
        j = top_jobs[0]
        roles_block = (
            f"I'm currently exploring {focus} roles and noticed an open position at {company} that aligns closely with my profile:\n"
            f"- {j['role']} ({j['job_id']} | {j['location']}) — {j['job_url']}"
        )
    else:
        lines = "\n".join(
            f"- {j['role']} ({j['job_id']} | {j['location']}) — {j['job_url']}"
            for j in top_jobs
        )
        roles_block = (
            f"I'm currently exploring {focus} roles and noticed these open positions at {company} that align closely with my profile:\n"
            f"{lines}"
        )

    if meta["is_intern"]:
        ask_line = (
            "Would you be open to connecting me with the hiring team or pointing me to the right recruiter for this role?"
            if len(top_jobs) == 1
            else "Would you be open to connecting me with the hiring team or pointing me to the right recruiter for these roles?"
        )
    else:
        ask_line = (
            "Would you be open to referring me for this role (or connecting me with the hiring team)? I'd be happy to share my resume and any details you need."
            if len(top_jobs) == 1
            else "Would you be open to referring me for one of these roles (or connecting me with the hiring team)? I'd be happy to share my resume and any details you need."
        )

    template = outreach.get("message_template") or ""
    rendered = template.format(
        greeting=greeting,
        roles_block=roles_block,
        resume_summary=cand.get("resume_summary", ""),
        ask_line=ask_line,
        name=cand.get("name", ""),
        headline=cand.get("headline", ""),
        degree=cand.get("degree", ""),
        linkedin_url=cand.get("linkedin_url", ""),
        github_url=cand.get("github_url", ""),
        email=cand.get("email", ""),
        phone=cand.get("phone", ""),
        company=company,
    )
    # Clean blank contact lines if optional fields (like github/phone/email) are empty
    cleaned_lines = []
    for line in rendered.splitlines():
        stripped = line.strip()
        if re.match(r"^(GitHub|LinkedIn|Email|Phone):\s*\|?$", stripped):
            continue
        m_empty_email = re.match(r"^Email:\s*\|\s*(.+)$", stripped)
        if m_empty_email:
            cleaned_lines.append("Email: " + m_empty_email.group(1).strip())
            continue
        if stripped.startswith("Email:") and stripped.endswith("|"):
            cleaned_lines.append(stripped.rstrip("|").strip())
            continue
        cleaned_lines.append(line.rstrip())
    return "\n".join(cleaned_lines).strip()


def load_applied_companies(csv_path: str) -> Dict[str, List[Tuple[str, str]]]:
    applied_by_comp: Dict[str, List[Tuple[str, str]]] = defaultdict(list)
    if not csv_path or not os.path.exists(csv_path):
        return applied_by_comp
    with open(csv_path, "r", encoding="utf-8") as f:
        for row in csv.DictReader(f):
            comp = (row.get("Company") or "").strip()
            role = (row.get("Role") or "").strip()
            dt = (row.get("Date Applied") or "").strip()
            if comp and role:
                applied_by_comp[comp.lower()].append((role, dt))
    return applied_by_comp


def run_generation(profile: Dict[str, Any]) -> Dict[str, Any]:
    paths = profile["_resolved_paths"]
    conn_file = paths["connections_file"]
    jobs_file = paths["live_jobs_file"]
    applied_csv = paths["applied_tracker_csv"]
    out_txt = paths["output_txt"]
    out_md = paths["output_md"]

    if not os.path.exists(conn_file):
        raise FileNotFoundError(f"Connections file not found: {conn_file}. Run extract_connections.py first.")
    if not os.path.exists(jobs_file):
        raise FileNotFoundError(f"Live jobs file not found: {jobs_file}. Run fetch_live_jobs.py first.")

    with open(conn_file, "r", encoding="utf-8") as f:
        connections = json.load(f)
    with open(jobs_file, "r", encoding="utf-8") as f:
        live_jobs = json.load(f)

    applied_by_comp = load_applied_companies(applied_csv)
    aliases = profile["networking"]["company_aliases"]
    skip_tokens = set(profile["networking"].get("step2_skip_tokens", []))
    excluded = {c.strip().lower() for c in profile["targeting"].get("excluded_companies", [])}
    known_canonicals = set(aliases.values())

    for c in connections:
        comp = parse_current_company(c.get("headline", ""), aliases, skip_tokens)
        if not comp and c.get("company"):
            comp = normalize_comp(c["company"], aliases)
        c["company"] = comp
        c.pop("matched_company", None)

    company_groups: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
    no_job_companies: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
    other_connections: List[Dict[str, Any]] = []

    for c in connections:
        comp = (c.get("company") or "").strip()
        if not comp or comp.lower() in excluded:
            other_connections.append(c)
            continue
        if comp in live_jobs and live_jobs[comp]:
            c["matched_company"] = comp
            company_groups[comp].append(c)
        else:
            if comp in known_canonicals:
                no_job_companies[comp].append(c)
            other_connections.append(c)

    for comp in company_groups:
        company_groups[comp].sort(key=lambda c: classify_connection(c, profile)["prio"], reverse=True)

    sorted_companies = sorted(
        company_groups.items(),
        key=lambda x: (len(x[1]), max(j.get("score", 0) for j in live_jobs[x[0]])),
        reverse=True,
    )

    cand = profile["candidate"]
    today = datetime.date.today().isoformat()
    total_target_conns = sum(len(v) for v in company_groups.values())
    total_verified_jobs = sum(len(live_jobs[comp]) for comp, _ in sorted_companies)
    excl_note = ", ".join(profile["targeting"].get("excluded_companies", [])) or "None"
    skills_line = ", ".join(cand.get("skills", []))
    exp_summary = " · ".join(
        f"**{p.get('company')}** ({p.get('role')}, {p.get('start')} – {p.get('end')})"
        for p in cand.get("past_companies", [])
    )

    header = f"""# LinkedIn Connection Referral Targets & Personalized Outreach Drafts

> Updated: {today} (Refreshed with live verified openings across ATS portals & LinkedIn Jobs)  
> Generated for: **{cand.get('name')}** ({cand.get('headline')})  
> Profile: {cand.get('linkedin_url')} | GitHub: {cand.get('github_url') or 'N/A'}  
> Contact: {cand.get('email') or 'N/A'} | {cand.get('phone') or 'N/A'}  
> Experience Summary: {exp_summary or 'See resume summary'}  
> Technical Stack: {skills_line or 'See resume'}  
> Network Scope: {len(connections)} Total Connections | **{total_target_conns} Verified Current-Employee Targets** across **{len(sorted_companies)} Companies** with **{total_verified_jobs} Verified Live Matching Openings** (Excluded: {excl_note})  
> Status: **Prepared for Manual Review ONLY — Strict Guardrail: ZERO LinkedIn messages sent**  
"""

    txt_lines = [header + "\n"]
    md_lines = [header + "\n"]

    txt_lines.append("=" * 80 + "\n")
    txt_lines.append("EXECUTIVE SUMMARY: TARGETED COMPANIES, LIVE OPENINGS & CONNECTION POOL\n")
    txt_lines.append("=" * 80 + "\n\n")

    md_lines.append("## Executive Summary: Targeted Companies, Live Openings & Connection Pool\n\n")
    md_lines.append(f"| Company | Verified Matching Openings ({today}) | Connections | Top Referrers |\n|---|---|---|---|\n")

    for comp, conns in sorted_companies:
        jobs_list = live_jobs[comp]
        sample_names = ", ".join(c["name"] for c in conns[:3])
        if len(conns) > 3:
            sample_names += f" (+{len(conns) - 3} more)"

        txt_lines.append(f"• {comp} ({len(conns)} connections | {len(jobs_list)} live matching jobs):\n")
        for idx_j, j in enumerate(jobs_list, 1):
            txt_lines.append(f"    {idx_j}. {j['role']} [{j['job_id']}] | {j['location']} ({j['source']})\n")
            txt_lines.append(f"       URL: {j['job_url']}\n")
        txt_lines.append(f"  Connections: {sample_names}\n\n")

        jobs_md = "<br>".join(
            f"**{idx_j}.** [{j['role'].replace('|', '/')}]({j['job_url']}) (`{j['job_id']}` · {j['location']})"
            for idx_j, j in enumerate(jobs_list, 1)
        )
        md_lines.append(f"| **{comp}** | {jobs_md} | **{len(conns)}** | {sample_names} |\n")

    if no_job_companies:
        summary_zero = ", ".join(f"{k} ({len(v)})" for k, v in sorted(no_job_companies.items(), key=lambda x: -len(x[1])))
        txt_lines.append(f"\n[Network Companies Checked with 0 Matching Openings on {today}]:\n{summary_zero}\n")
        md_lines.append(f"\n> **Network Companies Checked with 0 Matching Openings on {today}:** {summary_zero}\n")

    txt_lines.append("\n" + "=" * 80 + "\n")
    txt_lines.append("DETAILED TARGET PROFILES & PERSONALIZED REFERRAL DRAFTS\n")
    txt_lines.append("=" * 80 + "\n")
    md_lines.append("\n---\n\n# Detailed Target Profiles & Personalized Referral Drafts\n\n")

    idx = 1
    max_draft_jobs = int(profile["targeting"].get("max_jobs_in_draft") or 3)
    for comp, conns in sorted_companies:
        jobs_list = live_jobs[comp]
        applied_notes = []
        for ak, av in applied_by_comp.items():
            if comp.lower() == ak or re.search(r"\b" + re.escape(comp.lower()) + r"\b", ak):
                applied_notes.extend(av)

        txt_lines.append("\n" + "#" * 80 + "\n")
        txt_lines.append(f"COMPANY: {comp} ({len(conns)} Connections | {len(jobs_list)} Live Openings)\n")
        if applied_notes:
            txt_lines.append(f"Tracker Note: Previously applied to {len(applied_notes)} role(s) at {comp} (e.g., {applied_notes[0][0]} on {applied_notes[0][1]})\n")
        for idx_j, j in enumerate(jobs_list, 1):
            txt_lines.append(f"  Opening {idx_j}: {j['role']} ({j['job_id']}) | {j['location']} | {j['source']}\n")
            txt_lines.append(f"  URL {idx_j}:     {j['job_url']}\n")
        txt_lines.append("#" * 80 + "\n\n")

        md_lines.append(f"\n## {comp} ({len(conns)} Connections | {len(jobs_list)} Live Openings)\n\n")
        if applied_notes:
            md_lines.append(f"> **Tracker Note:** Previously applied to {len(applied_notes)} role(s) at {comp} (e.g., *{applied_notes[0][0]}* on {applied_notes[0][1]}).\n\n")
        for idx_j, j in enumerate(jobs_list, 1):
            extra = f" · [Direct Apply]({j['apply_url']})" if j.get("apply_url") else ""
            md_lines.append(f"- **Opening {idx_j}:** [{j['role']}]({j['job_url']}) (`{j['job_id']}` · {j['location']} · {j['source']}){extra}\n")
        md_lines.append("\n")

        for c in conns:
            meta = classify_connection(c, profile)
            synergy = analyze_synergy(c, meta)
            draft = generate_draft(c, comp, jobs_list, meta, profile)

            txt_lines.append("-" * 80 + "\n")
            txt_lines.append(f"{idx}. {c['name']} — {comp}\n")
            txt_lines.append("-" * 80 + "\n")
            txt_lines.append(f"Profile: {c.get('url', '')}\n")
            txt_lines.append(f"Current Headline: {c.get('headline', '')}\n")
            txt_lines.append(f"Location: {c.get('location') or 'N/A'}\n")
            txt_lines.append(f"Synergy: {synergy}\n")
            txt_lines.append("Target Openings Included in Draft:\n")
            for idx_j, j in enumerate(jobs_list[:max_draft_jobs], 1):
                txt_lines.append(f"  {idx_j}. {j['role']} ({j['job_id']}) — {j['job_url']}\n")
            txt_lines.append(f"\n[Personalized Referral Outreach Draft]:\n{draft}\n\n")

            md_lines.append(f"### {idx}. {c['name']}\n")
            md_lines.append(f"- **Profile:** [{c.get('url', '')}]({c.get('url', '')})\n")
            md_lines.append(f"- **Headline:** {c.get('headline', '')}\n")
            md_lines.append(f"- **Location:** {c.get('location') or 'N/A'}\n")
            md_lines.append(f"- **Synergy:** `{synergy}`\n")
            md_lines.append("- **Target Roles in Draft:** " + " ; ".join(
                f"[{j['role']}]({j['job_url']}) (`{j['job_id']}`)" for j in jobs_list[:max_draft_jobs]
            ) + "\n\n")
            md_lines.append(f"```text\n{draft}\n```\n\n---\n")
            idx += 1

    os.makedirs(os.path.dirname(out_txt), exist_ok=True)
    os.makedirs(os.path.dirname(out_md), exist_ok=True)
    with open(out_txt, "w", encoding="utf-8") as f:
        f.writelines(txt_lines)
    with open(out_md, "w", encoding="utf-8") as f:
        f.writelines(md_lines)

    return {
        "draft_count": idx - 1,
        "company_count": len(sorted_companies),
        "job_count": total_verified_jobs,
        "output_txt": out_txt,
        "output_md": out_md,
    }


def main():
    parser = argparse.ArgumentParser(description="Generate personalized LinkedIn referral drafts.")
    parser.add_argument("--profile", default=None, help="Path to candidate_profile.json")
    args = parser.parse_args()

    profile = load_profile(args.profile)
    stats = run_generation(profile)
    print(
        f"Done! Generated {stats['draft_count']} personalized referral drafts across "
        f"{stats['company_count']} companies ({stats['job_count']} verified live jobs)."
    )
    print(f"- TXT: {stats['output_txt']}")
    print(f"- MD:  {stats['output_md']}")


if __name__ == "__main__":
    main()
