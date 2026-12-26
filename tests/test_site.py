"""Local, plataforma, selo "nova" e alerta de vagas novas.

    python -m unittest discover tests
"""
import json
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))
import notify  # noqa: E402

TODAY = datetime.now(timezone(timedelta(hours=-3))).date()
EVIL = "<img src=x onerror=alert(1)>"


def build_site(files, locations):
    """Gera o site numa pasta temporaria e devolve (html, vagas de PM)."""
    with tempfile.TemporaryDirectory() as tmp:
        site = Path(tmp)
        for name in ("generate_site.py", "link_checker.py"):
            shutil.copy(REPO / name, site / name)
        (site / "vagas").mkdir()
        urls = []
        for day, heading, rows in files:
            lines = [f"## NOVAS VAGAS\n\n### {heading}\n"]
            for company, url in rows:
                urls.append(url)
                lines.append(f"| **{company}** | Product Manager | [Ver vaga]({url}) |")
            (site / "vagas" / f"vagas_pm_{day}.md").write_text("\n".join(lines), encoding="utf-8")
        (site / "vagas" / "locations.json").write_text(json.dumps(locations), encoding="utf-8")
        (site / "broken_links.json").write_text(json.dumps({
            "ok": urls, "checked_at": {u: date.today().isoformat() for u in urls},
            "meta": {"validation_policy_version": 2},
        }), encoding="utf-8")
        subprocess.run([sys.executable, str(site / "generate_site.py")], check=True, capture_output=True)
        page = (site / "index.html").read_text(encoding="utf-8")
    jobs = json.loads(re.search(r"const ALL_JOBS\s*= (.*);\n", page).group(1))
    return page, {j["company"]: j for j in jobs}


class SiteTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        lever = "https://jobs.lever.co/x/aaaaaaaa-bbbb-cccc-dddd-00000000000"
        ashby = "https://jobs.ashbyhq.com/x/aaaaaaaa-bbbb-cccc-dddd-000000000009"
        many = " | ".join(["Brazil", "Canada", "India", "Japan", "Kenya"])
        cls.page, cls.jobs = build_site(
            [((TODAY - timedelta(days=30)).isoformat(), "HQ", [("Old", ashby)]),
             ((TODAY - timedelta(days=1)).isoformat(), "(Quest / One Identity)",
              [("Br", lever + "1"), ("World", lever + "2"), ("Many", lever + "3"), ("Evil", lever + "4")]),
             (TODAY.isoformat(), "Lever", [])],  # busca mais recente sem nada novo
            {lever + "1": "Brazil", lever + "2": "Worldwide", lever + "3": many, lever + "4": EVIL})

    def test_location_is_shown_and_picks_the_tab(self):
        got = {n: (self.jobs[n]["place"], self.jobs[n]["region"]) for n in ("Br", "World", "Many", "Old")}
        self.assertEqual(got, {"Br": ("Brasil", "latam"), "World": ("Mundo todo", "global"),
                               "Many": ("Brasil + 4 locais", "global"), "Old": ("", "global")})

    def test_location_text_from_third_parties_stays_inert(self):
        self.assertNotIn(EVIL, self.page)
        self.assertIn("esc(j.place)", self.page)

    def test_platform_comes_from_the_link(self):
        self.assertEqual({j["ats"] for j in self.jobs.values()}, {"Ashby", "Lever"})

    def test_new_badge_lasts_two_days_even_after_an_empty_run(self):
        self.assertEqual((self.jobs["Br"]["is_latest"], self.jobs["Old"]["is_latest"]), (True, False))

    def test_unused_history_is_not_shipped(self):
        self.assertNotIn("const RUNS", self.page)


class AlertTest(unittest.TestCase):
    def test_only_cards_that_were_not_on_the_site_count(self):
        def page(path, jobs):
            path.write_text(f"const ALL_JOBS    = {json.dumps(jobs)};\nconst UIUX_JOBS   = [];\n", encoding="utf-8")
            return path
        job = lambda n: {"company": f"C{n}", "url": f"u{n}"}
        with tempfile.TemporaryDirectory() as tmp:
            before = page(Path(tmp) / "before.html", [job(1)])
            after = page(Path(tmp) / "after.html", [job(1), job(2)])
            self.assertEqual(notify.new_cards(before, after), ["C2"])
            self.assertEqual(notify.new_cards(after, after), [])


if __name__ == "__main__":
    unittest.main()
