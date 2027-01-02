"""Pruebas sin red: Twitch, YouTube, IA y estado con respuestas simuladas; detectores con
imágenes sintéticas; y el flujo completo de «procesar» con el análisis y el montaje simulados.

    python3 -m unittest discover -s tests -t .
"""
import contextlib
import copy
import io
import json
import os
import re
import shutil
import sys
import tempfile
import time
import unittest
from datetime import datetime, timedelta, timezone
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from shorts import estado as est  # noqa: E402
from shorts import ia, montaje, ordenes, perfiles, principal, red, seleccion, twitch, youtube  # noqa: E402

DATOS = os.path.join(os.path.dirname(os.path.abspath(__file__)), "datos")


def leer(nombre, modo="r"):
    with open(os.path.join(DATOS, nombre), modo, encoding=None if "b" in modo else "utf-8") as f:
        return f.read()


def resp(status=200, cuerpo=b"", cabeceras=None, error=""):
    if isinstance(cuerpo, (dict, list)):
        cuerpo = json.dumps(cuerpo).encode()
    elif isinstance(cuerpo, str):
        cuerpo = cuerpo.encode()
    return red.Resp(status, cuerpo, "", error, cabeceras or {})


class ConRed(unittest.TestCase):
    """Sustituye la red por una función que decide según la URL."""

    def setUp(self):
        self.peticiones = []
        self.rutas = {}

        def falso(url, cab, datos, metodo):
            self.peticiones.append((metodo, url, datos))
            for patron, r in self.rutas.items():
                if patron in url:
                    return r(url, cab, datos, metodo) if callable(r) else r
            return resp(0, error="URLError: gaierror")
        red.FALSO = falso
        ia.GOOGLE.update(ultima={}, agotados=set(), enfria={}, clave_mal=False, dia=None)   # cupos de Google: de cero
        self.sleep = mock.patch("time.sleep", lambda s: None)
        self.sleep.start()

    def tearDown(self):
        red.FALSO = None
        ia.GOOGLE.update(ultima={}, agotados=set(), enfria={}, clave_mal=False, dia=None)
        self.sleep.stop()


# --- Twitch ------------------------------------------------------------------------------

class TestTwitch(ConRed):
    def test_canal(self):
        self.rutas["gql.twitch.tv"] = resp(200, leer("gql_canal.json"))
        info = twitch.canal("cacharrearconjuan")
        self.assertFalse(info["en_directo"])
        self.assertEqual(info["vods"][0]["id"], "2958571882")
        self.assertEqual(info["vods"][0]["segundos"], 7056)
        self.assertEqual(info["vods"][0]["juego"], "Grand Theft Auto VI")

    def test_login_no_valido(self):
        with self.assertRaises(twitch.FalloTwitch):
            twitch.canal('x" } evil')

    def test_variantes(self):
        video, audio = twitch.elegir_variantes(leer("maestra.m3u8"))
        self.assertIn("/chunked/", video)
        self.assertIn("/audio_only/", audio)

    def test_terminado(self):
        from datetime import datetime, timezone
        vod = {"creado": "2026-12-14T14:40:21Z", "segundos": 7056}          # acaba a las 16:37:57
        luego = datetime(2026, 12, 14, 21, 0, tzinfo=timezone.utc)
        self.assertTrue(twitch.terminado(vod, {"en_directo": False}, ahora=luego))
        self.assertFalse(twitch.terminado(vod, {"en_directo": True, "directo_desde": "2026-12-14T14:40:00Z"}, ahora=luego))
        self.assertTrue(twitch.terminado(vod, {"en_directo": True, "directo_desde": "2026-12-14T20:00:00Z"}, ahora=luego))
        # Acabó hace 5 min: se espera por si era un corte y el directo sigue en el mismo VOD
        pronto = datetime(2026, 12, 14, 16, 43, tzinfo=timezone.utc)
        self.assertFalse(twitch.terminado(vod, {"en_directo": False}, ahora=pronto))
        self.assertTrue(twitch.terminado(vod, {"en_directo": False}, ahora=pronto + timedelta(minutes=12)))

    def test_urls_por_gql(self):
        self.rutas["gql.twitch.tv"] = resp(200, {"data": {"videoPlaybackAccessToken": {"value": "{\"a\":1}", "signature": "f"}}})
        self.rutas["usher.ttvnw.net"] = resp(200, leer("maestra.m3u8"))
        u = twitch.urls_hls("2958571882")
        self.assertIn("chunked", u["video"])
        self.assertIn("audio_only", u["audio"])


# --- YouTube -----------------------------------------------------------------------------

class TestYouTube(ConRed):
    def test_rss_y_busqueda(self):
        vids = youtube.leer_rss(leer("rss.xml"))
        self.assertEqual(len(vids), 3)
        self.assertEqual(youtube.buscar_directo("GTA 6 Modo Historia #23 | CAPITULO 4 | PS5",
                                                "2026-12-14T14:40:21Z", vids), "AXA3qZJ9saE")
        self.assertEqual(youtube.buscar_directo("gta 6 modo historia #22 | capítulo 4 | ps5 🔥",
                                                "2026-12-14T09:13:10Z", vids), "ljuCRRWw3sM")
        self.assertIsNone(youtube.buscar_directo("RE Requiem #1", "2026-12-14T09:13:10Z", vids))

    def test_token_invalid_grant(self):
        self.rutas["oauth2.googleapis.com"] = resp(400, {"error": "invalid_grant"})
        with mock.patch.dict(os.environ, {"YT_CLIENT_ID": "a", "YT_CLIENT_SECRET": "b", "YT_REFRESH_TOKEN": "c"}):
            with self.assertRaises(youtube.FalloYouTube) as cm:
                youtube.token_acceso()
        self.assertIn("En producción", str(cm.exception))

    def test_canal_equivocado(self):
        self.rutas["youtube/v3/channels"] = resp(200, {"items": [{"id": "UCotro", "snippet": {"title": "Cacharrear con Juan"}}]})
        with self.assertRaises(youtube.FalloYouTube):
            youtube.comprobar_canal("tok", "UCK4h49E7Bol5DD-szyOgFgQ")

    def test_subida(self):
        tmp = tempfile.NamedTemporaryFile(suffix=".mp4", delete=False)
        tmp.write(b"x" * 1000)
        tmp.close()
        self.rutas["upload/youtube/v3/videos"] = resp(200, b"", {"Location": "https://www.googleapis.com/subida/sesion"})
        self.rutas["googleapis.com/subida/sesion"] = resp(200, {"id": "abcdefghijk"})
        meta = youtube.metadatos("Título", "desc", ["GTA 6"], publicar_en="2026-12-16T20:00:00Z")
        self.assertEqual(meta["status"]["privacyStatus"], "private")
        self.assertEqual(meta["status"]["publishAt"], "2026-12-16T20:00:00Z")
        self.assertEqual(youtube.subir("tok", tmp.name, meta), "abcdefghijk")
        metodo, url, datos = self.peticiones[-1]
        self.assertEqual(metodo, "PUT")
        self.assertEqual(len(datos), 1000)
        os.unlink(tmp.name)


# --- IA ----------------------------------------------------------------------------------

CONF = principal.cargar_conf()
CONF["ignorar_inicio_s"] = 0      # los análisis de prueba son cortos
CONF["duracion"] = {"min": 25, "max": 55, "contexto_s": 0}   # las pruebas viejas, con los límites de antes


# El orden del juez con el que se escribieron las pruebas de la cascada (config.json puede cambiarlo)
JUEZ_ORDEN = ["gemini-hydrogen", "gemini-38", "gemini-helium", "gemini", "gemini-36", "groq-directo", "freellm",
              "gemini-lite"]


def respuesta_ia(momentos):
    return resp(200, {"choices": [{"message": {"content": json.dumps({"momentos": momentos})}}]})


class TestIA(ConRed):
    def setUp(self):
        super().setUp()
        self.env = mock.patch.dict(os.environ, {"SUPER_IA_URL": "https://super-ia.example/v1", "SUPER_IA_KEY": "k",
                                                "GROQ_API_KEY": "g"}, clear=False)
        self.env.start()
        os.environ.pop("OPENROUTER_API_KEY", None)
        os.environ.pop("SHORTS_IA", None)

    def tearDown(self):
        self.env.stop()
        super().tearDown()

    def test_respaldo_si_super_ia_apagada(self):
        self.rutas["super-ia.example"] = resp(0, error="URLError: ConnectionRefusedError")
        self.rutas["api.groq.com"] = respuesta_ia([])
        ctx = {}
        out = ia.pedir(CONF, "s", "c", ctx)
        self.assertEqual(out, {"momentos": []})
        self.assertEqual(ctx["usados"], ["groq-directo"])
        # La segunda vez ni se intenta la pasarela
        n = len(self.peticiones)
        ia.pedir(CONF, "s", "c", ctx)
        self.assertTrue(all("super-ia" not in u for _, u, _ in self.peticiones[n:]))

    def test_ingles_pasa_al_siguiente(self):
        malo = [{"inicio": "1:00", "fin": "1:40", "titulo": "Epic escape from the police now", "nota": 8}]
        bueno = [{"inicio": "1:00", "fin": "1:40", "titulo": "Una huida que se complica", "nota": 8}]
        self.rutas["super-ia.example"] = respuesta_ia(malo)
        self.rutas["api.groq.com"] = respuesta_ia(bueno)
        out = ia.pedir(CONF, "s", "c", {}, validar=seleccion.comprobar_idioma)
        self.assertEqual(out["momentos"][0]["titulo"], "Una huida que se complica")

    def test_sin_ninguna(self):
        with mock.patch.dict(os.environ, {"SUPER_IA_URL": "", "GROQ_API_KEY": ""}):
            with self.assertRaises(ia.FalloIA):
                ia.pedir(CONF, "s", "c", {})

    def test_json_con_razonamiento(self):
        self.assertEqual(ia.extraer_json('<think>bla {no}</think>```json\n{"a": 1}\n```'), {"a": 1})


# --- Selección ---------------------------------------------------------------------------

def analisis_falso(duracion=600):
    """10 min: partida salvo una cinemática de 200 a 260 s y el menú en 300-320 s."""
    vs = []
    for k in range(duracion // 20):
        t0 = k * 20
        hud = 0.0 if 200 <= t0 < 260 else 1.0
        vs.append({"t0": t0, "t1": t0 + 20, "n": 10, "hud": hud, "menu": 300 <= t0 < 320, "acc": float(k % 7),
                   "luz": 50.0, "vol": -30.0 + (k % 5), "pico": -10.0, "subidon": 9.0 if t0 == 100 else 0.0,
                   "textos": ["Te conviene acercarte a la maleta."] if t0 == 100 else []})
    return {"duracion": duracion, "paso": 20, "ventanas": vs, "hud": True,
            "misiones": [{"t": 305, "capitulo": 4, "mision": "Aventuras de canguro"}],
            "subtitulos": [{"t0": 101.0, "t1": 106.0, "texto": "Te conviene acercarte a la maleta."},
                           {"t0": 108.0, "t1": 110.0, "texto": "ao hacer tonterías."}]}


GTA = perfiles.para_juego("Grand Theft Auto VI")[1]


def momento(ini, fin, titulo="Una huida que se complica por momentos", **kw):
    m = {"inicio": ini, "fin": fin, "titulo": titulo, "gancho": "", "por_que": "", "tipo": "accion", "nota": 8,
         "spoiler": False, "cinematica": False, "sexual": False}
    m.update(kw)
    return m


class TestSeleccion(unittest.TestCase):
    def test_tiempos(self):
        self.assertEqual(seleccion.leer_tiempo("1:02:03"), 3723)
        self.assertEqual(seleccion.leer_tiempo("62:03"), 3723)
        self.assertIsNone(seleccion.leer_tiempo("hola"))
        self.assertEqual(seleccion.hms(3723), "1:02:03")

    def test_linea(self):
        texto = seleccion.Linea(analisis_falso()).texto(0, 600)
        self.assertIn("01:40 P", texto)
        self.assertIn("↑", texto)
        self.assertIn("03:20 C", texto)
        self.assertIn("05:00 M", texto)
        self.assertIn("Aventuras de canguro", texto)

    def test_validar(self):
        a = analisis_falso()
        self.assertIsNone(seleccion.validar(momento(90, 130), a, GTA, CONF))
        self.assertIn("cinemática", seleccion.validar(momento(205, 245), a, GTA, CONF))
        self.assertIn("menú", seleccion.validar(momento(290, 330), a, GTA, CONF))
        self.assertIn("inglés", seleccion.validar(momento(90, 130, "Best escape from the police now"), a, GTA, CONF))
        self.assertIn("spoiler", seleccion.validar(momento(90, 130, spoiler=True), a, GTA, CONF))
        m = momento(90, 200)
        self.assertIsNone(seleccion.validar(m, a, GTA, CONF))
        self.assertEqual(m["fin"] - m["inicio"], 55)                  # recortado al máximo
        m = momento(100, 105)
        seleccion.validar(m, a, GTA, CONF)
        self.assertEqual(m["fin"] - m["inicio"], 25)                  # alargado al mínimo

    def test_juego_sin_perfil_no_mira_hud(self):
        a = analisis_falso()
        for v in a["ventanas"]:
            v["hud"] = None
        self.assertIsNone(seleccion.validar(momento(205, 245), a, perfiles.DEFECTO, CONF))

    def test_elegir_separados(self):
        cands = [dict(momento(100, 130), puntos=90), dict(momento(150, 180), puntos=85),
                 dict(momento(400, 430), puntos=80)]
        elegidos, resto = seleccion.elegir(cands, 2, separacion=150)
        self.assertEqual([c["inicio"] for c in elegidos], [100, 400])
        self.assertEqual(resto[0]["inicio"], 150)

    def test_subtitulos_completos(self):
        subs = seleccion.subtitulos_para(analisis_falso(), 95, 130)
        self.assertEqual([s["texto"] for s in subs], ["Te conviene acercarte a la maleta."])
        self.assertEqual(subs[0]["t0"], 6.0)

    def test_tramos(self):
        self.assertEqual(seleccion.tramos(4000, 30), [(0, 1800), (1740, 3600), (3540, 4000)])


    def test_partida_por_segundos(self):
        linea = "0" * 100 + "1" * 60 + "00" + "1" * 30 + "m" + "1" * 40 + "?" * 20 + "0" * 50
        self.assertEqual(seleccion.tramo_de_partida(linea, 110, 150), (110, 150))       # hueco de 2 s vale
        self.assertEqual(seleccion.tramo_de_partida(linea, 150, 200), (150, 192))       # corta antes del menú
        self.assertEqual(seleccion.tramo_de_partida(linea, 90, 120), (100, 125))        # empieza en la partida
        self.assertIsNone(seleccion.tramo_de_partida(linea, 260, 300))                  # solo cinemática
        self.assertEqual(seleccion.tramo_de_partida("1" * 20 + "0" * 5 + "1" * 20, 5, 40), (5, 40))   # hasta 5 s vale
        self.assertIsNone(seleccion.tramo_de_partida("1" * 20 + "0" * 6 + "1" * 20, 5, 40))  # hueco de 6 s no
        self.assertIsNone(seleccion.tramo_de_partida("1" * 20 + "m" + "1" * 20, 5, 40))      # el menú, nunca
        a = analisis_falso()
        a["linea_hud"] = linea + "1" * 300
        m = momento(90, 120)
        self.assertIsNone(seleccion.validar(m, a, GTA, CONF))
        self.assertEqual((m["inicio"], m["fin"]), (100, 132))     # «fin» incluye su ventana (12 s)
        self.assertIn("partida", seleccion.validar(momento(262, 300), a, GTA, CONF))

    def test_clip_acaba_en_el_fallo(self):
        a = analisis_falso(900)
        a["fallos"] = [400.0]
        a["linea_hud"] = "1" * 398 + "fff" + "1" * 499
        m = momento(340, 380)
        self.assertIsNone(seleccion.validar(m, a, GTA, CONF))
        self.assertEqual(m["fin"], 404.0)                         # 4 s después del fallo
        self.assertEqual(m["fallo"], 400.0)
        self.assertGreaterEqual(m["fin"] - m["inicio"], 25)
        conf = dict(CONF, ignorar_inicio_s=300)
        self.assertEqual(seleccion.validar(momento(100, 140), a, GTA, conf), "arranque del directo")
        for v in a["ventanas"]:
            v["fallo"] = v["t0"] <= 400 < v["t1"]
        self.assertIn("[HAS FALLADO]", seleccion.Linea(a).texto(380, 420))

    def test_vision_por_super_ia(self):
        import json as _json
        import numpy as np
        from shorts import red, vision
        pedidos = []

        def falso(url, cab, datos, metodo):
            pedidos.append((url, datos))
            if "groq" in url or "openrouter" in url:
                return red.Resp(status=200, cuerpo=b'{"data": []}')
            if "super" in url:
                resp = {"model": "freellm", "choices": [{"message": {"content":
                        '{"descripcion": "Un tigre ataca al personaje en una casa", "accion": 9}'}}]}
                return red.Resp(status=200, cuerpo=_json.dumps(resp).encode())
            return red.Resp(status=404)
        viejo, red.FALSO = red.FALSO, falso
        env = dict(os.environ)
        os.environ.update(SUPER_IA_URL="https://super.example/v1", SUPER_IA_KEY="x")
        os.environ.pop("GROQ_API_KEY", None)
        os.environ.pop("OPENROUTER_API_KEY", None)
        try:
            v = vision.mirar([np.zeros((90, 160, 3), np.uint8)], CONF, lambda *_: None)
        finally:
            red.FALSO = viejo
            os.environ.clear()
            os.environ.update(env)
        self.assertEqual(v["accion"], 9)
        self.assertIn("tigre", v["descripcion"])
        url, datos = pedidos[0]
        datos = _json.loads(datos) if isinstance(datos, (bytes, str)) else datos
        self.assertIn("super.example", url)
        self.assertEqual(datos["model"], "freellm")
        self.assertEqual(datos["messages"][0]["content"][1]["type"], "image_url")

    def test_racha_de_fallos(self):
        a = analisis_falso(7000)
        # muere en 5878 (tras jugar), 6210 (con 4 s de pantalla de carga antes), 6282 y 6396
        linea = list("1" * 7000)
        for x in range(6199, 6203):
            linea[x] = "m"
        a["linea_hud"] = "".join(linea)
        g = seleccion.grupos_de_fallos([2856, 3102, 5878, 6210, 6282, 6396], 300, 420)
        self.assertEqual(g, [[2856, 3102], [5878, 6210, 6282, 6396]])
        r = seleccion.racha(g[1], a, CONF)
        self.assertEqual(len(r["trozos"]), 4)
        self.assertEqual(r["trozos"][0], [5867, 5880.5])
        self.assertEqual(r["trozos"][1][0], 6203)           # se salta la pantalla de carga
        self.assertLessEqual(sum(b - x for x, b in r["trozos"]), 60)
        self.assertIsNone(seleccion.racha([5878], a, CONF))  # un fallo solo no es racha
        self.assertFalse(seleccion.titular(r, a, CONF, {}, None))  # sin imagen no se toca

    def test_sin_datos_de_hud_no_vale(self):
        a = analisis_falso()
        for v in a["ventanas"]:
            if 80 <= v["t0"] < 140:
                v["hud"] = None
        self.assertIn("sin datos", seleccion.validar(momento(90, 130), a, GTA, CONF))

    def test_contenido_cabe(self):
        a = analisis_falso(900)
        for v in a["ventanas"]:
            v["textos"] = ["Una frase larguísima del juego que ocupa mucho espacio en la línea " * 3] * 3
        lin = seleccion.Linea(a)
        vod = {"titulo": "GTA 6 #23", "segundos": 900}
        largo = seleccion.contenido(vod, "GTA 6", lin, 0, 900, [])
        corto = seleccion.contenido(vod, "GTA 6", lin, 0, 900, [], maximo=6000)
        self.assertGreater(len(largo), 6000)
        self.assertLessEqual(len(corto), 6000)


class TestVarios(ConRed):
    def test_perfil_por_titulo(self):
        self.assertEqual(perfiles.para_juego("Just Chatting", "GTA 6 Modo Historia #23")[0], "gta6")
        self.assertEqual(perfiles.para_juego("", "gta 60 aniversario")[0], "")

    def test_metadatos_sin_angulos(self):
        meta = youtube.metadatos("Te quiero <3 | GTA 6", "Directo <3 > todo", ["a<b>", "GTA 6"])
        self.assertNotIn("<", json.dumps(meta))
        self.assertNotIn(">", json.dumps(meta))

    def test_openrouter_sin_google(self):
        ia._cache_modelos.clear()
        self.rutas["openrouter.ai/api/v1/models"] = resp(200, {"data": [
            {"id": "google/gemma-4-27b-it:free", "context_length": 131072},
            {"id": "qwen/qwen3-235b-a22b:free", "context_length": 131072},
            {"id": "deepseek/deepseek-chat-v3.1:free", "context_length": 64000},
            {"id": "openrouter/free", "context_length": 200000},
            {"id": "mistralai/mistral-small:free", "context_length": 16000}]})
        p = next(x for x in CONF["ia"]["proveedores"] if x["nombre"] == "openrouter")
        ids = ia.modelos_gratis(p)
        self.assertEqual(ids, ["deepseek/deepseek-chat-v3.1:free", "qwen/qwen3-235b-a22b:free"])
        self.rutas["openrouter.ai/api/v1/chat"] = resp(200, {"model": "google/gemma-4-27b-it:free", "choices": [
            {"message": {"content": "{\"momentos\": []}"}}]})
        with mock.patch.dict(os.environ, {"OPENROUTER_API_KEY": "k"}):
            with self.assertRaises(ia.FalloIA):
                ia._llamar(p, "s", "c")
        ia._cache_modelos.clear()

    def test_lista_hls(self):
        from shorts import hls
        texto = ("#EXTM3U\n#EXT-X-TARGETDURATION:10\n#EXTINF:10.000,\n0.ts\n#EXTINF:10.000,\n1-muted.ts\n"
                 "#EXTINF:4.500,\n2.ts\n#EXT-X-ENDLIST\n")
        lista = hls.Lista("https://cdn.example/abc/chunked/index-dvr.m3u8", texto)
        self.assertTrue(lista.terminada)
        self.assertEqual(lista.duracion, 24.5)
        self.assertEqual(lista.segmentos[1][2], "https://cdn.example/abc/chunked/1-muted.ts")
        ruta = os.path.join(tempfile.mkdtemp(), "t.m3u8")
        self.assertEqual(lista.escribir(12, 15, ruta), 10.0)
        with open(ruta, encoding="utf-8") as f:
            sub = f.read()
        self.assertIn("1-muted.ts", sub)
        self.assertNotIn("/0.ts", sub)
        self.assertNotIn("/2.ts", sub)
        self.assertIn("#EXT-X-ENDLIST", sub)
        shutil.rmtree(os.path.dirname(ruta), ignore_errors=True)


# --- Detectores --------------------------------------------------------------------------

class TestDetectores(unittest.TestCase):
    def test_minimapa_sintetico(self):
        import cv2
        import numpy as np
        from shorts import senales
        cfg = GTA["minimapa"]
        img = np.full((720, 1280), 40, np.uint8)
        self.assertFalse(senales.hay_minimapa(img, cfg))
        x0, x1, y0, y1 = int(cfg["izq"] * 1280), int(cfg["der"] * 1280), int(cfg["arriba"] * 720), int(cfg["abajo"] * 720)
        cv2.rectangle(img, (x0, y0), (x1, y1), 200, 2)
        self.assertTrue(senales.hay_minimapa(img, cfg))

    def test_lineas_de_texto(self):
        import cv2
        import numpy as np
        from shorts import senales
        img = np.zeros((126, 819), np.uint8)
        cv2.putText(img, "Te conviene acercarte a la maleta.", (150, 70), cv2.FONT_HERSHEY_SIMPLEX, 0.6, 255, 1,
                    cv2.LINE_AA)
        self.assertIsNotNone(senales.lineas_de_texto((img > 128).astype(np.uint8)))
        lado = np.zeros((126, 819), np.uint8)                       # botón del menú, a la derecha
        cv2.putText(lado, "ESTUDIO FOTOGRAFICO", (560, 70), cv2.FONT_HERSHEY_SIMPLEX, 0.6, 255, 1, cv2.LINE_AA)
        self.assertIsNone(senales.lineas_de_texto((lado > 128).astype(np.uint8)))
        rng = np.random.default_rng(1)
        ruido = cv2.dilate((rng.random((126, 819)) > 0.93).astype(np.uint8), np.ones((3, 3), np.uint8))
        self.assertIsNone(senales.lineas_de_texto(ruido))
        mancha = np.zeros((126, 819), np.uint8)
        mancha[10:100, 100:700] = 1
        self.assertIsNone(senales.lineas_de_texto(mancha))

    def test_has_fallado(self):
        import cv2
        import numpy as np
        from shorts import perfiles, senales
        conf = perfiles.PERFILES["gta6"]["fallo"]
        rojo = np.zeros((720, 1280, 3), np.uint8)
        rojo[:] = (20, 20, 150)                                   # BGR: pantalla teñida de rojo
        cv2.putText(rojo, "has fallado", (330, 400), cv2.FONT_HERSHEY_DUPLEX, 3.2, (255, 255, 255), 12)
        self.assertTrue(senales.es_fallo(rojo, conf))
        sin_texto = rojo.copy()
        sin_texto[:] = (20, 20, 150)
        self.assertFalse(senales.es_fallo(sin_texto, conf))      # una escena roja sin el cartel
        normal = np.full((720, 1280, 3), 90, np.uint8)
        cv2.putText(normal, "has fallado", (330, 400), cv2.FONT_HERSHEY_DUPLEX, 3.2, (255, 255, 255), 12)
        self.assertFalse(senales.es_fallo(normal, conf))         # texto blanco sin rojo
        fotos = [{"t": t, "fallo": t in (100, 101, 102, 300, 301)} for t in range(400)]
        self.assertEqual(senales.fallos(fotos), [100, 300])

    def test_linea_hud(self):
        from shorts import senales
        fotos = [{"t": 0.0, "hud": True}, {"t": 2.0, "hud": True}, {"t": 4.0, "hud": False},
                 {"t": 9.0, "hud": True, "menu": {"capitulo": 4}}, {"t": 10.0, "hud": True}]
        self.assertEqual(senales.linea_hud(fotos, 14), "1111000??m111?")

    def test_tsv_filtra_basura(self):
        from shorts import senales
        cab = "level\tpage_num\tblock_num\tpar_num\tline_num\tword_num\tleft\ttop\twidth\theight\tconf\ttext"
        filas = [cab,
                 "5\t1\t1\t1\t1\t1\t300\t10\t80\t30\t95\tTe",
                 "5\t1\t1\t1\t1\t2\t390\t10\t200\t30\t93\tconviene",
                 "5\t1\t1\t1\t1\t3\t600\t10\t200\t30\t91\tacercarte.",
                 "5\t1\t1\t1\t2\t1\t0\t60\t80\t30\t30\t»~|",
                 "5\t1\t1\t1\t3\t1\t20\t90\t100\t30\t88\tlejos"]
        self.assertEqual(senales.leer_tsv("\n".join(filas), 1200), "Te conviene acercarte.")

    def test_eventos(self):
        from shorts import senales
        fotos = [{"t": 10.0, "sub": "Te conviene acercarte"}, {"t": 12.0, "sub": "Te conviene acercarte."},
                 {"t": 14.0, "sub": "Te conviene acercarte."}, {"t": 30.0, "sub": "Otra frase distinta"}]
        ev = senales.eventos_subtitulos(fotos)
        self.assertEqual(len(ev), 2)
        self.assertEqual(ev[0]["texto"], "Te conviene acercarte.")
        self.assertEqual((ev[0]["t0"], ev[0]["t1"]), (10.0, 16.0))


class TestMontaje(unittest.TestCase):
    def test_ass(self):
        txt = montaje.ass("La huida {mal} 😬", [{"t0": 1, "t1": 3, "texto": "¡Hola!"}, {"t0": 5, "t1": 5.1, "texto": "x"}], 30)
        self.assertIn("Titulo,,0,0,0,,La huida (mal)", txt)
        self.assertNotIn("😬", txt)
        self.assertEqual(txt.count("Dialogue:"), 3)                   # marca, título y un subtítulo

    def test_sin_nudenet(self):
        with mock.patch.dict(sys.modules, {"nudenet": None}):
            ok, detalle = montaje.revisar_desnudos("no-existe.mp4")
        self.assertIsNone(ok)


# --- Estado y flujo completo ---------------------------------------------------------------

VOD = {"id": "2958571882", "titulo": "GTA 6 Modo Historia #23 | CAPITULO 4 | PS5", "segundos": 1200,
       "creado": est.iso(est.ahora() - timedelta(hours=3)), "juego": "Grand Theft Auto VI"}


class FlujoBase(ConRed):
    """Red, IA, análisis y montaje simulados (sin pruebas propias)."""

    def setUp(self):
        super().setUp()
        self.tmp = tempfile.mkdtemp()
        self.ruta = os.path.join(self.tmp, "_estado", "estado.json")
        self.trabajo = os.path.join(self.tmp, "trabajo")
        self.salida = os.path.join(self.tmp, "github_output")
        open(self.salida, "w").close()
        self.parches = [
            mock.patch.object(twitch, "canal", lambda login, n=10: {"vods": [copy.deepcopy(VOD)], "en_directo": False,
                                                                   "directo_desde": ""}),
            mock.patch.object(twitch, "urls_hls", lambda vid: {"video": "v.m3u8", "audio": "a.m3u8"}),
            mock.patch.object(youtube, "videos_del_canal", lambda cid: youtube.leer_rss(leer("rss.xml"))),
            mock.patch.dict(os.environ, {"GITHUB_OUTPUT": self.salida, "SUPER_IA_URL": "https://super-ia.example/v1",
                                         "SUPER_IA_KEY": "k", "GROQ_API_KEY": "", "PUBLICAR": "",
                                         "YT_CLIENT_ID": "a", "YT_CLIENT_SECRET": "b", "YT_REFRESH_TOKEN": "c",
                                         "TELEGRAM_TOKEN": "", "TELEGRAM_CHAT_ID": ""}),
        ]
        for p in self.parches:
            p.start()
        import shorts.senales as senales
        self.duracion = {"s": 600}
        self.p_analisis = mock.patch.object(senales, "analizar", lambda *a, **k: analisis_falso(self.duracion["s"]))
        self.p_analisis.start()

        def montar(entrada, inicio, duracion, titulo, subs, salida, registro=print, **_):
            os.makedirs(os.path.dirname(salida), exist_ok=True)
            with open(salida, "wb") as f:
                f.write(b"mp4" * 100)
            return salida
        self.p_montar = mock.patch.object(montaje, "montar", montar)
        self.p_montar.start()
        self.desnudos = {"ok": True}
        self.p_desnudos = mock.patch.object(montaje, "revisar_desnudos",
                                            lambda ruta, registro=print: (self.desnudos["ok"], "filtro simulado"))
        self.p_desnudos.start()
        self.rutas["super-ia.example"] = respuesta_ia([
            {"inicio": "01:30", "fin": "02:10", "titulo": "La huida por los tejados se complica", "nota": 8},
            {"inicio": "06:40", "fin": "07:20", "titulo": "Un golpe que sale regular", "nota": 7},
            {"inicio": "03:25", "fin": "04:00", "titulo": "Esto es una cinemática pura", "nota": 9}])
        self.rutas["oauth2.googleapis.com"] = resp(200, {"access_token": "tok"})
        self.rutas["youtube/v3/channels"] = resp(200, {"items": [{
            "id": CONF["youtube_canal"], "snippet": {"title": "Directo con Juan"},
            "contentDetails": {"relatedPlaylists": {"uploads": "UU" + CONF["youtube_canal"][2:]}}}]})
        self.ya_en_youtube = []
        self.rutas["youtube/v3/playlistItems"] = lambda u, c, d, m: resp(200, {"items": [
            {"snippet": {"title": t, "publishedAt": est.iso(est.ahora() - timedelta(hours=1)),
                         "resourceId": {"videoId": vid}}} for t, vid in self.ya_en_youtube]})
        self.subidas = []

        def inicio_subida(url, cab, datos, metodo):
            self.subidas.append(json.loads(datos))
            return resp(200, b"", {"Location": "https://www.googleapis.com/subida/s"})
        self.rutas["upload/youtube/v3/videos"] = inicio_subida
        self.rutas["googleapis.com/subida/s"] = lambda u, c, d, m: resp(200, {"id": f"vid{len(self.subidas):08d}"})

    def tearDown(self):
        for p in self.parches + [self.p_analisis, self.p_montar, self.p_desnudos]:
            p.stop()
        shutil.rmtree(self.tmp, ignore_errors=True)
        super().tearDown()

    def salida_github(self):
        with open(self.salida, encoding="utf-8") as f:
            return f.read()

    def ronda(self):
        principal.mirar(CONF, self.ruta)
        principal.marcar(CONF, self.ruta, VOD["id"])
        return principal.procesar(CONF, self.ruta, VOD["id"], self.trabajo)


class TestFlujo(FlujoBase):
    def test_mirar(self):
        principal.mirar(CONF, self.ruta)
        self.assertIn(f"vod={VOD['id']}", self.salida_github())

    def test_ronda_nunca_sube_aunque_quede_publicar(self):
        """El modo que subía solo se quitó el 20-dic: la ronda solo propone ideas, aunque alguien deje PUBLICAR=si."""
        from shorts import ordenes
        mandados = []
        with mock.patch.dict(os.environ, {"PUBLICAR": "si"}), \
                mock.patch.object(ordenes, "mandar", lambda txt, *a, **k: mandados.append(txt)), \
                mock.patch.object(ordenes, "mandar_video", lambda *a, **k: True):
            v = self.ronda()
        self.assertEqual(v["estado"], "ideas")
        self.assertEqual(self.subidas, [])
        self.assertEqual(len(v["ideas"]), 2)                               # la cinemática se descarta
        self.assertTrue(any("La huida por los tejados" in m for m in mandados))

    def test_prueba_privada_sube_en_privado(self):
        v = principal.prueba(CONF, VOD["id"], self.trabajo, subir_privado=True)
        self.assertEqual(len(self.subidas), 2)
        self.assertTrue(all(s["status"]["privacyStatus"] == "private" for s in self.subidas))
        self.assertIn("watch?v=AXA3qZJ9saE", self.subidas[0]["snippet"]["description"])
        self.assertTrue(self.subidas[0]["snippet"]["title"].endswith("| GTA 6"))
        self.assertTrue(all(m.get("youtube") for m in v["momentos"]))

    def test_prueba_sin_filtro_no_sube(self):
        self.desnudos["ok"] = None
        principal.prueba(CONF, VOD["id"], self.trabajo, subir_publico=True)
        self.assertEqual(self.subidas, [])

    def test_prueba_desnudos_cambia_por_reserva(self):
        self.duracion["s"] = 1200
        self.rutas["super-ia.example"] = respuesta_ia([
            {"inicio": "01:30", "fin": "02:10", "titulo": "La huida por los tejados se complica", "nota": 8},
            {"inicio": "06:40", "fin": "07:20", "titulo": "Un golpe que sale regular", "nota": 7},
            {"inicio": "15:00", "fin": "15:40", "titulo": "Persecución por la playa a toda pastilla", "nota": 6}])
        llamadas = []

        def filtro(ruta, registro=print):
            llamadas.append(ruta)
            return (False, "desnudo") if len(llamadas) == 1 else (True, "ok")
        with mock.patch.object(montaje, "revisar_desnudos", filtro):
            v = principal.prueba(CONF, VOD["id"], self.trabajo, subir_privado=True)
        self.assertEqual(len([m for m in v["momentos"] if m.get("descartado")]), 1)
        self.assertEqual(len(self.subidas), 2)

    def test_prueba_canal_equivocado_no_sube(self):
        self.rutas["youtube/v3/channels"] = resp(200, {"items": [{"id": "UCotro", "snippet": {"title": "Otro"}}]})
        v = principal.prueba(CONF, VOD["id"], self.trabajo, subir_privado=True)
        self.assertEqual(self.subidas, [])
        self.assertIn("canal", v["error"])

    def test_prueba_ya_subido_no_repite(self):
        # Una ejecución anterior subió el primero y murió antes de guardar el estado
        self.ya_en_youtube = [("La huida por los tejados se complica | GTA 6", "vidAnterior")]
        v = principal.prueba(CONF, VOD["id"], self.trabajo, subir_publico=True)
        self.assertEqual(len(self.subidas), 1)
        self.assertEqual(v["momentos"][0]["youtube"], "vidAnterior")

    def test_prueba_todo_descartado_sin_reserva(self):
        self.desnudos["ok"] = False
        v = principal.prueba(CONF, VOD["id"], self.trabajo)
        self.assertEqual(v["estado"], "sin_momentos")

    def test_ia_caida_reintenta(self):
        self.rutas["super-ia.example"] = resp(0, error="URLError: ConnectionRefusedError")
        v = self.ronda()
        self.assertEqual(v["estado"], "pendiente_ia")
        self.assertIsNotNone(v.get("siguiente"))
        # el análisis queda guardado para no repetirlo
        self.assertIsNotNone(est.cargar_analisis(self.ruta, VOD["id"]))

    def test_prueba_con_momento_sin_ia(self):
        self.rutas.pop("super-ia.example", None)                     # sin IA
        v = principal.prueba(CONF, VOD["id"], self.trabajo, momento="0:01:40")
        self.assertEqual([m["inicio"] for m in v["momentos"]], [100])
        self.assertTrue(os.path.exists(os.path.join(self.trabajo, "salida", f"short_{VOD['id']}_1.mp4")))
        self.assertFalse(any("super-ia" in u for _, u, _ in self.peticiones))

    def test_sin_ninguna_idea_avisa(self):
        from shorts import ordenes
        self.rutas["super-ia.example"] = respuesta_ia([])
        mandados = []
        with mock.patch.object(ordenes, "mandar", lambda txt, *a, **k: mandados.append(txt)):
            v = self.ronda()
        self.assertEqual(v["estado"], "sin_momentos")
        self.assertEqual(len([m for m in mandados if m.startswith("😕") and "#23" in m]), 1)




class TestOrdenes(unittest.TestCase):
    def setUp(self):
        from datetime import datetime, timezone
        from shorts import ordenes
        self.o = ordenes
        self.ahora = datetime(2026, 12, 17, 13, 0, tzinfo=timezone.utc)      # jueves, 14:00 en Madrid

    def test_fechas(self):
        c = lambda t: self.o.leer_cuando(t, self.ahora)  # noqa: E731
        self.assertEqual(c("hoy 19:00"), "2026-12-17T18:00:00Z")
        self.assertEqual(c("mañana"), "2026-12-18T18:00:00Z")                 # 19:00 por defecto
        self.assertEqual(c("sábado 21:30"), "2026-12-19T20:30:00Z")
        self.assertEqual(c("sabado 19h"), "2026-12-19T18:00:00Z")
        self.assertEqual(c("jueves 10:00"), "2026-12-24T09:00:00Z")           # hoy ya pasó: el próximo
        self.assertEqual(c("24/12 12:00"), "2026-12-24T11:00:00Z")
        self.assertIsNone(c("ya"))
        with self.assertRaises(self.o.FechaMal):
            c("hoy 10:00")

    def test_interpretar(self):
        orden, pedidos = self.o.interpretar("/subir 1 hoy 19:00, 3 5 sábado 19:00, 2 ya")
        self.assertEqual(orden, "subir")
        self.assertEqual(pedidos, ([([1], "hoy 19:00"), ([3, 5], "sábado 19:00"), ([2], "ya")], "", False))
        # Título dentro de /subir, como lo escribe Juan
        self.assertEqual(self.o.interpretar("/subir 2 Viernes 19:00 titulo incorrecto. Coche volcado, robo bolsas"),
                         ("subir", ([([2], "Viernes 19:00")], "Coche volcado, robo bolsas", False)))
        self.assertEqual(self.o.interpretar("/subir 4 Sabado 19:00 Titulo seria. Persigo a Halifax"),
                         ("subir", ([([4], "Sabado 19:00")], "Persigo a Halifax", False)))
        self.assertEqual(self.o.interpretar("/subir 4 sábado 19:00 título: persigo a Halifax"),
                         ("subir", ([([4], "sábado 19:00")], "Persigo a Halifax", False)))
        with self.assertRaises(self.o.FechaMal):
            self.o.interpretar("/subir 3 4 sábado 19:00 título: Uno para dos")
        self.assertEqual(self.o.interpretar("/subir 2 viernes 19:00 igual"), ("subir", ([([2], "viernes 19:00")], "", True)))
        self.assertEqual(self.o.interpretar("/cancelar 3"), ("cancelar", [3]))
        self.assertEqual(self.o.interpretar("/cola"), ("cola", None))
        self.assertEqual(self.o.interpretar("/personaje Halifax: jefe del muelle"), ("personaje", ("Halifax", "jefe del muelle")))
        self.assertEqual(self.o.interpretar("/personaje Pete - piloto"), ("personaje", ("Pete", "piloto")))

    def test_choque_y_cancelar(self):
        from datetime import datetime, timezone
        ahora = datetime(2026, 12, 18, 15, 0, tzinfo=timezone.utc)
        e = {"ideas_vod": "X", "vods": {"X": {"ideas": [
            {"n": 1, "titulo": "Uno", "estado": "propuesta", "trozos": [[1, 2]], "inicio": 1, "fin": 2},
            {"n": 2, "titulo": "Dos", "estado": "propuesta", "trozos": [[1, 2]], "inicio": 1, "fin": 2}]}}}
        prog = [{"id": "abc", "titulo": "Avioneta | GTA 6", "publicar_en": "2026-12-18T18:00:00Z"}]
        r = self.o.atender(e, ["/subir 1 hoy 19:00"], ahora, prog)
        self.assertIn("ya sale el Short «Avioneta | GTA 6»", r[0])
        self.assertEqual(e["vods"]["X"]["ideas"][0]["estado"], "propuesta")
        r = self.o.atender(e, ["/subir 1 hoy 19:00 igual"], ahora, prog)
        self.assertEqual(e["vods"]["X"]["ideas"][0]["estado"], "en_cola")
        r = self.o.atender(e, ["/subir 2 hoy 19:00"], ahora, [])      # choca con la 1, ya en cola
        self.assertIn("ya sale el Short «Uno»", r[0])
        r = self.o.atender(e, ["/cancelar 1"], ahora)
        self.assertEqual(e["vods"]["X"]["ideas"][0]["estado"], "propuesta")
        self.assertIn("Avioneta", self.o.texto_cola(e, prog, ahora))
        self.assertEqual(self.o.interpretar("/subir 3 y 4 Domingo 19:00 y Lunes 19:00"),
                         ("subir", ([([3], "Domingo 19:00"), ([4], "Lunes 19:00")], "", False)))
        self.assertEqual(self.o.interpretar("/subir 3 domingo 19:00 y 4 lunes 20:00"),
                         ("subir", ([([3], "domingo 19:00"), ([4], "lunes 20:00")], "", False)))
        self.assertEqual(self.o.interpretar("/subir 3 y 4 domingo 19:00"), ("subir", ([([3, 4], "domingo 19:00")], "", False)))
        with self.assertRaises(self.o.FechaMal):
            self.o.interpretar("/subir 3 4 5 domingo y lunes")
        self.assertEqual(self.o.interpretar("/no 2 4 tiroteo sin gracia"), ("no", ([2, 4], "tiroteo sin gracia")))
        self.assertEqual(self.o.interpretar("/titulo 3 La osa ataca 🐻"), ("titulo", (3, "La osa ataca 🐻")))
        self.assertIsNone(self.o.interpretar("hola"))

    def test_atender(self):
        e = {"vods": {"9": {"titulo": "GTA", "ideas": self.o.crear_ideas(
            [{"inicio": 400 + 100 * k, "fin": 450 + 100 * k, "titulo": f"Idea {k}"} for k in range(4)])}},
             "ideas_vod": "9"}
        r = self.o.atender(e, ["/subir 1 hoy 19:00, 2 ya", "/no 3 persecución sin más", "/titulo 4 Nuevo",
                               "/subir 9 mañana"], self.ahora)
        ideas = {i["n"]: i for i in e["vods"]["9"]["ideas"]}
        self.assertEqual(ideas[1]["estado"], "en_cola")
        self.assertEqual(ideas[1]["publicar_en"], "2026-12-17T18:00:00Z")
        self.assertIsNone(ideas[2]["publicar_en"])
        self.assertEqual(ideas[3]["estado"], "descartada")
        self.assertEqual(ideas[4]["titulo"], "Nuevo")
        self.assertIn("persecución sin más", e["gustos"]["no"][0])
        self.assertTrue(any("No hay idea 9" in x for x in r))
        self.assertEqual([i["n"] for i in self.o.en_cola(e)[1]], [1, 2])
        self.assertIn("DESCARTADO", self.o.texto_gustos(e))
        self.assertIn("twitch.tv/videos/9?t=0h06m40s", self.o.mensaje_ideas("9", "GTA", e["vods"]["9"]["ideas"]))


class TestContexto(unittest.TestCase):
    def test_da_contexto_antes(self):
        a = analisis_falso(900)
        a["linea_hud"] = "0" * 390 + "1" * 510
        conf = dict(CONF, duracion={"min": 30, "max": 90, "contexto_s": 15}, ignorar_inicio_s=300)
        m = seleccion.dar_contexto({"inicio": 400.0, "fin": 440.0}, a, conf)
        self.assertEqual(m["inicio"], 390.0)          # solo hasta donde hay partida
        self.assertEqual(m["fin"], 442.0)
        m = seleccion.dar_contexto({"inicio": 500.0, "fin": 588.0}, a, conf)
        self.assertEqual(m["inicio"], 500.0)          # ya está en el máximo: no crece


class TestBuscarDirecto(unittest.TestCase):
    def test_buscar(self):
        from shorts import ordenes
        vods = [{"id": "111", "titulo": "GTA 6 Modo Historia #21 | CAPITULO 4", "creado": "2026-12-13T19:00:00Z"},
                {"id": "2958426541", "titulo": "GTA 6 Modo Historia #22 | CAPITULO 4", "creado": "2026-12-14T15:00:00Z"},
                {"id": "333", "titulo": "Resident Evil Requiem parte 9", "creado": "2026-12-15T19:00:00Z"}]
        self.assertEqual(ordenes.buscar_directo("21", vods)[0]["id"], "111")
        self.assertEqual(ordenes.buscar_directo("#22", vods)[0]["id"], "2958426541")
        self.assertEqual(ordenes.buscar_directo("9", vods)[0]["id"], "333")        # «parte 9», sin «#»
        self.assertEqual(ordenes.buscar_directo("último", vods)[0]["id"], "333")
        self.assertEqual(ordenes.buscar_directo("14/12", vods)[0]["id"], "2958426541")
        self.assertEqual(ordenes.buscar_directo("2958426541", vods)[0]["id"], "2958426541")
        self.assertEqual(ordenes.buscar_directo("resident", vods)[0]["id"], "333")
        self.assertIsNone(ordenes.buscar_directo("30", vods)[0])


class TestPalabras(unittest.TestCase):
    def test_prohibidas(self):
        self.assertEqual(seleccion.palabras_prohibidas("Pete me la lía: entrego cocaína a ras de mar ✈️"), "cocaína")
        self.assertEqual(seleccion.palabras_prohibidas("Me estampo en moto y salgo disparado 💀"), "")
        self.assertEqual(seleccion.palabras_prohibidas("Escapo con la droga"), "droga")


class TestNovedades18dic(unittest.TestCase):
    def test_mosaico_3x3(self):
        import numpy as np
        from shorts import vision
        img = np.zeros((360, 640, 3), np.uint8)
        self.assertEqual(vision.mosaico([img] * 9).shape[:2], (225 * 3, 400 * 3))
        self.assertEqual(vision.mosaico([img] * 4).shape[:2], (270 * 2, 480 * 2))
        self.assertEqual(vision.mosaico([img] * 5).shape[:2], (225 * 2, 400 * 3))
        self.assertEqual(vision.mosaico([img] * 12).shape[:2], (225 * 3, 400 * 4))
        self.assertEqual(vision.mosaico([img] * 25).shape[:2], (216 * 4, 384 * 5))

    def test_mezclar(self):
        import importlib.util
        spec = importlib.util.spec_from_file_location("mezclar", "herramientas/mezclar.py")
        mz = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mz)
        base = {"telegram": {"offset": 1}, "vods": {"A": {"estado": "pedido", "ideas": [{"n": 1, "estado": "propuesta"}]}}}
        mio = {"telegram": {"offset": 1}, "ideas_vod": "A", "vods": {"A": {"estado": "ideas", "ideas": [
            {"n": 1, "estado": "propuesta"}, {"n": 2, "estado": "propuesta"}]}}}
        suyo = {"telegram": {"offset": 7}, "vods": {"A": {"estado": "pedido", "ideas": [{"n": 1, "estado": "en_cola"}]},
                                                     "B": {"estado": "ideas"}}}
        r = mz.mezclar(base, mio, suyo)
        self.assertEqual(r["telegram"]["offset"], 7)
        self.assertEqual(r["ideas_vod"], "A")
        self.assertEqual(r["vods"]["A"]["estado"], "ideas")
        self.assertEqual([(i["n"], i["estado"]) for i in r["vods"]["A"]["ideas"]], [(1, "en_cola"), (2, "propuesta")])
        self.assertIn("B", r["vods"])

    def test_personajes(self):
        from shorts import seleccion
        conf = {"personajes": {"Halifax": "jefe del muelle", "Pete": ""}}
        linea = seleccion._personajes_del_tramo(conf, ["¡Halifax, espera!", "vamos"])
        self.assertIn("Halifax (jefe del muelle)", linea)
        self.assertNotIn("Pete", linea)
        self.assertEqual(seleccion._personajes_del_tramo(conf, ["nada"]), "")

    def test_latido(self):
        import os
        from shorts import principal, ordenes
        mandados = []
        viejo, ordenes.mandar = ordenes.mandar, mandados.append
        try:
            e = {"latido": {"cron": "2020-01-01T00:00:00Z"}}
            os.environ["RONDA_DE"] = "schedule"
            principal._latido(e)
            principal._latido(e)                        # avisa una sola vez
            self.assertEqual(len(mandados), 1)
            os.environ["RONDA_DE"] = "ronda"
            principal._latido(e)
            self.assertEqual(len(mandados), 2)
            self.assertNotIn("avisado", e["latido"])
        finally:
            ordenes.mandar = viejo
            os.environ.pop("RONDA_DE", None)


class TestSegundaAuditoria(unittest.TestCase):
    def _mz(self):
        import importlib.util
        spec = importlib.util.spec_from_file_location("mezclar", "herramientas/mezclar.py")
        mz = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mz)
        return mz

    def test_mezcla_borrados_offset_y_numeros(self):
        mz = self._mz()
        base = {"telegram": {"offset": 5}, "gustos": {"si": ["a", "b"]}, "vods": {"A": {"ideas": [{"n": 1, "inicio": 0, "fin": 9}]}}}
        mio = {"telegram": {"offset": 9}, "gustos": {"si": ["b", "c"]},
               "vods": {"A": {"ideas": [{"n": 1, "inicio": 0, "fin": 9}, {"n": 2, "inicio": 100, "fin": 150}]}}}
        suyo = {"telegram": {"offset": 7}, "gustos": {"si": ["a", "b", "d"]},
                "vods": {"A": {"ideas": [{"n": 1, "inicio": 0, "fin": 9}, {"n": 2, "inicio": 500, "fin": 560}]}}}
        r = mz.mezclar(base, mio, suyo)
        self.assertEqual(r["telegram"]["offset"], 9)
        self.assertEqual(r["gustos"]["si"], ["b", "d", "c"])          # «a» borrado en mi lado no resucita
        self.assertEqual([(i["n"], i["inicio"]) for i in r["vods"]["A"]["ideas"]], [(1, 0), (2, 500), (3, 100)])

    def test_igual_en_titulo_no_cuenta(self):
        from shorts import ordenes as o
        self.assertEqual(o.interpretar("/subir 4 sábado 19:00 título: Me da igual"),
                         ("subir", ([([4], "sábado 19:00")], "Me da igual", False)))

    def test_choque_con_margen_y_formatos(self):
        from shorts import ordenes as o
        e = {"vods": {}}
        prog = [{"id": "x", "titulo": "Otro", "publicar_en": "2026-12-19T17:30:00.000Z"}]
        self.assertEqual(o.choque_detalle(e, prog, "2026-12-19T18:00:00Z", margen_short=59)["titulo"], "Otro")
        self.assertIsNone(o.choque_detalle(e, prog, "2026-12-19T20:00:00Z", margen_short=59))

    def test_reintentos(self):
        from shorts import principal, ordenes as o
        mandados = []
        viejo, o.mandar = o.mandar, mandados.append
        try:
            i = {"n": 2, "titulo": "T", "estado": "en_cola"}
            principal._fallo_idea(i, "subir", "error 500")
            self.assertIn("reintentar_en", i)
            self.assertFalse(o._lista(i))                           # espera antes de reintentar
            principal._fallo_idea(i, "subir", "error 500")
            principal._fallo_idea(i, "subir", "error 500")
            self.assertEqual(i["estado"], "frenada")
            self.assertEqual(len(mandados), 2)                      # primer aviso y el de parada
        finally:
            o.mandar = viejo

    def test_pedido_colgado(self):
        from shorts import principal, ordenes as o
        mandados = []
        viejo, o.mandar = o.mandar, mandados.append
        try:
            e = {"vods": {"A": {"estado": "pedido", "pedido_en": "2020-01-01T00:00:00Z", "titulo": "#18"}}}
            principal._pedidos_colgados(e)
            self.assertEqual(e["vods"]["A"]["estado"], "error")
            self.assertEqual(len(mandados), 1)
        finally:
            o.mandar = viejo


class TestFuenteYouTube(unittest.TestCase):
    def test_tramo_y_origen(self):
        import os, tempfile
        from shorts import fuente, hls
        v = {"yt_tramos": [["A", -1.0, 3600], ["B", -3700.0, 1800]]}
        self.assertEqual(fuente._tramo_youtube(v, 100, 160), ("A", -1.0))
        self.assertEqual(fuente._tramo_youtube(v, 3800, 3860), ("B", -3700.0))
        self.assertEqual(fuente._tramo_youtube(v), (None, None))       # partido en dos: entero no
        self.assertEqual(fuente._tramo_youtube({"yt_tramos": [["A", 2.0, 99]]}), ("A", 2.0))
        d = tempfile.mkdtemp()
        ruta = os.path.join(d, "l.m3u8")
        with open(ruta, "w") as f:
            f.write("#EXTM3U\n#X-ORIGEN:2822.000\n#EXTINF:6.0,\ns0.ts\n#EXTINF:6.0,\ns1.ts\n#EXT-X-ENDLIST\n")
        lista = hls.cargar(ruta)
        self.assertEqual(lista.segmentos[0][0], 2822.0)
        self.assertEqual(lista.escribir(2829, 2833, os.path.join(d, "t.m3u8")), 2828.0)

    def test_sin_proxy_usa_twitch(self):
        import os
        from shorts import fuente, twitch
        viejo = twitch.urls_hls
        twitch.urls_hls = lambda vid: {"video": "tw", "audio": "tw"}
        os.environ.pop("YT_PROXY", None)
        try:
            u = fuente.urls({"fuente_directos": "youtube"}, {"id": "1"}, {"yt_tramos": [["A", 0.0, 10]]})
            self.assertEqual(u["fuente"], "twitch")
        finally:
            twitch.urls_hls = viejo


class TestAnalisisDeYouTube(unittest.TestCase):
    """19-dic: el #16, sacado de YouTube, se quedó sin ideas: un fotograma cada 6 s (sus fotogramas clave) y a
    480p (4 subtítulos en 3 h), así que se descartaron todos los momentos y no se avisó."""

    def test_twitch_primero_para_analizar(self):
        from shorts import fuente
        vod, v = {"id": "123", "segundos": 600}, {"yt_tramos": [["A", 1.0, 610]]}
        llamadas = []

        def espejo(*a, **k):
            llamadas.append((a[0], a[3], k.get("alto")))
            return "yt.m3u8"
        fuente._espejos.clear()
        with mock.patch.dict(os.environ, {"YT_PROXY": "http://proxy:8888"}), \
                mock.patch.object(twitch, "urls_hls", lambda vid: {"video": "tw.m3u8", "audio": "tw-a.m3u8"}), \
                mock.patch.object(fuente, "espejo", espejo):
            u = fuente.urls({"fuente_directos": "youtube"}, vod, v)
            self.assertEqual((u["fuente"], u["video"]), ("twitch", "tw.m3u8"))     # analizar: Twitch, sin bajar nada
            self.assertEqual(fuente.urls({"fuente_directos": "youtube"}, vod, v, 100, 140)["fuente"], "youtube:A")
        self.assertEqual(llamadas, [("A", 100, None)])                               # el Short sigue siendo de YouTube

        def sin_twitch(vid):
            raise twitch.FalloTwitch("sin permiso de reproducción")
        fuente._espejos.clear()
        llamadas.clear()
        with mock.patch.dict(os.environ, {"YT_PROXY": "http://proxy:8888"}), \
                mock.patch.object(twitch, "urls_hls", sin_twitch), \
                mock.patch.object(fuente, "alto_analisis", lambda carpeta, s: 720), \
                mock.patch.object(fuente, "espejo", espejo):
            u = fuente.urls({"fuente_directos": "youtube"}, vod, v, registro=lambda *_: None)
        self.assertEqual((u["fuente"], llamadas), ("youtube:A", [("A", None, 720)]))
        fuente._espejos.clear()

    def test_alto_analisis(self):
        from shorts import fuente
        with mock.patch.object(fuente.shutil, "disk_usage", lambda p: mock.Mock(free=60 * 10 ** 9)):
            self.assertEqual(fuente.alto_analisis("/tmp", 3 * 3600), 720)
        with mock.patch.object(fuente.shutil, "disk_usage", lambda p: mock.Mock(free=5 * 10 ** 9)):
            self.assertEqual(fuente.alto_analisis("/tmp", 3 * 3600), 480)          # 3 h en 720p no caben en 5 GB

    def test_linea_hud_con_fotogramas_separados(self):
        from shorts import senales
        cada6 = [{"t": float(t), "hud": True} for t in range(0, 120, 6)]
        self.assertIsNone(seleccion.tramo_de_partida(senales.linea_hud(cada6, 120, hueco_max=2), 30, 70))  # el fallo
        linea = senales.linea_hud(cada6, 120)
        self.assertNotIn("?", linea[:114])
        self.assertIsNotNone(seleccion.tramo_de_partida(linea, 30, 70))
        cada1 = [{"t": float(t), "hud": t < 50} for t in range(100)]
        self.assertEqual(senales.linea_hud(cada1, 100), "1" * 50 + "0" * 50)       # con Twitch, igual que siempre

    def test_analisis_escaso(self):
        self.assertTrue(principal._analisis_escaso({"fotogramas": 1768, "duracion": 10607}))      # el del #16
        self.assertFalse(principal._analisis_escaso({"fotogramas": 11420, "duracion": 11431}))    # el #20, de Twitch
        self.assertFalse(principal._analisis_escaso(analisis_falso()))                            # sin el dato: vale
        self.assertFalse(principal._analisis_escaso(None))

    def test_texto_sin_momentos(self):
        vod = {"id": "ytd-RC7-XlRIX98", "titulo": "GTA 6 Modo Historia #16 | CAPITULO 3 | PS5"}
        partida = {"tramo": [0, 900], "descartado": {}, "motivo": "no hay partida seguida suficiente (cinemática, "
                                                                   "menú o sin datos)"}
        self.assertIn("Ojo", principal.texto_sin_momentos(vod, [partida] * 15))
        otro = {"tramo": [0, 900], "descartado": {}, "motivo": "la IA lo marca como cinemática"}
        texto = principal.texto_sin_momentos(vod, [partida] * 3 + [otro] * 5)
        self.assertIn("#16", texto)
        self.assertNotIn("Ojo", texto)

    @unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "sin ffmpeg")
    def test_espejo_local_un_fotograma_por_segundo(self):
        import subprocess
        from shorts import fuente, senales
        d = tempfile.mkdtemp()
        try:
            mp4 = os.path.join(d, "v.mp4")
            subprocess.run(["ffmpeg", "-nostdin", "-loglevel", "error", "-y", "-f", "lavfi", "-i",
                            "testsrc2=size=320x180:rate=30", "-t", "30", "-c:v", "libx264", "-preset", "ultrafast",
                            "-g", "180", "-keyint_min", "180", "-sc_threshold", "0", "-pix_fmt", "yuv420p", mp4],
                           check=True, timeout=120)
            lista = fuente._segmentar(mp4, d, 0.0)          # fotogramas clave cada 6 s, como la copia del #16
            tiempos = [t for t, _ in senales.fotogramas(lista, 30)]
        finally:
            shutil.rmtree(d, ignore_errors=True)
        self.assertGreaterEqual(len(tiempos), 29)
        self.assertTrue(all(abs(b - a - 1.0) < 0.1 for a, b in zip(tiempos, tiempos[1:])), tiempos)


class TestLargos(unittest.TestCase):
    def test_enlaces_y_orden_video(self):
        from shorts import ordenes as o, largos
        self.assertEqual(o.enlace_twitch("yt:qBd27RUu-D4", 125), "https://youtu.be/qBd27RUu-D4?t=125")
        self.assertEqual(o.interpretar("/video último"), ("video", "último"))
        self.assertEqual(o.interpretar("/video"), ("video", "último"))
        e = {"vods": {}}
        o.atender(e, ["/video https://youtu.be/qBd27RUu-D4"])
        self.assertEqual(e["pedido_video"], "https://youtu.be/qBd27RUu-D4")
        self.assertTrue(largos.es_largo("yt:abc"))

    def test_nuevos_primera_vez_no_procesa_el_catalogo(self):
        from shorts import largos, youtube
        viejo = youtube.listar_subidas
        lista = [{"id": "A", "privacidad": "public", "directo": False, "segundos": 700, "titulo": "A"},
                 {"id": "B", "privacidad": "public", "directo": True, "segundos": 7000, "titulo": "GTA"}]
        youtube.listar_subidas = lambda tok, n=15: list(lista)
        try:
            e = {}
            self.assertEqual(largos.nuevos(e, {}, "tok"), [])
            lista.insert(0, {"id": "C", "privacidad": "public", "directo": False, "segundos": 400, "titulo": "C"})
            self.assertEqual([x["id"] for x in largos.nuevos(e, {}, "tok")], ["C"])
            self.assertEqual(largos.nuevos(e, {}, "tok"), [])
        finally:
            youtube.listar_subidas = viejo

    def test_elegir_limita_y_no_solapa(self):
        from shorts import largos, ia
        viejo = ia.pedir
        ia.pedir = lambda conf, s, t, ctx, validar=None, orden=None: {"momentos": [
            {"inicio": "1:00", "fin": "1:50", "titulo": "Instalo AtlasOS en 5 minutos", "gancho": "g"},
            {"inicio": "1:30", "fin": "2:10", "titulo": "Solapado", "gancho": "g"},
            {"inicio": "5:00", "fin": "8:00", "titulo": "Demasiado largo", "gancho": "g"}]}
        try:
            conf, v, frases = {"duracion": {"min": 30, "max": 90}}, {"segundos": 700, "titulo": "x"}, [(0, 5, "hola")]
            m = largos.sin_pisarse(largos.proponer(conf, v, frases, {}, lambda *_: None), largos.cuantas(conf, v, frases))
        finally:
            ia.pedir = viejo
        # el que se pasa de largo conserva el FINAL (el resultado) y pierde el principio
        self.assertEqual([(x["inicio"], x["fin"]) for x in m], [(60.0, 110.0), (390.0, 480.0)])


class TestCanales(unittest.TestCase):
    def test_choque_solo_en_el_mismo_canal(self):
        from shorts import ordenes as o
        e = {"vods": {"2955517776": {"ideas": [{"n": 1, "titulo": "Planta", "estado": "programada",
                                                "publicar_en": "2026-12-19T18:00:00Z"}]},
                      "yt:abc": {"ideas": [{"n": 151, "titulo": "APKs", "estado": "nueva"}]}}}
        ahora = datetime(2026, 12, 18, 23, 16, tzinfo=timezone.utc)      # 00:16 del sábado en España
        r = o.atender(e, ["/subir 151 mañana 19:00"], ahora=ahora,
                      programados=[{"id": "x", "titulo": "Planta", "publicar_en": "2026-12-19T18:00:00Z", "canal": "directo"}])
        i = e["vods"]["yt:abc"]["ideas"][0]
        self.assertEqual(i["estado"], "en_cola", r)
        self.assertEqual(i["publicar_en"], "2026-12-19T18:00:00Z")      # sábado 19:00, no domingo
        e["vods"]["yt:abc"]["ideas"].append({"n": 152, "titulo": "Otra", "estado": "nueva"})
        r = o.atender(e, ["/subir 152 sábado 19:30"], ahora=ahora, programados=[])
        self.assertIn("APKs", r[0])


class TestLoteYEstrenos(unittest.TestCase):
    def test_estreno_no_es_directo(self):
        from shorts import youtube
        estreno = {"liveStreamingDetails": {"scheduledStartTime": "2026-10-02T16:45:00Z"}}
        self.assertFalse(youtube.es_directo(estreno, 13 * 60))
        self.assertTrue(youtube.es_directo(estreno, 3 * 3600))
        self.assertFalse(youtube.es_directo({}, 3 * 3600))

    def test_lote_numera_despues_de_lo_usado_y_salta_los_hechos(self):
        import time as _t
        from shorts import principal, largos, ordenes as o, estado as est
        d = tempfile.mkdtemp()
        ruta = os.path.join(d, "estado.json")
        e = est.cargar(ruta)
        e["vods"]["yt:A"] = {"estado": "ideas", "ideas": [{"n": 161, "titulo": "x"}, {"n": 162, "titulo": "y"}]}
        est.guardar(e, ruta)
        lanzados, mensajes = [], []
        viejos = (largos.mas_vistos, largos.acceso, principal.lanzar_directo, o.mandar, _t.sleep)
        largos.mas_vistos = lambda tok, anio, n: [{"id": "B", "titulo": "B", "vistas": 900},
                                                  {"id": "A", "titulo": "A", "vistas": 800},
                                                  {"id": "C", "titulo": "C", "vistas": 700}]
        largos.acceso = lambda: "tok"
        principal.lanzar_directo = lambda vid, modo="directo", base=None, espera=0: lanzados.append(f"{vid}@{base}") or True
        o.mandar = mensajes.append
        _t.sleep = lambda s: None
        try:
            principal.lote_largos({}, ruta, "top3-2026")
        finally:
            largos.mas_vistos, largos.acceso, principal.lanzar_directo, o.mandar, _t.sleep = viejos
        self.assertEqual(lanzados, [])                                     # el lote ya no lanza nada…
        self.assertIn("ya tiene ideas (161-162)", mensajes[0])
        e = est.cargar(ruta)
        self.assertEqual([x["id"] for x in e["cola_lote"]], ["B", "C"])    # …lo apunta en la cola
        self.assertNotIn("yt:B", e["vods"])
        self.assertFalse((e.get("principal") or {}).get("reservas"))       # ni reserva números
        # La ronda de órdenes saca uno por vez y le da la decena siguiente a lo usado
        with mock.patch.object(principal, "lanzar_directo",
                               lambda vid, modo="directo", base=None, espera=0: lanzados.append(f"{vid}@{base}") or True), \
                mock.patch.object(o, "mandar", mensajes.append):
            principal._siguiente_del_lote(e)
            self.assertEqual(lanzados, ["B@170"])
            self.assertEqual([x["id"] for x in e["cola_lote"]], ["C"])
            principal._siguiente_del_lote(e)
            principal._siguiente_del_lote(e)                               # cola vacía: no hace nada
        self.assertEqual(lanzados, ["B@170", "C@180"])
        self.assertNotIn("cola_lote", e)
        self.assertIn("último del lote", mensajes[-1])

    def test_lote_por_ids_solo_publicos(self):
        import time as _t
        from shorts import principal, largos, ordenes as o, estado as est
        d = tempfile.mkdtemp()
        ruta = os.path.join(d, "estado.json")
        est.guardar(est.cargar(ruta), ruta)
        lanzados, mensajes = [], []
        info = {"VeoHzFHckiA": {"id": "VeoHzFHckiA", "titulo": "Router", "vistas": 117083, "privacidad": "public",
                                "canal": "UCprincipal"},
                "mIJNxNlFCCU": {"id": "mIJNxNlFCCU", "titulo": "HP DV6", "vistas": 84730, "privacidad": "public",
                                "canal": "UCprincipal"},
                "privadoXXXX": {"id": "privadoXXXX", "titulo": "secreto", "vistas": 1, "privacidad": "private",
                                "canal": "UCprincipal"},
                "otroCanal01": {"id": "otroCanal01", "titulo": "ajeno", "vistas": 9, "privacidad": "public",
                                "canal": "UCotro"}}
        viejos = (largos.info_video, largos.acceso, principal.lanzar_directo, o.mandar, _t.sleep)
        largos.info_video = lambda tok, i: info.get(i)
        largos.acceso = lambda: "tok"
        principal.lanzar_directo = lambda vid, modo="directo", base=None, espera=0: lanzados.append(f"{vid}@{base}") or True
        o.mandar = mensajes.append
        _t.sleep = lambda s: None
        try:
            principal.lote_largos({"youtube_canal_principal": "UCprincipal"}, ruta,
                                  "ids:VeoHzFHckiA,privadoXXXX,otroCanal01,mIJNxNlFCCU")
        finally:
            largos.info_video, largos.acceso, principal.lanzar_directo, o.mandar, _t.sleep = viejos
        self.assertEqual(lanzados, [])
        self.assertEqual([x["id"] for x in est.cargar(ruta)["cola_lote"]], ["VeoHzFHckiA", "mIJNxNlFCCU"])
        self.assertNotIn("secreto", mensajes[0])
        self.assertIn("2 vídeo(s)", mensajes[0])


class TestNumeracionPorCanal(unittest.TestCase):
    def test_numeros_de_cada_canal(self):
        from shorts import ordenes as o, largos
        e = {"ideas_vod": "2955", "ideas_vod_principal": "yt:X",
             "vods": {"2955": {"actualizado": "2026-12-18T10:00:00Z",
                               "ideas": [{"n": 1, "titulo": "Tigre", "estado": "nueva"},
                                         {"n": 2, "titulo": "Halifax", "estado": "nueva"}]},
                      "yt:X": {"actualizado": "2026-12-18T22:00:00Z",
                               "ideas": [{"n": 171, "titulo": "ZSTD", "estado": "nueva"}]}}}
        ahora = datetime(2026, 12, 18, 12, 0, tzinfo=timezone.utc)
        o.atender(e, ["/subir 2 sábado 19:00", "/subir 171 domingo 19:00"], ahora=ahora, programados=[])
        self.assertEqual(e["vods"]["2955"]["ideas"][1]["estado"], "en_cola")
        self.assertEqual(e["vods"]["yt:X"]["ideas"][0]["estado"], "en_cola")
        self.assertEqual(largos.siguiente_decena(e), 180)
        self.assertEqual(largos.siguiente_decena({"vods": {}}), 100)


class TestLargosMejoras(unittest.TestCase):
    def test_encajar_a_frases(self):
        from shorts import largos
        frases = [(t, t + 4.0, f"frase {t}") for t in range(0, 300, 5)]
        # «fin» 1:00 es el comienzo de la última línea: entra entera (hasta ~1:10)
        self.assertEqual(largos.encajar(30, 60, frases, 30, 120, 300), (30, 69.0))
        # demasiado largo: se queda con el final
        self.assertEqual(largos.encajar(0, 200, frases, 30, 120, 300), (90, 209.0))
        self.assertIsNone(largos.encajar(10, 12, [], 30, 120, 15))

    def test_tramos(self):
        from shorts import largos
        self.assertEqual(largos._tramos(500, 480), [(0.0, 500.0)])
        t = largos._tramos(1500, 480)
        self.assertEqual(t[0], (0.0, 480.0))
        self.assertEqual(t[-1][1], 1500.0)
        self.assertTrue(all(b - a <= 480 * 1.31 for a, b in t))

    def test_vtt_a_mano_y_automaticos(self):
        from shorts import largos
        mano = ("WEBVTT\n\n00:00:01.000 --> 00:00:04.000\nHola a todos,\nbienvenidos al canal\n\n"
                "00:00:04.500 --> 00:00:07.000\nHoy vamos a ver\nel exploit nuevo\n")
        self.assertEqual([t for _, _, t in largos._limpiar_vtt(mano)],
                         ["Hola a todos, bienvenidos al canal", "Hoy vamos a ver el exploit nuevo"])
        auto = ("WEBVTT\n\n00:00:01.000 --> 00:00:03.000\nhola qué tal\n\n"
                "00:00:03.000 --> 00:00:05.000\nhola qué tal\nhoy instalamos\n\n"
                "00:00:05.000 --> 00:00:07.000\nhoy instalamos\nel payload\n")
        self.assertEqual([t for _, _, t in largos._limpiar_vtt(auto)], ["hola qué tal", "hoy instalamos", "el payload"])

    def test_reservas_de_numeros(self):
        from shorts import largos
        e = {"vods": {"yt:A": {"ideas": [{"n": 161}, {"n": 162}]}}}
        self.assertEqual(largos.siguiente_decena(e, reservar_para="B"), 170)
        self.assertEqual(largos.siguiente_decena(e, reservar_para="C"), 180)   # no repite la del otro trabajo
        self.assertTrue(largos.en_marcha(e, "B"))
        self.assertFalse(largos.en_marcha(e, "Z"))

    def test_ordenes_robustas(self):
        from shorts import ordenes as o
        e = {"ideas_vod": "x", "vods": {"x": {"ideas": [{"n": 1, "titulo": "A", "estado": "propuesta",
                                                         "trozos": [[1, 2]], "inicio": 1}]}}}
        viejo = o.interpretar
        o.interpretar = lambda t: (_ for _ in ()).throw(RuntimeError("boom")) if "rompe" in t else viejo(t)
        try:
            r = o.atender(e, ["/rompe", "/subir 1"], ahora=datetime(2026, 12, 18, 12, 0, tzinfo=timezone.utc))
        finally:
            o.interpretar = viejo
        self.assertIn("No he podido", r[0])
        self.assertIn("¿Cuándo?", r[1])                       # sin fecha no se publica al momento
        self.assertEqual(e["vods"]["x"]["ideas"][0]["estado"], "propuesta")

    def test_numero_repetido_en_dos_videos(self):
        from shorts import ordenes as o
        e = {"vods": {"yt:A": {"ideas": [{"n": 111, "titulo": "A", "estado": "propuesta"}]},
                      "yt:B": {"ideas": [{"n": 111, "titulo": "B", "estado": "propuesta"}]}}}
        r = o.atender(e, ["/subir 111 sábado 19:00"], ahora=datetime(2026, 12, 18, 12, 0, tzinfo=timezone.utc))
        self.assertIn("repetido", r[0])


class TestNumerosYFechas(unittest.TestCase):
    AHORA = datetime(2026, 12, 19, 3, 31, tzinfo=timezone.utc)       # sábado 04:31 en España

    def pedidos(self, texto):
        from shorts import ordenes as o
        return [(n, o.leer_cuando(c, self.AHORA) if c.strip() else None) for n, c in o.interpretar(texto)[1][0]]

    def test_el_dia_no_es_una_idea(self):
        for t in ("/subir 192 28 Diciembre 19:00", "/subir 192 28/12 19:00", "/subir 192 28 de diciembre 19:00",
                  "/subir 192 28 dic 19:00", "/subir 192 el 28 a las 19:00", "/subir 192 lunes 28 19:00"):
            self.assertEqual(self.pedidos(t), [([192], "2026-12-28T18:00:00Z")], t)

    def test_la_hora_no_es_una_idea(self):
        self.assertEqual(self.pedidos("/subir 3 19:00"), [([3], "2026-12-19T18:00:00Z")])

    def test_lista_con_comas(self):
        self.assertEqual(self.pedidos("/subir 1, 2 y 3 domingo 19h"), [([1, 2, 3], "2026-12-20T18:00:00Z")])

    def test_dia_de_la_semana_que_no_cuadra(self):
        from shorts import ordenes as o
        with self.assertRaises(o.FechaMal) as c:
            self.pedidos("/subir 192 martes 28 19:00")
        self.assertIn("lunes", str(c.exception))


class TestDiaPegado(unittest.TestCase):
    AHORA = datetime(2026, 12, 19, 3, 53, tzinfo=timezone.utc)

    def estado(self):
        return {"ideas_vod": "d", "vods": {
            "d": {"ideas": [{"n": 1, "titulo": "A", "estado": "propuesta"}, {"n": 2, "titulo": "B", "estado": "propuesta"}]},
            "yt:X": {"ideas": [{"n": 213, "titulo": "Error fantasma", "estado": "propuesta"}]}}}

    def test_numero_que_no_es_idea_pegado_al_dia(self):
        from shorts import ordenes as o
        e = self.estado()
        r = o.atender(e, ["/subir 213 26 Sabado 19:00"], ahora=self.AHORA, programados=[])
        i = e["vods"]["yt:X"]["ideas"][0]
        self.assertEqual((i["estado"], i["publicar_en"]), ("en_cola", "2026-12-26T18:00:00Z"), r)
        self.assertFalse(any("No hay idea" in x for x in r))

    def test_dos_ideas_de_verdad_siguen_siendo_ideas(self):
        from shorts import ordenes as o
        e = self.estado()
        o.atender(e, ["/subir 1 2 sábado 19:00 igual"], ahora=self.AHORA, programados=[])   # (igual: misma hora)
        self.assertEqual([i["estado"] for i in e["vods"]["d"]["ideas"]], ["en_cola", "en_cola"])

    def test_sabado_19_es_la_hora(self):
        from shorts import ordenes as o
        self.assertEqual(o.leer_cuando("sábado 26 19:00", self.AHORA), "2026-12-26T18:00:00Z")
        self.assertEqual(o.leer_cuando("domingo 20", self.AHORA), "2026-12-20T19:00:00Z")


class TestHoraConH(unittest.TestCase):
    def test_19_00h(self):
        from shorts import ordenes as o
        ahora = datetime(2026, 12, 19, 3, 53, tzinfo=timezone.utc)
        for t in ("28 Diciembre 19:00h", "28/12 19h00", "lunes 28 19:00 h", "28 diciembre 19 h"):
            self.assertEqual(o.leer_cuando(t, ahora), "2026-12-28T18:00:00Z", t)


class TestCalendario(unittest.TestCase):
    def test_huecos_por_canal(self):
        from shorts import ordenes as o
        ahora = datetime(2026, 12, 19, 13, 40, tzinfo=timezone.utc)          # sábado 19
        prog = [{"id": "a", "titulo": "Aviso", "privacidad": "private", "publicar_en": "2026-12-19T18:00:00Z",
                 "segundos": 50, "canal": "principal"},
                {"id": "b", "titulo": "Domingo", "privacidad": "private", "publicar_en": "2026-12-20T16:00:00Z",
                 "segundos": 40, "canal": "principal"},
                {"id": "c", "titulo": "Largo", "privacidad": "private", "publicar_en": "2026-12-21T16:00:00Z",
                 "segundos": 900, "canal": "principal"},                     # no es un Short
                {"id": "d", "titulo": "GTA", "privacidad": "public", "publicado": "2026-12-19T09:00:00Z",
                 "segundos": 55, "canal": "directo"}]
        e = {"ideas_vod": "x", "vods": {"yt:Z": {"ideas": [{"n": 301, "titulo": "Lunes", "estado": "en_cola",
                                                            "publicar_en": "2026-12-21T18:00:00Z"},
                                                           {"n": 302, "titulo": "Libre", "estado": "propuesta"}]}}}
        t = o.shorts_por_dia(e, prog, dias=3, ahora=ahora)
        self.assertEqual([len(t["principal"][f]) for f in sorted(t["principal"])], [1, 1, 1])
        self.assertEqual([len(t["directo"][f]) for f in sorted(t["directo"])], [1, 0, 0])
        txt = o.texto_calendario(e, prog, dias=3, ahora=ahora)
        self.assertIn("✅ Todos los días", txt)
        self.assertIn("Faltan 2 día(s)", txt)
        self.assertEqual(o.interpretar("/calendario 21"), ("calendario", 21))


class TestFechasMalEscritas(unittest.TestCase):
    AHORA = datetime(2026, 12, 19, 14, 4, tzinfo=timezone.utc)

    def estado(self):
        return {"ideas_vod": "d", "vods": {"d": {"ideas": [{"n": 1, "titulo": "A", "estado": "propuesta"}]},
                                          "yt:A": {"ideas": [{"n": 211, "titulo": "DNS", "estado": "propuesta"}]}}}

    def cola(self, e):
        return [(i["n"], i.get("publicar_en")) for v in e["vods"].values() for i in v["ideas"] if i["estado"] == "en_cola"]

    def test_mes_mal_escrito(self):
        from shorts import ordenes as o
        e = self.estado()
        o.atender(e, ["/subir 211 27 Diembre 17:00"], ahora=self.AHORA, programados=[])
        self.assertEqual(self.cola(e), [(211, "2026-12-27T16:00:00Z")])

    def test_palabra_rara_no_se_adivina(self):
        from shorts import ordenes as o
        e = self.estado()
        r = o.atender(e, ["/subir 211 27 Dcbre 17:00"], ahora=self.AHORA, programados=[])
        self.assertEqual(self.cola(e), [])
        self.assertIn("no entiendo", r[0])

    def test_dia_suelto_se_pregunta(self):
        from shorts import ordenes as o
        e = self.estado()
        r = o.atender(e, ["/subir 211 27 17:00"], ahora=self.AHORA, programados=[])
        self.assertEqual(self.cola(e), [])
        self.assertIn("No sé si el 27", r[0])

    def test_y_media(self):
        from shorts import ordenes as o
        e = self.estado()
        o.atender(e, ["/subir 211 domingo 27 a las 5 y media de la tarde"], ahora=self.AHORA, programados=[])
        self.assertEqual(self.cola(e), [(211, "2026-12-27T16:30:00Z")])

    def test_directo_con_enlace_de_youtube(self):
        from shorts import ordenes as o
        # Se mira primero si es un directo de Directo con Juan; si no, pasa a /video (ver TestDirectosDeYouTube)
        self.assertEqual(o.interpretar("/directo https://youtu.be/JmN2TupXad4"), ("directo", "https://youtu.be/JmN2TupXad4"))
        largo = "https://www.youtube.com/watch?v=JmN2TupXad4&si=abcdefghijklmnop"
        self.assertEqual(o.interpretar("/directo " + largo), ("directo", largo))     # sin cortar el enlace
        self.assertEqual(o.interpretar("/cacharrea https://youtu.be/JmN2TupXad4")[0], "video")


class TestMargenShortVideo(unittest.TestCase):
    AHORA = datetime(2026, 12, 19, 14, 30, tzinfo=timezone.utc)

    def test_dos_horas_con_un_video_una_con_un_short(self):
        from shorts import ordenes as o
        e = {"vods": {"yt:A": {"ideas": [{"n": 211, "titulo": "DNS", "estado": "propuesta"},
                                         {"n": 212, "titulo": "FTP", "estado": "propuesta"}]}}}
        prog = [{"id": "v1", "titulo": "Vídeo nuevo", "publicar_en": "2026-12-26T17:00:00Z", "segundos": 700,
                 "canal": "principal"},
                {"id": "s1", "titulo": "Otro Short", "publicar_en": "2026-12-27T18:00:00Z", "segundos": 50,
                 "canal": "principal"}]
        # Vídeo a las 18:00 → el Short de las 19:00 va a las 16:00 (regla de Juan: 2 horas antes del vídeo)
        r = o.atender(e, ["/subir 211 26/12 19:00"], ahora=self.AHORA, programados=prog)
        self.assertIn("2 horas antes", r[0])
        self.assertEqual(e["vods"]["yt:A"]["ideas"][0]["publicar_en"], "2026-12-26T15:00:00Z")
        e["vods"]["yt:A"]["ideas"][0]["estado"] = "propuesta"
        r = o.atender(e, ["/subir 211 26/12 20:00"], ahora=self.AHORA, programados=prog)   # 2 h justas: vale
        self.assertIn("Monto y reviso", r[0])
        self.assertEqual(e["vods"]["yt:A"]["ideas"][0]["publicar_en"], "2026-12-26T19:00:00Z")
        r = o.atender(e, ["/subir 212 27/12 20:00"], ahora=self.AHORA, programados=prog)   # 1 h tras otro Short: vale
        self.assertIn("Monto y reviso", r[0])

    def test_estreno_programado_cuenta_como_video(self):
        from shorts import ordenes as o
        self.assertTrue(o.es_video({"segundos": 600}))
        self.assertTrue(o.es_video({"estreno": True, "segundos": 0}))
        self.assertFalse(o.es_video({"segundos": 45}))

    def test_choques_ya_programados(self):
        from shorts import ordenes as o
        e = {"vods": {"yt:A": {"ideas": [{"n": 171, "titulo": "Short", "estado": "programada", "youtube": "s1",
                                          "publicar_en": "2026-12-20T16:00:00Z"}]}}}
        prog = [{"id": "s1", "titulo": "Short", "publicar_en": "2026-12-20T16:00:00Z", "segundos": 40, "canal": "principal"},
                {"id": "v1", "titulo": "Vídeo", "publicar_en": "2026-12-20T17:00:00Z", "segundos": 900, "canal": "principal",
                 "estreno": True}]
        c = o.choques_short_video(e, prog, ahora=datetime(2026, 12, 19, 12, 0, tzinfo=timezone.utc))
        self.assertEqual(len(c), 1)
        self.assertEqual(o.choques_short_video(e, prog, ahora=datetime(2026, 12, 20, 18, 0, tzinfo=timezone.utc)), [])
        self.assertEqual((c[0][1][3], c[0][2][3]), ("s1", "v1"))

    def test_dos_horas_justas_no_es_choque(self):
        """27-dic: con el Short ya publicado (16:00 y unos segundos) y el vídeo a las 18:00, pidió pasarlo a las 20:00."""
        from shorts import ordenes as o
        e = {"vods": {"yt:A": {"ideas": [{"n": 211, "titulo": "Short", "estado": "programada", "youtube": "s1",
                                          "publicar_en": "2026-12-27T15:00:00Z"}]}}}
        video = {"id": "v1", "titulo": "Vídeo", "publicar_en": "2026-12-27T17:00:00Z", "segundos": 900, "canal": "principal"}
        antes = {"id": "s1", "titulo": "Short", "publicar_en": "2026-12-27T15:00:00Z", "segundos": 40, "canal": "principal"}
        fuera = {"id": "s1", "titulo": "Short", "publicado": "2026-12-27T15:00:21Z", "privacidad": "public", "segundos": 40,
                 "canal": "principal"}
        for corto, hora in ((antes, 14), (fuera, 15)):
            self.assertEqual(o.choques_short_video(e, [corto, video], ahora=datetime(2026, 12, 27, hora, 51, tzinfo=timezone.utc)), [])
        # Ya publicado no se puede mover: tampoco se avisa si el vídeo se programa después más cerca
        cerca = dict(video, publicar_en="2026-12-27T16:00:00Z")
        self.assertEqual(o.choques_short_video(e, [fuera, cerca], ahora=datetime(2026, 12, 27, 15, 51, tzinfo=timezone.utc)), [])
        # Sin publicar, a 1 hora sí se avisa
        self.assertEqual(len(o.choques_short_video(e, [antes, cerca], ahora=datetime(2026, 12, 27, 14, 51, tzinfo=timezone.utc))), 1)
        # Con el vídeo ya publicado a las 18:00:20, un Short a las 20:00 vale, y uno a las 19:00 pasa a las 20:00 en punto
        salio = dict(video, publicar_en=None, publicado="2026-12-27T17:00:20Z", privacidad="public")
        ahora = datetime(2026, 12, 27, 17, 10, tzinfo=timezone.utc)
        self.assertIsNone(o.choque_detalle({}, [salio], "2026-12-27T19:00:00Z", canal="principal", ahora=ahora))
        self.assertEqual(o.hora_short({}, [salio], "2026-12-27T18:00:00Z", ahora=ahora)[0], "2026-12-27T19:00:00Z")


class TestHoraMovidaEnStudio(unittest.TestCase):
    def test_cuenta_la_hora_de_youtube(self):
        from shorts import ordenes as o
        e = {"vods": {"yt:A": {"ideas": [{"n": 223, "titulo": "Y2JB", "estado": "programada", "youtube": "s1",
                                          "publicar_en": "2026-12-21T18:00:00Z"}]}}}
        prog = [{"id": "s1", "titulo": "Y2JB", "publicar_en": "2026-12-21T20:00:00Z", "segundos": 40, "canal": "principal"},
                {"id": "v1", "titulo": "Vídeo", "publicar_en": "2026-12-21T18:00:00Z", "segundos": 900, "canal": "principal"}]
        self.assertEqual(o.choques_short_video(e, prog, ahora=datetime(2026, 12, 20, 12, 0, tzinfo=timezone.utc)), [])
        self.assertEqual(o.sincronizar_horas(e, prog), 1)
        self.assertEqual(e["vods"]["yt:A"]["ideas"][0]["publicar_en"], "2026-12-21T20:00:00Z")


class TestHoraShort(unittest.TestCase):
    AHORA = datetime(2026, 12, 19, 14, 30, tzinfo=timezone.utc)

    def test_dos_horas_antes_y_si_no_cabe_despues(self):
        from shorts import ordenes as o
        e = {"vods": {}}
        prog = [{"id": "v", "titulo": "V", "publicar_en": "2026-12-27T17:00:00Z", "segundos": 800, "canal": "principal"}]
        self.assertEqual(o.hora_short(e, prog, "2026-12-27T18:00:00Z", ahora=self.AHORA)[0], "2026-12-27T15:00:00Z")
        # Si 2 h antes ya hay otro Short, va 2 h después
        prog2 = prog + [{"id": "s", "titulo": "S", "publicar_en": "2026-12-27T15:00:00Z", "segundos": 40, "canal": "principal"}]
        self.assertEqual(o.hora_short(e, prog2, "2026-12-27T18:00:00Z", ahora=self.AHORA)[0], "2026-12-27T19:00:00Z")
        # Sin vídeo cerca, se queda como está
        self.assertEqual(o.hora_short(e, prog, "2026-12-28T18:00:00Z", ahora=self.AHORA), ("2026-12-28T18:00:00Z", None))


# --- Directos que Twitch ya borró: se sacan de YouTube (19-dic) ------------------------------

YT17 = "Yt17_abcdef"
YT23 = "Yt23_abcdef"


def _video_api(vid, titulo, inicio, dur="PT2H10M5S", fin=True, privacidad="public", directo=True):
    v = {"id": vid, "snippet": {"title": titulo, "publishedAt": inicio, "channelId": "UCK4h49E7Bol5DD-szyOgFgQ",
                                "liveBroadcastContent": "none"},
         "status": {"privacyStatus": privacidad}, "contentDetails": {"duration": dur}}
    if directo:
        v["liveStreamingDetails"] = {"actualStartTime": inicio}
        if fin:
            v["liveStreamingDetails"]["actualEndTime"] = "2026-12-31T00:00:00Z"
    return v


class TestDirectosDeYouTube(ConRed):
    TW = [{"id": "2958571882", "titulo": "GTA 6 Modo Historia #23 | CAPITULO 4 | PS5", "creado": "2026-12-14T14:40:21Z",
           "segundos": 7056, "juego": "Grand Theft Auto VI"},
          {"id": "2958426541", "titulo": "GTA 6 Modo Historia #22 | CAPITULO 4 | PS5", "creado": "2026-12-14T09:13:10Z",
           "segundos": 9000, "juego": "Grand Theft Auto VI"}]
    YT = [{"id": YT23, "titulo": "GTA 6 Modo Historia #23 | CAPITULO 4 | PS5", "creado": "2026-12-14T14:40:25Z",
           "publicado": "2026-12-14T14:40:25Z", "segundos": 7060},
          {"id": "Yt18_abcdef", "titulo": "GTA 6 Modo Historia #18 | CAPITULO 3 | PS5", "creado": "2026-12-11T10:34:31Z",
           "publicado": "2026-12-11T10:34:31Z", "segundos": 9000},
          {"id": YT17, "titulo": "GTA 6 Modo Historia #17 | CAPITULO 3 | PS5", "creado": "2026-12-10T23:30:00Z",
           "publicado": "2026-12-10T23:30:00Z", "segundos": 7805}]

    def test_lista_del_canal_solo_directos_emitidos_y_publicos(self):
        self.rutas["youtube/v3/channels"] = resp(200, {"items": [{"contentDetails": {"relatedPlaylists": {"uploads": "UUx"}}}]})
        paginas = {"1": {"items": [{"contentDetails": {"videoId": x}} for x in ("A", "S", "P", "X", "L")],
                         "nextPageToken": "P2"},
                   "2": {"items": [{"contentDetails": {"videoId": "B"}}]}}
        self.rutas["youtube/v3/playlistItems"] = lambda u, c, d, m: resp(200, paginas["2" if "pageToken=P2" in u else "1"])
        videos = {"A": _video_api("A", "GTA 6 Modo Historia #17", "2026-12-10T23:30:00Z"),
                  "S": _video_api("S", "Un Short", "2026-12-12T18:00:00Z", dur="PT40S", directo=False),
                  "P": _video_api("P", "Estreno", "2026-12-12T18:00:00Z", dur="PT9M"),
                  "X": _video_api("X", "Privado", "2026-12-12T18:00:00Z", privacidad="private"),
                  "L": _video_api("L", "En directo ahora", "2026-12-19T18:00:00Z", dur="P0D", fin=False),
                  "B": _video_api("B", "GTA 6 Modo Historia #16", "2026-12-09T15:00:00Z")}
        self.rutas["youtube/v3/videos"] = lambda u, c, d, m: resp(200, {"items": [
            videos[i] for i in u.split("id=")[1].split(",")]})
        lista = youtube.directos_del_canal("tok")
        self.assertEqual([x["id"] for x in lista], ["A", "B"])            # del más nuevo al más viejo
        self.assertEqual(lista[0]["segundos"], 2 * 3600 + 10 * 60 + 5)
        self.assertEqual(lista[0]["creado"], "2026-12-10T23:30:00Z")

    def test_candidatos_y_busqueda(self):
        from shorts import ordenes as o
        e = {"vods": {"2955517776": {"titulo": "GTA 6 Modo Historia #18 | CAPITULO 3 | PS5", "segundos": 9000,
                                     "creado": "2026-12-11T10:34:29Z", "yt_directo": "Yt18_abcdef",
                                     "ideas": [{"n": 1}]}}}
        c = principal.candidatos_directo(e, copy.deepcopy(self.TW), copy.deepcopy(self.YT))
        ids = {x["id"] for x in c}
        self.assertEqual(ids, {"2958571882", "2958426541", "2955517776", "ytd-" + YT17})   # #23 no sale dos veces
        self.assertEqual(next(x for x in c if x["id"] == "2958571882")["yt"], YT23)
        self.assertEqual(o.buscar_directo("17", c)[0]["id"], "ytd-" + YT17)
        self.assertEqual(o.buscar_directo("18", c)[0]["id"], "2955517776")      # ya trabajado: sigue con sus ideas
        self.assertEqual(o.buscar_directo("último", c)[0]["id"], "2958571882")   # el de Twitch, no su copia
        self.assertEqual(o.buscar_directo("11/12", c)[0]["id"], "2955517776")    # el último de ese día
        solo17 = [x for x in c if x["id"] == "ytd-" + YT17]
        self.assertEqual(o.buscar_directo("11/12", solo17)[0]["id"], "ytd-" + YT17)   # 23:30 UTC = 00:30 del 11 en España
        self.assertIsNone(o.buscar_directo("10/12", solo17)[0])
        self.assertEqual(o.buscar_directo("https://www.youtube.com/live/" + YT17 + "?si=x", c)[0]["id"], "ytd-" + YT17)
        self.assertEqual(o.buscar_directo("https://youtu.be/" + YT23, c)[0]["id"], "2958571882")
        self.assertIsNone(o.buscar_directo("https://youtu.be/JmN2TupXad4", c)[0])
        self.assertIn("(11/12)", o.lista_directos(c))

    def _pedir(self, pedido, de_youtube=None, e=None):
        from shorts import ordenes as o
        e = e if e is not None else {"vods": {}}
        lanzados, mandados = [], []
        with mock.patch.object(twitch, "canal", lambda login, n=10: {"vods": copy.deepcopy(self.TW)}), \
                mock.patch.object(principal, "_directos_youtube",
                                  lambda: copy.deepcopy(self.YT if de_youtube is None else de_youtube)), \
                mock.patch.object(principal, "lanzar_directo", lambda vid, *a, **k: lanzados.append(vid) or True), \
                mock.patch.object(o, "mandar", mandados.append):
            principal._pedido_directo({"twitch": "cacharrearconjuan"}, e, pedido)
        return e, lanzados, mandados

    def test_directo_17_sale_de_youtube(self):
        e, lanzados, mandados = self._pedir("17")
        self.assertEqual(lanzados, ["ytd-" + YT17])
        v = e["vods"]["ytd-" + YT17]
        self.assertEqual((v["estado"], v["segundos"]), ("pedido", 7805))
        self.assertIn("lo saco de YouTube", mandados[0])

    def test_directo_que_no_esta_en_ningun_sitio(self):
        e, lanzados, mandados = self._pedir("40")
        self.assertEqual(lanzados, [])
        self.assertIn("Twitch y YouTube", mandados[0])
        self.assertIn("#17", mandados[0])
        e, lanzados, mandados = self._pedir("40", de_youtube=[])
        self.assertNotIn("#17", mandados[0])

    def test_enlace_de_otro_video_pasa_a_video(self):
        e, lanzados, mandados = self._pedir("https://youtu.be/JmN2TupXad4")
        self.assertEqual((lanzados, mandados), ([], []))
        self.assertEqual(e["pedido_video"], "https://youtu.be/JmN2TupXad4")
        e, lanzados, _ = self._pedir("https://www.youtube.com/watch?v=" + YT17)
        self.assertEqual(lanzados, ["ytd-" + YT17])

    def test_fuente_solo_youtube(self):
        from shorts import fuente
        vod, v = {"id": "ytd-" + YT17}, {"yt_tramos": [[YT17, 0.0, 7805]]}
        llamadas = []
        with mock.patch.object(twitch, "urls_hls", lambda vid: self.fail("no hay Twitch al que volver")), \
                mock.patch.dict(os.environ, {"YT_PROXY": ""}):
            with self.assertRaises(fuente.FalloFuente):
                fuente.urls({"fuente_directos": "youtube"}, vod, v)
        fuente._espejos.clear()
        with mock.patch.object(twitch, "urls_hls", lambda vid: self.fail("no hay Twitch al que volver")), \
                mock.patch.dict(os.environ, {"YT_PROXY": "http://proxy:8888"}), \
                mock.patch.object(fuente, "espejo", lambda *a, **k: llamadas.append(a[:2] + a[3:5]) or "lista.m3u8"):
            self.assertEqual(fuente.urls({"fuente_directos": "twitch"}, vod, v)["fuente"], "youtube:" + YT17)
            fuente.urls({}, vod, v, 7790, 7820)                     # roza el final: sigue siendo YouTube
        self.assertEqual(llamadas, [(YT17, 0.0, None, None), (YT17, 0.0, 7790, 7820)])

        def falla(*a, **k):
            raise fuente.FalloFuente("HTTP Error 403: Forbidden")
        fuente._espejos.clear()
        with mock.patch.object(twitch, "urls_hls", lambda vid: self.fail("no hay Twitch al que volver")), \
                mock.patch.dict(os.environ, {"YT_PROXY": "http://proxy:8888"}), mock.patch.object(fuente, "espejo", falla):
            with self.assertRaises(fuente.FalloFuente) as cm:
                fuente.urls({}, vod, v)
        self.assertIn("403", str(cm.exception))

    def test_alinear(self):
        v = {}
        principal._alinear_youtube({}, {"id": "ytd-" + YT17, "segundos": 7805}, v)
        self.assertEqual((v["yt_tramos"], v["yt_directo"]), ([[YT17, 0.0, 7805]], YT17))
        # Twitch ya borró el #18: la RSS no lo trae (solo las 15 últimas subidas) y se busca por la API
        vistos = []
        vod = {"id": "2955517776", "titulo": "GTA 6 Modo Historia #18 | CAPITULO 3 | PS5", "creado": "2026-12-11T10:34:29Z"}
        with mock.patch.object(youtube, "videos_del_canal", lambda cid: []), \
                mock.patch.object(youtube, "token_acceso", lambda: "tok"), \
                mock.patch.object(youtube, "directos_del_canal", lambda tok: copy.deepcopy(self.YT)), \
                mock.patch.object(youtube, "alinear_directo",
                                  lambda tok, t, c, videos: vistos.append([x["id"] for x in videos]) or [("Yt18_abcdef", -2.0, 9000)]):
            v = {}
            principal._alinear_youtube({"youtube_canal": "UC"}, vod, v)
            self.assertEqual(v["yt_tramos"], [["Yt18_abcdef", -2.0, 9000]])
            v = {"yt_directo": "Yt18_zzzzzz"}                     # título cambiado en YouTube: se usa el apuntado
            principal._alinear_youtube({"youtube_canal": "UC"}, dict(vod, titulo="GTA 6 #18 (editado)"), v)
        self.assertEqual(vistos[0], [YT23, "Yt18_abcdef", YT17])
        self.assertEqual(vistos[1], ["Yt18_zzzzzz"])

    def test_buscar_vod(self):
        e = {"vods": {"ytd-" + YT17: {"titulo": "GTA 6 Modo Historia #17", "segundos": 7805, "creado": "2026-12-10T23:30:00Z"},
                      "2955517776": {"titulo": "GTA 6 Modo Historia #18", "segundos": 9000, "creado": "2026-12-11T10:34:29Z",
                                     "juego": "Grand Theft Auto VI", "yt_directo": "Yt18_abcdef"},
                      "2955685119": {"titulo": "GTA 6 Modo Historia #20", "segundos": 9000}}}
        conf = {"twitch": "cacharrearconjuan"}
        self.assertEqual(principal._buscar_vod(conf, "ytd-" + YT17, e)[0]["segundos"], 7805)

        def caducado(*a, **k):
            raise twitch.FalloTwitch("ese VOD no existe o ya caducó")
        with mock.patch.object(twitch, "canal", lambda login, n=10: {"vods": []}), mock.patch.object(twitch, "vod", caducado):
            self.assertEqual(principal._buscar_vod(conf, "2955517776", e)[0]["juego"], "Grand Theft Auto VI")
            with self.assertRaises(twitch.FalloTwitch):           # sin copia de YouTube conocida
                principal._buscar_vod(conf, "2955685119", e)
        ficha = {"titulo": "GTA 6 Modo Historia #17", "creado": "2026-12-10T23:30:00Z", "segundos": 7805, "emitido": True}
        with mock.patch.object(youtube, "token_acceso", lambda: "tok"), \
                mock.patch.object(youtube, "directo_por_id", lambda tok, vid: dict(ficha, id=vid)):
            vod, _ = principal._buscar_vod(conf, "ytd-" + YT17, {"vods": {}})     # el trabajo empezó antes que la ronda
        self.assertEqual((vod["id"], vod["segundos"]), ("ytd-" + YT17, 7805))

    def test_enlaces(self):
        from shorts import ordenes as o
        self.assertEqual(o.enlace_twitch("ytd-" + YT17, 125), f"https://youtu.be/{YT17}?t=125")
        self.assertEqual(o.enlace("2955517776", 100, {"yt_tramos": [["Yt18_abcdef", 5.0, 9000]]}),
                         "https://youtu.be/Yt18_abcdef?t=105")
        self.assertTrue(o.enlace("2955517776", 100, {}).startswith("https://www.twitch.tv/videos/2955517776"))
        self.assertEqual(o.enlace("yt:qBd27RUu-D4", 125, {"yt_tramos": [["x", 1.0, 9]]}), "https://youtu.be/qBd27RUu-D4?t=125")
        self.assertIn(f"youtu.be/{YT17}?t=60", o.mensaje_ideas("ytd-" + YT17, "GTA #17", [
            {"n": 1, "titulo": "Algo", "inicio": 60, "fin": 100, "trozos": [[60, 100]], "estado": "propuesta"}]))

    def test_sin_proxy_avisa_claro_y_no_reintenta(self):
        from shorts import fuente, ordenes as o
        tmp = tempfile.mkdtemp()
        ruta = os.path.join(tmp, "estado.json")
        est.guardar({"vods": {"ytd-" + YT17: {"titulo": "GTA 6 Modo Historia #17 | CAPITULO 3 | PS5", "segundos": 7805,
                                              "creado": "2026-12-10T23:30:00Z", "estado": "pedido", "intentos": 0}}}, ruta)
        mandados = []
        with mock.patch.dict(os.environ, {"YT_PROXY": "", "SHORTS_CACHE": os.path.join(tmp, "cache")}), \
                mock.patch.object(o, "mandar", mandados.append):
            principal.procesar(CONF, ruta, "ytd-" + YT17, os.path.join(tmp, "trabajo"), modo="prueba")
        v = est.cargar(ruta)["vods"]["ytd-" + YT17]
        self.assertEqual(v["estado"], "error")
        self.assertIn("proxy", mandados[0])
        self.assertIn("yt-proxy", mandados[0])


class TestFlujoDirectoDeYouTube(FlujoBase):
    """De punta a punta: /directo 17 (Twitch ya lo borró) → ideas sacadas de YouTube → /subir → Short subido
    con el enlace al segundo del directo de YouTube."""

    def test_de_punta_a_punta(self):
        from shorts import fuente, ordenes as o
        conf = dict(CONF, modo_shorts="ideas")
        clave = "ytd-" + YT17
        ficha = {"id": YT17, "titulo": "GTA 6 Modo Historia #17 | CAPITULO 3 | PS5", "segundos": 1200,
                 "creado": est.iso(est.ahora() - timedelta(days=9)), "publicado": "", "emitido": True}
        mandados, videos, lanzados, bajadas = [], [], [], []

        def montar_trozos(video, trozos, titulo, subs, archivo, registro=print, **_):
            os.makedirs(os.path.dirname(archivo), exist_ok=True)
            with open(archivo, "wb") as f:
                f.write(b"mp4" * 100)
            return archivo
        fuente._espejos.clear()
        with mock.patch.object(principal, "_directos_youtube", lambda: [dict(ficha)]), \
                mock.patch.object(principal, "lanzar_directo", lambda vid, *a, **k: lanzados.append(vid) or True), \
                mock.patch.object(o, "mandar", mandados.append), \
                mock.patch.object(o, "mandar_video", lambda archivo, texto, **k: videos.append(texto)), \
                mock.patch.object(montaje, "montar_trozos", montar_trozos), \
                mock.patch.object(twitch, "urls_hls", lambda vid: self.fail("Twitch ya no lo tiene")), \
                mock.patch.object(fuente, "espejo", lambda yid, desfase, carpeta, a=None, b=None, **k:
                                  bajadas.append((yid, desfase, a, b)) or os.path.join(self.tmp, "lista.m3u8")), \
                mock.patch.object(principal, "_subidas_youtube", lambda n=20: None), \
                mock.patch.dict(os.environ, {"YT_PROXY": "http://proxy:8888", "PUBLICAR": "si"}):
            e = est.cargar(self.ruta)
            principal._pedido_directo(conf, e, "17")
            est.guardar(e, self.ruta)
            self.assertEqual(lanzados, [clave])
            # El trabajo aparte de /directo
            principal.preparar_directo(self.ruta, clave)
            v = principal.procesar(conf, self.ruta, clave, self.trabajo)
            self.assertEqual(v["estado"], "ideas")
            self.assertEqual(v["yt_tramos"], [[YT17, 0.0, 1200]])
            self.assertEqual(bajadas[0], (YT17, 0.0, None, None))        # el directo entero, de YouTube
            ideas_msg = next(m for m in mandados if m.startswith("🎬"))
            self.assertIn(f"https://youtu.be/{YT17}?t=", ideas_msg)
            self.assertTrue(videos)
            e = est.cargar(self.ruta)
            self.assertEqual(e["ideas_vod"], clave)
            n = e["vods"][clave]["ideas"][0]["n"]
            o.atender(e, [f"/subir {n} ya"], programados=[])
            est.guardar(e, self.ruta)
            principal.montar_ordenes(conf, self.ruta, self.trabajo)
        self.assertEqual(len(self.subidas), 1)
        self.assertIn(f"https://youtu.be/{YT17}?t=", self.subidas[0]["snippet"]["description"])
        self.assertEqual(bajadas[-1][:2], (YT17, 0.0))                   # el tramo del Short, también de YouTube
        idea = est.cargar(self.ruta)["vods"][clave]["ideas"][0]
        self.assertEqual(idea["estado"], "subida")


class TestDirectosConRestriccionDeEdad(ConRed):
    """Los directos de GTA 6 en YouTube tienen restricción de edad: sin iniciar sesión no se bajan (visto en
    los registros del 19-dic con b_0CGN12gbU: «Sign in to confirm your age»)."""

    def test_la_lista_marca_la_restriccion(self):
        self.rutas["youtube/v3/channels"] = resp(200, {"items": [{"contentDetails": {"relatedPlaylists": {"uploads": "UUx"}}}]})
        self.rutas["youtube/v3/playlistItems"] = resp(200, {"items": [{"contentDetails": {"videoId": "A"}},
                                                                      {"contentDetails": {"videoId": "B"}}]})
        a = _video_api("A", "GTA 6 Modo Historia #17", "2026-12-10T23:30:00Z")
        a["contentDetails"]["contentRating"] = {"ytRating": "ytAgeRestricted"}
        b = _video_api("B", "Resident Evil Requiem #1", "2026-12-09T15:00:00Z")
        self.rutas["youtube/v3/videos"] = resp(200, {"items": [a, b]})
        self.assertEqual([(x["id"], x["edad"]) for x in youtube.directos_del_canal("tok")], [("A", True), ("B", False)])

    def test_directo_con_restriccion_no_lanza_el_trabajo(self):
        from shorts import ordenes as o
        tw = [{"id": "2958571882", "titulo": "GTA 6 Modo Historia #23 | CAPITULO 4 | PS5", "creado": "2026-12-14T14:40:21Z",
               "segundos": 7056}]
        yt = [{"id": YT17, "titulo": "GTA 6 Modo Historia #17 | CAPITULO 3 | PS5", "creado": "2026-12-10T23:30:00Z",
               "publicado": "", "segundos": 7805, "edad": True}]
        e, lanzados, mandados = {"vods": {}}, [], []
        with mock.patch.object(twitch, "canal", lambda login, n=10: {"vods": copy.deepcopy(tw)}), \
                mock.patch.object(principal, "_directos_youtube", lambda: copy.deepcopy(yt)), \
                mock.patch.object(principal, "lanzar_directo", lambda vid, *a, **k: lanzados.append(vid) or True), \
                mock.patch.object(o, "mandar", mandados.append):
            principal._pedido_directo({"twitch": "cacharrearconjuan"}, e, "17")
        self.assertEqual((lanzados, e["vods"]), ([], {}))
        self.assertIn("restricción de edad", mandados[0])
        self.assertIn("#23", mandados[0])                                 # lo que Twitch aún guarda

    def test_fuente_traduce_el_error_de_edad(self):
        from shorts import fuente

        def edad(*a, **k):
            raise fuente.FalloFuente("ERROR: [youtube] " + YT17 + ": Sign in to confirm your age. This video may be "
                                     "inappropriate for some users. Use --cookies-from-browser or --cookies")
        fuente._espejos.clear()
        with mock.patch.dict(os.environ, {"YT_PROXY": "http://proxy:8888"}), mock.patch.object(fuente, "espejo", edad):
            with self.assertRaises(fuente.FalloFuente) as cm:
                fuente.urls({}, {"id": "ytd-" + YT17}, {"yt_tramos": [[YT17, 0.0, 7805]]})
        self.assertIn("restricción de edad", str(cm.exception))
        self.assertNotIn("cookies", str(cm.exception))


# --- TikTok sin API (fase 1) y lo de la auditoría de Gemini (19-dic) ---------------------------

def _idea_tiktok(n=192, titulo="Instalar Juego + Update PKG a la vez desde NAS en PS5 🎮", **extra):
    return dict({"n": n, "titulo": titulo, "gancho": "El gestor detecta la base y la actualización y las instala seguidas.",
                 "estado": "programada", "youtube": "KmjeTfZbg0o", "trozos": [[10.0, 74.0]], "inicio": 10.0,
                 "fin": 74.0}, **extra)


class TestTikTok(unittest.TestCase):
    AHORA = datetime(2026, 12, 19, 17, 0, tzinfo=timezone.utc)

    def test_texto_sin_enlace_y_con_hashtags(self):
        from shorts import tiktok
        t = tiktok.texto(_idea_tiktok(), {"titulo": "PS5 PKG MANAGER: Cómo instalar PKG por navegador"})
        self.assertNotIn("http", t)
        self.assertNotIn("youtu", t.lower().replace("youtube (cacharrear", ""))
        self.assertIn("enlace en mi perfil", t)
        tags = t.splitlines()[-1].split()
        self.assertLessEqual(len(tags), 5)
        self.assertEqual(tags[:2], ["#ps5", "#homelab"])                  # PS5 y NAS
        self.assertEqual(tags[-2:], ["#tecnologia", "#cacharrearconjuan"])
        self.assertIn("El gestor detecta", t)

    def test_palabras_delicadas(self):
        from shorts import tiktok
        self.assertEqual(tiktok.delicadas("Instalar Juego + Update PKG a la vez"), (["pkg"], []))
        self.assertEqual(tiktok.delicadas("⚠️ AVISO CRÍTICO: tu PS5 se actualiza sola si instalas FPKG"), (["fpkg"], []))
        self.assertEqual(tiktok.delicadas("Internet actualiza YouTube y rompe el Exploit"), ([], ["exploit"]))
        self.assertEqual(tiktok.delicadas("⚙️ DNS de prueba: cómo saber si tu router bloquea"), ([], []))

    def test_cuando_subirlo(self):
        from shorts import tiktok
        self.assertIn("Prográmalo en TikTok a esa hora", tiktok.cuando({"publicar_en": "2026-12-20T16:00:00Z"}, self.AHORA))
        self.assertIn("domingo 20/12 a las 17:00", tiktok.cuando({"publicar_en": "2026-12-20T16:00:00Z"}, self.AHORA))
        lejos = tiktok.cuando({"publicar_en": "2027-01-05T18:00:00Z"}, self.AHORA)
        self.assertIn("a partir del sábado 26/12", lejos)
        self.assertIn("Ya está en YouTube", tiktok.cuando({"publicar_en": "2026-12-19T10:00:00Z"}, self.AHORA))
        self.assertIn("Ya está en YouTube", tiktok.cuando({}, self.AHORA))

    def test_cabe_en_telegram(self):
        import subprocess
        from shorts import tiktok
        d = tempfile.mkdtemp()
        grande = os.path.join(d, "g.mp4")
        subprocess.run(["ffmpeg", "-nostdin", "-loglevel", "error", "-y", "-f", "lavfi", "-i", "testsrc2=size=540x960:rate=30",
                        "-f", "lavfi", "-i", "sine=frequency=440", "-t", "4", "-c:v", "libx264", "-b:v", "6M",
                        "-c:a", "aac", "-shortest", grande], check=True, timeout=120)
        self.assertGreater(os.path.getsize(grande), 0.6 * 1024 * 1024)
        self.assertEqual(tiktok.para_telegram(grande, tope_mb=10), grande)      # cabe: tal cual
        chico = tiktok.para_telegram(grande, tope_mb=0.6)
        self.assertNotEqual(chico, grande)
        self.assertLessEqual(os.path.getsize(chico), 0.6 * 1024 * 1024)
        self.assertAlmostEqual(tiktok._duracion(chico), 4.0, delta=0.3)

    def test_mandar_video_y_texto_copiable(self):
        from shorts import ordenes as o, tiktok
        videos, textos = [], []
        archivo = tempfile.NamedTemporaryFile(suffix=".mp4", delete=False).name
        with mock.patch.object(o, "mandar_video", lambda ruta, texto, ligero=True: videos.append((ruta, texto, ligero)) or True), \
                mock.patch.object(o, "mandar", lambda texto, html=False, copiar=None: textos.append((texto, html)) or True):
            self.assertTrue(tiktok.mandar(archivo, _idea_tiktok(publicar_en="2026-12-28T18:00:00Z"), ahora=self.AHORA))
        ruta, pie, ligero = videos[0]
        self.assertEqual((ruta, ligero), (archivo, False))                   # tal cual, sin bajarle la calidad
        self.assertIn("🎵 Para TikTok · 192.", pie)
        self.assertIn("lunes 28/12 a las 19:00", pie)
        self.assertIn("⛔", pie)                                              # habla de PKG
        texto, es_html = textos[0]
        self.assertTrue(es_html and texto.startswith("<pre>") and texto.endswith("</pre>"))
        self.assertNotIn("http", texto)

    def test_apuntar(self):
        from shorts import ordenes as o, tiktok
        i, avisos = _idea_tiktok(), []
        with mock.patch.object(o, "mandar", avisos.append):
            tiktok.apuntar(i, False)
            self.assertEqual((i["tiktok"], i["tiktok_fallos"]), ("pedido", 1))
            tiktok.apuntar(i, False)
            tiktok.apuntar(i, False)
        self.assertEqual(i["tiktok"], "fallo")
        self.assertIn("Lo reintento en 30 min", avisos[0])
        self.assertIn("/tiktok 192", avisos[-1])
        tiktok.apuntar(i, True)
        self.assertEqual(i["tiktok"], "mandado")
        self.assertNotIn("tiktok_fallos", i)


class TestTikTokOrdenes(unittest.TestCase):
    AHORA = datetime(2026, 12, 19, 17, 0, tzinfo=timezone.utc)

    def estado(self):
        return {"vods": {
            "yt:HTYCXKcycYM": {"titulo": "Vídeo A", "ideas": [
                _idea_tiktok(171, "⚙️ DNS de prueba", publicar_en="2026-12-20T16:00:00Z", youtube="Ya8Hd3WIml0"),
                _idea_tiktok(172, "Otra", publicar_en="2026-12-22T18:00:00Z", youtube="v172", tiktok="mandado"),
                dict(_idea_tiktok(174, "Sin subir"), estado="propuesta", youtube=None)]},
            "yt:3vFmtU2TPR0": {"titulo": "Vídeo B", "ideas": [
                _idea_tiktok(192, publicar_en="2026-12-28T18:00:00Z"),
                _idea_tiktok(193, "Ya salió", publicar_en="2026-12-18T18:00:00Z", youtube="v193")]},
            "2957478836": {"titulo": "GTA 6 #21", "ideas": [dict(_idea_tiktok(3, "Me infiltro"), youtube="v3")]}}}

    def test_interpretar(self):
        from shorts import ordenes as o
        self.assertEqual(o.interpretar("/tiktok 171"), ("tiktok", [171]))
        self.assertEqual(o.interpretar("/tiktok 171 y 192"), ("tiktok", [171, 192]))
        self.assertEqual(o.interpretar("/tiktok"), ("tiktok", "todos"))
        self.assertEqual(o.interpretar("/tiktok todos"), ("tiktok", "todos"))

    def test_todos_y_numeros(self):
        from shorts import ordenes as o
        e = self.estado()
        r = o.atender(e, ["/tiktok todos"], ahora=self.AHORA)
        self.assertIn("2 Short(s): 171, 192", r[0])                      # ni la ya mandada ni la ya publicada
        self.assertEqual([i["n"] for _, i in o.tiktok_pendientes(e, self.AHORA)], [171, 192])
        r = o.atender(e, ["/tiktok 174", "/tiktok 3", "/tiktok 193"], ahora=self.AHORA)
        self.assertIn("aún no está subida", r[0])
        self.assertIn("Directo con Juan", r[1])
        self.assertIn("Te preparo para TikTok la 193", r[2])                # una ya publicada, si se pide por número
        self.assertTrue(o.atender(self.estado(), ["/tiktok"], ahora=self.AHORA)[0].startswith("🎵 Te preparo para TikTok 2"))

    def test_reintento_espera(self):
        from shorts import ordenes as o
        e = self.estado()
        i = e["vods"]["yt:HTYCXKcycYM"]["ideas"][0]
        i.update(tiktok="pedido", tiktok_reintentar="2026-12-19T17:30:00Z")
        self.assertEqual(o.tiktok_pendientes(e, self.AHORA), [])
        self.assertEqual(len(o.tiktok_pendientes(e, self.AHORA + timedelta(minutes=31))), 1)


class TestTikTokRonda(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.ruta = os.path.join(self.tmp, "estado.json")

    def _montar(self, yt_id, idea, analisis, archivo, registro=print, **_):
        os.makedirs(os.path.dirname(archivo), exist_ok=True)
        with open(archivo, "wb") as f:
            f.write(b"mp4")

    def test_paquetes_por_ronda(self):
        from shorts import largos, tiktok
        e = {"vods": {"yt:3vFmtU2TPR0": {"titulo": "B", "youtube_largo": "3vFmtU2TPR0", "ideas": [
            _idea_tiktok(192, publicar_en="2026-12-28T18:00:00Z", tiktok="pedido"),
            _idea_tiktok(191, "Antes", publicar_en="2026-12-24T18:00:00Z", tiktok="pedido", youtube="v191")]}}}
        est.guardar(e, self.ruta)
        mandados = []
        with mock.patch.object(largos, "_subtitulos", lambda *a, **k: {"subtitulos": [[0, 1, "hola"]]}), \
                mock.patch.object(largos, "_montar_idea", self._montar), \
                mock.patch.object(tiktok, "mandar", lambda archivo, idea, v=None, tope=48: mandados.append(idea["n"]) or True):
            largos.paquetes_tiktok({"tiktok": {"activo": True, "max_por_ronda": 1}}, self.ruta, self.tmp)
        self.assertEqual(mandados, [191])                                  # la que sale antes; una por vuelta
        ideas = {i["n"]: i for i in est.cargar(self.ruta)["vods"]["yt:3vFmtU2TPR0"]["ideas"]}
        self.assertEqual((ideas[191]["tiktok"], ideas[192]["tiktok"]), ("mandado", "pedido"))

    def test_tras_programar_llega_solo(self):
        from shorts import largos, ordenes as o, tiktok
        idea = dict(_idea_tiktok(192, publicar_en="2026-12-28T18:00:00Z"), estado="en_cola", youtube=None)
        e = {"vods": {"yt:3vFmtU2TPR0": {"titulo": "B", "youtube_largo": "3vFmtU2TPR0", "segundos": 600, "ideas": [idea]}}}
        est.guardar(e, self.ruta)
        paquetes = []
        with mock.patch.object(largos, "_subtitulos", lambda *a, **k: {"subtitulos": [[0, 1, "hola"]]}), \
                mock.patch.object(largos, "_montar_idea", self._montar), \
                mock.patch.object(largos, "acceso", lambda: "tok"), \
                mock.patch.object(largos, "comprobar_canal_principal", lambda *a: "Cacharrear con Juan"), \
                mock.patch.object(youtube, "subidas_recientes", lambda *a, **k: {}), \
                mock.patch.object(youtube, "subir", lambda token, archivo, meta: "nuevoVid123"), \
                mock.patch.object(o, "mandar", lambda *a, **k: True), \
                mock.patch.object(tiktok, "mandar", lambda archivo, idea, v=None, tope=48: paquetes.append(idea["n"]) or True):
            largos.montar({"tiktok": {"activo": True}}, self.ruta, self.tmp, "yt:3vFmtU2TPR0", fallo=lambda *a: None)
            largos.montar({"tiktok": {"activo": False}}, self.ruta, self.tmp, "yt:3vFmtU2TPR0", fallo=lambda *a: None)
        guardada = est.cargar(self.ruta)["vods"]["yt:3vFmtU2TPR0"]["ideas"][0]
        self.assertEqual((guardada["estado"], guardada["youtube"], guardada["tiktok"]), ("programada", "nuevoVid123", "mandado"))
        self.assertEqual(paquetes, [192])


class TestSoloAdministradores(unittest.TestCase):
    def _updates(self, admins_ok=True):
        def api(metodo, datos=None, timeout=30, token=None):
            self.llamadas.append((metodo, datos))
            if metodo == "getUpdates":
                return resp(200, {"ok": True, "result": [
                    {"update_id": 1, "message": {"chat": {"id": -100}, "from": {"id": 11}, "text": "/subir 1 ya"}},
                    {"update_id": 2, "message": {"chat": {"id": -100}, "from": {"id": 22}, "text": "/no 3 feo"}},
                    {"update_id": 3, "message": {"chat": {"id": -100}, "from": {"id": 1087968824},
                                                 "sender_chat": {"id": -100}, "text": "/cola"}},
                    {"update_id": 4, "message": {"chat": {"id": -100}, "from": {"id": 22}, "text": "hola"}},
                    {"update_id": 5, "channel_post": {"chat": {"id": -100}, "text": "/ideas"}},
                    {"update_id": 6, "message": {"chat": {"id": 555, "type": "supergroup"}, "from": {"id": 22},
                                                 "text": "/vincular"}},
                    {"update_id": 7, "message": {"chat": {"id": 777, "type": "private"}, "from": {"id": 33},
                                                 "text": "/vincular"}}]})
            if metodo == "getChatAdministrators":
                return resp(200, {"ok": True, "result": [{"user": {"id": 11}}]}) if admins_ok else resp(500, {"ok": False})
            return resp(200, {"ok": True})
        return api

    def setUp(self):
        self.llamadas = []

    def test_solo_los_administradores(self):
        from shorts import ordenes as o
        with mock.patch.object(o, "_api", self._updates()), \
                mock.patch.dict(os.environ, {"TELEGRAM_ORDENES_TOKEN": "t", "TELEGRAM_CHAT_ID": "-100"}):
            textos, siguiente = o.mensajes_nuevos(0)
        self.assertEqual(textos, ["/subir 1 ya", "/cola", "/ideas"])
        self.assertEqual(siguiente, 8)
        avisos = [d for m, d in self.llamadas if m == "sendMessage"]
        self.assertTrue(any("administradores" in d["text"] and d["chat_id"] == "-100" for d in avisos))
        self.assertFalse(any(d["chat_id"] == "555" for d in avisos))          # /vincular no contesta sin HABILITAR_VINCULAR
        self.assertFalse(any(d["chat_id"] == "777" for d in avisos))          # por privado, no

    def test_si_telegram_no_da_la_lista_no_se_atiende_a_nadie(self):
        """Falla cerrado (Gemini, 19-dic): esta ronda no se lee nada y el offset no avanza, así que las órdenes
        siguen ahí para la siguiente; antes se aceptaban las de cualquiera del grupo."""
        from shorts import ordenes as o
        with mock.patch.object(o, "_api", self._updates(admins_ok=False)), \
                mock.patch.dict(os.environ, {"TELEGRAM_ORDENES_TOKEN": "t", "TELEGRAM_CHAT_ID": "-100"}):
            with self.assertRaises(RuntimeError):
                o.mensajes_nuevos(0)


class TestVideoDelCanal(unittest.TestCase):
    def _pedir(self, info):
        from shorts import largos, ordenes as o
        e = {"vods": {}, "pedido_video": "https://youtu.be/AbCdEfGhIjK",
             "latido": {"principal": est.iso(est.ahora())}}
        mandados, lanzados = [], []
        with mock.patch.object(largos, "credenciales", lambda: {"x": 1}), \
                mock.patch.object(largos, "acceso", lambda: "tok"), \
                mock.patch.object(largos, "comprobar_canal_principal", lambda *a: "Cacharrear con Juan"), \
                mock.patch.object(largos, "info_video", lambda token, vid: dict(info, id=vid)), \
                mock.patch.object(youtube, "canal_del_token", lambda token: ("UCprincipal", "Cacharrear con Juan")), \
                mock.patch.object(largos, "en_marcha", lambda e, vid: False), \
                mock.patch.object(principal, "_lanzar_largo", lambda e, video, aviso: lanzados.append(video["id"]) or True), \
                mock.patch.object(o, "mandar", mandados.append):
            principal._videos_largos(e)
        return mandados, lanzados

    def test_de_otro_canal_no(self):
        mandados, lanzados = self._pedir({"titulo": "GTA 6 #17", "segundos": 7800, "directo": True, "privacidad": "public",
                                          "emision": "none", "canal": "UCdirecto"})
        self.assertEqual(lanzados, [])
        self.assertIn("no es de Cacharrear con Juan", mandados[0])

    def test_estreno_largo_del_canal_si(self):
        mandados, lanzados = self._pedir({"titulo": "Guía completa", "segundos": 3000, "directo": True, "privacidad": "public",
                                          "emision": "none", "canal": "UCprincipal"})
        self.assertEqual(lanzados, ["AbCdEfGhIjK"])

    def test_short_no(self):
        mandados, lanzados = self._pedir({"titulo": "Un Short", "segundos": 50, "directo": False, "privacidad": "public",
                                          "emision": "none", "canal": "UCprincipal"})
        self.assertIn("es un Short", mandados[0])


class TestNuevoLargoQueParaceDirecto(unittest.TestCase):
    def test_avisa_una_vez(self):
        from shorts import largos, ordenes as o
        e = {"principal": {"vistos": ["viejo"], "desde": "2026-12-19T00:00:00Z"}}
        lista = [{"id": "nuevo50", "titulo": "Guía completa de Proxmox", "privacidad": "public", "directo": True,
                  "segundos": 3000, "emision": "none", "publicado": "2026-12-19T15:00:00Z"},
                 {"id": "normal", "titulo": "Truco DNS", "privacidad": "public", "directo": False,
                  "segundos": 600, "emision": "none", "publicado": "2026-12-19T15:00:00Z"},
                 # 19-dic: el directo #22 de GTA, en el canal principal, sacó un aviso que solo confundía
                 {"id": "zCOyte5qQhw", "titulo": "GTA 6 Modo Historia #22 | CAPITULO 4 | PS5", "privacidad": "public",
                  "directo": True, "segundos": 6360, "emision": "none", "publicado": "2026-12-19T16:00:00Z"}]
        mandados = []
        with mock.patch.object(youtube, "listar_subidas", lambda tok, n=15: [dict(x) for x in lista]), \
                mock.patch.object(o, "mandar", mandados.append):
            self.assertEqual([x["id"] for x in largos.nuevos(e, {}, token="tok")], ["normal"])
            self.assertEqual(largos.nuevos(e, {}, token="tok"), [])
        self.assertEqual(len(mandados), 1)
        self.assertIn("/video https://youtu.be/nuevo50", mandados[0])
        self.assertIn("zCOyte5qQhw", e["principal"]["vistos"])           # visto, sin aviso


# --- El juez (19-dic: de 25 ideas de directos, Juan eligió 4; plan revisado con Gemini) -------------------

def _veredicto(**kw):
    v = {"nota": 8, "decision": "subir", "que_pasa": "pasa algo", "se_entiende_solo": True, "tiene_final": True,
         "gancho_inicio": True, "relleno": False, "repetido_de": None, "titulo": "", "empieza_en": "", "motivo": ""}
    v.update(kw)
    return v


class TestJuez(unittest.TestCase):
    def test_topes_en_el_codigo(self):
        from shorts import juez
        self.assertEqual(juez.nota_final(_veredicto(), "principal", True), 8)
        self.assertEqual(juez.nota_final(_veredicto(se_entiende_solo=False), "principal", True), 0)
        self.assertEqual(juez.nota_final(_veredicto(relleno=True), "directo", True), 0)
        self.assertEqual(juez.nota_final(_veredicto(decision="descartar"), "directo", True), 0)
        self.assertEqual(juez.nota_final(_veredicto(repetido_de=2), "directo", True), 0)
        self.assertEqual(juez.nota_final(_veredicto(decision="flojo", nota=9), "directo", True), 6)
        self.assertEqual(juez.nota_final(_veredicto(tiene_final=False, nota=9), "directo", True), 5)
        self.assertEqual(juez.nota_final(_veredicto(gancho_inicio=False), "principal", True), 6)
        self.assertEqual(juez.nota_final(_veredicto(gancho_inicio=False), "directo", True), 8)
        # Sin imagen, en los directos nunca pasa el listón (7); en el canal principal, como mucho un 7
        self.assertEqual(juez.nota_final(_veredicto(nota=9), "directo", False), 6)
        self.assertEqual(juez.nota_final(_veredicto(nota=9), "principal", False), 7)
        self.assertIsNone(juez.nota_final(None, "directo", True))

    def test_prompt_sin_anclaje(self):
        from shorts import juez
        s = juez.SISTEMA.format(que="del vídeo", criterios="c", anclas="a", gustos="", extra="", campos="")
        self.assertNotIn('"nota": 7', s)
        self.assertNotIn('"se_entiende_solo": true,', s)
        self.assertIn("true|false", s)
        self.assertIn("Juan quiere 5 para elegir", s)
        self.assertNotIn("prefiere 3 buenos", s)

    def test_leer(self):
        from shorts import juez
        out = {"candidatos": [{"id": "1", "nota": "8.4", "decision": "Subir", "se_entiende_solo": "true",
                               "tiene_final": "false", "relleno": "no", "repetido_de": "null", "que_pasa": "x"},
                              {"id": 2, "nota": 3, "decision": "DESCARTAR"}, {"id": 9, "nota": 9}]}
        r = juez.leer(out, {1, 2})
        self.assertEqual(set(r), {1, 2})
        self.assertEqual((r[1]["nota"], r[1]["decision"], r[1]["tiene_final"], r[1]["relleno"], r[1]["repetido_de"]),
                         (8, "subir", False, False, None))
        self.assertEqual(r[2]["decision"], "descartar")

    def test_tandas_por_tokens(self):
        from shorts import juez
        fichas = [(k, "x" * 3200) for k in range(1, 7)]            # unos 1.000 tokens cada una
        self.assertEqual([len(t) for t in juez.tandas(fichas, "s" * 320, 4800)], [4, 2])
        self.assertEqual([len(t) for t in juez.tandas(fichas[:2], "s", 4800)], [2])

    def test_seleccionar(self):
        from shorts import juez
        c = [{"inicio": 0, "fin": 40, "juez_nota": 9},
             {"inicio": 100, "fin": 140, "juez_nota": 8, "fallo": 130},
             {"inicio": 200, "fin": 240, "juez_nota": 8, "fallo": 230},
             {"inicio": 300, "fin": 340, "juez_nota": 7, "fallo": 330},       # tercera muerte: fuera
             {"inicio": 400, "fin": 440, "juez_nota": 6},                     # no llega al listón
             {"inicio": 20, "fin": 60, "juez_nota": 7},                       # se pisa con el primero
             {"inicio": 500, "fin": 540, "juez_nota": None}]                  # sin juzgar: no entra
        elegidos, resto, flojas = juez.seleccionar(c, 5, umbral=7, max_fallos=2)
        self.assertEqual([x["inicio"] for x in elegidos], [0, 100, 200])
        self.assertFalse(flojas)
        self.assertEqual(len(resto), 4)
        malos = [{"inicio": 0, "fin": 40, "juez_nota": 5}, {"inicio": 100, "fin": 140, "juez_nota": 4},
                 {"inicio": 200, "fin": 240, "juez_nota": 6}, {"inicio": 300, "fin": 340, "juez_nota": 2}]
        elegidos, _, flojas = juez.seleccionar(malos, 5)
        self.assertTrue(flojas)
        self.assertEqual([x["inicio"] for x in elegidos], [0, 200])
        self.assertTrue(all(x.get("floja") for x in elegidos))
        # Con mínimo de 5: completa con los mejores que no llegan (primero 4 o más, luego el resto), nunca los 0
        for x in malos:
            x.pop("floja", None)
        malos.append({"inicio": 400, "fin": 440, "juez_nota": 0})            # descartado por el juez
        buenos = [{"inicio": 500, "fin": 540, "juez_nota": 8}]
        elegidos, _, flojas = juez.seleccionar(buenos + malos, 5, minimo=5)
        self.assertFalse(flojas)                                             # hay uno bueno
        self.assertEqual([x["inicio"] for x in elegidos], [0, 100, 200, 300, 500])
        self.assertEqual([bool(x.get("floja")) for x in elegidos], [True, True, True, True, False])

    def test_juzgar_en_una_llamada_y_parte_si_falla(self):
        from shorts import juez, ia
        cands = [{"inicio": 60 * k, "fin": 60 * k + 40, "titulo": f"Clip número {k}", "vista": "se ve algo",
                  "dicho": "esto es lo que se dice"} for k in range(1, 5)]
        llamadas = []

        def falso(conf, sistema, texto, ctx, validar=None, orden=None, max_tokens=None, **kw):
            ids = [int(x) for x in re.findall(r"^\[(\d+)\]", texto, re.M)]
            llamadas.append((ids, orden))
            out = {"candidatos": [{"id": i, "nota": 9 - i, "decision": "subir", "que_pasa": f"pasa la cosa {i}",
                                   "se_entiende_solo": True, "tiene_final": True, "gancho_inicio": True,
                                   "relleno": False} for i in ids]}
            if validar:
                validar(out)
            return out
        import re
        with mock.patch.object(ia, "pedir", falso):
            self.assertTrue(juez.juzgar({"juez": {}}, "principal", cands, {}, lambda *_: None))
        self.assertEqual(llamadas, [([1, 2, 3, 4], ["groq-directo"])])
        self.assertEqual([c["juez_nota"] for c in cands], [8, 7, 6, 5])

        partes = []

        def falla_si_muchos(conf, sistema, texto, ctx, validar=None, orden=None, max_tokens=None, **kw):
            ids = [int(x) for x in re.findall(r"^\[(\d+)\]", texto, re.M)]
            partes.append(len(ids))
            if len(ids) > 2:
                raise ia.FalloIA("HTTP 413")
            return {"candidatos": [{"id": i, "nota": 8, "decision": "subir", "que_pasa": "pasa algo concreto"}
                                   for i in ids]}
        with mock.patch.object(ia, "pedir", falla_si_muchos):
            self.assertTrue(juez.juzgar({"juez": {}}, "directo", cands, {}, lambda *_: None))
        self.assertEqual(partes, [4, 2, 2])
        self.assertTrue(all(c["juez_nota"] == 8 for c in cands))

        with mock.patch.object(ia, "pedir", lambda *a, **k: (_ for _ in ()).throw(ia.FalloIA("sin IA"))):
            self.assertFalse(juez.juzgar({"juez": {"max_llamadas": 3}}, "directo", cands, {}, lambda *_: None))
        self.assertTrue(all(c["juez_nota"] is None for c in cands))

    def test_juez_en_ingles_no_vale(self):
        from shorts import juez, ia
        validar = []

        def falso(conf, sistema, texto, ctx, validar=None, orden=None, max_tokens=None, **kw):
            out = {"candidatos": [{"id": 1, "nota": 8, "decision": "subir",
                                   "que_pasa": "The player escapes from the police and then crashes the car"}]}
            validar(out)
            return out
        with mock.patch.object(ia, "pedir", falso):
            self.assertFalse(juez.juzgar({"juez": {"max_llamadas": 1}}, "directo",
                                         [{"inicio": 0, "fin": 40, "titulo": "x"}], {}, validar.append))

    def test_gancho(self):
        from shorts import juez
        frases = [(100.0, 103.0, "bueno pues ahora lo que vamos a hacer"), (103.0, 106.0, "es lo siguiente vale"),
                  (106.0, 109.0, "si tu router no da wifi en toda la casa"), (109.0, 140.0, "lo pones de repetidor")]
        self.assertEqual(juez.gancho(frases, 100.0, 140.0, "Si tu router no da wifi", 30), 105.65)
        self.assertIsNone(juez.gancho(frases, 100.0, 140.0, "si tu router no da wifi", 38))   # quedaría corto
        self.assertIsNone(juez.gancho(frases, 100.0, 140.0, "algo que no se dice", 30))
        ciegas = [(100.0, 104.0, "bueno pues vamos alla"), (104.0, 108.0, "esto lo conectamos aqui y listo"),
                  (108.0, 150.0, "y ya funciona")]
        self.assertIsNone(juez.gancho(ciegas, 100.0, 150.0, "esto lo conectamos aqui", 30))
        self.assertIsNone(juez.gancho(frases, 100.0, 140.0, "bueno pues ahora lo", 30))      # ya empieza ahí


class TestVisionFiable(ConRed):
    def setUp(self):
        super().setUp()
        import numpy as np
        from shorts import vision
        vision._enfriando.clear()
        self.conf = {"ia": {"proveedores": []}, "vision": {"vueltas": 2, "enfriar_s": 180}}
        self.img = np.zeros((90, 160, 3), dtype=np.uint8)

    def tearDown(self):
        from shorts import vision
        vision._enfriando.clear()
        super().tearDown()

    def test_502_enfria_y_401_deja_fuera(self):
        from shorts import vision
        intentos = [("a", "https://a.example/v1/chat", "k", "m1", None), ("b", "https://b.example/v1/chat", "k", "m2", None)]
        self.rutas["a.example"] = resp(502, {"error": "upstream"})
        self.rutas["b.example"] = resp(401, {"error": "clave"})
        caidos = set()
        with mock.patch.object(vision, "_intentos", lambda conf: (list(intentos), {"google"})):
            self.assertIsNone(vision.mirar([self.img], self.conf, lambda *_: None, caidos))
            self.assertEqual(caidos, {"b/m2"})                    # la clave mal no se arregla reintentando
            self.assertIn("a/m1", vision._enfriando)              # el 502 solo aparta unos minutos
            antes = len(self.peticiones)
            self.rutas["a.example"] = resp(200, {"choices": [{"message": {"content":
                                                '{"descripcion": "Un coche choca contra un muro", "accion": 8}'}}]})
            self.assertIsNone(vision.mirar([self.img], self.conf, lambda *_: None, caidos, vueltas=1))
            self.assertEqual(len(self.peticiones), antes)         # enfriándose: ni se le pregunta
            vision._enfriando.clear()
            v = vision.mirar([self.img], self.conf, lambda *_: None, caidos)
        self.assertEqual((v["descripcion"], v["accion"]), ("Un coche choca contra un muro", 8))
        self.assertEqual(v["bruto"]["accion"], 8)

    def test_tiempos_clip(self):
        from shorts import vision
        t = vision.tiempos_clip(100, 150)
        self.assertEqual(len(t), 9)
        self.assertEqual(t[0], 102.0)
        self.assertEqual(sum(1 for x in t if x >= 138), 3)        # tres en los últimos 12 s
        self.assertEqual(max(t), 149.5)
        con_fallo = vision.tiempos_clip(100, 150, fijos=[140.5, 132])
        self.assertIn(140.5, con_fallo)
        self.assertEqual(len(con_fallo), 9)

    def test_distintos(self):
        import numpy as np
        from shorts import vision
        quieta = np.full((90, 160, 3), 40, dtype=np.uint8)
        otra = np.full((90, 160, 3), 200, dtype=np.uint8)
        fotos = [quieta] * 6 + [otra] * 6 + [quieta] * 3
        r = vision.distintos(fotos)
        self.assertEqual(len(r), 4)                               # primera, el cambio, la vuelta y la última
        self.assertEqual(len(vision.distintos([quieta, quieta])), 2)


class TestCanalPrincipalConJuez(unittest.TestCase):
    def test_mirar_y_juzgar(self):
        from shorts import largos, juez, vision
        frases = [(float(t), float(t + 5), f"frase {t}") for t in range(0, 600, 5)]
        cands = [{"inicio": float(60 * k), "fin": float(60 * k + 45), "titulo": f"Idea número {k}", "nota": 8,
                  "gancho": "", "por_que": "", "tipo": "largo"} for k in range(1, 8)]

        def juzgar(conf, canal, revisar, ctx, registro=print, que="", gustos=""):
            self.assertEqual(canal, "principal")
            for k, c in enumerate(revisar, 1):
                c["juez"] = _veredicto(nota=10 - k)
                c["juez_nota"] = 10 - k if c.get("vista") else 7
            return True
        visto = {"descripcion": "Se ve el panel del router", "accion": 0,
                 "bruto": {"se_ve_lo_que_explica": True, "cambia_pantalla": True}}
        with mock.patch.object(juez, "juzgar", juzgar), \
                mock.patch.object(vision, "fotogramas_distintos", lambda *a, **k: [object()]), \
                mock.patch.object(vision, "mirar", lambda *a, **k: visto):
            elegidos, flojas = largos.mirar_y_juzgar({"juez": {"umbral": 7}, "principal": {"ideas_max": 5}},
                                                     {"segundos": 600, "titulo": "Router"}, frases, cands,
                                                     "lista.m3u8", {}, lambda *_: None)
        self.assertFalse(flojas)
        self.assertEqual([c["juez_nota"] for c in elegidos], [9, 8, 7])     # solo los que llegan al listón
        self.assertTrue(all(c["se_ve_lo_que_explica"] for c in elegidos))
        self.assertTrue(elegidos[0]["dicho"].startswith("frase 60"))

    def test_sin_juez_como_antes(self):
        from shorts import largos, juez
        frases = [(float(t), float(t + 5), "x") for t in range(0, 600, 5)]
        cands = [{"inicio": 60.0, "fin": 100.0, "titulo": "A", "nota": 9}, {"inicio": 200.0, "fin": 240.0, "titulo": "B", "nota": 5}]
        with mock.patch.object(juez, "juzgar", lambda *a, **k: False):
            elegidos, flojas = largos.mirar_y_juzgar({}, {"segundos": 600, "titulo": "x"}, frases, cands, None, {},
                                                     lambda *_: None)
        self.assertEqual([c["titulo"] for c in elegidos], ["A", "B"])
        self.assertFalse(flojas)


class TestMotivosCortos(unittest.TestCase):
    def test_no_con_codigo(self):
        from shorts import ordenes as o
        self.assertEqual(o.interpretar("/no 102 r"), ("no", ([102], "relleno")))
        self.assertEqual(o.interpretar("/no 3 co"), ("no", ([3], "es solo conducción")))
        self.assertEqual(o.interpretar("/no 3 no me gusta el título"), ("no", ([3], "no me gusta el título")))


class TestDirectosConJuez(unittest.TestCase):
    def test_puntos_sin_tanto_ruido(self):
        a = analisis_falso(600)
        linea = seleccion.Linea(a)
        m = momento(400, 440)
        base = seleccion.puntuar(dict(m), a, linea)
        self.assertEqual(round(seleccion.puntuar(dict(m, fallo=430), a, linea) - base, 1), 8.0)

    def test_revisar_y_elegir_con_juez(self):
        from shorts import juez
        a = analisis_falso(1200)
        cands = [dict(momento(60 + 250 * k, 100 + 250 * k), puntos=100 - k) for k in range(7)]   # sin pisarse (150 s)
        cands[1]["fallo"], cands[2]["fallo"], cands[3]["fallo"] = 340, 590, 840

        def juzgar(conf, canal, revisar, ctx, registro=print, que="", gustos=""):
            self.assertEqual((canal, gustos), ("directo", "me gusta lo concreto"))
            for k, c in enumerate(revisar):
                c["juez_nota"] = [5, 9, 9, 9, 8, 7, 2][k]
                if k == 4:
                    c["titulo_juez"] = "Me estampo con la moto contra el muelle 💀"
            return True
        titulados = []
        with mock.patch.object(juez, "juzgar", juzgar), \
                mock.patch.object(seleccion, "mirar_clip", lambda c, *a, **k: c.update(vista="se ve algo", cartel=[], final_visto=True)), \
                mock.patch.object(seleccion, "poner_titulo", lambda c, *a, **k: titulados.append(c["inicio"])):
            elegidos, resto = seleccion.revisar_y_elegir(cands, a, dict(CONF, shorts_por_directo=5), {},
                                                         lambda t: None, lambda *_: None, gustos="me gusta lo concreto")
        # dos de los tres con fallo (el tercero se queda fuera aunque tenga un 9), el de 8 y el de 7; y, para
        # llegar a las 5 que quiere Juan, el de 5 marcado como flojo (el de 2 no hace falta)
        self.assertEqual([c["inicio"] for c in elegidos], [60, 310, 560, 1060, 1310])
        self.assertEqual([bool(c.get("floja")) for c in elegidos], [True, False, False, False, False])
        self.assertEqual(elegidos[3]["titulo"], "Me estampo con la moto contra el muelle 💀")
        self.assertEqual(len(resto), 2)
        self.assertEqual(sorted(titulados), [60, 310, 560, 1060, 1310])     # el título, solo para los elegidos

    def test_sin_accion_ni_llega_al_juez(self):
        from shorts import juez
        a = analisis_falso(1200)
        cands = [dict(momento(60 + 250 * k, 100 + 250 * k), puntos=100 - k) for k in range(3)]
        juzgados = []

        def mirar(c, *a, **k):
            c.update(vista="se ve algo", cartel=[], accion=1 if c["inicio"] == 310 else 7, final_visto=True)

        def juzgar(conf, canal, revisar, ctx, registro=print, que="", gustos=""):
            juzgados.extend(c["inicio"] for c in revisar)
            for c in revisar:
                c["juez_nota"] = 8
            return True
        with mock.patch.object(juez, "juzgar", juzgar), mock.patch.object(seleccion, "mirar_clip", mirar), \
                mock.patch.object(seleccion, "poner_titulo", lambda c, *a, **k: None):
            elegidos, resto = seleccion.revisar_y_elegir(cands, a, dict(CONF, shorts_por_directo=5), {},
                                                         lambda t: None, lambda *_: None)
        self.assertEqual(juzgados, [60, 560])
        self.assertNotIn(310, [c["inicio"] for c in resto])                 # ni a la reserva (Gemini, parte 2)

    def test_racha_mira_solo_dentro_de_los_intentos(self):
        trozos = [[1800, 1830], [1980, 2010], [2160, 2190]]
        t = seleccion.tiempos_racha(trozos, [1828, 2008, 2188])
        self.assertEqual(len(t), 9)
        self.assertTrue(all(any(a <= x <= b for a, b in trozos) for x in t))


class TestYouTubeLimitaCasa(unittest.TestCase):
    """19-dic: tras bajar un directo entero, YouTube limitó la conexión de casa («no eres un bot» y 429)."""

    def test_limitado_si_youtube_pide_no_ser_un_bot(self):
        from shorts import largos, fuente
        viejo_yt = fuente._ytdlp

        clientes = []

        def ytdlp(args, timeout):
            clientes.append("mweb" if "youtube:player_client=mweb" in args else "normal")
            raise fuente.FalloFuente("ERROR: [youtube] VeoHzFHckiA: Sign in to confirm you’re not a bot.")
        fuente._ytdlp = ytdlp
        try:
            with mock.patch("time.sleep", lambda s: None):
                with self.assertRaises(largos.Limitado):
                    largos.subtitulos_del_video("VeoHzFHckiA", tempfile.mkdtemp(), lambda *_: None, intentos=2)
        finally:
            fuente._ytdlp = viejo_yt
        self.assertEqual(clientes, ["normal"])                  # limitado: no se insiste (pasa a Whisper)

    def test_espejo_prueba_mweb_si_no_deja(self):
        from shorts import fuente
        carpeta = tempfile.mkdtemp()
        llamadas = []
        viejos = (fuente._ytdlp, fuente._segmentar)

        def ytdlp(args, timeout):
            llamadas.append(args)
            if "--extractor-args" not in args:
                raise fuente.FalloFuente("ERROR: [youtube] X: Sign in to confirm you’re not a bot.")
            open(os.path.join(carpeta, "v.mp4"), "wb").close()
        fuente._ytdlp, fuente._segmentar = ytdlp, lambda archivo, carpeta, origen: "lista.m3u8"
        try:
            with mock.patch("time.sleep", lambda s: None):
                self.assertEqual(fuente.espejo("VeoHzFHckiA", 0.0, carpeta, alto=480, registro=lambda *_: None,
                                               respaldo=("mweb",)), "lista.m3u8")
                with self.assertRaises(fuente.FalloFuente):      # sin respaldo (el Short que se sube): falla
                    fuente.espejo("VeoHzFHckiA", 0.0, tempfile.mkdtemp(), 10, 50, registro=lambda *_: None)
        finally:
            fuente._ytdlp, fuente._segmentar = viejos
        self.assertEqual(len(llamadas[:2]), 2)
        self.assertIn("youtube:player_client=mweb", llamadas[1])


class TestWhisperDeRespaldo(unittest.TestCase):
    def test_partir_frases_largas(self):
        from shorts import largos
        texto = " ".join(f"palabra{k}" for k in range(30))
        trozos = largos._partir(10.0, 25.0, texto)
        self.assertGreaterEqual(len(trozos), 3)
        self.assertEqual(" ".join(t for _, _, t in trozos), texto)
        self.assertEqual(trozos[0][0], 10.0)
        self.assertAlmostEqual(trozos[-1][1], 25.0, places=1)
        self.assertTrue(all(b - a <= 6.5 for a, b, _ in trozos))
        self.assertEqual(largos._partir(1.0, 3.0, "frase corta"), [(1.0, 3.0, "frase corta")])

    def test_transcribir_con_groq(self):
        import subprocess as sp
        from shorts import largos
        d = tempfile.mkdtemp()
        video = os.path.join(d, "v.mp4")
        sp.run(["ffmpeg", "-nostdin", "-loglevel", "error", "-y", "-f", "lavfi", "-i", "sine=frequency=440:duration=3",
                "-c:a", "aac", video], check=True)
        pedidos = []

        def falso(url, cab, datos, metodo):
            pedidos.append((url, cab, datos))
            segs = [{"start": 0.0, "end": 2.0, "text": " Hola, hoy vamos a reutilizar un router.", "no_speech_prob": 0.01},
                    {"start": 2.0, "end": 3.0, "text": " Subtítulos realizados por la comunidad de Amara.org",
                     "no_speech_prob": 0.2},
                    {"start": 2.5, "end": 3.0, "text": " ruido", "no_speech_prob": 0.95}]
            return red.Resp(status=200, cuerpo=json.dumps({"text": "x", "segments": segs}).encode())
        viejo = red.FALSO
        red.FALSO = falso
        try:
            with mock.patch.dict(os.environ, {"GROQ_API_KEY": "gsk_prueba"}):
                frases = largos.transcribir(video, d, lambda *_: None)
            with mock.patch.dict(os.environ, {"GROQ_API_KEY": ""}):
                self.assertEqual(largos.transcribir(video, d, lambda *_: None), [])
        finally:
            red.FALSO = viejo
        self.assertEqual(frases, [(0.0, 2.0, "Hola, hoy vamos a reutilizar un router.")])   # (3 s: sin mirar la voz)
        url, cab, datos = pedidos[0]
        self.assertIn("audio/transcriptions", url)
        self.assertTrue(cab["Content-Type"].startswith("multipart/form-data; boundary="))
        self.assertIn(b'name="model"\r\n\r\nwhisper-large-v3-turbo', datos)
        self.assertIn(b'name="language"\r\n\r\nes', datos)

    def test_procesar_tira_de_whisper_si_youtube_limita(self):
        from shorts import largos, fuente, ordenes as o, estado as est
        d = tempfile.mkdtemp()
        ruta = os.path.join(d, "estado.json")
        e = est.cargar(ruta)
        largos.entrada(e, {"id": "VeoHzFHckiA", "titulo": "Router", "segundos": 540})
        est.guardar(e, ruta)
        mensajes, llamadas = [], []

        def limitado(*a, **k):
            raise largos.Limitado("limita")
        frases = [(t, t + 4.0, f"frase {t}") for t in range(0, 120, 5)]
        viejos = (largos.subtitulos_del_video, largos.bajar_para_mirar, largos.transcribir, largos.proponer,
                  o.mandar, fuente.proxy)
        largos.subtitulos_del_video = limitado
        largos.bajar_para_mirar = lambda yt_id, carpeta, registro=print: llamadas.append("bajar") or "lista.m3u8"
        largos.transcribir = lambda lista, carpeta, registro=print, **k: llamadas.append(f"whisper {lista}") or frases
        largos.proponer = lambda conf, v, fr, ctx, registro=print, gustos="": llamadas.append(len(fr)) or []
        o.mandar = mensajes.append
        fuente.proxy = lambda: "http://proxy"
        try:
            largos.procesar({}, ruta, "VeoHzFHckiA", tempfile.mkdtemp(), registro=lambda *_: None, base=250)
        finally:
            (largos.subtitulos_del_video, largos.bajar_para_mirar, largos.transcribir, largos.proponer,
             o.mandar, fuente.proxy) = viejos
        self.assertEqual(llamadas, ["bajar", "whisper lista.m3u8", len(frases)])
        self.assertIn("no he visto momentos", mensajes[0])
        self.assertTrue(est.cargar_analisis(ruta, "yt:VeoHzFHckiA").get("subtitulos"))


class TestPropuestaCanalPrincipal(unittest.TestCase):
    def test_comprobar_trozo(self):
        from shorts import largos, ia
        comprobar = largos._comprobar_trozo(0, 480, hablado=True)
        with self.assertRaises(ia.FalloIA):
            comprobar({"momentos": []})                                   # se habla y no propone nada
        largos._comprobar_trozo(0, 480, hablado=False)({"momentos": []})   # trozo casi sin hablar: vale
        comprobar({"momentos": [{"inicio": "0:00:00", "fin": "0:00:50", "titulo": "Empieza al principio"}]})
        with self.assertRaises(ia.FalloIA):                               # tiempos fuera del trozo
            largos._comprobar_trozo(960, 1440)({"momentos": [{"inicio": "0:01:00", "fin": "0:01:50", "titulo": "x"}]})


class TestSinVoz(unittest.TestCase):
    def test_musica_sin_voz(self):
        import subprocess as sp
        from shorts import largos
        d = tempfile.mkdtemp()
        video = os.path.join(d, "v.mp4")
        sp.run(["ffmpeg", "-nostdin", "-loglevel", "error", "-y", "-f", "lavfi", "-i", "sine=frequency=440:duration=120",
                "-c:a", "aac", video], check=True)
        segs = [{"start": 0.0, "end": 30.0, "text": " La Iglesia de Jesucristo de los Santos de los Últimos Días"},
                {"start": 30.0, "end": 60.0, "text": " Ah."}, {"start": 60.0, "end": 90.0, "text": " Gracias."}]
        viejo = red.FALSO
        red.FALSO = lambda url, cab, datos, metodo: red.Resp(status=200, cuerpo=json.dumps({"segments": segs}).encode())
        try:
            with mock.patch.dict(os.environ, {"GROQ_API_KEY": "gsk_prueba"}):
                with self.assertRaises(largos.SinVoz):
                    largos.transcribir(video, d, lambda *_: None)
        finally:
            red.FALSO = viejo


class TestJuezRegistro(unittest.TestCase):
    def test_por_que_tope(self):
        from shorts import juez
        v = {"nota": 5, "decision": "flojo", "relleno": False, "se_entiende_solo": False, "tiene_final": True,
             "gancho_inicio": True, "repetido_de": None}
        self.assertEqual(juez.nota_final(v, "principal", True), 0)
        self.assertEqual(juez.por_que_tope(v, "principal", True), "no se entiende solo")
        v.update(se_entiende_solo=True, gancho_inicio=False)
        self.assertEqual(juez.nota_final(v, "principal", False), 3)
        self.assertEqual(juez.por_que_tope(v, "principal", False), "sin gancho, sin imagen")
        self.assertNotIn("corto", juez.SISTEMA)


class TestVisionReintentaDeVerdad(unittest.TestCase):
    """Gemini, 19-dic: con todos los modelos enfriándose, se dormía 90 s y salía sin volver a probar."""

    def test_espera_y_prueba_en_la_misma_vuelta(self):
        import numpy as np
        from shorts import vision
        intentos = [("a", "https://a.example/v1/chat", "k", "m1", None)]
        llamadas, dormido = [], []

        def probar(libres, *a, **k):
            llamadas.append([x[0] for x in libres])
            return None if len(llamadas) == 1 else {"descripcion": "ok", "accion": 5}
        vision._enfriando.clear()
        conf = {"vision": {"vueltas": 3, "enfriar_s": 90}}
        with mock.patch.object(vision, "_intentos", lambda conf: (list(intentos), set())), \
             mock.patch.object(vision, "_probar_modelos", side_effect=lambda libres, *a: (
                 vision._enfriar("a/m1", 90) or probar(libres)) if not llamadas else probar(libres)), \
             mock.patch("time.sleep", lambda s: dormido.append(s)):
            v = vision.mirar([np.zeros((90, 160, 3), np.uint8)], conf, lambda *_: None, set())
        vision._enfriando.clear()
        self.assertEqual(v["descripcion"], "ok")
        self.assertEqual(llamadas, [["a"], ["a"]])                # el segundo intento es de verdad
        self.assertEqual(len(dormido), 1)
        self.assertLessEqual(dormido[0], 90)

    def test_distintos_no_se_queda_en_dos(self):
        import numpy as np
        from shorts import vision
        base = np.full((90, 160, 3), 20, dtype=np.uint8)
        casi = [base.copy() for _ in range(24)]
        for k, f in enumerate(casi):                              # terminal oscura: solo cambia un poco de texto
            f[10:12, 10:10 + k * 4] = 200
        self.assertGreaterEqual(len(vision.distintos(casi)), 4)


class TestIaRobusta(unittest.TestCase):
    def test_extraer_json_con_llaves_sueltas(self):
        from shorts import ia
        self.assertEqual(ia.extraer_json('Vale {ojo} aquí va: {"a": 1, "b": [2]} y fin }'), {"a": 1, "b": [2]})
        self.assertEqual(ia.extraer_json('```json\n{"momentos": []}\n```'), {"momentos": []})
        self.assertEqual(ia.extraer_json('{"x": {"y": 2}}'), {"x": {"y": 2}})
        self.assertIsNone(ia.extraer_json("sin json"))

    def test_429_del_proveedor_pedido_espera_una_vez(self):
        from shorts import ia
        p = {"nombre": "groq-directo", "modelo": "m", "separacion": 65}
        llamadas, dormido = [], []

        def llamar(prov, s, c):
            llamadas.append(prov["nombre"])
            if len(llamadas) == 1:
                raise ia.FalloIA("cupo agotado (429)")
            return {"ok": 1}
        with mock.patch.object(ia, "proveedores", lambda conf: [dict(p)]), \
             mock.patch.object(ia, "_llamar", llamar), mock.patch("time.sleep", dormido.append):
            self.assertEqual(ia.pedir({}, "s", "c", {}, orden=["groq-directo"]), {"ok": 1})
            llamadas.clear()
            with self.assertRaises(ia.FalloIA):                   # sin «orden», no se espera: al siguiente
                ia.pedir({}, "s", "c", {})
        self.assertEqual(dormido[0], 65.0)


class TestSubirVariosSinArrastrar(unittest.TestCase):
    def test_la_hora_movida_de_una_no_arrastra_a_la_otra(self):
        from shorts import ordenes as o
        e = {"ideas_vod": "2955", "ideas_vod_principal": "yt:X",
             "vods": {"2955": {"actualizado": "2026-12-18T10:00:00Z",
                               "ideas": [{"n": 3, "titulo": "Tigre", "estado": "propuesta"}]},
                      "yt:X": {"actualizado": "2026-12-18T22:00:00Z",
                               "ideas": [{"n": 171, "titulo": "ZSTD", "estado": "propuesta"}]}}}
        video = {"id": "v1", "titulo": "Vídeo de Directo con Juan", "privacidad": "private",
                 "publicar_en": "2026-12-19T18:30:00Z", "segundos": 900, "canal": "directo"}
        ahora = datetime(2026, 12, 18, 12, 0, tzinfo=timezone.utc)
        o.atender(e, ["/subir 3 171 sábado 19:00"], ahora=ahora, programados=[video])
        tres, ciento71 = e["vods"]["2955"]["ideas"][0], e["vods"]["yt:X"]["ideas"][0]
        self.assertEqual(tres["publicar_en"], "2026-12-19T16:30:00Z")     # 2 h antes del vídeo de su canal
        self.assertEqual(ciento71["publicar_en"], "2026-12-19T18:00:00Z")  # la otra, a las 19:00 como se pidió


class TestGeminiCanalPrincipal(unittest.TestCase):
    """Arreglos del canal principal tras la auditoría de Gemini (19-dic)."""

    def test_montar_sin_cache_saca_los_subtitulos_del_tramo(self):
        from shorts import largos, fuente, montaje
        d = tempfile.mkdtemp()
        lista = os.path.join(d, "lista.m3u8")
        with open(lista, "w") as f:
            f.write("#EXTM3U\n#X-ORIGEN:57.000\n#EXT-X-VERSION:3\n")
        vistos = []

        def montar_trozos(lst, trozos, titulo, subs, archivo, registro, marca="", **_):
            vistos.append(subs(58, 62))
        with mock.patch.object(fuente, "proxy", lambda: "http://proxy"), \
             mock.patch.object(fuente, "espejo", lambda *a, **k: lista), \
             mock.patch.object(largos, "transcribir", lambda l, c, r=print, **k: [(1.5, 4.0, "hola, hoy vamos a ver esto")]), \
             mock.patch.object(montaje, "montar_trozos", montar_trozos):
            largos._montar_idea("VeoHzFHckiA", {"trozos": [[60, 100]], "titulo": "T"}, {}, os.path.join(d, "s.mp4"),
                                lambda *_: None)
        self.assertEqual(len(vistos), 1)
        # 57 + 1,5 = 58,5 en tiempos del vídeo; subtitulos_para los da desde el principio del trozo (58)
        self.assertEqual([round(s["t0"], 1) for s in vistos[0]], [0.5])
        self.assertTrue(vistos[0][0]["texto"].startswith("Hola"))

    def test_sin_subtitulos_ni_whisper_falla_con_motivo(self):
        from shorts import largos, fuente, montaje
        d = tempfile.mkdtemp()
        lista = os.path.join(d, "lista.m3u8")
        open(lista, "w").write("#EXTM3U\n")
        with mock.patch.object(fuente, "proxy", lambda: "http://proxy"), \
             mock.patch.object(fuente, "espejo", lambda *a, **k: lista), \
             mock.patch.object(largos, "transcribir", lambda l, c, r=print, **k: []):
            with self.assertRaises(montaje.FalloMontaje):
                largos._montar_idea("X", {"trozos": [[60, 100]], "titulo": "T"}, {}, os.path.join(d, "s.mp4"),
                                    lambda *_: None)

    def test_cache_de_la_ronda_tambien_para_el_canal_principal(self):
        from shorts import principal
        idea = lambda n, estado="en_cola": {"n": n, "titulo": "t", "estado": estado, "publicar_en": "2026-12-25T18:00:00Z"}
        e = {"vods": {"yt:A": {"ideas": [idea(171)]}}}
        self.assertEqual(principal._vod_para_analisis(e), "yt:A")
        e["vods"]["2955"] = {"ideas": [idea(3)]}
        self.assertEqual(principal._vod_para_analisis(e), "2955")               # un directo, primero

    def test_relanzar_no_repite_numeros(self):
        from shorts import largos, ordenes as o, estado as est
        d = tempfile.mkdtemp()
        ruta = os.path.join(d, "estado.json")
        e = est.cargar(ruta)
        v = largos.entrada(e, {"id": "VKhhkHn636M", "titulo": "Kstuff", "segundos": 460})
        v["base"] = 270
        v["ideas"] = [{"n": 271, "inicio": 90, "fin": 122, "titulo": "a", "estado": "propuesta"},
                      {"n": 272, "inicio": 304, "fin": 335, "titulo": "b", "estado": "propuesta"}]
        est.guardar(e, ruta)
        frases = [(t, t + 4.0, f"frase {t}") for t in range(0, 460, 5)]
        nuevos = [{"inicio": 150.0 + 40 * k, "fin": 185.0 + 40 * k, "titulo": f"Nueva {k}", "nota": 8} for k in range(2)]
        mensajes = []
        with mock.patch.object(largos, "subtitulos_del_video", lambda *a, **k: frases), \
             mock.patch.object(largos, "proponer", lambda *a, **k: list(nuevos)), \
             mock.patch.object(largos, "bajar_para_mirar", lambda *a, **k: None), \
             mock.patch.object(largos, "mirar_y_juzgar", lambda conf, v, fr, cands, lista, ctx, reg, g, **k: (cands, False)), \
             mock.patch.object(o, "mandar", mensajes.append), \
             mock.patch("shorts.fuente.proxy", lambda: "http://proxy"):
            largos.procesar({}, ruta, "VKhhkHn636M", tempfile.mkdtemp(), registro=lambda *_: None, base=270)
        ns = [i["n"] for i in est.cargar(ruta)["vods"]["yt:VKhhkHn636M"]["ideas"]]
        self.assertEqual(ns, [271, 272, 273, 274])

    def test_recortar_muletillas_devuelve_los_2_puntos(self):
        from shorts import largos, juez
        frases = [(100.0, 104.0, "bueno pues ahora lo que vamos a hacer"),
                  (104.0, 108.0, "para que el router repita la señal hay que"),
                  (108.0, 150.0, "entrar en la configuración y cambiar el modo")]
        cand = {"inicio": 100.0, "fin": 150.0, "titulo": "Router repetidor", "nota": 8}

        def juzgar(conf, canal, cands, ctx, registro, que="", gustos=""):
            v = {"nota": 8, "decision": "subir", "relleno": False, "se_entiende_solo": True, "tiene_final": True,
                 "gancho_inicio": False, "repetido_de": None, "empieza_en": "para que el router repita",
                 "titulo": "", "que_pasa": "x", "motivo": "y"}
            for c in cands:
                c["juez"], c["juez_nota"] = v, juez.nota_final(v, "principal", bool(c.get("vista")))
            return True
        with mock.patch.object(juez, "juzgar", juzgar):
            elegidos, flojas = largos.mirar_y_juzgar({"juez": {"umbral": 7}}, {"segundos": 600}, frases, [cand], None,
                                                     {}, lambda *_: None)
        self.assertFalse(flojas)
        self.assertEqual(len(elegidos), 1)
        self.assertGreater(elegidos[0]["inicio"], 103.0)                      # sin «bueno pues ahora…»
        self.assertEqual(elegidos[0]["juez_nota"], 7)                         # 8 sin los −2 (tope 7 sin imagen)


class TestGeminiJuez(unittest.TestCase):
    """Arreglos del juez tras la auditoría de Gemini (19-dic)."""

    def _v(self, **kw):
        v = {"nota": 8, "decision": "subir", "relleno": False, "se_entiende_solo": True, "tiene_final": True,
             "gancho_inicio": True, "repetido_de": None, "titulo": "", "empieza_en": "", "que_pasa": "x", "motivo": "y"}
        v.update(kw)
        return v

    def test_corto_sin_cola_no_repite_el_texto(self):
        from shorts import juez
        largo = " ".join(f"palabra{k}" for k in range(120))
        r = juez._corto(largo, 320, 320, 0)
        self.assertLessEqual(len(r), 325)
        self.assertEqual(r.count("palabra5 "), 1)

    def test_no_subir_es_descartar(self):
        from shorts import juez
        out = {"candidatos": [{"id": 1, "decision": "no subir", "nota": 3}, {"id": 2, "decision": "Subir", "nota": 8},
                              {"id": 3, "decision": "flojo", "nota": 6}]}
        r = juez.leer(out, {1, 2, 3})
        self.assertEqual([r[k]["decision"] for k in (1, 2, 3)], ["descartar", "subir", "flojo"])

    def test_repetido_de_uno_que_se_cae_no_tumba_a_los_dos(self):
        from shorts import juez
        cands = [{"vista": "x"}, {"vista": "x"}, {"vista": "x"}, {"vista": "x"}]
        ver = {1: self._v(relleno=True), 2: self._v(repetido_de=1),           # el «bueno» es relleno
               3: self._v(nota=7, repetido_de=4), 4: self._v(nota=9, repetido_de=3)}   # se señalan el uno al otro
        juez.resolver_repetidos(ver, cands, "principal")
        notas = {k: juez.nota_final(v, "principal", True) for k, v in ver.items()}
        self.assertEqual(notas, {1: 0, 2: 8, 3: 0, 4: 9})

    def test_ficha_dice_si_es_racha_y_si_cambia_la_pantalla(self):
        from shorts import juez
        f = juez.ficha(1, {"inicio": 100, "fin": 400, "trozos": [[100, 130], [250, 280], [370, 400]],
                           "vista": "Una moto", "cambia_pantalla": False, "titulo": "t"})
        self.assertIn("90 s", f)                                               # lo que dura montado, no 300 s
        self.assertIn("racha de 3 intentos", f)
        self.assertIn("casi siempre la misma", f)

    def test_gancho_que_cruza_dos_lineas(self):
        from shorts import juez
        frases = [(100.0, 103.0, "bueno pues ahora para"), (103.0, 106.0, "que el router repita la señal"),
                  (106.0, 160.0, "hay que entrar en la configuración")]
        nuevo = juez.gancho(frases, 100.0, 160.0, "para que el router repita", 30)
        self.assertIsNotNone(nuevo)
        self.assertGreater(nuevo, 101.5)
        self.assertLess(nuevo, 103.5)


class TestGeminiOrdenes(unittest.TestCase):
    """Arreglos de órdenes y horarios tras la auditoría de Gemini (19-dic)."""

    def _leer(self, textos, subidas, e=None, falla=None):
        d = tempfile.mkdtemp()
        ruta = os.path.join(d, "estado.json")
        est.guardar(e or est.cargar(ruta), ruta)
        llamadas, mandados = [], []

        def mensajes(offset):
            if falla:
                raise RuntimeError(falla)
            return list(textos), offset + len(textos)
        with mock.patch.object(principal.ordenes, "mensajes_nuevos", mensajes), \
                mock.patch.object(principal, "_subidas_youtube", lambda n=20, e=None: llamadas.append(n) or subidas), \
                mock.patch.object(principal, "_videos_largos", lambda e, conf=None: None), \
                mock.patch.object(principal.ordenes, "mandar", mandados.append), \
                mock.patch.object(principal, "salida_github", lambda *a: None), \
                mock.patch.dict(os.environ, {"TELEGRAM_ORDENES_TOKEN": "t", "TELEGRAM_CHAT_ID": "-100"}):
            principal.leer_ordenes({}, ruta)
        return est.cargar(ruta), llamadas, mandados

    def test_calendario_lee_youtube_y_ve_el_short_ya_publicado_hoy(self):
        from shorts import ordenes as o
        ahora = est.ahora()
        empieza_hoy = ahora.astimezone(o.MADRID).replace(hour=0, minute=0, second=0, microsecond=0)
        publicado = max(empieza_hoy.astimezone(timezone.utc), ahora - timedelta(minutes=30))   # hoy en España
        hoy = {"id": "s1", "titulo": "Short de hoy", "privacidad": "public", "publicar_en": None, "segundos": 40,
               "publicado": est.iso(publicado), "canal": "principal", "bloqueo": ""}
        e = {"vods": {}, "latido": {"youtube": est.iso(ahora)}}             # recién revisado: antes no se leía
        _, llamadas, mandados = self._leer(["/calendario 3"], [hoy], e=e)
        self.assertEqual(len(llamadas), 1)
        texto = next(m for m in mandados if "Shorts por día" in m)
        self.assertIn("Short de hoy", texto)

    def test_una_hora_sin_poder_leer_telegram_avisa_una_vez(self):
        e = {"vods": {}, "latido": {"fallos_ordenes": 5}}
        e2, _, mandados = self._leer([], [], e=e, falla="getUpdates falló (502)")
        self.assertEqual(e2["latido"]["fallos_ordenes"], 6)
        self.assertTrue(any("una hora sin poder leer" in m for m in mandados))
        e3, _, mandados = self._leer([], [], e=e2, falla="getUpdates falló (502)")
        self.assertFalse(mandados)                                             # una vez, no cada ronda

    def test_token_caducado_avisa_una_vez_al_dia(self):
        e = {"vods": {}}
        mandados = []
        with mock.patch.object(youtube, "token_acceso", side_effect=youtube.FalloYouTube("invalid_grant")), \
                mock.patch.object(principal.ordenes, "mandar", mandados.append), \
                mock.patch.dict(os.environ, {"YT_REFRESH_TOKEN": "x"}):
            self.assertIsNone(principal._subidas_youtube(n=5, e=e))
            self.assertIsNone(principal._subidas_youtube(n=5, e=e))
        self.assertEqual(len(mandados), 1)
        self.assertIn("aviso_invalid_grant", e["latido"])

    def test_video_publicado_hace_un_rato_cuenta_para_las_2_horas(self):
        from shorts import ordenes as o
        ahora = est.ahora()
        video = {"id": "v", "titulo": "Vídeo", "privacidad": "public", "publicar_en": None, "segundos": 900,
                 "publicado": est.iso(ahora - timedelta(minutes=20)), "canal": "principal"}
        d = o.choque_detalle({"vods": {}}, [video], est.iso(ahora + timedelta(minutes=40)), canal="principal")
        self.assertTrue(d and d["video"])


class TestGeminiParte2(unittest.TestCase):
    """Arreglos de la segunda parte y de montaje.py (Gemini, 19-20 dic)."""

    def test_mezcla_no_duplica_listas_con_orden_y_las_fechas_avanzan(self):
        sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "herramientas"))
        import mezclar
        base = {"vods": {"1": {"momentos": [{"inicio": 1}], "actualizado": "2026-12-19T10:00:00Z"}},
                "gustos": {"si": ["a"]}}
        mio = {"vods": {"1": {"momentos": [{"inicio": 1}, {"inicio": 2}], "actualizado": "2026-12-19T12:00:00Z"}},
               "gustos": {"si": ["a", "b"]}}
        suyo = {"vods": {"1": {"momentos": [{"inicio": 3}], "actualizado": "2026-12-19T13:00:00Z"}},
                "gustos": {"si": ["a", "c"]}}
        out = mezclar.mezclar(base, mio, suyo)
        self.assertEqual(out["vods"]["1"]["momentos"], [{"inicio": 1}, {"inicio": 2}])      # la mía, sin juntar
        self.assertEqual(out["vods"]["1"]["actualizado"], "2026-12-19T13:00:00Z")
        self.assertEqual(sorted(out["gustos"]["si"]), ["a", "b", "c"])                     # conjunto: se juntan

    def test_mezcla_falla_si_no_puede_leer_lo_suyo(self):
        import subprocess
        d = tempfile.mkdtemp()
        for nombre, txt in (("b.json", "{}"), ("m.json", '{"a": 1}'), ("s.json", "{roto")):
            open(os.path.join(d, nombre), "w").write(txt)
        p = subprocess.run([sys.executable, os.path.join(os.path.dirname(__file__), "..", "herramientas", "mezclar.py"),
                            *(os.path.join(d, x) for x in ("b.json", "m.json", "s.json"))], capture_output=True, text=True)
        self.assertNotEqual(p.returncode, 0)

    def test_podar_no_borra_lo_pendiente_ni_el_canal_principal(self):
        viejo = est.iso(est.ahora() - timedelta(days=90))
        e = {"vods": {"100": {"actualizado": viejo, "ideas": []},
                      "200": {"actualizado": viejo, "ideas": [{"n": 1, "estado": "programada"}]},
                      "yt:A": {"actualizado": viejo, "ideas": [{"n": 171, "estado": "subida"}]}}}
        est.podar(e, os.path.join(tempfile.mkdtemp(), "estado.json"))
        self.assertEqual(sorted(e["vods"]), ["200", "yt:A"])

    def test_repetido_de_uno_flojo_no_tumba_al_bueno(self):
        from shorts import juez
        v = lambda **kw: dict({"nota": 8, "decision": "subir", "relleno": False, "se_entiende_solo": True,
                               "tiene_final": True, "gancho_inicio": True, "repetido_de": None}, **kw)
        ver = {1: v(nota=6, decision="flojo"), 2: v(repetido_de=1),
               3: v(repetido_de=4), 4: v(repetido_de=5), 5: v(repetido_de=3)}               # ciclo de tres
        juez.resolver_repetidos(ver, [{"vista": "x"}] * 5, "principal")
        notas = {k: juez.nota_final(x, "principal", True) for k, x in ver.items()}
        self.assertEqual(notas[2], 8)
        self.assertEqual(sum(1 for k in (3, 4, 5) if notas[k]), 2)                         # cae uno, no los tres

    def test_tramo_que_habla_poco_se_monta_igual(self):
        from shorts import largos
        llamadas = []
        with mock.patch.object(largos, "transcribir", lambda l, c, r=print, **k: llamadas.append(k) or [(0.0, 2.0, "x")]):
            largos.subtitulos_tramo(os.path.join(tempfile.mkdtemp(), "no.m3u8"), tempfile.mkdtemp(), lambda *_: None)
        self.assertLess(llamadas[0].pop("limite") - time.time(), 91)          # (nunca frena mucho una subida)
        self.assertEqual(llamadas, [{"comprobar_voz": False, "palabras": []}])

    def test_no_sube_con_la_clave_del_canal_de_directos(self):
        from shorts import largos
        with mock.patch.object(youtube, "canal_del_token", lambda t: ("UCK4h49E7Bol5DD-szyOgFgQ", "Directo con Juan")):
            with self.assertRaises(youtube.FalloYouTube):
                largos.comprobar_canal_principal("tok", {"youtube_canal": "UCK4h49E7Bol5DD-szyOgFgQ"})
        with mock.patch.object(youtube, "canal_del_token", lambda t: ("UCotro", "Cacharrear con Juan")):
            self.assertEqual(largos.comprobar_canal_principal("tok", {"youtube_canal": "UCK4h49E7Bol5DD-szyOgFgQ"}),
                             "Cacharrear con Juan")

    def test_tiktok_avisa_por_el_titulo_del_video(self):
        from shorts import tiktok
        evitar = sorted(tiktok.EVITAR)[0] if not isinstance(tiktok.EVITAR, dict) else sorted(tiktok.EVITAR)[0]
        aviso = tiktok.avisos({"titulo": "Este error bloquea la instalación", "gancho": ""},
                              {"titulo": f"Instalar {evitar} en PS5"})
        self.assertTrue(aviso.startswith("⚠️ El vídeo del que sale"))

    def test_ass_no_escribe_subtitulos_fuera_del_clip(self):
        from shorts import montaje
        txt = montaje.ass("T", [{"t0": 39.8, "t1": 45.0, "texto": "fuera"}, {"t0": 1.0, "t1": 2.0, "texto": "dentro"}], 40.0,
                          marca="")
        self.assertIn("dentro", txt)
        self.assertNotIn("fuera", txt)

    def test_recorte_dentro_del_filtro(self):
        from shorts import montaje
        cmd = montaje.comando("lista.m3u8", 5.5, 40.0, "s.ass", "o.mp4")
        self.assertNotIn("-ss", cmd)
        filtro = cmd[cmd.index("-filter_complex") + 1]
        self.assertIn("trim=start=5.500:end=45.500,setpts=PTS-STARTPTS", filtro)
        self.assertLess(filtro.index("trim="), filtro.index("ass=filename"))
        self.assertLess(filtro.index("atrim="), filtro.index("loudnorm"))


class TestAuditoriaAntigravity(ConRed):
    """Lo que encontró la auditoría de Antigravity el 20-dic (con los retoques de Gemini)."""

    def setUp(self):
        super().setUp()
        from shorts import ordenes
        self.o = ordenes
        self.ahora = datetime(2026, 12, 17, 13, 0, tzinfo=timezone.utc)      # jueves, 14:00 en Madrid
        self.dir = tempfile.mkdtemp()

    def tearDown(self):
        shutil.rmtree(self.dir, ignore_errors=True)
        super().tearDown()

    def _ideas(self, *extra):
        ideas = [dict({"n": k, "titulo": f"Idea {k}", "estado": "propuesta", "trozos": [[1, 30]], "inicio": 1,
                       "fin": 30}, **x) for k, x in enumerate(extra, 1)]
        return {"ideas_vod": "X", "vods": {"X": {"ideas": ideas}}}

    def test_forzar_vista_previa_no_publica_al_momento(self):
        e = self._ideas({"estado": "frenada", "frenada_por": "filtro"})   # frenada en la vista previa: sin hora
        r = self.o.atender(e, ["/forzar 1"], self.ahora)
        i = e["vods"]["X"]["ideas"][0]
        self.assertEqual(i["estado"], "propuesta")
        self.assertTrue(i["revisado_a_mano"])
        self.assertNotIn("publicar_en", i)
        self.assertEqual(self.o.en_cola(e)[1], [])
        self.assertIn("/subir 1", r[0])
        # Luego se pide con hora y el filtro ya no la frena
        self.o.atender(e, ["/subir 1 hoy 19:00"], self.ahora, [])
        self.assertEqual((i["estado"], i["publicar_en"]), ("en_cola", "2026-12-17T18:00:00Z"))

    def test_forzar_ya_pedida_vuelve_a_la_cola_limpia(self):
        e = self._ideas({"estado": "frenada", "publicar_en": "2026-12-17T18:00:00Z", "fallos": 1, "error": "x",
                         "reintentar_en": "2026-12-17T14:00:00Z", "frenada_por": "filtro"})
        self.o.atender(e, ["/forzar 1"], self.ahora)
        i = e["vods"]["X"]["ideas"][0]
        self.assertEqual(i["estado"], "en_cola")
        self.assertTrue(i["revisado_a_mano"])
        self.assertFalse({"fallos", "error", "reintentar_en"} & set(i))

    def test_forzar_no_salta_titulo_ni_fallos(self):
        e = self._ideas({"estado": "frenada", "titulo": "Vendo drogas en Vice City", "publicar_en": None},
                        {"estado": "frenada", "fallos": 3, "publicar_en": "2026-12-17T18:00:00Z"})
        r = self.o.atender(e, ["/forzar 1", "/forzar 2"], self.ahora)
        a, b = e["vods"]["X"]["ideas"]
        self.assertEqual((a["estado"], b["estado"]), ("frenada", "frenada"))
        self.assertFalse(a.get("revisado_a_mano") or b.get("revisado_a_mano"))
        self.assertIn("/titulo 1", r[0])
        self.assertIn("/subir 2", r[1])

    def _marcar(self, v):
        ruta = os.path.join(self.dir, "estado.json")
        with open(ruta, "w") as f:
            json.dump({"vods": {"V": v}}, f)
        vod = {"id": "V", "titulo": "GTA", "juego": "Grand Theft Auto VI", "creado": "2026-12-17T10:00:00Z",
               "segundos": 3600}
        with mock.patch.object(principal, "_buscar_vod", lambda *a, **k: (vod, {})):
            sigue = principal.marcar(CONF, ruta, "V")
        return sigue, est.cargar(ruta)["vods"]["V"]

    def test_marcar_no_repite_un_directo_terminado_o_en_espera(self):
        futuro = est.iso(est.ahora() + timedelta(minutes=40))
        sigue, v = self._marcar({"estado": "ideas", "intentos": 1})
        self.assertFalse(sigue)
        self.assertEqual(v["intentos"], 1)
        sigue, v = self._marcar({"estado": "pendiente_ia", "intentos": 1, "siguiente": futuro})
        self.assertFalse(sigue)
        sigue, v = self._marcar({"estado": "pendiente", "intentos": 0, "siguiente": futuro})   # forzado con «ideas»
        self.assertTrue(sigue)
        self.assertEqual(v["intentos"], 1)

    def test_largo_privado_lanzado_a_mano_no_deja_rastro(self):
        from shorts import largos
        ruta = os.path.join(self.dir, "estado.json")
        with open(ruta, "w") as f:
            json.dump({"vods": {}}, f)
        privado = {"id": "abcdefghijk", "titulo": "Vídeo privado", "segundos": 900, "privacidad": "private",
                   "canal": "UCx"}
        log = []
        with mock.patch.object(largos, "acceso", lambda: "tok"), \
                mock.patch.object(largos, "info_video", lambda t, i: privado):
            r = largos.procesar(CONF, ruta, "abcdefghijk", self.dir, registro=log.append)
        self.assertIsNone(r)
        self.assertEqual(est.cargar(ruta)["vods"], {})
        self.assertFalse(any("abcdefghijk" in x or "privado" in x for x in log))

    def test_vtt_con_entidades_y_sin_horas(self):
        from shorts import largos
        t = ("WEBVTT\n\n00:01.000 --> 00:03.500\n&gt;&gt; Ahora instalamos &amp; probamos\n\n"
             "00:00:04.000 --> 00:00:06.000\nno &#39;falla&#39;\n")
        self.assertEqual(largos._limpiar_vtt(t), [(1.0, 3.5, "Ahora instalamos & probamos"), (4.0, 6.0, "no 'falla'")])

    def test_juez_repetido_true_no_es_el_uno(self):
        from shorts import juez
        crudo = {"candidatos": [{"id": 2, "nota": 8, "decision": "subir", "repetido_de": True}]}
        leido = juez.leer(crudo, [1, 2, 3])
        self.assertIsNone(leido[2]["repetido_de"])

    def test_racha_sin_datos_no_es_partida_y_no_se_sale_del_video(self):
        a = analisis_falso(7000)
        linea = list("1" * 7000)
        for x in range(6270, 6282):                  # sin fotogramas justo antes del 3.er fallo
            linea[x] = "?"
        a["linea_hud"] = "".join(linea)
        a["duracion"] = 6397.5
        r = seleccion.racha([5878, 6210, 6282, 6396], a, CONF)
        self.assertNotIn(6282, r["fallos"])          # su trozo era casi todo «?»
        self.assertEqual(r["fallos"][-1], 6396)
        self.assertLessEqual(r["trozos"][-1][1], 6396.5)   # no pasa del final del directo

    def test_pasado_manana_de_madrugada(self):
        madrugada = datetime(2026, 12, 17, 2, 0, tzinfo=timezone.utc)          # 03:00 en Madrid, jueves
        self.assertEqual(self.o.leer_cuando("mañana 19:00", madrugada), "2026-12-17T18:00:00Z")
        self.assertEqual(self.o.leer_cuando("pasado mañana 19:00", madrugada), "2026-12-18T18:00:00Z")

    def test_admins_sin_id_no_cuentan(self):
        self.rutas["getChatAdministrators"] = resp(200, {"ok": True, "result": [{"user": {}}, {"user": {"id": 7}}]})
        with mock.patch.dict(os.environ, {"TELEGRAM_ORDENES_TOKEN": "t"}):
            self.assertEqual(self.o._administradores("-100"), {"7"})

    def test_ia_sin_google_en_ninguna_pasarela(self):
        p = {"nombre": "freellm", "url": "https://super-ia.example/v1", "key_env": "SUPER_IA_KEY", "modelo": "freellm"}
        cuerpo = {"model": "freellm", "choices": [{"message": {"content": '{"momentos": []}'}}]}
        self.rutas["super-ia.example"] = resp(200, cuerpo, {"x-routed-via": "gemini-2.5-flash"})
        with mock.patch.dict(os.environ, {"SUPER_IA_KEY": "k"}):
            with self.assertRaises(ia.FalloIA):
                ia._llamar(p, "s", "c")
            self.rutas["super-ia.example"] = resp(200, cuerpo, {"x-routed-via": "deepseek-chat"})
            self.assertEqual(ia._llamar(p, "s", "c"), {"momentos": []})

    def test_ytdlp_sin_proxy_no_sale(self):
        from shorts import fuente
        with mock.patch.dict(os.environ, {"YT_PROXY": ""}), mock.patch("shutil.which", lambda x: "/usr/bin/yt-dlp"), \
                mock.patch("subprocess.run") as run:
            with self.assertRaises(fuente.FalloFuente):
                fuente._ytdlp(["https://www.youtube.com/watch?v=abcdefghijk"], 10)
            run.assert_not_called()

    def test_forzar_con_hora_pasada_pide_otra(self):
        e = self._ideas({"estado": "frenada", "publicar_en": "2026-12-17T13:10:00Z", "filtro": "aviso"},  # a 10 min
                        {"estado": "propuesta"})
        r = self.o.atender(e, ["/forzar 1", "/forzar 2"], self.ahora)
        a, b = e["vods"]["X"]["ideas"]
        self.assertEqual(a["estado"], "propuesta")
        self.assertNotIn("publicar_en", a)
        self.assertTrue(a["revisado_a_mano"])
        self.assertIn("/subir 1", r[0])
        self.assertTrue(b["revisado_a_mano"])                  # sin frenar: se marca y se dice
        self.assertIn("revisada", r[1])

    def test_whisper_sin_duracion_no_inventa_sinvoz(self):
        import subprocess as sp
        from shorts import largos
        d = tempfile.mkdtemp()
        video = os.path.join(d, "v.mp4")
        sp.run(["ffmpeg", "-nostdin", "-loglevel", "error", "-y", "-f", "lavfi", "-i", "sine=frequency=440:duration=120",
                "-c:a", "aac", video], check=True)
        segs = [{"start": 0.0, "end": 30.0, "text": " Hola"}]
        self.rutas["audio/transcriptions"] = resp(200, {"segments": segs})
        with mock.patch.dict(os.environ, {"GROQ_API_KEY": "gsk_prueba"}), \
                mock.patch.object(largos, "_duracion", lambda x: 0.0):
            frases = largos.transcribir(video, d, lambda *_: None)      # ffprobe falla: no lanza SinVoz
        self.assertEqual(frases, [(0.0, 30.0, "Hola")])

    def test_cola_del_lote_salta_lo_ya_hecho_y_no_repite(self):
        e = {"vods": {"yt:A": {"ideas": [{"n": 101, "titulo": "x"}]}},
             "cola_lote": [{"id": "A", "titulo": "Ya hecho"}, {"id": "B", "titulo": "Nuevo", "segundos": 600}]}
        lanzados = []
        with mock.patch.object(principal, "lanzar_directo",
                               lambda vid, modo="directo", base=None, espera=0: lanzados.append(f"{vid}@{base}") or True), \
                mock.patch.object(self.o, "mandar", lambda *_: None):
            principal._siguiente_del_lote(e)
        self.assertEqual(lanzados, ["B@110"])
        self.assertEqual(e["vods"]["yt:B"]["estado"], "pedido")

    def test_mezclar_cola_del_lote(self):
        sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "herramientas"))
        import mezclar
        base = {"cola_lote": [{"id": "A"}, {"id": "B"}]}
        mio = {"cola_lote": [{"id": "B"}]}                                 # la ronda lanzó A
        suyo = {"cola_lote": [{"id": "A"}, {"id": "B"}, {"id": "C"}]}      # otro lote añadió C
        self.assertEqual(mezclar.mezclar(base, mio, suyo), {"cola_lote": [{"id": "B"}, {"id": "C"}]})

    def test_ruta_rara_en_el_filtro(self):
        filtro = montaje.comando("l.m3u8", 0, 10, "/tmp/a, b [c]:d'e; f/s.ass", "o.mp4")
        filtro = filtro[filtro.index("-filter_complex") + 1]
        # (comprobado con ffmpeg de verdad en una carpeta así: sin escapar, ffmpeg no arranca)
        self.assertIn(r"ass=filename=/tmp/a\, b \[c\]\\:d\\\'e\; f/s.ass,setsar", filtro)


class TestCerosCortesAMedias(unittest.TestCase):
    """Que el Short no se corte antes de que acabe lo que pasa (Gemini, 20-dic)."""

    FRASES = [(0.0, 5.0, "si os sale este error no os asustéis"), (5.0, 40.0, "lo que hay que hacer es borrar la caché"),
              (40.0, 44.0, "y reiniciar el router y ya tenéis"), (44.0, 48.0, "internet funcionando otra vez sin cortes"),
              (48.0, 52.0, "bueno y ahora pasamos a otra cosa")]

    def test_cierre_alarga_hasta_donde_se_cierra_la_idea(self):
        from shorts import juez
        fin = juez.cierre(self.FRASES, 0.0, 43.0, "internet funcionando otra vez sin cortes", dmax=120)
        self.assertEqual(fin, 48.35)
        self.assertIsNone(juez.cierre(self.FRASES, 0.0, 49.0, "internet funcionando otra vez sin cortes", 120))  # ya acaba
        self.assertIsNone(juez.cierre(self.FRASES, 0.0, 43.0, "internet funcionando otra vez sin cortes", 45))   # se pasa
        self.assertIsNone(juez.cierre(self.FRASES, 0.0, 43.0, "", 120))
        self.assertIsNone(juez.cierre(self.FRASES, 0.0, 43.0, "palabras que no están", 120))

    def test_juez_lee_termina_en_y_si_se_ve(self):
        from shorts import juez
        out = {"candidatos": [{"id": 1, "nota": 8, "decision": "subir", "termina_en": "otra vez sin cortes", "se_ve": "no"},
                              {"id": 2, "nota": 7, "decision": "subir", "se_ve": True},
                              {"id": 3, "nota": 7, "decision": "subir"}]}
        r = juez.leer(out, {1, 2, 3})
        self.assertEqual(r[1]["termina_en"], "otra vez sin cortes")
        self.assertEqual([r[k]["se_ve"] for k in (1, 2, 3)], [False, True, None])
        # Un control de la policía que solo se oye, con un coche circulando en la imagen, no llega ni a floja (#14)
        for v, nota in ((r[1], 4), (r[2], 7), (r[3], 7)):
            self.assertEqual(juez.nota_final(dict(v, tiene_final=True), "directo", True), nota)
        self.assertEqual(juez.nota_final(dict(r[1], tiene_final=True, gancho_inicio=True), "principal", True), 8)
        self.assertIn("Después del corte", juez.ficha(1, {"inicio": 0, "fin": 43, "despues": "internet funcionando"}))
        self.assertIn('"termina_en"', juez.SISTEMA.format(que="", criterios="", anclas="", gustos="",
                                                         extra=juez.EXTRA["principal"][0], campos=juez.EXTRA["principal"][1]))

    def test_canal_principal_rescata_el_final(self):
        from shorts import juez, largos
        cand = [{"inicio": 0.0, "fin": 43.0, "nota": 8, "titulo": "Error de caché: cómo arreglarlo"}]

        def juzgar(conf, canal, revisar, ctx, registro=print, que="", gustos=""):
            for c in revisar:
                self.assertIn("internet funcionando", c["despues"])
                c["juez"] = {"nota": 8, "decision": "subir", "relleno": False, "se_entiende_solo": True,
                             "tiene_final": False, "gancho_inicio": True, "repetido_de": None,
                             "termina_en": "internet funcionando otra vez sin cortes", "empieza_en": ""}
                c["juez_nota"] = juez.nota_final(c["juez"], "principal", True)
            return True
        with mock.patch.object(juez, "juzgar", juzgar):
            elegidos, flojas = largos.mirar_y_juzgar(CONF, {"titulo": "Router", "segundos": 600}, self.FRASES, cand,
                                                     None, {}, lambda *_: None)
        self.assertEqual(elegidos[0]["fin"], 48.35)
        self.assertEqual(elegidos[0]["juez_nota"], 7)          # sin final era un 5 (sin imagen, el tope es 7)
        self.assertNotIn("despues", elegidos[0])
        self.assertFalse(flojas)

    def test_fin_de_directo_no_corta_una_frase(self):
        a = analisis_falso(600)
        a["linea_hud"] = "1" * 600
        a["subtitulos"] = [{"t0": 108.0, "t1": 116.5, "texto": "Te dije que no tocaras el coche"}]
        self.assertEqual(seleccion._ampliar_fin(100.0, a, 12), 117.5)    # acaba la frase
        a["subtitulos"] = []
        self.assertEqual(seleccion._ampliar_fin(100.0, a, 12), 112.0)    # como antes
        a["subtitulos"] = [{"t0": 108.0, "t1": 140.0, "texto": "Una frase eterna"}]
        self.assertEqual(seleccion._ampliar_fin(100.0, a, 12), 120.0)    # nunca más de 20 s
        a["linea_hud"] = "1" * 114 + "0" * 486
        a["subtitulos"] = [{"t0": 108.0, "t1": 116.5, "texto": "Te dije que no tocaras el coche"}]
        self.assertEqual(seleccion._ampliar_fin(100.0, a, 12), 114.0)    # hasta la cinemática, no más

    def test_pausas_con_ffmpeg(self):
        import subprocess as sp
        from shorts import largos
        d = tempfile.mkdtemp()
        lista = os.path.join(d, "l.m3u8")
        sp.run(["ffmpeg", "-nostdin", "-loglevel", "error", "-y", "-f", "lavfi", "-i",
                "sine=frequency=300:sample_rate=48000:duration=20", "-f", "lavfi", "-i",
                "testsrc=size=160x120:rate=25:duration=20", "-af", "volume=enable='between(t,11.0,11.6)':volume=0",
                "-c:v", "libx264", "-c:a", "aac", "-f", "hls", "-hls_time", "4", "-hls_list_size", "0", lista], check=True)
        (a, b), = largos.silencios(lista, 11.8)
        self.assertAlmostEqual(a, 11.0, delta=0.15)
        self.assertAlmostEqual(b, 11.6, delta=0.15)
        ini, fin = largos.ajustar_a_pausas(lista, 2.0, 10.8, 5, 30)
        self.assertEqual(ini, 2.0)
        self.assertAlmostEqual(fin, 11.3, delta=0.15)          # el final se alarga hasta la pausa
        self.assertEqual(largos.ajustar_a_pausas(lista, 2.0, 12.4, 5, 30), (2.0, 12.4))   # nunca hacia atrás
        self.assertEqual(largos.ajustar_a_pausas(None, 2.0, 12.4, 5, 30), (2.0, 12.4))
        shutil.rmtree(d, ignore_errors=True)


class TestVozYChat(ConRed):
    """Whisper en los candidatos de los directos y chat de Twitch (Gemini, 20-dic)."""

    def test_oir_candidatos_con_tope_y_sin_rachas(self):
        cs = [{"inicio": 0, "fin": 50}, {"inicio": 100, "fin": 150, "tipo": "racha"}, {"inicio": 200, "fin": 250},
              {"inicio": 300, "fin": 350}]
        oidos = []

        def oir(a, b):
            oidos.append(a)
            return "  ¡Mira el tigre!   " if a == 0 else ""
        conf = dict(CONF, voz={"max_segundos": 120, "separacion_s": 0})
        with mock.patch.dict(os.environ, {"GROQ_API_KEY": "g"}):
            self.assertEqual(seleccion.oir_candidatos(cs, oir, conf, lambda *_: None), 1)
        self.assertEqual(oidos, [0, 200])                   # la racha no; el cuarto ya pasa del tope
        self.assertEqual(cs[0]["voz"], "¡Mira el tigre!")
        self.assertNotIn("voz", cs[2])
        with mock.patch.dict(os.environ, {"GROQ_API_KEY": ""}):
            self.assertEqual(seleccion.oir_candidatos(cs, oir, conf, lambda *_: None), 0)
        from shorts import juez
        self.assertIn("Se oye", juez.ficha(1, cs[0]))

    def test_chat_vod_pagina_y_cuenta(self):
        paginas = [
            [{"data": {"video": {"comments": {"edges": [
                {"cursor": "c1", "node": {"contentOffsetSeconds": 10, "message": {"fragments": [{"text": "jajaja"}]}}},
                {"cursor": "c2", "node": {"contentOffsetSeconds": 12, "message": {"fragments": [{"text": "F"}]}}}],
                "pageInfo": {"hasNextPage": True}}}}}],
            [{"data": {"video": {"comments": {"edges": [
                {"cursor": "c3", "node": {"contentOffsetSeconds": 30, "message": {"fragments": [{"text": "wtf"}]}}}],
                "pageInfo": {"hasNextPage": False}}}}}]]
        cursores = []

        def gql(url, cab, datos, metodo):
            cursores.append(json.loads(datos)[0]["variables"].get("cursor"))
            return resp(200, paginas[len(cursores) - 1])
        self.rutas["gql.twitch.tv"] = gql
        self.assertEqual(twitch.chat_vod("123"), [(10, "jajaja"), (12, "F"), (30, "wtf")])
        self.assertEqual(cursores, [None, "c2"])
        self.rutas["gql.twitch.tv"] = resp(200, [{"errors": [{"message": "failed integrity check"}]}])
        with self.assertRaises(twitch.FalloTwitch):
            twitch.chat_vod("123")


class TestGeminiPropio(ConRed):
    """La clave propia de Google AI Studio (20-dic), con las cuotas de Juan: Flash (20 al día cada uno) solo para
    el juez, en cascada; Flash-Lite (500 al día) primero en el barrido, los títulos y la visión. El resto de
    proveedores sigue sin Google."""

    def setUp(self):
        super().setUp()
        self.env = mock.patch.dict(os.environ, {"SUPER_IA_URL": "https://super-ia.example/v1", "SUPER_IA_KEY": "k",
                                                "GROQ_API_KEY": "g", "GEMINI_API_KEY": "AQ.prueba"}, clear=False)
        self.env.start()
        for k in ("OPENROUTER_API_KEY", "SHORTS_IA", "ZAI_API_KEY"):
            os.environ.pop(k, None)
        self.pedidos = []
        self.esperas = []
        self.sleep.stop()
        self.sleep = mock.patch("time.sleep", self.esperas.append)
        self.sleep.start()

    def tearDown(self):
        self.env.stop()
        super().tearDown()

    def _google(self, fallos=None):
        """Respuesta de Google por modelo: fallos = {modelo: (status, texto) o lista de ellos, en orden}."""
        fallos = {k: list(v) if isinstance(v, list) else [v] for k, v in (fallos or {}).items()}

        def r(url, cab, datos, metodo):
            d = json.loads(datos)
            self.pedidos.append((d["model"], d.get("max_tokens")))
            if fallos.get(d["model"]):
                st, tx = fallos[d["model"]].pop(0) if len(fallos[d["model"]]) > 1 else fallos[d["model"]][0]
                return resp(st, tx)
            return resp(200, {"model": d["model"], "choices": [{"message": {"content": '{"momentos": []}'}}]})
        return r

    def test_barrido_con_flash_lite_y_juez_con_flash(self):
        self.rutas["generativelanguage"] = self._google()
        self.rutas["super-ia.example"] = respuesta_ia([])
        ctx = {}
        ia.pedir(CONF, "s", "c", ctx)                          # barrido y títulos: 3.5 Flash-Lite, delante de super-ia
        self.assertEqual(self.pedidos[-1][0], "gemini-3.5-flash-lite")
        ia.pedir(CONF, "s", "c", ctx, orden=JUEZ_ORDEN, max_tokens=2500)   # juez: Hydrogen
        self.assertEqual(self.pedidos[-1], ("gemini-4-hydrogen", 16000))   # sin el tope de salida de Groq
        self.assertFalse(any(m in ("gemini-4-hydrogen", "gemini-3.8-flash") for m, _ in self.pedidos[:1]))

    def test_429_un_reintento_y_salta_solo_ese_modelo(self):
        cupo = (429, {"error": {"message": "Resource has been exhausted (e.g. check quota)."}})
        dia = (429, {"error": {"message": "Quota exceeded: GenerateRequestsPerDayPerProjectPerModel-FreeTier"}})
        self.rutas["generativelanguage"] = self._google({"gemini-4-hydrogen": cupo, "gemini-3.8-flash": dia})
        ctx = {}
        ia.pedir(CONF, "s", "c", ctx, orden=JUEZ_ORDEN)
        modelos = [m for m, _ in self.pedidos]
        self.assertEqual(modelos, ["gemini-4-hydrogen", "gemini-4-hydrogen", "gemini-3.8-flash", "gemini-helium"])
        self.assertEqual(ctx["usados"], ["gemini-helium"])
        self.assertIn("gemini-38", ctx["caidos"])               # el del día: fuera hasta mañana
        self.assertIn("gemini-3.8-flash", ia.GOOGLE["agotados"])  # (también para la visión)
        # El del minuto, dos veces: solo se aparta 60-90 s, no todo el trabajo (auditoría del 20-dic)
        self.assertNotIn("gemini-hydrogen", ctx["caidos"])
        self.assertGreater(ia.GOOGLE["enfria"]["gemini-4-hydrogen"], ia.time.time() + 50)
        self.assertNotIn("gemini-helium", ctx["caidos"])
        self.assertIn(20.0, self.esperas)                      # tras un 429, como poco 20 s (una vez)
        n = len(self.pedidos)
        ia.pedir(CONF, "s", "c", ctx, orden=JUEZ_ORDEN)
        self.assertEqual([m for m, _ in self.pedidos[n:]], ["gemini-helium"])   # los apartados ya no se piden
        ia.GOOGLE["enfria"]["gemini-4-hydrogen"] = 0          # pasado el rato, Hydrogen vuelve
        n = len(self.pedidos)
        ia.pedir(CONF, "s", "c", ctx, orden=JUEZ_ORDEN)
        self.assertEqual(self.pedidos[n][0], "gemini-4-hydrogen")

    def test_respaldos_de_la_cola_no_esperan_y_clave_mal_aparta_todos(self):
        self.rutas["generativelanguage"] = self._google({m: (401, {"error": {"message": "API key not valid"}}) for m in
                                                        ("gemini-4-hydrogen",)})
        self.rutas["super-ia.example"] = resp(429, {"error": "cupo"})
        self.rutas["api.groq.com"] = resp(429, {"error": "cupo"})
        ctx = {}
        with self.assertRaises(ia.FalloIA):
            ia.pedir(CONF, "s", "c", ctx, orden=JUEZ_ORDEN)
        self.assertEqual([m for m, _ in self.pedidos], ["gemini-4-hydrogen"])   # los otros 4 Gemini, ni se piden
        self.assertTrue({"gemini-lite", "gemini-38", "gemini-36"} <= ctx["caidos"])
        self.assertFalse([x for x in self.esperas if x >= 20])                    # Groq y freellm no esperan

    def test_503_pasajero_no_lo_tumba(self):
        self.rutas["generativelanguage"] = self._google({"gemini-4-hydrogen": (503, {"error": {"status": "UNAVAILABLE"}})})
        ctx = {}
        ia.pedir(CONF, "s", "c", ctx, orden=JUEZ_ORDEN)
        self.assertEqual(ctx["usados"], ["gemini-38"])
        self.assertNotIn("gemini-hydrogen", ctx.get("caidos", set()))

    def test_solo_la_clave_propia_puede_ser_google(self):
        provs = {p["nombre"]: p for p in CONF["ia"]["proveedores"]}
        self.rutas["super-ia.example"] = resp(200, {"model": "gemini-2.5-flash",
                                                    "choices": [{"message": {"content": '{"momentos": []}'}}]})
        with self.assertRaises(ia.FalloIA):
            ia._llamar(provs["freellm"], "s", "c")
        self.rutas["generativelanguage"] = self._google()
        self.assertEqual(ia._llamar(provs["gemini-lite"], "s", "c"), {"momentos": []})

    def test_juez_en_una_sola_llamada_con_gemini_y_en_tandas_con_groq(self):
        from shorts import juez
        cands = [{"inicio": k * 100.0, "fin": k * 100.0 + 40, "titulo": f"Idea {k}", "vista": "v", "dicho": "x " * 400}
                 for k in range(30)]
        pedidas = []

        def pedir(conf, sistema, texto, ctx, validar=None, orden=None, max_tokens=None, **kw):
            pedidas.append(1)
            return {"candidatos": [{"id": k, "nota": 7, "decision": "subir"} for k in range(1, 31)]}
        with mock.patch.object(ia, "pedir", pedir):
            juez.juzgar(CONF, "directo", cands, {}, lambda *_: None)
        self.assertEqual(len(pedidas), 1)
        pedidas.clear()
        sin_gemini = {"caidos": {"gemini-hydrogen", "gemini-38", "gemini-helium", "gemini", "gemini-36"}}
        with mock.patch.object(ia, "pedir", pedir):
            juez.juzgar(CONF, "directo", cands, sin_gemini, lambda *_: None)
        self.assertGreater(len(pedidas), 1)

    def test_vision_lite_primero_y_429_salta_de_modelo(self):
        from shorts import vision
        intentos, _ = vision._intentos(dict(CONF))
        self.assertEqual([x[0] for x in intentos][:5], ["gemini-lite", "gemini-lite-31", "gemini-36", "gemini", "freellm"])
        cupo = (429, {"error": {"message": "Resource has been exhausted"}})
        dia = (429, {"error": {"message": "per day quota"}})
        self.rutas["generativelanguage"] = self._google({"gemini-3.5-flash-lite": cupo, "gemini-3.1-flash-lite": dia})
        caidos = set()
        r = vision._probar_modelos(intentos[:3], [{"type": "text", "text": "x"}], {"google"}, caidos, 90, None,
                                   lambda *_: None)
        self.assertEqual([m for m, _ in self.pedidos], ["gemini-3.5-flash-lite", "gemini-3.5-flash-lite",
                                                        "gemini-3.1-flash-lite", "gemini-3.6-flash"])
        self.assertEqual(caidos, {"gemini-lite-31/gemini-3.1-flash-lite"})   # el del día
        self.assertIn("gemini-3.1-flash-lite", ia.GOOGLE["agotados"])           # (y el texto ya no lo pide)
        self.assertIn("gemini-3.5-flash-lite", ia.GOOGLE["enfria"])             # el del minuto: solo un rato
        self.assertIsNone(r)                                   # (su respuesta de prueba no trae descripción)
        ia.GOOGLE["enfria"].clear()                           # (pasado el rato)
        self.rutas["generativelanguage"] = resp(200, {"model": "gemini-3.5-flash-lite", "choices": [{"message": {
            "content": '{"descripcion": "Un coche vuela por encima del puente", "accion": 8}'}}]})
        r = vision._probar_modelos(intentos[:1], [{"type": "text", "text": "x"}], {"google"}, set(), 90, None,
                                   lambda *_: None)
        self.assertEqual(r["accion"], 8)                       # a la clave propia sí se le acepta Gemini


class TestAuditoriaFc5d52a(ConRed):
    """Auditoría de Antigravity sobre fc5d52a y plan revisado con Gemini (20-dic)."""

    def setUp(self):
        super().setUp()
        self.env = mock.patch.dict(os.environ, {"SUPER_IA_URL": "https://super-ia.example/v1", "SUPER_IA_KEY": "k",
                                                "GROQ_API_KEY": "g", "GEMINI_API_KEY": "AQ.prueba"}, clear=False)
        self.env.start()
        for k in ("OPENROUTER_API_KEY", "SHORTS_IA", "ZAI_API_KEY"):
            os.environ.pop(k, None)
        self.pedidos = []

    def tearDown(self):
        self.env.stop()
        super().tearDown()

    def _google(self, fallos=None):
        fallos = {k: list(v) for k, v in (fallos or {}).items()}

        def r(url, cab, datos, metodo):
            d = json.loads(datos)
            self.pedidos.append(d["model"])
            if fallos.get(d["model"]):
                return resp(*fallos[d["model"]].pop(0))
            return resp(200, {"model": d["model"], "choices": [{"message": {"content": '{"momentos": []}'}}]})
        return r

    # 2. cola_lote vaciada por un lado mientras el otro añade
    def test_mezclar_cola_lote_borrada_en_paralelo(self):
        sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "herramientas"))
        import mezclar
        base, vacia, llena = {"cola_lote": ["V1"]}, {}, {"cola_lote": ["V1", "V2", "V3"]}
        self.assertEqual(mezclar.mezclar(base, vacia, llena), {"cola_lote": ["V2", "V3"]})
        self.assertEqual(mezclar.mezclar(base, llena, vacia), {"cola_lote": ["V2", "V3"]})   # V1 no vuelve
        self.assertEqual(mezclar.mezclar(base, vacia, base), {})

    # 4. el juez no sale de su lista
    def test_pedir_solo_orden(self):
        self.rutas["generativelanguage"] = self._google({m: [(503, {"error": {}})] * 2 for m in
                                                        ("gemini-4-hydrogen", "gemini-3.8-flash")})
        self.rutas["super-ia.example"] = resp(503, {"error": "x"})
        self.rutas["api.groq.com"] = resp(503, {"error": "x"})
        with self.assertRaises(ia.FalloIA):
            ia.pedir(CONF, "s", "c", {}, orden=["gemini-hydrogen", "gemini-38"], solo_orden=True)
        self.assertEqual(self.pedidos, ["gemini-4-hydrogen", "gemini-3.8-flash"])   # ni Flash-Lite ni nadie más
        self.pedidos.clear()
        ia.pedir(CONF, "s", "c", {}, orden=["gemini-hydrogen", "gemini-38"])       # sin el tope: sigue la cola
        self.assertIn("gemini-3.5-flash-lite", self.pedidos)

    def test_juez_sin_gemini_rehace_en_tandas_para_groq(self):
        from shorts import juez
        cands = [{"inicio": k * 100.0, "fin": k * 100.0 + 40, "titulo": f"Idea {k}", "vista": "v", "dicho": "x " * 400}
                 for k in range(12)]
        tamanos = []

        def pedir(conf, sistema, texto, ctx, validar=None, orden=None, max_tokens=None, solo_orden=False):
            self.assertTrue(solo_orden)
            n = texto.count("\n\n") + 1
            tamanos.append(n)
            if len(tamanos) == 1:                              # la tanda grande: los Gemini se quedan sin cupo
                ctx.setdefault("caidos", set()).update({"gemini-hydrogen", "gemini-38", "gemini-helium", "gemini",
                                                        "gemini-36"})
                raise ia.FalloIA("sin cupo")
            return {"candidatos": [{"id": k, "nota": 7, "decision": "subir"} for k in range(1, 13)]}
        with mock.patch.object(ia, "pedir", pedir):
            self.assertTrue(juez.juzgar(CONF, "directo", cands, {}, lambda *_: None))
        # Sin Gemini: si la tanda ya cabía en una para Groq, no se repite tal cual (se parte); nadie sin juzgar
        self.assertEqual(tamanos[0], 12, tamanos)
        self.assertEqual(sum(tamanos[1:]), 12, tamanos)
        self.assertTrue(all(c.get("juez") for c in cands))     # nadie se queda sin juzgar

    # 3. cupos de Google compartidos entre el texto y la visión
    def test_cupo_del_dia_en_vision_lo_aparta_tambien_del_texto(self):
        from shorts import vision
        intentos, _ = vision._intentos(dict(CONF))
        dia = (429, {"error": {"message": "Quota exceeded: GenerateRequestsPerDayPerProjectPerModel-FreeTier"}})
        self.rutas["generativelanguage"] = self._google({"gemini-3.5-flash-lite": [dia]})
        vision._probar_modelos(intentos[:1], [{"type": "text", "text": "x"}], {"google"}, set(), 90, None,
                               lambda *_: None)
        self.pedidos.clear()
        ia.pedir(CONF, "s", "c", {})                           # el barrido ya no pide 3.5 Flash-Lite hoy
        self.assertEqual(self.pedidos, ["gemini-3.1-flash-lite"])
        self.assertTrue(ia.cupo_diario("quota_per_day exceeded"))

    def test_429_de_minuto_respeta_retry_after(self):
        esperas = []
        cupo = (429, {"error": {"message": "Resource has been exhausted"}}, {"Retry-After": "41"})
        self.rutas["generativelanguage"] = self._google({"gemini-3.5-flash-lite": [cupo]})
        with mock.patch("time.sleep", esperas.append):
            ia.pedir(CONF, "s", "c", {})
        self.assertIn(41.0, esperas)
        self.assertEqual(self.pedidos[:2], ["gemini-3.5-flash-lite", "gemini-3.5-flash-lite"])

    def test_clave_de_google_mal_en_vision_aparta_todos(self):
        from shorts import vision
        intentos, _ = vision._intentos(dict(CONF))
        self.rutas["generativelanguage"] = self._google({"gemini-3.5-flash-lite": [(401, {"error": "mal"})]})
        vision._probar_modelos(intentos[:4], [{"type": "text", "text": "x"}], {"google"}, set(), 90, None,
                               lambda *_: None)
        self.assertEqual(self.pedidos, ["gemini-3.5-flash-lite"])   # los otros Gemini, ni se piden
        self.assertTrue(ia.GOOGLE["clave_mal"])

    # 11. «panel» repetido en castellano no es inglés
    def test_vision_panel_en_castellano_vale(self):
        from shorts import vision
        intentos, _ = vision._intentos(dict(CONF))
        d = "En el panel de control se abre el panel lateral y se ajusta el panel de red del router"
        self.rutas["generativelanguage"] = resp(200, {"model": "gemini-3.5-flash-lite", "choices": [{"message": {
            "content": json.dumps({"descripcion": d, "accion": 2})}}]})
        r = vision._probar_modelos(intentos[:1], [{"type": "text", "text": "x"}], {"google"}, set(), 90, None,
                                   lambda *_: None)
        self.assertEqual(r["descripcion"], d)
        self.assertEqual(vision._ingles("Okay, let's see. The user shows the image"), {"okay", "let's", "the",
                                                                                       "user", "shows", "image"})

    # 6 y 14. racha: nunca más de 59 s ni índices negativos
    def test_racha_no_pasa_del_maximo(self):
        a = analisis_falso(2000)
        a["linea_hud"] = "1" * 2000
        conf = dict(CONF, duracion={"min": 30, "max": 59}, racha={"antes_s": 11, "max_trozos": 5})
        r = seleccion.racha([1000, 1014, 1028, 1042, 1056], a, conf)
        self.assertLessEqual(sum(b - x for x, b in r["trozos"]), 59)
        r = seleccion.racha([8, 30], dict(a, duracion=2000), conf)
        self.assertGreaterEqual(r["trozos"][0][0], 0.0) if r else None

    # 8. /subir con «hoy» y con fecha DD/MM en la segunda
    def test_subir_dos_con_hoy_y_con_barra(self):
        from shorts import ordenes
        _, (pedidos, _, _) = ordenes.interpretar("/subir 3 domingo 19:00 y 4 hoy 20:00")
        self.assertEqual(pedidos, [([3], "domingo 19:00"), ([4], "hoy 20:00")])
        _, (pedidos, _, _) = ordenes.interpretar("/subir 3 domingo 19:00 y 4 27/12 20:00")
        self.assertEqual(pedidos, [([3], "domingo 19:00"), ([4], "27/12 20:00")])

    # 5. /forzar tras un freno por el título y un /titulo
    def test_forzar_tras_freno_por_titulo_no_salta_el_filtro(self):
        from shorts import ordenes
        ahora = est.fecha("2026-12-17T13:00:00Z")
        e = {"ideas_vod": "X", "vods": {"X": {"ideas": [
            {"n": 1, "titulo": "Vendo drogas en Vice City", "estado": "frenada", "frenada_por": "titulo",
             "publicar_en": "2026-12-17T18:00:00Z", "trozos": [[1, 30]], "inicio": 1, "fin": 30},
            {"n": 2, "titulo": "Subida", "estado": "subida", "trozos": [[1, 30]], "inicio": 1, "fin": 30}]}}}
        with mock.patch.object(ordenes, "mandar", lambda *a, **k: None):
            ordenes.atender(e, ["/titulo 1 Me escapo por los pelos"], ahora)
            r = ordenes.atender(e, ["/forzar 1", "/forzar 2"], ahora)
        a, b = e["vods"]["X"]["ideas"]
        self.assertEqual(a["estado"], "frenada")
        self.assertFalse(a.get("revisado_a_mano") or b.get("revisado_a_mano"))
        self.assertIn("/subir 1", r[0])
        self.assertIn("ya está subida", r[1])

    # 10. cierre(): la frase dicha antes del corte no para la búsqueda
    def test_cierre_con_frase_repetida(self):
        from shorts import juez
        frases = [(97.0, 99.5, "y ya está listo"), (101.0, 103.0, "lo enchufamos"), (104.0, 106.0, "y ya está listo")]
        self.assertAlmostEqual(juez.cierre(frases, 50.0, 100.0, "y ya está listo", 120), 106.35, delta=0.01)

    # 9. pausas: la lista copiada (-c copy) de un mp4 que no empieza en 0
    def test_pausas_con_lista_copiada_que_no_empieza_en_cero(self):
        import subprocess as sp
        from shorts import largos
        d = tempfile.mkdtemp()
        mp4, lista = os.path.join(d, "v.mp4"), os.path.join(d, "l.m3u8")
        sp.run(["ffmpeg", "-nostdin", "-loglevel", "error", "-y", "-f", "lavfi", "-i",
                "sine=frequency=300:sample_rate=48000:duration=30", "-f", "lavfi", "-i",
                "testsrc=size=160x120:rate=25:duration=30", "-af", "volume=enable='between(t,21.0,21.6)':volume=0",
                "-c:v", "libx264", "-g", "50", "-c:a", "aac", "-output_ts_offset", "1.4", mp4], check=True)
        sp.run(["ffmpeg", "-nostdin", "-loglevel", "error", "-y", "-i", mp4, "-c", "copy", "-f", "hls",
                "-hls_time", "4", "-hls_list_size", "0", lista], check=True)
        pausas = largos.silencios(lista, 21.8)
        self.assertEqual(len(pausas), 1)
        (a, b), = pausas
        self.assertAlmostEqual(a, 21.0, delta=0.25)
        self.assertAlmostEqual(b, 21.6, delta=0.25)
        shutil.rmtree(d, ignore_errors=True)

    # 7. un vídeo de otro canal lanzado a mano no se toca
    def test_canal_principal_por_la_clave(self):
        from shorts import largos
        largos._CANAL.clear()
        with mock.patch.object(youtube, "canal_del_token", lambda t: ("UCprincipal", "Cacharrear con Juan")):
            self.assertEqual(largos.canal_principal({"youtube_canal": "UCdirectos"}, "tok"), "UCprincipal")
        largos._CANAL.clear()
        with mock.patch.object(youtube, "canal_del_token", lambda t: ("UCdirectos", "Directo con Juan")):
            self.assertIsNone(largos.canal_principal({"youtube_canal": "UCdirectos"}, "tok"))
        largos._CANAL.clear()
        self.assertEqual(largos.canal_principal({"youtube_canal_principal": "UCfijo"}), "UCfijo")


class TestRetencionYCuotas(ConRed):
    """Plan de Gemini tras la auditoría de fc5d52a, segunda parte (20-dic): cupos del día entre trabajos,
    subtítulos palabra a palabra, encuadre de los tutoriales, visitas reales y paquete de TikTok."""

    def test_cuota_gemini_del_dia_de_california(self):
        from datetime import datetime, timezone
        tarde = datetime(2026, 12, 20, 7, 30, tzinfo=timezone.utc)     # aún 19 en California
        nueve = datetime(2026, 12, 20, 8, 30, tzinfo=timezone.utc)     # ya 20: se reinician a las 9 en España
        self.assertEqual((ia.dia_pt(tarde), ia.dia_pt(nueve)), ("2026-12-19", "2026-12-20"))
        e = {}
        ia.GOOGLE["agotados"].add("gemini-4-hydrogen")
        ia.cuota_guardar(e, nueve)
        self.assertEqual(e["cuota_gemini"], {"dia_pt": "2026-12-20", "agotados": ["gemini-4-hydrogen"]})
        ia.GOOGLE["agotados"].clear()
        ia.cuota_cargar(e, nueve)                              # otro trabajo del mismo día: no lo vuelve a pedir
        self.assertIn("gemini-4-hydrogen", ia.GOOGLE["agotados"])
        ia.GOOGLE["agotados"].clear()
        ia.cuota_cargar(e, datetime(2026, 12, 21, 9, 0, tzinfo=timezone.utc))   # al día siguiente, nada
        self.assertEqual(ia.GOOGLE["agotados"], set())
        ia.cuota_guardar(e, datetime(2026, 12, 21, 9, 0, tzinfo=timezone.utc))
        self.assertNotIn("cuota_gemini", e)                    # lo de ayer se borra solo
        # Por estado.json, de un trabajo a otro
        d = tempfile.mkdtemp()
        ruta = os.path.join(d, "estado.json")
        ia.GOOGLE["dia"] = None                                # (ahora, la hora real)
        ia.GOOGLE["agotados"].add("gemini-3.8-flash")
        est.guardar({"vods": {}}, ruta)
        ia.GOOGLE["agotados"].clear()
        est.cargar(ruta)
        self.assertIn("gemini-3.8-flash", ia.GOOGLE["agotados"])
        shutil.rmtree(d, ignore_errors=True)

    def test_mezclar_cuota_gemini(self):
        sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "herramientas"))
        import mezclar
        a = {"cuota_gemini": {"dia_pt": "2026-12-20", "agotados": ["a"]}}
        b = {"cuota_gemini": {"dia_pt": "2026-12-20", "agotados": ["b"]}}
        viejo = {"cuota_gemini": {"dia_pt": "2026-12-19", "agotados": ["x"]}}
        self.assertEqual(mezclar.mezclar({}, a, b)["cuota_gemini"]["agotados"], ["a", "b"])
        self.assertEqual(mezclar.mezclar({}, viejo, b)["cuota_gemini"], b["cuota_gemini"])
        self.assertEqual(mezclar.mezclar({}, a, viejo)["cuota_gemini"], a["cuota_gemini"])
        # Un lado borró la de ayer y el otro apuntó la de hoy: se queda la de hoy (y no al revés)
        self.assertEqual(mezclar.mezclar(viejo, {}, b)["cuota_gemini"], b["cuota_gemini"])
        self.assertNotIn("cuota_gemini", mezclar.mezclar(viejo, {}, viejo))

    def test_un_trabajo_que_pasa_de_las_9_no_arrastra_los_de_ayer(self):
        from datetime import datetime, timezone
        ayer = datetime(2026, 12, 20, 7, 30, tzinfo=timezone.utc)      # 19 en California
        hoy = datetime(2026, 12, 20, 8, 30, tzinfo=timezone.utc)
        ia.cuota_cargar({"cuota_gemini": {"dia_pt": "2026-12-19", "agotados": ["gemini-3.8-flash"]}}, ayer)
        self.assertIn("gemini-3.8-flash", ia.GOOGLE["agotados"])
        e = {}
        ia.cuota_guardar(e, hoy)                               # ya es otro día: lo de ayer no pasa a hoy
        self.assertNotIn("cuota_gemini", e)
        self.assertEqual(ia.GOOGLE["agotados"], set())

    def test_transcribir_con_palabras(self):
        import subprocess as sp
        from shorts import largos
        d = tempfile.mkdtemp()
        video = os.path.join(d, "v.mp4")
        sp.run(["ffmpeg", "-nostdin", "-loglevel", "error", "-y", "-f", "lavfi", "-i", "sine=frequency=440:duration=3",
                "-c:a", "aac", video], check=True)
        datos = []

        def groq(url, cab, cuerpo, metodo):
            datos.append(cuerpo)
            return resp(200, {"segments": [{"start": 0.0, "end": 2.0, "text": " Hola router", "no_speech_prob": 0.01},
                                           {"start": 2.5, "end": 3.0, "text": " ruido", "no_speech_prob": 0.95}],
                              "words": [{"word": "Hola", "start": 0.1, "end": 0.6},
                                        {"word": "router", "start": 0.7, "end": 1.4},
                                        {"word": "ruido", "start": 2.6, "end": 2.9}]})
        self.rutas["audio/transcriptions"] = groq
        palabras = []
        with mock.patch.dict(os.environ, {"GROQ_API_KEY": "gsk_prueba"}):
            frases = largos.transcribir(video, d, lambda *_: None, comprobar_voz=False, palabras=palabras)
        self.assertEqual(frases, [(0.0, 2.0, "Hola router")])
        self.assertEqual(palabras, [(0.1, 0.6, "Hola"), (0.7, 1.4, "router")])   # «ruido» no: era inventado
        self.assertIn(b'name="timestamp_granularities[]"\r\n\r\nword', datos[0])
        self.assertIn(b'name="timestamp_granularities[]"\r\n\r\nsegment', datos[0])
        shutil.rmtree(d, ignore_errors=True)

    def test_subtitulos_palabra_a_palabra_y_sin_palabras_como_antes(self):
        pal = [(0.0, 0.3, "Si"), (0.3, 0.6, "no"), (0.6, 1.0, "arranca,"), (1.0, 1.3, "mira"), (1.3, 1.6, "el"),
               (1.6, 2.0, "cable"), (2.0, 2.4, "de"), (2.4, 2.8, "red"), (4.0, 4.5, "{raro}")]
        texto = montaje.ass("Título", [{"t0": 0.0, "t1": 3.0, "texto": "Si no arranca, mira el cable de red"}], 6.0,
                            marca="", palabras=pal, titulo_s=5)
        dialogos = [x for x in texto.splitlines() if x.startswith("Dialogue")]
        self.assertTrue(any(",Pal," in x and r"{\c&H00FFFF&}arranca,{\c&HFFFFFF&}" in x for x in dialogos))
        self.assertIn(r",Pal,,0,0,0,,{\c&H00FFFF&}mira{\c&HFFFFFF&} el cable de", texto)   # tras la coma, otro golpe
        self.assertFalse(any(",Sub," in x for x in dialogos))  # (y no los bloques de antes)
        self.assertIn("0:00:05.00,Titulo", texto)              # título solo los primeros 5 s
        self.assertNotIn("{raro}", texto)                      # las llaves del texto no se cuelan como etiquetas
        self.assertTrue(all(len(g) <= 4 for g in montaje.golpes(pal)))
        viejo = montaje.ass("Título", [{"t0": 0.0, "t1": 3.0, "texto": "Hola"}], 6.0, marca="")
        self.assertIn(",Sub,", viejo)
        self.assertIn("0:00:06.00,Titulo", viejo)

    def test_recorte_lateral_en_los_tutoriales(self):
        f = " ".join(montaje.comando("l.m3u8", 2.0, 30.0, "s.ass", "o.mp4", recorte=0.08))
        alto, y = montaje.juego(0.08)
        self.assertIn("crop=iw*0.8400:ih,scale=1080:%d" % alto, f)
        self.assertIn("overlay=(W-w)/2:%d+" % y, f)
        self.assertGreater(alto, montaje.ALTO_JUEGO)
        self.assertNotIn("crop=iw", " ".join(montaje.comando("l.m3u8", 2.0, 30.0, "s.ass", "o.mp4")))
        self.assertIn(f",{y + alto + 36},1", montaje.ass("T", [], 5.0, marca="", recorte=0.08))   # subtítulos debajo
        self.assertEqual(montaje.juego(0.5), montaje.juego(0.15))   # nunca más del 15 % por lado

    def test_rendimiento_semanal_y_en_los_gustos(self):
        from shorts import ordenes
        ahora = est.fecha("2026-12-20T12:00:00Z")
        ideas = [{"n": k, "youtube": f"v{k:010d}", "estado": "subida"} for k in range(1, 9)]
        e = {"vods": {"yt:X": {"ideas": ideas}}}
        datos = [{"id": f"v{k:010d}", "titulo": f"Truco {k}", "visitas": k * 100, "publico": k != 8,
                  "publicado": est.iso(ahora - timedelta(days=10 if k != 1 else 2))} for k in range(1, 9)]
        with mock.patch.object(largos_mod(), "credenciales", lambda: {"x": 1}), \
                mock.patch.object(largos_mod(), "acceso", lambda: "tok"), \
                mock.patch.object(youtube, "credenciales", lambda: None), \
                mock.patch.object(youtube, "estadisticas", lambda tok, ids: datos):
            principal._rendimiento_semanal(e, ahora)
            r = e["rendimiento"]["principal"]
            self.assertEqual(r["medidos"], 6)                  # ni el de 2 días ni el privado
            self.assertEqual(r["mejores"][0], {"titulo": "Truco 7", "visitas": 700})
            self.assertEqual(r["peores"][0]["titulo"], "Truco 2")
            self.assertEqual(len(r["mejores"]) + len(r["peores"]), 6)   # con 6, 3 y 3: nunca el mismo en las dos
            self.assertFalse({x["titulo"] for x in r["mejores"]} & {x["titulo"] for x in r["peores"]})
            g = ordenes.texto_gustos(e, canal="principal")
            self.assertIn("MEJOR han funcionado", g)
            self.assertNotIn("MEJOR", ordenes.texto_gustos(e, canal="directo"))
            principal._rendimiento_semanal(e, ahora + timedelta(days=3))   # una vez por semana
            self.assertEqual(e["latido"]["rendimiento"], est.iso(ahora))

    def test_tiktok_con_gancho_y_comentario_del_juez(self):
        from shorts import juez, ordenes, tiktok
        v = juez.leer({"candidatos": [{"id": 1, "nota": 8, "decision": "subir",
                                       "tiktok_gancho": "Así lo haces en 30 segundos",
                                       "tiktok_comentario": "¿En qué versión tienes tu PS5?"}]}, {1})[1]
        idea = ordenes.crear_ideas([{"inicio": 1, "fin": 40, "titulo": "Truco del router", "gancho": "El de YouTube",
                                     "juez": v, "juez_nota": 8}])[0]
        self.assertIn("Así lo haces en 30 segundos", tiktok.texto(idea))
        self.assertNotIn("El de YouTube", tiktok.texto(idea))
        self.assertEqual(idea["titulo"], "Truco del router")   # el título de YouTube no se toca
        self.assertIn("El de YouTube", tiktok.texto(dict(idea, tiktok_gancho="Hackear la PS5 fácil")))
        enviados = []
        with mock.patch.object(tiktok, "para_telegram", lambda r, t: r), \
                mock.patch.object(ordenes, "mandar_video", lambda *a, **k: True), \
                mock.patch.object(ordenes, "mandar", lambda t, html=False, copiar=None: enviados.extend([t, copiar]) or True):
            tiktok.mandar("x.mp4", dict(idea, n=1))
            tiktok.mandar("x.mp4", dict(idea, n=1, tiktok_comentario=""))
        self.assertIn("📌 Comentario para fijar", enviados[0])
        self.assertIn("<code>¿En qué versión tienes tu PS5?</code>", enviados[0])
        self.assertEqual(enviados[1], ("📋 Copiar el comentario", "¿En qué versión tienes tu PS5?"))
        self.assertNotIn("📌", enviados[2])                    # sin comentario, ni texto ni botón
        self.assertIsNone(enviados[3])
        self.assertIn("35 a 65 s", juez.CRITERIOS["principal"])

    def test_el_comentario_de_tiktok_se_copia_con_un_boton(self):
        """Juan, 1-ene: el bloque corto del comentario no traía «Copiar código» y no podía pegarlo en TikTok."""
        from shorts import ordenes, red
        pedidos, sale = [], [red.Resp(200, b"{}", "")]

        def api(metodo, datos=None, **k):
            pedidos.append(json.loads(json.dumps(datos)))
            return sale[min(len(pedidos), len(sale)) - 1]
        with mock.patch.dict(os.environ, {"TELEGRAM_ORDENES_TOKEN": "t", "TELEGRAM_CHAT_ID": "1"}), \
                mock.patch.object(ordenes, "_api", api):
            self.assertTrue(ordenes.mandar("<code>¿Cuál usas?</code>", html=True, copiar=("📋 Copiar", "¿Cuál usas?")))
            self.assertEqual(pedidos[0]["reply_markup"],
                             {"inline_keyboard": [[{"text": "📋 Copiar", "copy_text": {"text": "¿Cuál usas?"}}]]})
            pedidos.clear()
            ordenes.mandar("x" * 4000, copiar=("📋", "y" * 300))  # en dos trozos: solo en el último, y sin pasar de 256
            self.assertEqual(["reply_markup" in p for p in pedidos], [False, True])
            self.assertEqual(len(pedidos[1]["reply_markup"]["inline_keyboard"][0][0]["copy_text"]["text"]), 256)
            pedidos.clear()
            sale[:] = [red.Resp(400, b"BUTTON_COPY_TEXT_INVALID", ""), red.Resp(200, b"{}", "")]
            self.assertTrue(ordenes.mandar("hola", copiar=("📋", "y")))   # si no le gusta el botón, llega sin él
            self.assertEqual(["reply_markup" in p for p in pedidos], [True, False])
            pedidos.clear()
            sale[:] = [red.Resp(200, b"{}", "")]
            ordenes.mandar("hola")
            self.assertNotIn("reply_markup", pedidos[0])


class TestRevisionGeminiFinal(ConRed):
    """Lo que vio Gemini al auditar 5559637 (20-dic)."""

    def test_rendimiento_si_youtube_falla_reintenta_en_horas_y_coge_los_mas_nuevos(self):
        from shorts import largos
        ahora = est.fecha("2026-12-20T12:00:00Z")
        ideas = [{"n": k, "youtube": f"Z{k:010d}" if k < 200 else f"A{k:010d}", "estado": "subida",
                  "publicar_en": est.iso(ahora - timedelta(days=300 - k))} for k in range(1, 300)]
        e = {"vods": {"yt:X": {"ideas": ideas}}}
        pedidos = []

        def falla(tok, ids):
            pedidos.append(ids)
            raise youtube.FalloYouTube("503")
        with mock.patch.object(largos, "credenciales", lambda: {"x": 1}), mock.patch.object(largos, "acceso", lambda: "t"), \
                mock.patch.object(youtube, "credenciales", lambda: None), mock.patch.object(youtube, "estadisticas", falla):
            principal._rendimiento_semanal(e, ahora)
            self.assertIn("A0000000299", pedidos[0])           # los más nuevos, no los primeros por orden alfabético
            self.assertNotIn("Z0000000001", pedidos[0])
            principal._rendimiento_semanal(e, ahora + timedelta(hours=7))   # a las 6 h vuelve a probar
            self.assertEqual(len(pedidos), 2)

    def test_golpes_que_no_se_pisan_y_respaldo(self):
        pal = [(1.0, 1.0, "a,"), (1.05, 1.05, "b,"), (1.1, 1.1, "c."), (1.12, 1.4, "fin")]
        ev = montaje._eventos_palabras(pal, 5.0)
        tramos = sorted({(x.split(",")[1], x.split(",")[2]) for x in ev})
        fines = {}
        for x in ev:
            t0, t1 = x.split(",")[1:3]
            fines.setdefault(x.split(",,")[-1].replace("{\\c&H00FFFF&}", "").replace("{\\c&HFFFFFF&}", ""), []).append((t0, t1))
        golpes = sorted((min(v)[0], max(v, key=lambda y: y[1])[1]) for v in fines.values())
        for (a0, a1), (b0, _) in zip(golpes, golpes[1:]):
            self.assertLessEqual(a1, b0)                         # un golpe acaba antes de que empiece el siguiente
        fuera = montaje.ass("T", [{"t0": 0.0, "t1": 2.0, "texto": "Hola"}], 3.0, marca="",
                            palabras=[(5.0, 5.5, "x"), (6.0, 6.5, "y"), (7.0, 7.5, "z")])
        self.assertIn(",Sub,", fuera)                            # ninguna palabra dentro: los de siempre
        self.assertTrue(tramos)

    def test_titulo_mas_arriba_sin_marca(self):
        alto, y = montaje.juego(0.08)
        con = montaje.ass("T", [], 5.0)
        sin = montaje.ass("T", [], 5.0, marca="", recorte=0.08)
        self.assertIn(",70,70,320,1", con)
        self.assertIn(f",70,70,{y - 340},1", sin)

    def test_whisper_que_falla_no_deja_palabras_a_medias_y_lleva_la_pista(self):
        import subprocess as sp
        from shorts import largos
        d = tempfile.mkdtemp()
        video = os.path.join(d, "v.mp4")
        sp.run(["ffmpeg", "-nostdin", "-loglevel", "error", "-y", "-f", "lavfi", "-i", "sine=frequency=440:duration=6",
                "-c:a", "aac", video], check=True)
        cuerpos = []

        def groq(url, cab, cuerpo, metodo):
            cuerpos.append(cuerpo)
            if len(cuerpos) > 1:
                return resp(400, {"error": "x"})
            return resp(200, {"segments": [{"start": 0.0, "end": 2.0, "text": " Hola", "no_speech_prob": 0.0}],
                              "words": [{"word": "Hola", "start": 0.1, "end": 0.6}]})
        self.rutas["audio/transcriptions"] = groq
        palabras = []
        with mock.patch.dict(os.environ, {"GROQ_API_KEY": "gsk_prueba"}):
            self.assertEqual(largos.transcribir(video, d, lambda *_: None, trozo_s=3, comprobar_voz=False,
                                                palabras=palabras), [])
        self.assertEqual(palabras, [])                           # el 2.º trozo falló: nada a medias
        self.assertIn(b'name="prompt"\r\n\r\nPS5', cuerpos[0])
        self.assertTrue(largos._es_la_pista("PS5, PKG, FPKG, DNS, payload."))
        self.assertFalse(largos._es_la_pista("Instala el PKG desde el menú de la consola"))
        shutil.rmtree(d, ignore_errors=True)

    def test_montar_pide_las_palabras_aunque_haya_subtitulos_de_youtube(self):
        from shorts import largos, fuente
        d = tempfile.mkdtemp()
        lista = os.path.join(d, "lista.m3u8")
        with open(lista, "w") as f:
            f.write("#EXTM3U\n#X-ORIGEN:57.000\n#EXT-X-VERSION:3\n")
        vistos = []

        def montar_trozos(lst, trozos, titulo, subs, archivo, registro, marca="", palabras_de=None, **_):
            vistos.append((subs(58, 62), palabras_de(58, 62)))

        def transcribir(l, c, r=print, palabras=None, **k):
            palabras.extend([(1.5, 2.0, "hola"), (2.0, 2.5, "a"), (2.5, 3.0, "todos")])
            return [(1.5, 3.0, "hola a todos")]
        vtt = {"subtitulos": [{"t0": 58.2, "t1": 61.0, "texto": "Hola a todos de YouTube"}]}
        with mock.patch.object(fuente, "proxy", lambda: "http://proxy"), \
                mock.patch.object(fuente, "espejo", lambda *a, **k: lista), \
                mock.patch.object(largos, "transcribir", transcribir), \
                mock.patch.object(montaje, "montar_trozos", montar_trozos):
            largos._montar_idea("VeoHzFHckiA", {"trozos": [[58, 62]], "titulo": "T"}, vtt, os.path.join(d, "s.mp4"),
                                lambda *_: None, conf=CONF)
        subs, pal = vistos[0]
        self.assertEqual(subs[0]["texto"], "Hola a todos de YouTube")   # los de YouTube, de respaldo
        self.assertEqual([w for _, _, w in pal], ["hola", "a", "todos"])  # y las palabras, de Whisper
        shutil.rmtree(d, ignore_errors=True)

    def test_sin_gemini_groq_hace_su_reintento(self):
        esperas = []
        r429 = resp(429, {"error": "cupo"})
        n = [0]

        def groq(url, cab, datos, metodo):
            n[0] += 1
            return r429 if n[0] == 1 else resp(200, {"model": "openai/gpt-oss-120b",
                                                     "choices": [{"message": {"content": '{"ok": 1}'}}]})
        self.rutas["api.groq.com"] = groq
        with mock.patch.dict(os.environ, {"GROQ_API_KEY": "g", "GEMINI_API_KEY": "", "SUPER_IA_URL": ""}), \
                mock.patch("time.sleep", esperas.append):
            out = ia.pedir(CONF, "s", "c", {}, orden=JUEZ_ORDEN)
        self.assertEqual(out, {"ok": 1})
        self.assertEqual(n[0], 2)


def largos_mod():
    from shorts import largos
    return largos



class TestPuentePot(unittest.TestCase):
    def _servidor(self, recibidos):
        import http.server
        import threading

        class Falso(http.server.BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def _responder(self, codigo, datos):
                self.send_response(codigo)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(datos)))
                self.end_headers()
                self.wfile.write(datos)

            def do_GET(self):
                recibidos.append(("GET", self.path, None))
                self._responder(200, b'{"version": "1"}')

            def do_POST(self):
                cuerpo = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                recibidos.append(("POST", self.path, cuerpo))
                self._responder(200, b'{"poToken": "TOK", "contentBinding": "abc"}')
        srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Falso)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        return srv

    def test_puente_quita_el_proxy_y_cuenta(self):
        import urllib.request
        from shorts import fuente
        recibidos = []
        srv = self._servidor(recibidos)
        destino = f"http://127.0.0.1:{srv.server_address[1]}"
        stats = {}
        op = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        try:
            with fuente._puente_pot(destino, stats) as local:
                self.assertTrue(local.startswith("http://127.0.0.1:"))
                self.assertNotEqual(local, destino)
                with op.open(local + "/ping", timeout=10) as r:
                    self.assertEqual((r.status, json.loads(r.read())), (200, {"version": "1"}))
                pet = urllib.request.Request(local + "/get_pot", method="POST", headers={"Content-Type": "application/json"},
                                             data=json.dumps({"content_binding": "abc",
                                                              "proxy": "http://100.64.0.1:8888"}).encode())
                with op.open(pet, timeout=10) as r:
                    self.assertEqual(json.loads(r.read())["poToken"], "TOK")
        finally:
            srv.shutdown()
            srv.server_close()
        self.assertEqual(recibidos[0], ("GET", "/ping", None))
        self.assertEqual(recibidos[1], ("POST", "/get_pot", {"content_binding": "abc"}))   # sin «proxy»
        self.assertEqual(stats, {"pings": 1, "pedidos": 1, "proxy_quitado": 1, "tokens_ok": 1})
        with fuente._puente_pot("") as local:
            self.assertEqual(local, "")

    def test_puente_con_el_omv_caido_da_502(self):
        import urllib.error
        import urllib.request
        from shorts import fuente
        stats = {}
        op = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with fuente._puente_pot("http://127.0.0.1:9", stats) as local:
            pet = urllib.request.Request(local + "/get_pot", method="POST", data=b'{"proxy": "x"}',
                                         headers={"Content-Type": "application/json"})
            with self.assertRaises(urllib.error.HTTPError) as ctx:
                op.open(pet, timeout=20)
        self.assertEqual(ctx.exception.code, 502)
        self.assertEqual(stats, {"pings": 0, "pedidos": 1, "proxy_quitado": 1, "tokens_ok": 0})

    def test_ytdlp_con_y_sin_pot_y_tiempo_agotado_sin_fugas(self):
        from shorts import fuente
        cmds = []

        class P:
            returncode, stdout, stderr = 0, "", ""
        with mock.patch.object(fuente.shutil, "which", lambda x: "/usr/bin/" + x), \
                mock.patch.object(fuente.subprocess, "run", lambda c, **k: cmds.append(c) or P()):
            with mock.patch.dict(os.environ, {"YT_PROXY": "http://100.1.2.3:8888", "YT_POT_URL": "http://100.1.2.3:4416"}):
                fuente._ytdlp(["x"], timeout=10)
            with mock.patch.dict(os.environ, {"YT_PROXY": "http://100.1.2.3:8888", "YT_POT_URL": ""}):
                fuente._ytdlp(["x"], timeout=10)
            with mock.patch.dict(os.environ, {"YT_PROXY": "", "YT_POT_URL": "http://100.1.2.3:4416"}):
                with self.assertRaises(fuente.FalloFuente):        # (sin proxy, nunca)
                    fuente._ytdlp(["x"], timeout=10)
        arg = cmds[0][cmds[0].index("--extractor-args") + 1]
        self.assertTrue(arg.startswith("youtubepot-bgutilhttp:base_url=http://127.0.0.1:"))
        self.assertNotIn("100.1.2.3", arg)
        self.assertEqual(cmds[0][cmds[0].index("--proxy") + 1], "http://100.1.2.3:8888")
        self.assertNotIn("--extractor-args", cmds[1])
        self.assertEqual(len(cmds), 2)

        def lento(c, **k):
            raise fuente.subprocess.TimeoutExpired(c, 1)
        with mock.patch.object(fuente.shutil, "which", lambda x: "/usr/bin/" + x), \
                mock.patch.object(fuente.subprocess, "run", lento), \
                mock.patch.dict(os.environ, {"YT_PROXY": "http://100.1.2.3:8888", "YT_POT_URL": "http://100.1.2.3:4416"}):
            with self.assertRaises(fuente.FalloFuente) as ctx:
                fuente._ytdlp(["x"], timeout=10)
        self.assertNotIn("100.1.2.3", str(ctx.exception))
        self.assertNotIn("8888", str(ctx.exception))
        self.assertIsNone(ctx.exception.__cause__)
        self.assertTrue(ctx.exception.__suppress_context__)

    def test_lineas_pot_sin_direcciones_ni_tokens(self):
        from shorts import fuente
        tok = "MnQxAbCdEfGhIjKlMnOpQrStUvWxYz0123456789_-abc"
        salida = "\n".join([
            "[debug] [youtube] [pot] PO Token Providers: bgutil:http-2.0.2 (external)",
            "[debug] [youtube] [pot:bgutil:http] Using base_url http://127.0.0.1:41234 via proxy http://100.64.0.1:8888",
            f"[debug] [youtube] [pot] Fetched gvs PO Token for mweb client: {tok}",
            "[youtube] abcdefghijk: Downloading webpage",
        ])
        juntas = " ".join(fuente.lineas_pot(salida))
        self.assertIn("PO Token Providers: bgutil:http-2.0.2", juntas)
        self.assertIn("<token>", juntas)
        for x in (tok, "100.64.0.1", "127.0.0.1", "http://", "Downloading webpage"):
            self.assertNotIn(x, juntas)

    def test_comprobar_pot_con_servidor_simulado(self):
        from shorts import fuente
        recibidos = []
        srv = self._servidor(recibidos)
        lineas = []

        class P:
            returncode, stdout = 0, ""
            stderr = "[debug] [youtube] [pot] PO Token Providers: bgutil:http-2.0.2 (external)"

        def ytdlp(args, timeout, stats_pot=None):
            self.assertIn("youtube:player_client=mweb", args)
            stats_pot.update(pings=1, pedidos=1, proxy_quitado=1, tokens_ok=1)
            return P()
        try:
            with mock.patch.dict(os.environ, {"YT_POT_URL": f"http://127.0.0.1:{srv.server_address[1]}"}), \
                    mock.patch.object(fuente, "_ytdlp", ytdlp):
                self.assertTrue(fuente.comprobar_pot("abcdefghijk", registro=lineas.append))
        finally:
            srv.shutdown()
            srv.server_close()
        self.assertIn(("POST", "/get_pot", {}), recibidos)
        self.assertTrue(lineas[0].startswith("✅ PO tokens: pot-provider listo"))
        self.assertIn("pings: 1, PO tokens pedidos: 1, proxy quitado: 1, obtenidos: 1", lineas[1])
        self.assertNotIn("TOK", " ".join(lineas))
        self.assertNotIn("127.0.0.1", " ".join(lineas))

    # Tablas de `yt-dlp -F` (resumidas): con calidad y como las daba mweb sin token
    TABLA_1080 = "\n".join([
        "[info] Available formats for abcdefghijk:",
        "ID  EXT   RESOLUTION FPS │   FILESIZE   TBR PROTO │ VCODEC          VBR ACODEC      ABR ASR MORE INFO",
        "sb0 mhtml 320x2160      0 │                  mhtml │ images                                  storyboard",
        "140 m4a   audio only      │    2.10MiB  129k https │ audio only          mp4a.40.2  129k 44k medium",
        "18  mp4   640x360     30 │ ~  5.00MiB  400k https │ avc1.42001E         mp4a.40.2       44k 360p",
        "136 mp4   1280x720    30 │   20.00MiB 1200k https │ avc1.4d401f   1200k video only          720p, mp4_dash",
        "248 webm  1920x1080   30 │   30.00MiB 1800k https │ vp9           1800k video only          1080p, webm_dash"])
    TABLA_360 = "\n".join(TABLA_1080.splitlines()[:5])

    def _medir(self, tabla, bajar, probe=("h264", 1080), tokens=1, video="abcdefghijk"):
        """comprobar_pot sin red: `tabla` = salida de -F (o una excepción); `bajar` = True, False (no deja nada) o la
        excepción. Devuelve (resultado, líneas, llamadas, carpetas usadas)."""
        from shorts import fuente
        srv = self._servidor([])
        lineas, llamadas, carpetas = [], [], []

        class P:
            returncode, stdout, stderr = 0, "", ""

        def ytdlp(args, timeout, stats_pot=None):
            llamadas.append(args)
            for k, n in (("pings", 1), ("pedidos", 1), ("tokens_ok", tokens)):
                stats_pot[k] = stats_pot.get(k, 0) + n
            p = P()
            if "-F" in args:
                if isinstance(tabla, Exception):
                    raise tabla
                p.stdout = tabla
            elif "-o" in args:
                carpetas.append(os.path.dirname(args[args.index("-o") + 1]))
                self.assertTrue(os.path.isdir(carpetas[-1]))
                if isinstance(bajar, Exception):
                    raise bajar
                if bajar:
                    open(os.path.join(carpetas[-1], "v.mp4"), "w").close()
            return p
        try:
            with mock.patch.dict(os.environ, {"YT_POT_URL": f"http://127.0.0.1:{srv.server_address[1]}"}), \
                    mock.patch.object(fuente, "_ytdlp", ytdlp), mock.patch.object(fuente, "_codec_y_alto", lambda a: probe):
                ok = fuente.comprobar_pot(video, registro=lineas.append)
        finally:
            srv.shutdown()
            srv.server_close()
        for c in carpetas:
            self.assertFalse(os.path.exists(c))              # (lo bajado se borra siempre)
        return ok, lineas, llamadas, carpetas

    def test_medir_mweb_con_calidad(self):
        ok, lineas, llamadas, carpetas = self._medir(self.TABLA_1080, True)
        self.assertTrue(ok)
        self.assertEqual(lineas[2:], ["✅ mweb con token: máx 1080p (avc1: sí, hasta 720p)",
                                      "✅ mweb con token: baja 10 s como al montar (h264, 1080p)",
                                      "PO tokens en total: pedidos 3, obtenidos 3"])
        self.assertEqual((len(llamadas), len(carpetas)), (3, 1))
        for a in llamadas:
            self.assertEqual(a[a.index("--extractor-args") + 1], "youtube:player_client=mweb")
        # Los 10 s, cortados como al montar y sin aceptar menos de 720p
        a = llamadas[2]
        f = a[a.index("-f") + 1]
        self.assertEqual(f, "bv*[height>=720][height<=1080][vcodec^=avc1]+ba[ext=m4a]/bv*[height>=720][height<=1080]+ba")
        self.assertTrue(all("height>=720" in x for x in f.split("/")))
        self.assertEqual(a[a.index("--download-sections") + 1], "*00:00:30-00:00:40")
        self.assertIn("--force-keyframes-at-cuts", a)

    def test_medir_mweb_sin_calidad(self):
        from shorts import fuente
        ex = fuente.FalloFuente("ERROR: [youtube] abcdefghijk: Requested format is not available. https://rr1.googlevideo.com/x?ip=1.2.3.4")
        ok, lineas, _, _ = self._medir(self.TABLA_360, ex)
        self.assertTrue(ok)                                  # (es una medida: no tumba la prueba)
        self.assertEqual(lineas[2], "⚠️ mweb con token: máx 360p (avc1: sí, hasta 360p)")
        self.assertTrue(lineas[3].startswith("⚠️ mweb con token: no baja 10 s a 720p o más (ERROR: [youtube]"))
        self.assertIn("Requested format is not available", lineas[3])
        for x in ("abcdefghijk", "1.2.3.4", "https://", "127.0.0.1", "TOK"):
            self.assertNotIn(x, " ".join(lineas))
        # Aunque yt-dlp diga que sí, manda lo que mide ffprobe
        _, lineas, _, _ = self._medir(self.TABLA_1080, True, probe=("h264", 360))
        self.assertEqual(lineas[3], "⚠️ mweb con token: no vale para un Short (h264, 360p)")
        _, lineas, _, _ = self._medir("", False)
        self.assertEqual(lineas[2:4], ["⚠️ mweb con token: ningún formato de vídeo",
                                       "⚠️ mweb con token: no vale para un Short (yt-dlp no dejó ningún vídeo)"])

    def test_medir_mweb_sin_token_o_bloqueado(self):
        from shorts import fuente
        ex = fuente.FalloFuente("ERROR: [youtube] abcdefghijk: Sign in to confirm you're not a bot")
        ok, lineas, _, _ = self._medir(ex, ex, tokens=0)
        self.assertTrue(ok)
        self.assertIn("⚠️ mweb SIN token: no da la lista de formatos", lineas[2])
        self.assertIn("not a bot", lineas[2])
        self.assertIn("⚠️ mweb SIN token: no baja 10 s", lineas[3])
        self.assertEqual(lineas[4], "PO tokens en total: pedidos 3, obtenidos 0")

    def test_sin_video_no_se_mide(self):
        ok, lineas, llamadas, _ = self._medir(self.TABLA_1080, True, video="")
        self.assertEqual((ok, len(lineas), len(llamadas)), (True, 2, 1))

    @unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "sin ffmpeg")
    def test_codec_y_alto_con_un_video_de_verdad(self):
        import subprocess
        from shorts import fuente
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d, ignore_errors=True)
        ruta = os.path.join(d, "v.mp4")
        subprocess.run(["ffmpeg", "-loglevel", "error", "-f", "lavfi", "-i", "color=c=red:s=1280x720:d=0.2", "-c:v", "libx264",
                        ruta], check=True)
        self.assertEqual(fuente._codec_y_alto(ruta), ("h264", 720))
        with open(ruta, "w") as f:
            f.write("esto no es un vídeo")
        self.assertEqual(fuente._codec_y_alto(ruta), ("", 0))



class TestAvisoFalloEInstalar(unittest.TestCase):
    def test_aviso_distingue_la_instalacion(self):
        from shorts import ordenes
        with mock.patch.dict(os.environ, {"VOD": "e2QwCWMDXDg", "INSTALAR": "failure"}):
            t = ordenes.aviso_fallo("largo", registro=lambda x: None)
        self.assertIn("https://youtu.be/e2QwCWMDXDg", t)
        self.assertIn("GitHub no pudo instalar ffmpeg", t)
        self.assertNotIn("fallo inesperado", t)
        with mock.patch.dict(os.environ, {"VOD": "e2QwCWMDXDg", "INSTALAR": "success"}):
            self.assertIn("(fallo inesperado)", ordenes.aviso_fallo("largo", registro=lambda x: None))
        with mock.patch.dict(os.environ, {"VOD": "123", "INSTALAR": "failure"}):
            t = ordenes.aviso_fallo("directo", registro=lambda x: None)
        self.assertIn("del directo que pediste", t)
        self.assertIn("/directo", t)
        with mock.patch.dict(os.environ, {"VOD": "<b>x';rm", "INSTALAR": ""}):
            self.assertIn("youtu.be/bxrm ", ordenes.aviso_fallo("largo", registro=lambda x: None))

    def test_instalar_quita_microsoft_y_no_se_para_por_update(self):
        raiz = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        with open(os.path.join(raiz, "herramientas", "instalar.sh"), encoding="utf-8") as f:
            sh = f.read()
        self.assertIn('grep -q "packages.microsoft.com"', sh)
        self.assertLess(sh.index("packages.microsoft.com"), sh.index("apt-get update"))
        self.assertNotRegex(sh, r"apt-get update[^\n]*&&")              # (un update con errores no impide instalar)
        self.assertIn("bgutil-ytdlp-pot-provider==2.0.2", sh)


    def test_la_medida_va_antes_que_las_demas_pruebas_del_proxy(self):
        import yaml
        pasos = yaml.safe_load(_leer_repo(".github", "workflows", "shorts.yml"))["jobs"]["proxy"]["steps"]
        nombres = [p.get("name", "") for p in pasos]
        i = next(k for k, p in enumerate(pasos) if "comprobar_pot" in str(p.get("run")))
        self.assertEqual(nombres[i - 2:i], ["Buscar el proxy", "Instalar ffmpeg y yt-dlp"])
        for k, p in enumerate(pasos):                            # (antes, nadie le pide nada a YouTube)
            if "youtube.com" in str(p.get("run")):
                self.assertGreater(k, i)
        for p in pasos[i + 1:i + 3]:                             # (y si falla, las demás se hacen igual)
            self.assertIn("!cancelled()", p["if"])



class TestDiagnosticoSinVods(unittest.TestCase):
    def test_twitch_sin_vods_avisa_y_no_tumba(self):
        real = principal._probar
        pruebas = {}
        with mock.patch.object(principal, "_probar", lambda n, f: pruebas.setdefault(n, f) and True):
            principal.diagnostico(copy.deepcopy(CONF))
        nombres = [n for n in pruebas if n.startswith("Twitch")]
        self.assertIn("Twitch (lectura del VOD)", nombres)
        self.assertIn("Twitch (chat del VOD)", nombres)
        lista = next(n for n in nombres if "lectura" not in n and "chat" not in n)
        impresas = []
        with mock.patch.object(twitch, "canal", lambda *a, **k: {"vods": [], "en_directo": False}), \
                mock.patch.object(twitch, "urls_hls", lambda *a: self.fail("no debía leer ningún VOD")), \
                mock.patch.object(twitch, "chat_vod", lambda *a, **k: self.fail("no debía leer ningún chat")), \
                mock.patch("builtins.print", lambda *a, **k: impresas.append(" ".join(map(str, a)))):
            self.assertTrue(real(lista, pruebas[lista]))
            self.assertTrue(real("Twitch (lectura del VOD)", pruebas["Twitch (lectura del VOD)"]))
            self.assertTrue(real("Twitch (chat del VOD)", pruebas["Twitch (chat del VOD)"]))
        avisos = [x for x in impresas if x.startswith("⚠️ Twitch")]
        self.assertEqual(len(avisos), 2)
        self.assertTrue(all("sin VODs ahora mismo" in x for x in avisos))
        self.assertFalse(any(x.startswith("❌") for x in impresas))



# --- Mejoras del 22-dic (seguridad, aislamiento y estabilidad) ---------------------------------

RAIZ = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _leer_repo(*partes):
    with open(os.path.join(RAIZ, *partes), encoding="utf-8-sig") as f:
        return f.read()


class TestMejoras22Dic(ConRed):
    def test_vistos_en_orden_y_ventana_de_50(self):
        from shorts import largos
        self.assertEqual(largos._apuntar_vistos(["a", "b", "c"], ["b", "d", "d"]), ["a", "c", "b", "d"])
        self.assertEqual(largos._apuntar_vistos([str(i) for i in range(200)], ["nuevo"])[-1], "nuevo")
        self.assertEqual(len(largos._apuntar_vistos([str(i) for i in range(200)], ["nuevo"])), 200)
        pedidas = []
        e = {"vods": {}, "principal": {"vistos": ["viejo"], "desde": "2026-12-01T00:00:00Z"}}
        nuevo = {"id": "abcdefghijk", "privacidad": "public", "segundos": 600, "titulo": "Nuevo",
                 "publicado": "2026-12-21T18:00:00Z", "emision": "none"}
        with mock.patch.object(youtube, "listar_subidas", lambda t, n=20: pedidas.append(n) or [nuevo]), \
                mock.patch.object(largos.ordenes, "mandar", lambda *a, **k: True):
            self.assertEqual([x["id"] for x in largos.nuevos(e, CONF, token="t")], ["abcdefghijk"])
        self.assertEqual(pedidas, [50])
        self.assertEqual(e["principal"]["vistos"], ["viejo", "abcdefghijk"])

    def test_fallo_de_telegram_no_congela_los_videos_largos(self):
        ruta = os.path.join(tempfile.mkdtemp(), "estado.json")
        est.guardar(est.cargar(ruta), ruta)
        llamados = []

        def falla(offset):
            raise RuntimeError("getUpdates falló (502)")
        with mock.patch.object(principal.ordenes, "mensajes_nuevos", falla), \
                mock.patch.object(principal, "_videos_largos", lambda e, conf=None: llamados.append(1)), \
                mock.patch.object(principal.ordenes, "mandar", lambda *a, **k: True), \
                mock.patch.object(principal, "salida_github", lambda *a: None), \
                mock.patch.dict(os.environ, {"TELEGRAM_ORDENES_TOKEN": "t", "TELEGRAM_CHAT_ID": "-100"}):
            principal.leer_ordenes({}, ruta)
        self.assertEqual(llamados, [1])

    def test_lanzar_largo_avisa_al_segundo_fallo(self):
        e = est.cargar(os.path.join(tempfile.mkdtemp(), "estado.json"))
        mandados = []
        video = {"id": "abcdefghijk", "titulo": "Truco", "segundos": 600}
        with mock.patch.object(principal, "lanzar_directo", lambda *a, **k: False), \
                mock.patch.object(principal.ordenes, "mandar", lambda t, **k: mandados.append(t) or True):
            self.assertFalse(principal._lanzar_largo(e, video, "aviso"))
            self.assertEqual(mandados, [])
            self.assertFalse(principal._lanzar_largo(e, video, "aviso"))
            self.assertEqual(len(mandados), 1)
            self.assertIn("2 intentos", mandados[0])
            self.assertFalse(principal._lanzar_largo(e, video, "aviso"))
        self.assertEqual(len(mandados), 1)                 # (una sola vez)

    def test_ideas_que_no_llegaron_se_reenvian(self):
        from shorts import largos
        e = {"vods": {largos.PREFIJO + "abcdefghijk": {"titulo": "Truco", "aviso_pendiente": True, "ideas": [
            {"n": 101, "titulo": "Uno", "trozos": [[10, 40]], "inicio": 10, "fin": 40}]}}}
        resultados = [False, True]
        with mock.patch.object(largos.ordenes, "mandar", lambda t, **k: resultados.pop(0)):
            self.assertFalse(largos.reenviar_avisos(e))
            self.assertTrue(e["vods"][largos.PREFIJO + "abcdefghijk"]["aviso_pendiente"])
            self.assertTrue(largos.reenviar_avisos(e))
        self.assertNotIn("aviso_pendiente", e["vods"][largos.PREFIJO + "abcdefghijk"])

    def test_tiktok_avisa_en_el_primer_fallo(self):
        from shorts import tiktok
        idea, mandados = {"n": 7, "titulo": "Truco"}, []
        with mock.patch.object(tiktok.ordenes, "mandar", lambda t, **k: mandados.append(t) or True):
            tiktok.apuntar(idea, False)
            self.assertEqual(len(mandados), 1)
            self.assertIn("30 min", mandados[0])
            tiktok.apuntar(idea, False)
            self.assertEqual(len(mandados), 1)
            tiktok.apuntar(idea, False)
        self.assertEqual(len(mandados), 2)
        self.assertEqual(idea["tiktok"], "fallo")

    def test_telegram_solo_con_el_bot_de_ordenes(self):
        from shorts import ordenes
        self.rutas["api.telegram.org"] = resp(200, {"ok": True})
        with mock.patch.dict(os.environ, {"TELEGRAM_TOKEN": "moderacion", "TELEGRAM_ORDENES_TOKEN": "",
                                          "TELEGRAM_CHAT_ID": "-100"}):
            self.assertFalse(ordenes.mandar("hola"))
            ordenes._api("getMe")
        self.assertFalse(any("moderacion" in u for _, u, _ in self.peticiones))
        self.assertNotIn("secrets.TELEGRAM_TOKEN", _leer_repo(".github", "workflows", "shorts.yml"))

    def test_vincular_solo_si_se_habilita(self):
        from shorts import ordenes
        llamadas = []

        def api(metodo, datos=None, timeout=30, token=None):
            llamadas.append((metodo, datos))
            if metodo == "getUpdates":
                return resp(200, {"ok": True, "result": [{"update_id": 1, "message": {
                    "chat": {"id": 555, "type": "supergroup"}, "from": {"id": 2}, "text": "/vincular"}}]})
            return resp(200, {"ok": True, "result": []})
        for valor, espera in (("", False), ("1", True)):
            llamadas.clear()
            with mock.patch.object(ordenes, "_api", api), mock.patch.dict(os.environ, {
                    "TELEGRAM_ORDENES_TOKEN": "t", "TELEGRAM_CHAT_ID": "-100", "HABILITAR_VINCULAR": valor}):
                ordenes.mensajes_nuevos(0)
            self.assertEqual(any(m == "sendMessage" and d["chat_id"] == "555" for m, d in llamadas), espera)

    def test_workflow_endurecido(self):
        wf = _leer_repo(".github", "workflows", "shorts.yml")
        accion = _leer_repo(".github", "actions", "yt-proxy", "action.yml")
        self.assertEqual(wf.count("uses: ./.github/actions/yt-proxy"), 5)
        self.assertNotIn("omv-yt-proxy 2>/dev/null | head -1)\n          if [ -z \"$IP\" ]; then echo \"sin proxy", wf)
        for x in ("::add-mask::$IP", "for i in 1 2 3 4", "sleep 6", ":4416/ping", "YT_POT_URL", "tag:github"):
            self.assertIn(x, accion)
        self.assertIn('--momento="$MOMENTO" --solo="$SOLO"', wf)
        mirar = wf.split("\n  mirar:")[1].split("\n  procesar:")[0]
        self.assertIn("contents: read", mirar)
        self.assertNotIn("contents: write", mirar)
        self.assertNotIn("estado.sh guardar", mirar)
        proxy = wf.split("\n  proxy:")[1].split("\n  diagnostico:")[0]
        self.assertLess(proxy.index("packages.microsoft.com"), proxy.index("apt-get install -y -qq ffmpeg"))
        self.assertIn("sudo apt-get update", proxy)

    def test_sin_urls_tapa_ipv6(self):
        t = red.sin_urls("fallo desde 2001:db8:85a3::8a2e:370:7334 y addr:fe80:0:0:0:1:2:3:4, a las 01:23:45 en x.py:12:")
        self.assertNotIn("2001:db8", t)
        self.assertNotIn("fe80", t)
        self.assertIn("01:23:45", t)
        self.assertIn("x.py:12:", t)

    def test_diagnostico_sin_direcciones_ni_nombre_del_grupo(self):
        impresas = []
        with mock.patch("builtins.print", lambda *a, **k: impresas.append(" ".join(map(str, a)))):
            principal._probar("x", lambda: (_ for _ in ()).throw(RuntimeError("falló http://100.64.1.2:8888/a")))
        self.assertNotIn("100.64.1.2", impresas[0])
        pruebas = {}
        with mock.patch.object(principal, "_probar", lambda n, f: pruebas.setdefault(n, f) and True), \
                mock.patch.dict(os.environ, {"TELEGRAM_CHAT_ID": "-100"}):
            principal.diagnostico(copy.deepcopy(CONF))
        self.rutas["getMe"] = resp(200, {"ok": True, "result": {"username": "bot"}})
        self.rutas["getWebhookInfo"] = resp(200, {"ok": True, "result": {"url": ""}})
        self.rutas["getChat"] = resp(200, {"ok": True, "result": {"title": "Grupo secreto", "type": "supergroup"}})
        with mock.patch.dict(os.environ, {"TELEGRAM_ORDENES_TOKEN": "t", "TELEGRAM_CHAT_ID": "-100"}):
            texto = pruebas["Telegram (órdenes)"]()
        self.assertNotIn("Grupo secreto", texto)
        self.assertIn("supergroup", texto)

    def test_vision_503_enfria_y_tapa_direcciones(self):
        from shorts import vision
        self.rutas["generativelanguage"] = resp(503, "saturado, mira http://100.64.1.2:4416/x")
        registro = []
        with mock.patch.object(vision, "PERMITE_GOOGLE", {"g"}), mock.patch.object(vision, "SEPARACION", {}):
            vision._probar_modelos([("g", "https://generativelanguage.googleapis.com/v1beta/openai/chat/completions",
                                     "k", "gemini-x", None)], "hola", set(), set(), 60, False, registro.append)
        self.assertGreater(ia.GOOGLE["enfria"].get("gemini-x", 0), __import__("time").time() + 80)
        self.assertFalse(any("100.64.1.2" in x for x in registro))

    def test_texto_503_de_google_enfria_85_s(self):
        self.rutas["generativelanguage"] = resp(503, {"error": "overloaded"})
        conf = copy.deepcopy(CONF)
        conf["ia"]["proveedores"] = [{"nombre": "g", "url": "https://generativelanguage.googleapis.com/v1beta/openai",
                                      "key_env": "GEMINI_API_KEY", "modelo": "gemini-y", "permitir_google": True}]
        with mock.patch.dict(os.environ, {"GEMINI_API_KEY": "k"}):
            with self.assertRaises(ia.FalloIA):
                ia.pedir(conf, "s", "c", {})
        self.assertGreater(ia.GOOGLE["enfria"].get("gemini-y", 0), __import__("time").time() + 80)

    def test_mandar_video_sin_token_en_argv_y_sin_carpeta_de_mas(self):
        from shorts import ordenes
        archivo = os.path.join(tempfile.mkdtemp(), "v.mp4")
        open(archivo, "wb").write(b"x")
        llamadas = []

        class P:
            stdout, stderr, returncode = "200", "", 0
        with mock.patch("subprocess.run", lambda c, **k: llamadas.append((c, k)) or P()), \
                mock.patch("tempfile.mkdtemp", lambda *a, **k: self.fail("no debía crear carpeta")), \
                mock.patch.dict(os.environ, {"TELEGRAM_ORDENES_TOKEN": "123:SECRETO", "TELEGRAM_CHAT_ID": "-100"}):
            self.assertTrue(ordenes.mandar_video(archivo, "hola", ligero=False))
        cmd, k = llamadas[-1]
        self.assertFalse(any("SECRETO" in x for x in cmd))
        self.assertIn("--config", cmd)
        self.assertIn("SECRETO", k["input"])

    def test_estado_sh_sin_token_en_la_config_y_sube_lo_pendiente(self):
        import subprocess
        d = tempfile.mkdtemp()
        remoto = os.path.join(d, "remoto.git")
        subprocess.run(["git", "init", "-q", "--bare", "-b", "estado", remoto], check=True)
        trabajo = os.path.join(d, "t")
        os.makedirs(trabajo)
        shutil.copytree(os.path.join(RAIZ, "herramientas"), os.path.join(trabajo, "herramientas"))
        env = dict(os.environ, ESTADO_REMOTO=remoto, GH_TOKEN="ghs_SECRETO123", GIT_AUTHOR_NAME="x",
                   GIT_COMMITTER_NAME="x", GIT_AUTHOR_EMAIL="x@x", GIT_COMMITTER_EMAIL="x@x")

        def sh(*a):
            return subprocess.run(["bash", "herramientas/estado.sh", *a], cwd=trabajo, env=env,
                                  capture_output=True, text=True)
        self.assertEqual(sh("traer").returncode, 0)
        with open(os.path.join(trabajo, "_estado", "estado.json"), "w") as f:
            json.dump({"a": 1}, f)
        self.assertEqual(sh("guardar").returncode, 0, )
        estado_sh = _leer_repo("herramientas", "estado.sh")
        self.assertIn('GIT_CONFIG_VALUE_0=""', estado_sh)    # (borra la cabecera de actions/checkout: no dos)
        config = open(os.path.join(trabajo, "_estado", ".git", "config")).read()
        self.assertNotIn("SECRETO", config)
        self.assertNotIn("x-access-token", config)
        # Un commit local que no llegó a subirse: el siguiente «guardar» lo sube aunque no haya cambios
        with open(os.path.join(trabajo, "_estado", "estado.json"), "w") as f:
            json.dump({"a": 2}, f)
        subprocess.run(["git", "-C", os.path.join(trabajo, "_estado"), "commit", "-qam", "estado"], check=True, env=env)
        self.assertEqual(sh("guardar").returncode, 0)
        ultimo = subprocess.run(["git", "--git-dir", remoto, "show", "estado:estado.json"], capture_output=True,
                                text=True).stdout
        self.assertEqual(json.loads(ultimo), {"a": 2})
        shutil.rmtree(d, ignore_errors=True)

    def test_autorizar_principal_por_id_y_portapapeles(self):
        ps = _leer_repo("herramientas", "autorizar_youtube.ps1")
        self.assertIn("$canalEsperado = 'UC6efY3r4Oiy0ns4ZEAVw4_A'", ps)
        self.assertNotIn("-like '*Cacharrear*'", ps)
        self.assertIn("Set-Clipboard -Value ' '", ps)

    def test_ids_validados(self):
        from shorts import fuente, largos
        self.assertTrue(youtube._es_de_google("https://www.googleapis.com/upload/youtube/v3/videos?upload_id=1"))
        self.assertTrue(youtube._es_de_google("https://youtube.googleapis.com/x"))
        for mal in ("https://evil.com/x", "http://www.googleapis.com/x", "https://googleapis.com.evil.com/x",
                    "https://evil.com/?h=.googleapis.com", "https://www.googleapis.com@evil.com/x"):
            self.assertFalse(youtube._es_de_google(mal), mal)
        self.assertIsNone(youtube.directo_por_id("t", "abc&part=x"))
        self.assertIsNone(largos.info_video("t", "../../x"))
        self.rutas["youtube/v3/videos"] = resp(200, {"items": []})
        youtube.estadisticas("t", ["abcdefghijk", "x&y=1", "abcdefghij"])
        self.assertTrue(all("x&y" not in u and "abcdefghij," not in u for _, u, _ in self.peticiones))
        with self.assertRaises(fuente.FalloFuente):
            fuente.espejo("--exec=rm", 0.0, tempfile.mkdtemp())

    def test_ytdlp_url_tras_guiones_y_puente_estricto(self):
        import urllib.error
        import urllib.request
        from shorts import fuente
        cmds = []

        class P:
            returncode, stdout, stderr = 0, "", ""
        with mock.patch.object(fuente.shutil, "which", lambda x: "/usr/bin/" + x), \
                mock.patch.object(fuente.subprocess, "run", lambda c, **k: cmds.append(c) or P()), \
                mock.patch.dict(os.environ, {"YT_PROXY": "http://100.1.2.3:8888", "YT_POT_URL": ""}):
            fuente._ytdlp(["-f", "b", "https://www.youtube.com/watch?v=abcdefghijk"], timeout=10)
        self.assertEqual(cmds[0][-2:], ["--", "https://www.youtube.com/watch?v=abcdefghijk"])
        op = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with fuente._puente_pot("http://127.0.0.1:9", {}) as local:
            with self.assertRaises(urllib.error.HTTPError) as c1:
                op.open(local + "/otra_cosa", timeout=10)
            import http.client
            con = http.client.HTTPConnection("127.0.0.1", int(local.rsplit(":", 1)[1]), timeout=10)
            con.putrequest("POST", "/get_pot")
            con.putheader("Content-Length", str(1024 * 1024 + 1))   # (anuncia más de 1 MB: ni lo lee)
            con.endheaders()
            codigo = con.getresponse().status
            con.close()
        self.assertEqual((c1.exception.code, codigo), (404, 413))

    def test_twitch_ids_solo_cifras_ascii(self):
        import re as _re
        fuente_tw = _leer_repo("shorts", "twitch.py")
        self.assertNotIn(".isdigit()", fuente_tw)
        self.assertIsNone(_re.fullmatch(r"[0-9]+", "١٢٣"))
        with self.assertRaises(twitch.FalloTwitch):
            twitch.urls_hls("١٢٣")

    def test_subtitulos_sin_espera_tras_el_ultimo_intento(self):
        from shorts import fuente, largos
        dormidos = []
        with mock.patch.object(fuente, "_ytdlp", lambda *a, **k: None), mock.patch("time.sleep", dormidos.append):
            self.assertEqual(largos.subtitulos_del_video("abcdefghijk", tempfile.mkdtemp(), lambda *a: None,
                                                         intentos=2), [])
        self.assertEqual(dormidos, [30])

    def test_tiktok_borra_su_carpeta(self):
        from shorts import tiktok
        grande = os.path.join(tempfile.mkdtemp(), "v.mp4")
        open(grande, "wb").write(b"x" * 3000)
        creadas = []
        real = tempfile.mkdtemp

        def mk(*a, **k):
            creadas.append(real(*a, **k))
            return creadas[-1]

        def ffmpeg(c, **k):
            open(c[-1], "wb").write(b"y" * 5000)        # (no baja del tope)
        with mock.patch.object(tiktok.tempfile, "mkdtemp", mk), mock.patch.object(tiktok.subprocess, "run", ffmpeg), \
                mock.patch.object(tiktok, "_duracion", lambda r: 10.0):
            with self.assertRaises(RuntimeError):
                tiktok.para_telegram(grande, tope_mb=1 / 1024)
        self.assertFalse(os.path.exists(creadas[0]))

    def test_volumen_borra_su_carpeta(self):
        from shorts import senales
        creadas = []
        real = tempfile.mkdtemp

        def mk(*a, **k):
            creadas.append(real(*a, **k))
            return creadas[-1]

        class Lista:
            def escribir(self, *a):
                raise RuntimeError("roto")
        with mock.patch.object(senales.tempfile, "mkdtemp", mk), mock.patch.object(senales.hls, "cargar", lambda u: Lista()):
            with self.assertRaises(RuntimeError):
                senales.volumen("u", 100, lambda *a: None)
        self.assertFalse(os.path.exists(creadas[0]))


class TestIdiomasYSeguridad(unittest.TestCase):
    def setUp(self):
        from shorts import ordenes as _o
        self.o = _o
        self.dir = tempfile.mkdtemp()
        self.ruta = os.path.join(self.dir, "estado.json")
        est.guardar({"vods": {}, "telegram": {"offset": 10}}, self.ruta)

    def tearDown(self):
        shutil.rmtree(self.dir, ignore_errors=True)
        red.FALSO = None

    def test_interpretar_idiomas_variantes_y_alias(self):
        o = self.o
        self.assertEqual(o.interpretar("/idiomas https://youtu.be/AbCdEfGhIjK?si=xyz123"),
                         ("idiomas", ("AbCdEfGhIjK", "", False)))
        self.assertEqual(o.interpretar("/idiomas@mibot https://m.youtube.com/watch?v=AbCdEfGhIjK titulos"),
                         ("idiomas", ("AbCdEfGhIjK", "", True)))
        self.assertEqual(o.interpretar("/traducir https://www.youtube.com/shorts/AbCdEfGhIjK fr, zh-Hans títulos"),
                         ("idiomas", ("AbCdEfGhIjK", "fr,zh-Hans", True)))
        self.assertEqual(o.interpretar("/doblaje AbCdEfGhIjK pt-BR, es-419, hi"),
                         ("idiomas", ("AbCdEfGhIjK", "pt-BR,es-419,hi", False)))
        self.assertEqual(o.interpretar("/idiomas AbCdEfGhIjK solo_titulos hi, fr"),
                         ("idiomas", ("AbCdEfGhIjK", "hi,fr", True)))
        self.assertEqual(o.interpretar("/idiomas no-es-id"), ("idiomas_mal", None))
        self.assertEqual(o.interpretar("/idiomas AbCdEfGhIjK idioma_malo!"), ("idiomas_mal", None))
        self.assertEqual(o.interpretar("/idiomas"), ("idiomas_mal", None))

    def test_idiomas_despacho_204_dedup_y_cero_fugas(self):
        import io
        from contextlib import redirect_stdout, redirect_stderr
        o = self.o
        vid = "Secr3tVid01"
        url = f"https://youtu.be/{vid}?si=PRIVADO"
        llamadas, tg = [], []
        def falso(u, cab, datos, metodo):
            if "api.telegram.org" in u and u.endswith("/getUpdates"):
                return red.Resp(200, json.dumps({"ok": True, "result": [
                    {"update_id": 10, "channel_post": {"chat": {"id": -1001}, "text": f"/idiomas {url} fr, zh-Hans titulos"}},
                    {"update_id": 11, "channel_post": {"chat": {"id": -1001}, "text": f"/idiomas {url} fr,zh-Hans titulos"}},
                    {"update_id": 12, "channel_post": {"chat": {"id": -1001}, "text": "/idiomas malo"}},
                ]}).encode())
            if "/dispatches" in u:
                llamadas.append((u, cab, json.loads(datos.decode()), metodo))
                return red.Resp(204, b"")
            return red.Resp(200, b'{"ok":true}')
        red.FALSO = falso
        out, err = io.StringIO(), io.StringIO()
        env = {"TELEGRAM_ORDENES_TOKEN": "tok", "TELEGRAM_CHAT_ID": "-1001",
               "IDIOMAS_DISPATCH_TOKEN": "pat_secreto", "GITHUB_ACTIONS": ""}
        with mock.patch.dict(os.environ, env, clear=False), \
                mock.patch.object(o, "mandar", tg.append), \
                mock.patch.object(principal, "_subidas_youtube", lambda **k: None), \
                mock.patch.object(principal, "_videos_largos", lambda *a: None), \
                mock.patch.object(principal, "_rendimiento_semanal", lambda *a: None), \
                redirect_stdout(out), redirect_stderr(err):
            principal.leer_ordenes(CONF, self.ruta)
        self.assertEqual(len(llamadas), 1)
        u, cab, payload, metodo = llamadas[0]
        self.assertEqual(metodo, "POST")
        self.assertIn("/repos/cacharrearconjuan/cacharrear-idiomas/actions/workflows/idiomas.yml/dispatches", u)
        self.assertEqual(cab.get("Authorization"), "Bearer pat_secreto")
        self.assertEqual(cab.get("Accept"), "application/vnd.github+json")
        self.assertEqual(cab.get("X-GitHub-Api-Version"), "2022-11-28")
        self.assertEqual(payload, {"ref": "main", "inputs": {
            "modo": "procesar", "video": vid, "idiomas": "fr,zh-Hans", "solo_titulos": True}})
        with open(self.ruta, encoding="utf-8") as f:
            estado_txt = f.read()
        self.assertNotIn(vid, estado_txt)
        self.assertNotIn("youtu.be", estado_txt)
        self.assertNotIn("_pedidos_idiomas", estado_txt)
        self.assertNotIn(vid, out.getvalue())
        self.assertNotIn(vid, err.getvalue())
        self.assertNotIn("youtu.be", out.getvalue())
        self.assertNotIn("pat_secreto", out.getvalue())
        self.assertIn("Orden /idiomas despachada", out.getvalue())
        self.assertEqual(est.cargar(self.ruta)["telegram"]["offset"], 13)
        self.assertTrue(any("Uso: /idiomas" in m for m in tg))
        self.assertTrue(any("en marcha" in m for m in tg))

    def test_idiomas_sin_token_y_error_401_403_avanzan_offset(self):
        import io
        from contextlib import redirect_stdout
        o = self.o
        vid = "Secr3tVid02"
        tg = []
        # 1) Token vacío o solo espacios
        for tok in ("", "   \n  "):
            tg.clear()
            out = io.StringIO()
            with mock.patch.dict(os.environ, {"IDIOMAS_DISPATCH_TOKEN": tok, "GITHUB_ACTIONS": ""}, clear=False), \
                    mock.patch.object(o, "mandar", tg.append), redirect_stdout(out):
                self.assertFalse(principal.lanzar_idiomas(vid))
            self.assertIn("Falta el secreto IDIOMAS_DISPATCH_TOKEN", tg[-1])
            self.assertNotIn(vid, out.getvalue())
        # 2) HTTP 403 dentro de leer_ordenes avanza offset y avisa limpio
        def falso(u, cab, datos, metodo):
            if u.endswith("/getUpdates"):
                return red.Resp(200, json.dumps({"ok": True, "result": [
                    {"update_id": 20, "channel_post": {"chat": {"id": -1001}, "text": f"/idiomas {vid}"}},
                ]}).encode())
            if "/dispatches" in u:
                return red.Resp(403, b'{"message":"Resource not accessible"}')
            return red.Resp(200, b'{"ok":true}')
        red.FALSO = falso
        tg.clear()
        out = io.StringIO()
        with mock.patch.dict(os.environ, {"TELEGRAM_ORDENES_TOKEN": "tok", "TELEGRAM_CHAT_ID": "-1001",
                                          "IDIOMAS_DISPATCH_TOKEN": "pat_mal", "GITHUB_ACTIONS": ""}, clear=False), \
                mock.patch.object(o, "mandar", tg.append), \
                mock.patch.object(principal, "_subidas_youtube", lambda **k: None), \
                mock.patch.object(principal, "_videos_largos", lambda *a: None), \
                mock.patch.object(principal, "_rendimiento_semanal", lambda *a: None), \
                redirect_stdout(out):
            principal.leer_ordenes(CONF, self.ruta)
        self.assertEqual(est.cargar(self.ruta)["telegram"]["offset"], 21)
        self.assertTrue(any("Actions: Read and write" in m for m in tg))
        self.assertNotIn(vid, out.getvalue())
        self.assertNotIn("pat_mal", out.getvalue())

    def test_lanzar_idiomas_sin_redirecciones_y_mascara_en_actions(self):
        import io
        from contextlib import redirect_stdout
        o = self.o
        vid = "Secr3tVid03"
        kwargs_vistos = {}
        def pedir_espia(url, **kw):
            kwargs_vistos.update(kw)
            return red.Resp(204, b"")
        out = io.StringIO()
        with mock.patch.dict(os.environ, {"IDIOMAS_DISPATCH_TOKEN": "pat_ok", "GITHUB_ACTIONS": "true"}, clear=False), \
                mock.patch.object(red, "pedir", pedir_espia), \
                mock.patch.object(o, "mandar", lambda *_: True), \
                redirect_stdout(out):
            self.assertTrue(principal.lanzar_idiomas(vid))
        self.assertIs(kwargs_vistos.get("seguir_redirecciones"), False)
        self.assertIn(f"::add-mask::{vid}", out.getvalue())

    def test_mensajes_nuevos_filtra_bot_normal_pero_acepta_admin_anonimo(self):
        o = self.o
        def falso(u, cab, datos, metodo):
            if u.endswith("/getChatAdministrators"):
                return red.Resp(200, json.dumps({"ok": True, "result": [{"user": {"id": 42}}]}).encode())
            return red.Resp(200, json.dumps({"ok": True, "result": [
                {"update_id": 1, "message": {"chat": {"id": -1001}, "from": {"id": 99, "is_bot": True}, "text": "/cola"}},
                {"update_id": 2, "message": {"chat": {"id": -1001}, "sender_chat": {"id": -1001},
                                             "from": {"id": 1087968824, "is_bot": True}, "text": "/ideas"}},
                {"update_id": 3, "message": {"chat": {"id": -1001}, "from": {"id": 42, "is_bot": False}, "text": "/cola"}},
            ]}).encode())
        red.FALSO = falso
        with mock.patch.dict(os.environ, {"TELEGRAM_ORDENES_TOKEN": "tok", "TELEGRAM_CHAT_ID": "-1001"}):
            textos, sig = o.mensajes_nuevos(0)
        self.assertEqual(textos, ["/ideas", "/cola"])
        self.assertEqual(sig, 4)

    def test_mensajes_nuevos_sanitiza_urls_en_error(self):
        o = self.o
        red.FALSO = lambda *a: red.Resp(500, b"https://api.telegram.org/bot123456:ABC_def/getUpdates?key=SECRET")
        with mock.patch.dict(os.environ, {"TELEGRAM_ORDENES_TOKEN": "tok", "TELEGRAM_CHAT_ID": "-1001"}):
            with self.assertRaises(RuntimeError) as ctx:
                o.mensajes_nuevos(0)
        self.assertNotIn("123456:ABC_def", str(ctx.exception))
        self.assertNotIn("SECRET", str(ctx.exception))

    def test_red_max_bytes_gzip_y_sin_urls(self):
        import gzip
        # sin_urls redacta /bot<token> y ?key= sin comerse comillas
        s = red.sin_urls('err api.telegram.org/bot12345:AbC-dE_1/send?key=XYZ99&x=1 "ok"')
        self.assertIn("/bot<token>", s)
        self.assertNotIn("12345:AbC-dE_1", s)
        self.assertIn("?key=<key>&x=1", s)
        self.assertIn('"ok"', s)
        self.assertNotIn("XYZ99", s)
        # descompresión gzip acotada, corrupta y vacía
        self.assertEqual(red._descomprimir_gzip(b"", 100), (b"", ""))
        ok_gz = gzip.compress(b"hola")
        self.assertEqual(red._descomprimir_gzip(ok_gz, 100), (b"hola", ""))
        bomba = gzip.compress(b"a" * 500)
        self.assertEqual(red._descomprimir_gzip(bomba, 100)[1], "respuesta demasiado grande")
        self.assertIn("gzip inválido", red._descomprimir_gzip(b"no-es-gzip", 100)[1])
        # _leer_con_tope
        class FakeStream:
            def __init__(self, d):
                self.d = d
            def read(self, n=-1):
                return self.d[:n] if n >= 0 else self.d
        self.assertEqual(red._leer_con_tope(FakeStream(b"12345"), 5), (b"12345", False))
        self.assertEqual(red._leer_con_tope(FakeStream(b"123456"), 5), (b"", True))

    def test_ia_parser_429_retry_delay_y_limit_0(self):
        from shorts import ia
        p = {"nombre": "gemini-lite", "modelo": "gemini-3.5-flash-lite", "url": "https://x/v1", "key_env": "K"}
        with mock.patch.dict(os.environ, {"K": "tok"}):
            red.FALSO = lambda *a: red.Resp(429, b'{"error":{"retryDelay":"37s"}}')
            with self.assertRaises(ia.FalloIA) as c1:
                ia._llamar(p, "s", "u")
            self.assertEqual(c1.exception.espera, "37")
            self.assertNotIn("del día", str(c1.exception))
            red.FALSO = lambda *a: red.Resp(429, b'Please try again in 21.5s')
            with self.assertRaises(ia.FalloIA) as c2:
                ia._llamar(p, "s", "u")
            self.assertEqual(c2.exception.espera, "21.5")
            red.FALSO = lambda *a: red.Resp(429, b'{"quota_limit_value": "0"}')
            with self.assertRaises(ia.FalloIA) as c3:
                ia._llamar(p, "s", "u")
            self.assertIn("cupo del día", str(c3.exception))

    def test_largos_trabajo_id_bloquea_otro_y_permite_propio(self):
        from shorts import largos
        o = self.o
        vid = "TrabIdTest1"
        est.guardar({"vods": {largos.PREFIJO + vid: {
            "youtube_largo": vid, "titulo": "T", "segundos": 600,
            "estado": "procesando", "trabajo_id": "otro-1", "actualizado": est.iso(est.ahora())}}}, self.ruta)
        log = []
        # Otro worker activo → se retira sin tocar nada
        res = largos.procesar(CONF, self.ruta, vid, self.dir, registro=log.append, trabajo_id="mio-1")
        self.assertIsNone(res)
        self.assertTrue(any("ya está en marcha" in x for x in log))
        self.assertEqual(est.cargar(self.ruta)["vods"][largos.PREFIJO + vid]["trabajo_id"], "otro-1")
        # Propia reserva → NO se auto-aborta y avanza hasta comprobar proxy
        with mock.patch("shorts.fuente.proxy", lambda: ""), mock.patch.object(o, "mandar", lambda *_: True):
            res2 = largos.procesar(CONF, self.ruta, vid, self.dir, registro=log.append, trabajo_id="otro-1")
        self.assertIsNotNone(res2)
        self.assertEqual(res2["estado"], "esperando")
        self.assertNotIn("trabajo_id", est.cargar(self.ruta)["vods"][largos.PREFIJO + vid])


class TestOcultosDiscretoYLogs(unittest.TestCase):
    """Modo discreto para vídeos largos en Oculto (unlisted) y saneo de errores con red.sin_urls()."""

    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.ruta = os.path.join(self.dir, "estado.json")
        est.guardar({"vods": {}}, self.ruta)
        self.env = {
            "YT_CLIENT_ID": "cid", "YT_CLIENT_SECRET": "secreto-super-prueba-123",
            "YT_REFRESH_TOKEN_PRINCIPAL": "rt", "TELEGRAM_ORDENES_TOKEN": "tok",
            "TELEGRAM_CHAT_ID": "-100", "GITHUB_ACTIONS": "true",
            "GH_TOKEN": "ght", "GITHUB_REPOSITORY": "cacharrearconjuan/directo-a-shorts",
        }

    def tearDown(self):
        shutil.rmtree(self.dir, ignore_errors=True)

    def test_sin_urls_en_errores_de_largos(self):
        from shorts import largos, fuente
        logs = []
        err_url = "ERROR: fallo en https://rr1---sn.googlevideo.com/videoplayback?ip=1.2.3.4&expire=999"
        with mock.patch.object(fuente, "espejo", side_effect=fuente.FalloFuente(err_url)):
            self.assertIsNone(largos.bajar_para_mirar("abcdefghijk", self.dir, registro=logs.append))
        self.assertTrue(logs)
        self.assertNotIn("videoplayback", logs[0])
        self.assertNotIn("1.2.3.4", logs[0])

        logs.clear()
        with mock.patch.object(fuente, "_ytdlp", side_effect=fuente.FalloFuente("Premieres in 2 hours https://x.y/a?k=1")):
            with self.assertRaises(largos.AunNoSale) as ctx:
                largos.subtitulos_del_video("abcdefghijk", self.dir, registro=logs.append, intentos=1)
        self.assertNotIn("?k=1", str(ctx.exception))

        logs.clear()
        with mock.patch.object(fuente, "_ytdlp", side_effect=fuente.FalloFuente(err_url)):
            self.assertEqual(largos.subtitulos_del_video("abcdefghijk", self.dir, registro=logs.append, intentos=1), [])
        self.assertTrue(logs)
        self.assertNotIn("videoplayback", logs[0])
        self.assertNotIn("1.2.3.4", logs[0])

    def test_cifrado_autenticado_y_rechazo_manipulacion(self):
        from shorts import largos
        with mock.patch.dict(os.environ, self.env):
            datos = {"id": "OcultoId001", "titulo": "Título Ultra Secreto del Vídeo"}
            tok = largos.cifrar_discreto(datos)
            self.assertTrue(tok.startswith("v1:"))
            self.assertNotIn("OcultoId001", tok)
            self.assertNotIn("Ultra Secreto", tok)
            self.assertEqual(largos.descifrar_discreto(tok), datos)
            # Alterar un byte debe fallar por HMAC antes de descifrar
            alterado = tok[:-2] + ("AA" if tok[-2:] != "AA" else "BB")
            with self.assertRaises(ValueError):
                largos.descifrar_discreto(alterado)
            # Clave distinta también falla
            with mock.patch.dict(os.environ, {"YT_CLIENT_SECRET": "otra-clave"}):
                with self.assertRaises(ValueError):
                    largos.descifrar_discreto(tok)

    def test_unlisted_aceptado_discreto_y_privado_o_ajeno_rechazados(self):
        from shorts import largos, fuente, ordenes
        import io
        from contextlib import redirect_stdout
        conf = dict(CONF, youtube_canal_principal="UCx")
        vid, titulo = "OcultoId002", "Guía Secreta Antes de Publicar"
        unlisted_ok = {"id": vid, "titulo": titulo, "segundos": 600, "privacidad": "unlisted",
                       "emision": "none", "canal": "UCx", "directo": False}
        unlisted_otro = dict(unlisted_ok, id="OcultoOtro1", canal="UCajeno")
        privado = dict(unlisted_ok, id="Privado0001", privacidad="private")
        mandados, logs = [], []

        with mock.patch.dict(os.environ, self.env), \
                mock.patch.object(largos, "acceso", lambda: "tok"), \
                mock.patch.object(ordenes, "mandar", lambda m: mandados.append(m) or True), \
                mock.patch.object(fuente, "proxy", lambda: ""):
            # Otro canal -> rechazado sin guardar
            with mock.patch.object(largos, "info_video", lambda t, i: unlisted_otro):
                self.assertIsNone(largos.procesar(conf, self.ruta, "OcultoOtro1", self.dir, registro=logs.append))
            # Private -> rechazado con aviso claro de ponerlo en Oculto
            with mock.patch.object(largos, "info_video", lambda t, i: privado):
                self.assertIsNone(largos.procesar(conf, self.ruta, "Privado0001", self.dir, registro=logs.append))
            self.assertTrue(any("Oculto" in m and "/video" in m and "Studio" in m for m in mandados))
            self.assertEqual(est.cargar(self.ruta)["vods"], {})

            # Unlisted del propio canal -> aceptado en modo discreto, cifrado en estado.json
            buf = io.StringIO()
            with mock.patch.object(largos, "info_video", lambda t, i: unlisted_ok), redirect_stdout(buf):
                res = largos.procesar(conf, self.ruta, vid, self.dir, registro=logs.append)
            self.assertIsNotNone(res)
            self.assertEqual(res["estado"], "esperando")
            self.assertIn(f"::add-mask::{vid}", buf.getvalue())
            self.assertIn(f"::add-mask::{titulo}", buf.getvalue())

            crudo = open(self.ruta, encoding="utf-8").read()
            self.assertNotIn(vid, crudo)
            self.assertNotIn(titulo, crudo)
            self.assertNotIn(vid, "\n".join(logs))
            self.assertNotIn(titulo, "\n".join(logs))

            clave = largos.huella_largo(vid)
            self.assertIn(clave, est.cargar(self.ruta)["vods"])
            v_guardado = est.cargar(self.ruta)["vods"][clave]
            self.assertTrue(v_guardado["oculto"])
            self.assertEqual(largos.resolver_id_y_titulo(v_guardado), (vid, titulo))
            self.assertEqual(ordenes.canal_de(clave), "principal")
            self.assertEqual(ordenes.enlace_twitch(clave, 12), "(vídeo oculto)")

    def test_video_telegram_acepta_unlisted_y_mantiene_publico_en_nuevos_y_lote(self):
        from shorts import largos, ordenes, youtube
        conf = dict(CONF, youtube_canal_principal="UCx")
        vid, titulo = "OcultoId003", "Título Telegram Secreto"
        unlisted = {"id": vid, "titulo": titulo, "segundos": 600, "privacidad": "unlisted",
                    "emision": "none", "canal": "UCx", "directo": False, "vistas": 50,
                    "publicado": "2026-12-24T10:00:00Z", "estreno": False}
        privado = dict(unlisted, id="Privado0002", privacidad="private")

        # nuevos() ignora unlisted
        e_auto = {"vods": {}, "principal": {"vistos": [], "desde": "2026-12-01T00:00:00Z"}}
        with mock.patch.object(youtube, "listar_subidas", lambda t, n=50: [unlisted, privado]):
            self.assertEqual(largos.nuevos(e_auto, conf, token="t"), [])

        # lote_largos(ids:...) ignora unlisted
        e_lote = {"vods": {}}
        est.guardar(e_lote, self.ruta)
        with mock.patch.dict(os.environ, self.env), \
                mock.patch.object(largos, "acceso", lambda: "t"), \
                mock.patch.object(largos, "info_video", lambda t, i: unlisted), \
                mock.patch.object(ordenes, "mandar", lambda *a: True):
            principal.lote_largos(conf, self.ruta, f"ids:{vid}")
        self.assertEqual(est.cargar(self.ruta).get("cola_lote", []), [])

        # /video <enlace> acepta unlisted en modo discreto y rechaza private
        mandados, lanzados = [], []
        e_cmd = {"vods": {}, "pedido_video": f"https://youtu.be/{vid}", "latido": {"principal": est.iso(est.ahora())}}
        with mock.patch.dict(os.environ, self.env), \
                mock.patch.object(largos, "acceso", lambda: "t"), \
                mock.patch.object(youtube, "canal_del_token", lambda t: ("UCx", "Cacharrear con Juan")), \
                mock.patch.object(largos, "info_video", lambda t, i: unlisted), \
                mock.patch.object(ordenes, "mandar", lambda m: mandados.append(m) or True), \
                mock.patch.object(principal, "lanzar_directo",
                                  lambda *a, **k: lanzados.append((a, k)) or True):
            principal._videos_largos(e_cmd, conf)
            clave_oc = largos.huella_largo(vid)
        self.assertEqual(len(lanzados), 1)
        self.assertTrue(lanzados[0][1].get("oculto"))
        crudo = json.dumps(e_cmd, ensure_ascii=False)
        self.assertNotIn(vid, crudo)
        self.assertNotIn(titulo, crudo)
        self.assertIn(clave_oc, e_cmd["vods"])

        # /video <enlace> con private -> rechazado con mensaje claro
        mandados.clear()
        e_priv = {"vods": {}, "pedido_video": "https://youtu.be/Privado0002", "latido": {"principal": est.iso(est.ahora())}}
        with mock.patch.dict(os.environ, self.env), \
                mock.patch.object(largos, "acceso", lambda: "t"), \
                mock.patch.object(youtube, "canal_del_token", lambda t: ("UCx", "Cacharrear con Juan")), \
                mock.patch.object(largos, "info_video", lambda t, i: privado), \
                mock.patch.object(ordenes, "mandar", lambda m: mandados.append(m) or True), \
                mock.patch.object(principal, "lanzar_directo", lambda *a, **k: self.fail("no debía lanzar private")):
            principal._videos_largos(e_priv, conf)
        self.assertTrue(any("Oculto" in m and "Studio" in m for m in mandados))

    def test_shorts_yml_no_filtra_inputs_vod_en_largo(self):
        wf = _leer_repo(".github", "workflows", "shorts.yml")
        conc = wf.split("\nconcurrency:")[1].split("\njobs:")[0]
        # En concurrency.group, largo usa 'shorts-largo' sin interpolar inputs.vod
        self.assertIn("inputs.modo == 'largo' && 'shorts-largo'", conc)
        self.assertNotIn("inputs.modo == 'largo' || inputs.modo == 'lote'", conc)

        largo = wf.split("\n  largo:")[1].split("\n  lote:")[0]
        # Ningún env: ni cache.key de largo contiene inputs.vod
        self.assertNotIn("VOD: ${{ inputs.vod }}", largo)
        self.assertNotIn("analisis-yt:${{ inputs.vod }}", largo)
        self.assertIn("python3 -m shorts largo-preparar", largo)
        self.assertIn("steps.prep.outputs.cache_key", largo)
        self.assertNotIn("--vod=", largo)


SECRETO_VID, SECRETO_TIT = "OcultoE2E01", "Guía Reservada Antes de Estrenar"
SECRETO_DICHO = "hoy os cuento la novedad reservada del cacharro plateado"
SECRETO_IDEA = {"titulo": "El cacharro plateado se abre así", "gancho": "Nadie lo ha contado todavía",
                "que_pasa": "Abre el cacharro plateado con una púa", "motivo": "primicia plateada absoluta",
                "tiktok": "Así se abre en casa", "vista": "una mesa con un cacharro plateado"}
SECRETOS = [SECRETO_VID, SECRETO_TIT, "cacharro plateado", "novedad reservada", "Nadie lo ha contado", "primicia plateada",
            "Así se abre en casa", "idea descartada secreta"]


class BaseOculto(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.ruta = os.path.join(self.dir, "estado.json")
        self.conf = dict(CONF, youtube_canal_principal="UCx", ideas_minimas=1, tiktok={"activo": False})
        self.env = mock.patch.dict(os.environ, {
            "YT_CLIENT_ID": "cid", "YT_CLIENT_SECRET": "secreto-super-prueba-123", "YT_REFRESH_TOKEN_PRINCIPAL": "rt",
            "TELEGRAM_ORDENES_TOKEN": "tok", "TELEGRAM_CHAT_ID": "-100", "GITHUB_ACTIONS": "true", "GH_TOKEN": "ght",
            "GITHUB_REPOSITORY": "a/b", "YT_PROXY": "http://proxy:1", "GROQ_API_KEY": "g", "GITHUB_RUN_ID": ""})
        self.env.start()
        self.mandados = []
        self.info = {"id": SECRETO_VID, "titulo": SECRETO_TIT, "segundos": 600, "privacidad": "unlisted", "emision": "none",
                     "canal": "UCx", "directo": False, "publicar_en": None, "publicado": est.iso(est.ahora()), "vistas": 1}
        from shorts import largos, ordenes, youtube
        self.parches = [mock.patch.object(largos, "acceso", lambda: "t"),
                        mock.patch.object(largos, "comprobar_canal_principal", lambda *a: "Cacharrear con Juan"),
                        mock.patch.object(largos, "info_video", lambda t, i: dict(self.info) if self.info else None),
                        mock.patch.object(youtube, "subidas_recientes", lambda *a, **k: {}),
                        mock.patch.object(ordenes, "mandar", lambda m, **k: self.mandados.append(m) or True),
                        mock.patch.object(ordenes, "mandar_video", lambda *a, **k: True)]
        for p in self.parches:
            p.start()
        est.guardar({"vods": {}}, self.ruta)

    def tearDown(self):
        for p in self.parches:
            p.stop()
        self.env.stop()
        shutil.rmtree(self.dir, ignore_errors=True)

    def idea(self, n=171, **extra):
        return dict({"n": n, "inicio": 100.0, "fin": 140.0, "trozos": [[100.0, 140.0]], "titulo": SECRETO_IDEA["titulo"],
                     "gancho": SECRETO_IDEA["gancho"], "estado": "en_cola", "publicar_en": None}, **extra)

    def poner(self, *ideas, **campos):
        """Guarda el vídeo oculto con esas ideas; devuelve su clave."""
        from shorts import largos
        e = est.cargar(self.ruta)
        v = largos.entrada(e, self.info, discreto=True)
        v.update(dict({"estado": "ideas", "actualizado": est.iso(est.ahora()), "ideas": list(ideas)}, **campos))
        est.guardar(e, self.ruta)
        return largos.huella_largo(SECRETO_VID)

    def crudo(self):
        with open(self.ruta, encoding="utf-8") as f:
            return f.read()

    def ideas(self, clave):
        return {i["n"]: i for i in est.cargar(self.ruta)["vods"][clave]["ideas"]}

    def montar(self, clave, montar_idea=None):
        """largos.montar con la subida simulada; devuelve lo subido."""
        from shorts import largos, principal, youtube
        subidos = []
        with mock.patch.object(largos, "_montar_idea", montar_idea or (lambda *a, **k: None)), \
                mock.patch.object(youtube, "subir", lambda t, a, m: subidos.append(m) or "ShortSubid1"):
            largos.montar(self.conf, self.ruta, self.dir, clave, registro=lambda *_: None, fallo=principal._fallo_idea)
        return subidos


class TestFugasPuntaAPunta(BaseOculto):
    def test_ni_estado_ni_salida_llevan_nada_del_video(self):
        import io
        from contextlib import redirect_stderr, redirect_stdout
        from shorts import fuente, ia, largos, montaje, ordenes, principal, vision, youtube
        guardados, viejo_guardar = [], est.guardar

        def guardar(e, ruta):
            viejo_guardar(e, ruta)
            guardados.append(self.crudo())

        class P:
            def __init__(self, codigo=0, out="", err=""):
                self.returncode, self.stdout, self.stderr = codigo, out, err

        def run_largos(cmd, **k):
            if cmd[0] == "ffprobe":
                return P(out="300.0")
            with open(cmd[-1].replace("%03d", "000"), "wb") as f:
                f.write(b"x")
            return P()
        segmentos = [{"text": SECRETO_DICHO, "start": k * 5.0, "end": k * 5.0 + 5, "no_speech_prob": 0} for k in range(60)]
        falla = {"err": f"ERROR: [youtube] {SECRETO_VID}: This live event has a problem: {SECRETO_TIT}"}

        def pedir(conf, sistema, contenido, ctx, validar=None, **k):
            if "<candidatos>" in contenido:
                return {"candidatos": [{"id": n, "que_pasa": SECRETO_IDEA["que_pasa"], "se_entiende_solo": True,
                                        "tiene_final": True, "gancho_inicio": True, "relleno": False, "decision": "subir",
                                        "nota": 9, "motivo": SECRETO_IDEA["motivo"], "tiktok_gancho": SECRETO_IDEA["tiktok"]}
                                       for n in (1, 2)]}
            print("[ia] simulada")                  # (como la de verdad, escribe directamente)
            if validar:
                with self.assertRaises(ia.FalloIA) as fallo_ia:
                    validar({"momentos": [], "nota": SECRETO_DICHO})
                print(f"[ia] simulada: {fallo_ia.exception}")
            return {"momentos": [dict(inicio="0:00:30", fin="0:01:10", nota=9, por_que="p", titulo=SECRETO_IDEA["titulo"],
                                      gancho=SECRETO_IDEA["gancho"]),
                                 dict(inicio="0:02:30", fin="0:03:10", nota=8, por_que="p", gancho="x",
                                      titulo="Una idea descartada secreta que no vale")]}

        def montar_trozos(lista, trozos, titulo, subs, archivo, registro=print, **k):
            registro(f"[montaje] {titulo}")
            raise montaje.FalloMontaje(f"ffmpeg: {titulo} {SECRETO_VID}")
        out, err = io.StringIO(), io.StringIO()
        clave = largos.huella_largo(SECRETO_VID)
        with redirect_stdout(out), redirect_stderr(err), mock.patch.object(est, "guardar", guardar), \
                mock.patch.object(fuente.shutil, "which", lambda x: "/x"), \
                mock.patch.object(fuente.subprocess, "run", side_effect=lambda c, **k: (
                    run_largos(c, **k) if c[0] in ("ffmpeg", "ffprobe") else P(1, err=falla["err"]))), \
                mock.patch.object(largos.red, "pedir", lambda *a, **k: resp(200, {"segments": segmentos})), \
                mock.patch.object(ia, "pedir", pedir), mock.patch("time.sleep", lambda s: None), \
                mock.patch.object(vision, "fotogramas_distintos", lambda *a, **k: [1]), \
                mock.patch.object(vision, "mirar", lambda f, c, registro=print, *a, **k: registro(
                    f"[vision] {SECRETO_IDEA['vista']}") or {"descripcion": SECRETO_IDEA["vista"], "bruto": {}}), \
                mock.patch.object(montaje, "montar_trozos", montar_trozos):
            # 1) Ideas, con YouTube sin subtítulos (los saca Whisper) y el pedido llegando cifrado
            with mock.patch.object(fuente, "espejo", lambda *a, **k: os.path.join(self.dir, "v.mp4")):
                vid = largos.leer_envio(largos.envio_oculto(SECRETO_VID))
                self.assertEqual(vid, SECRETO_VID)
                largos.procesar(self.conf, self.ruta, vid, self.dir)
            ns = sorted(self.ideas(clave))
            self.assertEqual(len(ns), 2)
            # 2) /no y /subir
            e = est.cargar(self.ruta)
            ordenes.atender(e, [f"/no {ns[1]} {SECRETO_IDEA['motivo']}", f"/subir {ns[0]} ya",
                                f"/subir {ns[0]} {(est.ahora() + timedelta(days=3)):%d/%m} 19:00"], programados=[])
            est.guardar(e, self.ruta)
            # 3) falla el montaje (el error cita el título y el id)
            with mock.patch.object(principal, "_subidas_youtube", lambda **k: []):
                principal.montar_ordenes(self.conf, self.ruta, self.dir)
                self.assertEqual(self.ideas(clave)[ns[0]]["fallos"], 1)
                # 4) lo programan: yt-dlp dice «Private video» y luego YouTube también
                falla["err"] = f"ERROR: [youtube] {SECRETO_VID}: Private video. Sign in if you've been granted access"
                for privado in (False, True):
                    e = est.cargar(self.ruta)
                    e["vods"][clave]["ideas"][0].pop("reintentar_en", None)
                    est.guardar(e, self.ruta)
                    self.info["privacidad"] = "private" if privado else "unlisted"
                    principal.montar_ordenes(self.conf, self.ruta, self.dir)
            principal._avisar_choques(est.cargar(self.ruta), [])
            # 5) un error de programación a medias tampoco enseña la traza
            self.info["privacidad"] = "unlisted"
            falla["err"] = "ERROR: HTTP Error 500"
            with mock.patch.object(largos, "proponer", side_effect=KeyError(SECRETO_IDEA["titulo"])), \
                    mock.patch.object(fuente, "espejo", lambda *a, **k: os.path.join(self.dir, "v.mp4")), \
                    self.assertRaises(SystemExit) as salida:
                largos.procesar(self.conf, self.ruta, SECRETO_VID, self.dir)
            self.assertIsNone(salida.exception.__cause__)
        i = self.ideas(clave)[ns[0]]                # en memoria, todo sigue ahí
        self.assertEqual(i["titulo"], SECRETO_IDEA["titulo"])
        self.assertTrue(i["espera_publicacion"])
        texto = "\n".join(x for x in (out.getvalue() + err.getvalue()).splitlines() if not x.startswith("::add-mask::"))
        self.assertIn("[largos] Whisper: 60 líneas", texto)   # las cifras sí se ven
        self.assertGreater(len(guardados), 6)
        for secreto in SECRETOS:
            self.assertNotIn(secreto.lower(), texto.lower())
            for g in guardados:
                self.assertNotIn(secreto.lower(), g.lower())
        # Y a la vista solo quedan los campos de la lista
        from shorts import discreto
        for g in guardados:
            for k, v in json.loads(g)["vods"].items():
                self.assertTrue(k.startswith("yt_h:"))
                self.assertLessEqual(set(v), discreto.V_PUBLICOS | {"priv", "ideas"})
                for x in v.get("ideas") or []:
                    self.assertLessEqual(set(x), discreto.IDEA_PUBLICOS | {"priv"})
        self.assertFalse(json.loads(guardados[-1]).get("gustos_principal"))

    def test_error_guardado_es_una_categoria(self):
        from shorts import discreto
        clave = self.poner(self.idea(publicar_en="2030-01-01T18:00:00Z"))

        def rompe(*a, **k):
            raise RuntimeError(f"HTTP 429 con {SECRETO_VID} {SECRETO_TIT}")
        self.assertEqual(self.montar(clave, rompe), [])
        self.assertEqual(json.loads(self.crudo())["vods"][clave]["ideas"][0]["error"], "montar: YouTube limita la conexión")
        self.assertEqual(discreto.categoria(f"algo raro {SECRETO_VID}"), "error interno")

    def test_pedidos_con_enlace_nunca_llegan_al_disco(self):
        from shorts import ordenes, principal
        vistos = []

        def corta(m, **k):
            vistos.append(self.crudo())
            raise KeyboardInterrupt                 # el paso muere justo después del primer guardado
        with mock.patch.object(ordenes, "mensajes_nuevos", lambda o: ([
                f"/directo https://youtu.be/{SECRETO_VID}", f"/video https://youtu.be/{SECRETO_VID}"], 5)), \
                mock.patch.object(principal, "_subidas_youtube", lambda **k: None), \
                mock.patch.object(ordenes, "mandar", corta), self.assertRaises(KeyboardInterrupt):
            principal.leer_ordenes(self.conf, self.ruta)
        self.assertEqual(len(vistos), 1)
        self.assertNotIn(SECRETO_VID, vistos[0])
        est.guardar({"vods": {}, "pedido_video": SECRETO_VID, "pedido_directo": SECRETO_VID}, self.ruta)
        self.assertNotIn(SECRETO_VID, self.crudo())

    def test_la_orden_video_sigue_llegando(self):
        from shorts import largos, ordenes, principal
        lanzados = []
        for orden in ("/video", "/directo"):
            est.guardar({"vods": {}}, self.ruta)
            with mock.patch.object(ordenes, "mensajes_nuevos", lambda o: ([f"{orden} https://youtu.be/{SECRETO_VID}"], 5)), \
                    mock.patch.object(principal, "_subidas_youtube", lambda **k: None), \
                    mock.patch.object(principal, "_directos_youtube", lambda: []), \
                    mock.patch.object(principal.twitch, "canal", lambda *a, **k: {"vods": []}), \
                    mock.patch.object(largos, "nuevos", lambda *a, **k: []), \
                    mock.patch.object(youtube, "canal_del_token", lambda t: ("UCx", "Cacharrear con Juan")), \
                    mock.patch.object(principal.red, "pedir", lambda u, datos=None, **k: lanzados.append(datos) or resp(204, {})):
                principal.leer_ordenes(self.conf, self.ruta)
            self.assertNotIn(SECRETO_VID, self.crudo())
        self.assertEqual(len(lanzados), 2)
        for d in lanzados:                          # el id viaja cifrado
            self.assertTrue(d["inputs"]["vod"].startswith("enc:v1:"))
            self.assertNotIn(SECRETO_VID, json.dumps(d))
            self.assertEqual(largos.leer_envio(d["inputs"]["vod"]), SECRETO_VID)

    def test_choques_en_huella(self):
        from shorts import principal
        c = est.ahora() + timedelta(days=2)
        subidas = [{"id": "ShortProg01", "titulo": "Corto", "segundos": 50, "privacidad": "private",
                    "publicar_en": est.iso(c), "canal": "principal"},
                   {"id": "LargoProg01", "titulo": "Largo", "segundos": 900, "privacidad": "private",
                    "publicar_en": est.iso(c + timedelta(minutes=30)), "canal": "principal"}]
        e = {"vods": {}}
        principal._avisar_choques(e, subidas)
        principal._avisar_choques(e, subidas)
        self.assertEqual((len(self.mandados), len(e["avisos_choque"])), (1, 1))
        self.assertNotIn("Prog01", json.dumps(e))


class TestEstadoCifrado(BaseOculto):
    def test_sin_la_clave_pasa_intacto(self):
        """«Contar el intento» y otros pasos guardan el estado sin YT_CLIENT_SECRET."""
        from shorts import ordenes
        clave = self.poner(self.idea())
        antes = json.loads(self.crudo())
        with mock.patch.dict(os.environ, {"YT_CLIENT_SECRET": ""}):
            e = est.cargar(self.ruta)
            ordenes.texto_cola(e, [])
            ordenes.atender(e, ["/ideas"], programados=[])
            est.guardar(e, self.ruta)
        self.assertEqual(json.loads(self.crudo()), antes)
        self.assertEqual(self.ideas(clave)[171]["titulo"], SECRETO_IDEA["titulo"])

    def test_sin_la_clave_no_escribe_en_claro(self):
        clave = self.poner(self.idea())
        e = est.cargar(self.ruta)
        e["vods"][clave]["ideas"].append(self.idea(172))
        antes = self.crudo()
        with mock.patch.dict(os.environ, {"YT_CLIENT_SECRET": ""}), self.assertRaises(RuntimeError):
            est.guardar(e, self.ruta)
        self.assertEqual(self.crudo(), antes)

    def test_guardar_sin_cambios_no_cambia_el_archivo(self):
        self.poner(self.idea(), self.idea(172))
        antes = self.crudo()
        for _ in range(3):
            est.guardar(est.cargar(self.ruta), self.ruta)
        self.assertEqual(self.crudo(), antes)

    def test_un_campo_nuevo_va_cifrado_por_defecto(self):
        clave = self.poner(self.idea(campo_del_futuro="dato nuevo"), otro_campo="otro dato")
        self.assertNotIn("dato nuevo", self.crudo())
        self.assertNotIn("otro dato", self.crudo())
        self.assertNotIn('"segundos"', self.crudo())
        self.assertEqual(self.ideas(clave)[171]["campo_del_futuro"], "dato nuevo")

    def test_mezcla_de_ideas_cifradas(self):
        import importlib.util
        spec = importlib.util.spec_from_file_location("mezclar_oc", os.path.join(
            os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "herramientas", "mezclar.py"))
        m = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(m)
        clave = self.poner(self.idea(), self.idea(172))
        base = json.loads(self.crudo())
        lados = []
        for n, orden in ((0, "descartada"), (1, "programada")):
            e = est.cargar(self.ruta)
            e["vods"][clave]["ideas"][n]["estado"] = orden
            otra = os.path.join(self.dir, f"lado{n}.json")
            est.guardar(e, otra)
            with open(otra, encoding="utf-8") as f:
                lados.append(json.load(f))
        with open(self.ruta, "w", encoding="utf-8") as f:
            json.dump(m.mezclar(base, *lados), f)
        i = self.ideas(clave)
        self.assertEqual((i[171]["estado"], i[172]["estado"]), ("descartada", "programada"))
        self.assertEqual(i[172]["titulo"], SECRETO_IDEA["titulo"])


class TestVisibilidadAlSubir(BaseOculto):
    def test_privado_espera_sin_contar_fallo_y_avisa_una_vez(self):
        from shorts import ordenes
        sale = est.iso(est.ahora() + timedelta(days=2))
        clave = self.poner(self.idea(publicar_en=est.iso(est.ahora() + timedelta(days=1))))
        self.info.update(privacidad="private", publicar_en=sale)
        self.assertEqual(self.montar(clave, lambda *a, **k: self.fail("no debía bajar nada")), [])
        i = self.ideas(clave)[171]
        self.assertEqual((i["estado"], i.get("fallos")), ("en_cola", None))
        self.assertGreater(i["reintentar_en"], sale)
        self.assertEqual(ordenes.vods_en_cola(est.cargar(self.ruta)), [])     # no gasta una máquina en cada ronda
        self.assertEqual(len(self.mandados), 1)
        self.assertIn("Dejo en espera: 171", self.mandados[0])
        self.assertIn("puede caer antes", self.mandados[0])
        e = est.cargar(self.ruta)
        e["vods"][clave]["ideas"][0].pop("reintentar_en")
        est.guardar(e, self.ruta)
        self.montar(clave)
        self.assertEqual(len(self.mandados), 1)

    def test_oculto_ya_no_se_publica(self):
        clave = self.poner(self.idea())
        self.assertEqual(self.montar(clave, lambda *a, **k: self.fail("no debía montar")), [])
        i = self.ideas(clave)[171]
        self.assertEqual((i["estado"], i.get("fallos")), ("propuesta", None))
        self.assertIn("destaparía", self.mandados[0])

    def test_oculto_con_fecha_se_programa_sin_enlace(self):
        clave = self.poner(self.idea(publicar_en=est.iso(est.ahora() + timedelta(days=3))))
        subidos = self.montar(clave)
        self.assertEqual(len(subidos), 1)
        self.assertEqual(subidos[0]["status"]["privacyStatus"], "private")
        self.assertNotIn(SECRETO_VID, json.dumps(subidos))
        self.assertIn("@CacharrearconJuan", subidos[0]["snippet"]["description"])
        self.assertIn("Sin enlace", self.mandados[-1])

    def test_publico_lleva_el_enlace(self):
        clave = self.poner(self.idea())
        self.info["privacidad"] = "public"
        subidos = self.montar(clave)
        self.assertIn(f"https://youtu.be/{SECRETO_VID}", subidos[0]["snippet"]["description"])

    def test_lo_programan_mientras_se_monta(self):
        clave = self.poner(self.idea(publicar_en=est.iso(est.ahora() + timedelta(days=3))))
        self.assertEqual(self.montar(clave, lambda *a, **k: self.info.update(privacidad="private")), [])
        self.assertTrue(self.ideas(clave)[171]["espera_publicacion"])

    def test_si_no_se_puede_leer_no_se_sube(self):
        clave = self.poner(self.idea(publicar_en=est.iso(est.ahora() + timedelta(days=3))))
        self.info = None
        self.assertEqual(self.montar(clave, lambda *a, **k: self.fail("no debía montar")), [])
        self.assertEqual(self.ideas(clave)[171]["fallos"], 1)

    def test_tiktok_de_un_privado_espera(self):
        from shorts import largos
        clave = self.poner(self.idea(estado="programada", youtube="ShortSubid1", tiktok="pedido"))
        self.info["privacidad"] = "private"
        with mock.patch.object(largos, "_montar_idea", lambda *a, **k: self.fail("no debía montar")):
            largos.paquetes_tiktok(self.conf, self.ruta, self.dir)
        i = self.ideas(clave)[171]
        self.assertEqual((i["tiktok"], i.get("tiktok_fallos")), ("pedido", None))
        self.assertTrue(i["tiktok_reintentar"])


class TestDeOcultoAPublico(BaseOculto):
    def _ronda(self, e):
        from shorts import principal, youtube
        lanzados = []
        with mock.patch.object(youtube, "listar_subidas", lambda t, n=50: [dict(self.info)]), \
                mock.patch.object(principal, "lanzar_directo", lambda *a, **k: lanzados.append(a) or True):
            principal._videos_largos(e, self.conf)
        return lanzados

    def _estado(self):
        e = est.cargar(self.ruta)
        e["principal"] = {"vistos": [], "desde": "2026-12-01T00:00:00Z", "reservas": {}}
        return e

    def test_no_se_repite_y_sigue_con_sus_ideas(self):
        clave = self.poner(self.idea(espera_publicacion=True, reintentar_en=est.iso(est.ahora() + timedelta(days=9))),
                           self.idea(172, estado="descartada", gustos_pendientes=[["no", "«algo» — relleno"]]))
        self.info["privacidad"] = "public"
        e = self._estado()
        e["ideas_vod_principal"] = clave
        self.assertEqual(self._ronda(e), [])
        nueva = "yt:" + SECRETO_VID
        self.assertEqual(list(e["vods"]), [nueva])                 # una sola entrada
        self.assertEqual((e["ideas_vod_principal"], e["vods"][nueva]["titulo"]), (nueva, SECRETO_TIT))
        self.assertEqual([i["n"] for i in e["vods"][nueva]["ideas"]], [171, 172])
        self.assertNotIn("reintentar_en", e["vods"][nueva]["ideas"][0])     # la que esperaba, ya toca
        self.assertEqual(e["gustos_principal"]["no"], ["«algo» — relleno"])
        self.assertIn(SECRETO_VID, e["principal"]["vistos"])
        est.guardar(e, self.ruta)
        e = est.cargar(self.ruta)
        e["latido"] = {}
        self.assertEqual(self._ronda(e), [])
        self.assertEqual(list(e["vods"]), [nueva])

    def test_en_marcha_se_deja_para_luego(self):
        clave = self.poner(estado="pedido", pedido_en=est.iso(est.ahora()))
        self.info["privacidad"] = "public"
        e = self._estado()
        self.assertEqual(self._ronda(e), [])
        self.assertEqual(list(e["vods"]), [clave])
        self.assertNotIn(SECRETO_VID, e["principal"]["vistos"])

    def test_si_fallo_sin_ideas_se_lanza(self):
        self.poner(estado="error", ideas=[])
        self.info["privacidad"] = "public"
        e = self._estado()
        self.assertEqual(len(self._ronda(e)), 1)
        self.assertEqual(list(e["vods"]), ["yt:" + SECRETO_VID])

    def test_hora_pasada_mientras_esperaba(self):
        clave = self.poner(self.idea(espera_publicacion=True, publicar_en=est.iso(est.ahora() - timedelta(hours=3))))
        self.info["privacidad"] = "public"
        e = self._estado()
        self._ronda(e)
        est.guardar(e, self.ruta)
        clave = "yt:" + SECRETO_VID
        self.assertEqual(self.montar(clave), [])                   # nunca se publica sola al momento
        self.assertEqual(self.ideas(clave)[171]["estado"], "propuesta")
        self.assertIn("hora nueva", self.mandados[-1])


class TestColaYEntorno(BaseOculto):
    def test_colgados_cuenta_con_la_cola(self):
        from shorts import principal

        def hace(**k):
            return est.iso(est.ahora() - timedelta(**k))
        e = {"vods": {"yt:A": {"estado": "pedido", "pedido_en": hace(minutes=190), "titulo": "A"},
                      "yt:B": {"estado": "pedido", "pedido_en": hace(minutes=350), "titulo": "B"},
                      "yt:C": {"estado": "ideas", "actualizado": hace(minutes=100), "titulo": "C"},
                      "1234567": {"estado": "pedido", "pedido_en": hace(minutes=255), "titulo": "D"}}}
        principal._pedidos_colgados(e)
        self.assertEqual({k: v["estado"] for k, v in e["vods"].items()},
                         {"yt:A": "pedido", "yt:B": "pedido", "yt:C": "ideas", "1234567": "error"})
        e["vods"]["yt:C"]["actualizado"] = hace(days=1)
        principal._pedidos_colgados(e)
        self.assertEqual(e["vods"]["yt:B"]["estado"], "error")     # el primero de la cola, sin nadie delante
        e = {"vods": {"yt:A": {"estado": "pedido", "pedido_en": hace(hours=50), "titulo": "A"},
                      "yt:C": {"estado": "ideas", "actualizado": hace(minutes=5)}}}
        principal._pedidos_colgados(e)
        self.assertEqual(e["vods"]["yt:A"]["estado"], "error")     # y nunca para siempre

    def test_en_marcha_mientras_espera_en_la_cola(self):
        from shorts import largos
        self.assertTrue(largos.en_marcha({"vods": {"yt:" + SECRETO_VID: {"estado": "pedido"}}}, SECRETO_VID))
        self.assertTrue(largos.en_marcha({"vods": {largos.huella_largo(SECRETO_VID): {"estado": "pedido"}}}, SECRETO_VID))
        self.assertFalse(largos.en_marcha({"vods": {"yt:" + SECRETO_VID: {"estado": "ideas"}}}, SECRETO_VID))

    def test_envio_cifrado_y_a_mano(self):
        import io
        from contextlib import redirect_stdout
        from shorts import largos
        out = io.StringIO()
        with redirect_stdout(out):
            self.assertEqual(largos.leer_envio(largos.envio_oculto(SECRETO_VID)), SECRETO_VID)
            self.assertEqual(largos.leer_envio("https://youtu.be/abcdefghijk "), "https://youtu.be/abcdefghijk")
            self.assertEqual(largos.leer_envio("enc:v1:basura"), "")
            self.assertEqual(largos.leer_envio(""), "")
        self.assertIn(f"::add-mask::{SECRETO_VID}", out.getvalue())
        salida = os.path.join(self.dir, "gh")
        with mock.patch.dict(os.environ, {"GITHUB_OUTPUT": salida}):
            self.assertFalse(largos.preparar_largo(self.conf, "", registro=lambda *_: None))
        with open(salida) as f:
            self.assertIn("seguir=no", f.read())

    def test_ytdlp_y_ffmpeg_sin_secretos(self):
        from shorts import fuente, twitch
        entornos = []

        class P:
            returncode, stdout, stderr = 0, "https://x", ""

        def run(cmd, **k):
            entornos.append(k.get("env"))
            if cmd[0] == "ffmpeg":
                with open(cmd[-1], "w") as f:
                    f.write("#EXTM3U\n")
            return P()
        archivo = os.path.join(self.dir, "v.mp4")
        with open(archivo, "w") as f:
            f.write("x")
        with mock.patch.dict(os.environ, {"GITHUB_ENV": "/x", "SUPER_IA_KEY": "s", "LD_LIBRARY_PATH": "/lib"}), \
                mock.patch.object(fuente.shutil, "which", lambda x: "/x"), \
                mock.patch.object(fuente.subprocess, "run", run):
            fuente._ytdlp(["--version"], timeout=5)
            fuente._segmentar(archivo, self.dir, 0.0)
            twitch._urls_ytdlp("1234567")
        self.assertEqual(len(entornos), 5)
        for x in entornos:
            self.assertIn("PATH", x)
            self.assertEqual(x["LD_LIBRARY_PATH"], "/lib")
            self.assertFalse([k for k in x if re.search(r"TOKEN|KEY|SECRET|TELEGRAM|GITHUB|YT_|IA_", k)])

    def test_sin_urls_tapa_ids_sueltos(self):
        from shorts import red
        vid = "aB3-_xYz901"
        for t in (f"ERROR: [youtube] {vid}: Private video. Sign in", f"[youtube] {vid}", f"[youtube:tab] {vid}: x",
                  f"[youtube+GetPOT] {vid}: x", f"[info] {vid}: Downloading 1 format(s): 18", f"youtu.be/{vid}?t=3",
                  f"youtube.com/watch?v={vid}&t=1", f"[download] Destination: Un vídeo [{vid}].mp4",
                  f"https://www.youtube.com/watch?v={vid}"):
            self.assertNotIn(vid, red.sin_urls(t), t)
        self.assertIn("Private video", red.sin_urls(f"ERROR: [youtube] {vid}: Private video"))
        for t in ("[youtube] Downloading webpage", "[info] Downloading 1 format(s)", "[download] Destination: a.mp4",
                  "HTTP 403 quotaExceeded", "[largos] subtítulos: nada"):
            self.assertEqual(red.sin_urls(t), t)

    def test_workflow_cola_condiciones_y_credenciales(self):
        wf = _leer_repo(".github", "workflows", "shorts.yml")
        conc = wf.split("\nconcurrency:")[1].split("\njobs:")[0]
        self.assertRegex(conc, r"(?m)^  queue: max\b")
        self.assertRegex(conc, r"(?m)^  cancel-in-progress: false\b")   # (con «true», queue: max no vale)
        self.assertIn("inputs.modo == 'largo' && 'shorts-largo'", conc)
        condiciones = re.findall(r"(?m)^    if: (.*)$", wf)               # las de los trabajos: van a system.txt
        self.assertGreaterEqual(len(condiciones), 9)
        self.assertEqual([c for c in condiciones if "inputs.vod" in c], [])
        partes = wf.split("uses: actions/checkout@")[1:]
        self.assertEqual(len(partes), 11)
        for x in partes:
            self.assertEqual(x.splitlines()[1:3], ["        with:", "          persist-credentials: false"])
        for x in wf.split("bash herramientas/estado.sh")[:-1]:            # sin la del checkout, cada uno lleva la suya
            self.assertIn("GH_TOKEN: ${{ github.token }}", x[-160:])


class TestCuotaPrivadoYClave(BaseOculto):
    """Cuota diaria agotada, vídeo programado a mitad del trabajo y cambio de YT_CLIENT_SECRET."""

    def setUp(self):
        super().setUp()
        from shorts import principal
        principal.CUOTA_AVISADA["hasta"] = ""

    def test_vuelta_de_la_cuota_a_las_9_05_de_espana(self):
        from shorts import youtube
        for antes, espera in (("2026-12-24T07:30:00Z", "2026-12-24T08:05:00Z"), ("2026-12-24T08:05:00Z", "2026-12-25T08:05:00Z"),
                              ("2026-07-10T12:00:00Z", "2026-07-11T07:05:00Z"), ("2026-03-28T12:00:00Z", "2026-03-29T07:05:00Z"),
                              ("2026-10-24T12:00:00Z", "2026-10-25T08:05:00Z")):
            self.assertEqual(est.iso(youtube.vuelta_cuota(est.fecha(antes))), espera, antes)
        for si in ("no se pudo leer (HTTP 403 quotaExceeded)", "dailyLimitExceeded", "uploadLimitExceeded"):
            self.assertTrue(youtube.sin_cuota(youtube.FalloYouTube(si)))
        self.assertFalse(youtube.sin_cuota("HTTP 403 forbidden"))

    def test_la_cuota_no_cuenta_como_fallo_y_avisa_una_vez(self):
        from shorts import principal, youtube
        ideas = [self.idea(n, fallos=2) for n in (171, 172)]
        for i in ideas:
            principal._fallo_idea(i, "subir", youtube.FalloYouTube("no se pudo empezar la subida (quotaExceeded)"))
            self.assertEqual((i["estado"], i["fallos"]), ("en_cola", 2))        # (con uno más se habría parado)
            self.assertEqual(i["reintentar_en"], est.iso(youtube.vuelta_cuota()))
        self.assertEqual(len(self.mandados), 1)
        self.assertIn("La 171 y lo demás", self.mandados[0])
        i = self.idea(173)
        principal._fallo_idea(i, "subir", "HTTP 500")            # lo demás, como siempre
        self.assertEqual(i["fallos"], 1)

    def test_cuota_al_subir_y_hora_pasada_al_volver(self):
        from shorts import largos, principal, youtube
        sale = est.iso(est.ahora() + timedelta(hours=1))
        self.info["privacidad"] = "public"
        e = est.cargar(self.ruta)
        v = largos.entrada(e, self.info)
        v.update(estado="ideas", ideas=[self.idea(publicar_en=sale)])
        est.guardar(e, self.ruta)
        clave = "yt:" + SECRETO_VID
        sin = youtube.FalloYouTube("no se pudo empezar la subida (HTTP 403 quotaExceeded)")
        with mock.patch.object(largos, "_montar_idea", lambda *a, **k: None), \
                mock.patch.object(youtube, "subir", side_effect=sin):
            largos.montar(self.conf, self.ruta, self.dir, clave, registro=lambda *_: None, fallo=principal._fallo_idea)
        i = self.ideas(clave)[171]
        self.assertEqual(i["estado"], "en_cola")
        self.assertNotIn("fallos", i)
        self.assertNotIn("subiendo_desde", i)                    # (no llegó a empezar)
        # Vuelve la cuota, pero su hora ya pasó: no se publica en el momento, se pide otra
        e = est.cargar(self.ruta)
        e["vods"][clave]["ideas"][0].update(publicar_en=est.iso(est.ahora() - timedelta(hours=1)))
        e["vods"][clave]["ideas"][0].pop("reintentar_en")
        est.guardar(e, self.ruta)
        self.assertEqual(self.montar(clave), [])
        self.assertEqual(self.ideas(clave)[171]["estado"], "propuesta")
        self.assertIn("hora nueva", self.mandados[-1])

    def test_cuota_con_subida_anterior_a_medias_no_pierde_la_pista(self):
        from shorts import largos, principal, youtube
        antes = est.iso(est.ahora() - timedelta(hours=2))
        clave = self.poner(self.idea(publicar_en=est.iso(est.ahora() + timedelta(days=2)), subiendo_desde=antes))
        with mock.patch.object(largos, "_montar_idea", lambda *a, **k: None), \
                mock.patch.object(youtube, "subida_previa", side_effect=youtube.FalloYouTube("quotaExceeded")):
            largos.montar(self.conf, self.ruta, self.dir, clave, registro=lambda *_: None, fallo=principal._fallo_idea)
        self.assertEqual(self.ideas(clave)[171]["subiendo_desde"], antes)

    def test_cuota_en_los_shorts_de_los_directos(self):
        from shorts import fuente, montaje, principal, vision, youtube
        pasada = est.iso(est.ahora() - timedelta(hours=1))
        e = est.cargar(self.ruta)
        e["vods"]["123"] = {"estado": "ideas", "titulo": "Directo", "ideas": [
            self.idea(5, publicar_en=est.iso(est.ahora() + timedelta(days=1))), self.idea(6, publicar_en=pasada, esperaba=True)]}
        est.guardar(e, self.ruta)
        with mock.patch.object(principal, "_buscar_vod", side_effect=RuntimeError("x")), \
                mock.patch.object(principal, "_alinear_youtube", lambda *a: None), \
                mock.patch.object(youtube, "token_acceso", lambda *a: "t"), \
                mock.patch.object(youtube, "comprobar_canal", lambda *a: "x"), \
                mock.patch.object(fuente, "urls", lambda *a: {"video": "v"}), \
                mock.patch.object(montaje, "montar_trozos", lambda *a, **k: None), \
                mock.patch.object(montaje, "revisar_desnudos", lambda *a, **k: (True, "ok")), \
                mock.patch.object(vision, "fotogramas_video", lambda *a: []), \
                mock.patch.object(youtube, "subir", side_effect=youtube.FalloYouTube("(HTTP 403 quotaExceeded)")):
            principal._montar_vod(self.conf, self.ruta, self.dir, "123", lambda *_: None)
        i = self.ideas("123")
        self.assertEqual((i[5]["estado"], i[5]["reintentar_en"]), ("en_cola", est.iso(youtube.vuelta_cuota())))
        self.assertNotIn("fallos", i[5])
        self.assertNotIn("subiendo_desde", i[5])
        self.assertEqual(i[6]["estado"], "propuesta")            # la que ya había perdido su hora
        self.assertTrue(any(m.startswith("⚠️ No subo la 6") for m in self.mandados))

    def _procesar(self, err="", tras=None, **k):
        """largos.procesar con yt-dlp fallando con `err`; `tras`: la privacidad que pasa a tener el vídeo."""
        from shorts import fuente, largos

        def ytdlp(*a, **k2):
            if tras:
                self.info["privacidad"] = tras
            raise fuente.FalloFuente(err)
        esperas = []
        with mock.patch.object(fuente, "_ytdlp", ytdlp), mock.patch.object(fuente, "espejo", side_effect=fuente.FalloFuente("x")), \
                mock.patch("time.sleep", esperas.append):
            v = largos.procesar(self.conf, self.ruta, SECRETO_VID, self.dir, registro=lambda *_: None)
        return v, esperas

    def test_programado_a_mitad_se_dice_y_no_se_reintenta(self):
        from shorts import largos
        clave = self.poner(estado="pedido", ideas=[])
        for err in (f"ERROR: [youtube] {SECRETO_VID}: Private video. Sign in if you've been granted access", "ERROR: HTTP Error 500"):
            self.info["privacidad"] = "unlisted"
            self.mandados.clear()
            v, esperas = self._procesar(err, tras="private")
            self.assertEqual((v["estado"], v["error"]), ("error", "el vídeo pasó a privado o programado"))
            self.assertNotIn("reintentos", v)
            self.assertEqual(len(self.mandados), 1)
            self.assertIn("ha pasado a privado o programado", self.mandados[0])
            self.assertNotIn("limitando", self.mandados[0])
            if "Private" in err:
                self.assertEqual(esperas, [])                    # a la primera, sin esperar entre intentos
        self.assertNotIn(SECRETO_VID, self.crudo())
        # Cuando se publique, la ronda lo coge como nuevo (es lo que promete el mensaje)
        e = est.cargar(self.ruta)
        self.assertEqual(e["vods"][clave]["estado"], "error")
        hechos, luego = largos._ya_preparados(e, [dict(self.info, privacidad="public")])
        self.assertEqual((hechos, luego), (set(), set()))
        # Y si de verdad es YouTube quien limita, se sigue diciendo eso
        self.info["privacidad"] = "unlisted"
        self.mandados.clear()
        self.poner(estado="pedido", ideas=[])
        v, _ = self._procesar("ERROR: Sign in to confirm you're not a bot")
        self.assertEqual(v["estado"], "esperando")
        self.assertIn("limitando", self.mandados[0])

    def test_ya_programado_al_arrancar_cierra_el_pedido(self):
        from shorts import largos, principal
        clave = self.poner(estado="pedido", ideas=[], pedido_en=est.iso(est.ahora() - timedelta(hours=9)))
        self.info["privacidad"] = "private"
        with mock.patch.object(largos, "canal_principal", lambda c: "UCx"):
            self.assertFalse(largos.preparar_largo(self.conf, SECRETO_VID, registro=lambda *_: None, ruta_estado=self.ruta))
        v = est.cargar(self.ruta)["vods"][clave]
        self.assertEqual(v["estado"], "error")
        self.assertNotIn("pedido_en", v)
        e = est.cargar(self.ruta)
        principal._pedidos_colgados(e)
        self.assertEqual(len(self.mandados), 1)                  # solo el aviso de que es privado
        # Con ideas de antes, las conserva y siguen valiendo
        clave = self.poner(self.idea(estado="propuesta"), estado="pedido")
        largos._cerrar_pedido(self.ruta, SECRETO_VID, "x")
        self.assertEqual(est.cargar(self.ruta)["vods"][clave]["estado"], "ideas")

    def test_cambio_de_clave_se_avisa_una_vez(self):
        from shorts import ordenes, principal
        clave = self.poner(self.idea(tiktok="pedido"), self.idea(172, estado="subida", youtube="x"), estado="esperando",
                           aviso_pendiente=True, siguiente=est.iso(est.ahora()))
        antes = self.crudo()
        e = est.cargar(self.ruta)
        principal._ocultos_ilegibles(e)                          # con la clave de siempre, nada
        with mock.patch.dict(os.environ, {"YT_CLIENT_SECRET": ""}):   # sin clave en este paso, tampoco
            e2 = est.cargar(self.ruta)
            principal._ocultos_ilegibles(e2)
            self.assertEqual(e2["vods"][clave]["estado"], "esperando")
        self.assertEqual(self.mandados, [])
        with mock.patch.dict(os.environ, {"YT_CLIENT_SECRET": "otra-clave", "RONDA_DE": ""}), \
                mock.patch.object(ordenes, "mensajes_nuevos", lambda o: ([], o)), \
                mock.patch.object(principal, "_subidas_youtube", lambda **k: None), \
                mock.patch.object(principal, "_videos_largos", lambda *a, **k: None), \
                mock.patch.object(principal, "_rendimiento_semanal", lambda *a, **k: None):
            for _ in range(2):                                   # (por la ronda de verdad, dos veces)
                principal.leer_ordenes(self.conf, self.ruta)
            v = est.cargar(self.ruta)["vods"][clave]
        self.assertEqual(len(self.mandados), 1)
        self.assertIn("YT_CLIENT_SECRET", self.mandados[0])
        self.assertEqual((v["estado"], v["motivo"]), ("error", "clave"))
        self.assertEqual([i["estado"] for i in v["ideas"]], ["frenada", "subida"])
        self.assertNotIn("tiktok", v["ideas"][0])
        for k in ("siguiente", "aviso_pendiente"):
            self.assertNotIn(k, v)
        cifrado = json.loads(antes)["vods"][clave]["oculto_enc"]
        self.assertIn(cifrado, self.crudo())                     # lo cifrado se queda como estaba


class TestRegistroYAislamiento(unittest.TestCase):
    def test_info_video_distingue_la_cuota_de_un_video_que_no_esta(self):
        from shorts import largos, youtube
        with mock.patch.object(largos.red, "pedir", lambda *a, **k: resp(403, {"error": {"errors": [{"reason": "quotaExceeded"}]}})):
            with self.assertRaises(youtube.FalloYouTube) as c:
                largos.info_video("t", "abcdefghijk")
            self.assertTrue(youtube.sin_cuota(c.exception))
            with self.assertRaises(youtube.FalloYouTube) as c:   # (la primera petición de cada subida)
                youtube.canal_del_token("t")
            self.assertTrue(youtube.sin_cuota(c.exception))
        with mock.patch.object(largos.red, "pedir", lambda *a, **k: resp(404, {})):
            self.assertIsNone(largos.info_video("t", "abcdefghijk"))

    def test_avisos_de_bloqueo_sin_id_en_el_estado(self):
        from shorts import ordenes, principal
        mandados, e = [], {"vods": {}}
        x = {"id": "Programado1", "bloqueo": "rechazado", "titulo": "T", "segundos": 50, "publicar_en": None}
        with mock.patch.object(ordenes, "mandar", lambda m, **k: mandados.append(m) or True):
            principal._avisar_bloqueos(e, [x])
            principal._avisar_bloqueos(e, [x])
        self.assertEqual(len(mandados), 1)
        self.assertIn("Programado1", mandados[0])                # (al grupo privado, con su enlace)
        self.assertNotIn("Programado1", json.dumps(e))

    def test_registro_sin_horas_de_lo_programado(self):
        import io
        from contextlib import redirect_stdout
        from shorts import ordenes, principal
        ruta = os.path.join(tempfile.mkdtemp(), "e.json")
        self.addCleanup(shutil.rmtree, os.path.dirname(ruta), ignore_errors=True)
        est.guardar({"vods": {}}, ruta)
        sale = (est.ahora() + timedelta(days=2)).replace(hour=17, minute=37, second=0)

        def sub(i, seg, mas):
            return {"id": i, "titulo": "Secreto " + i, "segundos": seg, "publicar_en": est.iso(sale + timedelta(minutes=mas)),
                    "publicado": est.iso(est.ahora()), "privacidad": "private", "canal": "principal", "bloqueo": "", "directo": False,
                    "emision": "none", "duracion": "PT10M", "estreno": False}
        subidas = [sub("LargoSecret", 900, 0), sub("ShortSecret", 40, 20)]
        mandados, out = [], io.StringIO()
        with mock.patch.object(principal, "_subidas_youtube", lambda **k: subidas), redirect_stdout(out), \
                mock.patch.object(ordenes, "mandar", lambda m, **k: mandados.append(m) or True):
            principal.calendario(CONF, ruta)
            principal._avisar_choques(est.cargar(ruta), subidas)
        texto = out.getvalue()
        self.assertIn("[calendario] ⚠️ 1 choque(s)", texto)
        self.assertIn("aviso de choque", texto)
        self.assertNotRegex(texto, r"\d{1,2}:\d{2}")             # ninguna hora
        self.assertNotIn("🎬", texto)
        self.assertNotIn("ecret", texto)
        self.assertEqual(len(mandados), 2)                       # el detalle, a Telegram

    def test_ningun_programa_externo_hereda_los_secretos(self):
        import ast
        import glob
        from shorts import red
        raiz = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        n_total = 0
        for ruta in glob.glob(os.path.join(raiz, "shorts", "*.py")):
            with open(ruta, encoding="utf-8") as f:
                arbol = ast.parse(f.read())
            for n in ast.walk(arbol):
                if isinstance(n, ast.Call) and ast.unparse(n.func) in ("subprocess.run", "subprocess.Popen", "subprocess.call",
                                                                       "subprocess.check_output", "os.system", "os.popen"):
                    n_total += 1
                    env = " ".join(ast.unparse(k.value) for k in n.keywords if k.arg == "env")
                    self.assertIn("red.entorno_minimo()", env, f"{os.path.basename(ruta)}:{n.lineno}")
                    self.assertNotIn("os.environ", env)
        self.assertGreater(n_total, 25)
        with mock.patch.dict(os.environ, {"YT_REFRESH_TOKEN": "x", "GH_TOKEN": "x", "TELEGRAM_ORDENES_TOKEN": "x", "PATH": "/bin"}):
            self.assertLess(set(red.entorno_minimo()), set(red.ENTORNO) | {""})

    def test_quien_lee_las_ordenes_no_instala_nada(self):
        import yaml
        wf = yaml.safe_load(_leer_repo(".github", "workflows", "shorts.yml"))
        leer, montar = wf["jobs"]["ordenes"], wf["jobs"]["montar"]
        for no in ("instalar.sh", "pip", "setup-python", "yt-proxy", "actions/cache", "GEMINI"):
            self.assertNotIn(no, json.dumps(leer["steps"]))
        # Lanzar trabajos y la clave de cacharrear-idiomas, solo ahí
        self.assertEqual([j for j, d in wf["jobs"].items() if (d.get("permissions") or {}).get("actions") == "write"], ["ordenes"])
        self.assertEqual([j for j, d in wf["jobs"].items() if "IDIOMAS_DISPATCH_TOKEN" in json.dumps(d)], ["ordenes"])
        self.assertIn("instalar.sh", json.dumps(montar["steps"]))
        self.assertEqual(montar["needs"], "ordenes")
        # La misma cola y sin perder a nadie; y que no se salte cuando «mirar» se salta
        for j in (leer, montar):
            self.assertEqual(j["concurrency"], {"group": "shorts-ordenes", "cancel-in-progress": False, "queue": "max"})
        self.assertIn("!cancelled()", montar["if"])
        self.assertIn("needs.ordenes.result == 'success'", montar["if"])
        self.assertNotIn("steps.leer", json.dumps(montar))
        self.assertEqual(set(leer["outputs"]), {"montar", "procesar", "vod"})
        self.assertGreater(montar["timeout-minutes"], sum(p.get("timeout-minutes", 0) for p in montar["steps"]) + 10)

    def test_librerias_fijadas_con_hash(self):
        bloques = re.split(r"\n(?=[a-z])", re.sub(r"(?m)^\s*#.*\n", "", _leer_repo("requirements.txt")).strip())
        nombres = {b.split("==")[0] for b in bloques}
        for b in bloques:
            self.assertRegex(b, r"^[a-z0-9-]+==[\w.]+ ")
            self.assertIn("--hash=sha256:", b)
        self.assertLessEqual({"numpy", "opencv-python-headless", "nudenet", "onnxruntime", "bgutil-ytdlp-pot-provider"}, nombres)


class TestPausaYouTube(BaseOculto):
    """YouTube limita la conexión de casa: una pausa común, sin fallos, con un solo aviso y sin perder ninguna hora."""
    ROBOT = "ERROR: [youtube] {}: Sign in to confirm you’re not a bot."

    def setUp(self):
        super().setUp()
        from shorts import fuente, principal
        fuente.CONEXION.update(bajado=False, bloqueado=False, pausa=False, pedidos=0, tokens=0)
        self.reloj = datetime(2030, 1, 10, 12, 0, tzinfo=timezone.utc)
        self.intentos, self.subidos, self.nuevos, self.bloqueo, self.salida = [], [], [], True, ""
        mas = [mock.patch.object(est, "ahora", lambda: self.reloj),
               mock.patch.object(principal, "_subidas_youtube", lambda **k: []),
               mock.patch.object(principal, "_aviso_proxy", lambda *a: None)]
        for p in mas:
            p.start()
            self.addCleanup(p.stop)
        self.addCleanup(lambda: fuente.CONEXION.update(bajado=False, bloqueado=False, pausa=False))

    def publico(self, *ideas, yt="VIDpublico1", **campos):
        e = est.cargar(self.ruta)
        e.setdefault("vods", {})[f"yt:{yt}"] = dict(
            {"estado": "ideas", "titulo": "Un vídeo", "youtube_largo": yt, "ideas": list(ideas),
             "actualizado": est.iso(self.reloj)}, **campos)
        est.guardar(e, self.ruta)
        return f"yt:{yt}"

    def a_las(self, horas):
        return est.iso(self.reloj + timedelta(hours=horas))

    def estado(self):
        return est.cargar(self.ruta)

    def latido(self):
        return self.estado().get("latido") or {}

    def ronda(self, conf=None):
        """Una ronda de «montar», con yt-dlp simulado (el resto de la descarga es el de verdad)."""
        import io
        from contextlib import redirect_stdout
        from shorts import fuente, largos, montaje, principal, youtube

        def ytdlp(args, timeout, stats_pot=None):
            self.intentos.append(args)
            if self.bloqueo:
                fuente.CONEXION.update(pedidos=3, tokens=2)
                raise fuente.FalloFuente(self.ROBOT.format(args[-1][-11:]))
            open(args[args.index("-o") + 1].replace("%(ext)s", "mp4"), "wb").close()
        antes, sale = len(self.intentos), io.StringIO()
        with redirect_stdout(sale), mock.patch.object(fuente, "_ytdlp", ytdlp), mock.patch("time.sleep", lambda s: None), \
                mock.patch.object(fuente, "_segmentar", lambda *a: "l.m3u8"), \
                mock.patch.object(fuente, "_codec_y_alto", lambda a: ("h264", 1080)), \
                mock.patch.object(largos, "subtitulos_tramo", lambda *a: {"subtitulos": [[0, 1, "x"]]}), \
                mock.patch.object(montaje, "montar_trozos", lambda *a, **k: None), \
                mock.patch.object(youtube, "subir", lambda t, a, m: self.subidos.append(m) or "ShortSubid1"):
            principal.montar_ordenes(conf or self.conf, self.ruta, self.dir)
        self.salida += sale.getvalue()
        return len(self.intentos) - antes

    def leer(self, *textos):
        """Una ronda de «ordenes»; devuelve lo que deja en GITHUB_OUTPUT."""
        import io
        from contextlib import redirect_stdout
        from shorts import largos, ordenes, principal
        dejado, sale = {}, io.StringIO()
        with redirect_stdout(sale), mock.patch.object(ordenes, "mensajes_nuevos", lambda o: (list(textos), 5)), \
                mock.patch.object(principal, "salida_github", lambda k, v: dejado.update({k: v})), \
                mock.patch.object(largos, "nuevos", lambda *a: self.nuevos.append(1) or []):
            principal.leer_ordenes(self.conf, self.ruta)
        self.salida += sale.getvalue()
        return dejado

    def test_un_bloqueo_frena_toda_la_cola_con_un_intento_y_un_aviso(self):
        from shorts import ordenes
        a = self.publico(self.idea(311, titulo="Uno", publicar_en=self.a_las(30)), self.idea(312, titulo="Dos"))
        b = self.publico(self.idea(321, titulo="Tres"), yt="VIDpublico2")
        self.assertEqual(self.leer().get("montar"), "si")       # (sin pausa, a montar)
        self.assertEqual(self.ronda(), 1)
        self.assertEqual(len(self.mandados), 1)
        self.assertIn("311, 312, 321", self.mandados[0])
        for clave, n in ((a, 311), (a, 312), (b, 321)):
            i = self.ideas(clave)[n]
            self.assertEqual((i["estado"], i.get("fallos"), i["reintentar_en"]), ("en_cola", None, self.a_las(1)))
        self.assertEqual(self.latido()["pausa_youtube_hasta"], self.a_las(1))
        self.assertIn("YouTube limita la conexión de casa; lo pruebo", ordenes.texto_cola(self.estado(), []))
        # Mientras dura, ni intentos, ni avisos, ni trabajo de montar
        for _ in range(5):
            self.reloj += timedelta(minutes=10)
            self.assertNotEqual(self.leer().get("montar"), "si")
            self.assertEqual(self.ronda(), 0)
        self.assertEqual(len(self.mandados), 1)
        self.reloj += timedelta(minutes=11)
        self.assertEqual(self.leer().get("montar"), "si")       # (acabada, se vuelve a probar)

    def test_primero_una_hora_y_luego_cada_tres_sin_repetir_el_aviso(self):
        clave = self.publico(self.idea(311, publicar_en=self.a_las(40)))
        self.ronda()
        for paso, espera in ((61, 3), (181, 3), (181, 3)):
            self.reloj += timedelta(minutes=paso)
            self.assertEqual(self.ronda(), 1)
            self.assertEqual(self.latido()["pausa_youtube_hasta"], self.a_las(espera))
        self.assertEqual(self.latido()["pausa_youtube_veces"], 4)
        self.assertEqual(len(self.mandados), 1)
        self.assertNotIn("fallos", self.ideas(clave)[311])
        # Se pasa: se sube a su hora, se limpia la pausa y queda apuntado cuánto duró
        self.reloj += timedelta(minutes=181)
        self.bloqueo = False
        self.assertEqual(self.ronda(), 1)
        i = self.ideas(clave)[311]
        self.assertEqual(i["estado"], "programada")
        self.assertFalse({"limitada_desde", "esperaba", "reintentar_en", "error"} & set(i))
        self.assertEqual([k for k in self.latido() if k.startswith("pausa_")], ["pausa_youtube_modificada"])
        self.assertEqual(self.latido()["youtube_bajada"], est.iso(self.reloj))
        self.assertIn("604 min desde el primer bloqueo, 4 seguido(s)", self.salida)
        self.assertIn("PO tokens: pedidos 3, obtenidos 2", self.salida)
        self.assertIn("bajado con el cliente normal: h264 1080p", self.salida)

    def test_otro_bloqueo_dias_despues_empieza_de_cero_y_avisa(self):
        self.publico(self.idea(311))
        self.ronda()
        e = self.estado()
        e["vods"]["yt:VIDpublico1"]["ideas"] = [self.idea(312)]
        est.guardar(e, self.ruta)
        self.reloj += timedelta(days=2)
        self.ronda()
        self.assertEqual((self.latido()["pausa_youtube_veces"], self.latido()["pausa_youtube_hasta"]), (1, self.a_las(1)))
        self.assertEqual(len(self.mandados), 2)

    def test_se_apura_hasta_media_hora_antes_y_se_devuelve(self):
        clave = self.publico(self.idea(311, publicar_en=self.a_las(2.5)), self.idea(312, publicar_en=self.a_las(48)))
        self.ronda()
        self.reloj += timedelta(minutes=61)
        self.assertEqual(self.ronda(), 1)
        self.assertEqual(self.latido()["pausa_youtube_hasta"], est.iso(datetime(2030, 1, 10, 14, 0, tzinfo=timezone.utc)))
        self.reloj = datetime(2030, 1, 10, 14, 1, tzinfo=timezone.utc)
        self.assertEqual(self.ronda(), 1)
        i = self.ideas(clave)
        self.assertEqual((i[311]["estado"], i[312]["estado"]), ("propuesta", "en_cola"))
        self.assertNotIn("publicar_en", i[311])
        self.assertIn("/subir 311", self.mandados[-1])
        self.assertEqual(len(self.mandados), 2)             # el del bloqueo y el de devolverla
        self.assertEqual(self.latido()["pausa_youtube_hasta"], self.a_las(3))
        self.assertEqual(self.subidos, [])

    def test_si_se_pasa_la_hora_no_se_publica(self):
        clave = self.publico(self.idea(311, publicar_en=self.a_las(3)))
        self.ronda()
        self.reloj += timedelta(hours=5)                # (GitHub estuvo sin rondas)
        self.bloqueo = False
        self.ronda()
        self.assertEqual((self.subidos, self.ideas(clave)[311]["estado"]), ([], "propuesta"))

    def test_las_de_ya_esperan_un_dia_como_mucho(self):
        clave = self.publico(self.idea(311))
        self.ronda()
        for _ in range(9):
            self.reloj += timedelta(minutes=181)
            self.ronda()
        self.assertEqual(self.ideas(clave)[311]["estado"], "propuesta")
        self.assertEqual(len(self.mandados), 2)

    def test_lo_pedido_en_pausa_espera_y_puede_adelantar_el_intento(self):
        self.publico(self.idea(311), dict(self.idea(312), estado="propuesta"), dict(self.idea(313), estado="propuesta"))
        self.ronda()
        self.reloj += timedelta(minutes=61)
        self.ronda()                                    # (pausa de 3 h, hasta las 16:01)
        self.reloj += timedelta(minutes=5)
        self.assertNotEqual(self.leer("/subir 312 ya").get("montar"), "si")
        self.assertEqual(self.ideas("yt:VIDpublico1")[312]["reintentar_en"], self.latido()["pausa_youtube_hasta"])
        self.leer("/subir 313 10/1/2030 16:00")         # (15:00 UTC: se prueba a las 14:30)
        self.assertEqual(self.latido()["pausa_youtube_hasta"], "2030-01-10T14:30:00Z")
        self.assertEqual({i["reintentar_en"] for i in self.ideas("yt:VIDpublico1").values()}, {"2030-01-10T14:30:00Z"})
        self.assertEqual(self.ronda(), 0)

    def test_lo_automatico_tambien_espera(self):
        self.publico(self.idea(311))
        self.nuevos = []
        self.leer()
        self.assertEqual(len(self.nuevos), 1)
        self.ronda()
        self.reloj += timedelta(minutes=40)
        self.leer()
        self.assertEqual(len(self.nuevos), 1)
        self.reloj += timedelta(minutes=30)
        self.leer()
        self.assertEqual(len(self.nuevos), 2)

    def test_tiktok_espera_sin_contar_fallo(self):
        clave = self.publico(dict(self.idea(311), estado="programada", youtube="ShortSubid1", tiktok="pedido"),
                             dict(self.idea(312), estado="programada", youtube="ShortSubid2", tiktok="pedido"))
        self.assertEqual(self.ronda(), 1)
        for i in self.ideas(clave).values():
            self.assertEqual((i["tiktok"], i["tiktok_reintentar"], i.get("tiktok_fallos")), ("pedido", self.a_las(1), None))
        self.assertEqual(len(self.mandados), 1)
        self.assertEqual(self.ronda(), 0)

    def test_oculto_ni_id_ni_titulo_en_registro_ni_estado(self):
        clave = self.poner(self.idea(171, publicar_en=self.a_las(30)))
        self.ronda()
        self.reloj += timedelta(minutes=10)
        self.leer()
        self.reloj += timedelta(minutes=60)
        self.ronda()
        self.assertIn("YouTube limita la conexión de casa", self.salida)
        publico = self.crudo() + "\n".join(x for x in self.salida.splitlines() if not x.startswith("::add-mask::"))
        for secreto in SECRETOS:
            self.assertNotIn(secreto.lower(), publico.lower())
        i = json.loads(self.crudo())["vods"][clave]["ideas"][0]
        self.assertEqual(i["error"], "YouTube limita la conexión")
        self.assertNotIn("limitada_desde", i)               # (cifrado, con lo demás)
        lat = json.loads(self.crudo())["latido"]
        for k, v in lat.items():
            if k.startswith("pausa_") or k == "youtube_bajada":
                self.assertRegex(str(v), r"^(20\d\d-\d\d-\d\dT\d\d:\d\d:\d\dZ|\d+|True)$")
        self.assertEqual(len(self.mandados), 1)
        self.assertNotIn(SECRETO_TIT, self.mandados[0])

    def test_los_demas_fallos_siguen_igual(self):
        from shorts import montaje, largos
        clave = self.publico(self.idea(311))

        def rompe(*a, **k):
            raise montaje.FalloMontaje("ffmpeg")
        with mock.patch.object(largos, "_montar_idea", rompe):
            self.ronda()
        self.assertEqual((self.ideas(clave)[311]["fallos"], self.ideas(clave)[311]["reintentar_en"]), (1, self.a_las(0.5)))
        self.assertNotIn("pausa_youtube_hasta", self.latido())

    def test_subir_nunca_prueba_mweb(self):
        self.publico(self.idea(311))
        self.ronda()
        self.assertEqual(len(self.intentos), 1)
        self.assertFalse(any("player_client" in str(a) for a in self.intentos[0]))

    def test_si_telegram_no_responde_el_aviso_sale_luego(self):
        from shorts import ordenes
        self.publico(self.idea(311))
        with mock.patch.object(ordenes, "mandar", lambda *a, **k: False):
            self.ronda()
        self.leer()
        self.leer()
        self.assertEqual(len(self.mandados), 1)

    def test_directo_solo_de_youtube_espera_y_el_de_twitch_sigue(self):
        from shorts import fuente, twitch
        fuente.CONEXION["pausa"] = True
        with mock.patch.object(twitch, "urls_hls", lambda v: {"video": "t", "audio": "t"}):
            with self.assertRaises(fuente.Bloqueado):
                fuente.urls(self.conf, {"id": "ytd-VIDpublico1"}, {}, 1, 2, lambda *_: None)
            u = fuente.urls(dict(self.conf, fuente_directos="youtube"), {"id": "123"}, {}, 1, 2, lambda *_: None)
            self.assertEqual(u["fuente"], "twitch")
        self.assertTrue(fuente.es_bloqueo(fuente.Bloqueado("x")))
        self.assertFalse(fuente.es_bloqueo(fuente.FalloFuente("HTTP Error 403")))
        self.assertFalse(fuente.es_bloqueo(RuntimeError("not a bot")))

    def test_directo_bloqueado_espera_sin_contar_fallo(self):
        from shorts import fuente, principal, youtube
        e = self.estado()
        e["vods"]["ytd-VIDpublico1"] = {"estado": "ideas", "titulo": "Directo", "ideas": [self.idea(401), self.idea(402)],
                                        "actualizado": est.iso(self.reloj)}
        est.guardar(e, self.ruta)
        pedidos = []

        def urls(*a, **k):
            pedidos.append(1)
            fuente.CONEXION["bloqueado"] = True
            raise fuente.Bloqueado("YouTube limita la conexión de casa")
        with mock.patch.object(fuente, "urls", urls), mock.patch.object(youtube, "token_acceso", lambda *a: "t"), \
                mock.patch.object(youtube, "comprobar_canal", lambda *a: None), \
                mock.patch.object(principal, "_buscar_vod", side_effect=RuntimeError("no")), \
                mock.patch.object(principal, "_alinear_youtube", lambda *a: None):
            self.ronda()
        self.assertEqual(len(pedidos), 1)
        for i in self.ideas("ytd-VIDpublico1").values():
            self.assertEqual((i["estado"], i.get("fallos"), i["reintentar_en"]), ("en_cola", None, self.a_las(1)))
        self.assertEqual(len(self.mandados), 1)

    def test_ytdlp_va_despacio(self):
        from shorts import fuente
        ordenes_vistas = []

        def run(cmd, **k):
            ordenes_vistas.append(cmd)
            return mock.Mock(returncode=0, stdout="", stderr="")
        with mock.patch.object(fuente.shutil, "which", lambda x: "/x"), mock.patch.object(fuente.subprocess, "run", run):
            fuente._ytdlp(["-F", "x"], timeout=5)
        cmd = ordenes_vistas[0]
        self.assertEqual(cmd[cmd.index("--sleep-requests") + 1], "2")
        self.assertEqual((cmd.count("--concurrent-fragments"), cmd[cmd.index("--concurrent-fragments") + 1]), (1, "2"))

    def test_mezcla_de_la_pausa(self):
        import importlib.util
        spec = importlib.util.spec_from_file_location("mezclar_p", os.path.join(
            os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "herramientas", "mezclar.py"))
        m = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(m)
        p = {"pausa_youtube_hasta": "2030-01-10T13:00:00Z"}
        largo = {"pausa_youtube_hasta": "2030-01-10T16:00:00Z"}
        self.assertEqual(m.mezclar({"latido": {}}, {"latido": p}, {"latido": largo})["latido"], largo)
        self.assertEqual(m.mezclar({"latido": p}, {"latido": {}}, {"latido": p})["latido"], {})   # levantada: no vuelve
        self.assertEqual(m.mezclar({"latido": p}, {"latido": p}, {"latido": largo})["latido"], largo)
    def test_dos_trabajos_a_la_vez_gana_la_pausa_mas_nueva_entera(self):
        import importlib.util
        spec = importlib.util.spec_from_file_location("mezclar_q", os.path.join(
            os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "herramientas", "mezclar.py"))
        m = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(m)
        from shorts import pausa
        callado = lambda *_: None  # noqa: E731

        def en(minuto, hacer, base):
            e = copy.deepcopy(base)
            hacer(e, self.reloj + timedelta(minutes=minuto), callado)
            return e
        nada = {"vods": {}, "latido": {"cron": "2030-01-10T11:00:00Z"}}
        parada = en(0, pausa.anotar, nada)
        levantada, vieja = en(70, pausa.levantar, parada), en(61, pausa.anotar, parada)
        self.assertEqual(vieja["latido"]["pausa_youtube_veces"], 2)
        for mio, suyo in ((vieja, levantada), (levantada, vieja)):              # (da igual quién guarde el último)
            lat = m.mezclar(parada, mio, suyo)["latido"]
            self.assertIsNone(pausa.activa({"latido": lat}, self.reloj + timedelta(minutes=71)))
            self.assertEqual({k for k in lat if k.startswith("pausa_")}, {"pausa_youtube_modificada"})
            self.assertEqual(lat["cron"], "2030-01-10T11:00:00Z")               # (lo demás de «latido», como siempre)
            self.assertEqual(lat["youtube_bajada"], levantada["latido"]["youtube_bajada"])
        # Y un bloqueo más nuevo que la descarga buena sí manda, entero
        nueva = en(75, pausa.anotar, parada)
        for mio, suyo in ((nueva, levantada), (levantada, nueva)):
            lat = m.mezclar(parada, mio, suyo)["latido"]
            self.assertEqual({k: x for k, x in lat.items() if k.startswith("pausa_")},
                             {k: x for k, x in nueva["latido"].items() if k.startswith("pausa_")})
        # Si solo la tocó uno, la suya; y el aviso ya dado de una misma racha no se pierde (ni se repite)
        self.assertEqual(m.mezclar(parada, dict(parada, telegram=1), levantada)["latido"], levantada["latido"])
        avisada = copy.deepcopy(parada)
        avisada["latido"]["pausa_youtube_avisada"] = True
        self.assertTrue(m.mezclar(parada, vieja, avisada)["latido"]["pausa_youtube_avisada"])
        self.assertEqual(m.mezclar(parada, vieja, avisada)["latido"]["pausa_youtube_veces"], 2)

    def test_el_sello_es_de_cuando_paso_no_de_cuando_se_guarda(self):
        from shorts import fuente, pausa
        paso = self.reloj
        fuente.CONEXION["bajado"] = paso
        self.reloj += timedelta(minutes=50)                                     # (el trabajo acaba mucho después)
        pausa.al_acabar(self.ruta, lambda *_: None)
        self.assertEqual((self.latido()["pausa_youtube_modificada"], self.latido()["youtube_bajada"]),
                         (est.iso(paso), est.iso(paso)))
        self.publico(self.idea(311))
        self.ronda()
        self.assertEqual(self.latido()["pausa_youtube_modificada"], est.iso(self.reloj))
        self.reloj += timedelta(minutes=61)                                     # (y las descargas de verdad la apuntan)
        self.bloqueo, horas = False, []
        with mock.patch.object(pausa, "levantar", lambda e, cuando, registro: horas.append(cuando)):
            self.ronda()
        self.assertEqual(horas, [self.reloj])

    def test_una_fecha_estropeada_no_bloquea_la_cola(self):
        from shorts import pausa
        bien = self.a_las(3)
        self.assertIsNotNone(pausa.activa({"latido": {"pausa_youtube_hasta": bien}}))
        for mala in ("", None, "mañana", "2030-13-45T99:00:00Z", 5, [], {}, "0001-01-01T00:00:00+14:00",
                     "9999-12-31T23:59:59-14:00", "9999-01-01T00:00:00Z", self.a_las(48)):
            self.assertIsNone(pausa.activa({"latido": {"pausa_youtube_hasta": mala}}), mala)
        for e in ({}, {"latido": None}, {"latido": "x"}, {"latido": {}}):
            self.assertIsNone(pausa.activa(e))
        self.publico(self.idea(311))
        e = self.estado()
        e["latido"] = {"pausa_youtube_hasta": "rota", "pausa_youtube_veces": "x", "pausa_youtube_desde": 7}
        est.guardar(e, self.ruta)
        self.assertEqual(self.leer().get("montar"), "si")
        self.assertEqual(self.ronda(), 1)                                       # (y el siguiente bloqueo, normal)
        self.assertEqual((self.latido()["pausa_youtube_veces"], self.latido()["pausa_youtube_hasta"]), (1, self.a_las(1)))
        e = self.estado()                                                       # (a media racha, una cuenta rota)
        e["latido"]["pausa_youtube_veces"] = "x"
        self.reloj += timedelta(minutes=61)
        pausa.anotar(e, registro=lambda *_: None)
        self.assertEqual(e["latido"]["pausa_youtube_veces"], 1)


class TestWhisperPorPartes(BaseOculto):
    """El cupo gratis de Whisper (1800 s de audio por hora): esperar, guardar lo hecho y seguir en otro trabajo."""

    def setUp(self):
        super().setUp()
        from shorts import fuente, largos
        self.reloj, self.libre, self.cupo_en = 1_900_000_000.0, 1800.0, 1_900_000_000.0
        self.trozos, self.dormidos, self.listo, self.bajadas, self.salida = [], [], [], [], ""
        self.minutos, self.fallo, self.subs = 45, None, []
        fuente.CONEXION.update(bajado=False, bloqueado=False, pausa=False)

        def proponer(conf, v, frases, ctx, registro=print, gustos=""):
            self.listo.append(frases)
            return []

        def subtitulos(yt, carpeta, registro=print, intentos=4):
            self.subs.append(intentos)
            return []
        for p in (mock.patch("time.time", lambda: self.reloj), mock.patch("time.sleep", self.dormir),
                  mock.patch.object(est, "ahora", lambda: datetime.fromtimestamp(int(self.reloj), timezone.utc)),
                  mock.patch.object(red, "FALSO", self.whisper),
                  mock.patch.object(largos.subprocess, "run", self.ffmpeg),
                  mock.patch.object(largos, "subtitulos_del_video", subtitulos),
                  mock.patch.object(largos, "bajar_para_mirar", lambda *a: self.bajadas.append(1) or "l.m3u8"),
                  mock.patch.object(largos, "proponer", proponer)):
            p.start()
            self.addCleanup(p.stop)

    def dormir(self, s):
        self.dormidos.append(s)
        self.reloj += s

    def ffmpeg(self, cmd, **k):
        if cmd[0] == "ffprobe":
            with open(cmd[-1]) as f:
                return mock.Mock(returncode=0, stdout=f.read().split()[1], stderr="")
        paso, falta, n = float(cmd[cmd.index("-segment_time") + 1]), self.minutos * 60.0, 0
        while falta > 0:
            with open(cmd[-1] % n, "w") as f:
                f.write(f"trozo={n} {min(paso, falta):.1f} fin")
            falta, n = falta - paso, n + 1
        return mock.Mock(returncode=0, stdout="", stderr="")

    def whisper(self, url, cab, datos, metodo):
        """Groq de mentira: un depósito de segundos de audio que se rellena poco a poco."""
        self.assertIn("audio/transcriptions", url)
        if self.fallo:
            return self.fallo
        n, dur = re.search(rb"trozo=(\d+) ([\d.]+) fin", datos).groups()
        n, dur = int(n), float(dur)
        self.libre = min(1800.0, self.libre + (self.reloj - self.cupo_en) * 0.5)
        self.cupo_en = self.reloj
        if dur > self.libre + 0.01:
            s = (dur - self.libre) / 0.5
            return resp(429, {"error": {"message": f"Rate limit reached (ASH). Please try again in {int(s // 60)}m"
                                                   f"{s % 60:.1f}s. Need more?"}}, {"Retry-After": str(int(s))})
        self.libre -= dur
        self.trozos.append(n)
        segs = [{"start": 5.0 * k, "end": 5.0 * k + 5, "no_speech_prob": 0,
                 "text": f"{SECRETO_DICHO} trozo {n} parte {k}"} for k in range(int(dur // 5))]
        return resp(200, {"segments": segs, "words": [{"start": 1.0, "end": 1.5, "word": f"plateado{n}"}]})

    def transcribir(self, minutos=20, **k):
        from shorts import largos
        self.minutos = minutos
        return largos.transcribir("l.m3u8", tempfile.mkdtemp(dir=self.dir), lambda m: None, comprobar_voz=False, **k)

    def procesar(self):
        import io
        from contextlib import redirect_stdout
        from shorts import largos
        buf = io.StringIO()
        with redirect_stdout(buf):
            largos.procesar(self.conf, self.ruta, self.info["id"], self.dir, base=250)
        self.salida += buf.getvalue()
        return next(iter(est.cargar(self.ruta)["vods"].values()))

    def publico(self):
        self.info.update(id="VIDlargo001", titulo="Un vídeo largo", privacidad="public", segundos=2700)

    def sin_rastro(self):
        todo = self.crudo() + "\n".join(x for x in self.salida.splitlines() if not x.startswith("::add-mask::"))
        for secreto in SECRETOS + ["plateado", "trozo 0 parte", '"frases"']:
            self.assertNotIn(secreto.lower(), todo.lower())

    # --- la espera --------------------------------------------------------------------------------------------
    def test_lee_la_espera_de_la_cabecera_y_del_mensaje(self):
        for cab, texto, s in (("45", "", 45), ("45s", "", 45), ("12m34.5s", "", 754.5), ("1h2m3s", "", 3723),
                              ("", "Please try again in 12m34.5s. Need more tokens?", 754.5), ("", "try again in 45s.", 45),
                              ("30", "try again in 2m0s.", 120), ("7200", "try again in 10s", 7200), ("999999", "", 86400),
                              ("", "", None), ("mañana", "nada", None), ("nan", "", None), ("-5", "", None)):
            self.assertEqual(red.segundos_espera(resp(429, texto.encode(), {"Retry-After": cab} if cab else {})), s,
                             (cab, texto))

    def test_trozos_de_diez_a_doce_minutos_y_espera_corta(self):
        from shorts import largos
        self.assertTrue(600 <= largos.TROZO_S <= 720)
        self.libre, palabras = 1000.0, []                       # (al 2.º le faltan 200 s de audio: 400 s de espera)
        frases = self.transcribir(20, palabras=palabras, limite=self.reloj + 2400)
        self.assertEqual((self.trozos, self.dormidos), ([0, 1], [402.0]))
        self.assertEqual((frases[0][0], palabras), (0.0, [(1.0, 1.5, "plateado0"), (601.0, 601.5, "plateado1")]))

    def test_espera_larga_o_que_no_cabe_guarda_lo_hecho(self):
        from shorts import largos
        for libre, limite in ((700.0, 99999), (1000.0, 300)):   # (17 min; o 7 min que ya no caben en el trabajo)
            self.libre, self.trozos = libre, []
            with self.assertRaises(largos.CupoWhisper) as c:
                self.transcribir(20, palabras=[], limite=self.reloj + limite)
            p = c.exception.progreso
            self.assertEqual((p["trozos"], self.trozos, self.dormidos), (1, [0], []))
            self.assertGreaterEqual(c.exception.espera, 1200)
            self.libre, self.trozos, palabras = 1800.0, [], []
            frases = self.transcribir(20, palabras=palabras, previo=json.loads(json.dumps(p)))
            self.assertEqual(self.trozos, [1])                  # (el primero no se repite)
            entero, todas = [], []
            self.libre, entero = 1800.0, self.transcribir(20, palabras=todas)
            self.assertEqual((frases, palabras), (entero, todas))

    def test_lo_guardado_de_otro_audio_no_vale(self):
        from shorts import largos
        self.libre = 700.0
        with self.assertRaises(largos.CupoWhisper) as c:
            self.transcribir(20)
        p = c.exception.progreso
        for minutos, cambio in ((25, {}), (20, {"trozo_s": 1200}), (20, {"frases": [[1]]}), (20, {"trozos": 9}),
                                (20, {"duraciones": [600.0, 480.0]}), (20, {"palabras": None})):
            self.libre, self.trozos = 1800.0, []
            self.transcribir(minutos, previo=dict(p, **cambio))
            self.assertEqual(self.trozos[0], 0, (minutos, cambio))

    def test_sin_dato_no_insiste_sin_fin_y_los_5xx_como_antes(self):
        from shorts import largos
        for cab, veces in ({}, [60.0, 180.0]), ({"Retry-After": "2"}, [4.0] * 3):
            self.fallo = resp(429, b"{}", cab)
            self.dormidos.clear()
            with self.assertRaises(largos.CupoWhisper):
                self.transcribir(10)
            self.assertEqual(self.dormidos, veces)
        self.fallo = resp(503)
        self.dormidos.clear()
        self.assertEqual(self.transcribir(10), [])
        self.assertEqual(self.dormidos, [20.0, 20.0])

    def test_un_tramo_para_subir_no_espera_un_cuarto_de_hora(self):
        from shorts import largos
        self.minutos, self.libre = 2, 0.0                       # (hacen falta 240 s)
        with self.assertRaises(largos.CupoWhisper):
            largos.subtitulos_tramo("l.m3u8", self.dir, lambda *_: None)
        self.assertEqual(self.dormidos, [])
        self.assertTrue(largos.subtitulos_tramo("l.m3u8", self.dir, lambda *_: None, 300)["subtitulos"])
        esperas = []
        with mock.patch.object(largos, "subtitulos_tramo", lambda l, c, r, espera: esperas.append(espera) or {}), \
                mock.patch.object(largos.fuente, "espejo", lambda *a, **k: "l"), \
                mock.patch.object(montaje, "montar_trozos", lambda *a, **k: None):
            largos._montar_idea("VIDlargo001", self.idea(), {"subtitulos": [{"t0": 0, "t1": 1, "texto": "x"}]}, "a.mp4")
            with self.assertRaises(montaje.FalloMontaje):       # (sin otros subtítulos: espera algo más)
                largos._montar_idea("VIDlargo001", self.idea(), {}, "a.mp4")
        self.assertEqual(esperas, [90, 300])

    # --- guardar y seguir en otro trabajo ---------------------------------------------------------------------
    def test_publico_de_45_min_en_dos_trabajos(self):
        self.publico()
        v = self.procesar()
        self.assertEqual((v["estado"], v["motivo"], self.trozos), ("esperando", "cupo de Whisper", [0, 1, 2]))
        self.assertFalse(est.toca(v))
        self.assertNotIn(SECRETO_DICHO, self.crudo())           # (cifrado también en uno público)
        self.assertTrue(v["parcial"].startswith("v1:"))
        from shorts import largos
        self.assertEqual(largos._leer_parcial(v, "VIDlargo001")["trozos"], 3)
        self.assertIsNone(largos._leer_parcial(v, "VIDotro0001"))
        self.assertIsNone(largos._leer_parcial({"parcial": v["parcial"][:-9]}, "VIDlargo001"))
        self.assertEqual(len(self.mandados), 1)
        self.assertIn("llevo 3 de 5 partes", self.mandados[0])
        self.reloj = est.fecha(v["siguiente"]).timestamp() + 1
        v = self.procesar()
        self.assertEqual((self.trozos, self.dormidos), ([0, 1, 2, 3, 4], []))
        self.assertEqual(v["estado"], "sin_momentos")
        self.assertFalse({"parcial", "reanudaciones"} & set(v))  # (limpio al terminar)
        self.assertEqual([f[0] for f in self.listo[0] if f[2].endswith("parte 0")], [0.0, 600.0, 1200.0, 1800.0, 2400.0])
        self.assertEqual(self.subs, [4, 1])                     # (a YouTube, la segunda vez, una sola pregunta)
        self.assertEqual(sum("cupo gratis" in m for m in self.mandados), 1)

    def test_oculto_cero_texto_en_claro_y_la_ronda_lo_relanza(self):
        from shorts import largos, principal
        v = self.procesar()
        self.assertEqual((v["estado"], v["reanudaciones"]), ("esperando", 1))
        disco = json.loads(self.crudo())["vods"][largos.huella_largo(SECRETO_VID)]
        self.assertLessEqual(set(disco), largos.discreto.V_PUBLICOS | {"priv", "ideas"})
        self.sin_rastro()
        lanzados = []
        with mock.patch.object(principal, "lanzar_directo", lambda *a, **k: lanzados.append((a, k)) or True), \
                mock.patch.object(largos, "nuevos", lambda *a: []), mock.patch.object(largos, "credenciales", lambda: True):
            for minutos, n in ((0, 0), (45, 1)):                # (cuando toca, y no antes)
                self.reloj += minutos * 60
                e = est.cargar(self.ruta)
                principal._videos_largos(e, self.conf)
                self.assertEqual(len(lanzados), n)
        self.assertTrue(lanzados[0][1]["oculto"])
        est.guardar(e, self.ruta)
        self.sin_rastro()
        v = self.procesar()
        self.assertEqual((self.trozos, v["estado"]), ([0, 1, 2, 3, 4], "sin_momentos"))
        self.assertNotIn("parcial", v)
        self.sin_rastro()

    def test_oculto_que_se_publica_a_medias_sigue_donde_iba(self):
        self.procesar()
        self.reloj += 3600
        self.info["privacidad"] = "public"
        self.procesar()
        self.assertEqual(self.trozos, [0, 1, 2, 3, 4])

    def test_tope_de_reanudaciones_y_limpieza(self):
        from shorts import largos
        self.fallo = resp(429, b"{}", {"Retry-After": "7200"})  # (el cupo del día)
        veces = 0
        while veces < 30:
            veces += 1
            v = self.procesar()
            if v["estado"] != "esperando":
                break
            self.reloj += 3 * 3600
        self.assertEqual((veces, v["estado"]), (largos.TOPE_REANUDACIONES + 1, "error"))
        self.assertFalse({"parcial", "reanudaciones"} & set(v))
        self.assertEqual(len(self.mandados), 2)
        self.sin_rastro()
        for estado, queda in (("esperando", True), ("pedido", True), ("procesando", True), ("ideas", False),
                              ("error", False), ("sin_voz", False)):
            x = {"parcial": "v1:x", "reanudaciones": 2}
            self.assertEqual("parcial" in est.marcar(x, estado), queda, estado)

    def test_sin_clave_o_con_otra_empieza_de_cero(self):
        self.publico()
        self.procesar()
        self.reloj += 7200
        with mock.patch.dict(os.environ, {"YT_CLIENT_SECRET": "otra-clave-distinta"}):
            self.procesar()
        self.assertEqual(self.trozos, [0, 1, 2, 0, 1, 2])
        self.reloj += 7200
        with mock.patch.dict(os.environ, {"YT_CLIENT_SECRET": ""}):   # (no se puede cifrar: no se guarda nada)
            v = self.procesar()
        self.assertEqual(v["estado"], "error")
        self.assertNotIn(SECRETO_DICHO, self.crudo())


class TestAjustesMenores(unittest.TestCase):
    def test_redireccion_a_otro_servidor_sin_claves(self):
        import http.server
        import threading
        vistos = {}

        class H(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                vistos[(self.server.server_port, self.path)] = dict(self.headers)
                otro = {"/dentro": "/fin", "/fuera": f"http://127.0.0.1:{b.server_port}/fin"}.get(self.path)
                self.send_response(302 if otro else 200)
                if otro:
                    self.send_header("Location", otro)
                self.send_header("Content-Length", "0")
                self.end_headers()

            def log_message(self, *a):
                pass
        a, b = (http.server.HTTPServer(("127.0.0.1", 0), H) for _ in range(2))
        for s in (a, b):
            threading.Thread(target=s.serve_forever, daemon=True).start()
            self.addCleanup(s.server_close)
            self.addCleanup(s.shutdown)
        cab = {"Authorization": "Bearer secreto", "x-goog-api-key": "secreto", "X-Otra": "sí"}
        with mock.patch.object(red, "FALSO", None), mock.patch.dict(os.environ, {"no_proxy": "*"}):
            for camino in ("/dentro", "/fuera"):
                self.assertEqual(red.pedir(f"http://127.0.0.1:{a.server_port}{camino}", cabeceras=cab).status, 200)
            self.assertEqual(red.pedir(f"http://127.0.0.1:{a.server_port}/fuera", seguir_redirecciones=False).status, 302)
        self.assertEqual(vistos[(a.server_port, "/fin")]["Authorization"], "Bearer secreto")   # (el mismo: sí)
        fuera = {k.lower(): v for k, v in vistos[(b.server_port, "/fin")].items()}
        self.assertNotIn("secreto", " ".join(fuera.values()))
        self.assertEqual(fuera["x-otra"], "sí")

    def test_workflow_los_topes_caben(self):
        import yaml
        wf = yaml.safe_load(_leer_repo(".github", "workflows", "shorts.yml"))
        for nombre, job in wf["jobs"].items():
            pasos = sum(p.get("timeout-minutes", 0) for p in job["steps"])
            if pasos:
                self.assertGreaterEqual(job["timeout-minutes"], pasos + 10, nombre)
        self.assertLess(wf["jobs"]["directo"]["timeout-minutes"], 250)          # (principal._pedidos_colgados)
        from shorts import largos                                               # (las esperas dejan sitio al resto)
        paso = next(p for p in wf["jobs"]["largo"]["steps"] if "shorts largo " in str(p.get("run")))
        self.assertGreaterEqual(paso["timeout-minutes"] - largos.ESPERAS_HASTA_MIN, 75)

    def test_workflow_el_video_pedido_no_se_ensena(self):
        import yaml
        texto = _leer_repo(".github", "workflows", "shorts.yml")
        wf = yaml.safe_load(texto)
        self.assertNotIn("inputs.vod", json.dumps(wf))                          # (ni env:, ni grupo, ni if:, ni caché)
        self.assertNotIn("github.event.inputs", texto)
        grupo = wf["concurrency"]["group"]
        self.assertIn("inputs.modo == 'directo' && format('shorts-directo-{0}', github.run_id)", grupo)
        self.assertIn("inputs.modo == 'lote' && 'shorts-lote'", grupo)
        for job, orden in (("directo", "directo-clave"), ("directo", "preparar"), ("directo", "directo-soltar"),
                           ("lote", "lote"), ("prueba", "prueba"), ("proxy", "pedido"), ("mirar", "mirar"),
                           ("calendario", "calendario")):
            run = next(p["run"] for p in wf["jobs"][job]["steps"] if f"-m shorts {orden}" in str(p.get("run")))
            self.assertNotIn("--vod", run)

    def cli(self, *args, evento=None, **env):
        import io
        from contextlib import redirect_stdout
        from shorts import __main__ as cli
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d, ignore_errors=True)
        ev, gh, buf = os.path.join(d, "ev.json"), os.path.join(d, "gh"), io.StringIO()
        with open(ev, "w", encoding="utf-8") as f:
            json.dump({"inputs": evento} if evento else {}, f)
        open(gh, "w").close()
        with mock.patch.dict(os.environ, dict({"GITHUB_EVENT_PATH": ev, "GITHUB_OUTPUT": gh, "GITHUB_ACTIONS": "true"}, **env)), \
                redirect_stdout(buf):
            cli.main(list(args))
        with open(gh, encoding="utf-8") as f:
            return f.read(), buf.getvalue()

    def test_el_video_sale_del_evento_o_de_la_linea(self):
        vistos = []

        def espia(nombre):
            return mock.patch.object(principal, nombre, lambda *a, **k: vistos.append((nombre, [x for x in a if x is not a[0]], k)))
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d, ignore_errors=True)
        ruta = os.path.join(d, "estado.json")
        with espia("prueba"), espia("lote_largos"), espia("mirar"), espia("procesar"), espia("calendario"):
            for orden, modo, vod in (("prueba", "prueba", "ytd-abcdefghijk"), ("lote", "lote", "top7-2026"),
                                     ("procesar", "directo", "2345678901"), ("calendario", "calendario", "7")):
                vistos.clear()
                self.cli(orden, "--estado", ruta, evento={"modo": modo, "vod": vod})
                self.assertIn(int(vod) if orden == "calendario" else vod, vistos[0][1])
                vistos.clear()                                                  # (en local, --vod manda)
                self.cli(orden, "--estado", ruta, "--vod", "99", evento={"modo": modo, "vod": vod})
                self.assertIn(99 if orden == "calendario" else "99", vistos[0][1])
            vistos.clear()
            self.cli("mirar", "--estado", ruta, evento={"modo": "ideas", "vod": "123"})
            self.cli("mirar", "--estado", ruta, evento={"modo": "ronda", "vod": "123"})   # (en una ronda no se fuerza nada)
            self.cli("mirar", "--estado", ruta)
            self.assertEqual([k["forzar"] for _, _, k in vistos], ["123", "", ""])
            with self.assertRaises(SystemExit):
                self.cli("procesar", "--estado", ruta, evento={"modo": "prueba", "vod": "123"})

    def test_pedido_tapado_y_clave_de_la_cache(self):
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d, ignore_errors=True)
        ruta, archivo = os.path.join(d, "estado.json"), os.path.join(d, "vod.txt")
        est.guardar({"vods": {"ytd-conocido001": {"estado": "pedido", "pedido_en": est.iso(est.ahora())}}}, ruta)
        for vod, tapado in (("https://youtu.be/abcdefghijk?t=3", "abcdefghijk"), ("abcdefghijk", "abcdefghijk"), ("", "")):
            _, sale = self.cli("pedido", "--archivo", archivo, evento={"modo": "proxy", "vod": vod})
            self.assertEqual(sale, f"::add-mask::{tapado}\n" if tapado else "")
            with open(archivo, encoding="utf-8") as f:
                self.assertEqual(f.read(), vod)
        for vod, clave in (("2345678901", "analisis-v2-2345678901"), ("ytd-conocido001", "analisis-v2-ytd-conocido001"),
                           ("ytd-ocultoNuevo", "")):                            # (uno que no está en el estado: sin caché)
            gh, sale = self.cli("directo-clave", "--estado", ruta, evento={"modo": "directo", "vod": vod})
            self.assertEqual(gh, f"cache_key={clave}\n")
        with self.assertRaises(SystemExit):
            self.cli("directo-clave", "--estado", ruta, evento={"modo": "directo", "vod": ""})
        self.cli("directo-soltar", "--estado", ruta, evento={"modo": "directo", "vod": "ytd-conocido001"})
        self.assertEqual(est.cargar(ruta)["vods"]["ytd-conocido001"]["estado"], "error")

    def test_el_mismo_directo_no_se_lanza_dos_veces(self):
        vod = {"id": "2345678901", "titulo": "Directo", "juego": "", "creado": "2026-12-20T10:00:00Z", "segundos": 7200,
               "fuente": "twitch"}
        e, lanzados, mandados = {"vods": {}}, [], []
        with mock.patch.object(twitch, "canal", lambda *a, **k: {"vods": [vod]}), \
                mock.patch.object(principal, "_directos_youtube", lambda: []), \
                mock.patch.object(principal, "candidatos_directo", lambda *a: [vod]), \
                mock.patch.object(principal.ordenes, "buscar_directo", lambda p, c: (vod, "")), \
                mock.patch.object(principal.ordenes, "mandar", lambda m, **k: mandados.append(m) or True), \
                mock.patch.object(principal, "lanzar_directo", lambda v, **k: lanzados.append(v) or True):
            for hace, n in ((0, 1), (10, 1), (200, 1), (260, 2)):         # (nuevo; en marcha; colgado hace horas: otra vez)
                if e["vods"]:
                    e["vods"][vod["id"]]["pedido_en"] = est.iso(est.ahora() - timedelta(minutes=hace))
                principal._pedido_directo({"twitch": "x"}, e, "1")
                self.assertEqual(len(lanzados), n)
        self.assertIn("Ya estoy con", mandados[1])


class TestCincoIdeasYDesenlaces(unittest.TestCase):
    """Reparto por zonas, segunda ronda hasta 5 ideas y acción completa (25-dic)."""

    CONF5 = dict(CONF, shorts_por_directo=5, ideas_minimas=5, separacion=150, hueco_partida=5,
                 duracion={"min": 30, "preferida": 59, "max": 120, "contexto_s": 15, "fin_extra_s": 12},
                 vision={"accion_minima": 5, "accion_juez": 3, "max_revisiones": 20}, juez={"umbral": 7})

    def setUp(self):
        seleccion.AUDIO.clear()
        self.addCleanup(seleccion.AUDIO.clear)

    def analisis(self, duracion=16200, linea=None):
        a = analisis_falso(duracion)
        a["misiones"], a["subtitulos"] = [], []
        for v in a["ventanas"]:
            v.update(hud=1.0, menu=False, acc=2.0)
        a["linea_hud"] = linea or "1" * duracion
        return a

    @staticmethod
    def candidatos(tiempos, puntos=None):
        return [momento(float(t), t + 40.0, f"Un momento cualquiera número {k}", puntos=(puntos or {}).get(t, 50))
                for k, t in enumerate(tiempos)]

    @staticmethod
    def veredicto(nota, **k):
        return dict({"nota": nota, "decision": "subir" if nota >= 7 else "flojo", "relleno": False, "se_entiende_solo": True,
                     "tiene_final": True, "gancho_inicio": True, "repetido_de": None, "titulo": "",
                     "que_pasa": "pasa algo", "motivo": ""}, **k)

    def elegir(self, cs, notas, acciones=None, mas=None, conf=None, a=None, max_accion=7):
        """revisar_y_elegir con visión y juez de mentira: `notas` y `acciones` por segundo de inicio."""
        from shorts import juez
        mirados, ctx, registro = [], {}, []

        def mirar(c, *a_, **k):
            mirados.append(c["inicio"])
            c["vista"], c["accion"] = "se ve algo", (acciones or {}).get(c["inicio"], max_accion)
            return True

        def juzgar(conf_, canal, lote, ctx_, registro=print, que="", gustos=""):
            for c in lote:
                v = notas.get(c["inicio"], 5)
                c["juez"] = v if isinstance(v, dict) else self.veredicto(v, decision="descartar" if v == 0 else (
                    "subir" if v >= 7 else "flojo"))
                c["juez_nota"] = juez.nota_final(c["juez"], "directo", True)
            return bool(lote)
        with mock.patch.object(seleccion, "mirar_clip", mirar), mock.patch.object(juez, "juzgar", juzgar), \
                mock.patch.object(seleccion, "poner_titulo", lambda *a_, **k: None):
            elegidos, resto = seleccion.revisar_y_elegir(cs, a or self.analisis(), conf or self.CONF5, ctx, lambda t: None,
                                                         registro.append, mas=mas)
        return elegidos, mirados, ctx["resumen"], registro

    def test_1_dos_mirados_por_cada_media_hora(self):
        tiempos = [600, 1200, 2000, 2700] + [3700 + 400 * k for k in range(13)]       # 17, la primera hora con un 5
        cs = self.candidatos(tiempos, {t: 90 for t in tiempos[4:]})
        for c in cs[:4]:
            c["puntos"] = 50
        conf = dict(self.CONF5, vision=dict(self.CONF5["vision"], max_revisiones=14, segundas_rondas=0))
        _, mirados, resumen, registro = self.elegir(cs, {}, conf=conf)
        self.assertEqual(len(mirados), 14)
        for bloque in range(5):
            hay = sum(t // 1800 == bloque for t in tiempos)
            self.assertGreaterEqual(sum(t // 1800 == bloque for t in mirados), min(2, hay), bloque)
        self.assertEqual((resumen["vistos"], resumen["total"], resumen["hora1_vistos"]), (14, 17, 4))
        self.assertTrue(any(x.startswith("[bloque] 0:00:00: propuestos 2 · mirados 2") for x in registro), registro)

    def test_2_segunda_ronda_hasta_cinco(self):
        primeros = [4000, 5000, 6000, 7600, 8600, 9600]
        nuevos = [600, 1500, 2500, 11000, 12000]
        cs = self.candidatos(primeros + nuevos, {t: 90 for t in primeros})
        notas = {**dict(zip(primeros, (8, 0, 5, 5, 8, 0))), 600: 8, 1500: 3, 2500: 7, 11000: 4, 12000: 4}
        conf = dict(self.CONF5, vision=dict(self.CONF5["vision"], max_revisiones=0))
        with mock.patch.object(seleccion, "a_revisar", lambda c, *_: [x for x in c if x["inicio"] in primeros]):
            elegidos, mirados, resumen, _ = self.elegir(cs, notas, conf=conf)
        self.assertEqual(sorted(mirados), sorted(primeros + nuevos))
        self.assertEqual(mirados[6:9], [600, 1500, 2500])               # primero, las zonas sin ninguna idea
        self.assertEqual(len(elegidos), 5)
        self.assertTrue({4000, 8600, 600, 2500} <= {c["inicio"] for c in elegidos})
        self.assertEqual(sum(bool(c.get("floja")) for c in elegidos), 1)
        self.assertNotIn("faltan", resumen)

    def test_3_sin_cinco_se_mandan_los_que_hay_y_se_explica(self):
        cs = self.candidatos([600, 3000, 6000, 9000], {600: 80})
        elegidos, _, resumen, _ = self.elegir(cs, {600: 8, 3000: 5, 6000: 0, 9000: 0}, acciones={9000: 1})
        self.assertEqual([c["inicio"] for c in elegidos], [600, 3000])
        self.assertEqual((resumen["faltan"]["hay"], resumen["faltan"]["sin_accion"], resumen["faltan"]["descartados"]), (2, 1, 1))
        texto = seleccion.texto_resumen(resumen)
        self.assertIn("Revisados 4 de 4 momentos · 1.ª hora: 2 mirados, 2 elegidos", texto)
        self.assertIn("Hay 2 y no 5", texto)
        msg = ordenes.mensaje_ideas("1", "Directo", ordenes.crear_ideas(elegidos), {}, texto)
        self.assertIn("Hay 2 y no 5", msg)

    def test_4_sin_final_no_se_propone_nada(self):
        """Juan, 26-dic: mejor 2 que acaben que 5 cortados. Ni lo que no se entiende, no se ve o se repite."""
        cs = self.candidatos([600, 1500, 2500, 4000, 6000, 8000, 10000])
        notas = {600: 8, 1500: self.veredicto(9, tiene_final=False), 2500: self.veredicto(4), 4000: 6,
                 6000: self.veredicto(8, se_entiende_solo=False), 8000: self.veredicto(8, repetido_de=1),
                 10000: self.veredicto(9, se_ve=False)}
        elegidos, _, resumen, _ = self.elegir(cs, notas, acciones={2500: 3})
        self.assertEqual([c["inicio"] for c in elegidos], [600, 2500, 4000])
        self.assertEqual([bool(c.get("floja")) for c in elegidos], [False, True, True])
        self.assertEqual([bool(c.get("relleno")) for c in elegidos], [False, True, False])
        self.assertEqual((resumen["faltan"]["hay"], resumen["faltan"]["sin_final"]), (3, 1))
        self.assertIn("en 1 no se veía cómo acababan", seleccion.texto_resumen(resumen))
        self.assertTrue(all(seleccion.validar(dict(momento(1000.0, 1050.0), **{k: True}), self.analisis(), GTA, self.CONF5)
                            for k in ("spoiler", "cinematica", "sexual")))

    def test_4b_dos_de_choques_y_al_menos_cinco(self):
        """#25 (Juan, 2-ene): «2 puede ser de choques, pero no los 3, y quiero por lo menos 5»."""
        V = lambda n, clase="otro", **k: self.veredicto(n, clase=clase, especial=True, se_ve=True, **k)  # noqa: E731
        tira = {"decision": "descartar", "relleno": True}
        notas = {600: V(8, "choque"), 1500: V(6, "choque"), 2500: V(5, "choque"), 4000: V(6), 5000: V(4, **tira), 6000: V(4, **tira),
                 7000: V(4, tiene_final=False, **tira), 8000: V(4, se_entiende_solo=False, **tira), 9000: V(2, **tira)}
        elegidos, _, resumen, _ = self.elegir(self.candidatos(list(notas)), notas)
        self.assertEqual([c["inicio"] for c in elegidos], [600, 1500, 4000, 5000, 6000])
        self.assertEqual([bool(c.get("relleno")) for c in elegidos], [False, False, False, True, True])
        self.assertNotIn("faltan", resumen)
        msg = ordenes.mensaje_ideas("1", "Directo", ordenes.crear_ideas(elegidos), {}, "")
        self.assertEqual(msg.count("4/10 (relleno)"), 2)
        # Si solo hay choques, dos; y con tres de 7 o más, el tercero tampoco entra
        notas = {600: V(8, "choque"), 1500: V(9, "choque"), 2500: V(7, "choque")}
        elegidos, _, resumen, _ = self.elegir(self.candidatos(list(notas)), notas)
        self.assertEqual([c["inicio"] for c in elegidos], [600, 1500])
        self.assertEqual(resumen["faltan"]["hay"], 2)

    def test_4c_con_poca_accion_pero_final_decide_el_juez(self):
        """#25: un salto en paracaídas desde la avioneta se tiró por «casi no hay acción (3/10)» sin que lo viera el juez."""
        c = dict(momento(1000.0, 1050.0, "Salta en paracaídas de la avioneta"), puntos=60, barrido=True)
        r = [{"accion": 3, "empieza": 1, "acaba": 9, "como_acaba": "aterriza en el tejado de una casa"}]
        self.assertEqual(len(self.historia(r, c=c)[0]), 1)
        self.assertEqual(self.historia([dict(r[0], accion=2)], c=dict(c))[0], [])

    def test_5_accion_de_95_s_entera(self):
        m = momento(1000, 1095)
        conf = dict(self.CONF5, duracion=dict(self.CONF5["duracion"], fin_extra_s=0))
        self.assertIsNone(seleccion.validar(m, self.analisis(), GTA, conf))
        self.assertEqual((m["inicio"], m["fin"], m["pedida"]), (1000.0, 1095.0, 95.0))

    def test_6_el_contexto_no_pasa_de_59(self):
        for largo in (35, 45, 47):
            m = momento(1000, 1000 + largo)
            self.assertIsNone(seleccion.validar(m, self.analisis(), GTA, self.CONF5))
            self.assertLessEqual(m["fin"] - m["inicio"], 59)
            self.assertLessEqual(m["inicio"], 1000)
            self.assertGreaterEqual(m["fin"], 1000 + largo)

    def historia(self, respuestas, c=None, a=None, nota=8, final_juez=False, conf=None, escenas=None, clase=""):
        """revisar_y_elegir con un clip y la visión de mentira (una respuesta por llamada, en orden)."""
        from shorts import juez, vision
        c = c or momento(1000.0, 1050.0, "Una huida que no acaba nunca", puntos=60)
        preguntas, fichas, registro, ctx = [], [], [], {"escenas": escenas or []}

        def mirar(fotos, conf_, reg, caidos, pregunta="", **k):
            preguntas.append((len(fotos), pregunta))
            r = respuestas[min(len(preguntas), len(respuestas)) - 1]
            return r and {"descripcion": r.get("descripcion", "corre por un pasillo"), "accion": r.get("accion", 7), "bruto": r}

        def pedir(conf_, sistema, texto, ctx_, validar=None, **k):
            fichas.append(texto)
            n = texto.count("Título propuesto:")
            return {"candidatos": [dict(self.veredicto(nota, clase=clase), id=k_, tiene_final=final_juez)
                                   for k_ in range(1, n + 1)]}
        with mock.patch.object(vision, "mirar", mirar), mock.patch.object(vision, "cartel", lambda f: ""), \
                mock.patch.object(juez.ia, "pedir", pedir), mock.patch.object(seleccion, "poner_titulo", lambda *a_, **k: None):
            elegidos, _ = seleccion.revisar_y_elegir([c], a or self.analisis(), conf or self.CONF5, ctx, lambda t: ("foto", t),
                                                     registro.append)
        return elegidos, preguntas, fichas, ctx["resumen"], registro

    MEDIAS = {"empieza": 1, "acaba": 0, "como_acaba": ""}

    def test_7_el_final_encontrado_manda_y_no_se_vuelve_al_cortado(self):
        """#13: se encontró el final de 3 clips y se mandaron cortados, porque el juez, que no ve la imagen, dijo que no."""
        elegidos, preguntas, fichas, _, _ = self.historia(
            [self.MEDIAS, {"descripcion": "huye por la calle de noche", "se_resuelve": True, "segundo": 22}], final_juez=False)
        self.assertEqual(preguntas[1][0], 12)
        c, = elegidos
        self.assertEqual((c["inicio"], c["fin"], c["desenlace"], c["juez_nota"]), (1000.0, 1074.0, "resuelto", 8))
        self.assertEqual(len(fichas), 1)                                # el juez, una sola vez y con el clip entero
        self.assertIn("Final (comprobado en la imagen): sí, huye por la calle de noche", fichas[0])
        self.assertIn("[1] 74 s", fichas[0])
        self.assertNotIn("no se ve el final", ordenes.mensaje_ideas("1", "D", ordenes.crear_ideas(elegidos), {}))
        # Si el clip entero no le gusta al juez, fuera: tampoco se manda el cortado
        elegidos, _, _, resumen, _ = self.historia(
            [self.MEDIAS, {"descripcion": "huye por la calle", "se_resuelve": True, "segundo": 22}], nota=2)
        self.assertEqual((elegidos, resumen["faltan"]["hay"]), ([], 0))

    def test_7b_si_ya_acaba_bien_se_respeta(self):
        """La moto de agua del #13: la imagen decía «ya resuelto» y salió con «no se ve el final» y un 5."""
        elegidos, _, _, _, _ = self.historia([self.MEDIAS, {"descripcion": "se aleja y nadie le sigue", "se_resuelve": True,
                                                           "segundo": 0}], nota=7)
        self.assertEqual((elegidos[0]["fin"], elegidos[0]["desenlace"], elegidos[0]["juez_nota"]), (1050.0, "ya_resuelto", 7))
        self.assertNotIn("floja", elegidos[0])
        elegidos, preguntas, _, _, _ = self.historia([{"empieza": 1, "acaba": 9, "como_acaba": "el coche vuelca"}])
        self.assertEqual(elegidos[0]["fin"], 1050.0)                    # se ve en el clip: no se busca más
        self.assertEqual(len(preguntas), 2)                             # solo se comprueba que lo de después sea otra cosa
        self.assertIn("«sigue»: true si después del corte continúa lo mismo", preguntas[1][1])

    def test_7c_sin_final_no_se_propone(self):
        elegidos, _, fichas, resumen, _ = self.historia([self.MEDIAS, {"se_resuelve": False, "segundo": 0}], nota=9,
                                                        final_juez=True)
        self.assertEqual(elegidos, [])                                  # (aunque el juez diga que sí tiene)
        self.assertEqual(resumen["faltan"]["sin_final"], 1)
        self.assertIn("no, se queda a medias", fichas[0])
        # Sin visión no se sabe: se propone como antes, y si el juez no ve el final, marcado
        elegidos, _, _, _, _ = self.historia([None], nota=9)
        self.assertEqual((len(elegidos), elegidos[0]["juez_nota"]), (1, 5))
        self.assertIn("no se ve el final", ordenes.mensaje_ideas("1", "D", ordenes.crear_ideas(elegidos), {}))

    def test_7d_se_queda_con_la_accion_y_no_con_lo_que_sobra(self):
        """La huida del #13: pidió 200 s, se quedó con los 120 últimos y la huida estaba al principio."""
        m = momento(1000.0, 1200.0, "Despisto a la poli en la autovía", puntos=60)
        conf = dict(self.CONF5, duracion=dict(self.CONF5["duracion"], mirar_max=180, fin_extra_s=0))
        self.assertIsNone(seleccion.validar(m, self.analisis(), GTA, conf))
        self.assertEqual(m["fin"] - m["inicio"], 180.0)
        m["puntos"] = 60
        elegidos, preguntas, _, _, _ = self.historia([{"empieza": 2, "acaba": 6, "como_acaba": "la poli se queda atrás"}], c=m,
                                                     conf=conf)
        c, = elegidos
        self.assertEqual(preguntas[0][0], 12)
        self.assertLess(c["fin"], 1130)                                 # fuera el minuto largo de conducir
        self.assertLessEqual(c["fin"] - c["inicio"], 120)
        self.assertGreaterEqual(c["fin"] - c["inicio"], 30)
        self.assertGreaterEqual(c["fin"], c["acaba_s"] + 3)
        # Sin fotogramas, al menos no pasa de la duración máxima
        m = momento(1000.0, 1180.0)
        self.assertFalse(seleccion.mirar_clip(m, self.analisis(), conf, {}, None))
        self.assertEqual((m["inicio"], m["fin"]), (1060.0, 1180.0))

    def test_7e_respuestas_raras_de_la_vision(self):
        from shorts import vision
        for bruto, visto in (({"acaba": "9", "como_acaba": "el coche vuelca"}, True), ({"acaba": 99, "como_acaba": "x" * 9}, False),
                             ({"acaba": 9, "como_acaba": ""}, False), ({"acaba": True, "como_acaba": "vuelca"}, None),
                             ({}, None), ({"acaba": None}, None)):
            m = momento(1000.0, 1050.0)
            with mock.patch.object(vision, "mirar", lambda *a_, **k: {"descripcion": "d", "accion": 5, "bruto": bruto}):
                seleccion.mirar_clip(m, self.analisis(), self.CONF5, {}, lambda t: "f", lambda *_: None)
            self.assertIs(m.get("final_visto"), visto, bruto)

    def test_8_no_se_entra_en_una_cinematica(self):
        linea = "1" * 1070 + "0" * 200 + "1" * 15000
        elegidos, preguntas, _, _, registro = self.historia([self.MEDIAS, {"se_resuelve": False, "segundo": 0}],
                                                            a=self.analisis(linea=linea))
        self.assertEqual(elegidos, [])
        self.assertEqual(preguntas[1][0], 4)                            # ni un fotograma de la cinemática
        self.assertTrue(any("cinematica" in x for x in registro), registro)
        # Aunque la IA diga que se resuelve ya dentro de la cinemática, no se entra
        elegidos, _, _, _, _ = self.historia([self.MEDIAS, {"descripcion": "llega al coche", "se_resuelve": True, "segundo": 19}],
                                             a=self.analisis(linea=linea))
        self.assertLessEqual(elegidos[0]["fin"], 1070)

    def test_8b_la_misma_escena_ya_con_final_cambia_a_la_cortada(self):
        def idea(n, ini, fin, **k):
            return dict({"n": n, "inicio": ini, "fin": fin, "estado": "propuesta", "titulo": "x"}, **k)
        previas = [idea(1, 1000, 1050, sin_final=True), idea(2, 2000, 2050, sin_final=True, estado="descartada", motivo="co"),
                   idea(3, 3000, 3050), idea(4, 4000, 4050, sin_final=True, estado="programada")]
        nuevos = [momento(t, t + 80.0, final_visto=True) for t in (1000.0, 2000.0, 3000.0, 4000.0, 5000.0)]
        nuevas = principal._ideas_nuevas(previas, nuevos)
        self.assertEqual([(i["n"], i["inicio"]) for i in nuevas], [(5, 1000.0), (6, 5000.0)])
        self.assertEqual([i["estado"] for i in previas], ["descartada", "descartada", "propuesta", "programada"])
        self.assertIn("la 5", previas[0]["motivo"])
        self.assertEqual(previas[1]["motivo"], "co")
        self.assertEqual(principal._ideas_nuevas([idea(1, 1000, 1050, sin_final=True)], [momento(1000.0, 1060.0, final_visto=False)]), [])
        # Una frenada por el filtro solo tapa su escena (#13: la 6, 44:14-46:14, dejaba fuera el robo de 45:58 a 46:34)
        robo = momento(2758.0, 2794.0, final_visto=True)
        self.assertEqual([i["n"] for i in principal._ideas_nuevas([dict(idea(6, 2654, 2774), estado="frenada")], [robo])], [7])
        self.assertEqual(principal._ideas_nuevas([idea(6, 2654, 2774)], [robo]), [])
        self.assertEqual(principal._ideas_nuevas([dict(idea(6, 2654, 2774), estado="frenada")], [momento(2700.0, 2780.0, final_visto=True)]), [])

    def test_13_barrido_mira_solo_la_partida(self):
        linea = "1" * 400 + "0" * 3 + "1" * 97 + "0" * 200 + "1" * 20 + "m" * 80 + "1" * 200
        self.assertEqual(seleccion.trozos_de_partida(linea, 300), [(300, 500), (800, 1000)])     # (el de 20 s no da)
        conf = dict(self.CONF5, ignorar_inicio_s=300, barrido={"ventana_s": 100, "paso_s": 80, "maximo": 70})
        a = self.analisis(1000, linea)
        vs = seleccion.ventanas_barrido(a, conf)
        self.assertEqual(sorted(vs), [(300.0, 400.0), (380.0, 480.0), (460.0, 500.0), (800.0, 900.0), (880.0, 980.0), (960.0, 1000.0)])
        self.assertEqual(len(seleccion.ventanas_barrido(a, dict(conf, barrido={"maximo": 2}))), 2)

    def test_14_lo_que_se_ve_va_antes_que_lo_que_propone_el_texto(self):
        """#14: la IA de texto propuso 18 momentos sin ver nada y casi todos eran conducir."""
        from shorts import juez, vision
        registro, pedidas = [], []
        conf = dict(self.CONF5, ignorar_inicio_s=300, ia={"proveedores": []},
                    barrido={"ventana_s": 100, "paso_s": 80, "cada_s": 5, "maximo": 70})
        a = dict(self.analisis(900, "1" * 900), fallos=[])

        def mirar(fotos, conf_, reg, caidos, pregunta="", **k):
            pedidas.append(pregunta)
            if "UNA escena" in pregunta:
                t = fotos[0][1]
                r = {"hay": t == 461.0, "que_pasa": "Asalta un almacén y tumba a tres guardias", "clave": 7, "empieza": 3, "acaba": 14,
                     "como_acaba": "el último guardia cae y sale", "accion": 10, "nota": 8}
            else:
                r = {"empieza": 1, "acaba": len(fotos), "como_acaba": "sale del almacén"}
            return {"descripcion": "asalta un almacén", "accion": 9, "bruto": r}
        texto = {"momentos": [{"inicio": "0:07:50", "fin": "0:08:20", "titulo": "Conduciendo hacia el almacén", "nota": 7},
                              {"inicio": "0:10:20", "fin": "0:11:00", "titulo": "Otra cosa que pasa más tarde", "nota": 7}]}
        with mock.patch.object(ia, "pedir", lambda *a_, **k: texto), mock.patch.object(ia, "proveedores", lambda c: []), \
                mock.patch.object(vision, "mirar", mirar), mock.patch.object(juez, "juzgar", lambda *a_, **k: False), \
                mock.patch.object(seleccion, "poner_titulo", lambda *a_, **k: None):
            elegidos, _, _ = seleccion.elegir_momentos({"titulo": "D", "id": "1"}, a, GTA, "GTA 6", conf, {}, registro.append,
                                                       fotograma=lambda t: ("foto", t))
        self.assertEqual(sum("UNA escena" in p for p in pedidas), 8)
        primera = elegidos[0]
        self.assertTrue(primera["barrido"])
        self.assertLessEqual(primera["inicio"], 465)                    # un poco antes del tercer fotograma (471 s)
        self.assertAlmostEqual(primera["fin"], 531, delta=4)            # y hasta donde cae el último
        self.assertFalse(any("Conduciendo" in c["titulo"] for c in elegidos))
        self.assertTrue(any("8 trozos de partida mirados en 0 min: 1 escenas" in x for x in registro), registro)
        # Si no señala el fotograma en el que se ve, o la segunda mirada no lo confirma, no vale (el modelo rápido adorna)
        adorno = {"hay": True, "que_pasa": "El coche atropella a un peatón que cruzaba", "empieza": 1, "acaba": 9, "nota": 8,
                  "como_acaba": "el peatón sale despedido", "accion": 9}
        with mock.patch.object(vision, "mirar", lambda *a_, **k: {"descripcion": "x", "accion": 9, "bruto": dict(adorno, clave=0)}):
            self.assertEqual(seleccion.barrer(a, GTA, conf, {}, lambda t: "f", lambda *_: None), [])
        c = dict(momento(1000.0, 1050.0, "El coche atropella a un peatón"), puntos=60, barrido=True)
        self.assertEqual(self.historia([{"accion": 3, "empieza": 1, "acaba": 9, "como_acaba": "sigue por la calle"}], c=c)[0], [])
        # Con el tiempo agotado, se sigue con lo que haya
        with mock.patch.object(seleccion.time, "time", side_effect=[0.0, 0.0, 9999.0, 9999.0]), \
                mock.patch.object(vision, "mirar", lambda *a_, **k: {"bruto": {"hay": False}}):
            registro.clear()
            self.assertEqual(seleccion.barrer(a, GTA, conf, {}, lambda t: "f", registro.append), [])
        self.assertIn("7 trozos tranquilos sin mirar", registro[0])
        # Bajar el vídeo va con el primer fotograma y no cuenta: con el #13 tardó una hora y solo se miró 1 trozo de 69
        reloj, mirados = {"t": 0.0, "bajado": False}, []

        def foto(_t):
            if not reloj["bajado"]:
                reloj.update(t=reloj["t"] + 3600, bajado=True)
            return "f"
        with mock.patch.object(seleccion.time, "time", lambda: reloj["t"]), \
                mock.patch.object(vision, "mirar", lambda *a_, **k: mirados.append(1) or {"bruto": {"hay": False}}):
            seleccion.barrer(a, GTA, conf, {}, foto, lambda *_: None)
        self.assertEqual(len(mirados), 8)
        # Si la visión no contesta, se sigue con lo del texto y sin insistir
        pedidas.clear()
        with mock.patch.object(vision, "mirar", lambda *a_, **k: pedidas.append(1)):
            self.assertEqual(seleccion.barrer(a, GTA, conf, {}, lambda t: "f", lambda *_: None), [])
        self.assertEqual(len(pedidas), 4)
        self.assertEqual(seleccion.barrer(a, GTA, dict(conf, barrido={}), {}, lambda t: "f"), [])    # (sin «barrido» en los ajustes)

    def test_9b_racha_de_35_s_y_solo_con_carteles_leidos(self):
        """#14: «dos formas de palmarla» duraba 27 s y en la imagen solo moría una vez."""
        conf = dict(self.CONF5, racha={"antes_s": 11, "despues_s": 2.5, "min_s": 35, "antes_max_s": 20, "min_trozos": 2})
        a = self.analisis()
        r = seleccion.racha([2000.0, 2070.0], a, conf)
        self.assertGreaterEqual(sum(y - x for x, y in r["trozos"]), 35)
        self.assertLessEqual(sum(y - x for x, y in r["trozos"]), 59)
        self.assertIsNone(seleccion.racha([2000.0, 2010.0], a, conf))   # tan seguidos no dan para 35 s
        self.assertIsNone(seleccion.racha_de_verdad(dict(r, cartel=["ELIMINADO", "pantalla roja"]), a, conf))
        self.assertEqual(len(seleccion.racha_de_verdad(dict(r, cartel=["ELIMINADO", "ELIMINADO"]), a, conf)["fallos"]), 2)
        r3 = seleccion.racha([2000.0, 2070.0, 2140.0], a, conf)
        real = seleccion.racha_de_verdad(dict(r3, cartel=["ELIMINADO", "pantalla roja", "HAS FALLADO"]), a, conf)
        self.assertEqual((real["fallos"], real["cartel"]), ([2000.0, 2140.0], ["ELIMINADO", "HAS FALLADO"]))
        self.assertGreaterEqual(sum(y - x for x, y in real["trozos"]), 35)
        # Y en la elección, una racha sin carteles leídos no se propone
        elegidos, _, _, _, registro = self.historia([{"accion": 10}], c=dict(r, puntos=170), conf=conf)
        self.assertEqual(elegidos, [])
        self.assertTrue(any(x.startswith("[racha]") for x in registro))

    def test_9_racha_como_mucho_59_s(self):
        a = self.analisis()
        fallos = [2000.0, 2070.0, 2140.0, 2210.0]
        r = seleccion.racha(fallos, dict(a, fallos=fallos), dict(self.CONF5, racha={"trozo_s": 25}))
        if r is None:
            self.fail("no hay racha")
        self.assertLessEqual(sum(y - x for x, y in r["trozos"]), 59)

    def _tramos(self, linea, respuestas, fallos=()):
        from shorts import juez
        llamadas, registro = [], []

        def pedir(conf, sistema, texto, ctx, validar=None, orden=None, max_tokens=None, solo_orden=False):
            llamadas.append((orden, solo_orden, texto))
            ctx.setdefault("usados", []).append("a" if not orden else orden[0])
            return respuestas[min(len(llamadas), len(respuestas)) - 1]
        conf = dict(self.CONF5, ia={"proveedores": []}, tramos_vacios={"minutos_partida": 3, "proveedores": ["a", "b", "c"]})
        a = dict(self.analisis(900, linea), fallos=list(fallos))
        provs = [{"nombre": "a", "modelo": "m1"}, {"nombre": "b", "modelo": "m1"}, {"nombre": "c", "modelo": "m2"}]
        with mock.patch.object(ia, "pedir", pedir), mock.patch.object(ia, "proveedores", lambda c: provs), \
                mock.patch.object(juez, "juzgar", lambda *a_, **k: False):
            elegidos, _, _ = seleccion.elegir_momentos({"titulo": "D", "id": "1"}, a, GTA, "GTA 6", conf, {}, registro.append)
        return elegidos, llamadas, registro

    def test_10_tramo_vacio_con_partida_se_repite_una_vez_con_otro_modelo(self):
        _, llamadas, registro = self._tramos("1" * 900, [{"momentos": [], "motivo": "TEXTO PRIVADO"}])
        self.assertEqual(len(llamadas), 2)
        self.assertEqual(llamadas[1][:2], (["c"], True))                # ni el mismo proveedor ni el mismo modelo
        self.assertIn("aunque le pongas un 3", llamadas[1][2])
        self.assertTrue(any("con motivo" in x and "partida 15" in x for x in registro), registro)
        self.assertFalse(any("TEXTO PRIVADO" in x for x in registro))

    def test_11_tramo_solo_de_cinematica_no_se_repite(self):
        for linea in ("0" * 900, "m" * 900, "1" * 120 + "0" * 780):
            _, llamadas, _ = self._tramos(linea, [{"momentos": [], "motivo": "cinemática"}])
            self.assertEqual(len(llamadas), 1)

    def test_12_groq_429_sigue_sin_voz(self):
        cs = self.candidatos([600, 3000, 6000])
        pedidos = []

        def oir(a, b):
            pedidos.append(a)
            oir.sin_cupo = True                                         # (lo pone principal al recibir CupoWhisper)
            return ""
        with mock.patch.dict(os.environ, {"GROQ_API_KEY": "g"}), mock.patch.object(seleccion.time, "sleep") as dormir:
            self.assertEqual(seleccion.oir_candidatos(cs, oir, self.CONF5, lambda *_: None), 0)
            self.assertEqual(pedidos, [600])                            # tras el 429, no se insiste
            self.assertEqual(seleccion.oir_candidatos(cs, oir, self.CONF5, lambda *_: None), 0)
        self.assertEqual(pedidos, [600])
        dormir.assert_not_called()
        elegidos, _, _, _ = self.elegir(cs, {600: 8, 3000: 8, 6000: 8})
        self.assertEqual(len(elegidos), 3)

    def test_429_de_whisper_marca_sin_cupo(self):
        with mock.patch.object(principal.hls, "cargar") as cargar, mock.patch.object(principal.fuente, "urls", lambda *a: {
                "video": "v", "audio": "a"}), mock.patch.object(principal.subprocess, "run") as run, \
                mock.patch.object(principal.os.path, "exists", lambda p: True), \
                mock.patch.object(principal.largos, "transcribir", side_effect=principal.largos.CupoWhisper("x", {}, 60)):
            cargar.return_value.escribir.return_value = 0
            run.return_value.returncode = 0
            foto = principal._fotogramas({}, {}, {})
            self.assertEqual(foto.oir(0, 30), "")
        self.assertTrue(foto.oir.sin_cupo)

    def test_voz_tope_por_hora_y_separacion(self):
        esperas = []
        with mock.patch.object(seleccion.time, "sleep", esperas.append):
            conf = dict(self.CONF5, voz={"max_segundos_hora": 9999})    # (nunca más de 1.800 s, diga lo que diga)
            dichos = [seleccion._escuchar(lambda a, b: "hola", 0, 600, conf) for _ in range(4)]
        self.assertEqual(dichos, ["hola", "hola", "hola", None])
        self.assertEqual(len(esperas), 2)
        self.assertTrue(all(6 < x <= 6.5 for x in esperas))

    def test_fallo_sin_proponer_entra_por_codigo(self):
        elegidos, _, registro = self._tramos("1" * 900, [{"momentos": [], "motivo": "nada"}], fallos=[500.0])
        self.assertEqual([(c["inicio"], c["fin"], c["fallo"]) for c in elegidos][0][1:], (504.0, 500.0))
        self.assertLessEqual(elegidos[0]["inicio"], 460.0)
        self.assertTrue(any("puesto por código" in x for x in registro))

    def test_el_final_cortado_se_cuenta_al_juez(self):
        from shorts import juez
        linea = "1" * 1050 + "0" * 200 + "1" * 15000
        m = momento(1000, 1060)
        self.assertIsNone(seleccion.validar(m, self.analisis(linea=linea), GTA, self.CONF5))
        self.assertEqual((m["fin"], m["cortado_por"], m["recorte"]), (1050, "hud", "hud"))
        self.assertIn("puede faltar el desenlace", juez.ficha(1, m))
        self.assertIn("a los 0 s empieza una cinemática", seleccion.despues_del_corte(self.analisis(linea=linea), 1050))
        self.assertEqual(seleccion._primer_corte(1000, 1060, self.analisis(linea="1" * 1010 + "0" * 5 + "1" * 200), 5), 1060)
        self.assertEqual(seleccion._primer_corte(1012, 1060, self.analisis(linea="1" * 1005 + "0" * 10 + "1" * 200), 5), 1012)

    def test_mas_de_un_minuto_aviso_y_dos_horas(self):
        ahora = datetime(2026, 12, 25, 12, 0, tzinfo=timezone.utc)
        idea = {"n": 1, "inicio": 100.0, "fin": 195.0, "trozos": [[100.0, 195.0]], "titulo": "Una huida larga que acaba bien",
                "estado": "propuesta"}
        self.assertIn("⚠️ 95 s: si suena música con derechos, YouTube puede bloquearlo",
                      ordenes.mensaje_ideas("1", "D", [idea], {}))
        self.assertNotIn("música con derechos", ordenes.mensaje_ideas("1", "D", [dict(idea, fin=159.0, trozos=[[100.0, 159.0]])], {}))
        with mock.patch.object(est, "ahora", lambda: ahora):
            for horas, sin in ((None, True), (0.5, True), (1.5, False), (3, False)):
                i = dict(idea, publicar_en=est.iso(ahora + timedelta(hours=horas)) if horas else None)
                self.assertEqual(principal.largos._sin_margen(i), sin, horas)
                self.assertFalse(principal.largos._sin_margen(dict(i, fin=159.0, trozos=[[100.0, 159.0]])))

    def test_bloqueos_en_el_registro_sin_ids(self):
        subidas = [{"id": "SECRETO", "titulo": "Título oculto", "privacidad": "private", "segundos": 95, "bloqueo": "",
                    "estado_subida": "processed", "rechazo": None, "region": True, "directo": False},
                   {"id": "x", "titulo": "corto", "privacidad": "public", "segundos": 50, "bloqueo": ""}]
        with contextlib.redirect_stdout(io.StringIO()) as s, mock.patch.object(ordenes, "mandar", lambda *a, **k: True):
            principal._avisar_bloqueos({}, subidas)
        self.assertIn("[bloqueos] 1 Shorts de más de 60 s: uploadStatus=processed rejectionReason=- "
                      "regionRestriction=sí", s.getvalue())
        self.assertNotIn("SECRETO", s.getvalue())
        self.assertNotIn("oculto", s.getvalue())

    def test_subir_mas_de_un_minuto_exige_dos_horas(self):
        ahora = datetime(2026, 12, 25, 12, 0, tzinfo=timezone.utc)

        def pedir(fin, texto):
            i = {"n": 1, "inicio": 100.0, "fin": fin, "trozos": [[100.0, fin]], "titulo": "Una huida larga que acaba bien",
                 "estado": "propuesta"}
            e = {"ideas_vod": "123", "vods": {"123": {"id": "123", "titulo": "D", "estado": "ideas", "ideas": [i]}}}
            with mock.patch.object(est, "ahora", lambda: ahora):
                resp = ordenes.atender(e, [texto], ahora)
            return i["estado"], str(resp)
        self.assertEqual(pedir(159.0, "/subir 1 hoy 14:00")[0], "en_cola")
        for texto in ("/subir 1 hoy 14:00", "/subir 1 hoy 14:00 igual", "/subir 1 ya"):
            estado, resp = pedir(195.0, texto)
            self.assertEqual(estado, "propuesta", texto)
            self.assertIn("dentro de 2 horas", resp)
            self.assertIn("/subir 1 25/12 15:10", resp)
        self.assertEqual(pedir(195.0, "/subir 1 hoy 15:30")[0], "en_cola")

    def test_config_y_topes(self):
        d = json.loads(_leer_repo("config.json"))
        self.assertEqual(d["duracion"], {"min": 30, "preferida": 59, "max": 120, "mirar_max": 180, "contexto_s": 15,
                                         "fin_extra_s": 12})
        self.assertEqual((d["racha"]["min_s"], d["desenlace"]["maximo"]), (35, 20))
        self.assertEqual((d["hueco_partida"], d["vision"]["max_revisiones"]), (5, 20))
        nombres = {p["nombre"] for p in d["ia"]["proveedores"]}
        self.assertLessEqual(set(d["tramos_vacios"]["proveedores"]), nombres)


class TestDirecto24(unittest.TestCase):
    """31-dic, directo #24: cinco ideas «con final visto» y las cinco flojas según Juan (dos no acababan, una mal contada, un
    choque de los de siempre). Desde entonces: /clip, el final comprobado con lo que viene después y sin repetir lo típico."""

    ESCENAS = [                                     # (lo que vio de verdad el barrido)
        {"ini": 1250.0, "fin": 1284.0, "acaba": True, "como": "yace en el suelo", "que": "Un motorista choca contra un camión"},
        {"ini": 1977.0, "fin": 2030.0, "acaba": True, "como": "circula sola", "que": "Una camioneta choca contra un camión y sigue"},
        {"ini": 7482.0, "fin": 7535.0, "acaba": True, "como": "forcejean", "que": "Un tiroteo contra varios enemigos armados"},
        {"ini": 7629.0, "fin": 7661.0, "acaba": True, "como": "sigue disparando", "que": "Comienza un tiroteo en una plataforma"},
        {"ini": 7980.0, "fin": 8043.0, "acaba": True, "como": "abatidos", "que": "Intercambia disparos con varios enemigos"},
        {"ini": 8040.0, "fin": 8084.0, "acaba": True, "como": "se acerca", "que": "Dispara hacia un enemigo y baja a recogerlo"},
        {"ini": 8182.0, "fin": 8237.0, "acaba": True, "como": "se aleja en quad", "que": "Dispara contra unos motoristas enemigos"},
        {"ini": 11073.0, "fin": 11147.0, "acaba": False, "como": "", "que": "El coche azul choca contra la policía"}]

    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.ruta = os.path.join(self.dir, "estado.json")
        self.mensajes = []

    def clip(self, ini, fin, vista, **k):
        return dict(momento(float(ini), float(fin), vista), vista=vista, final_visto=True, **k)

    def test_1_los_finales_falsos_del_24_ya_no_cuelan(self):
        conf = {"duracion": {"max": 120}}
        for ini, fin, vista, esperado in (
                (7445, 7542, "Se infiltra en un almacén y elimina a los guardias", "la acción sigue en 2:07:09"),
                (7980.2, 8070, "Dispara a corta distancia contra enemigos y salva al niño", "la acción sigue en 2:16:22"),
                (1901, 1980, "Roba una camioneta y tiene un accidente", "la escena sigue hasta 0:33:50"),
                (11035, 11154, "Sube a un coche azul y huye por la ciudad", "en el repaso se quedaba a medias"),
                (1253.5, 1283.5, "Un motorista choca contra un camión", "")):
            c = self.clip(ini, fin, vista)
            self.assertEqual(seleccion.acaba_de_verdad(c, self.ESCENAS, conf), esperado, vista)
        # Si la escena sigue un poco y ahí se ve resuelta, el clip llega hasta ese final
        c = self.clip(1901, 1980, "Roba una camioneta y tiene un accidente")
        seleccion.acaba_de_verdad(c, self.ESCENAS, {"duracion": {"max": 130}})
        self.assertEqual((c["fin"], c["como_acaba"]), (2030.0, "circula sola"))
        c = self.clip(1880, 1980, "Roba una camioneta y tiene un accidente")
        self.assertEqual(seleccion.acaba_de_verdad(c, self.ESCENAS, conf), "la escena sigue hasta 0:33:50")
        self.assertEqual(seleccion.acaba_de_verdad(self.clip(100, 150, "x"), None, conf), "")

    def test_2_la_eleccion_descarta_lo_que_sigue(self):
        base = TestCincoIdeasYDesenlaces()
        acaba = {"empieza": 1, "acaba": 9, "como_acaba": "elimina a los guardias del almacén"}
        c = dict(momento(1000.0, 1050.0, "Tiroteo en el almacén", puntos=60))
        elegidos, preguntas, fichas, resumen, reg = base.historia([dict(acaba, descripcion="dispara a unos guardias")], c=c, escenas=[
            {"ini": 1120.0, "fin": 1160.0, "acaba": True, "como": "caen", "que": "Dispara a más enemigos"}])
        self.assertEqual((elegidos, resumen["faltan"]["sin_final"]), ([], 1))
        self.assertIn("no, se queda a medias", fichas[0])
        self.assertTrue(any("no acaba ahí: la acción sigue en 0:18:40" in x for x in reg), reg)
        # Sin escenas que lo desmientan, lo dice la pregunta al revés
        for sigue, quedan in ((True, 0), (False, 1), (None, 1)):
            c = dict(momento(1000.0, 1050.0, "Tiroteo en el almacén", puntos=60))
            elegidos, preguntas, _, _, _ = base.historia([acaba, {"descripcion": "siguen los disparos", "sigue": sigue}], c=c)
            self.assertEqual((len(elegidos), len(preguntas)), (quedan, 2), sigue)
        self.assertEqual(preguntas[1][0], 12)                           # 3 del final del clip y 9 de después
        # Con una nota que no llega, ni se pregunta
        _, preguntas, _, _, _ = base.historia([acaba], nota=4)
        self.assertEqual(len(preguntas), 1)

    def test_2b_en_un_choque_el_golpe_es_el_final(self):
        """Prueba del #24 (1-ene): la moto contra el camión (un 8) y otro camión (un 7) se cayeron por «lo de después es más de lo
        mismo»: tras el golpe, Juan se levanta y sigue conduciendo."""
        base = TestCincoIdeasYDesenlaces()
        sigue = {"descripcion": "se levanta y continúa conduciendo", "sigue": True}
        def mira(como, clase, escenas=None, titulo="Me estampo"):
            c = dict(momento(1000.0, 1050.0, titulo, puntos=60))
            elegidos, preguntas, _, _, reg = base.historia([{"empieza": 1, "acaba": 9, "como_acaba": como}, sigue], c=c, clase=clase,
                                                           escenas=escenas)
            return len(elegidos), len(preguntas), reg
        for como in ("La moto está volcada en el suelo junto a un camión tras el choque.",
                     "La camioneta choca contra una señal y un camión al salir de la carretera.",
                     "El coche deportivo choca contra una furgoneta blanca.", "El personaje cae al agua desde el puente",
                     "Se estrella de frente contra un muro"):
            self.assertEqual(mira(como, "choque")[:2], (1, 1), como)    # ni se pregunta
        self.assertTrue(any("el golpe es el final" in x for x in mira("el coche vuelca", "choque")[2]))
        # Otra escena detrás (otro golpe, o lo que tarda en levantarse) tampoco lo quita
        for x in ({"ini": 1030.0, "fin": 1075.0, "acaba": False, "como": "", "que": "Choca contra un camión"},
                  {"ini": 1060.0, "fin": 1090.0, "acaba": True, "como": "escapa", "que": "Huye de la policía"}):
            self.assertEqual(mira("el coche vuelca", "choque", [x], "Huyo y vuelco")[0], 1, x)
            self.assertEqual(mira("el coche vuelca", "persecucion", [x], "Huyo y vuelco")[0], 0, x)
        # Un tiroteo o una huida con un golpe por medio, y un «choque» que acaba en otra cosa, se comprueban como siempre
        for como, clase in (("se estrella y sigue huyendo", "persecucion"), ("cae el último guardia", "tiroteo"),
                            ("el coche vuelca", ""), ("sigue por la autopista", "choque"),
                            ("lo persiguen con cuatro estrellas", "choque")):
            self.assertEqual(mira(como, clase)[:2], (0, 2), (como, clase))

    def test_3_lo_de_siempre_no_llega_ni_a_floja(self):
        from shorts import juez
        def nota(**k):
            v = juez.leer({"candidatos": [dict({"id": 1, "nota": 8, "decision": "subir", "se_entiende_solo": True, "tiene_final": True,
                                                "relleno": False}, **k)]}, {1})[1]
            return juez.nota_final(v, "directo", True), juez.por_que_tope(v, "directo", True)
        self.assertEqual(nota(clase="tiroteo", especial=False), (4, "tiroteo como tantos"))
        # Los choques no se descartan (Juan, esa misma noche: gustan), pero tienen que acabar como los demás
        self.assertEqual(nota(clase="choque", especial=False), (8, ""))
        self.assertEqual(nota(clase="choque", especial=False, tiene_final=False)[0], 5)
        self.assertEqual(nota(clase="Persecución", especial=False)[0], 4)
        self.assertEqual(nota(clase="tiroteo", especial=True), (8, ""))
        self.assertEqual((nota(clase="otro", especial=False)[0], nota()[0], nota(clase="choque")[0]), (8, 8, 8))
        self.assertIn("subir, 8: «Me estampo en moto contra un camión»", juez.ANCLAS["directo"])
        self.assertNotIn("choque", juez.CRITERIOS["directo"].split("Juan DESCARTA siempre")[1])
        self.assertIn("los choques y vuelcos sí", ordenes.texto_gustos({"gustos": {"si": ["Me estampo"], "no": []}}))
        ficha = juez.ficha(1, {"inicio": 0, "fin": 40, "titulo": "x", "antes": "Tienes que traerme el coche"})
        self.assertIn("Justo antes se decía (no sale en el clip; de qué va la misión): Tienes que traerme el coche", ficha)

    def test_3b_los_temas_que_mas_se_ven_se_buscan_en_los_cuatro_pasos(self):
        """Juan, 1-ene: aviones, base militar, retos, muertes tontas y peatones raros. Los cuatro pasos tienen que saberlo: si
        falta en uno, el barrido no lo ve, el juez lo tira o el título no lo cuenta."""
        from shorts import juez, seleccion
        barrido = seleccion.BARRIDO.format(n=20, paso=5)
        for texto in (seleccion.SISTEMA, barrido, juez.CRITERIOS["directo"]):
            for tema in ("avión", "base militar", "muerte tonta", "peatón"):
                self.assertIn(tema, texto)
        for texto in (seleccion.SISTEMA, juez.CRITERIOS["directo"], juez.ANCLAS["directo"], juez.EXTRA["directo"][0]):
            self.assertIn("reto", texto)
        for texto in (seleccion.TITULAR, juez.CRITERIOS["directo"]):
            self.assertIn("sin decir cómo", texto)                      # el título plantea el intento, no lo destripa
        # Volar sin que pase nada es como conducir
        self.assertIn("conducir o volar", barrido)
        self.assertIn("conducir o volar", juez.CRITERIOS["directo"].split("Juan DESCARTA siempre")[1])
        # Que lo maten también es un final
        for texto in (barrido, seleccion.HISTORIA.format(n=9, dur=40, segundos="1=0")):
            self.assertIn("matado", texto)
        self.assertIn("lo matan", seleccion.DESENLACE.format(n=12, paso=5, que="x", oido=""))
        # Lo de Cacharrear con Juan no cambia
        self.assertNotIn("avión", juez.CRITERIOS["principal"] + juez.ANCLAS["principal"] + juez.EXTRA["principal"][0])

    def test_4_como_se_escribe(self):
        lee = lambda t: ordenes.interpretar(t)[1]  # noqa: E731
        self.assertEqual(lee("/clip 24 2:11:30 2:14:10"), {"directo": "24", "trozos": [[7890.0, 8050.0]], "titulo": ""})
        self.assertEqual(lee("/clip 54:20 - 55:10 título: Rescato a Rafa"),
                         {"directo": "", "trozos": [[3260.0, 3310.0]], "titulo": "Rescato a Rafa"})
        self.assertEqual(lee("/clip #24 2:11:30-2:12:15, 2:16:20-2:17:15")["trozos"], [[7890.0, 7935.0], [8180.0, 8235.0]])
        self.assertEqual(lee("/clip 28/12 1:00:00 1:00:30")["directo"], "28/12")
        for mal, dice in (("/clip 24", "dónde empieza"), ("/clip 24 2:11:30", "dónde empieza"), ("/clip 24 2:11 2:14", "¿Son horas"),
                          ("/clip 24 2:11:30 2:14:40", "no puede pasar de 180"), ("/clip 2:14:10 2:11:30", "antes de empezar"),
                          ("/clip 1:75:00 1:76:00", "no existe"), ("/clip 1:00:00 1:00:30 título:", "falta el título")):
            with self.assertRaises(ordenes.FechaMal) as ex:
                ordenes.interpretar(mal)
            self.assertIn(dice, str(ex.exception))
        self.assertIn("/clip 24", ordenes.AYUDA)

    def estado(self):
        return {"vods": {"9": {"titulo": "GTA 6 Modo Historia #24 | PS5", "juego": "Grand Theft Auto VI", "segundos": 12432,
                               "creado": "2026-12-31T13:27:26Z", "estado": "ideas", "yt_tramos": [["slSNowcuENM", -3.0, 12436]],
                               "ideas": [{"n": n, "estado": "propuesta", "titulo": "x", "inicio": 1, "fin": 2, "trozos": [[1, 2]]}
                                         for n in range(1, 6)]},
                         "ytd-AAAAAAAAAAA": {"titulo": "GTA 6 #13", "segundos": 9000, "creado": "2026-12-10T13:00:00Z", "estado": "ideas",
                                             "ideas": [{"n": 6, "estado": "propuesta", "titulo": "y", "inicio": 1, "fin": 2,
                                                        "trozos": [[1, 2]]}]}}}

    def pedir(self, e, texto, **k):
        from shorts import principal
        self.assertEqual(ordenes.atender(e, [texto]), [])
        with mock.patch.object(ordenes, "mandar", lambda t: self.mensajes.append(t) or True), \
                mock.patch.object(principal.twitch, "canal", lambda *a, **k_: {"vods": k.get("twitch", [])}), \
                mock.patch.object(principal, "_directos_youtube", lambda: k.get("youtube", [])), contextlib.redirect_stdout(io.StringIO()):
            for d in e.pop("_pedidos_clip"):
                principal._pedido_clip({"twitch": "x"}, e, d)
        return e["vods"]["9"]["ideas"]

    def test_5_se_apunta_como_una_idea_mas(self):
        e = self.estado()
        i = self.pedir(e, "/clip 24 2:11:30 2:14:10")[-1]
        # El 6 es de otro directo: sigue la cuenta sin pisarlo. Los minutos de YouTube pasan a los de Twitch (3 s de desfase)
        self.assertEqual((i["n"], i["trozos"], i["estado"], i["previa"], i["sin_titulo"]), (7, [[7893.0, 8053.0]], "propuesta", "pedida", True))
        self.assertIn("✂️ Idea 7: «GTA 6 Modo Historia #24 | PS5», 2:11:30-2:14:10 (160 s)", self.mensajes[0])
        self.assertIn("YouTube puede bloquearlo", self.mensajes[0])
        self.assertEqual(ordenes.clips_pendientes(e), [("9", i)])
        self.assertTrue(est._activa(e["vods"]["9"]))
        # Con título suyo, sin tocar; y sin decir el directo, el último
        i = self.pedir(e, "/clip 10:00 10:40 título: Rescato a Rafa")[-1]
        self.assertEqual((i["n"], i["titulo"], "sin_titulo" in i), (8, "Rescato a Rafa", False))
        # Más allá del final no se apunta
        with self.assertRaises(ordenes.FechaMal):
            self.pedir(e, "/clip 24 3:40:00 3:40:30")
        self.assertEqual(len(e["vods"]["9"]["ideas"]), 7)
        # Uno que no existe: se dice cuáles hay
        self.pedir(e, "/clip 77 1:00:00 1:00:30")
        self.assertIn("lleva el número 77", self.mensajes[-1])
        # Uno que aún no se había mirado sale de Twitch y no se da por hecho: la ronda lo procesará igual
        self.pedir(e, "/clip 25 1:00:00 1:00:30", twitch=[{"id": "10", "titulo": "GTA 6 #25", "creado": "2027-01-01T13:00:00Z",
                                                          "segundos": 8000, "juego": "Grand Theft Auto VI"}])
        self.assertEqual((e["vods"]["10"]["estado"], len(e["vods"]["10"]["ideas"])), ("pendiente", 1))

    def previas(self, e, ok=True, falla=None, analisis=None):
        from shorts import montaje, principal
        est.guardar(e, self.ruta)
        montados, videos = [], []

        def montar(entrada, trozos, titulo, subs, archivo, reg):
            if falla:
                raise falla
            montados.append((trozos, titulo))

        def titular(idea, *a, **k):
            idea["titulo"] = "Rescato a Rafa a tiros en el almacén"
            return True
        with mock.patch.object(principal.fuente, "urls", lambda *a, **k: {"video": "v"}), \
                mock.patch.object(principal, "_buscar_vod", lambda conf, v, e_: ({"id": v, "titulo": "GTA 6 #24", "juego": "", "segundos": 1,
                                                                                "creado": ""}, {})), \
                mock.patch.object(principal, "_alinear_youtube", lambda *a: None), \
                mock.patch.object(principal.seleccion, "titular_a_mano", titular), \
                mock.patch.object(principal.est, "cargar_analisis", lambda *a: analisis), \
                mock.patch.object(montaje, "montar_trozos", montar), \
                mock.patch.object(montaje, "revisar_desnudos", lambda *a, **k: (ok, "detalle")), \
                mock.patch.object(ordenes, "mandar", lambda t: self.mensajes.append(t) or True), \
                mock.patch.object(ordenes, "mandar_video", lambda a, t, **k: videos.append(t) or True), contextlib.redirect_stdout(io.StringIO()):
            principal._previas_clip({}, self.ruta, self.dir)
        return est.cargar(self.ruta)["vods"]["9"]["ideas"][-1], montados, videos

    def test_6_se_monta_y_se_ensena_antes_de_subirlo(self):
        e = self.estado()
        self.pedir(e, "/clip 24 2:11:30 2:14:10")
        i, montados, videos = self.previas(e)
        self.assertEqual(montados, [([[7893.0, 8053.0]], "Rescato a Rafa a tiros en el almacén")])
        self.assertEqual((i["estado"], i["previa"], "sin_titulo" in i), ("propuesta", "mandada", False))
        self.assertIn("✂️ 7. Rescato a Rafa a tiros en el almacén (160 s)\n/subir 7 mañana 19:00", videos[0])
        self.assertEqual(ordenes.clips_pendientes(est.cargar(self.ruta)), [])
        # Nada se sube solo; y luego va con /subir como cualquier otra
        e = est.cargar(self.ruta)
        ordenes.atender(e, ["/subir 7 mañana 19:00"], programados=[])
        self.assertEqual(e["vods"]["9"]["ideas"][-1]["estado"], "en_cola")

    def test_7_avisos_y_fallos(self):
        e = self.estado()
        self.pedir(e, "/clip 24 2:11:30 2:14:10")
        linea = "1" * 7900 + "0" * 20 + "1" * 5000
        i, _, videos = self.previas(e, ok=False, analisis={"linea_hud": linea, "subtitulos": [], "duracion": 12432})
        self.assertEqual((i["estado"], i["frenada_por"]), ("frenada", "filtro"))
        self.assertIn("/forzar 7", videos[0])
        self.assertIn("cinemática en 2:11:40-2:12:00", videos[0])
        # Si no se puede montar, se reintenta con espera, se avisa una vez y a la tercera se deja
        e = self.estado()
        self.pedir(e, "/clip 24 2:11:30 2:14:10")
        self.mensajes.clear()
        for vez in (1, 2, 3):
            i, _, videos = self.previas(e, falla=RuntimeError("ffmpeg se ha caído"))
            self.assertEqual((i["previa_fallos"], videos), (vez, []))
            self.assertEqual(ordenes.clips_pendientes(est.cargar(self.ruta)), [])
            e = est.cargar(self.ruta)
            e["vods"]["9"]["ideas"][-1].pop("previa_reintentar")
        self.assertEqual((i["previa"], len(self.mensajes)), ("fallida", 2))

    def test_8_subirlo_sin_esperar_a_verlo(self):
        e = self.estado()
        i = self.pedir(e, "/clip 24 2:11:30 2:12:10")[-1]
        ordenes.atender(e, ["/subir 7 mañana 19:00"], programados=[])
        self.assertEqual((i["estado"], i["previa"], ordenes.clips_pendientes(e)), ("en_cola", "directa", []))
        ordenes.atender(e, ["/titulo 7 Rescato a Rafa a tiros"])
        self.assertNotIn("sin_titulo", i)

    def test_8b_forzar_salta_el_margen_de_dos_horas(self):
        """31-dic: el clip 12 (100 s) pedido a las 23:05 para las 23:40; sin las 2 horas, el bot no lo dejaba subir de ninguna forma."""
        from shorts import largos
        ahora = datetime(2026, 12, 31, 22, 13, tzinfo=timezone.utc)

        def pedir(texto):
            e = self.estado()
            e["vods"]["9"]["ideas"].append({"n": 12, "estado": "propuesta", "titulo": "Rescato a Rafa", "inicio": 7893.0, "fin": 8238.0,
                                            "trozos": [[7893.0, 7938.0], [8183.0, 8238.0]]})
            r = ordenes.atender(e, [texto], ahora=ahora, programados=[])
            return e["vods"]["9"]["ideas"][-1], "\n".join(r), e
        i, r, _ = pedir("/subir 12 hoy 23:40")
        self.assertEqual(i["estado"], "propuesta")
        self.assertIn("/subir 12 hoy 23:40 forzar", r)
        i, r, _ = pedir("/subir 12 hoy 23:40 igual")                    # («igual» es para los choques: aquí no basta)
        self.assertEqual(i["estado"], "propuesta")
        for texto in ("/subir 12 hoy 23:40 forzar", "/subir forzar 12 hoy 23:40", "/subir 12 hoy 23:40 a la fuerza"):
            i, r, _ = pedir(texto)
            self.assertEqual((i["estado"], i["publicar_en"], i["sin_margen"]), ("en_cola", "2026-12-31T22:40:00Z", True), texto)
            self.assertIn("puede bloquearla ya publicada", r)
            with mock.patch.object(est, "ahora", lambda: ahora):
                self.assertFalse(largos._sin_margen(i))                 # (al montarla, tampoco se devuelve)
                self.assertTrue(largos._sin_margen(dict(i, sin_margen=False)))
        i, _, e = pedir("/subir 12 ya forzar")
        self.assertEqual((i["estado"], i["publicar_en"]), ("en_cola", None))
        # Al volver a pedirla sin «forzar» o cancelarla, el permiso no se queda puesto
        ordenes.atender(e, ["/cancelar 12"], ahora=ahora, programados=[])
        self.assertNotIn("sin_margen", i)
        i, _, e = pedir("/subir 12 hoy 23:40 forzar")
        ordenes.atender(e, ["/subir 12 mañana 19:00"], ahora=ahora, programados=[])
        self.assertEqual((i["publicar_en"], "sin_margen" in i), ("2027-01-01T18:00:00Z", False))
        # En el título no cuenta, y las cortas no necesitan nada
        i, _, _ = pedir("/subir 12 hoy 23:40 título: Me sacan a la fuerza")
        self.assertEqual((i["estado"], i["titulo"]), ("propuesta", "Me sacan a la fuerza"))
        # No salta las 2 horas con un vídeo ni el filtro de desnudos
        e = self.estado()
        r = "\n".join(ordenes.atender(e, ["/subir 1 hoy 23:40 forzar"], ahora=ahora, programados=[
            {"id": "v", "titulo": "Vídeo", "publicar_en": "2026-12-31T23:00:00Z", "segundos": 900, "canal": "directo"}]))
        self.assertNotEqual(e["vods"]["9"]["ideas"][0].get("publicar_en"), "2026-12-31T22:40:00Z")
        self.assertNotIn("revisado_a_mano", e["vods"]["9"]["ideas"][0])

    def test_9_el_titulo_sabe_de_que_va_la_mision(self):
        from shorts import vision
        a = {"duracion": 12000, "subtitulos": [{"t0": 7800.0, "t1": 7803.0, "texto": "Tienes que recuperar mi coche"},
                                               {"t0": 7900.0, "t1": 7903.0, "texto": "Sube, sube"}], "linea_hud": "1" * 12000}
        textos, vistos = [], []

        def pedir(conf, sistema, texto, ctx, validar=None, **k):
            textos.append(texto)
            return {"titulo": "Recupero el coche que nos robaron", "gancho": "¡Es mío!"}

        def mirar(fotos, *a_, pregunta="", **k):
            vistos.append(len(fotos))
            return {"descripcion": "Un hombre se sube a un coche azul", "accion": 5, "bruto": {"como_acaba": "arranca y se va"}}
        idea = {"inicio": 7890.0, "fin": 8235.0, "trozos": [[7890.0, 7935.0], [8180.0, 8235.0]], "titulo": "Clip de GTA 6"}
        with mock.patch.object(vision, "mirar", mirar), mock.patch.object(seleccion.ia, "pedir", pedir):
            self.assertTrue(seleccion.titular_a_mano(idea, a, {}, {}, lambda t: ("foto", t), lambda *_: None))
        self.assertEqual((idea["titulo"], idea["gancho"], vistos), ("Recupero el coche que nos robaron", "¡Es mío!", [12]))
        self.assertIn("Lo que se decía justo antes", textos[0])
        self.assertIn("recuperar mi coche", textos[0])
        self.assertNotIn("racha", textos[0])
        # Sin imagen ni IA, se queda el genérico y no se rompe nada
        idea = {"inicio": 7890.0, "fin": 7935.0, "trozos": [[7890.0, 7935.0]], "titulo": "Clip de GTA 6"}
        with mock.patch.object(seleccion.ia, "pedir", mock.Mock(side_effect=seleccion.ia.FalloIA("caída"))):
            self.assertFalse(seleccion.titular_a_mano(idea, a, {}, {}, lambda t: None, lambda *_: None))
        self.assertEqual(idea["titulo"], "Clip de GTA 6")


class TestClipCanalPrincipal(unittest.TestCase):
    """2-ene: Juan necesitaba para ese mismo día un Short de un minuto exacto de un vídeo de Cacharrear con Juan. /clip solo sabía
    de directos y /video propone lo que ve la IA. Y el título, puesto todo el Short."""

    YT = "AZ_Hro569kU"
    ORDEN = ("/clip https://www.youtube.com/watch?si=wv8L&t=990&v=AZ_Hro569kU&feature=youtu.be 16:36 17:16 17:30 17:44 "
             "título: Activa tu usuario offline\ndescripción: Si no te deja abrir YouTube:\n\n1️⃣ Lanza OnionHEN a las 10:30 11:00")
    VIDEO = {"id": YT, "titulo": "Exploit sin DNS", "segundos": 1595, "privacidad": "public", "emision": "none", "canal": "UCp"}

    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.ruta = os.path.join(self.dir, "estado.json")
        self.mensajes = []

    def estado(self):
        def ideas(*ns):
            return [{"n": n, "estado": "propuesta", "titulo": "x", "inicio": 1, "fin": 2, "trozos": [[1, 2]]} for n in ns]
        return {"vods": {"9": {"titulo": "GTA 6 #24", "segundos": 12432, "estado": "ideas", "creado": "2026-12-31T13:27:26Z",
                               "yt_directo": "slSNowcuENM", "ideas": ideas(1, 2)},
                         "yt:VVVVVVVVVVV": {"titulo": "Otro", "segundos": 600, "estado": "ideas", "ideas": ideas(161, 162)},
                         "yt:WWWWWWWWWWW": {"titulo": "Otro más", "segundos": 600, "estado": "ideas", "ideas": ideas(163, 321, 322)}}}

    def pedir(self, e, texto, video=None, cred=True):
        from shorts import largos, principal
        self.assertEqual(ordenes.atender(e, [texto]), [])
        with mock.patch.object(ordenes, "mandar", lambda t, **k: self.mensajes.append(t) or True), \
                mock.patch.object(largos, "credenciales", lambda: {"x": "y"} if cred else None), \
                mock.patch.object(largos, "acceso", lambda: "token"), \
                mock.patch.object(largos, "info_video", lambda t, i: dict(self.VIDEO, id=i, **(video or {}))), \
                mock.patch.object(principal.twitch, "canal", lambda *a, **k: {"vods": []}), \
                mock.patch.object(principal, "_directos_youtube", lambda: []), contextlib.redirect_stdout(io.StringIO()):
            for d in e.pop("_pedidos_clip"):
                principal._pedido_clip({"twitch": "x", "youtube_canal_principal": "UCp"}, e, d)
        return e

    def test_1_como_se_escribe(self):
        d = ordenes.interpretar(self.ORDEN)[1]
        self.assertEqual((d["trozos"], d["titulo"]), ([[996.0, 1036.0], [1050.0, 1064.0]], "Activa tu usuario offline"))
        self.assertEqual(d["descripcion"], "Si no te deja abrir YouTube:\n\n1️⃣ Lanza OnionHEN a las 10:30 11:00")
        # El id de un vídeo puede acabar en «-»; sin descripción, los datos de siempre
        d = ordenes.interpretar("/clip https://youtu.be/AAAAAAAAAA- 16:36 17:16 título: X")[1]
        self.assertEqual((d["directo"], "descripcion" in d), ("https://youtu.be/AAAAAAAAAA-", False))
        self.assertIn("/clip <enlace>", ordenes.AYUDA)
        self.assertLess(len(ordenes.AYUDA), 4000)                       # (cabe en un mensaje de Telegram)

    def test_2_se_apunta_en_su_video(self):
        e = self.pedir(self.estado(), self.ORDEN)
        v = e["vods"]["yt:" + self.YT]
        i = v["ideas"][0]
        self.assertEqual((i["n"], i["estado"], i["previa"], v["estado"], v["canal"]), (331, "propuesta", "pedida", "ideas", "principal"))
        self.assertEqual((i["inicio"], i["fin"], i["gancho"]), (996.0, 1064.0, "Si no te deja abrir YouTube:"))
        self.assertIn("✂️ 🔧 Idea 331: «Exploit sin DNS», 0:16:36-0:17:16 + 0:17:30-0:17:44 (54 s)", self.mensajes[0])
        self.assertEqual([k for k, _ in ordenes.clips_pendientes(e)], ["yt:" + self.YT])
        self.assertNotIn("principal", {k for k in e if (e.get(k) or {}).get("reservas")})   # (no parece un /video en marcha)
        # Otro del mismo vídeo sigue la cuenta, y nunca pisa el número de otro vídeo que comparta decena
        self.pedir(e, "/clip https://youtu.be/AZ_Hro569kU 1:00 1:30 título: Otro")
        self.assertEqual(v["ideas"][-1]["n"], 332)
        self.pedir(e, "/clip https://youtu.be/VVVVVVVVVVV 1:00 1:30 título: Otro")
        self.assertEqual(e["vods"]["yt:VVVVVVVVVVV"]["ideas"][-1]["n"], 341)

    def test_3_lo_que_no_vale(self):
        for orden, dice in (("/clip https://youtu.be/AZ_Hro569kU 16:36 17:16", "dime también el título"),
                            ("/clip https://youtu.be/AZ_Hro569kU 26:00 27:00 título: X", "dura 0:26:35")):
            e = self.estado()
            with self.assertRaises(ordenes.FechaMal) as ex:
                self.pedir(e, orden)
            self.assertIn(dice, str(ex.exception))
            self.assertNotIn("yt:" + self.YT, e["vods"])                # (y no queda a medias en el estado)
        for video in ({"privacidad": "unlisted"}, {"privacidad": "private"}, {"emision": "upcoming"}):
            e = self.pedir(self.estado(), self.ORDEN, video)
            self.assertIn("aún no es público", self.mensajes[-1])
            self.assertNotIn(self.YT, json.dumps(e))
        # De otro canal, o sin la clave del principal: como siempre, se busca entre los directos
        for k in ({"video": {"canal": "UCotro"}}, {"cred": False}):
            e = self.pedir(self.estado(), self.ORDEN, **k)
            self.assertNotIn(self.YT, json.dumps(e))
            self.assertTrue(self.mensajes[-1].startswith("⚠️ /clip"))
        # El enlace de un directo suyo sigue siendo un directo
        e = self.pedir(self.estado(), "/clip https://youtu.be/slSNowcuENM 1:00:00 1:00:30 título: Rescato a Rafa")
        self.assertEqual(e["vods"]["9"]["ideas"][-1]["titulo"], "Rescato a Rafa")

    def previa(self, e, falla=None):
        from shorts import largos, montaje, principal
        est.guardar(e, self.ruta)
        videos, montado = [], {}

        def montar(lista, trozos, titulo, subs, archivo, reg, **k):
            if falla:
                raise falla
            montado.update(k, trozos=trozos, titulo=titulo, archivo=archivo)
        with mock.patch.object(largos.fuente, "proxy", lambda: "p"), \
                mock.patch.object(largos.fuente, "espejo", lambda *a, **k: "lista.m3u8"), \
                mock.patch.object(largos, "silencios", lambda l, t, ancho: [(t - 0.5, t - 0.1)] if t in (996, 1050) else
                                  [(t + 0.4, t + 0.8)] if t == 1064 else []), \
                mock.patch.object(largos, "subtitulos_tramo", lambda *a, **k: {"subtitulos": [{"t0": 997, "t1": 999, "texto": "Hola"}]}), \
                mock.patch.object(montaje, "montar_trozos", montar), \
                mock.patch.object(montaje, "revisar_desnudos", mock.Mock(side_effect=AssertionError("es un tutorial"))), \
                mock.patch.object(ordenes, "mandar", lambda t, **k: self.mensajes.append(t) or True), \
                mock.patch.object(ordenes, "mandar_video", lambda a, t, **k: videos.append(t) or True), contextlib.redirect_stdout(io.StringIO()):
            principal._previas_clip({"principal": {"titulo_s": 5, "recorte_lateral": 0.08}}, self.ruta, self.dir, restaurado="9")
        return est.cargar(self.ruta)["vods"]["yt:" + self.YT]["ideas"][0], montado, videos

    def test_4_se_ensena_con_el_titulo_todo_el_short(self):
        i, montado, videos = self.previa(self.pedir(self.estado(), self.ORDEN))
        self.assertIsNone(montado["titulo_s"])
        self.assertEqual((montado["recorte"], montado["marca"], ":" in os.path.basename(montado["archivo"])), (0, "", False))
        # Los cortes, en la pausa de voz; y lo que se ve es lo que luego se sube (no se vuelve a mover)
        self.assertEqual(i["trozos"], [[995.7, 1036.0], [1049.7, 1064.6]])
        self.assertEqual((i["inicio"], i["fin"], i["ajustado"], i["previa"]), (995.7, 1064.6, True, "mandada"))
        self.assertIn("✂️ 🔧 331. Activa tu usuario offline (55 s)\n/subir 331 mañana 19:00", videos[0])
        from shorts import largos
        largos._a_las_pausas(i, "lista.m3u8")
        self.assertEqual(i["trozos"], [[995.7, 1036.0], [1049.7, 1064.6]])

    def test_5_youtube_en_pausa(self):
        from shorts import largos
        with mock.patch.object(largos.fuente, "es_bloqueo", lambda ex: True):
            i, _, videos = self.previa(self.pedir(self.estado(), self.ORDEN), falla=RuntimeError("bot"))
        self.assertEqual((i["previa"], videos), ("pedida", []))
        self.assertIn("frenada la conexión de casa.", self.mensajes[-1])
        self.assertNotIn("Twitch", self.mensajes[-1])

    def test_6_la_descripcion_y_la_subida(self):
        from shorts import largos
        e = self.pedir(self.estado(), self.ORDEN)
        v = e["vods"]["yt:" + self.YT]
        texto = largos.descripcion(v, v["ideas"][0])
        self.assertTrue(texto.startswith("Si no te deja abrir YouTube:\n\n1️⃣ Lanza OnionHEN"))
        self.assertIn("https://youtu.be/AZ_Hro569kU?t=994", texto)
        # Dura menos de un minuto: se puede pedir para dentro de un rato, sin las 2 horas de margen
        ordenes.atender(e, ["/subir 331 hoy 19:00"], ahora=datetime(2027, 1, 2, 17, 30, tzinfo=timezone.utc), programados=[])
        self.assertEqual((v["ideas"][0]["estado"], v["ideas"][0]["publicar_en"]), ("en_cola", "2027-01-02T18:00:00Z"))

    def test_7_las_demas_ideas_no_cambian(self):
        """El título de las ideas de siempre, los primeros segundos; y sus cortes no se tocan."""
        from shorts import largos, montaje
        visto = {}
        idea = {"trozos": [[60, 100]], "titulo": "T", "tipo": "tutorial"}
        with mock.patch.object(largos.fuente, "proxy", lambda: "p"), mock.patch.object(largos.fuente, "espejo", lambda *a, **k: "l"), \
                mock.patch.object(largos, "silencios", mock.Mock(side_effect=AssertionError("no toca"))), \
                mock.patch.object(montaje, "montar_trozos", lambda *a, **k: visto.update(k)):
            largos._montar_idea(self.YT, idea, {"palabras": [[61, 62, "a"]], "subtitulos": [{"t0": 61, "t1": 62, "texto": "A b"}]},
                                "s.mp4", lambda *_: None, {"principal": {"titulo_s": 5}})
        self.assertEqual((visto["titulo_s"], idea["trozos"]), (5, [[60, 100]]))


class TestBotones(unittest.TestCase):
    """2-ene: 79 de 114 ideas sin contestar, porque decir que no era escribir «/no N motivo». Botones debajo de cada vídeo."""

    def estado(self):
        def idea(n, **k):
            return dict({"n": n, "estado": "propuesta", "titulo": f"Idea {n}", "inicio": 1, "fin": 2, "trozos": [[1, 2]]}, **k)
        return {"vods": {"9": {"titulo": "GTA 6 #24", "ideas": [idea(1), idea(2, estado="programada", youtube="x")]},
                         "10": {"titulo": "GTA 6 #25", "ideas": [idea(1)]},
                         "yt:VVVVVVVVVVV": {"titulo": "Tutorial", "ideas": [idea(331)]}}}

    def votar(self, e, clave, n, voto):
        r = ordenes.atender(e, [f"/voto {clave} {n} {voto} 77 123"])
        return r, e.pop("_votos", None)

    def test_1_el_teclado(self):
        t = ordenes.teclado("9", 1)["inline_keyboard"]
        self.assertEqual([b["text"] for f in t for b in f], ["👍 Me gusta", "👎 No", "👎 Se corta", "👎 No pasa nada", "👎 Solo conduce"])
        t = ordenes.teclado("yt_h:" + "a" * 24, 331, "no:c")["inline_keyboard"]
        self.assertEqual([b["text"] for f in t for b in f],
                         ["👍 Me gusta", "👎 No", "✅ 👎 Se corta", "👎 No se entiende", "👎 Relleno"])
        self.assertTrue(all(len(b["callback_data"].encode()) <= 64 for f in t for b in f))      # (el tope de Telegram)
        for canal, motivos in ordenes.VOTOS.items():
            self.assertTrue(all(m in ordenes.MOTIVOS_CORTOS and m in ordenes.ROTULOS for m in motivos), canal)

    def test_2_solo_los_administradores(self):
        def boton(uid, data="v|9|1|si", chat=-100, **k):
            return {"id": "55", "from": dict({"id": uid}, **k), "data": data, "message": {"message_id": 77, "chat": {"id": chat}}}
        ups = [boton(11), boton(22), boton(11, chat=-5), boton(11, data="otra cosa"), boton(11, data="v|9|1|borra"),
               boton(11, data="v|9 x|1|si"), boton(11, is_bot=True), boton(11, data="v|9|1|no:p")]
        pedido = {}

        def api(metodo, datos=None, **k):
            if metodo == "getUpdates":
                pedido.update(datos)
                return resp(200, {"ok": True, "result": [{"update_id": i, "callback_query": q} for i, q in enumerate(ups, 1)]})
            return resp(200, {"ok": True, "result": [{"user": {"id": 11}}]})
        with mock.patch.object(ordenes, "_api", api), \
                mock.patch.dict(os.environ, {"TELEGRAM_ORDENES_TOKEN": "t", "TELEGRAM_CHAT_ID": "-100"}):
            textos, sig = ordenes.mensajes_nuevos(0)
        self.assertEqual((textos, sig), (["/voto 9 1 si 77 55", "/voto 9 1 no:p 77 55"], 9))
        self.assertIn("callback_query", pedido["allowed_updates"])

    def test_3_me_gusta_y_no(self):
        e = self.estado()
        r, votos = self.votar(e, "9", 1, "no:c")
        i = e["vods"]["9"]["ideas"][0]
        self.assertEqual((r, i["estado"], i["motivo"], i["voto"]), ([], "descartada", "se corta antes de acabar", "no:c"))
        self.assertEqual(e["gustos"]["no"], ["«Idea 1» — se corta antes de acabar"])
        self.assertEqual(e["vods"]["10"]["ideas"][0]["estado"], "propuesta")    # (el mismo número, de otro directo)
        self.assertEqual(votos[0]["mensaje"], 77)
        self.assertEqual(votos[0]["teclado"]["inline_keyboard"][1][0]["text"], "✅ 👎 Se corta")
        # Cambia de opinión: vuelve a la lista y deja de contar como rechazo
        self.votar(e, "9", 1, "si")
        self.assertEqual((i["estado"], "motivo" in i, e["gustos"]["no"], e["gustos"]["si"]), ("propuesta", False, [], ["Idea 1"]))
        # 👍 no sube nada; y si luego la sube, no se apunta dos veces
        ordenes.atender(e, ["/subir 1 mañana 19:00"], programados=[])
        ordenes.apuntar_subida(e, e["vods"]["9"]["ideas"][0])
        self.assertEqual(e["gustos"]["si"], ["Idea 1"])
        # Pulsar dos veces lo mismo no repite nada
        self.votar(e, "10", 1, "no")
        self.votar(e, "10", 1, "no")
        self.assertEqual(e["gustos"]["no"], ["«Idea 1»"])

    def test_4_lo_publicado_no_se_toca(self):
        e = self.estado()
        self.votar(e, "9", 2, "no")
        self.assertEqual((e["vods"]["9"]["ideas"][1]["estado"], e["gustos"]["no"]), ("programada", ["«Idea 2»"]))
        # Si ya contaba como elegida por haberla subido, lo último que dice es lo que vale
        ordenes.apuntar_subida(e, e["vods"]["9"]["ideas"][1])
        self.votar(e, "9", 2, "no:p")
        self.assertEqual((e["gustos"]["si"], e["gustos"]["no"]), ([], ["«Idea 2» — no pasa nada"]))
        # Una frenada por el filtro de desnudos sigue frenada aunque se cambie de opinión
        i = e["vods"]["9"]["ideas"][0]
        i.update(estado="frenada", frenada_por="filtro")
        self.votar(e, "9", 1, "no")
        self.votar(e, "9", 1, "si")
        self.assertEqual(i["estado"], "frenada")
        r, votos = self.votar(e, "9", 50, "si")
        self.assertIn("muy antigua", r[0])
        self.assertIsNone(votos)
        # Se votó con el vídeo en Oculto y ya es público: el número manda
        self.votar(e, "yt_h:" + "a" * 24, 331, "si")
        self.assertEqual(e["vods"]["yt:VVVVVVVVVVV"]["ideas"][0]["voto"], "si")
        self.assertEqual(e["gustos_principal"]["si"], ["Idea 331"])

    def test_5_lo_que_el_juez_fallo(self):
        e = self.estado()
        e["vods"]["9"]["ideas"] = [
            {"n": 1, "estado": "subida", "titulo": "Me estampo", "nota_juez": 5, "que_pasa": "choca con un camión", "trozos": []},
            {"n": 2, "estado": "descartada", "titulo": "Huyo", "nota_juez": 9, "motivo": "no pasa nada", "trozos": []},
            {"n": 3, "estado": "propuesta", "titulo": "Sin contestar", "nota_juez": 9, "trozos": []},
            {"n": 4, "estado": "subida", "titulo": "Bien puesta", "nota_juez": 8, "trozos": []},
            {"n": 5, "estado": "subida", "titulo": "Al final no", "nota_juez": 8, "voto": "no", "trozos": []}]
        e["vods"]["yt_h:abc"] = {"oculto": True, "ideas": [{"n": 401, "estado": "descartada", "titulo": "Secreto", "nota_juez": 9}]}
        t = ordenes.texto_gustos(e)
        self.assertIn("DEMASIADO BAJAS", t)
        self.assertIn("«Me estampo» (choca con un camión): un 5", t)
        self.assertIn("«Huyo»: un 9; no pasa nada", t)
        self.assertIn("«Al final no»: un 8", t)
        self.assertNotIn("Sin contestar", t)                    # (no contestar no es decir que no)
        self.assertNotIn("Bien puesta", t)
        self.assertNotIn("Secreto", ordenes.texto_gustos(e, canal="principal"))

    def test_6_el_video_lleva_los_botones(self):
        archivo = os.path.join(tempfile.mkdtemp(), "v.mp4")
        with open(archivo, "wb") as f:
            f.write(b"x")
        llamadas = []

        def correr(c, **k):
            llamadas.append(c)
            return type("P", (), {"stdout": "400" if any("reply_markup" in x for x in c) else "200"})()
        with mock.patch("subprocess.run", correr), contextlib.redirect_stdout(io.StringIO()), \
                mock.patch.dict(os.environ, {"TELEGRAM_ORDENES_TOKEN": "123:S", "TELEGRAM_CHAT_ID": "-100"}):
            self.assertTrue(ordenes.mandar_video(archivo, "hola", ligero=False, botones=ordenes.teclado("9", 1)))
            self.assertEqual(len(llamadas), 2)                  # (si Telegram no quiere los botones, el vídeo llega igual)
            self.assertTrue(ordenes.mandar_video(archivo, "hola", ligero=False))
        self.assertEqual(len(llamadas), 3)
        self.assertEqual(json.loads(next(x for x in llamadas[0] if x.startswith("reply_markup="))[13:]), ordenes.teclado("9", 1))

    def test_7_el_visto_bueno_en_el_boton(self):
        hechas = []
        with mock.patch.object(ordenes, "_api", lambda m, d=None, **k: hechas.append((m, d)) or resp(400, {})), \
                contextlib.redirect_stdout(io.StringIO()), mock.patch.dict(os.environ, {"TELEGRAM_CHAT_ID": "-100"}):
            ordenes.marcar_votos(self.votar(self.estado(), "9", 1, "si")[1])
        self.assertEqual([m for m, _ in hechas], ["answerCallbackQuery", "editMessageReplyMarkup"])
        self.assertEqual((hechas[1][1]["message_id"], hechas[1][1]["reply_markup"]["inline_keyboard"][0][0]["text"]),
                         (77, "✅ 👍 Me gusta"))


class TestGolpes(unittest.TestCase):
    """2-ene: los choques gustan, pero duran un segundo y el barrido mira un fotograma cada 5. El golpe se oye: ahí se mira."""

    def finos(self, dur=400):
        import numpy as np
        from shorts import senales
        rng = np.random.default_rng(1)
        x = -45 + rng.normal(0, 1, int(dur / senales.FINO))

        def sonido(t, sube, dura):
            k = int(t / senales.FINO)
            x[k:k + int(dura / senales.FINO)] += sube
        for t in (100, 200, 320):
            sonido(t, 25, 0.6)                                  # choques
        for k in range(12):
            sonido(150 + 0.5 * k, 25, 0.25)                     # un tiroteo
        sonido(250, 25, 0.05)                                   # un clic
        return {k: float(v) for k, v in enumerate(x)}

    def test_1_golpes_secos_y_sueltos(self):
        from shorts import senales
        fotos = [{"t": float(t), "acc": 1.0 if 200 < t < 208 else 8.0} for t in range(400)]
        g = senales.golpes(self.finos(), fotos)
        self.assertEqual(sorted(round(t) for t, _ in g), [100, 200, 320])
        self.assertEqual(round(g[0][0]), 200)                   # (el que para la imagen, el primero)
        self.assertEqual(senales.golpes({}), [])
        self.assertEqual(senales.golpes({k: -90.0 for k in range(1000)}), [])
        # Con la línea del minimapa, solo los de partida: los de las cinemáticas quitaban el sitio a los buenos (2-ene)
        g = senales.golpes(self.finos(), linea="1" * 190 + "0" * 20 + "f" * 200, maximo=2)
        self.assertEqual(sorted(round(t) for t, _ in g), [100, 320])

    def test_2_con_ffmpeg_de_verdad(self):
        """La medida nueva sale en la misma lectura y no cambia el volumen de siempre."""
        import subprocess as sp
        from shorts import senales
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d, True)
        lista = os.path.join(d, "l.m3u8")
        sp.run(["ffmpeg", "-nostdin", "-loglevel", "error", "-y", "-f", "lavfi", "-i", "anoisesrc=r=48000:d=40:a=0.9:seed=4", "-af",
                "volume=volume='if(between(t,20,20.6),0.9,0.01)':eval=frame", "-c:a", "aac", "-f", "hls", "-hls_time", "5",
                "-hls_list_size", "0", lista], check=True)
        finos = {}
        con = senales.volumen(lista, 40, lambda *_: None, finos=finos)
        self.assertEqual(con, senales.volumen(lista, 40, lambda *_: None))
        self.assertGreater(len(finos), 700)
        self.assertEqual([round(t) for t, _ in senales.golpes(finos)], [20])

    def analisis(self):
        return {"duracion": 1200, "linea_hud": "1" * 900 + "0" * 300, "ventanas": [], "subtitulos": [],
                "golpes": [[500.0, 60], [505.0, 50], [700.0, 55], [950.0, 70], [620.0, 40], [200.0, 80]]}

    def mirar(self, responde, conf=None, ctx=None):
        from shorts import vision
        pedidas, preguntas = [], []

        def mirar(fotos, c, registro=print, caidos=None, pregunta=None, **k):
            preguntas.append(pregunta)
            r = responde(pedidas[-1])
            return r and {"descripcion": r.get("que_pasa", ""), "accion": 8, "modelo": "m", "bruto": r}
        ctx = ctx if ctx is not None else {}
        with mock.patch.object(vision, "mirar", mirar):
            esc = seleccion.mirar_golpes(self.analisis(), {}, conf or dict(CONF, golpes={"activo": True, "maximo": 14}, ignorar_inicio_s=300), ctx,
                                         lambda t: pedidas.append(t) or "f", lambda *_: None)
        return esc, pedidas, preguntas, ctx

    def test_3_se_mira_la_imagen_donde_suena(self):
        bueno = {"hay": True, "clave": 6, "que_pasa": "Se estampa con la moto contra un camión", "como_acaba": "queda en el suelo", "nota": 8}
        esc, pedidas, preguntas, ctx = self.mirar(lambda t: bueno if 490 < t < 520 else {"hay": False})
        # Ni el arranque del directo (200), ni fuera de la partida (950), ni dos veces el mismo sitio (505)
        self.assertEqual(len(preguntas), 3)
        self.assertEqual({round(t + 0.0) for t in pedidas if t in (500.0, 700.0, 620.0)}, {500, 700, 620})
        self.assertIn("6=+0.0", preguntas[0])
        self.assertEqual(len(esc), 1)
        self.assertEqual((esc[0]["golpe"], esc[0]["barrido"]), (500.0, True))
        self.assertTrue(esc[0]["inicio"] < 480 and 505 < esc[0]["fin"] < 515)
        self.assertTrue(ctx["escenas"][0]["acaba"])
        # Lo que solo suena, no vale; ni lo que ya vio el barrido
        self.assertEqual(self.mirar(lambda t: {"hay": True, "clave": 0, "que_pasa": "Se oye un golpe muy fuerte", "nota": 9})[0], [])
        vista = {"escenas": [{"ini": 490, "fin": 510, "que": "Choca contra un camión", "acaba": True, "como": "x"}]}
        self.assertEqual(len(self.mirar(lambda t: {"hay": False}, ctx=vista)[2]), 2)

    def test_4_apagado_o_sin_datos(self):
        self.assertEqual(self.mirar(lambda t: None, conf=dict(CONF, golpes={}))[2], [])
        a = self.analisis()
        del a["golpes"]                                         # (un análisis guardado de antes)
        self.assertEqual(seleccion.mirar_golpes(a, {}, dict(CONF, golpes={"maximo": 3}), {}, lambda t: "f", lambda *_: None), [])

    def test_5_tres_fotogramas_pegados_al_golpe(self):
        from shorts import vision
        vistos = []
        m = {"inicio": 475.0, "fin": 507.0, "golpe": 500.0, "tipo": "accion", "titulo": "x"}
        with mock.patch.object(vision, "mirar", lambda *a, **k: None):
            seleccion._mirar_historia(m, CONF, {}, lambda t: vistos.append(t) or "f", lambda *_: None)
        self.assertTrue({499.3, 500.0, 500.7, 502.2} <= {round(t, 1) for t in vistos})

    def test_6_el_choque_del_barrido_tampoco_se_pierde(self):
        """Del #24: «choca contra un camión cisterna» en el barrido y «un coche circula» en la segunda mirada, que lo tiraba."""
        from shorts import vision
        a = dict(self.analisis(), golpes=[[447.3, 30]])
        r = {"hay": True, "que_pasa": "Choca contra un camión cisterna y lo vuelca", "empieza": 2, "acaba": 12, "nota": 7,
             "como_acaba": "el camión queda volcado"}

        def barrer(que="", clave=10):
            dicho = [dict(r, clave=clave, que_pasa=que or r["que_pasa"])]
            with mock.patch.object(vision, "mirar", lambda *a_, **k: dicho and {"descripcion": "x", "accion": 8, "bruto": dicho.pop()}):
                return seleccion.barrer(a, {}, dict(CONF, barrido={"ventana_s": 100, "paso_s": 80, "cada_s": 5, "maximo": 1},
                                                    ignorar_inicio_s=400), {}, lambda t: "f", lambda *_: None)
        m, = barrer()                                           # (ventana 400-500: el fotograma 10 es el de 446 s)
        self.assertEqual(m["golpe"], 447.3)                     # el segundo exacto lo da el sonido
        self.assertEqual(barrer(clave=16)[0]["golpe"], 476.0)   # si no se oye nada cerca, el fotograma en que se vio
        self.assertNotIn("golpe", barrer("Dispara contra varios guardias en un almacén")[0])

    def test_7_si_la_segunda_mirada_no_lo_ve_una_mas_de_cerca(self):
        """Prueba del #24 (2-ene): 1:19:02 «un coche circula», y 12 fotogramas pegados sí veían el camión."""
        from shorts import vision

        def confirmar(bruto, **mas):
            c = dict({"inicio": 480.0, "fin": 520.0, "golpe": 500.0, "tipo": "accion", "titulo": "x", "accion": 3,
                      "vista": "Un coche circula por la autopista", "barrido": True}, **mas)
            pedidas = []
            with mock.patch.object(vision, "mirar", lambda *a, **k: pedidas.append(k["pregunta"]) or {"descripcion": "x", "accion": 1,
                                                                                                         "bruto": bruto}):
                return seleccion.confirmar_golpe(c, CONF, {}, lambda t: "f", lambda *_: None), c, pedidas
        bueno = {"hay": True, "clave": 9, "nota": 9, "que_pasa": "Choca contra un camión y lo vuelca", "como_acaba": "queda volcado"}
        ok, c, pedidas = confirmar(bueno)
        self.assertTrue(ok and "parece haber un golpe" in pedidas[0])
        self.assertEqual((c["accion"], c["golpe"], c["acaba_s"], c["final_visto"]), (8, 502.2, 504.7, True))
        self.assertIn("vuelca", c["vista"])
        self.assertTrue(seleccion.acaba_en_golpe(c))            # (y el golpe cuenta como final)
        for malo in (dict(bueno, hay=False), dict(bueno, clave=0), dict(bueno, nota=3), dict(bueno, clave=40),
                     dict(bueno, que_pasa="El coche blanco circula por la autopista"), {}):
            ok, c, _ = confirmar(malo)
            self.assertFalse(ok, malo)
            self.assertEqual((c["accion"], c["vista"], c["golpe"]), (3, "Un coche circula por la autopista", 500.0))
        self.assertEqual(confirmar(bueno, golpe=None)[2], [])   # sin choque en el repaso, ni se pregunta

    def test_8_el_choque_llega_al_juez(self):
        from shorts import juez, vision
        juzgados, preguntas = [], []

        def mirar(fotos, *a, pregunta="", **k):
            preguntas.append(pregunta)
            if "parece haber un golpe" in pregunta:
                return {"descripcion": "x", "accion": 9, "modelo": "m", "bruto": {
                    "hay": True, "clave": 7, "nota": 7, "que_pasa": "Choca de frente contra una furgoneta", "como_acaba": "queda cruzado"}}
            return {"descripcion": "Un coche circula", "accion": 2, "modelo": "m", "bruto": {"empieza": 1, "acaba": 0, "como_acaba": ""}}

        def juzgar(conf, canal, cs, ctx, registro=print, **k):
            juzgados.extend(c["vista"] for c in cs)
            return False
        a = dict(analisis_falso(2000), linea_hud="1" * 2000)
        cs = [dict(momento(400.0, 440.0, "Choca"), puntos=50, barrido=True, golpe=420.0),
              dict(momento(900.0, 940.0, "Pasea"), puntos=50, barrido=True)]
        with mock.patch.object(juez, "juzgar", juzgar), mock.patch.object(vision, "mirar", mirar), \
                mock.patch.object(seleccion, "poner_titulo", lambda *a, **k: None):
            seleccion.revisar_y_elegir(cs, a, dict(CONF, vision={}, shorts_por_directo=2), {}, lambda t: "f", lambda *_: None)
        self.assertEqual(juzgados[:1], ["Choca de frente contra una furgoneta"])
        self.assertNotIn("Un coche circula", juzgados[:1])
        self.assertEqual(sum("parece haber un golpe" in p for p in preguntas), 1)


class TestJuezConImagenes(unittest.TestCase):
    """2-ene: el juez comparaba descripciones; Juan elegía ideas con menos nota (6,2) que las que dejaba sin contestar (6,6)."""

    CONF_G = {"ia": {"proveedores": [{"nombre": "ve", "url": "https://x/v1", "key_env": "K1", "modelo": "m1", "imagenes": True},
                                     {"nombre": "lee", "url": "https://y/v1", "key_env": "K2", "modelo": "m2"}]},
              "juez": {"proveedores": ["ve", "lee"]}}

    def foto(self, v=0):
        import numpy as np
        return np.full((90, 160, 3), v, dtype=np.uint8)

    def candidatos(self):
        from shorts import vision
        cs = [{"inicio": 100.0 * k, "fin": 100.0 * k + 40, "titulo": f"Candidato {k}", "vista": "se ve algo", "final_visto": True}
              for k in (1, 2)]
        vision.guardar_fotos(cs[0], [(100.0 + 4 * k, self.foto(k)) for k in range(11)] + [(300.0, self.foto())])
        return cs

    def juzgar(self, responde, cs=None, **veredicto):
        """`responde(url, contenido)`: el estado HTTP. Devuelve (candidatos, peticiones, registro)."""
        from shorts import juez
        cs, peticiones, registro = cs or self.candidatos(), [], []
        fila = dict({"que_pasa": "choca con un camión", "se_entiende_solo": True, "tiene_final": True, "gancho_inicio": True,
                     "relleno": False, "repetido_de": None, "decision": "subir", "nota": 9, "motivo": "se ve", "se_ve": True,
                     "clase": "choque", "especial": True, "prueba": 3}, **veredicto)

        def pedir(url, datos=None, **k):
            c = datos["messages"][1]["content"]
            peticiones.append((url, c))
            st = responde(url, c)
            out = json.dumps({"candidatos": [dict(fila, id=1), dict(fila, id=2)]})
            return resp(st, {"model": "m", "choices": [{"message": {"content": out}}]})
        with mock.patch.object(ia.red, "pedir", pedir), mock.patch.dict(os.environ, {"K1": "a", "K2": "b"}), \
                contextlib.redirect_stdout(io.StringIO()):
            self.assertTrue(juez.juzgar(self.CONF_G, "directo", cs, {}, registro.append))
        return cs, peticiones, "\n".join(registro)

    def test_1_todas_en_la_misma_pregunta(self):
        cs, peticiones, registro = self.juzgar(lambda u, c: 200)
        self.assertEqual(len(peticiones), 1)
        partes = peticiones[0][1]
        self.assertEqual([p["type"] for p in partes], ["text", "text", "image_url", "text", "text"])   # (el 2 no trae fotos)
        self.assertIn("[1] 40 s", partes[1]["text"])
        self.assertTrue(partes[2]["image_url"]["url"].startswith("data:image/jpeg;base64,"))
        self.assertIn("viendo los fotogramas de 1", registro)
        self.assertEqual((cs[0]["juez"]["prueba"], cs[1]["juez"]["prueba"], cs[0]["juez_nota"]), (3, None, 9))

    def test_2_lo_que_no_esta_en_los_fotogramas(self):
        cs, _, registro = self.juzgar(lambda u, c: 200, prueba=0)
        self.assertEqual((cs[0]["juez_nota"], cs[1]["juez_nota"]), (5, 9))     # (el 2 iba sin imagen: no cuenta)
        self.assertIn("no está en los fotogramas", registro)

    def test_3_si_no_acepta_imagenes_solo_texto(self):
        cs, peticiones, registro = self.juzgar(lambda u, c: 400 if isinstance(c, list) else 200, prueba=0)
        self.assertEqual([isinstance(c, str) for _, c in peticiones], [False, True])
        self.assertEqual(cs[0]["juez_nota"], 9)
        self.assertIn("sin ver las imágenes", registro)
        # Y el siguiente de la lista, que no ve, recibe solo texto
        _, peticiones, _ = self.juzgar(lambda u, c: 500 if "//x/" in u else 200)
        self.assertIsInstance(peticiones[-1][1], str)
        self.assertIn("//y/", peticiones[-1][0])

    def test_3b_al_que_no_contesta_no_se_le_espera_dos_veces(self):
        from shorts import ia
        pedidos, ctx = [], {}

        def llamar(p, sistema, contenido):
            pedidos.append(p["nombre"])
            if p["nombre"] == "ve":
                raise ia.FalloIA("tiempo agotado (180 s)")
            return {"ok": 1}
        with mock.patch.dict(os.environ, {"K1": "a", "K2": "b"}), mock.patch.object(ia, "_llamar", llamar):
            for _ in range(2):
                ia.pedir(self.CONF_G, "s", "texto", ctx, orden=["ve", "lee"], imagenes=[{"type": "text", "text": "x"}])
        self.assertEqual(pedidos, ["ve", "lee", "lee"])

    def test_4_solo_lo_que_sale_en_el_short(self):
        from shorts import vision
        vistas = []
        with mock.patch.object(vision, "mosaico", lambda fs, ancho=None: vistas.append([int(f[0, 0, 0]) for f in fs]) or self.foto()):
            c = self.candidatos()[0]
            self.assertTrue(vision.imagen_juez(c))
            self.assertEqual(vistas[-1], [0, 2, 4, 6, 8, 10])                   # (6 repartidos; el de 300 s, fuera)
            vision.imagen_juez(dict(c, golpe=112.0))
            self.assertIn(3, vistas[-1])                                        # (el del golpe, siempre)
            self.assertEqual(len(vistas[-1]), 6)
        self.assertIsNone(vision.imagen_juez({"inicio": 1, "fin": 2}))

    def test_5_las_fotos_no_se_guardan(self):
        """Son imágenes en memoria: ni en el estado (es público, y no cabrían en el JSON) ni en el informe."""
        from shorts import juez, vision

        def juzgar(conf, canal, cs, ctx, registro=print, **k):
            self.assertTrue(all(c.get("_fotos") for c in cs))
            for c in cs:
                c["juez"] = {"que_pasa": "x", "tiene_final": True, "clase": "otro"}
                c["juez_nota"] = 8
            return True

        def mirar(fotos, *a, **k):
            return {"descripcion": "choca", "accion": 9, "modelo": "m", "bruto": {"empieza": 1, "acaba": 5, "como_acaba": "queda en el suelo"}}
        cs = [dict(momento(400.0 * k, 400.0 * k + 40, f"Momento número {k}"), puntos=50) for k in (1, 2, 3)]
        a = dict(analisis_falso(2000), linea_hud="1" * 2000)
        with mock.patch.object(juez, "juzgar", juzgar), mock.patch.object(vision, "mirar", mirar), \
                mock.patch.object(seleccion, "sigue_a_medias", lambda *a, **k: False), \
                mock.patch.object(seleccion, "poner_titulo", lambda *a, **k: None):
            elegidos, resto = seleccion.revisar_y_elegir(cs, a, dict(CONF, vision={}, shorts_por_directo=2), {},
                                                         lambda t: self.foto(5), lambda *_: None)
        self.assertTrue(elegidos)
        json.dumps([elegidos, resto])
        self.assertFalse(any("_fotos" in c for c in elegidos + resto))


if __name__ == "__main__":
    unittest.main()
