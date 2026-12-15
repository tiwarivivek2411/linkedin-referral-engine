"""Send approved LinkedIn referral replies via logged-in Chrome tab.

Reuses `chrome_bridge` and `send_referrals` helpers to open each target's
thread (via `thread_url` or `profile_url` -> Message button), insert the
approved reply text (optionally attaching the resume PDF), click Send, and
log every attempt to a JSONL file to prevent duplicate sends.
"""

import argparse
import base64
import json
import os
import random
import time
from datetime import datetime
from typing import Any, Dict, List, Optional, Set

from chrome_bridge import detect_linkedin_tab
from config_loader import load_profile
from send_referrals import clean_compose_url, get_profile_compose_url, send_in_composer


def load_sent_reply_keys(log_jsonl: str) -> Set[str]:
    """Return set of profile/thread keys already sent in previous runs."""
    keys: Set[str] = set()
    if not log_jsonl or not os.path.exists(log_jsonl):
        return keys
    with open(log_jsonl, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                rec = json.loads(line)
            except Exception:
                continue
            if rec.get("status") in {"SENT", "CONFIRMED_SENT"}:
                key = (rec.get("profile_url") or rec.get("thread_url") or rec.get("name") or "").strip().rstrip("/")
                if key:
                    keys.add(key)
    return keys


def append_reply_log(log_jsonl: str, entry: Dict[str, Any], status: str, detail: str = "", url: str = "") -> None:
    """Append a single send attempt record to `log_jsonl`."""
    os.makedirs(os.path.dirname(log_jsonl), exist_ok=True)
    record = {
        "timestamp": datetime.now().isoformat(timespec="seconds"),
        "name": entry.get("name", ""),
        "company": entry.get("company", ""),
        "profile_url": entry.get("profile_url", ""),
        "thread_url": url or entry.get("thread_url", ""),
        "status": status,
        "detail": detail,
    }
    with open(log_jsonl, "a", encoding="utf-8") as f:
        f.write(json.dumps(record, ensure_ascii=False) + "\n")


def run_reply_sender(
    manifest_path: str,
    profile_path: Optional[str] = None,
    log_jsonl: Optional[str] = None,
    dry_run: bool = False,
    limit: Optional[int] = None,
) -> Dict[str, int]:
    """Send approved replies from `manifest_path` using logged-in Chrome."""
    profile = load_profile(profile_path)
    base_dir = profile.get("_base_dir") or os.getcwd()
    filter_url = (profile.get("browser") or {}).get("chrome_url_filter") or "linkedin.com"
    limits = profile.get("rate_limits") or {}
    delay_min = float(limits.get("dm_delay_min_sec") or 12.0)
    delay_max = float(limits.get("dm_delay_max_sec") or 18.0)

    if not log_jsonl:
        log_jsonl = os.path.join(base_dir, "data", "sent_reply_messages.jsonl")

    with open(manifest_path, encoding="utf-8") as f:
        items: List[Dict[str, Any]] = json.load(f)

    already_sent = load_sent_reply_keys(log_jsonl)
    pending = []
    for it in items:
        key = (it.get("profile_url") or it.get("thread_url") or it.get("name") or "").strip().rstrip("/")
        if key and key in already_sent:
            print(f"[SKIP] {it.get('name')} ({it.get('company')}) already sent")
            continue
        pending.append(it)

    if limit is not None:
        pending = pending[:limit]

    stats = {"total": len(pending), "sent": 0, "failed": 0, "skipped": len(items) - len(pending)}
    if not pending:
        print("No pending replies to send.")
        return stats

    if dry_run:
        for idx, it in enumerate(pending, 1):
            print(f"[DRY-RUN {idx}/{len(pending)}] {it.get('name')} @ {it.get('company')} -> {len(it.get('draft', ''))} chars")
        return stats

    detected = detect_linkedin_tab(filter_url=filter_url)
    if not detected:
        raise RuntimeError(f"No logged-in Chrome tab matching '{filter_url}' found.")
    tab_id = detected if str(detected).isdigit() else None

    resume_path = (profile.get("candidate") or {}).get("resume_path") or ""
    resume_b64: Optional[str] = None
    resume_filename = os.path.basename(resume_path) if resume_path else "resume.pdf"
    if resume_path and os.path.exists(resume_path):
        with open(resume_path, "rb") as rf:
            resume_b64 = base64.b64encode(rf.read()).decode("ascii")

    for idx, it in enumerate(pending, 1):
        name = it.get("name", "")
        company = it.get("company", "")
        compose_url = (it.get("thread_url") or "").strip()
        if not compose_url:
            prof = (it.get("profile_url") or "").strip()
            if not prof:
                append_reply_log(log_jsonl, it, "FAILED", "Missing profile_url and thread_url")
                stats["failed"] += 1
                continue
            state = get_profile_compose_url(
                target={"name": name, "profile_url": prof.rstrip("/")},
                tab_id=tab_id,
                filter_url=filter_url,
                excluded_companies=[],
            )
            raw_href = state.get("href") if isinstance(state, dict) else None
            compose_url = clean_compose_url(raw_href) if raw_href else ""
            if not compose_url:
                err = f"state={state}"
                append_reply_log(log_jsonl, it, "FAILED", f"Could not resolve compose URL: {err}")
                stats["failed"] += 1
                print(f"[{idx}/{len(pending)}] FAIL {name} ({company}): {err}")
                continue

        attach_b64 = resume_b64 if it.get("attach_resume") else None
        dedup_marker = (it.get("dedup_marker") or "").strip().lower()
        markers = [dedup_marker] if dedup_marker else []

        status, detail, final_url = send_in_composer(
            target={"name": name, "draft": it["draft"]},
            compose_url=compose_url,
            tab_id=tab_id,
            filter_url=filter_url,
            resume_b64=attach_b64,
            resume_filename=resume_filename,
            dedup_markers=markers,
        )
        append_reply_log(log_jsonl, it, status, detail, url=final_url or compose_url)
        if status in {"SENT", "CONFIRMED_SENT"}:
            stats["sent"] += 1
            print(f"[{idx}/{len(pending)}] SENT -> {name} ({company})")
        else:
            stats["failed"] += 1
            print(f"[{idx}/{len(pending)}] {status} -> {name} ({company}): {detail}")

        if idx < len(pending):
            time.sleep(random.uniform(delay_min, delay_max))

    return stats


def main() -> None:
    parser = argparse.ArgumentParser(description="Send approved LinkedIn referral replies via Chrome.")
    parser.add_argument("--manifest", required=True, help="JSON file with approved reply drafts")
    parser.add_argument("--profile", default=None, help="Path to candidate_profile.json")
    parser.add_argument("--log", default=None, help="JSONL log path (default: data/sent_reply_messages.jsonl)")
    parser.add_argument("--dry-run", action="store_true", help="Preview pending replies without sending")
    parser.add_argument("--limit", type=int, default=None, help="Max replies to send this run")
    args = parser.parse_args()

    stats = run_reply_sender(
        manifest_path=args.manifest,
        profile_path=args.profile,
        log_jsonl=args.log,
        dry_run=args.dry_run,
        limit=args.limit,
    )
    print(f"Summary: {stats}")


if __name__ == "__main__":
    main()
