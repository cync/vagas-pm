"""Fontes agregadoras de vagas remotas.

    python -m unittest discover tests
"""
import json
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from datetime import date
from pathlib import Path
from unittest import mock

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))
import search_and_generate as s  # noqa: E402
from link_checker import is_specific_job_url  # noqa: E402


class HimalayasTest(unittest.TestCase):
    def test_country_list_decides_who_can_apply(self):
        def item(n, countries):
            return {"companyName": "Acme", "title": "Product Manager", "locationRestrictions": countries,
                    "applicationLink": f"https://himalayas.app/companies/acme/jobs/product-manager-{n}?utm_source=api"}
        page = {"jobs": [item(1, ["Brazil"]), item(2, []), item(3, ["Canada"])]}
        with mock.patch.object(s, "_get_json", lambda url: page if url.endswith("page=1") else {"jobs": []}):
            jobs = s._fetch_himalayas({"url": "https://himalayas.app/jobs/api/search?q=pm"})
        self.assertEqual([s._accept_latam_remote_pm_job(j) for j in jobs], [True, True, False])
        self.assertTrue(all(is_specific_job_url(j["url"]) for j in jobs))


class GetOnBoardTest(unittest.TestCase):
    def test_only_fully_remote_jobs(self):
        def item(mode):
            return {"attributes": {"title": "Product Manager", "remote_modality": mode, "countries": ["Remote"],
                                   "company": {"data": {"attributes": {"name": "Acme"}}}},
                    "links": {"public_url": f"https://www.getonbrd.com/jobs/product-manager-acme-{mode}"}}
        data = {"data": [item("fully_remote"), item("remote_local"), item("hybrid")]}
        with mock.patch.object(s, "_get_json", lambda url: data):
            [job] = s._fetch_getonbrd({"url": "x"})
        self.assertEqual(job["company"], "Acme")
        self.assertTrue(s._accept_latam_remote_pm_job(job))

    def test_redirected_job_url_is_still_a_job(self):
        self.assertTrue(is_specific_job_url("https://www.getonbrd.com/jobs/innovation-agile/product-manager-acme"))


class MarkdownTest(unittest.TestCase):
    def test_every_source_is_written_down(self):
        names = [s._source_display_name({"ats": ats}) for ats in s.FETCHERS]
        md = s.generate_markdown(
            [{"company": "Acme", "role": "Product Manager", "ats": name, "url": f"https://x.test/{n}"}
             for n, name in enumerate(names)], 0)
        self.assertEqual(md.count("| **Acme** |"), len(names))


class CrossSourceTest(unittest.TestCase):
    OWN = "https://jobs.lever.co/acme/aaaaaaaa-bbbb-cccc-dddd-000000000001"
    AGG = "https://himalayas.app/companies/acme/jobs/product-manager-1"

    def test_same_run_keeps_the_company_link(self):
        long_list = " | ".join(["Brazil", "Argentina", "Colombia", "Uruguay", "Paraguay"])
        [job] = s.merge_same_role([
            s._job("Acme", "Product Manager", self.AGG, "Himalayas", location=long_list),
            s._job("acme", "Product Manager", self.OWN, "Lever", location="Brazil"),
        ])
        self.assertEqual((job["url"], job["role"]), (self.OWN, "Product Manager"))

    def test_later_runs_do_not_duplicate_the_card(self):
        with tempfile.TemporaryDirectory() as tmp:
            site = Path(tmp)
            for name in ("generate_site.py", "link_checker.py"):
                shutil.copy(REPO / name, site / name)
            (site / "vagas").mkdir()
            for day, ats, company, url in [("01", "Himalayas", "Acme", self.AGG), ("02", "Lever", "acme", self.OWN)]:
                (site / "vagas" / f"vagas_pm_2026-12-{day}.md").write_text(
                    f"## NOVAS VAGAS\n\n### X {ats}\n\n| **{company}** | Product Manager | [Ver vaga]({url}) |\n",
                    encoding="utf-8")
            (site / "broken_links.json").write_text(json.dumps({
                "ok": [self.OWN, self.AGG],
                "checked_at": {self.OWN: date.today().isoformat(), self.AGG: date.today().isoformat()},
                "meta": {"validation_policy_version": 2},
            }), encoding="utf-8")
            subprocess.run([sys.executable, str(site / "generate_site.py")], check=True, capture_output=True)
            page = (site / "index.html").read_text(encoding="utf-8")
        [card] = json.loads(re.search(r"const ALL_JOBS\s*= (.*);\n", page).group(1))
        self.assertEqual(card["url"], self.OWN)


if __name__ == "__main__":
    unittest.main()
