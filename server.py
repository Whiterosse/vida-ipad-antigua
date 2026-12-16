#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Panel para iPad viejo: reloj, galeria de fotos y control del TV Hyundai (por adb).

Solo usa la libreria estandar de Python. Pillow es opcional: si esta instalado, las fotos
se reducen a un tamano comodo para el iPad (pip install pillow).

Arranque:  python server.py      (o doble clic en iniciar-panel.bat)
En el iPad: abrir http://IP-DEL-PC:8080 en Safari y "Anadir a pantalla de inicio".
"""
import hashlib
import json
import mimetypes
import os
import socket
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, unquote, urlparse

AQUI = os.path.dirname(os.path.abspath(__file__))

# Valores por defecto; se pueden cambiar en config.json (junto a este archivo).
CONFIG = {
    "adb": "adb",                 # ruta a adb(.exe) / path to adb(.exe); "adb" if it is in PATH
    "tv": "192.168.1.100:5555",   # IP:puerto del TV / TV IP:port
    "puerto": 8080,
    "fotos": "fotos",
    "ancho_max": 1600,
}
try:
    with open(os.path.join(AQUI, "config.json"), encoding="utf-8") as f:
        CONFIG.update(json.load(f))
except FileNotFoundError:
    pass
except ValueError as e:
    print("config.json no es valido:", e)
    sys.exit(1)

FOTOS = os.path.join(AQUI, CONFIG["fotos"])
CACHE = os.path.join(AQUI, ".cache")
EXT_FOTO = (".jpg", ".jpeg", ".png", ".gif")

# Teclas permitidas (nombre -> KEYCODE de Android). Nada mas se acepta desde la red.
TECLAS = {
    "power": 26, "home": 3, "atras": 4, "menu": 82,
    "arriba": 19, "abajo": 20, "izquierda": 21, "derecha": 22, "ok": 23,
    "vol_mas": 24, "vol_menos": 25, "silencio": 164,
    "canal_mas": 166, "canal_menos": 167, "entrada": 178,
}
# Apps que se pueden abrir.
APPS = {
    "youtube": ["monkey", "-p", "com.google.android.youtube.tv", "-c", "android.intent.category.LAUNCHER", "1"],
    "tv": ["am", "start", "-n", "com.android.tv/com.android.tv.MainActivity"],
    "aptoide": ["monkey", "-p", "cm.aptoidetv.pt.top_tech", "-c", "android.intent.category.LAUNCHER", "1"],
    "play": ["monkey", "-p", "com.android.vending", "-c", "android.intent.category.LAUNCHER", "1"],
    "ajustes": ["am", "start", "-a", "android.settings.SETTINGS"],
}

_adb_lock = threading.Lock()


def _ejecutar(args, timeout=10):
    cmd = [CONFIG["adb"]] + list(args)
    flags = 0x08000000 if os.name == "nt" else 0  # sin ventana negra en Windows
    return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, creationflags=flags)


def adb_tv(args, repetir=False):
    """Ejecuta 'adb -s TV shell ...'. Devuelve (ok, mensaje).
    Si repetir=True (tecla mantenida) y adb esta ocupado, se descarta en vez de hacer cola."""
    if not _adb_lock.acquire(blocking=not repetir):
        return True, "ocupado"
    try:
        base = ["-s", CONFIG["tv"], "shell"] + list(args)
        for intento in (1, 2):
            try:
                r = _ejecutar(base)
            except FileNotFoundError:
                return False, "No encuentro adb.exe: revisa 'adb' en config.json"
            except subprocess.TimeoutExpired:
                r = None
            salida = ((r.stdout or "") + (r.stderr or "")).lower() if r else "timeout"
            if r and r.returncode == 0 and "error" not in salida and "offline" not in salida:
                return True, "ok"
            if intento == 1:  # reconectar y probar otra vez
                try:
                    _ejecutar(["connect", CONFIG["tv"]], timeout=6)
                except Exception:
                    pass
        return False, "El TV no responde"
    finally:
        _adb_lock.release()


def tv_conectado():
    try:
        r = _ejecutar(["devices"], timeout=5)
    except Exception:
        return False
    for linea in (r.stdout or "").splitlines():
        partes = linea.split()
        if len(partes) >= 2 and partes[0] == CONFIG["tv"] and partes[1] == "device":
            return True
    return False


def listar_fotos():
    out = []
    if os.path.isdir(FOTOS):
        for raiz, _dirs, archivos in os.walk(FOTOS):
            for nombre in archivos:
                if nombre.lower().endswith(EXT_FOTO):
                    ruta = os.path.join(raiz, nombre)
                    rel = os.path.relpath(ruta, FOTOS).replace(os.sep, "/")
                    out.append(rel)
    out.sort()
    return out


def ruta_segura(base, rel):
    """Convierte una ruta relativa de la URL en una ruta dentro de 'base', o None."""
    destino = os.path.realpath(os.path.join(base, *rel.split("/")))
    base_real = os.path.realpath(base)
    if destino == base_real or not destino.startswith(base_real + os.sep):
        return None
    return destino if os.path.isfile(destino) else None


def foto_reducida(ruta, ancho):
    """Devuelve la ruta de una copia reducida (si hay Pillow) o la original."""
    try:
        from PIL import Image, ImageOps
    except ImportError:
        return ruta
    try:
        st = os.stat(ruta)
        clave = hashlib.sha1(("%s|%s|%s|%s" % (ruta, st.st_mtime, st.st_size, ancho)).encode("utf-8")).hexdigest()
        destino = os.path.join(CACHE, clave + ".jpg")
        if os.path.isfile(destino):
            return destino
        os.makedirs(CACHE, exist_ok=True)
        with Image.open(ruta) as im:
            im = ImageOps.exif_transpose(im)
            if max(im.size) > ancho:
                im.thumbnail((ancho, ancho))
            im.convert("RGB").save(destino, "JPEG", quality=85)
        return destino
    except Exception as e:  # una foto danada no debe tumbar el panel
        print("No pude reducir", ruta, e)
        return ruta


class Manejador(BaseHTTPRequestHandler):
    server_version = "PanelIpad/1.0"

    def log_message(self, fmt, *args):  # menos ruido en la consola
        pass

    def _enviar(self, codigo, cuerpo, tipo, cache="no-store"):
        self.send_response(codigo)
        self.send_header("Content-Type", tipo)
        self.send_header("Content-Length", str(len(cuerpo)))
        self.send_header("Cache-Control", cache)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(cuerpo)

    def _json(self, datos, codigo=200):
        self._enviar(codigo, json.dumps(datos).encode("utf-8"), "application/json; charset=utf-8")

    def _archivo(self, ruta, cache):
        tipo = mimetypes.guess_type(ruta)[0] or "application/octet-stream"
        with open(ruta, "rb") as f:
            cuerpo = f.read()
        self._enviar(200, cuerpo, tipo, cache)

    def do_GET(self):
        url = urlparse(self.path)
        ruta = unquote(url.path)
        consulta = parse_qs(url.query)
        try:
            if ruta in ("/", "/index.html"):
                self._archivo(os.path.join(AQUI, "index.html"), "no-store")
            elif ruta == "/api/fotos":
                self._json({"fotos": listar_fotos()})
            elif ruta == "/api/estado":
                self._json({"tv": tv_conectado(), "hora": int(time.time())})
            elif ruta.startswith("/fotos/"):
                real = ruta_segura(FOTOS, ruta[len("/fotos/"):])
                if not real:
                    self._enviar(404, b"no existe", "text/plain")
                    return
                ancho = int(consulta.get("w", [CONFIG["ancho_max"]])[0])
                self._archivo(foto_reducida(real, max(400, min(ancho, 2560))), "max-age=3600")
            elif ruta == "/favicon.ico":
                self._enviar(204, b"", "image/x-icon")
            else:
                self._enviar(404, b"no existe", "text/plain")
        except (BrokenPipeError, ConnectionResetError):
            pass
        except Exception as e:
            print("Error en GET", ruta, e)
            try:
                self._json({"ok": False, "msg": "error interno"}, 500)
            except Exception:
                pass

    def do_POST(self):
        url = urlparse(self.path)
        ruta = unquote(url.path)
        consulta = parse_qs(url.query)
        try:
            if ruta == "/api/tecla":
                nombre = consulta.get("k", [""])[0]
                if nombre not in TECLAS:
                    self._json({"ok": False, "msg": "tecla desconocida"}, 400)
                    return
                ok, msg = adb_tv(["input", "keyevent", str(TECLAS[nombre])], repetir=("rep" in consulta))
                self._json({"ok": ok, "msg": msg})
            elif ruta == "/api/app":
                nombre = consulta.get("n", [""])[0]
                if nombre not in APPS:
                    self._json({"ok": False, "msg": "app desconocida"}, 400)
                    return
                ok, msg = adb_tv(APPS[nombre])
                self._json({"ok": ok, "msg": msg})
            else:
                self._enviar(404, b"no existe", "text/plain")
        except (BrokenPipeError, ConnectionResetError):
            pass
        except Exception as e:
            print("Error en POST", ruta, e)
            try:
                self._json({"ok": False, "msg": "error interno"}, 500)
            except Exception:
                pass


def ip_local():
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("8.8.8.8", 80))  # no envia nada: solo elige la interfaz
        return s.getsockname()[0]
    except OSError:
        return "IP-DEL-PC"
    finally:
        s.close()


def main():
    os.makedirs(FOTOS, exist_ok=True)
    print("Panel iPad")
    print("  TV:", CONFIG["tv"], "| adb:", CONFIG["adb"])
    print("  Fotos en:", FOTOS, "(%d encontradas)" % len(listar_fotos()))
    import shutil
    if not (os.path.isfile(CONFIG["adb"]) or shutil.which(CONFIG["adb"])):
        print("  AVISO: no encuentro adb; el control del TV no funcionara. Edita config.json.")
    else:
        try:
            _ejecutar(["connect", CONFIG["tv"]], timeout=6)
        except Exception:
            pass
    servidor = ThreadingHTTPServer(("0.0.0.0", int(CONFIG["puerto"])), Manejador)
    print()
    print("  En el iPad abre:  http://%s:%s" % (ip_local(), CONFIG["puerto"]))
    print("  (deja esta ventana abierta; Ctrl+C para cerrar)")
    try:
        servidor.serve_forever()
    except KeyboardInterrupt:
        print("\nCerrado.")


if __name__ == "__main__":
    main()
