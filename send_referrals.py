"""Send personalized LinkedIn referral DMs (with optional PDF resume attachment).

All paths, resume PDF location, excluded employers, and pacing delays are read
from `candidate_profile.json` and `chrome_bridge.py` (no hardcoded tab IDs or user info).
Defaults to --dry-run; pass --send explicitly to dispatch live LinkedIn messages.
"""

import argparse
import base64
import csv
import json
import os
import random
import re
import time
import urllib.parse
from datetime import datetime
from typing import Any, Dict, List, Optional, Set, Tuple

from chrome_bridge import find_or_open_tab, run_js_on_tab, set_tab_url
from config_loader import load_profile, resolve_path

ERROR_PATTERNS = re.compile(
    r"(something went wrong|couldn't send|unable to send|reached the limit|"
    r"security verification|let's do a quick security check|unusual activity|"
    r"verify you are human|captcha)",
    re.I,
)


def parse_targets_from_md(md_path: str) -> List[Dict[str, Any]]:
    """Parse target blocks (`### idx. Name`, `- **Profile:** [url]...`, ```text ...```) from MD."""
    with open(md_path, "r", encoding="utf-8") as f:
        md = f.read()

    targets: List[Dict[str, Any]] = []
    sections = re.split(r"\n## ([^\n]+)\n", md)
    for i in range(1, len(sections), 2):
        sec_title = sections[i].strip()
        sec_body = sections[i + 1]
        if sec_title.startswith("Executive Summary") or sec_title.startswith("Additional Network"):
            continue
        company = re.sub(r"\s*\(\d+\s+Connections.*$", "", sec_title).strip()
        pattern = re.compile(
            r"### (\d+)\. ([^\n]+)\n- \*\*Profile:\*\* \[([^\]]+)\]\([^\)]+\).*?```text\n(.*?)\n```",
            re.S,
        )
        for m in pattern.finditer(sec_body):
            targets.append({
                "idx": int(m.group(1)),
                "company": company,
                "name": m.group(2).strip(),
                "profile_url": m.group(3).strip().rstrip("/"),
                "draft": m.group(4).strip(),
            })
    targets.sort(key=lambda x: x["idx"])
    return targets


def load_processed_urls(sent_jsonl: str) -> Set[str]:
    done: Set[str] = set()
    if sent_jsonl and os.path.exists(sent_jsonl):
        with open(sent_jsonl, "r", encoding="utf-8") as f:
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


