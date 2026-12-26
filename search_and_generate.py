#!/usr/bin/env python3
"""
Pipeline autônomo: busca vagas PM direto em ATS públicos + filtra localmente + gera site.
"""
import html, os, json, re, sys
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import date, datetime, timezone, timedelta
from pathlib import Path

from link_checker import (
    BrokenCache, check_urls_parallel_status, is_specific_job_url,
    is_manually_blocked_url, normalize_url, AGGREGATORS, role_key,
)

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

# ── Configurações ────────────────────────────────────────────────────────────
ANTHROPIC_API_KEY = ""

SCRIPT_DIR   = Path(__file__).parent
VAGAS_DIR    = SCRIPT_DIR / "vagas"
HISTORY_FILE = VAGAS_DIR / "url_history.json"
BROKEN_FILE  = SCRIPT_DIR / "broken_links.json"
SOURCES_FILE = SCRIPT_DIR / "direct_sources.json"
BRT = timezone(timedelta(hours=-3))

TODAY = datetime.now(BRT).date().isoformat()

# ── Histórico ─────────────────────────────────────────────────────────────────
def load_history() -> set:
    history = set()
    if HISTORY_FILE.exists():
        history |= set(json.loads(HISTORY_FILE.read_text(encoding="utf-8")))
    url_re = re.compile(r'\[(?:Ver vaga|Aplicar|Apply|Verificar|Ver)\]\((https?://[^)]+)\)')
    for md_file in VAGAS_DIR.glob("vagas_*.md"):
        try:
            text = md_file.read_text(encoding="utf-8", errors="replace")
            history.update(normalize_url(u) for u in url_re.findall(text))
        except Exception:
            pass
    return history

def save_history(history: set):
    HISTORY_FILE.write_text(
        json.dumps(sorted(history), indent=2, ensure_ascii=False),
        encoding="utf-8"
    )

# ── Validação de links ─────────────────────────────────────────────────────────
def remember_locations(jobs: list[dict] | None):
    """Guarda onde cada vaga aceita candidatos; a tabela Markdown nao tem essa coluna."""
    path = VAGAS_DIR / "locations.json"
    known = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    known.update({j["url"]: j["location"] for j in jobs or [] if j.get("location")})
    path.write_text(json.dumps(known, indent=1, sort_keys=True, ensure_ascii=False) + "\n", encoding="utf-8")

def filter_live_vagas(vagas: list[dict]) -> list[dict]:
    """Mantem apenas vagas com link confirmado como aberto."""
    from datetime import date as _date
    cache = BrokenCache(BROKEN_FILE)
    today_str = _date.today().isoformat()

    to_check = [v for v in vagas if v.get("url")]

    if not to_check:
        return []

    print(f"  🔍 Validando {len(to_check)} links novos...", flush=True)
    urls_to_check = [normalize_url(v["url"]) for v in to_check if v.get("url")]
    results = check_urls_parallel_status(urls_to_check)

    live = []
    newly_broken = set()
    not_confirmed = set()
    newly_alive = set()
    for v in to_check:
        nurl = normalize_url(v["url"])
        status = results.get(nurl, "unknown")
        if status == "dead":
            newly_broken.add(nurl)
            print(f"    💀 {v.get('company','?')} — {nurl}", flush=True)
        elif status == "open":
            live.append(v)
            newly_alive.add(nurl)
        else:
            live.append(v)
            not_confirmed.add(nurl)
            print(f"    ⚠️  sem confirmacao HTTP positiva, mantendo: {v.get('company','?')} — {nurl}", flush=True)

    if newly_broken:
        cache.add_broken_batch(newly_broken)
    if newly_alive:
        cache.add_ok_batch(newly_alive, today_str)
    for u in not_confirmed:
        cache.mark_unknown(u)
    cache.save()

    if newly_broken or not_confirmed:
        parts = [f"✅ {len(live)} links confirmados"]
        if newly_broken:
            parts.append(f"💀 {len(newly_broken)} mortos")
        if not_confirmed:
            parts.append(f"⚠️  {len(not_confirmed)} nao confirmados mantidos")
        print(" | ".join(parts), flush=True)
    else:
        print(f"  ✅ Todos os {len(live)} links válidos", flush=True)

    return live

# ── Buscas ────────────────────────────────────────────────────────────────────
HTTP_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/124.0.0.0 Safari/537.36"
    ),
    "Accept": "application/json,text/html,application/xhtml+xml,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.9",
}

