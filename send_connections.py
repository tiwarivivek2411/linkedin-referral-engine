"""Find founders/recruiters and send LinkedIn connection requests cleanly.

Reads target companies from `data/contract_founding_referrals.json`, dynamically
tracks the Chrome LinkedIn tab via `chrome_bridge.py`, respects configurable
search delays (default ~30s) and invite pacing from `candidate_profile.json`,
and halts immediately on weekly invitation limits or security gates.

Defaults to --dry-run; pass --send explicitly to execute live actions.
"""

import argparse
import csv
import json
import os
import random
import re
import time
import urllib.parse
from datetime import datetime
from typing import Any, Dict, List, Optional, Tuple

from chrome_bridge import find_or_open_tab, run_js_on_tab, set_tab_url
from config_loader import load_profile, resolve_path

LIMIT_OR_GATE_RE = re.compile(
    r"(weekly invitation limit|reached the weekly|invitations left|"
    r"security verification|quick security check|unusual activity|"
    r"verify you are human|captcha|try again later|invitation limit)",
    re.I,
)


def load_done_companies(log_jsonl: str) -> Dict[str, Dict[str, Any]]:
    done: Dict[str, Dict[str, Any]] = {}
    if log_jsonl and os.path.exists(log_jsonl):
        with open(log_jsonl, "r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    rec = json.loads(line)
                    if rec.get("status") not in (
                        "PROFILE_TIMEOUT",
                        "SEARCH_TIMEOUT",
                        "SECURITY_GATE",
                        "WEEKLY_LIMIT_REACHED",
                        "NO_CONNECT_BTN",
                    ):
                        done[rec["company"].lower()] = rec
                except Exception:
                    continue
    return done


def append_log(log_jsonl: str, log_csv: str, rec: Dict[str, Any]) -> None:
    os.makedirs(os.path.dirname(log_jsonl), exist_ok=True)
    os.makedirs(os.path.dirname(log_csv), exist_ok=True)
    with open(log_jsonl, "a", encoding="utf-8") as f:
        f.write(json.dumps(rec, ensure_ascii=False) + "\n")
    write_hdr = not os.path.exists(log_csv)
    with open(log_csv, "a", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        if write_hdr:
            w.writerow(["Idx", "Company", "Category", "ContactName", "ContactRole", "ProfileURL", "Status", "Detail", "Timestamp"])
        w.writerow([
            rec["idx"], rec["company"], rec["category"], rec.get("contact_name", ""),
            rec.get("contact_role", ""), rec.get("profile_url", ""),
            rec["status"], rec.get("detail", ""), rec["timestamp"],
        ])


def build_search_queries(company: str, category: str, named_hint: str = "", search_limited: bool = False) -> List[str]:
    clean_co = re.sub(r"\.(ai|io|com|co|tech)$", "", company, flags=re.I)
    clean_co = re.sub(r",?\s*\b(inc|llc|ltd|pvt)\b\.?", "", clean_co, flags=re.I).strip()
    queries: List[str] = []
    if named_hint:
        queries.append(f"{named_hint} {clean_co}")
    if not search_limited:
        if category == "Founding Engineer":
            queries.append(f"{clean_co} Founder OR CTO OR Recruiter")
        else:
            queries.append(f"{clean_co} Recruiter OR Talent OR CTO OR Engineering")
        queries.append(clean_co)
    return queries


def check_gate(tab_id: str, filter_url: str) -> Tuple[bool, str]:
    st = run_js_on_tab("""
    const cur = window.location.href;
    if (/login|authwall|checkpoint|challenge/i.test(cur)) return {gate: true, reason: cur};
    const txt = (document.body?.innerText || "").slice(0, 1200);
    return {gate: false, cur, txt};
    """, filter_url=filter_url, tab_id=tab_id)
    if not isinstance(st, dict):
        return False, ""
    if st.get("gate"):
        return True, st.get("reason", "LOGIN_CHECKPOINT")
    m = LIMIT_OR_GATE_RE.search(st.get("txt", ""))
    if m:
        return True, f"TEXT_LIMIT: {m.group(0)}"
    return False, ""


def find_recruiter_on_linkedin(
    rec: Dict[str, Any],
    tab_id: str,
    filter_url: str,
    search_delay_min: float,
    search_delay_max: float,
    search_limited: bool = False,
) -> Dict[str, Any]:
    comp = rec["company"]
    named_hint = next((c["name"] for c in rec.get("contacts", []) if c.get("name")), "")
    if search_limited and not named_hint:
        return {"searchLimited": True}

    queries = build_search_queries(comp, rec["category"], named_hint=named_hint, search_limited=search_limited)
    comp_toks = [
        t for t in re.findall(r"[a-z0-9]+", comp.lower())
        if len(t) >= 3 and t not in ("inc", "llc", "ltd", "pvt", "tech", "technologies", "labs", "solutions", "international")
    ] or [re.sub(r"[^a-z0-9]", "", comp.lower())]

    saw_limit = False
    for q in queries:
        url = f"https://www.linkedin.com/search/results/people/?keywords={urllib.parse.quote(q)}"
        if set_tab_url(url, filter_url=filter_url, tab_id=tab_id) != "OK":
            return {"gate": "NO_CHROME_TAB"}
        time.sleep(random.uniform(search_delay_min, search_delay_max))

        res = None
        for _ in range(18):
            time.sleep(0.5)
            res = run_js_on_tab("""
            const cur = window.location.href;
            if (/login|authwall|checkpoint|challenge/i.test(cur)) return {gate: cur};
            if (!cur.includes("/search/results/people")) return {loading: true, cur};
            const mainTxt = (document.querySelector("main")?.innerText || "");
            if (mainTxt.length < 80) return {loading: true, cur};
            const hitMonthlyLimit = /reached your monthly/i.test(mainTxt);
            if (/no results found/i.test(mainTxt)) return {loading: false, empty: true, hitMonthlyLimit, items: []};
            const links = Array.from(document.querySelectorAll("main a[href*='/in/']"))
                .filter(a => a.innerText && a.innerText.trim().length > 1 && !a.href.includes("/opportunities/") && (a.innerText.includes("1st") || a.innerText.includes("2nd") || a.innerText.includes("3rd") || a.querySelector("span[aria-hidden='true']")));
            if (links.length === 0 && !hitMonthlyLimit) return {loading: true, cur};
            const seen = new Set();
            const items = [];
            for (const a of links) {
                const href = a.href.split("?")[0].replace(/\\/$/, "");
                if (seen.has(href)) continue;
                seen.add(href);
                let card = a;
                for (let i = 0; i < 7 && card; i++) {
                    if ((card.innerText || "").length > 60 && card.querySelector("button, a[href*='/messaging/']")) break;
                    card = card.parentElement;
                }
                const ctext = (card?.innerText || "");
                const lines = ctext.split("\\n").map(s => s.trim()).filter(Boolean);
                items.push({
                    name: a.innerText.trim().split("\\n")[0].trim(),
                    profile_url: href,
                    snippet: lines.slice(0, 6).join(" | ")
                });
                if (items.length >= 6) break;
            }
            return {loading: false, empty: items.length === 0, hitMonthlyLimit, items};
            """, filter_url=filter_url, tab_id=tab_id)
            if isinstance(res, dict) and not res.get("loading"):
                break

        if isinstance(res, dict) and res.get("gate"):
            return {"gate": res["gate"]}
        if isinstance(res, dict) and res.get("hitMonthlyLimit"):
            saw_limit = True
        if not isinstance(res, dict) or not res.get("items"):
            continue

        best, best_score = None, -1
        for it in res["items"]:
            sn = (it.get("snippet") or "").lower()
            nm = (it.get("name") or "").lower()
            if "linkedin member" in nm:
                continue
            sc = 0
            if any(tok in sn for tok in comp_toks):
                sc += 5
            if named_hint:
                nh_parts = [p.lower() for p in named_hint.split() if len(p) >= 2]
                if nh_parts and nh_parts[0] in nm:
                    sc += 6 if (len(nh_parts) == 1 or nh_parts[-1] in nm) else 3
            if re.search(r"recruit|talent|founder|cto|ceo|chief|head|engineering|vp|hiring|hr\b", sn):
                sc += 2
            if sc > best_score and sc >= 5:
                best_score, best = sc, it
        if best:
            best["hitMonthlyLimit"] = saw_limit
            return {"found": best}
    return {"notFound": True, "hitMonthlyLimit": saw_limit}


def connect_on_profile(profile_url: str, tab_id: str, filter_url: str) -> Tuple[str, str, Dict[str, Any]]:
    url = profile_url.rstrip("/") + "/"
    slug = url.rstrip("/").split("/")[-1].lower()
    if set_tab_url(url, filter_url=filter_url, tab_id=tab_id) != "OK":
        return "SECURITY_GATE", "NO_CHROME_TAB", {}

    prof = None
    for _ in range(18):
        time.sleep(0.5)
        prof = run_js_on_tab(f"""
        const cur = window.location.href;
        if (/login|authwall|checkpoint|challenge/i.test(cur)) return {{gate: cur}};
        if (cur.includes("/404")) return {{notFound: true}};
        if (!cur.toLowerCase().includes({json.dumps(slug[:12])})) return {{loading: true, cur}};
        const bodyTxt = (document.body?.innerText || "");
        if (bodyTxt.includes("This page doesn’t exist") || bodyTxt.includes("Page not found") || bodyTxt.includes("Profile unavailable")) {{
            return {{notFound: true}};
        }}
        const topSec = document.querySelector("main section") || document.querySelector("main") || document.body;
        const topTxt = (topSec?.innerText || "");
        if (topTxt.length < 40) return {{loading: true, cur}};
        const isFirst = /\\b1st\\b/.test(topTxt.slice(0, 500));
        const hasPendingBtn = Array.from(topSec.querySelectorAll("button, a")).some(b => b.offsetWidth > 0 && /^pending$/i.test((b.innerText||"").trim()));
        const directConn = Array.from(topSec.querySelectorAll("button, a")).find(b => b.offsetWidth > 0 && /^connect$/i.test((b.innerText||"").trim()));
        const moreBtn = Array.from(topSec.querySelectorAll("button")).find(b => b.offsetWidth > 0 && (/^more/i.test((b.getAttribute("aria-label") || "").trim()) || (b.innerText||"").trim() === "More"));
        const lines = topTxt.split("\\n").map(s => s.trim()).filter(Boolean);
        return {{
            loading: false,
            isFirst,
            hasPendingBtn,
            hasDirectConn: !!directConn,
            hasMore: !!moreBtn,
            name: lines[0] || "",
            headline: lines.slice(1, 4).join(" | ").slice(0, 120)
        }};
        """, filter_url=filter_url, tab_id=tab_id)
        if isinstance(prof, dict) and not prof.get("loading"):
            break

    if not isinstance(prof, dict) or prof.get("loading"):
        return "PROFILE_TIMEOUT", str(prof), {}
    if prof.get("gate"):
        return "SECURITY_GATE", prof["gate"], prof
    if prof.get("notFound"):
        return "PROFILE_NOT_FOUND", "", prof
    if prof.get("isFirst"):
        return "ALREADY_1ST_DEGREE", "Already 1st-degree connection", prof
    if prof.get("hasPendingBtn"):
        return "ALREADY_PENDING", "Pending button visible", prof

    if prof.get("hasDirectConn"):
        time.sleep(1.5)
        run_js_on_tab("""
        const topSec = document.querySelector("main section") || document.querySelector("main") || document.body;
        const b = Array.from(topSec.querySelectorAll("button, a")).find(x => x.offsetWidth > 0 && /^connect$/i.test((x.innerText||"").trim()));
        if (b) b.click();
        """, filter_url=filter_url, tab_id=tab_id)
        time.sleep(1.5)
    elif prof.get("hasMore"):
        time.sleep(1.8)
        menu_res = None
        for _ in range(2):
            run_js_on_tab("""
            const topSec = document.querySelector("main section") || document.querySelector("main") || document.body;
            const m = Array.from(topSec.querySelectorAll("button")).find(b => b.offsetWidth > 0 && (/^more/i.test((b.getAttribute("aria-label") || "").trim()) || (b.innerText||"").trim() === "More"));
            if (m) { m.scrollIntoView({block: "center"}); m.click(); }
            """, filter_url=filter_url, tab_id=tab_id)
            for _ in range(5):
                time.sleep(0.5)
                menu_res = run_js_on_tab("""
                const items = Array.from(document.querySelectorAll("[role='menuitem'], .artdeco-dropdown__item, [role='menu'] a, [role='menu'] button")).filter(e => e.offsetWidth > 0);
                if (items.length === 0) return {waiting: true};
                const texts = items.map(e => (e.innerText||"").trim());
                const pend = items.find(e => /^pending$/i.test((e.innerText||"").trim()));
                if (pend) return {status: "PENDING", texts};
                const conn = items.find(e => /^connect$/i.test((e.innerText||"").trim()));
                if (conn) { conn.click(); return {status: "CLICKED_CONNECT", texts}; }
                return {status: "NO_CONNECT_IN_MORE", texts};
                """, filter_url=filter_url, tab_id=tab_id)
                if isinstance(menu_res, dict) and not menu_res.get("waiting"):
                    break
            if isinstance(menu_res, dict) and not menu_res.get("waiting"):
                break
            time.sleep(0.8)

        if not isinstance(menu_res, dict) or menu_res.get("waiting"):
            return "NO_CONNECT_BTN", f"Menu timeout: {menu_res}", prof
        if menu_res.get("status") == "PENDING":
            return "ALREADY_PENDING", "Pending in More menu", prof
        if menu_res.get("status") != "CLICKED_CONNECT":
            return "NO_CONNECT_BTN", str(menu_res.get("texts")), prof
        time.sleep(1.2)
    else:
        return "NO_CONNECT_BTN", "No Connect or More button", prof

    modal_res = None
    for _ in range(4):
        modal_res = run_js_on_tab("""
        const txt = (document.body?.innerText || "").slice(0, 900);
        if (/weekly invitation limit|reached the weekly|verify you are human|security check/i.test(txt)) {
            return {limit: true, txt: txt.slice(0, 300)};
        }
        const sendNoNote = Array.from(document.querySelectorAll("button, a")).find(x => x.offsetWidth > 0 && /send without a note/i.test((x.innerText||"").trim()));
        if (sendNoNote) { sendNoNote.click(); return {clickedSendNoNote: true}; }
        const sendNow = Array.from(document.querySelectorAll("button, a")).find(x => x.offsetWidth > 0 && /^send now$/i.test((x.innerText||"").trim()));
        if (sendNow) { sendNow.click(); return {clickedSendNow: true}; }
        return {noModal: true};
        """, filter_url=filter_url, tab_id=tab_id)
        if isinstance(modal_res, dict) and (modal_res.get("limit") or modal_res.get("clickedSendNoNote") or modal_res.get("clickedSendNow")):
            break
        time.sleep(0.4)

    if isinstance(modal_res, dict) and modal_res.get("limit"):
        return "WEEKLY_LIMIT_REACHED", modal_res.get("txt", ""), prof

    time.sleep(1.4)
    gate, reason = check_gate(tab_id, filter_url)
    if gate:
        return "WEEKLY_LIMIT_REACHED" if "LIMIT" in reason else "SECURITY_GATE", reason, prof

    if isinstance(modal_res, dict) and (modal_res.get("clickedSendNoNote") or modal_res.get("clickedSendNow")):
        return "INVITE_SENT_NO_NOTE", "Sent without a note", prof
    return "CONNECT_CLICKED_UNVERIFIED", str(modal_res), prof


def run_connections(
    profile_path: Optional[str] = None,
    targets_json: Optional[str] = None,
    limit: Optional[int] = None,
    search_delay_min: Optional[float] = None,
    search_delay_max: Optional[float] = None,
    send: bool = False,
) -> Dict[str, int]:
    profile = load_profile(profile_path)
    paths = profile["_resolved_paths"]
    rates = profile.get("rate_limits", {})
    filter_url = profile.get("browser", {}).get("chrome_url_filter") or "linkedin.com"

    src_json = resolve_path(targets_json, base_dir=profile["_base_dir"]) if targets_json else paths["contract_founding_json"]
    with open(src_json, "r", encoding="utf-8") as f:
        recs = json.load(f)

    done = load_done_companies(paths["connects_log_jsonl"])
    max_proc = limit if limit is not None else len(recs)
    s_min = search_delay_min if search_delay_min is not None else float(rates.get("search_delay_min_sec", 28.0))
    s_max = search_delay_max if search_delay_max is not None else float(rates.get("search_delay_max_sec", 34.0))
    inv_min = float(rates.get("invite_delay_min_sec", 4.5))
    inv_max = float(rates.get("invite_delay_max_sec", 6.8))
    pause_every = int(rates.get("invite_batch_pause_every", 12))
    pause_extra = float(rates.get("invite_batch_pause_extra_sec", 8.0))

    if not send:
        pending = [r for r in recs if r["company"].lower() not in done and r.get("connection_status") != "HAS_1ST_DEGREE_CONNECTION"]
        print(f"[DRY-RUN] Loaded {len(recs)} companies from {src_json}. Pending invites: {len(pending)}. Search delay: {s_min}-{s_max}s")
        return {"total": len(recs), "pending": len(pending), "processed": 0}

    tab_id = find_or_open_tab(filter_url=filter_url)
    if not tab_id:
        raise RuntimeError("Could not find or open a LinkedIn Chrome tab (macOS Chrome required).")

    search_limited = False
    processed = 0
    for r in recs:
        if processed >= max_proc:
            break
        ck = r["company"].lower()
        if ck in done or r.get("connection_status") == "HAS_1ST_DEGREE_CONNECTION":
            continue

        cand_urls = [c["linkedin"] for c in r.get("contacts", []) if c.get("linkedin")]
        named_hint = next((c["name"] for c in r.get("contacts", []) if c.get("name")), "")
        if not cand_urls and search_limited and not named_hint:
            continue

        chosen_contact = next((c for c in r.get("contacts", []) if c.get("linkedin")), {})
        contact_name = chosen_contact.get("name", "") or named_hint
        contact_role = chosen_contact.get("role", "Founder / Recruiter")

        if not cand_urls:
            sr = find_recruiter_on_linkedin(r, tab_id, filter_url, s_min, s_max, search_limited=search_limited)
            if sr.get("hitMonthlyLimit"):
                search_limited = True
            if sr.get("gate"):
                print(f"[HALT] Security gate during search: {sr['gate']}")
                break
            if sr.get("found"):
                f_hit = sr["found"]
                cand_urls = [f_hit["profile_url"]]
                contact_name = f_hit.get("name", "")
                contact_role = f_hit.get("snippet", "")[:80]
                r.setdefault("contacts", []).insert(0, {"name": contact_name, "role": contact_role, "linkedin": f_hit["profile_url"]})
            else:
                log_rec = {
                    "idx": r["idx"], "company": r["company"], "category": r["category"],
                    "contact_name": contact_name, "contact_role": contact_role, "profile_url": "",
                    "status": "NO_RECRUITER_FOUND", "detail": "monthly_search_limit" if search_limited else "",
                    "timestamp": datetime.now().isoformat(timespec="seconds"),
                }
                append_log(paths["connects_log_jsonl"], paths["connects_log_csv"], log_rec)
                r["outreach_status"] = "NO_RECRUITER_FOUND"
                done[ck] = log_rec
                processed += 1
                continue

        final_status, final_detail, used_url = "", "", ""
        for purl in cand_urls[:2]:
            used_url = purl
            st, det, prof = connect_on_profile(purl, tab_id, filter_url)
            final_status, final_detail = st, det
            if prof and prof.get("name"):
                contact_name = prof["name"]
            if st != "PROFILE_NOT_FOUND":
                break

        log_rec = {
            "idx": r["idx"], "company": r["company"], "category": r["category"],
            "contact_name": contact_name, "contact_role": contact_role, "profile_url": used_url,
            "status": final_status, "detail": final_detail, "timestamp": datetime.now().isoformat(timespec="seconds"),
        }
        append_log(paths["connects_log_jsonl"], paths["connects_log_csv"], log_rec)
        if final_status in ("SECURITY_GATE", "WEEKLY_LIMIT_REACHED"):
            print(f"[HALT] Stopping immediately on {final_status}.")
            break

        r["outreach_status"] = final_status
        done[ck] = log_rec
        processed += 1
        with open(src_json, "w", encoding="utf-8") as jf:
            json.dump(recs, jf, indent=2, ensure_ascii=False)

        if final_status.startswith("INVITE_SENT"):
            wait_s = random.uniform(inv_min, inv_max)
            if pause_every > 0 and processed % pause_every == 0:
                wait_s += pause_extra
            time.sleep(wait_s)
        else:
            time.sleep(1.5)

    return {"total": len(recs), "processed": processed}


def main():
    parser = argparse.ArgumentParser(description="Find company founders/recruiters and send LinkedIn connection requests.")
    parser.add_argument("--profile", default=None, help="Path to candidate_profile.json")
    parser.add_argument("--targets-json", default=None, help="Path to contract_founding_referrals.json")
    parser.add_argument("--limit", type=int, default=None, help="Max companies to process")
    parser.add_argument("--search-delay-min", type=float, default=None, help="Minimum delay in seconds before LinkedIn searches")
    parser.add_argument("--search-delay-max", type=float, default=None, help="Maximum delay in seconds before LinkedIn searches")
    parser.add_argument("--send", action="store_true", help="Actually execute searches and send invites (default: dry-run)")
    args = parser.parse_args()
    run_connections(
        args.profile, args.targets_json, args.limit,
        search_delay_min=args.search_delay_min, search_delay_max=args.search_delay_max, send=args.send,
    )


if __name__ == "__main__":
    main()
