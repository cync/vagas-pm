"""Cada vaga aparece uma vez no site.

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

URL = "https://jobs.lever.co/acme/aaaaaaaa-bbbb-cccc-dddd-00000000000"


def table(*rows):
    lines = [f"| **{company}** | {role} | [Ver vaga]({url}) |" for company, role, url in rows]
    return "## NOVAS VAGAS\n\n### Lever\n\n" + "\n".join(lines) + "\n"


class SameLinkTest(unittest.TestCase):
    def test_link_found_by_several_runs_is_one_card(self):
        with tempfile.TemporaryDirectory() as tmp:
            site = Path(tmp)
            for name in ("generate_site.py", "link_checker.py"):
                shutil.copy(REPO / name, site / name)
            (site / "vagas").mkdir()
            (site / "vagas" / "vagas_pm_2026-05-24.md").write_text(
                table(("Acme", "Product Manager", URL + "1")), encoding="utf-8")
            (site / "vagas" / "vagas_pm_2026-07-17.md").write_text(
                table(("Acme", "Product Manager - Brazil (Remote)", URL + "1")), encoding="utf-8")
            (site / "broken_links.json").write_text(json.dumps({
                "ok": [URL + "1"], "checked_at": {URL + "1": date.today().isoformat()},
                "meta": {"validation_policy_version": 2},
            }), encoding="utf-8")
            subprocess.run([sys.executable, str(site / "generate_site.py")], check=True, capture_output=True)
            page = (site / "index.html").read_text(encoding="utf-8")
        [card] = json.loads(re.search(r"const ALL_JOBS\s*= (.*);\n", page).group(1))
        self.assertEqual(card["date"], "2026-05-24")  # quando apareceu pela primeira vez
        self.assertEqual(card["role"], "Product Manager - Brazil (Remote)")  # titulo mais completo
        self.assertEqual(card["region"], "latam")


class SameRoleTest(unittest.TestCase):
    def run_role(self, jobs):
        history = set()
        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch.object(s, "VAGAS_DIR", Path(tmp)), \
                mock.patch.object(s, "filter_live_vagas", lambda vagas: vagas):
            s._run_role(s.ROLE_CONFIGS[0], jobs, history, 0)
            [out] = Path(tmp).glob("*.md")
            rows = re.findall(r"\| \*\*(.+?)\*\* \| (.+?) \| \[Ver vaga\]\((.+?)\)", out.read_text(encoding="utf-8"))
        return rows, history

    def job(self, n, location, title="Senior Product Manager - Credit"):
        return s._job("Acme", title, URL + str(n), "Lever", location=location, workplace="remote")

    def test_one_opening_in_several_cities_is_one_card(self):
        rows, history = self.run_role(
            [self.job(1, "Mexico City"), self.job(2, "São Paulo"), self.job(3, "Argentina")])
        [(company, role, url)] = rows
        self.assertEqual(role, "Senior Product Manager - Credit (Mexico City, São Paulo, Argentina)")
        self.assertEqual(url, URL + "2")  # link do Brasil
        self.assertEqual(history, {URL + "1", URL + "2", URL + "3"})  # nenhum volta como "novo"

    def test_full_title_is_kept_so_different_areas_stay_apart(self):
        rows, _ = self.run_role(
            [self.job(1, "Brazil"), self.job(2, "Brazil", title="Senior Product Manager - Payments")])
        self.assertEqual([r[1] for r in rows],
                         ["Senior Product Manager - Credit", "Senior Product Manager - Payments"])


if __name__ == "__main__":
    unittest.main()