REMOTE_RE = re.compile(
    r"\b(remote|remoto|anywhere|worldwide|global|distributed|work from anywhere|wfa)\b",
    re.I,
)
REGION_RE = re.compile(
    r"\b(latam|latin america|brazil|brasil|south america|argentina|colombia|mexico|"
    r"peru|chile|portugal|emea|europe|european|apac|worldwide|global|anywhere)\b",
    re.I,
)
US_ONLY_RE = re.compile(
    r"\b(us only|u\.s\. only|united states only|usa only|must be based in the united states)\b",
    re.I,
)

def _strip_html(value: str) -> str:
    value = re.sub(r"<(script|style).*?</\1>", " ", value or "", flags=re.I | re.S)
    value = re.sub(r"<[^>]+>", " ", value)
    value = html.unescape(value)
    return re.sub(r"\s+", " ", value).strip()

def _get_json(url: str) -> dict | list:
    req = urllib.request.Request(url, headers=HTTP_HEADERS)
    with urllib.request.urlopen(req, timeout=25) as resp:
        raw = resp.read().decode("utf-8", errors="replace")
    return json.loads(raw)

def _get_text(url: str) -> str:
    req = urllib.request.Request(url, headers=HTTP_HEADERS)
    with urllib.request.urlopen(req, timeout=25) as resp:
        return resp.read().decode("utf-8", errors="replace")

def load_sources() -> list[dict]:
    if not SOURCES_FILE.exists():
        return []
    data = json.loads(SOURCES_FILE.read_text(encoding="utf-8"))
    return [
        s for s in data
        if s.get("enabled", True)
        and s.get("ats")
        and (s.get("board") or s.get("category") or s.get("url"))
    ]

def _source_display_name(source: dict) -> str:
    ats = (source.get("ats") or "").strip()
    labels = {
        "ashby": "Ashby",
        "greenhouse": "Greenhouse",
        "lever": "Lever",
        "remotive": "Remotive",
        "himalayas": "Himalayas",
        "getonbrd": "Get on Board",
        "wellfound": "Wellfound",
    }
    return labels.get(ats.lower(), ats or "Outro")

def active_source_names() -> str:
    names = sorted({_source_display_name(source) for source in load_sources()})
    return ", ".join(names) if names else "fontes configuradas"

def _job(company: str, role: str, url: str, ats: str, content: str = "", location: str = "",
         workplace: str = "") -> dict:
    text = " ".join(p for p in [role, location, content] if p)
    return {
        "title": role,
        "company": company,
        "role": role,
        "url": normalize_url(url),
        "ats": ats,
        "content": _strip_html(text),
        "location": location,
        "workplace": workplace,
    }

def _accept_direct_job(job: dict) -> bool:
    text = f"{job.get('title','')} {job.get('content','')}"
    if not PM_KEYWORDS.search(text):
        return False
    if EXCLUDE_KEYWORDS.search(job.get("title", "")):
        return False
    if US_ONLY_RE.search(text):
        return False
    return bool(REMOTE_RE.search(text) or REGION_RE.search(text))

ONSITE_RE = re.compile(r"\b(hybrid|h[ií]brido|on-?site|presencial)\b", re.I)
REMOTE_MARK_RE = re.compile(r"\b(remote|remoto|anywhere|worldwide|wfa)\b", re.I)
LATAM_PLACE_RE = re.compile(
    r"\b(latam|latin america|south america|central america|americas|brazil|brasil|argentina|"
    r"colombia|(?<!new )m[eé]xico|peru|chile|uruguay|s[aã]o paulo|rio de janeiro|curitiba|"
    r"campinas|buenos aires|bogot[aá]|santiago|montevideo|lima)\b",
    re.I,
)
WORLDWIDE_RE = re.compile(r"\b(worldwide|anywhere|global)\b", re.I)
NON_LATAM_LOCK_RE = re.compile(
    r"\b(us only|u\.s\. only|united states only|usa only|remote only\s*[•-]\s*(?:united states|usa|us|canada|india|europe)|"
    r"remote\s*[•-]\s*(?:united states|usa|us|canada|india)|must be based in (?:the )?(?:united states|usa|us|canada|india|europe))\b",
    re.I,
)

def _is_latam_remote(job: dict) -> bool:
    """Decide pelos campos de local e modalidade; a descricao da vaga nao serve de prova."""
    title, location = job.get("title", ""), job.get("location", "")
    mode = job.get("workplace", "").lower().replace("-", "")
    if mode in ("hybrid", "onsite") or ONSITE_RE.search(location):
        return False
    if mode != "remote" and not REMOTE_MARK_RE.search(f"{location} {title}"):
        return False
    # "Global" no titulo costuma ser o escopo do produto, por isso so vale no local.
    return bool(
        LATAM_PLACE_RE.search(location) or WORLDWIDE_RE.search(location) or LATAM_PLACE_RE.search(title)
    )

