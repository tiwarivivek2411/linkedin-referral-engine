"""One-command referral reply workflow.

Modular orchestration over:
- `check_responses.py` (read-only LinkedIn inbox scan; requires logged-in Chrome on macOS)
- `plan_replies.py` / `reply_engine.py` (classify replies + draft action plan; no sending)

Examples:
  # Live scan + plan (macOS + logged-in linkedin.com tab in Chrome)
  python3 reply_pipeline.py --profile candidate_profile.json

  # Rebuild plan from an existing responses JSON (no browser)
  python3 reply_pipeline.py --profile candidate_profile.json --responses data/referral_responses.json --offline

  # Scan only (no plan)
  python3 reply_pipeline.py --profile candidate_profile.json --scan-only
"""

import argparse
import os
from typing import Any, Dict, Optional

from check_responses import run_check
from config_loader import load_profile, resolve_path
from plan_replies import run_plan


def run_reply_pipeline(
    profile_path: Optional[str] = None,
    responses_path: Optional[str] = None,
    sent_log_path: Optional[str] = None,
    since: Optional[str] = None,
    fetch_jobs: bool = False,
    use_browser: bool = False,
    offline: bool = False,
    scan_only: bool = False,
    limit: Optional[int] = None,
    max_scrolls: Optional[int] = None,
) -> Dict[str, Any]:
    profile = load_profile(profile_path)
    paths = profile.get("_resolved_paths") or {}
    base_dir = profile.get("_base_dir") or os.getcwd()

    sent_log = resolve_path(sent_log_path, base_dir=base_dir) if sent_log_path else paths.get("sent_log_jsonl")
    responses_file = resolve_path(responses_path, base_dir=base_dir) if responses_path else paths.get("responses_json")

    result: Dict[str, Any] = {"responses": None, "plan": None}

    if offline:
        if not responses_file or not os.path.exists(responses_file):
            raise FileNotFoundError(
                f"--offline requires an existing responses JSON. Not found: {responses_file}"
            )
        print(f"Offline mode: using existing responses file: {responses_file}")
    else:
        print("Scanning LinkedIn inbox for referral replies (read-only)...")
        responses_doc = run_check(
            profile_path=profile_path,
            since=since,
            max_scrolls=max_scrolls,
            limit=limit,
            dry_run=False,
        )
        result["responses"] = responses_doc
        responses_file = responses_file or paths.get("responses_json")

    if scan_only:
        return result

    print("Building reply plan (no messages will be sent)...")
    plan = run_plan(
        profile_path=profile_path,
        responses_path=responses_file,
        since=since,
        fetch_jobs=fetch_jobs,
        use_browser=use_browser,
        limit=limit,
    )
    result["plan"] = plan
    return result


def main() -> None:
    parser = argparse.ArgumentParser(description="Scan LinkedIn referral replies and build a reply plan.")
    parser.add_argument("--profile", default=None, help="Path to candidate_profile.json")
    parser.add_argument("--sent-log", default=None, help="Path to sent_referral_messages.jsonl")
    parser.add_argument("--responses", default=None, help="Path to referral_responses.json (input in --offline, output otherwise)")
    parser.add_argument("--since", default=None, help="Only consider DMs sent on/after YYYY-MM-DD")
    parser.add_argument("--fetch-jobs", action="store_true", help="Fetch live matching roles from ATS/LinkedIn")
    parser.add_argument("--use-browser", action="store_true", help="Allow Chrome careers-page fallback when fetching jobs")
    parser.add_argument("--offline", action="store_true", help="Do not scan LinkedIn; build plan from existing responses JSON")
    parser.add_argument("--scan-only", action="store_true", help="Only scan inbox and write responses report")
    parser.add_argument("--limit", type=int, default=None, help="Max threads/items to process")
    parser.add_argument("--max-scrolls", type=int, default=None, help="Max inbox scrolls during scan")
    args = parser.parse_args()

    run_reply_pipeline(
        profile_path=args.profile,
        responses_path=args.responses,
        sent_log_path=args.sent_log,
        since=args.since,
        fetch_jobs=args.fetch_jobs,
        use_browser=args.use_browser,
        offline=args.offline,
        scan_only=args.scan_only,
        limit=args.limit,
        max_scrolls=args.max_scrolls,
    )


if __name__ == "__main__":
    main()
