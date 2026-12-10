"""Configuration loader and validator for linkedin-referral-engine."""

import copy
import json
import os
from typing import Any, Dict, Optional

from company_registry import (
    DEFAULT_ALIASES_EXACT,
    DEFAULT_ATS_BOARDS,
    DEFAULT_GEO_URNS,
    DEFAULT_STEP2_SKIP,
)

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DEFAULT_PROFILE_PATH = os.path.join(BASE_DIR, "candidate_profile.json")
EXAMPLE_PROFILE_PATH = os.path.join(BASE_DIR, "candidate_profile.example.json")

DEFAULT_MESSAGE_TEMPLATE = (
    "{greeting}\n\n"
    "{roles_block}\n\n"
    "{resume_summary}\n\n"
    "{ask_line}\n\n"
    "Thanks so much for your time and help!\n\n"
    "Best regards,\n"
    "{name}\n"
    "{headline}"
)


def _deep_merge(base: Dict[str, Any], override: Dict[str, Any]) -> Dict[str, Any]:
    result = copy.deepcopy(base)
    for k, v in (override or {}).items():
        if isinstance(v, dict) and isinstance(result.get(k), dict):
            result[k] = _deep_merge(result[k], v)
        else:
            result[k] = copy.deepcopy(v)
    return result


def resolve_path(path_str: str, base_dir: str = BASE_DIR) -> str:
    if not path_str:
        return ""
    expanded = os.path.expanduser(path_str)
    if os.path.isabs(expanded):
        return expanded
    return os.path.abspath(os.path.join(base_dir, expanded))


def load_profile(profile_path: Optional[str] = None, allow_example_fallback: bool = False) -> Dict[str, Any]:
    """Load candidate profile JSON and merge sensible defaults."""
    chosen = resolve_path(profile_path) if profile_path else DEFAULT_PROFILE_PATH
    if not os.path.exists(chosen):
        if allow_example_fallback and os.path.exists(EXAMPLE_PROFILE_PATH):
            chosen = EXAMPLE_PROFILE_PATH
        else:
            raise FileNotFoundError(
                f"Profile file not found: {chosen}\n"
                f"Copy 'candidate_profile.example.json' to 'candidate_profile.json' and fill in your details, "
                f"or run: python3 init_profile.py --resume path/to/your_resume.tex"
            )

    with open(chosen, "r", encoding="utf-8") as f:
        raw = json.load(f)

    if not isinstance(raw, dict):
        raise ValueError(f"Profile JSON must be an object: {chosen}")

    base_dir = os.path.dirname(os.path.abspath(chosen))

    defaults: Dict[str, Any] = {
        "candidate": {
            "name": "",
            "headline": "",
            "degree": "",
            "experience_years": 0,
            "linkedin_url": "",
            "github_url": "",
            "email": "",
            "phone": "",
            "resume_path": "",
            "past_companies": [],
            "skills": [],
            "resume_summary": "",
        },
        "targeting": {
            "excluded_companies": [],
            "target_role_keywords": [
                "software engineer",
                "software developer",
                "software development engineer",
                "sde",
                "backend",
                "back-end",
                "distributed systems",
                "platform engineer",
                "infrastructure engineer",
                "full-stack",
            ],
            "excluded_title_keywords": [
                "intern", "internship", "co-op", "apprentice", "trainee",
                "principal", "distinguished", "fellow", "director", "vp",
                "vice president", "head of", "engineering manager", "product manager",
                "qa", "sdet", "test engineer", "sales", "marketing", "recruiter", "hr",
            ],
            "preferred_title_keywords": [
                "backend", "distributed", "microservices", "platform", "infrastructure",
            ],
            "target_locations": ["Remote"],
            "excluded_locations": [],
            "max_years_required": 7,
            "max_jobs_per_company": 4,
            "max_jobs_in_draft": 3,
            "linkedin_job_search_location": "",
            "linkedin_job_search_queries": ["Software Engineer Backend"],
        },
        "networking": {
            "alumni_schools": [],
            "alumni_companies": [],
            "company_aliases": copy.deepcopy(DEFAULT_ALIASES_EXACT),
            "step2_skip_tokens": sorted(DEFAULT_STEP2_SKIP),
            "extra_sweep_keywords": [],
            "geo_urns": copy.deepcopy(DEFAULT_GEO_URNS),
        },
        "ats_boards": copy.deepcopy(DEFAULT_ATS_BOARDS),
        "outreach": {
            "role_focus_phrase": "backend and distributed systems",
            "message_template": DEFAULT_MESSAGE_TEMPLATE,
        },
        "rate_limits": {
            "dm_delay_min_sec": 4.5,
            "dm_delay_max_sec": 7.5,
            "dm_batch_pause_every": 20,
            "dm_batch_pause_extra_sec": 8.0,
            "search_delay_min_sec": 28.0,
            "search_delay_max_sec": 34.0,
            "invite_delay_min_sec": 4.5,
            "invite_delay_max_sec": 6.8,
            "invite_batch_pause_every": 12,
            "invite_batch_pause_extra_sec": 8.0,
        },
        "paths": {
            "connections_file": "data/connections.json",
            "live_jobs_file": "data/live_jobs.json",
            "applied_tracker_csv": "data/applied_jobs_tracker.csv",
            "output_md": "output/linkedin_referral_targets.md",
            "output_txt": "output/linkedin_referral_targets.txt",
            "wave2_output_md": "output/linkedin_referral_targets_wave2.md",
            "wave2_output_txt": "output/linkedin_referral_targets_wave2.txt",
            "sent_log_jsonl": "data/sent_referral_messages.jsonl",
            "sent_log_csv": "data/sent_referral_messages.csv",
            "contract_founding_json": "data/contract_founding_referrals.json",
            "contract_founding_md": "output/contract_founding_referrals_targets.md",
            "connects_log_jsonl": "data/contract_founding_connects.jsonl",
            "connects_log_csv": "data/contract_founding_connects.csv",
        },
        "browser": {
            "chrome_url_filter": "linkedin.com",
            "cookie_env_var": "LINKEDIN_COOKIE",
            "cookies_file": "cookies.json",
        },
    }

    merged = _deep_merge(defaults, raw)

    # If user explicitly provided non-empty geo_urns, don't mix in unrelated default regions
    raw_geo = (raw.get("networking") or {}).get("geo_urns")
    if isinstance(raw_geo, dict) and raw_geo:
        merged["networking"]["geo_urns"] = copy.deepcopy(raw_geo)

    # Normalize lowercase keys in company_aliases
    raw_aliases = merged["networking"].get("company_aliases") or {}
    merged["networking"]["company_aliases"] = {
        str(k).strip().lower(): str(v).strip()
        for k, v in raw_aliases.items()
        if str(k).strip() and str(v).strip()
    }

    # Resolve paths relative to profile directory
    resolved_paths = {}
    for k, v in merged["paths"].items():
        resolved_paths[k] = resolve_path(v, base_dir=base_dir) if v else ""
    merged["_resolved_paths"] = resolved_paths
    merged["_profile_path"] = chosen
    merged["_base_dir"] = base_dir

    cand = merged["candidate"]
    if not cand.get("name"):
        raise ValueError(f"'candidate.name' is required in {chosen}")

    return merged
