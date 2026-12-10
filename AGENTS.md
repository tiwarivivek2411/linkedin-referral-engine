# Repository Engineering Guidelines (`linkedin-referral-engine`)

All contributors and AI assistants modifying this repository must follow these rules:

1. **Zero Hardcoded Personal Data:**
   - Never hardcode candidate names, emails, phones, LinkedIn/GitHub URLs, resume file paths, company names, Chrome tab/window IDs, or machine-specific directories inside Python source files.
   - Drive every workflow from `candidate_profile.json` via `config_loader.load_profile()`, and document any new config keys in `candidate_profile.example.json` and `README.md`.

2. **Modular Single-Purpose Architecture:**
   - Reuse `chrome_bridge.py`, `company_registry.py`, `config_loader.py`, and existing parsers instead of duplicating Chrome/ATS/parsing logic.
   - Keep automation scripts safe-by-default (`--dry-run` unless `--send` is explicitly passed) and preserve strict rate-limit and security-gate halts.

3. **Verification & Git Hygiene:**
   - Never commit `candidate_profile.json`, `data/`, `output/`, `*.csv`, `*.jsonl`, `*.pdf`, or cookies.
   - Always add/update unit tests in `tests/` and run `python3 -m py_compile` + `python3 -m unittest discover -s tests -v` before committing.
