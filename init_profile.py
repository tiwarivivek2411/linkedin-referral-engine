"""Bootstrap `candidate_profile.json` from a resume file (.tex, .txt, .md, or .pdf).

Usage:
    python3 init_profile.py --resume path/to/resume.tex --out candidate_profile.json
"""

import argparse
import json
import os
import re
import shutil
import subprocess
from typing import Any, Dict, List


COMMON_SKILLS = [
    "Java", "Python", "Go", "Golang", "Node.js", "TypeScript", "JavaScript", "C++", "Rust", "SQL",
    "Spring Boot", "Dropwizard", "Django", "FastAPI", "React", "Next.js",
    "Kafka", "Apache Kafka", "SQS", "EventBridge", "RabbitMQ",
    "PostgreSQL", "MySQL", "MongoDB", "DynamoDB", "Redis", "Elasticsearch",
    "Kubernetes", "Docker", "AWS", "GCP", "Azure", "Terraform", "CI/CD",
    "Microservices", "Distributed Systems", "REST API", "GraphQL",
]


def read_resume_text(path: str) -> str:
    ext = os.path.splitext(path)[1].lower()
    if ext == ".pdf":
        pdftotext = shutil.which("pdftotext")
        if pdftotext:
            proc = subprocess.run([pdftotext, path, "-"], capture_output=True, text=True, check=False)
            if proc.returncode == 0 and proc.stdout.strip():
                return proc.stdout
        try:
            import pypdf  # type: ignore

            reader = pypdf.PdfReader(path)
            return "\n".join(page.extract_text() or "" for page in reader.pages)
        except Exception as exc:
            raise RuntimeError(
                f"Could not extract text from PDF '{path}'. Install 'pdftotext' or 'pypdf', "
                f"or pass a .tex/.txt/.md resume file instead. ({exc})"
            )

    with open(path, "r", encoding="utf-8", errors="ignore") as f:
        text = f.read()

    if ext == ".tex":
        # Strip LaTeX commands while keeping text inside braces
        text = re.sub(r"%.*", "", text)
        text = re.sub(r"\\href\{([^}]*)\}\{([^}]*)\}", r"\2 (\1)", text)
        text = re.sub(r"\\(?:textbf|textit|bf|it|emph)\{([^}]*)\}", r"\1", text)
        text = re.sub(r"\{\\(?:bf|it|em|sc|tt)\s+([^}]*)\}", r"\1", text)
        text = re.sub(r"\\(?:name)\{([^}]*)\}", r"NAME: \1\n", text)
        text = re.sub(r"\\\\", "\n", text)
        text = re.sub(r"\\[a-zA-Z]+\*?(?:\[[^\]]*\])?", " ", text)
        text = text.replace("{", " ").replace("}", " ")
        text = re.sub(r"\s+([,.;:])", r"\1", text)
    return text


