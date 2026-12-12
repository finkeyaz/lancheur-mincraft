"""Hub Accueil : launcher Minecraft (fenêtre pywebview + vraie installation).

Installation : pip install pywebview minecraft-launcher-lib requests
Lancer       : python main.py   (hub-accueil.html doit être dans le même dossier)
.exe         : pyinstaller --onefile --windowed --add-data "hub-accueil.html;." main.py

Serveur Render (plus tard) : GET {SERVER_URL}/api/mods doit renvoyer
{"rev": "abc", "mods": [{"name": "x.jar", "url": "https://...", "sha256": "..."}]}
Tant que SERVER_URL est vide, les mods viennent du dossier local mods_admin.
"""
import base64, traceback, ctypes, hashlib, json, os, re, shutil, subprocess, sys, threading, time, uuid, zipfile
from pathlib import Path

import requests
import webview
import minecraft_launcher_lib as mll
from minecraft_launcher_lib import microsoft_account as ma, mod_loader, runtime, command

# ---------- Réglages à modifier ----------
MC_VERSION = "1.21.1"
LOADER = "forge"  # "forge" ou "neoforge"
SERVER_URL = ""      # ex. "https://mon-launcher.onrender.com"
CLIENT_ID = os.environ.get("HUB_CLIENT_ID", "VOTRE_CLIENT_ID_AZURE")
REDIRECT = "https://login.microsoftonline.com/common/oauth2/nativeclient"
ADMIN_CODE = "1455"  # le même que dans Render (ADMIN_CODE)
JAVA_RUNTIME = "java-runtime-delta"  # Java 21 pour Minecraft 1.21.x
# -----------------------------------------

APP = Path(os.environ.get("APPDATA") or Path.home() / ".config") / "HubAccueil"
GAME, MODS_ADMIN, CFG = APP / "minecraft", APP / "mods_admin", APP / "config.json"
HTML = Path(getattr(sys, "_MEIPASS", Path(__file__).parent)) / "hub-accueil.html"


def cfg():
    try:
        return json.loads(CFG.read_text(encoding="utf-8"))
    except Exception:
        return {"ms": {}, "ram": 4}


def save_cfg(c):
    APP.mkdir(parents=True, exist_ok=True)
    CFG.write_text(json.dumps(c), encoding="utf-8")


