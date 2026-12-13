"""Serveur Hub Accueil (Render) : mods, resource packs, IP connectées, bans."""
import hashlib, json, os, re, time
from html import escape
from pathlib import Path

from flask import Flask, abort, jsonify, make_response, request, send_from_directory
from werkzeug.middleware.proxy_fix import ProxyFix

ROOT = Path(os.environ.get("DATA_DIR", "data"))
MODS, PACKS, STATE = ROOT / "mods", ROOT / "packs", ROOT / "state.json"
for d in (MODS, PACKS):
    d.mkdir(parents=True, exist_ok=True)
CODE = os.environ.get("ADMIN_CODE", "1455")

app = Flask(__name__)
app.wsgi_app = ProxyFix(app.wsgi_app, x_proto=1, x_host=1)
app.config["MAX_CONTENT_LENGTH"] = 500 * 1024 * 1024
_cache = {}
TESTS = []

# ---------- État : IP connectées + IP bannies (gardé dans state.json) ----------
try:
    _s = json.loads(STATE.read_text(encoding="utf-8"))
except Exception:
    _s = {}
CLIENTS = _s.get("clients", {})  # ip -> {name, t}
BANS = _s.get("bans", {})        # ip -> {name, t}
_last_save = [0.0]


def save_state(force=False):
    if not force and time.time() - _last_save[0] < 20:
        return
    _last_save[0] = time.time()
    try:
        STATE.write_text(json.dumps({"clients": CLIENTS, "bans": BANS}), encoding="utf-8")
    except Exception:
        pass


def sha(f):
    key = (f.name, f.stat().st_size, f.stat().st_mtime)
    if key not in _cache:
        h = hashlib.sha256()
        with open(f, "rb") as fh:
            for chunk in iter(lambda: fh.read(1 << 20), b""):
                h.update(chunk)
        _cache[key] = h.hexdigest()
    return _cache[key]


def safe(name, ext):
    name = os.path.basename(name or "")
    return name if re.fullmatch(r"[\w.+\-() ]+\." + ext, name, re.I) else None


def is_admin():
    return request.headers.get("X-Admin-Code") == CODE


def admin_only():
    if not is_admin():
        abort(403)


@app.before_request
def gate():
    if request.method == "OPTIONS":
        return None
    ip = request.remote_addr or "?"
    if ip in BANS and not is_admin():
        return jsonify(error="banned"), 403
    if request.path.startswith("/api/") and not request.path.startswith("/api/admin"):
        name = request.headers.get("X-Client-Name", "")[:60]
        old = CLIENTS.get(ip, {})
        CLIENTS[ip] = {"name": name or old.get("name", ""), "t": int(time.time())}
        if len(CLIENTS) > 300:
            for k in sorted(CLIENTS, key=lambda k: CLIENTS[k]["t"])[:50]:
                CLIENTS.pop(k, None)
        save_state()
    return None


@app.after_request
def cors(resp):
    resp.headers["Access-Control-Allow-Origin"] = "*"
    resp.headers["Access-Control-Allow-Headers"] = "Content-Type, X-Admin-Code, X-Client-Name"
    resp.headers["Access-Control-Allow-Methods"] = "GET, POST, DELETE, OPTIONS"
    return resp


@app.route("/api/<path:_p>", methods=["OPTIONS"])
def preflight(_p):
    return make_response("", 204)


@app.get("/")
def home():
    return "Hub Accueil : serveur OK"


def listing(folder, ext, route):
    return [{"name": f.name, "url": request.url_root + route + "/" + f.name, "sha256": sha(f)}
            for f in sorted(folder.glob("*." + ext)) if f.is_file()]


@app.get("/api/mods")
def mods():
    lst, packs = listing(MODS, "jar", "mods"), listing(PACKS, "zip", "packs")
    rev = hashlib.sha256("".join(m["name"] + m["sha256"] for m in lst + packs).encode()).hexdigest()[:12]
    return jsonify({"rev": rev, "mods": lst, "packs": packs})


@app.get("/mods/<name>")
def get_mod(name):
    if not safe(name, "jar"):
        abort(404)
    return send_from_directory(MODS, name)


@app.get("/packs/<name>")
def get_pack(name):
    if not safe(name, "zip"):
        abort(404)
    return send_from_directory(PACKS, name)


def upload(folder, ext):
    admin_only()
    for f in request.files.getlist("files"):
        n = safe(f.filename, ext)
        if n:
            f.save(folder / n)
    return jsonify(ok=True)


def remove(folder, name, ext):
    admin_only()
    n = safe(name, ext)
    if n:
        (folder / n).unlink(missing_ok=True)
    return jsonify(ok=True)


@app.post("/api/admin/mods")
def add_mods():
    return upload(MODS, "jar")


@app.delete("/api/admin/mods/<name>")
def del_mod(name):
    return remove(MODS, name, "jar")


@app.post("/api/admin/packs")
def add_packs():
    return upload(PACKS, "zip")


@app.delete("/api/admin/packs/<name>")
def del_pack(name):
    return remove(PACKS, name, "zip")


# ---------- Admin : IP connectées et bans ----------
def clients_payload():
    cl = [{"ip": ip, "name": c.get("name", ""), "last": c["t"], "banned": ip in BANS}
          for ip, c in sorted(CLIENTS.items(), key=lambda kv: -kv[1]["t"])]
    bans = [{"ip": ip, "name": b.get("name", "")} for ip, b in BANS.items()]
    return {"clients": cl, "bans": bans}


@app.get("/api/admin/clients")
def get_clients():
    admin_only()
    return jsonify(clients_payload())


@app.post("/api/admin/ban")
def ban():
    admin_only()
    ip = str((request.get_json(silent=True) or {}).get("ip", "")).strip()
    if not ip:
        return jsonify(error="IP manquante"), 400
    if ip == request.remote_addr:
        return jsonify(error="C'est ton IP : impossible de te bannir toi-même."), 400
    BANS[ip] = {"name": CLIENTS.get(ip, {}).get("name", ""), "t": int(time.time())}
    save_state(True)
    return jsonify(clients_payload())


@app.delete("/api/admin/ban/<ip>")
def unban(ip):
    admin_only()
    BANS.pop(ip, None)
    save_state(True)
    return jsonify(clients_payload())


# ---------- Test de connexion ----------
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
    lignes = "".join(
        "<li><small>" + time.strftime("%d/%m %H:%M:%S", time.localtime(t["t"])) + "</small> &nbsp; " + escape(t["text"]) + "</li>"
        for t in TESTS[::-1]
    ) or "<li>Aucun message reçu pour le moment.</li>"
    return ("<!doctype html><meta charset='utf-8'><meta http-equiv='refresh' content='5'>"
            "<title>Tests serveur</title>"
            "<body style='font-family:sans-serif;background:#111;color:#eee;padding:24px'>"
            "<h2>Serveur OK 🟢 : messages reçus</h2><ul style='line-height:1.8'>" + lignes + "</ul>")
