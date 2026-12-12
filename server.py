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