def sha(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def read_opts():
    d, p = {}, GAME / "options.txt"
    if p.exists():
        for line in p.read_text(encoding="utf-8", errors="ignore").splitlines():
            if ":" in line:
                k, v = line.split(":", 1)
                d[k] = v
    return d


def write_opts(d):
    GAME.mkdir(parents=True, exist_ok=True)
    (GAME / "options.txt").write_text("".join(f"{k}:{v}\n" for k, v in d.items()), encoding="utf-8")


def conv(s):
    if s in ("true", "false"):
        return s == "true"
    for t in (int, float):
        try:
            return t(s)
        except ValueError:
            pass
    return s


def mod_source():
    """Renvoie (révision, liste des mods) depuis le serveur, ou le dossier local."""
    if SERVER_URL:
        j = requests.get(SERVER_URL.rstrip("/") + "/api/mods", timeout=60).json()
        return str(j["rev"]), j["mods"]
    MODS_ADMIN.mkdir(parents=True, exist_ok=True)
    mods = [{"name": f.name, "path": str(f), "sha256": sha(f)} for f in sorted(MODS_ADMIN.glob("*.jar"))]
    rev = hashlib.sha256("".join(m["name"] + m["sha256"] for m in mods).encode()).hexdigest()[:12]
    return rev, mods


def offline_uuid(name):
    b = bytearray(hashlib.md5(("OfflinePlayer:" + name).encode()).digest())
    b[6] = b[6] & 0x0F | 0x30
    b[8] = b[8] & 0x3F | 0x80
    return str(uuid.UUID(bytes=bytes(b)))


def file_dialog(multiple, types):
    kind = webview.FileDialog.OPEN if hasattr(webview, "FileDialog") else webview.OPEN_DIALOG
    r = webview.windows[0].create_file_dialog(kind, allow_multiple=multiple, file_types=types)
    return list(r) if r else []


class Api:
    def __init__(self):
        self._p = {"step": "", "pct": 0, "done": True, "error": ""}
        self._lock = threading.Lock()

    # ----- Réglages du jeu -----
    def get_options(self):
        keys = ("fullscreen enableVsync maxFps renderDistance simulationDistance guiScale "
                "fov gamma autoJump soundCategory_master soundCategory_music").split()
        o = read_opts()
        return {k: conv(o[k]) for k in keys if k in o}

    def set_option(self, k, v):
        o = read_opts()
        o[k] = ("true" if v else "false") if isinstance(v, bool) else str(v)
        write_opts(o)

    def get_ram(self):
        try:
            if os.name == "nt":
                class MS(ctypes.Structure):
                    _fields_ = [("a", ctypes.c_ulong), ("b", ctypes.c_ulong)] + [(n, ctypes.c_ulonglong) for n in "cdefghi"]
                s = MS()
                s.a = ctypes.sizeof(s)
                ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(s))
                gb = s.c // 2**30
            else:
                gb = os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES") // 2**30
        except Exception:
            gb = 16
        return max(2, min(gb, 64))

    def set_ram(self, gb):
        c = cfg()
        c["ram"] = int(gb)
        save_cfg(c)

    def open_folder(self):
        GAME.mkdir(parents=True, exist_ok=True)
        if os.name == "nt":
            os.startfile(GAME)
        else:
            subprocess.Popen(["open" if sys.platform == "darwin" else "xdg-open", str(GAME)])
        return "Dossier ouvert."

    # ----- Packs de textures -----
    def _active(self):
        try:
            return json.loads(read_opts().get("resourcePacks", "[]"))
        except Exception:
            return []

    def _set_active(self, lst):
        lst = ["vanilla"] + [x for x in lst if x != "vanilla"]
        o = read_opts()
        o["resourcePacks"] = json.dumps(lst, separators=(",", ":"))
        write_opts(o)

    def list_packs(self):
        act, out = self._active(), []
        d = GAME / "resourcepacks"
        for f in sorted(d.glob("*.zip")) if d.exists() else []:
            desc, icon = "", None
            try:
                with zipfile.ZipFile(f) as z:
                    names = z.namelist()
                    if "pack.mcmeta" in names:
                        dd = json.loads(z.read("pack.mcmeta").decode("utf-8-sig"))["pack"]["description"]
                        desc = re.sub("§.", "", dd) if isinstance(dd, str) else ""
                    if "pack.png" in names:
                        icon = "data:image/png;base64," + base64.b64encode(z.read("pack.png")).decode()
            except Exception:
                pass
            out.append({"id": f.name, "name": f.stem, "desc": desc, "icon": icon, "active": "file/" + f.name in act})
        return out

    def set_active(self, pid, on):
        lst = [x for x in self._active() if x != "file/" + pid]
        if on:
            lst.append("file/" + pid)
        self._set_active(lst)
        return self.list_packs()

    def delete_pack(self, pid):
        self._set_active([x for x in self._active() if x != "file/" + pid])
        (GAME / "resourcepacks" / pid).unlink(missing_ok=True)
        return self.list_packs()

    def import_pack(self):
        err = ""
        for f in file_dialog(False, ("Pack de textures (*.zip)",)):
            try:
                with zipfile.ZipFile(f) as z:
                    if "pack.mcmeta" not in z.namelist():
                        raise ValueError
                (GAME / "resourcepacks").mkdir(parents=True, exist_ok=True)
                shutil.copy(f, GAME / "resourcepacks" / Path(f).name)
            except Exception:
                err = "Ce fichier n'est pas un pack de textures valide (.zip avec pack.mcmeta)."
        return {"packs": self.list_packs(), "error": err}

    # ----- Connexion Microsoft -----
    def ms_login(self):
        if CLIENT_ID.startswith("VOTRE"):
            return {"ok": False, "error": "CLIENT_ID Azure manquant dans main.py."}
        url, state, verifier = ma.get_secure_login_data(CLIENT_ID, REDIRECT)
        w = webview.create_window("Connexion Microsoft", url, width=520, height=700)
        code, t0 = None, time.time()
        while time.time() - t0 < 300 and w in webview.windows:
            time.sleep(0.5)
            try:
                cur = w.get_current_url()
                if cur and ma.url_contains_auth_code(cur):
                    code = ma.parse_auth_code_url(cur, state)
                    break
            except Exception:
                pass
        try:
            w.destroy()
        except Exception:
            pass
        if not code:
            return {"ok": False, "error": "Connexion annulée."}
        try:
            r = ma.complete_login(CLIENT_ID, None, REDIRECT, code, verifier)
        except ma.AccountNotOwnMinecraft:
            return {"ok": False, "error": "Ce compte Microsoft ne possède pas Minecraft Java."}
        except ma.AzureAppNotPermitted:
            return {"ok": False, "error": "Application Azure pas encore approuvée par Mojang."}
        except Exception as e:
            return {"ok": False, "error": str(e)}
        c = cfg()
        c["ms"][r["name"].lower()] = {"refresh": r["refresh_token"]}
        save_cfg(c)
        return {"ok": True, "name": r["name"]}

    # ----- Installation, mise à jour, réparation -----
    def _set(self, **k):
        self._p.update(k)

    def _cb(self, base, span, label):
        mx = [1]
        return {
            "setStatus": lambda t: self._set(step=f"{label}…"),
            "setMax": lambda v: mx.__setitem__(0, max(v, 1)),
            "setProgress": lambda v: self._set(pct=int(base + span * v / mx[0])),
        }

    def _sync_mods(self, base, span):
        rev, mods = mod_source()
        d = GAME / "mods"
        d.mkdir(parents=True, exist_ok=True)
        want = {m["name"] for m in mods}
        for f in d.glob("*.jar"):
            if f.name not in want:
                f.unlink()
        for i, m in enumerate(mods):
            dst = d / m["name"]
            self._set(step=f"Mod {m['name']}…", pct=int(base + span * i / max(len(mods), 1)))
            if dst.exists() and m.get("sha256") and sha(dst) == m["sha256"]:
                continue
            if m.get("url"):
                with requests.get(m["url"], stream=True, timeout=60) as r, open(dst, "wb") as out:
                    r.raise_for_status()
                    shutil.copyfileobj(r.raw, out)
            else:
                shutil.copy(m["path"], dst)
        return rev

    def _run(self, kind):
        try:
            c = cfg()
            if kind == "repair":
                self._set(step="Nettoyage…", pct=0)
                for sub in ("versions", "libraries", "mods"):
                    shutil.rmtree(GAME / sub, ignore_errors=True)
                c.pop("version_id", None)
            if kind != "update":
                GAME.mkdir(parents=True, exist_ok=True)
                runtime.install_jvm_runtime(JAVA_RUNTIME, str(GAME), callback=self._cb(0, 25, "Java"))
                java = runtime.get_executable_path(JAVA_RUNTIME, str(GAME))
                mll.install.install_minecraft_version(MC_VERSION, str(GAME), callback=self._cb(25, 30, "Minecraft"))
                c["version_id"] = mod_loader.get_mod_loader(LOADER).install(
                    MC_VERSION, str(GAME), callback=self._cb(55, 25, LOADER), java=java)
                c["java"] = java
                c["loader"] = LOADER
                save_cfg(c)
            c["rev"] = self._sync_mods(80 if kind != "update" else 0, 20 if kind != "update" else 100)
            save_cfg(c)
            self._set(step="Terminé", pct=100)
        except Exception as e:
            (APP / "erreur.txt").write_text(traceback.format_exc(), encoding="utf-8")
            self._set(error=f"Erreur : {e} (détails dans {APP / 'erreur.txt'})")
        self._set(done=True)

    def start(self, kind):
        if not self._p["done"]:
            return
        self._p = {"step": "Démarrage…", "pct": 0, "done": False, "error": ""}
        threading.Thread(target=self._run, args=(kind,), daemon=True).start()

    def progress(self):
        return dict(self._p)

    def status(self):
        c = cfg()
        vid = c.get("version_id")
        ok = bool(vid) and c.get("loader") == LOADER and (GAME / "versions" / vid / f"{vid}.json").exists()
        try:
            rev = mod_source()[0]
        except Exception:
            rev = None
        return {"installed": ok, "update": ok and rev is not None and rev != c.get("rev")}

    # ----- Lancer le jeu -----
    def play(self, name, ms):
        c = cfg()
        vid = c.get("version_id")
        if not vid:
            return "Installe d'abord le jeu."
        user, uid, token = name, offline_uuid(name), "0"
        if ms:
            try:
                acc = c["ms"][name.lower()]
                r = ma.complete_refresh(CLIENT_ID, None, REDIRECT, acc["refresh"])
                acc["refresh"] = r["refresh_token"]
                save_cfg(c)
                user, uid, token = r["name"], r["id"], r["access_token"]
            except Exception:
                return "Session Microsoft expirée : reconnecte-toi avec Microsoft."
        ram = int(c.get("ram", 4))
        opts = {"username": user, "uuid": uid, "token": token, "launcherName": "HubAccueil",
                "jvmArguments": [f"-Xmx{ram}G", f"-Xms{min(ram, 2)}G"]}
        if c.get("java"):
            opts["executablePath"] = c["java"]
        cmd = command.get_minecraft_command(vid, str(GAME), opts)
        subprocess.Popen(cmd, cwd=GAME, creationflags=0x08000000 if os.name == "nt" else 0)
        return "Minecraft se lance…"

    # ----- Admin : mods -----
    def admin_list_mods(self):
        if SERVER_URL:
            return [m["name"] for m in mod_source()[1]]
        MODS_ADMIN.mkdir(parents=True, exist_ok=True)
        return [f.name for f in sorted(MODS_ADMIN.glob("*.jar"))]

    def admin_add_mods(self):
        files = file_dialog(True, ("Mods (*.jar)",))
        if SERVER_URL:
            for f in files:
                with open(f, "rb") as fh:
                    requests.post(SERVER_URL.rstrip("/") + "/api/admin/mods", files=[("files", (Path(f).name, fh))],
                                  headers={"X-Admin-Code": ADMIN_CODE}, timeout=300).raise_for_status()
        else:
            MODS_ADMIN.mkdir(parents=True, exist_ok=True)
            for f in files:
                shutil.copy(f, MODS_ADMIN / Path(f).name)
        return self.admin_list_mods()

    def admin_set_mods(self, names):
        if SERVER_URL:
            for n in self.admin_list_mods():
                if n not in names:
                    requests.delete(SERVER_URL.rstrip("/") + "/api/admin/mods/" + n,
                                    headers={"X-Admin-Code": ADMIN_CODE}, timeout=60)
        else:
            for f in MODS_ADMIN.glob("*.jar"):
                if f.name not in names:
                    f.unlink()
        return self.admin_list_mods()


if __name__ == "__main__":
    APP.mkdir(parents=True, exist_ok=True)
    webview.create_window("Hub Accueil", HTML.as_uri(), js_api=Api(), width=1100, height=760, min_size=(900, 600))
    webview.start(private_mode=False, storage_path=str(APP / "webview"))
