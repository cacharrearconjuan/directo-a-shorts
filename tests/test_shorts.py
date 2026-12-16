"""Pruebas sin red: Twitch, YouTube, IA y estado con respuestas simuladas; detectores con
imágenes sintéticas; y el flujo completo de «procesar» con el análisis y el montaje simulados.

    python3 -m unittest discover -s tests -t .
"""
import copy
import json
import os
import shutil
import sys
import tempfile
import unittest
from datetime import timedelta
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from shorts import estado as est  # noqa: E402
from shorts import ia, montaje, perfiles, principal, red, seleccion, twitch, youtube  # noqa: E402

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
        self.sleep = mock.patch("time.sleep", lambda s: None)
        self.sleep.start()

    def tearDown(self):
        red.FALSO = None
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
        vod = {"creado": "2026-12-14T14:40:21Z"}
        self.assertTrue(twitch.terminado(vod, {"en_directo": False}))
        self.assertFalse(twitch.terminado(vod, {"en_directo": True, "directo_desde": "2026-12-14T14:40:00Z"}))
        self.assertTrue(twitch.terminado(vod, {"en_directo": True, "directo_desde": "2026-12-14T20:00:00Z"}))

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
        self.rutas["upload/youtube/v3/videos"] = resp(200, b"", {"Location": "https://upload.example/sesion"})
        self.rutas["upload.example/sesion"] = resp(200, {"id": "abcdefghijk"})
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


class TestFlujo(ConRed):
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

        def montar(entrada, inicio, duracion, titulo, subs, salida, registro=print):
            os.makedirs(os.path.dirname(salida), exist_ok=True)
            with open(salida, "wb") as f:
                f.write(b"mp4" * 100)
            return salida
        self.p_montar = mock.patch.object(montaje, "montar", montar)
        self.p_montar.start()
        self.desnudos = {"ok": True}
        self.p_desnudos = mock.patch.object(montaje, "revisar_desnudos",
                                            lambda ruta: (self.desnudos["ok"], "filtro simulado"))
        self.p_desnudos.start()
        self.rutas["super-ia.example"] = respuesta_ia([
            {"inicio": "01:30", "fin": "02:10", "titulo": "La huida por los tejados se complica", "nota": 8},
            {"inicio": "06:40", "fin": "07:20", "titulo": "Un golpe que sale regular", "nota": 7},
            {"inicio": "03:25", "fin": "04:00", "titulo": "Esto es una cinemática pura", "nota": 9}])
        self.rutas["oauth2.googleapis.com"] = resp(200, {"access_token": "tok"})
        self.rutas["youtube/v3/channels"] = resp(200, {"items": [{"id": CONF["youtube_canal"], "snippet": {"title": "Directo con Juan"}}]})
        self.subidas = []

        def inicio_subida(url, cab, datos, metodo):
            self.subidas.append(json.loads(datos))
            return resp(200, b"", {"Location": "https://upload.example/s"})
        self.rutas["upload/youtube/v3/videos"] = inicio_subida
        self.rutas["upload.example/s"] = lambda u, c, d, m: resp(200, {"id": f"vid{len(self.subidas):08d}"})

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

    def test_mirar(self):
        principal.mirar(CONF, self.ruta)
        self.assertIn(f"vod={VOD['id']}", self.salida_github())

    def test_revision_sin_publicar(self):
        v = self.ronda()
        self.assertEqual(v["estado"], "hecho")
        self.assertFalse(v["publicado"])
        self.assertEqual(len(v["momentos"]), 2)                       # la cinemática se descarta
        self.assertEqual(self.subidas, [])
        self.assertEqual(v["yt_directo"], "AXA3qZJ9saE")
        self.assertTrue(os.path.exists(os.path.join(self.trabajo, "salida", "linea_de_tiempo.txt")))
        # Ya hecho: mirar no lo vuelve a coger
        open(self.salida, "w").close()
        principal.mirar(CONF, self.ruta)
        self.assertIn("vod=\n", self.salida_github())

    def test_publicar_escalonado(self):
        with mock.patch.dict(os.environ, {"PUBLICAR": "si"}):
            v = self.ronda()
        self.assertEqual(v["estado"], "hecho")
        self.assertEqual(len(self.subidas), 2)
        self.assertEqual(self.subidas[0]["status"]["privacyStatus"], "public")
        self.assertEqual(self.subidas[1]["status"]["privacyStatus"], "private")
        self.assertIn("publishAt", self.subidas[1]["status"])
        self.assertIn("watch?v=AXA3qZJ9saE", self.subidas[0]["snippet"]["description"])
        self.assertTrue(self.subidas[0]["snippet"]["title"].endswith("| GTA 6"))

    def test_sin_filtro_no_publica(self):
        self.desnudos["ok"] = None
        with mock.patch.dict(os.environ, {"PUBLICAR": "si"}):
            v = self.ronda()
        self.assertEqual(self.subidas, [])
        self.assertEqual(v["estado"], "pendiente_subida")

    def test_desnudos_cambia_por_reserva(self):
        self.duracion["s"] = 1200
        self.rutas["super-ia.example"] = respuesta_ia([
            {"inicio": "01:30", "fin": "02:10", "titulo": "La huida por los tejados se complica", "nota": 8},
            {"inicio": "06:40", "fin": "07:20", "titulo": "Un golpe que sale regular", "nota": 7},
            {"inicio": "15:00", "fin": "15:40", "titulo": "Persecución por la playa a toda pastilla", "nota": 6}])
        llamadas = []

        def filtro(ruta):
            llamadas.append(ruta)
            return (False, "desnudo") if len(llamadas) == 1 else (True, "ok")
        with mock.patch.object(montaje, "revisar_desnudos", filtro), mock.patch.dict(os.environ, {"PUBLICAR": "si"}):
            v = self.ronda()
        descartados = [m for m in v["momentos"] if m.get("descartado")]
        self.assertEqual(len(descartados), 1)
        self.assertEqual(len(self.subidas), 2)

    def test_ia_caida_reintenta(self):
        self.rutas["super-ia.example"] = resp(0, error="URLError: ConnectionRefusedError")
        v = self.ronda()
        self.assertEqual(v["estado"], "pendiente_ia")
        self.assertIsNotNone(v.get("siguiente"))
        # el análisis queda guardado para no repetirlo
        self.assertIsNotNone(est.cargar_analisis(self.ruta, VOD["id"]))

    def test_canal_equivocado_no_sube(self):
        self.rutas["youtube/v3/channels"] = resp(200, {"items": [{"id": "UCotro", "snippet": {"title": "Otro"}}]})
        with mock.patch.dict(os.environ, {"PUBLICAR": "si"}):
            with self.assertRaises(youtube.FalloYouTube):
                self.ronda()
        self.assertEqual(self.subidas, [])


if __name__ == "__main__":
    unittest.main()
