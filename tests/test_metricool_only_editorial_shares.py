"""Regression tests for Metricool-only Racing Culture article promotion."""
import ast
import unittest
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]

def module(path):
    return ast.parse((ROOT / path).read_text())

class EditorialSocialPolicyTest(unittest.TestCase):
    def setUp(self):
        self.worker = module("services/social_publish_worker.py")
        funcs = [n for n in self.worker.body
                 if isinstance(n, ast.FunctionDef) and n.name == "_automatic_article_share"]
        self.assertEqual(len(funcs), 1, "Missing structural gate for queued automatic article shares")
        ns = {"FirstPartyEvent": "first-party", "DailyCampaign": "daily"}
        exec(compile(ast.Module(body=funcs, type_ignores=[]), "<gate>", "exec"), ns)
        self.gate = ns["_automatic_article_share"]

    def test_automated_blog_event_and_daily_campaign_are_held(self):
        matters = {("first-party", 4): SimpleNamespace(event_type="blog_publish"),
                   ("daily", 6): SimpleNamespace(topic_type="blog_publish")}
        db = SimpleNamespace(get=lambda model, key: matters.get((model, key)))
        for source in ("firstparty:4", "dailycampaign:6"):
            with self.subTest(source=source):
                self.assertTrue(self.gate(db, SimpleNamespace(source=source, body="Custom AI copy")))

    def test_legacy_caption_and_unrelated_content(self):
        matters = {("first-party", 8): SimpleNamespace(event_type="shopify_product")}
        db = SimpleNamespace(get=lambda model, key: matters.get((model, key)))
        body = "New on Pitmark: A race story\nRead it here: https://pitmarkracing.com/blogs/racing-culture/story"
        for source, expected in (("firstparty:7", True), ("firstparty:8", False),
                                 ("firstparty:not-a-number", True), ("control_center:manual", False),
                                 ("intelligence:7", False), ("firstparty:90", True)):
            with self.subTest(source=source):
                self.assertEqual(self.gate(db, SimpleNamespace(source=source, body=body)), expected)
        self.assertFalse(self.gate(db, SimpleNamespace(source="firstparty:98", body="A PRT update.")))

    def test_worker_checks_gate_before_any_publisher(self):
        fn = next(n for n in self.worker.body if isinstance(n, ast.FunctionDef) and n.name == "publish_due_posts")
        calls = {n.func.id:n.lineno for n in ast.walk(fn)
                 if isinstance(n, ast.Call) and isinstance(n.func, ast.Name)}
        for target in ("publish_facebook_post", "publish_instagram_post", "publish_x_post"):
            self.assertLess(calls["_automatic_article_share"], calls[target])

    def test_no_new_editorial_campaigns_are_auto_selected(self):
        self.assertFalse(any(isinstance(n, ast.Name) and n.id == "scan_blogs"
                             for n in ast.walk(module("services/first_party_autopilot.py"))))
        elig = next(n for n in module("services/social_daily_campaign.py").body if isinstance(n, ast.Assign)
                    and any(isinstance(t, ast.Name) and t.id == "ELIGIBLE_EVENT_TYPES" for t in n.targets))
        self.assertNotIn("blog_publish", ast.literal_eval(elig.value))
        self.assertIn("prt_release", ast.literal_eval(elig.value))

if __name__ == "__main__":
    unittest.main()
