import json
import os
import tempfile
import unittest

from send_replies import append_reply_log, load_sent_reply_keys


class TestSendReplies(unittest.TestCase):
    def test_log_and_dedup_keys(self):
        with tempfile.TemporaryDirectory() as tmp:
            log_path = os.path.join(tmp, "sent_reply_messages.jsonl")
            entry = {
                "name": "Shreyas Bapat",
                "company": "Tekion",
                "profile_url": "https://www.linkedin.com/in/shreyasbapat/",
            }
            append_reply_log(log_path, entry, "FAILED", "timeout")
            self.assertEqual(load_sent_reply_keys(log_path), set())

            append_reply_log(log_path, entry, "SENT", "ok", url="https://www.linkedin.com/messaging/thread/123/")
            keys = load_sent_reply_keys(log_path)
            self.assertIn("https://www.linkedin.com/in/shreyasbapat", keys)


if __name__ == "__main__":
    unittest.main()