def _accept_latam_remote_pm_job(job: dict) -> bool:
    if is_manually_blocked_url(job.get("url", "")):
        return False
    text = f"{job.get('title','')} {job.get('content','')}"
    if not PM_KEYWORDS.search(job.get("title", "")):
        return False
    if EXCLUDE_KEYWORDS.search(job.get("title", "")):
        return False
    if NON_LATAM_LOCK_RE.search(text) or US_ONLY_RE.search(text):
        return False
    return _is_latam_remote(job)

UIUX_KEYWORDS = re.compile(
    r'\bproduct\s+design(?:er)?\b|\bux\s*/?\s*ui\s+designer\b|\bui\s*/?\s*ux\s+designer\b|'
    r'\bux\s+designer\b|\bui\s+designer\b|\buser\s+experience\s+designer\b|'
    r'\buser\s+interface\s+designer\b|\bhead\s+of\s+design\b|\bdesign\s+lead\b',
    re.IGNORECASE
)
UIUX_EXCLUDE_KEYWORDS = re.compile(
    r'\bengineer\b|\bdeveloper\b|\bproduct\s+manager\b|\bproduct\s+owner\b|\bmarketing\b|'
    r'\bsales\b|\bdata\s+scientist\b|\banalyst\b|\baccountant\b|\brecruiter\b|'
    r'\bgraphic\s+designer\b|\bmotion\s+designer\b|\bbrand\s+designer\b',
    re.IGNORECASE
)

def _accept_latam_remote_uiux_job(job: dict) -> bool:
    if is_manually_blocked_url(job.get("url", "")):
        return False
    text = f"{job.get('title','')} {job.get('content','')}"
    if not UIUX_KEYWORDS.search(job.get("title", "")):
        return False
    if UIUX_EXCLUDE_KEYWORDS.search(job.get("title", "")):
        return False
    if NON_LATAM_LOCK_RE.search(text) or US_ONLY_RE.search(text):
        return False
    return _is_latam_remote(job)

def _fetch_greenhouse(source: dict) -> list[dict]:
    board = source["board"]
    url = f"https://boards-api.greenhouse.io/v1/boards/{board}/jobs?content=true"
    data = _get_json(url)
    jobs = []
    for item in data.get("jobs", []):
        location = (item.get("location") or {}).get("name", "")
        absolute_url = item.get("absolute_url") or f"https://boards.greenhouse.io/{board}/jobs/{item.get('id')}"
        jobs.append(_job(
            source.get("company") or board,
            item.get("title", ""),
            absolute_url,
            "Greenhouse",
            item.get("content", ""),
            location,
        ))
    return jobs

def _fetch_lever(source: dict) -> list[dict]:
    board = source["board"]
    url = f"https://api.lever.co/v0/postings/{board}?mode=json"
    data = _get_json(url)
    jobs = []
    for item in data if isinstance(data, list) else []:
        categories = item.get("categories") or {}
        location = " | ".join(categories.get("allLocations") or [categories.get("location") or ""])
        content = " ".join(
            _strip_html(section.get("content", ""))
            for section in item.get("lists", [])
            if isinstance(section, dict)
        )
        jobs.append(_job(
            source.get("company") or board,
            item.get("text", ""),
            item.get("hostedUrl") or item.get("applyUrl") or "",
            "Lever",
            content,
            location,
            item.get("workplaceType") or "",
        ))
    return jobs

def _fetch_ashby(source: dict) -> list[dict]:
    board = urllib.parse.quote(source["board"], safe="")
    url = f"https://api.ashbyhq.com/posting-api/job-board/{board}?ashby_source=job_board&limit=500"
    data = _get_json(url)
    jobs = []
    for item in data.get("jobs", []):
        places = [item.get("locationName") or item.get("location", "")]
        places += [x.get("location", "") for x in item.get("secondaryLocations") or []]
        location = " | ".join(p for p in places if p)
        jobs.append(_job(
            source.get("company") or source["board"],
            item.get("title", ""),
            item.get("jobUrl") or item.get("hostedUrl") or f"https://jobs.ashbyhq.com/{source['board']}/{item.get('id')}",
            "Ashby",
            item.get("descriptionHtml") or item.get("descriptionPlain") or "",
            location,
            item.get("workplaceType") or ("remote" if item.get("isRemote") else ""),
        ))
    return jobs

