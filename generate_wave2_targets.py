"""Generate Wave 2 outreach drafts for recruiters and connections without job links.

Reuses `config_loader` and `generate_referrals` parsing/classification rules so any
candidate profile can reach out cleanly to remaining recruiters, alumni, and engineers
while skipping already-messaged profiles, excluded employers, and students/jobseekers.
"""

import argparse
import datetime
import json
import os
import re
from collections import Counter
from typing import Any, Dict, List, Set

from config_loader import load_profile
from generate_referrals import (
    classify_connection,
    parse_current_company,
    strip_ex_clauses,
)

STUDENT_OR_JOBSEEKER_RE = re.compile(
    r"\b(student|undergrad|undergraduate|sophomore|freshman|junior\s+at|senior\s+at|"
    r"b\.?tech\s+student|m\.?tech\s+student|pursuing|class of\s*202[6-9]|open to work|"
    r"actively looking|actively seeking|looking for.*opportunities|seeking.*opportunities|"
    r"job\s*seeker|unemployed)\b",
    re.I,
)
RECRUITER_RE = re.compile(
    r"(recruiter|talent acquisition|technical recruiter|sourcer|sourcing|hiring|"
    r"people operations|human resources|\bhr\b|\bta\b|staffing)",
    re.I,
)
TECH_OR_LEAD_RE = re.compile(
    r"\b(sde|swe|software|backend|developer|engineer|architect|platform|infra|cloud|"
    r"devops|sre|data|ml|ai|cto|vp\s+of\s+engineering|engineering manager|tech lead|"
    r"founder|co-?founder|director of engineering|head of engineering|staff|principal)\b",
    re.I,
)