def log_record(sent_jsonl: str, sent_csv: str, target: Dict[str, Any], status: str, detail: str = "", thread_url: str = "") -> None:
    os.makedirs(os.path.dirname(sent_jsonl), exist_ok=True)
    os.makedirs(os.path.dirname(sent_csv), exist_ok=True)
    rec = {
        "idx": target["idx"],
        "name": target["name"],
        "company": target["company"],
        "profile_url": target["profile_url"],
        "status": status,
        "detail": detail,
        "thread_url": thread_url,
        "timestamp": datetime.now().isoformat(timespec="seconds"),
    }
    with open(sent_jsonl, "a", encoding="utf-8") as f:
        f.write(json.dumps(rec, ensure_ascii=False) + "\n")

    write_header = not os.path.exists(sent_csv)
    with open(sent_csv, "a", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        if write_header:
            w.writerow(["Index", "Name", "Company", "Profile URL", "Status", "Detail", "Thread URL", "Timestamp"])
        w.writerow([
            rec["idx"], rec["name"], rec["company"], rec["profile_url"],
            rec["status"], rec["detail"], rec["thread_url"], rec["timestamp"],
        ])


def clean_compose_url(raw_href: str) -> str:
    parsed = urllib.parse.urlparse(raw_href)
    qs = urllib.parse.parse_qs(parsed.query)
    keep = {k: qs[k][0] for k in ("profileUrn", "recipient") if k in qs and qs[k]}
    if not keep:
        return raw_href
    return f"https://www.linkedin.com/messaging/compose/?{urllib.parse.urlencode(keep)}"


def get_profile_compose_url(
    target: Dict[str, Any],
    tab_id: str,
    filter_url: str,
    excluded_companies: List[str],
) -> Optional[Dict[str, Any]]:
    name = target["name"]
    first_name = re.sub(r"[^a-zA-Z]", "", name.split()[0]) or name.split()[0]
    url = target["profile_url"] + "/"
    set_tab_url(url, filter_url=filter_url, tab_id=tab_id)

    ex_pattern = "|".join(re.escape(c.lower()) for c in excluded_companies if c.strip())
    state = None
    for _ in range(20):
        time.sleep(0.5)
        state = run_js_on_tab(f"""
        const cur = window.location.href;
        if (/authwall|checkpoint|challenge|login/i.test(cur)) return {{ gate: cur }};
        const mainText = (document.querySelector("main")?.innerText || "").slice(0, 1500);
        if (mainText.includes("This page doesn’t exist") || mainText.includes("Page not found") || mainText.includes("Profile unavailable")) {{
            return {{ notFound: true }};
        }}
        const hasName = mainText.toLowerCase().includes({json.dumps(first_name.lower())});
        const topSec = document.querySelector("main section") || document.querySelector("main") || document.body;
        const topText = (topSec?.innerText || "").slice(0, 800);
        let excludedEmployer = null;
        const exPat = {json.dumps(ex_pattern)};
        if (exPat) {{
            const stripRe = new RegExp("\\\\b(ex[-\\\\s]+|former\\\\s+|previously\\\\s+(?:at|with)\\\\s+|past[:\\\\s]+)(" + exPat + ")\\\\b", "gi");
            const cleaned = topText.toLowerCase().replace(stripRe, "");
            const match = cleaned.match(new RegExp("\\\\b(" + exPat + ")\\\\b", "i"));
            if (match) excludedEmployer = match[1];
        }}
        const links = Array.from(topSec.querySelectorAll("a[href*='/messaging/compose/']")).filter(a => a.offsetWidth > 0);
        const btnLinks = links.filter(a => !/message with premium/i.test(a.getAttribute("aria-label") || ""));
        const isFirst = /\\b1st\\b/.test(mainText.slice(0, 800));
        const isNotFirst = /\\b(2nd|3rd)\\b/.test(mainText.slice(0, 800));
        if (!hasName || (btnLinks.length === 0 && !isNotFirst)) {{
            return {{ loading: true, hasName, isFirst, linksLen: btnLinks.length }};
        }}
        return {{
            loading: false,
            isFirst,
            excludedEmployer,
            hasLink: btnLinks.length > 0,
            href: btnLinks[0] ? btnLinks[0].href : null,
        }};
        """, filter_url=filter_url, tab_id=tab_id)
        if isinstance(state, dict) and not state.get("loading"):
            break
    return state


def send_in_composer(
    target: Dict[str, Any],
    compose_url: str,
    tab_id: str,
    filter_url: str,
    resume_b64: Optional[str],
    resume_filename: str,
    dedup_markers: List[str],
) -> Tuple[str, str, str]:
    set_tab_url(compose_url, filter_url=filter_url, tab_id=tab_id)

    ready = None
    for _ in range(20):
        time.sleep(0.5)
        ready = run_js_on_tab("""
        const cur = window.location.href;
        if (/authwall|checkpoint|challenge|login/i.test(cur)) return { gate: cur };
        const detail = document.querySelector(".scaffold-layout__detail") || document.querySelector("main") || document.body;
        const editor = detail.querySelector("div.msg-form__contenteditable[contenteditable='true']") ||
                       document.querySelector("div.msg-form__contenteditable[contenteditable='true']");
        const sendBtn = detail.querySelector("button.msg-form__send-button") ||
                        Array.from(detail.querySelectorAll("button")).find(b => b.type === "submit" && b.innerText.trim() === "Send");
        const msgs = Array.from(detail.querySelectorAll(".msg-s-event-listitem__body")).map(e => (e.innerText || "").trim());
        const fileInp = detail.querySelector("input[type='file'][accept*='.pdf']") || detail.querySelector("input[type='file']");
        if (!editor || !sendBtn) return { loading: true, cur };
        return { loading: false, cur, msgs, hasFileInp: !!fileInp };
        """, filter_url=filter_url, tab_id=tab_id)
        if isinstance(ready, dict) and not ready.get("loading"):
            break

    if not isinstance(ready, dict) or ready.get("loading"):
        return "COMPOSER_TIMEOUT", str(ready), ""
    if ready.get("gate"):
        return "SECURITY_GATE", ready["gate"], ""

    existing_joined = "\n".join(ready.get("msgs", [])).lower()
    if any(m in existing_joined for m in dedup_markers if m):
        return "SKIPPED_ALREADY_SENT_BEFORE", f"Existing msg found ({len(ready.get('msgs', []))} msgs)", ready.get("cur", "")

    prev_count = len(ready.get("msgs", []))

    if resume_b64:
        attach_res = run_js_on_tab(f"""
        const detail = document.querySelector(".scaffold-layout__detail") || document.querySelector("main") || document.body;
        const fileInp = detail.querySelector("input[type='file'][accept*='.pdf']") || detail.querySelector("input[type='file']");
        if (!fileInp) return {{ error: "no_file_input" }};
        const bin = atob({json.dumps(resume_b64)});
        const bytes = new Uint8Array(bin.length);
        for (let i = 0; i < bin.length; i++) bytes[i] = bin.charCodeAt(i);
        const file = new File([bytes], {json.dumps(resume_filename)}, {{ type: "application/pdf" }});
        const dt = new DataTransfer();
        dt.items.add(file);
        fileInp.files = dt.files;
        fileInp.dispatchEvent(new Event("change", {{ bubbles: true }}));
        return {{ attachedTriggered: true }};
        """, filter_url=filter_url, tab_id=tab_id)
        if not isinstance(attach_res, dict) or attach_res.get("error"):
            return "RESUME_ATTACH_FAILED", str(attach_res), ready.get("cur", "")

    draft_text = target["draft"]
    pre_text = run_js_on_tab(f"""
    const detail = document.querySelector(".scaffold-layout__detail") || document.querySelector("main") || document.body;
    const editor = detail.querySelector("div.msg-form__contenteditable[contenteditable='true']") ||
                   document.querySelector("div.msg-form__contenteditable[contenteditable='true']");
    if (!editor) return {{ error: "no_editor" }};
    editor.focus();
    document.execCommand("selectAll", false, null);
    document.execCommand("insertText", false, {json.dumps(draft_text)});
    editor.dispatchEvent(new Event("input", {{ bubbles: true }}));
    return {{ insertedLen: (editor.innerText || "").trim().length }};
    """, filter_url=filter_url, tab_id=tab_id)

    if not isinstance(pre_text, dict) or pre_text.get("error") or pre_text.get("insertedLen", 0) < 20:
        return "TEXT_INSERT_FAILED", str(pre_text), ready.get("cur", "")

    ready_send = None
    for _ in range(20):
        time.sleep(0.5)
        ready_send = run_js_on_tab("""
        const detail = document.querySelector(".scaffold-layout__detail") || document.querySelector("main") || document.body;
        const sendBtn = detail.querySelector("button.msg-form__send-button") ||
                        Array.from(detail.querySelectorAll("button")).find(b => b.type === "submit" && b.innerText.trim() === "Send");
        const dText = detail.innerText || "";
        return {
            hasAttached: dText.includes("Attached") || dText.includes(".pdf"),
            sendDisabled: sendBtn ? sendBtn.disabled : true,
        };
        """, filter_url=filter_url, tab_id=tab_id)
        if isinstance(ready_send, dict) and (not resume_b64 or ready_send.get("hasAttached")) and not ready_send.get("sendDisabled"):
            break

    if not isinstance(ready_send, dict) or ready_send.get("sendDisabled") or (resume_b64 and not ready_send.get("hasAttached")):
        return "ATTACH_OR_SEND_TIMEOUT", str(ready_send), ready.get("cur", "")

    click_res = run_js_on_tab("""
    const detail = document.querySelector(".scaffold-layout__detail") || document.querySelector("main") || document.body;
    const sendBtn = detail.querySelector("button.msg-form__send-button") ||
                    Array.from(detail.querySelectorAll("button")).find(b => b.type === "submit" && b.innerText.trim() === "Send");
    if (!sendBtn || sendBtn.disabled) return { error: "send_btn_disabled" };
    sendBtn.click();
    return { clicked: true };
    """, filter_url=filter_url, tab_id=tab_id)
    if not isinstance(click_res, dict) or not click_res.get("clicked"):
        return "CLICK_FAILED", str(click_res), ready.get("cur", "")

    ver = None
    for _ in range(16):
        time.sleep(0.5)
        ver = run_js_on_tab("""
        const cur = window.location.href;
        if (/authwall|checkpoint|challenge|login/i.test(cur)) return { gate: cur };
        const detail = document.querySelector(".scaffold-layout__detail") || document.querySelector("main") || document.body;
        const editor = detail.querySelector("div.msg-form__contenteditable[contenteditable='true']") ||
                       document.querySelector("div.msg-form__contenteditable[contenteditable='true']");
        const msgs = Array.from(detail.querySelectorAll(".msg-s-event-listitem__body")).map(e => (e.innerText || "").trim());
        const detailTxt = detail.innerText || "";
        return {
            cur,
            msgCount: msgs.length,
            edLen: editor ? (editor.innerText || "").trim().length : -1,
            hasPdfInThread: detailTxt.includes(".pdf") || detailTxt.includes("Resume.pdf"),
            pageErr: detailTxt.slice(0, 1200)
        };
        """, filter_url=filter_url, tab_id=tab_id)
        if not isinstance(ver, dict):
            continue
        if ver.get("gate"):
            return "SECURITY_GATE", ver["gate"], ""
        err_m = ERROR_PATTERNS.search(ver.get("pageErr", ""))
        if err_m:
            return "LINKEDIN_ERROR", err_m.group(0), ver.get("cur", "")
        if ver.get("msgCount", 0) > prev_count or ver.get("edLen", 99) == 0:
            return "CONFIRMED_SENT", f"msgs={ver.get('msgCount')}, pdf={ver.get('hasPdfInThread')}", ver.get("cur", "")

    return "UNCONFIRMED_TIMEOUT", str(ver), ""


def run_sender(
    profile_path: Optional[str] = None,
    targets_md: Optional[str] = None,
    limit: Optional[int] = None,
    send: bool = False,
    attach_resume: bool = True,
) -> Dict[str, int]:
    profile = load_profile(profile_path)
    paths = profile["_resolved_paths"]
    cand = profile["candidate"]
    targeting = profile.get("targeting", {})
    rates = profile.get("rate_limits", {})
    filter_url = profile.get("browser", {}).get("chrome_url_filter") or "linkedin.com"

    md_file = resolve_path(targets_md, base_dir=profile["_base_dir"]) if targets_md else paths["output_md"]
    targets = parse_targets_from_md(md_file)
    done = load_processed_urls(paths["sent_log_jsonl"])
    max_to_send = limit if limit is not None else len(targets)

    resume_b64 = None
    resume_filename = "Resume.pdf"
    if attach_resume and cand.get("resume_path"):
        rpath = resolve_path(cand["resume_path"], base_dir=profile["_base_dir"])
        if os.path.exists(rpath):
            with open(rpath, "rb") as rf:
                resume_b64 = base64.b64encode(rf.read()).decode("utf-8")
            safe_name = re.sub(r"[^A-Za-z0-9]+", "_", cand["name"]).strip("_")
            resume_filename = f"{safe_name}_Resume.pdf" if safe_name else "Resume.pdf"

    if not send:
        pending = [t for t in targets if t["profile_url"].rstrip("/").lower() not in done]
        print(f"[DRY-RUN] Parsed {len(targets)} targets from {md_file}. Pending: {len(pending)}. Resume attached: {bool(resume_b64)}")
        return {"parsed": len(targets), "pending": len(pending), "sent": 0}

    tab_id = find_or_open_tab(filter_url=filter_url)
    if not tab_id:
        raise RuntimeError("Could not find or open a LinkedIn Chrome tab (macOS Chrome required).")

    excluded = targeting.get("excluded_companies") or []
    custom_markers = [str(m).lower().strip() for m in (profile.get("outreach", {}).get("already_sent_markers") or []) if str(m).strip()]
    dedup_markers = custom_markers or [
        (cand.get("email") or "").lower(),
        resume_filename.lower(),
        f"best regards,\n{(cand.get('name') or '').lower()}",
    ]
    dm_min = float(rates.get("dm_delay_min_sec", 4.5))
    dm_max = float(rates.get("dm_delay_max_sec", 7.5))
    pause_every = int(rates.get("dm_batch_pause_every", 20))
    pause_extra = float(rates.get("dm_batch_pause_extra_sec", 8.0))

    sent_this_run = 0
    for t in targets:
        if sent_this_run >= max_to_send:
            break
        purl = t["profile_url"].rstrip("/").lower()
        if purl in done:
            continue

        print(f"[{t['idx']}/{len(targets)}] {t['name']} @ {t['company']}", flush=True)
        prof = get_profile_compose_url(t, tab_id, filter_url, excluded)
        if not isinstance(prof, dict) or prof.get("loading"):
            log_record(paths["sent_log_jsonl"], paths["sent_log_csv"], t, "PROFILE_TIMEOUT", str(prof))
            continue
        if prof.get("gate"):
            print(f"  [HALT] Security gate encountered: {prof['gate']}")
            break
        if prof.get("notFound"):
            log_record(paths["sent_log_jsonl"], paths["sent_log_csv"], t, "PROFILE_NOT_FOUND")
            done.add(purl)
            continue
        if prof.get("excludedEmployer"):
            log_record(paths["sent_log_jsonl"], paths["sent_log_csv"], t, "SKIPPED_EXCLUDED_EMPLOYER", prof["excludedEmployer"])
            done.add(purl)
            continue
        if not prof.get("hasLink") or not prof.get("href"):
            log_record(paths["sent_log_jsonl"], paths["sent_log_csv"], t, "NO_MESSAGE_BTN", f"isFirst={prof.get('isFirst')}")
            done.add(purl)
            continue

        status, detail, thread_url = send_in_composer(
            t, clean_compose_url(prof["href"]), tab_id, filter_url, resume_b64, resume_filename, dedup_markers
        )
        print(f"  => {status} | {detail}", flush=True)
        log_record(paths["sent_log_jsonl"], paths["sent_log_csv"], t, status, detail, thread_url)
        if status in ("SECURITY_GATE", "LINKEDIN_ERROR"):
            print("  [HALT] Stopping immediately on LinkedIn error/rate/security gate.")
            break
        done.add(purl)
        if status == "CONFIRMED_SENT":
            sent_this_run += 1
            wait_s = random.uniform(dm_min, dm_max)
            if pause_every > 0 and sent_this_run % pause_every == 0:
                wait_s += pause_extra
            time.sleep(wait_s)
        else:
            time.sleep(1.5)

    return {"parsed": len(targets), "sent": sent_this_run}


def main():
    parser = argparse.ArgumentParser(description="Send LinkedIn referral DMs from generated Markdown targets.")
    parser.add_argument("--profile", default=None, help="Path to candidate_profile.json")
    parser.add_argument("--targets", default=None, help="Path to Wave 1 or Wave 2 .md targets file")
    parser.add_argument("--limit", type=int, default=None, help="Maximum messages to send in this run")
    parser.add_argument("--no-resume", action="store_true", help="Do not attach candidate PDF resume")
    parser.add_argument("--send", action="store_true", help="Actually dispatch LinkedIn messages (default: dry-run)")
    args = parser.parse_args()
    run_sender(args.profile, args.targets, args.limit, send=args.send, attach_resume=not args.no_resume)


if __name__ == "__main__":
    main()