def _fetch_remotive(source: dict) -> list[dict]:
    category = source.get("category", "")
    url = "https://remotive.com/api/remote-jobs"
    if category:
        url += f"?category={urllib.parse.quote(category)}"
    data = _get_json(url)
    jobs = []
    for item in data.get("jobs", []):
        jobs.append(_job(
            item.get("company_name") or "Remotive",
            item.get("title", ""),
            item.get("url", ""),
            "Remotive",
            item.get("description", ""),
            item.get("candidate_required_location", ""),
            "remote",
        ))
    return jobs

def _fetch_himalayas(source: dict) -> list[dict]:
    jobs = []
    for page in (1, 2, 3):
        data = _get_json(f"{source['url']}&sort=recent&page={page}")
        for item in data.get("jobs", []):
            jobs.append(_job(
                item.get("companyName") or "Himalayas",
                item.get("title", ""),
                item.get("applicationLink", ""),
                "Himalayas",
                item.get("description", ""),
                " | ".join(item.get("locationRestrictions") or []) or "Worldwide",
                "remote",
            ))
    return jobs

def _fetch_getonbrd(source: dict) -> list[dict]:
    jobs = []
    for item in _get_json(source["url"]).get("data", []):
        attrs = item.get("attributes") or {}
        if attrs.get("remote_modality") != "fully_remote":  # "remote_local" exige morar no pais
            continue
        countries = attrs.get("countries") or []
        company = (((attrs.get("company") or {}).get("data") or {}).get("attributes") or {}).get("name")
        jobs.append(_job(
            company or "Get on Board",
            attrs.get("title", ""),
            (item.get("links") or {}).get("public_url", ""),
            "Get on Board",
            attrs.get("description", ""),
            "Worldwide" if countries in ([], ["Remote"]) else " | ".join(countries),
            "remote",
        ))
    return jobs

def _extract_anchor_tags(page: str) -> list[tuple[str, str]]:
    anchors = []
    for match in re.finditer(r"<a\b([^>]*)>(.*?)</a>", page, flags=re.I | re.S):
        attrs, body = match.group(1), match.group(2)
        href_m = re.search(r'href=["\']([^"\']+)["\']', attrs, flags=re.I)
        if not href_m:
            continue
        anchors.append((html.unescape(href_m.group(1)), _strip_html(body)))
    return anchors

def _wellfound_absolute_url(href: str) -> str:
    if href.startswith("http"):
        return href
    return urllib.parse.urljoin("https://wellfound.com", href)

def _fetch_wellfound(source: dict) -> list[dict]:
    page_url = source.get("url") or "https://wellfound.com/role/r/product-manager"
    page = _get_text(page_url)
    plain = _strip_html(page)
    anchors = _extract_anchor_tags(page)
    company = source.get("company") or "Wellfound"
    jobs: list[dict] = []

    for href, label in anchors:
        if not PM_KEYWORDS.search(label) or EXCLUDE_KEYWORDS.search(label):
            continue
        absolute_url = _wellfound_absolute_url(href)
        if "wellfound.com" not in absolute_url:
            continue
        parsed = urllib.parse.urlparse(absolute_url)
        path = parsed.path.lower()
        if not ("/jobs/" in path or re.search(r"/company/[^/]+/jobs", path)):
            continue

        idx = plain.lower().find(label.lower())
        context = plain[max(0, idx - 600):idx + 900] if idx >= 0 else plain[:1200]
        company_m = re.search(r"([A-Z][A-Za-z0-9&.,' -]{1,60})\s+(?:Actively Hiring|Full-time)", context)
        if company_m:
            company = company_m.group(1).strip()

        jobs.append(_job(
            company,
            label,
            absolute_url,
            "Wellfound",
            context,
            "",
        ))
    return jobs

FETCHERS = {
    "greenhouse": _fetch_greenhouse,
    "lever": _fetch_lever,
    "ashby": _fetch_ashby,
    "remotive": _fetch_remotive,
    "himalayas": _fetch_himalayas,
    "getonbrd": _fetch_getonbrd,
    "wellfound": _fetch_wellfound,
}

def _fetch_source(source: dict, accept) -> tuple[dict, list[dict], str | None]:
    fetcher = FETCHERS.get(source.get("ats", "").lower())
    if not fetcher:
        return source, [], f"ATS sem fetcher: {source.get('ats')}"
    try:
        jobs = [j for j in fetcher(source) if j.get("url") and accept(j)]
        return source, jobs, None
    except Exception as e:
        return source, [], f"{type(e).__name__}: {e}"

