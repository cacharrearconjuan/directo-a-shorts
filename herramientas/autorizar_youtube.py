"""Autorizar YouTube para directo-a-shorts (una vez), para Linux o Mac con Python 3.
En Windows es más cómodo «Autorizar YouTube.bat».

    python3 herramientas/autorizar_youtube.py

Pide el Client ID y el Client secret, abre el navegador para entrar con la cuenta del canal
y escribe el token de refresco en la terminal (cópialo al secreto YT_REFRESH_TOKEN de GitHub).
"""
import base64
import hashlib
import http.server
import json
import secrets
import urllib.parse
import urllib.request
import webbrowser

CANAL = "UCK4h49E7Bol5DD-szyOgFgQ"   # Directo con Juan
SCOPE = "https://www.googleapis.com/auth/youtube.upload https://www.googleapis.com/auth/youtube.readonly"


def b64url(b):
    return base64.urlsafe_b64encode(b).decode().rstrip("=")


def main():
    client_id = input("Client ID: ").strip()
    client_secret = input("Client secret: ").strip()
    verifier = b64url(secrets.token_bytes(32))
    challenge = b64url(hashlib.sha256(verifier.encode()).digest())
    state = secrets.token_hex(16)
    recibido = {}

    class Manejador(http.server.BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802
            recibido.update(dict(urllib.parse.parse_qsl(urllib.parse.urlparse(self.path).query)))
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()
            self.wfile.write("<h2>Listo. Cierra esta pestaña y vuelve a la terminal.</h2>".encode())

        def log_message(self, *a):
            pass

    servidor = http.server.HTTPServer(("127.0.0.1", 0), Manejador)
    redirect = f"http://127.0.0.1:{servidor.server_port}/"
    url = "https://accounts.google.com/o/oauth2/v2/auth?" + urllib.parse.urlencode({
        "client_id": client_id, "redirect_uri": redirect, "response_type": "code", "scope": SCOPE,
        "access_type": "offline", "prompt": "select_account consent", "code_challenge": challenge,
        "code_challenge_method": "S256", "state": state})
    print("Se abre el navegador: entra con la cuenta del canal Directo con Juan y acepta.")
    print("Si no se abre, copia esta dirección en el navegador:\n" + url)
    webbrowser.open(url)
    servidor.handle_request()
    if recibido.get("state") != state or not recibido.get("code"):
        raise SystemExit(f"Google no dio permiso ({recibido.get('error', 'respuesta inesperada')})")
    datos = urllib.parse.urlencode({"code": recibido["code"], "client_id": client_id,
                                    "client_secret": client_secret, "redirect_uri": redirect,
                                    "grant_type": "authorization_code", "code_verifier": verifier}).encode()
    tok = json.load(urllib.request.urlopen("https://oauth2.googleapis.com/token", data=datos, timeout=30))
    if not tok.get("refresh_token"):
        raise SystemExit("Google no devolvió token de refresco: quita el acceso en myaccount.google.com/permissions y repite")
    for permiso in ("youtube.upload", "youtube.readonly"):     # al aceptar se pueden desmarcar
        if permiso not in str(tok.get("scope", "")):
            raise SystemExit(f"Falta el permiso {permiso}: repite y deja marcadas las dos casillas al aceptar")
    req = urllib.request.Request("https://www.googleapis.com/youtube/v3/channels?part=snippet&mine=true",
                                 headers={"Authorization": "Bearer " + tok["access_token"]})
    item = json.load(urllib.request.urlopen(req, timeout=30))["items"][0]
    if item["id"] != CANAL:
        raise SystemExit(f"OJO: has autorizado «{item['snippet']['title']}» ({item['id']}), no Directo con Juan. Repite.")
    print(f"\nCanal autorizado: {item['snippet']['title']}")
    print("Token de refresco (secreto YT_REFRESH_TOKEN de GitHub; no lo pegues en ningún chat):\n")
    print(tok["refresh_token"])


if __name__ == "__main__":
    main()
