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
import re
import socket
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, unquote, urlparse

AQUI = os.path.dirname(os.path.abspath(__file__))

# Valores por defecto; se pueden cambiar en config.json (junto a este archivo).
CONFIG = {
    "adb": "adb",                 # ruta a adb(.exe) / path to adb(.exe); "adb" if it is in PATH
    "tv": "192.168.1.100:5555",   # IP:puerto del TV / TV IP:port
    "tv_mac": "",                 # MAC WiFi del TV; permite encontrarlo si cambia de IP / TV WiFi MAC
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
    # Pronto activar la recepcion de audio tipo bot-agente
}

_adb_lock = threading.Lock()

# --- Vigilante: vuelve a encontrar el TV si cambia de IP y corrige su reloj ---
CADA_REVISION = 60          # segundos entre revisiones
ESPERA_BUSQUEDA = 300       # minimo entre busquedas en la red si nadie usa el control
ESPERA_BUSQUEDA_USO = 30    # minimo entre busquedas si acaba de fallar un boton
ESPERA_HORA = 600           # minimo entre intentos de corregir la hora
HORA_MINIMA = 1577836800    # 2020-01-01 UTC: una fecha anterior indica un reloj sin ajustar

_despertar = threading.Event()
_ultima_busqueda = float("-inf")
_ultima_hora = float("-inf")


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
        _despertar.set()  # que el vigilante lo busque ya, sin esperar a la proxima revision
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


def normalizar_mac(mac):
    """'AA-BB-CC-1-DD-EE' y 'aa:bb:cc:01:dd:ee' -> 'aabbcc01ddee'."""
    return "".join(p.zfill(2) for p in re.split("[:-]", mac.strip().lower()) if p)


def leer_arp(texto):
    """Convierte la salida de 'arp -a' (Windows, Linux o macOS) en {ip: mac}."""
    tabla = {}
    for linea in texto.splitlines():
        ip = re.search(r"\b\d{1,3}(?:\.\d{1,3}){3}\b", linea)
        mac = re.search(r"\b[0-9a-fA-F]{1,2}(?:[:-][0-9a-fA-F]{1,2}){5}\b", linea)
        if ip and mac:
            tabla[ip.group()] = normalizar_mac(mac.group())
    return tabla


def tabla_arp():
    flags = 0x08000000 if os.name == "nt" else 0
    try:
        r = subprocess.run(["arp", "-a"], capture_output=True, timeout=10, creationflags=flags)
    except (OSError, subprocess.TimeoutExpired):
        return {}
    # Solo interesan IP y MAC (ASCII); las tildes de Windows no deben provocar un error.
    return leer_arp(r.stdout.decode("ascii", "replace"))


def _puerto_abierto(ip, puerto):
    try:
        with socket.create_connection((ip, puerto), timeout=0.6):
            return True
    except OSError:
        return False


def buscar_tv():
    """Busca en la red local (/24) el equipo con la MAC del TV y adb abierto. Devuelve 'IP:puerto' o None."""
    mac = normalizar_mac(CONFIG["tv_mac"])
    propia = ip_local()
    if not mac or propia.count(".") != 3:
        return None
    puerto = int(CONFIG["tv"].rpartition(":")[2])
    base = propia.rpartition(".")[0]
    ips = ["%s.%d" % (base, n) for n in range(1, 255)]
    with ThreadPoolExecutor(max_workers=64) as grupo:
        abiertas = [ip for ip, ok in zip(ips, grupo.map(lambda ip: _puerto_abierto(ip, puerto), ips)) if ok]
    tabla = tabla_arp()  # el sondeo anterior acaba de actualizarla
    for ip in abiertas:
        if tabla.get(ip) == mac:
            return "%s:%d" % (ip, puerto)
    return None


def ip_es_de_otro():
    """True si la IP configurada pertenece ahora a otro aparato (el router la reasigno)."""
    mac = normalizar_mac(CONFIG["tv_mac"])
    actual = tabla_arp().get(CONFIG["tv"].rpartition(":")[0]) if mac else None
    return actual is not None and actual != mac


def _shell_tv(orden):
    """Ejecuta una orden FIJA del programa en el TV. Devuelve su salida, o None si falla."""
    try:
        r = _ejecutar(["-s", CONFIG["tv"], "shell", orden], timeout=6)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return r.stdout.strip() if r.returncode == 0 else None


def conectar_tv():
    """Comprueba que el TV contesta de verdad ('adb devices' puede mostrar conexiones muertas)."""
    if _shell_tv("echo ok") == "ok":
        return True
    try:
        _ejecutar(["disconnect", CONFIG["tv"]], timeout=6)
        _ejecutar(["connect", CONFIG["tv"]], timeout=6)
    except (OSError, subprocess.TimeoutExpired):
        return False
    return _shell_tv("echo ok") == "ok"


def corregir_hora():
    """Si el reloj del TV volvio a 1970, le hace pedir la hora por internet otra vez.
    Con el reloj mal, la app Google TV del movil no conecta (la clave TLS 'aun no es valida')."""
    global _ultima_hora
    try:
        hora = int(_shell_tv("date +%s") or "")
    except ValueError:
        return False
    if hora >= HORA_MINIMA or time.monotonic() - _ultima_hora < ESPERA_HORA:
        return False
    if _shell_tv("settings get global auto_time") != "1":
        return False  # el usuario eligio la hora manual: no tocarla
    _ultima_hora = time.monotonic()
    _shell_tv("settings put global auto_time 0; sleep 1; settings put global auto_time 1")
    print("Reloj del TV en una fecha imposible: se pidio la hora por internet")
    return True


def revisar_tv(en_uso=False):
    """Una pasada del vigilante. Devuelve True si el TV contesta."""
    global _ultima_busqueda
    if ip_es_de_otro() or not conectar_tv():
        espera = ESPERA_BUSQUEDA_USO if en_uso else ESPERA_BUSQUEDA
        if time.monotonic() - _ultima_busqueda < espera:
            return False
        _ultima_busqueda = time.monotonic()
        nueva = buscar_tv()
        if not nueva:
            return False
        if nueva != CONFIG["tv"]:
            print("El TV cambio de direccion:", CONFIG["tv"], "->", nueva)
            CONFIG["tv"] = nueva
        if not conectar_tv():
            return False
    corregir_hora()
    return True


def vigilar_tv():
    en_uso = True  # al arrancar, buscar sin esperar
    while True:
        try:
            revisar_tv(en_uso)
        except Exception as e:  # el vigilante no debe morir por un fallo puntual
            print("Error revisando el TV:", e)
        en_uso = _despertar.wait(CADA_REVISION)
        _despertar.clear()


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
        threading.Thread(target=vigilar_tv, daemon=True).start()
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