def search_all(accept) -> list[dict] | None:
    sources = load_sources()
    if not sources:
        print("  direct_sources.json vazio ou ausente; mantendo site existente.", flush=True)
        return None

    results: list[dict] = []
    failures = 0
    with ThreadPoolExecutor(max_workers=min(8, len(sources))) as pool:
        futures = {pool.submit(_fetch_source, s, accept): s for s in sources}
        for future in as_completed(futures):
            source, jobs, error = future.result()
            label = source.get("company") or source.get("board") or source.get("category")
            if error:
                failures += 1
                print(f"  ERRO [{source.get('ats')}:{label}] {error}", flush=True)
                continue
            results.extend(jobs)
            print(f"  [{source.get('ats')}:{label}] {len(jobs)} vagas candidatas", flush=True)

    if failures == len(sources):
        print("  Todas as fontes diretas falharam; mantendo site existente.", flush=True)
        return None
    return results

# ── Detecção ATS pela URL ──────────────────────────────────────────────────────
def detect_ats(url: str) -> str:
    if "lever.co"            in url: return "Lever"
    if "ashbyhq.com"         in url: return "Ashby"
    if "greenhouse.io"       in url: return "Greenhouse"
    if "smartrecruiters.com" in url: return "SmartRecruiters"
    if "weworkremotely.com"  in url: return "WWR"
    if "remotive.com"        in url: return "Remotive"
    if "wellfound.com"       in url: return "Wellfound"
    if "himalayas.app"       in url: return "Himalayas"
    if "getonbrd.com"        in url: return "Get on Board"
    if "workable.com"        in url: return "Workable"
    return "Outro"

# ── Extração com Claude (opcional) ───────────────────────────────────────────
EXTRACT_PROMPT = """Você vai receber resultados de busca de vagas de emprego (título + URL + snippet).

Para CADA resultado, determine se é uma vaga de **Product Manager** remota que aceita candidatos do Brasil/LATAM.

Retorne um JSON array. Cada item deve ter:
- "company": nome da empresa
- "role": título do cargo
- "url": URL exata da vaga
- "ats": plataforma ATS (Lever / Ashby / Greenhouse / SmartRecruiters / WWR / Remotive / Wellfound / Himalayas / Workable / Outro)
- "latam_friendly": true se menciona LATAM, Brazil, remote-anywhere, ou não restringe a US/EU

Inclua SOMENTE vagas de PM (Product Manager, Product Owner, Head of Product). Exclua engineering, design, marketing, etc.
Se não houver vagas válidas, retorne [].

Resultados de busca:
"""

def extract_with_claude(raw_results: list[dict]) -> list[dict] | None:
    """Tenta extrair via Claude API. Retorna None se indisponível."""
    if not ANTHROPIC_API_KEY:
        return None
    try:
        from anthropic import Anthropic
        claude = Anthropic(api_key=ANTHROPIC_API_KEY)

        context_lines = []
        for r in raw_results:
            context_lines.append(f"Título: {r.get('title', '')}")
            context_lines.append(f"URL: {r.get('url', '')}")
            context_lines.append(f"Snippet: {r.get('content', '')[:300]}")
            context_lines.append("---")
        context = "\n".join(context_lines)

        msg = claude.messages.create(
            model="claude-haiku-4-5-20251001",
            max_tokens=4096,
            messages=[{
                "role": "user",
                "content": EXTRACT_PROMPT + context + "\n\nRetorne apenas o JSON array, sem explicações."
            }]
        )
        text = msg.content[0].text.strip()
        text = re.sub(r'^```(?:json)?\n?', '', text)
        text = re.sub(r'\n?```$', '', text)
        return json.loads(text)

    except Exception as e:
        print(f"  ⚠️  Claude indisponível ({type(e).__name__}): {e}", flush=True)
        return None

# ── Extração por regex (fallback) ─────────────────────────────────────────────
PM_KEYWORDS = re.compile(
    r'\bproduct\s+manager\b|\bproduct\s+owner\b|\bhead\s+of\s+product\b|'
    r'\bsenior\s+pm\b|\bprincipal\s+pm\b|\bgroup\s+pm\b|\bstaff\s+pm\b',
    re.IGNORECASE
)
EXCLUDE_KEYWORDS = re.compile(
    r'\bengineer\b|\bdeveloper\b|\bdesigner\b|\bmarketing\b|\bsales\b|'
    r'\bdata\s+scientist\b|\banalyst\b|\baccountant\b|\brecruiter\b',
    re.IGNORECASE
)

