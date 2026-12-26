"""So entra vaga remota e aberta a quem esta no Brasil/LATAM, pelos campos de local e modalidade.

Os formatos imitam as respostas reais de cada ATS; nada vai para a rede.

    python -m unittest discover tests
"""
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import search_and_generate as s  # noqa: E402

# Descricao que cita LATAM e "remote": sozinha, nao pode aprovar nem salvar uma vaga.
PITCH = "We are a remote-friendly company serving Brazil and Latin America."
ID = "aaaaaaaa-bbbb-cccc-dddd-000000000001"


def accepted(fetch, payload, rule=s._accept_latam_remote_pm_job):
    with mock.patch.object(s, "_get_json", return_value=payload):
        [job] = fetch({"board": "acme", "company": "Acme"})
    return rule(job)


def greenhouse(location, title="Product Manager", content=PITCH, **kw):
    return accepted(s._fetch_greenhouse, {"jobs": [
        {"id": 1, "title": title, "location": {"name": location}, "content": content}
    ]}, **kw)


def lever(location, workplace, title="Product Manager", all_locations=None):
    return accepted(s._fetch_lever, [{
        "text": title,
        "hostedUrl": f"https://jobs.lever.co/acme/{ID}",
        "workplaceType": workplace,
        "categories": {"location": location, "allLocations": all_locations or [location]},
        "lists": [{"content": PITCH}],
    }])


def ashby(location, workplace, is_remote, title="Product Manager", secondary=(), **kw):
    return accepted(s._fetch_ashby, {"jobs": [{
        "id": ID,
        "title": title,
        "location": location,
        "secondaryLocations": [{"location": x} for x in secondary],
        "workplaceType": workplace,
        "isRemote": is_remote,
        "descriptionHtml": PITCH,
    }]}, **kw)


def remotive(location):
    return accepted(s._fetch_remotive, {"jobs": [{
        "title": "Product Manager", "company_name": "Acme", "url": "https://remotive.com/x-1",
        "candidate_required_location": location, "description": PITCH,
    }]})


class RejectedTest(unittest.TestCase):
    def test_foreign_city_even_if_description_mentions_latam(self):
        self.assertFalse(greenhouse("Singapore"))
        self.assertFalse(greenhouse("Singapore", title="Global Product Manager"))
        self.assertFalse(ashby("London", None, None))

    def test_on_site_and_hybrid(self):
        self.assertFalse(greenhouse("Curitiba | On-site"))
        self.assertFalse(greenhouse("Singapore | Hybrid"))
        self.assertFalse(lever("Mexico City", "hybrid"))
        self.assertFalse(ashby("São Paulo", "OnSite", False, title="Product Manager (Remote - Brazil)"))
        self.assertFalse(ashby("New York", "Hybrid", True, secondary=["Brazil"]))

    def test_remote_restricted_to_another_country(self):
        self.assertFalse(lever("Istanbul, Turkiye", "remote"))
        self.assertFalse(ashby("United States", "Remote", True))
        self.assertFalse(greenhouse("Remote - New Mexico"))
        self.assertFalse(remotive("USA"))

    def test_latam_location_without_any_sign_of_remote(self):
        self.assertFalse(greenhouse("Campinas, São Paulo, Brazil"))

    def test_designer_on_site(self):
        rule = s._accept_latam_remote_uiux_job
        self.assertFalse(ashby("San Francisco", "OnSite", False, title="Product Designer", rule=rule))


class AcceptedTest(unittest.TestCase):
    def test_remote_marked_in_location_or_title(self):
        self.assertTrue(greenhouse("Buenos Aires | Remote "))
        self.assertTrue(greenhouse("Brazil (Remote)", content=""))
        self.assertTrue(greenhouse("Remote - Americas, Remote EU", content=""))
        self.assertTrue(greenhouse("Brazil", title="Senior Product Manager - Brazil (Remote)"))

    def test_remote_marked_only_in_workplace_field(self):
        self.assertTrue(lever("Mexico City", "remote"))
        self.assertTrue(lever("Argentina", "remote"))
        self.assertTrue(ashby("Bogotá", "Remote", True))

    def test_latam_among_secondary_locations(self):
        self.assertTrue(ashby("New York", "Remote", True, secondary=["Brazil"]))
        self.assertTrue(lever("Istanbul", "remote", all_locations=["Istanbul", "Brazil"]))

    def test_open_worldwide(self):
        self.assertTrue(lever("Global Remote", "remote"))
        self.assertTrue(remotive("Worldwide"))

    def test_designer_remote(self):
        rule = s._accept_latam_remote_uiux_job
        self.assertTrue(ashby("LATAM", "Remote", True, title="Product Designer", rule=rule))


if __name__ == "__main__":
    unittest.main()
