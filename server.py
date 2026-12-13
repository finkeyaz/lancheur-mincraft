"""Serveur Hub Accueil (Render) : liste et fichiers des mods de l'admin."""
import hashlib, os, re
from pathlib import Path

from flask import Flask, abort, jsonify, request, send_from_directory
from werkzeug.middleware.proxy_fix import ProxyFix

DATA = Path(os.environ.get("DATA_DIR", "data")) / "mods"
DATA.mkdir(parents=True, exist_ok=True)
CODE = os.environ.get("ADMIN_CODE", "1455")

app = Flask(__name__)
app.wsgi_app = ProxyFix(app.wsgi_app, x_proto=1, x_host=1)
app.config["MAX_CONTENT_LENGTH"] = 500 * 1024 * 1024
_cache = {}


def sha(f):
    key = (f.name, f.stat().st_size, f.stat().st_mtime)
    if key not in _cache:
        h = hashlib.sha256()
        with open(f, "rb") as fh:
            for chunk in iter(lambda: fh.read(1 << 20), b""):
                h.update(chunk)
        _cache[key] = h.hexdigest()
    return _cache[key]


def safe(name):
    name = os.path.basename(name or "")
    return name if re.fullmatch(r"[\w.+\-() ]+\.jar", name) else None


def admin_only():
    if request.headers.get("X-Admin-Code") != CODE:
        abort(403)


@app.get("/")
def home():
    return "Hub Accueil : serveur OK"


@app.get("/api/mods")
def mods():
    lst = [{"name": f.name, "url": request.url_root + "mods/" + f.name, "sha256": sha(f)}
           for f in sorted(DATA.glob("*.jar"))]
    rev = hashlib.sha256("".join(m["name"] + m["sha256"] for m in lst).encode()).hexdigest()[:12]
    return jsonify({"rev": rev, "mods": lst})


@app.get("/mods/<name>")
def get_mod(name):
    if not safe(name):
        abort(404)
    return send_from_directory(DATA, name)


@app.post("/api/admin/mods")
def add_mods():
    admin_only()
    for f in request.files.getlist("files"):
        n = safe(f.filename)
        if n:
            f.save(DATA / n)
    return jsonify(ok=True)


@app.delete("/api/admin/mods/<name>")
def del_mod(name):
    admin_only()
    n = safe(name)
    if n:
        (DATA / n).unlink(missing_ok=True)
    return jsonify(ok=True)


# ---------- Test de connexion (messages de test) ----------
import time
from flask import make_response
TESTS = []  # derniers messages de test, en mémoire


@app.after_request
def cors(resp):
    resp.headers["Access-Control-Allow-Origin"] = "*"
    resp.headers["Access-Control-Allow-Headers"] = "Content-Type, X-Admin-Code"
    resp.headers["Access-Control-Allow-Methods"] = "GET, POST, DELETE, OPTIONS"
    return resp


@app.route("/api/<path:_p>", methods=["OPTIONS"])
def preflight(_p):
    return make_response("", 204)


@app.get("/api/ping")
def ping():
    return jsonify(ok=True, t=int(time.time()))


@app.post("/api/test")
def post_test():
    txt = str((request.get_json(silent=True) or {}).get("text", "")).strip()[:300]
    if txt:
        TESTS.append({"text": txt, "t": int(time.time())})
        del TESTS[:-50]
    return jsonify(ok=True)


@app.get("/api/admin/tests")
def get_tests():
    admin_only()
    return jsonify(tests=TESTS[::-1])


@app.get("/tests")
def page_tests():
    """Page à ouvrir dans le navigateur : affiche les textes de test reçus."""
    from html import escape
    lignes = "".join(
        "<li><small>" + time.strftime("%d/%m %H:%M:%S", time.localtime(t["t"])) + "</small> &nbsp; " + escape(t["text"]) + "</li>"
        for t in TESTS[::-1]
    ) or "<li>Aucun message reçu pour le moment.</li>"
    page = ("<!doctype html><meta charset='utf-8'><meta http-equiv='refresh' content='5'>"
            "<title>Tests serveur</title>"
            "<body style='font-family:sans-serif;background:#111;color:#eee;padding:24px'>"
            "<h2>Serveur OK 🟢 : messages reçus</h2><ul style='line-height:1.8'>" + lignes + "</ul>"
            "<p><small>Cette page se met à jour toute seule toutes les 5 secondes.</small></p>")
    return page
