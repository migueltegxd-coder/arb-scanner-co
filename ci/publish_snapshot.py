"""Sube odds_snapshot.json a la rama app-data (nunca a main) via API de GitHub."""
import base64, os, sys, time
import requests

REPO = os.environ["GITHUB_REPOSITORY"]
TOKEN = os.environ["GH_TOKEN"]
BRANCH = "app-data"
PATH = "odds_snapshot.json"
H = {"Authorization": f"Bearer {TOKEN}", "Accept": "application/vnd.github+json"}
API = f"https://api.github.com/repos/{REPO}/contents/{PATH}"

if not os.path.exists(PATH):
    print("sin snapshot"); sys.exit(0)
content = base64.b64encode(open(PATH, "rb").read()).decode()
for intento in range(4):
    r = requests.get(API, headers=H, params={"ref": BRANCH}, timeout=20)
    sha = r.json().get("sha") if r.status_code == 200 else None
    body = {"message": "snapshot: cuotas h2h del ultimo escaneo", "content": content, "branch": BRANCH}
    if sha:
        body["sha"] = sha
    p = requests.put(API, headers=H, json=body, timeout=30)
    if p.status_code in (200, 201):
        print("snapshot publicado"); sys.exit(0)
    print(f"intento {intento + 1}: {p.status_code} {p.text[:200]}")
    time.sleep(2 + intento * 2)
sys.exit(1)
