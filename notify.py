#!/usr/bin/env python3
"""
Dispara push notification via OneSignal quando há novas vagas.
Executar após generate_site.py, passando o número de novas vagas como argumento:
  python notify.py 5 "Degreed, Remote.com, Edesk"
"""
import re, sys, json, urllib.request, urllib.error
from pathlib import Path

CONFIG_FILE = Path(__file__).parent / "onesignal_config.json"

def load_config():
    import os
    # Prefer environment variables (GitHub Actions secrets)
    app_id  = os.environ.get("ONESIGNAL_APP_ID")
    api_key = os.environ.get("ONESIGNAL_REST_API_KEY")
    if app_id and api_key:
        return {"app_id": app_id, "rest_api_key": api_key}
    # Fallback to local config file
    if not CONFIG_FILE.exists():
        print("[notify] Sem config OneSignal. Pulando notificação.")
        sys.exit(0)
    cfg = json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
    if "COLE_SEU" in cfg.get("app_id", ""):
        print("[notify] OneSignal não configurado. Pulando notificação.")
        sys.exit(0)
    return cfg

def new_cards(before, after):
    """Empresas das vagas que aparecem em `after` e nao em `before` (dois index.html)."""
    def jobs(path):
        page = Path(path).read_text(encoding="utf-8")
        return [j for name in ("ALL_JOBS", "UIUX_JOBS")
                for j in json.loads(re.search(rf"const {name}\s*= (.*);", page).group(1))]
    known = {j["url"] for j in jobs(before)}
    return [j["company"] for j in jobs(after) if j["url"] not in known]

def send_notification(app_id, rest_api_key, count, companies):
    if count == 0:
        print("[notify] Nenhuma vaga nova. Pulando notificação.")
        return

    title = f"{count} nova{'s' if count > 1 else ''} vaga{'s' if count > 1 else ''} remota{'s' if count > 1 else ''}"
    body  = companies if companies else "Novas oportunidades internacionais disponíveis."
    url   = "https://cync.github.io/vagas-pm/"

    payload = json.dumps({
        "app_id": app_id,
        "included_segments": ["Total Subscriptions"],
        "headings":  {"en": title, "pt": title},
        "contents":  {"en": body,  "pt": body},
        "url":       url,
        "chrome_web_icon": "https://cync.github.io/vagas-pm/icon-192.png",
        "priority": 10,
    }).encode("utf-8")

    req = urllib.request.Request(
        "https://api.onesignal.com/notifications",
        data=payload,
        headers={
            "Content-Type":  "application/json; charset=utf-8",
            "Authorization": f"Key {rest_api_key}",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            result = json.loads(resp.read().decode())
            # sem assinantes a API responde 200 com "errors", por isso mostra a resposta
            print(f"[notify] {title} — resposta do OneSignal: {json.dumps(result)[:300]}")
    except urllib.error.HTTPError as e:
        body_err = e.read().decode()
        print(f"[notify] Erro HTTP {e.code}: {body_err}")
    except Exception as ex:
        print(f"[notify] Erro ao enviar notificação: {ex}")

if __name__ == "__main__":
    if len(sys.argv) > 2 and sys.argv[1].endswith(".html"):  # antes.html depois.html
        found = new_cards(sys.argv[1], sys.argv[2])
        count, companies = len(found), ", ".join(list(dict.fromkeys(found))[:5])
    else:
        count = int(sys.argv[1]) if len(sys.argv) > 1 else 0
        companies = sys.argv[2] if len(sys.argv) > 2 else ""
    if count == 0:
        print("[notify] Nenhuma vaga nova. Pulando notificação.")
        sys.exit(0)
    cfg = load_config()
    send_notification(cfg["app_id"], cfg["rest_api_key"], count, companies)
