import json
import os
import sys
import tempfile
import unittest

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

import config_loader
import collect_contract_founding
import extract_connections
import fetch_live_jobs
import generate_referrals
import generate_wave2_targets
import init_profile
import send_connections
import send_referrals


class TestLinkedinReferralEngine(unittest.TestCase):
    def setUp(self):
        self.example_profile_path = os.path.join(REPO_ROOT, "candidate_profile.example.json")
        self.profile = config_loader.load_profile(self.example_profile_path)

    def test_load_profile_merges_defaults(self):
        self.assertEqual(self.profile["candidate"]["name"], "Alex Rivera")
        self.assertIn("amazon", self.profile["networking"]["company_aliases"])
        self.assertIn("acme", self.profile["networking"]["company_aliases"])
        self.assertTrue(os.path.isabs(self.profile["_resolved_paths"]["output_md"]))

    def test_parse_current_company_strips_ex_clauses(self):
        aliases = self.profile["networking"]["company_aliases"]
        skip = set(self.profile["networking"]["step2_skip_tokens"])
        self.assertEqual(
            generate_referrals.parse_current_company("AI @DevRev | Ex-SDE Intern @Amazon | State University", aliases, skip),
            "DevRev",
        )
        self.assertEqual(
            generate_referrals.parse_current_company("Exploring Opportunities | Ex-Stripe | Ex-Databricks", aliases, skip),
            "",
        )
        self.assertEqual(
            generate_referrals.parse_current_company("SDE-2 @ Walmart Global Tech | Ex-PayPal", aliases, skip),
            "Walmart",
        )
        self.assertEqual(
            generate_referrals.parse_current_company("15K+ @LinkedIn | Backend Engineer @ Stripe", aliases, skip),
            "Stripe",
        )

    def test_job_scoring_and_location_filtering(self):
        targeting = self.profile["targeting"]
        self.assertGreater(
            fetch_live_jobs.score_job_fit("Senior Software Engineer - Backend", "San Francisco, CA", targeting),
            0,
        )
        self.assertGreater(
            fetch_live_jobs.score_job_fit("Software Engineer II", "Remote", targeting),
            0,
        )
        # Excluded location
        self.assertLess(
            fetch_live_jobs.score_job_fit("Senior Software Engineer - Backend", "Bengaluru, India", targeting),
            0,
        )
        # Excluded seniority / title
        self.assertLess(
            fetch_live_jobs.score_job_fit("Engineering Manager - Backend", "San Francisco, CA", targeting),
            0,
        )
        self.assertLess(
            fetch_live_jobs.score_job_fit("Software Engineering Intern", "Seattle, WA", targeting),
            0,
        )
        # Exceeds max_years_required (6)
        self.assertLess(
            fetch_live_jobs.score_job_fit("Software Engineer (8+ years)", "Seattle, WA", targeting),
            0,
        )

    def test_ats_parsers_including_smartrecruiters(self):
        targeting = self.profile["targeting"]
        gh = fetch_live_jobs.parse_greenhouse_jobs(
            "Databricks",
            "databricks",
            {"jobs": [{"id": 123, "title": "Backend Software Engineer", "location": {"name": "San Francisco, CA"}, "absolute_url": "https://example.com/123"}]},
            targeting,
            "2026-12-10",
        )
        self.assertEqual(len(gh), 1)
        self.assertEqual(gh[0]["job_id"], "Greenhouse ID: 123")

        lv = fetch_live_jobs.parse_lever_jobs(
            "HighLevel",
            "gohighlevel",
            [{"id": "abcdef12-0000", "text": "SDE II Backend", "categories": {"location": "Remote"}, "hostedUrl": "https://jobs.lever.co/x"}],
            targeting,
            "2026-12-10",
        )
        self.assertEqual(len(lv), 1)

        ash = fetch_live_jobs.parse_ashby_jobs(
            "Lambda AI",
            "lambda",
            {"jobs": [{"id": "9999aaaa-1111", "title": "Platform Engineer", "location": "San Francisco", "isRemote": True, "jobUrl": "https://jobs.ashbyhq.com/x"}]},
            targeting,
            "2026-12-10",
        )
        self.assertEqual(len(ash), 1)
        self.assertIn("Remote", ash[0]["location"])

        sr = fetch_live_jobs.parse_smartrecruiters_jobs(
            "Visa",
            "Visa",
            {"content": [{"id": "sr-555", "name": "Senior Backend Engineer", "location": {"city": "Austin", "region": "TX", "country": "US", "remote": False}}]},
            targeting,
            "2026-12-10",
        )
        self.assertEqual(len(sr), 1)
        self.assertEqual(sr[0]["job_url"], "https://jobs.smartrecruiters.com/Visa/sr-555")

    def test_import_linkedin_csv_with_notes_header(self):
        csv_content = (
            "Notes:\n"
            '"When exporting your connections..."\n\n'
            "First Name,Last Name,URL,Email Address,Company,Position,Connected On\n"
            "Jane,Doe,https://www.linkedin.com/in/jane-doe-123/,,Stripe,Senior Software Engineer,01 Dec 2026\n"
        )
        with tempfile.NamedTemporaryFile("w", suffix=".csv", delete=False, encoding="utf-8") as tmp:
            tmp.write(csv_content)
            tmp_path = tmp.name
        try:
            existing = {}
            added = extract_connections.import_linkedin_csv(tmp_path, existing)
            self.assertEqual(added, 1)
            rec = existing["https://www.linkedin.com/in/jane-doe-123"]
            self.assertEqual(rec["name"], "Jane Doe")
            self.assertEqual(rec["company"], "Stripe")
            self.assertEqual(rec["headline"], "Senior Software Engineer @ Stripe")
        finally:
            os.remove(tmp_path)

    def test_end_to_end_generation_and_multi_vs_single_job_drafts(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            prof = json.loads(json.dumps(self.profile))
            prof["_resolved_paths"] = {
                "connections_file": os.path.join(REPO_ROOT, "examples", "sample_connections.json"),
                "live_jobs_file": os.path.join(REPO_ROOT, "examples", "sample_live_jobs.json"),
                "applied_tracker_csv": "",
                "output_md": os.path.join(tmpdir, "out.md"),
                "output_txt": os.path.join(tmpdir, "out.txt"),
            }
            stats = generate_referrals.run_generation(prof)
            # Acme Cloud excluded; Taylor Brooks has Ex-only headline -> 4 targets (Jordan, Maya at Databricks; Priya, Sam at Stripe)
            self.assertEqual(stats["company_count"], 2)
            self.assertEqual(stats["draft_count"], 4)
            with open(stats["output_md"], "r", encoding="utf-8") as f:
                md = f.read()
            self.assertNotIn("## Acme Cloud", md)
            self.assertIn("State University Alumni Network", md)
            self.assertIn("Ex-Nimbus Payments Network", md)
            # Databricks has 2 jobs -> plural; Stripe has 1 job -> singular
            self.assertIn("one of these roles", md)
            self.assertIn("for this role (or connecting", md)
            self.assertIn("congrats on your stint at Stripe", md)

    def test_init_profile_from_tex_resume(self):
        tex = r"""
        \name{Taylor Morgan}
        \address{taylor@example.com \\ linkedin.com/in/taylormorgan \\ github.com/taylormorgan}
        \begin{rSection}{Education}
        {\bf B.S., Computer Science}, Example Institute of Technology [2018 -- 2022]
        \end{rSection}
        \begin{rSection}{Skills}
        Python, Go, Kafka, Kubernetes, PostgreSQL, AWS
        \end{rSection}
        """
        with tempfile.NamedTemporaryFile("w", suffix=".tex", delete=False, encoding="utf-8") as tmp:
            tmp.write(tex)
            tex_path = tmp.name
        try:
            text = init_profile.read_resume_text(tex_path)
            parsed = init_profile.parse_resume_to_profile(text, self.example_profile_path)
            self.assertEqual(parsed["candidate"]["name"], "Taylor Morgan")
            self.assertEqual(parsed["candidate"]["email"], "taylor@example.com")
            self.assertIn("B.S., Computer Science, Example Institute of Technology", parsed["candidate"]["degree"])
            self.assertIn("Python", parsed["candidate"]["skills"])
            self.assertIn("Kafka", parsed["candidate"]["skills"])
            self.assertEqual(parsed["targeting"]["excluded_companies"], [])
        finally:
            os.remove(tex_path)

    def test_init_profile_short_social_handles_and_geo_urn_override(self):
        pdf_like_text = (
            "Taylor Morgan\n"
            "taylor@example.com  linkedin/taylor-morgan-123  github/taylormorgan\n"
            "B.S., Computer Science, State University [2018 - 2022]\n"
            "Skills: Java, Python, Kafka\n"
        )
        parsed = init_profile.parse_resume_to_profile(pdf_like_text, self.example_profile_path)
        self.assertEqual(parsed["candidate"]["linkedin_url"], "https://www.linkedin.com/in/taylor-morgan-123/")
        self.assertEqual(parsed["candidate"]["github_url"], "https://github.com/taylormorgan")
        # Example profile specifies US geo_urns only; loader should not pollute with India/EU defaults
        self.assertEqual(
            set(self.profile["networking"]["geo_urns"].keys()),
            {"US", "San_Francisco_Bay_Area", "Seattle", "New_York"},
        )

    def test_ex_intern_classification_and_empty_email_template_cleanup(self):
        ex_intern = {
            "name": "Morgan Lee",
            "headline": "SDE2 at Databricks | Ex Software Intern at Stripe | State University '23",
            "url": "https://www.linkedin.com/in/morgan-lee",
        }
        meta = generate_referrals.classify_connection(ex_intern, self.profile)
        self.assertFalse(meta["is_intern"])
        self.assertGreaterEqual(meta["prio"], 100)

        former_then_intern = {
            "name": "Casey Kim",
            "headline": "MTS @ Salesforce | Formerly at Quad4 | Intern @ Oracle",
            "url": "https://www.linkedin.com/in/casey-kim",
        }
        meta2 = generate_referrals.classify_connection(former_then_intern, self.profile)
        self.assertFalse(meta2["is_intern"])

        prof_no_email = json.loads(json.dumps(self.profile))
        prof_no_email["candidate"]["email"] = ""
        prof_no_email["candidate"]["github_url"] = ""
        draft = generate_referrals.generate_draft(
            ex_intern,
            "Databricks",
            [{"role": "SDE II", "job_id": "GH 1", "location": "SF", "job_url": "https://example.com/1"}],
            meta,
            prof_no_email,
        )
        self.assertNotIn("Email:  |", draft)
        self.assertNotIn("GitHub:", draft)
        self.assertIn("Email: +1-555-0100", draft)

    def test_workday_parser_url_joining(self):
        wd = fetch_live_jobs.parse_workday_jobs(
            "Salesforce",
            "https://salesforce.wd12.myworkdayjobs.com/External_Career_Site/",
            {
                "jobPostings": [
                    {
                        "title": "Software Engineering SMTS - Backend",
                        "locationsText": "San Francisco, CA",
                        "bulletFields": ["JR123456"],
                        "externalPath": "/job/SF/SMTS_JR123456",
                    }
                ]
            },
            self.profile["targeting"],
            "2026-12-10",
        )
        self.assertEqual(len(wd), 1)
        self.assertEqual(wd[0]["job_id"], "Req ID: JR123456")
        self.assertEqual(wd[0]["job_url"], "https://salesforce.wd12.myworkdayjobs.com/External_Career_Site/job/SF/SMTS_JR123456")

    def test_wave2_generation_skips_excluded_students_and_sent(self):
        with tempfile.TemporaryDirectory() as tmp:
            prof = json.loads(json.dumps(self.profile))
            prof["paths"] = {
                "connections_file": os.path.join(tmp, "connections.json"),
                "sent_log_jsonl": os.path.join(tmp, "sent.jsonl"),
                "wave2_output_md": os.path.join(tmp, "wave2.md"),
                "wave2_output_txt": os.path.join(tmp, "wave2.txt"),
            }
            prof_file = os.path.join(tmp, "profile.json")
            with open(prof_file, "w") as f:
                json.dump(prof, f)

            conns = [
                {"name": "Pat Recruiter", "headline": "Technical Recruiter @ Stripe", "profile_url": "https://www.linkedin.com/in/pat-recruiter"},
                {"name": "Excluded Emp", "headline": "Software Engineer @ Acme Cloud", "profile_url": "https://www.linkedin.com/in/ex-emp"},
                {"name": "Student User", "headline": "B.Tech Student pursuing CS", "profile_url": "https://www.linkedin.com/in/student"},
                {"name": "Already Sent", "headline": "Backend Engineer @ Uber", "profile_url": "https://www.linkedin.com/in/already-sent"},
            ]
            with open(os.path.join(tmp, "connections.json"), "w") as f:
                json.dump(conns, f)
            with open(os.path.join(tmp, "sent.jsonl"), "w") as f:
                f.write(json.dumps({"profile_url": "https://www.linkedin.com/in/already-sent", "status": "CONFIRMED_SENT"}) + "\n")

            res = generate_wave2_targets.generate_wave2(prof_file)
            self.assertEqual(res["total"], 1)
            self.assertEqual(res["stats"]["excluded_company"], 1)
            self.assertEqual(res["stats"]["student_or_jobseeker"], 1)
            self.assertEqual(res["stats"]["already_sent_or_missing_url"], 1)
            parsed = send_referrals.parse_targets_from_md(res["out_md"])
            self.assertEqual(len(parsed), 1)
            self.assertEqual(parsed[0]["name"], "Pat Recruiter")

    def test_contract_founding_hn_parser_and_drafts(self):
        comment = {
            "id": 99999,
            "text": "AcmeAI | Founding Backend Engineer | REMOTE (Worldwide) | Full-time<p>Apply: https://jobs.ashbyhq.com/acmeai/1234 founders@acme.ai",
        }
        parsed = collect_contract_founding.parse_hn_comment(comment, "HN (2026-12)", ["Remote"])
        self.assertIsNotNone(parsed)
        self.assertEqual(parsed["company"], "AcmeAI")
        self.assertEqual(parsed["category"], "Founding Engineer")
        self.assertEqual(parsed["geo_tier"], "Global Remote / Visa")

        note = collect_contract_founding.make_connect_note("AcmeAI", "Founding Backend Engineer", "Founding Engineer", self.profile, "Pat")
        self.assertLessEqual(len(note), 295)
        self.assertIn("Alex", note)

        queries = send_connections.build_search_queries("AcmeAI.ai", "Founding Engineer", named_hint="Pat Doe", search_limited=False)
        self.assertEqual(queries[0], "Pat Doe AcmeAI")
        self.assertIn("Founder", queries[1])
        self.assertEqual(float(self.profile["rate_limits"]["search_delay_min_sec"]), 28.0)


if __name__ == "__main__":
    unittest.main()