def parse_resume_to_profile(text: str, base_example_path: str) -> Dict[str, Any]:
    with open(base_example_path, "r", encoding="utf-8") as f:
        profile = json.load(f)

    clean_lines = [re.sub(r"\s+", " ", line).strip() for line in text.splitlines()]
    clean_lines = [line for line in clean_lines if line]
    full_text = "\n".join(clean_lines)

    # Extract contact info
    email_m = re.search(r"[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}", full_text)
    phone_m = re.search(r"(\+?\d[\d\s\-]{8,15}\d)", full_text)
    li_m = re.search(r"(https?://(?:www\.)?linkedin\.com/in/[A-Za-z0-9\-_%]+/?|linkedin\.com/in/[A-Za-z0-9\-_%]+/?)", full_text, re.I)
    li_short_m = re.search(r"\blinkedin/([A-Za-z0-9\-_%]{3,})", full_text, re.I) if not li_m else None
    gh_m = re.search(r"(https?://(?:www\.)?github\.com/[A-Za-z0-9\-_]+/?|github\.com/[A-Za-z0-9\-_]+/?)", full_text, re.I)
    gh_short_m = re.search(r"\bgithub/([A-Za-z0-9\-_]{2,})", full_text, re.I) if not gh_m else None

    name = ""
    for line in clean_lines[:10]:
        if line.startswith("NAME:"):
            name = line.replace("NAME:", "").strip()
            break
    if not name:
        for line in clean_lines[:5]:
            if "@" not in line and "linkedin" not in line.lower() and 2 <= len(line.split()) <= 4:
                if not re.search(r"\d{4}", line):
                    name = line
                    break

    # Extract skills matched against COMMON_SKILLS
    found_skills: List[str] = []
    for sk in COMMON_SKILLS:
        if re.search(r"(?i)(?:^|[^A-Za-z0-9])" + re.escape(sk) + r"(?:[^A-Za-z0-9]|$)", full_text):
            if sk not in found_skills:
                found_skills.append(sk)

    # Extract degree line heuristic
    degree = ""
    for line in clean_lines:
        if re.search(r"\b(B\.?E\.?|B\.?Tech|B\.?S\.?|M\.?S\.?|M\.?Tech|Bachelor|Master|University|Institute of Technology|BITS|IIT|NIT)\b", line, re.I):
            if len(line) < 120:
                degree = line
                break

    cand = profile["candidate"]
    cand["name"] = name or "Your Full Name"
    cand["email"] = email_m.group(0) if email_m else "you@example.com"
    cand["phone"] = phone_m.group(1).strip() if phone_m else ""
    if li_m:
        li_u = li_m.group(1)
        cand["linkedin_url"] = li_u if li_u.startswith("http") else f"https://www.{li_u}"
    elif li_short_m:
        cand["linkedin_url"] = f"https://www.linkedin.com/in/{li_short_m.group(1)}/"
    else:
        cand["linkedin_url"] = "https://www.linkedin.com/in/your-profile/"
    if gh_m:
        gh_u = gh_m.group(1)
        cand["github_url"] = gh_u if gh_u.startswith("http") else f"https://{gh_u}"
    elif gh_short_m:
        cand["github_url"] = f"https://github.com/{gh_short_m.group(1)}"
    else:
        cand["github_url"] = ""
    if degree:
        cand["degree"] = degree
        cand["headline"] = f"{degree} | Backend & Software Engineer"
    if found_skills:
        cand["skills"] = found_skills

    top_skills = ", ".join((found_skills or ["Backend", "Distributed Systems"])[:6])
    cand["past_companies"] = []
    cand["resume_summary"] = (
        f"I have hands-on software engineering experience building scalable backend services and APIs "
        f"with {top_skills}. Please check my attached/linked resume for full project and experience details."
    )
    cand["resume_path"] = ""

    # Clear example-specific alumni & exclusions so new user fills their own
    profile["targeting"]["excluded_companies"] = []
    profile["networking"]["alumni_schools"] = []
    profile["networking"]["alumni_companies"] = []
    profile["networking"]["company_aliases"] = {}
    profile["networking"]["extra_sweep_keywords"] = []

    return profile


def main():
    parser = argparse.ArgumentParser(description="Create candidate_profile.json from a resume file.")
    parser.add_argument("--resume", required=True, help="Path to resume (.tex, .txt, .md, or .pdf)")
    parser.add_argument("--out", default="candidate_profile.json", help="Output profile JSON path")
    parser.add_argument("--force", action="store_true", help="Overwrite existing output file")
    args = parser.parse_args()

    if os.path.exists(args.out) and not args.force:
        raise SystemExit(f"Refusing to overwrite existing {args.out}. Pass --force to overwrite.")

    base_dir = os.path.dirname(os.path.abspath(__file__))
    example_path = os.path.join(base_dir, "candidate_profile.example.json")
    text = read_resume_text(args.resume)
    profile = parse_resume_to_profile(text, example_path)
    profile["candidate"]["resume_path"] = os.path.abspath(args.resume)

    out_dir = os.path.dirname(os.path.abspath(args.out))
    if out_dir:
        os.makedirs(out_dir, exist_ok=True)
    with open(args.out, "w", encoding="utf-8") as f:
        json.dump(profile, f, indent=2, ensure_ascii=False)

    print(f"Created {args.out} from {args.resume}.")
    print("Next step: Review and customize 'targeting.target_locations', 'targeting.excluded_companies',")
    print("'candidate.experience_years', 'candidate.resume_summary', and 'networking.alumni_schools' / 'alumni_companies'.")


if __name__ == "__main__":
    main()
