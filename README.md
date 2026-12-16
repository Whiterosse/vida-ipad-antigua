# Panel para iPad viejo / Old-iPad panel

**ES** — Convierte un iPad viejo (probado en un iPad 4, iOS 10.3.3, cuyas apps ya no abren) en un panel siempre encendido, sin instalar nada en el iPad. Un pequeño servidor en Python corre en tu PC y el iPad lo abre desde Safari.

**EN** — Turns an old iPad (tested on an iPad 4 / iOS 10.3.3, where App Store apps no longer run) into an always-on panel with nothing installed on the tablet. A small Python server runs on your PC and the iPad opens it in Safari.

## Funciones / Features
- **Reloj / Clock**: big LED-style clock with the date.
- **Fotos / Photos**: slideshow of a local folder, advancing every 2 minutes (shuffled, cross-fade).
- **Control de TV / TV remote**: arrows, OK, back, home, menu, volume, mute, channel +/-, input, power, and shortcuts to open apps. Works on any Android TV / Android box reachable by `adb` over the network. Holding a button repeats it.

## Requisitos / Requirements
- Python 3.7+ (standard library only; [Pillow](https://pypi.org/project/pillow/) optional, shrinks photos for old tablets).
- `adb` (Android platform-tools) and an Android TV with network debugging on (`adb connect IP:5555`). Only needed for the remote.
- PC and iPad on the same WiFi.

## Uso / Usage
```
cp config.example.json config.json     # edit "adb" and "tv"
python server.py                       # Windows: double-click iniciar-panel.bat
```
The console prints `http://<PC-IP>:8080`. On the iPad open it in Safari → Share → **Add to Home Screen** (runs fullscreen). Shortcuts: `/#fotos`, `/#control`.

Put `.jpg/.png/.gif` files in `fotos/` (subfolders allowed).

Tips for an always-on tablet: keep it plugged in, low brightness, Auto-Lock = Never, Guided Access (triple-click Home) to pin the page.

## Seguridad / Security
No authentication: anyone on your LAN with the URL can use the remote. Do **not** expose the port to the internet. The server only accepts a fixed whitelist of key names and apps (see `TECLAS` and `APPS` in `server.py`); it never runs free-form commands, and photo paths are checked against directory traversal.

## Notas técnicas / Notes
- Frontend is plain ES5 + CSS (no frameworks, no `fetch`, no arrow functions) so iOS 10 Safari can run it.
- Edit `APPS` in `server.py` to launch other Android packages.
- Built with Claude (Anthropic) as pair-programming assistant.

## Licencia / License
MIT