def extract_company_from_title(title: str, url: str) -> str:
    """Tenta extrair nome da empresa do título ou domínio."""
    for sep in [" – ", " - ", " | ", " at "]:
        if sep in title:
            parts = title.split(sep)
            for i, part in enumerate(parts):
                if PM_KEYWORDS.search(part):
                    other = parts[1-i] if len(parts) == 2 else parts[-1]
                    return other.strip()
    domain = re.search(r'(?:jobs\.|boards\.|job-boards\.)([^./]+)', url)
    if domain:
        return domain.group(1).replace("-", " ").title()
    return "?"

def extract_with_regex(raw_results: list[dict], keywords=PM_KEYWORDS, exclude=EXCLUDE_KEYWORDS) -> list[dict]:
    """Extração heurística sem LLM."""
    vagas = []
    for r in raw_results:
        title   = r.get("title", "")
        url     = r.get("url", "")
        content = r.get("content", "")
        full_text = f"{title} {content}"

        if not keywords.search(full_text):
            continue
        if exclude.search(title):
            continue

        if not is_specific_job_url(url):
            print(f"    ⏭️  URL não é vaga específica: {url[:80]}", flush=True)
            continue

        company = r.get("company") or extract_company_from_title(title, url)
        ats     = r.get("ats") or detect_ats(url)

        # Titulo inteiro: "Senior PM - Credit" e "Senior PM - Payments" sao vagas diferentes.
        role = r.get("role") or title

        vagas.append({
            "company": company,
            "role":    role,
            "url":     url,
            "ats":     ats,
            "location": r.get("location", ""),
            "latam_friendly": bool(re.search(r'LATAM|Brazil|Brasil|remote.anywhere|anywhere', full_text, re.I)),
        })
    return vagas

def extract_vagas(raw_results: list[dict], keywords=PM_KEYWORDS, exclude=EXCLUDE_KEYWORDS) -> list[dict]:
    result = extract_with_regex(raw_results, keywords, exclude)
    print(f"  ✅ Filtro local manteve {len(result)} vagas", flush=True)
    return result

BRAZIL_RE = re.compile(r"\b(brazil|brasil|s[aã]o paulo|rio de janeiro|curitiba|campinas)\b", re.I)

def merge_same_role(vagas: list[dict]) -> list[dict]:
    """A mesma vaga aberta em varias cidades vira um item so, com o link do Brasil quando houver."""
    groups = {}
    for v in vagas:
        groups.setdefault(role_key(v["company"], v["role"]), []).append(v)
    merged = []
    for same in groups.values():
        same = [v for v in same if v["ats"] not in AGGREGATORS] or same
        chosen = min(same, key=lambda v: not BRAZIL_RE.search(v["location"]))
        places = list(dict.fromkeys(v["location"] for v in same))
        if len(places) > 1 and all(len(p) <= 30 for p in places):  # listas de paises nao cabem no titulo
            chosen = {**chosen, "role": f'{chosen["role"]} ({", ".join(places)})'}
        merged.append(chosen)
    return merged

# ── Markdown ──────────────────────────────────────────────────────────────────
ATS_EMOJI = {
    "Lever": "🔷", "Ashby": "🔶", "Greenhouse": "🟢",
    "SmartRecruiters": "🔴", "WWR": "🟡",
    "Remotive": "⚪", "Get on Board": "⚪", "Wellfound": "⚪", "Himalayas": "⚪", "Workable": "⚫", "Outro": "⚫",
}
ATS_LABEL = {
    "Ashby": "Ashby HQ", "WWR": "We Work Remotely",
}

def group_by_ats(vagas):
    groups = {}
    for v in vagas:
        ats = v.get("ats", "Outro")
        if "Ashby" in ats: ats = "Ashby"
        elif "Greenhouse" in ats: ats = "Greenhouse"
        elif "Smart" in ats: ats = "SmartRecruiters"
        elif "WeWork" in ats or "We Work" in ats or ats == "WWR": ats = "WWR"
        elif "Wellfound" in ats: ats = "Wellfound"
        elif "Workable" in ats: ats = "Workable"
        groups.setdefault(ats, []).append(v)
    return groups

