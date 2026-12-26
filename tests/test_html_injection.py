"""Dados de vagas vem de terceiros e nao podem virar HTML, script ou link no site.

Roda o pipeline real (generate_markdown -> generate_site.py) em uma pasta temporaria,
sem rede: os links ficticios entram no cache como ja validados.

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

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))
import search_and_generate  # noqa: E402

GOOD = "https://jobs.lever.co/acme/aaaaaaaa-bbbb-cccc-dddd-000000000001"
BREAKOUT = 'https://jobs.lever.co/acme/aaaaaaaa-bbbb-cccc-dddd-000000000002"onmouseover="x=1'
JS_URL = "javascript:alert//jobs/123"
FORGED = "https://evil.example/jobs/1"

VAGAS = [
    {"company": "<img src=x onerror=alert(1)>", "role": "</script><script>alert(2)</script>", "url": GOOD},
    {"company": "Breakout", "role": "Product Manager", "url": BREAKOUT},
    {"company": "Scheme", "role": "Product Manager", "url": JS_URL},
    {"company": "Forger", "role": f"PM | [Ver vaga]({FORGED})\n| **Fake** | PM | [Ver vaga]({FORGED})", "url": GOOD + "-2"},
]

# DOM minimo para executar o script da pagina e ler o HTML que ele monta.
NODE_DOM = """
const els = {};
const el = () => ({classList:{toggle(){},add(){},remove(){}}, style:{}, value:'', checked:false, innerHTML:'', textContent:''});
global.document = {getElementById: id => els[id] ??= el(), querySelectorAll: () => [], addEventListener(){}};
global.setInterval = () => 0;
new Function(require('fs').readFileSync(0, 'utf8'))();
process.stdout.write(els['content'].innerHTML);
"""


class HtmlInjectionTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(tmp.cleanup)
        site = Path(tmp.name)
        for name in ("generate_site.py", "link_checker.py"):
            shutil.copy(REPO / name, site / name)
        (site / "vagas").mkdir()
        today = date.today().isoformat()
        vagas = [{**v, "ats": "Lever"} for v in VAGAS]
        (site / "vagas" / f"vagas_pm_{today}.md").write_text(
            search_and_generate.generate_markdown(vagas, 0), encoding="utf-8"
        )
        urls = [v["url"] for v in VAGAS]
        (site / "broken_links.json").write_text(json.dumps({
            "ok": urls,
            "checked_at": {u: today for u in urls},
            "meta": {"validation_policy_version": 2},
        }), encoding="utf-8")
        subprocess.run([sys.executable, str(site / "generate_site.py")], check=True, capture_output=True)
        cls.page = (site / "index.html").read_text(encoding="utf-8")
        # O navegador encerra o script no primeiro </script>, mesmo dentro de uma string.
        cls.script = next(s for s in re.findall(r"<script>(.*?)</script>", cls.page, re.S) if "const ALL_JOBS" in s)

    def rendered(self):
        if not shutil.which("node"):
            self.skipTest("node nao instalado")
        result = subprocess.run(
            ["node", "-e", NODE_DOM], input=self.script, capture_output=True, text=True, encoding="utf-8"
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        return result.stdout

    def test_data_cannot_close_the_script_tag(self):
        self.assertNotIn("<script>alert", self.page)
        self.assertIn("applyFilter();", self.script)

    def test_company_and_role_are_rendered_as_text(self):
        html = self.rendered()
        self.assertNotIn("<img", html)
        self.assertNotIn("<script", html)
        self.assertIn("&lt;img src=x onerror=alert(1)&gt;", html)

    def test_only_web_urls_stay_inside_the_href(self):
        html = self.rendered()
        self.assertNotIn("javascript:", html)
        self.assertNotIn('"onmouseover="', html)

    def test_title_cannot_forge_a_row_or_link(self):
        hrefs = re.findall(r'href="([^"]*)"', self.rendered())
        self.assertNotIn(FORGED, hrefs)
        self.assertIn(GOOD + "-2", hrefs)


if __name__ == "__main__":
    unittest.main()