def load_sent_urls(sent_jsonl_path: str) -> Set[str]:
    """Load profile URLs already processed with terminal outcomes."""
    done: Set[str] = set()
    if not sent_jsonl_path or not os.path.exists(sent_jsonl_path):
        return done
    with open(sent_jsonl_path, "r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                rec = json.loads(line)
                if rec.get("profile_url") and rec.get("status") not in (
                    "PROFILE_TIMEOUT",
                    "SECURITY_GATE",
                    "LINKEDIN_ERROR",
                ):
                    done.add(rec["profile_url"].rstrip("/").lower())
            except Exception:
                continue
    return done


def build_wave2_draft(conn: Dict[str, Any], company: str, is_recruiter: bool, profile: Dict[str, Any]) -> str:
    """Build a personalized referral/intro DM using candidate_profile.json."""
    cand = profile["candidate"]
    targeting = profile.get("targeting", {})
    outreach = profile.get("outreach", {})
    cls_info = classify_connection(conn, profile)

    first_name = (conn.get("name") or "").split()[0] or "there"
    role_focus = outreach.get("role_focus_phrase") or "backend and distributed systems"
    cls_tag = cls_info.get("tag", "Network")
    comp_display = company if company else "your team"

    if cls_info.get("tag") and cls_info["tag"] != "Peer" and cls_info.get("greeting"):
        greeting = cls_info["greeting"].replace("{company}", comp_display)
    elif is_recruiter and company:
        greeting = f"Hi {first_name}, hope you're doing well! I noticed you lead hiring/talent at {company}."
    elif is_recruiter:
        greeting = f"Hi {first_name}, hope you're doing well! I noticed your recruiting/talent background in my network."
    elif company:
        greeting = f"Hi {first_name}, hope you're doing well! Great to be connected — I see you're at {company}."
    else:
        greeting = f"Hi {first_name}, hope you're doing well! Great being connected with you on LinkedIn."

    locs = ", ".join(targeting.get("target_locations") or ["Remote"])
    if is_recruiter:
        ask_line = (
            f"I'm exploring {role_focus} roles ({locs}) and wanted to check if there are any relevant "
            f"openings on teams you support at {comp_display}. I've attached my resume for quick reference!"
        )
    else:
        ask_line = (
            f"I'm actively exploring {role_focus} roles ({locs}). If your team at {comp_display} has any "
            f"openings or upcoming needs, I'd really appreciate a referral or a quick pointer — attached my resume too!"
        )

    summary = cand.get("resume_summary") or (
        f"I have {cand.get('experience_years', '')}+ years of experience with "
        f"{', '.join((cand.get('skills') or [])[:6])}."
    )
    signature_lines = [cand["name"]]
    if cand.get("headline"):
        signature_lines.append(cand["headline"])
    if cand.get("linkedin_url"):
        signature_lines.append(f"LinkedIn: {cand['linkedin_url']}")
    if cand.get("github_url"):
        signature_lines.append(f"GitHub: {cand['github_url']}")
    contact = " | ".join(x for x in (cand.get("email"), cand.get("phone")) if x)
    if contact:
        signature_lines.append(f"Contact: {contact}")

    return f"{greeting}\n\n{ask_line}\n\n{summary}\n\nBest regards,\n" + "\n".join(signature_lines)


def generate_wave2(profile_path: str = None, include_general_tech: bool = True) -> Dict[str, Any]:
    """Filter remaining connections and write Wave 2 MD + TXT files."""
    profile = load_profile(profile_path)
    paths = profile["_resolved_paths"]
    net_cfg = profile.get("networking", {})
    targeting = profile.get("targeting", {})

    aliases = net_cfg.get("company_aliases") or {}
    skip_tokens = set(net_cfg.get("step2_skip_tokens") or [])
    excluded_cos = {c.strip().lower() for c in targeting.get("excluded_companies", []) if c.strip()}

    with open(paths["connections_file"], "r", encoding="utf-8") as f:
        connections = json.load(f)
    sent_urls = load_sent_urls(paths.get("sent_log_jsonl", ""))

    stats = Counter()
    targets: List[Dict[str, Any]] = []

    for conn in connections:
        purl = (conn.get("profile_url") or "").strip().rstrip("/")
        if not purl or purl.lower() in sent_urls:
            stats["already_sent_or_missing_url"] += 1
            continue

        headline = conn.get("headline", "") or ""
        company = parse_current_company(headline, aliases=aliases, step2_skip=skip_tokens)
        if company and company.lower() in excluded_cos:
            stats["excluded_company"] += 1
            continue

        stripped = strip_ex_clauses(headline)
        if STUDENT_OR_JOBSEEKER_RE.search(stripped) and not RECRUITER_RE.search(stripped):
            stats["student_or_jobseeker"] += 1
            continue

        is_recruiter = bool(RECRUITER_RE.search(stripped))
        cls_info = classify_connection(conn, profile)
        has_warm_synergy = cls_info.get("tag") not in (None, "Peer")
        is_tech = bool(TECH_OR_LEAD_RE.search(stripped))

        if not (is_recruiter or company or has_warm_synergy or (include_general_tech and is_tech)):
            stats["filtered_low_signal"] += 1
            continue

        draft = build_wave2_draft(conn, company, is_recruiter, profile)
        priority = (
            0 if is_recruiter else (1 if (company and has_warm_synergy) else (2 if company else 3)),
            cls_info.get("priority", 9),
            company.lower() if company else "zzz",
            conn.get("name", "").lower(),
        )
        targets.append({
            "name": conn.get("name", ""),
            "headline": headline,
            "profile_url": purl,
            "company": company or "Direct / Network Contact",
            "is_recruiter": is_recruiter,
            "synergy": cls_info.get("tag", "Network"),
            "draft": draft,
            "_sort": priority,
        })

    targets.sort(key=lambda x: x["_sort"])

    cand_name = profile["candidate"]["name"]
    now_str = datetime.datetime.now().strftime("%Y-%m-%d %H:%M")
    md_lines = [
        f"# LinkedIn Wave 2 Outreach Targets (General & Recruiter Network) — {cand_name}",
        "",
        f"**Generated:** {now_str} | **Total Wave 2 Targets:** {len(targets)}",
        f"- **Recruiters / TA:** {sum(1 for t in targets if t['is_recruiter'])}",
        f"- **With Parsed Current Company:** {sum(1 for t in targets if t['company'] != 'Direct / Network Contact')}",
        f"- **Skipped Counts:** {dict(stats)}",
        "",
        "---",
        "",
    ]
    txt_lines = [
        f"LINKEDIN WAVE 2 OUTREACH TARGETS - {cand_name} ({len(targets)} contacts)",
        "=" * 72,
        "",
    ]

    grouped: Dict[str, List[Dict[str, Any]]] = {}
    for idx, t in enumerate(targets, 1):
        t["idx"] = idx
        grouped.setdefault(t["company"], []).append(t)

    for co, items in grouped.items():
        md_lines.append(f"## {co} (Wave 2)")
        md_lines.append("")
        txt_lines.append(f"[{co} - {len(items)} contacts]")
        for t in items:
            md_lines.extend([
                f"### {t['idx']}. {t['name']}",
                f"- **Profile:** [{t['profile_url']}]({t['profile_url']})",
                f"- **Headline:** {t['headline']}",
                f"- **Category:** {'Recruiter / TA' if t['is_recruiter'] else t['synergy']}",
                "",
                "```text",
                t["draft"],
                "```",
                "",
            ])
            txt_lines.extend([
                f"#{t['idx']} {t['name']} | {t['headline']}",
                f"URL: {t['profile_url']}",
                t["draft"],
                "-" * 50,
            ])

    out_md = paths["wave2_output_md"]
    out_txt = paths["wave2_output_txt"]
    os.makedirs(os.path.dirname(out_md), exist_ok=True)
    with open(out_md, "w", encoding="utf-8") as f:
        f.write("\n".join(md_lines))
    with open(out_txt, "w", encoding="utf-8") as f:
        f.write("\n".join(txt_lines))

    return {"total": len(targets), "stats": dict(stats), "out_md": out_md, "out_txt": out_txt}


def main():
    parser = argparse.ArgumentParser(description="Generate Wave 2 outreach drafts without company job links.")
    parser.add_argument("--profile", default=None, help="Path to candidate_profile.json")
    parser.add_argument("--recruiters-and-companies-only", action="store_true", help="Skip general unparsed tech contacts")
    args = parser.parse_args()
    res = generate_wave2(args.profile, include_general_tech=not args.recruiters_and_companies_only)
    print(f"Wave 2 ready: {res['total']} targets -> {res['out_md']}")
    print("Skipped:", res["stats"])


if __name__ == "__main__":
    main()