def generate_markdown(vagas, prev_count, label="PM") -> str:
    months_pt = ["janeiro","fevereiro","março","abril","maio","junho",
                 "julho","agosto","setembro","outubro","novembro","dezembro"]
    d = date.today()
    now = f"{d.day} de {months_pt[d.month-1]} de {d.year}"

    total  = prev_count + len(vagas)
    groups = group_by_ats(vagas)

    lines = [
        f"# 🆕 Vagas {label} Internacionais – {now}",
        "",
        f"> **Execução automática** | Busca em ATS internacionais ({active_source_names()})",
        f"> **Histórico:** {prev_count} vagas anteriores ignoradas | **Novas encontradas:** {len(vagas)}",
        "",
        "---",
        "",
        "## ✅ NOVAS VAGAS (não encontradas em execuções anteriores)",
        "",
    ]

    if not vagas:
        lines.append("*Nenhuma vaga nova encontrada nesta execução.*")
    else:
        ATS_ORDER = ["Lever", "Ashby", "Greenhouse", "SmartRecruiters", "WWR", "Remotive", "Wellfound", "Himalayas", "Get on Board", "Workable", "Outro"]
        for ats in ATS_ORDER:
            bucket = groups.get(ats, [])
            if not bucket:
                continue
            emoji = ATS_EMOJI.get(ats, "⚫")
            label = ATS_LABEL.get(ats, ats)
            lines += [
                f"### {emoji} {label}",
                "",
                "| Empresa | Cargo | Link |",
                "|---------|-------|------|",
            ]
            for v in bucket:
                # Sem "|" nem quebra de linha: um titulo de terceiro nao pode forjar coluna ou linha.
                company = " ".join(v.get("company", "?").replace("|", "/").split())
                role    = " ".join(v.get("role",    "?").replace("|", "/").split())
                url     = v.get("url",     "#")
                lines.append(f"| **{company}** | {role} | [Ver vaga]({url}) |")
            lines.append("")

    lines += [
        "---",
        "",
        "## 📊 Resumo desta execução",
        "",
        f"- **Data:** {TODAY}",
        f"- **Vagas no histórico (anteriores):** {prev_count}",
        f"- **Novas vagas encontradas:** {len(vagas)}",
        f"- **Total acumulado:** {total}",
        "",
        "---",
        "",
        "*Gerado automaticamente via busca em ATS internacionais*",
    ]

    return "\n".join(lines) + "\n"


# ── Main ──────────────────────────────────────────────────────────────────────
def _revalidate_historical_urls():
    """Spot-check a sample of historical URLs from existing .md files."""
    if os.environ.get("REVALIDATE_HISTORICAL_LINKS", "").lower() not in {"1", "true", "yes"}:
        return
    import random as _random

    url_re = re.compile(r'\[(?:Ver vaga|Aplicar|Apply)\]\((https?://[^)]+)\)')
    all_urls: set = set()
    for md_file in sorted(VAGAS_DIR.glob("vagas_*.md")):
        try:
            text = md_file.read_text(encoding="utf-8", errors="replace")
            all_urls.update(url_re.findall(text))
        except Exception:
            pass

    cache = BrokenCache(BROKEN_FILE)
    candidates = [u for u in all_urls if u not in cache.broken]
    if not candidates:
        return

    sample = _random.sample(candidates, min(30, len(candidates)))
    print(f"  🔁 Re-validando {len(sample)} URLs históricas...", flush=True)

    results = check_urls_parallel_status(sample)
    newly_broken = {u for u, status in results.items() if status == "dead"}
    not_confirmed = {u for u, status in results.items() if status == "unknown"}

    if newly_broken:
        for u in newly_broken:
            print(f"    💀 Histórico morto: {u[:80]}", flush=True)
        cache.add_broken_batch(newly_broken)
        cache.save()
        print(f"  ✅ {len(newly_broken)} links históricos mortos adicionados ao cache", flush=True)
    elif not_confirmed:
        print(f"  ⚠️  {len(not_confirmed)} links históricos sem confirmação positiva", flush=True)
    else:
        print(f"  ✅ Todos os {len(sample)} links históricos válidos", flush=True)


ROLE_CONFIGS = [
    {"key": "pm",   "label": "PM",    "prefix": "vagas_pm",   "keywords": PM_KEYWORDS,   "exclude": EXCLUDE_KEYWORDS,   "accept": _accept_latam_remote_pm_job},
    {"key": "uiux", "label": "UI/UX", "prefix": "vagas_uiux", "keywords": UIUX_KEYWORDS, "exclude": UIUX_EXCLUDE_KEYWORDS, "accept": _accept_latam_remote_uiux_job},
]

def _run_role(role: dict, raw: list[dict] | None, history: set, prev_count: int) -> int:
    """Filtra, valida e grava um arquivo Markdown para uma categoria (PM ou UI/UX).
    Retorna o número de vagas novas encontradas."""
    if raw is None:
        print(f"  ⚠️  Busca {role['label']} indisponível, pulando.", flush=True)
        return 0

    print(f"📋 {role['label']}: {len(raw)} resultados brutos obtidos", flush=True)

    print("🤖 Extraindo vagas estruturadas...", flush=True)
    all_vagas = extract_vagas(raw, role["keywords"], role["exclude"])

    normalized_vagas = []
    for v in all_vagas:
        url = normalize_url(v.get("url", ""))
        if not url:
            continue
        if not is_specific_job_url(url):
            print(f"    ⏭️  URL não é vaga específica: {url[:100]}", flush=True)
            continue
        v["url"] = url
        normalized_vagas.append(v)

    normalized_history = {normalize_url(u) for u in history}
    new_vagas = [v for v in normalized_vagas if v["url"] not in normalized_history]
    seen_urls: set = set()
    deduped: list = []
    for v in new_vagas:
        if v["url"] not in seen_urls:
            seen_urls.add(v["url"])
            deduped.append(v)
    new_vagas = deduped

    print(f"🆕 {len(new_vagas)} vagas {role['label']} novas (após deduplicação)", flush=True)

    if new_vagas:
        print("🔗 Validando links...", flush=True)
        new_vagas = filter_live_vagas(new_vagas)
        print(f"🆕 {len(new_vagas)} vagas {role['label']} novas com links válidos", flush=True)

    base = VAGAS_DIR / f"{role['prefix']}_{TODAY}.md"
    if base.exists():
        n = 2
        while (VAGAS_DIR / f"{role['prefix']}_{TODAY}_exec{n}.md").exists():
            n += 1
        out_path = VAGAS_DIR / f"{role['prefix']}_{TODAY}_exec{n}.md"
    else:
        out_path = base

    # Todos os links entram no historico, inclusive os que a fusao nao exibe.
    history |= {v["url"] for v in new_vagas if v.get("url")}
    new_vagas = merge_same_role(new_vagas)

    md = generate_markdown(new_vagas, prev_count, role["label"])
    out_path.write_text(md, encoding="utf-8")
    print(f"💾 Salvo: {out_path.name}", flush=True)

    return len(new_vagas)


def main():
    VAGAS_DIR.mkdir(parents=True, exist_ok=True)

    history = load_history()
    prev_count = len(history)

    print(f"📂 Histórico: {prev_count} URLs conhecidas", flush=True)

    probe = search_all(_accept_latam_remote_pm_job)
    if probe is None:
        print("🌐 Regenerando site sem criar nova execucao...", flush=True)
        import subprocess
        result = subprocess.run(
            [sys.executable, str(SCRIPT_DIR / "generate_site.py")],
            capture_output=True, text=True
        )
        if result.stdout:
            print(result.stdout, flush=True)
        if result.returncode != 0:
            print(f"⚠️  generate_site.py retornou código {result.returncode}", flush=True)
            if result.stderr:
                print(result.stderr, flush=True)
            return result.returncode
        print("✅ Concluído — busca indisponivel, site existente regenerado", flush=True)
        return 0

    _revalidate_historical_urls()

    total_new = 0
    for i, role in enumerate(ROLE_CONFIGS):
        print(f"🔍 Buscando vagas {role['label']}...", flush=True)
        # Reuse the PM probe fetch above instead of searching twice.
        raw = probe if i == 0 else search_all(role["accept"])
        remember_locations(raw)
        total_new += _run_role(role, raw, history, prev_count)

    save_history(history)
    print(f"📚 Histórico atualizado: {len(history)} URLs", flush=True)

    print("🌐 Regenerando site...", flush=True)
    import subprocess
    result = subprocess.run(
        [sys.executable, str(SCRIPT_DIR / "generate_site.py")],
        capture_output=True, text=True
    )
    if result.stdout:
        print(result.stdout, flush=True)
    if result.returncode != 0:
        print(f"⚠️  generate_site.py retornou código {result.returncode}", flush=True)
        if result.stderr:
            print(result.stderr, flush=True)

    print(f"✅ Concluído — {total_new} novas vagas encontradas (PM + UI/UX)", flush=True)


if __name__ == "__main__":
    raise SystemExit(main() or 0)
