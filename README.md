# directo-a-shorts

Ideas de Shorts de **Directo con Juan** (directos de GTA 6) y de **Cacharrear con Juan** (vídeos largos).
Cuando acaba un directo o sale un vídeo, GitHub Actions lo analiza, la IA propone los mejores momentos y
llegan como ideas, con un vídeo de muestra, al grupo de Telegram «Shorts con Juan». **Nada se sube a
YouTube sin un `/subir` de Juan.** Si super-ia no responde, usa Groq u OpenRouter.

## Qué hace

1. **Mira** cada 10 minutos (cron-job.org) si en Twitch hay un directo terminado sin procesar
   (que acabó hace al menos 15 minutos, por si era un corte, y de los últimos 5 días).
   Los directos se bajan de Twitch, que guarda el mismo multidirecto 7 días y no bloquea a los
   servidores de GitHub como hace YouTube.
2. **Analiza** el directo sin descargarlo entero, en unos 5 minutos por cada 2 horas. Los
   fotogramas clave (uno por segundo en Twitch) y el audio segundo a segundo. Si Twitch ya lo
   borró, se baja de YouTube en 720p y se coge un fotograma por segundo (sus fotogramas clave van
   cada 6 s). Si no sale ninguna idea, se avisa por Telegram:
   - volumen y movimiento;
   - si se ve el minimapa (partida) o no (cinemática);
   - el menú de pausa, para saber capítulo y misión;
   - los subtítulos del juego, leídos de la pantalla (OCR).
3. **Elige** con super-ia (o Groq u OpenRouter si no responde) los momentos de partida con más
   gancho, guiándose por la historia, y les pone título en castellano. La IA lee el directo en
   tramos de 15 minutos; si responde menos del 80 % de los tramos, se reintenta más tarde.
   - Si el repaso ve un **choque** y la segunda mirada no, ese momento se mira de cerca (12 fotogramas de 14
     segundos): así se perdían algunos. Buscarlos por el sonido está hecho pero apagado (`golpes.activo`): en
     la prueba del 2-1-2027 acertó 2 de 40.
   - El **juez** compara todos los candidatos en una sola pregunta y, con Gemini, viendo los fotogramas de
     cada uno. Se le recuerda lo que Juan ha votado y las veces que su nota no coincidió con él.
4. **Monta** cada Short en vertical 1080×1920:
   - el juego entero en el centro, con fondo difuminado;
   - el título arriba y los subtítulos del juego en grande debajo;
   - de 30 a 59 s; hasta 120 s solo si hace falta para que se vea cómo acaba.
5. **Filtra** desnudos con NudeNet, dos veces por segundo, sobre la imagen del juego entera y en
   tres cuadrados para ver a las personas con más detalle. Descarta el Short con una detección
   clara o repetida en dos fotogramas; un aviso flojo y suelto se apunta en el registro y se
   ignora (con los gráficos de un juego suelen ser falsos positivos). Si no puede comprobarlo,
   no publica.
6. **Propone** las ideas por Telegram, cada una con su vídeo de muestra, y **sube** solo las que Juan
   pide con `/subir`, a la hora que diga. En la descripción va el enlace al directo completo. Antes de
   subir mira las subidas de los últimos 3 días, para no repetir un Short si una ejecución se cortó
   después de subirlo. (Hasta el 20-dic había un modo que subía solo, con la variable `PUBLICAR`: se
   quitó.)

### Reglas que cumple

- **Solo partida, nada de cinemáticas sueltas ni spoilers.** Rockstar retira los vídeos sueltos de
  cinemáticas y los que destripan la historia, y Capcom pide no trocear sus juegos ni hacer
  spoilers. En GTA 6 se mira segundo a segundo: el Short se ajusta a la partida seguida (se ve el
  minimapa; se toleran cortes de 5 s) y, si no quedan 25 s seguidos, se descarta. Un segundo sin
  datos cuenta como cinemática. El perfil del juego sale de la categoría de Twitch o, si no casa,
  del título del directo.
- **Más de 1 minuto, solo con cuidado**: YouTube bloquea los Shorts de más de 1 minuto con cualquier reclamación
  de Content ID (la radio del GTA, por ejemplo). El contexto y las rachas nunca pasan de 59 s; si un clip los pasa
  para que se vea el final, el mensaje lo avisa y `/subir` exige 2 horas de margen, para que la revisión de cada
  hora lo vea bloqueado antes de que salga.
- **Nada de desnudos ni contenido sexual**, por el filtro y por lo que se le pide a la IA.
- **Antes de subir, comprueba que el token es del canal Directo con Juan.** Si no lo es, no sube.

## Puesta en marcha

### 1. Secretos del repo

GitHub → este repo → **Settings → Secrets and variables → Actions → New repository secret**:

| Secreto | Qué es | ¿Hace falta? |
|---|---|---|
| `SUPER_IA_URL` | La URL del Funnel de super-ia (la misma que usa el radar) | Sí |
| `SUPER_IA_KEY` | La clave de super-ia para los bots | Sí |
| `GROQ_API_KEY` | Clave gratis de console.groq.com (respaldo si la LXC está apagada) | Muy recomendable |
| `OPENROUTER_API_KEY` | Clave gratis de openrouter.ai (otro respaldo; usa modelos gratis que no sean de Google) | Opcional |
| `GEMINI_API_KEY` | Clave gratis de aistudio.google.com/apikey (de una cuenta aparte). Flash para el juez; Flash-Lite para el barrido, los títulos y la visión. Funciona aunque la LXC esté apagada | Opcional |
| `ZAI_API_KEY` | Clave gratis de z.ai (la misma que tiene FreeLLMAPI): GLM-4.6V Flash mira los clips cuando la LXC de super-ia está apagada | Recomendada |
| `YT_CLIENT_ID`, `YT_CLIENT_SECRET` | Del cliente OAuth de Google Cloud (paso 2) | Sí |
| `YT_REFRESH_TOKEN` | Lo da «Autorizar YouTube.bat» (paso 3) | Sí |
| `YT_REFRESH_TOKEN_PRINCIPAL` | Lo da «Autorizar YouTube canal principal.bat» (Cacharrear con Juan) | Para el canal principal |
| `TELEGRAM_ORDENES_TOKEN`, `TELEGRAM_CHAT_ID` | El bot de las órdenes (@ShortsConJuanBot) y el grupo «Shorts con Juan» | Sí |

Las claves de YouTube solo pueden subir y leer: el bot nunca edita vídeos ya subidos.

En `config.json`, `youtube_canal_principal` es el id (`UC…`) de Cacharrear con Juan: el diagnóstico lo enseña
(«YouTube (canal principal)»). Si está vacío, se saca de su clave, comprobando que no sea Directo con Juan; con él,
un vídeo de otro canal lanzado a mano (`largo` o `lote ids:`) no se toca nunca.

### 2. Google Cloud (una vez, con la cuenta del canal Directo con Juan)

1. En **console.cloud.google.com**, crea un proyecto nuevo (por ejemplo, `directo-a-shorts`).
2. En **APIs y servicios → Biblioteca**, busca **YouTube Data API v3** y pulsa **Habilitar**.
3. En **Google Auth Platform** (la antigua «Pantalla de consentimiento»):
   - **Marca**: nombre de la app y tu correo.
   - **Público**: Externo y luego **Publicar app**, para que quede «En producción». En modo
     «Prueba», Google corta el permiso a los 7 días. Si «Publicar app» sale gris y pide completar
     «Marca», añade la página principal y la política de privacidad (pueden estar en tu web de
     GitHub Pages).
   - **Acceso a datos** (opcional): añade los permisos `youtube.upload` y `youtube.readonly`.
4. En **Clientes → Crear cliente**, elige **App de escritorio** y luego **Crear**. Copia el
   **ID de cliente** y el **Secreto del cliente** a los secretos `YT_CLIENT_ID` y `YT_CLIENT_SECRET`.

### 3. Autorizar (una vez, en tu PC con Windows)

1. Descarga el repo: **Code → Download ZIP**, y descomprímelo.
2. Doble clic en **`Autorizar YouTube.bat`**.
3. Pega el ID y el secreto del cliente.
4. Entra con la cuenta de Directo con Juan y acepta. Si sale «Google no ha verificado esta app»,
   es lo normal: pulsa **Configuración avanzada → Ir a…**, porque la app es solo para ti.
5. El token queda en el portapapeles: pégalo como secreto `YT_REFRESH_TOKEN`. No lo pegues en
   ningún chat.

En Linux o Mac: `python3 herramientas/autorizar_youtube.py`.

### 4. Probar

En **Actions → shorts → Run workflow**:

- **diagnostico** comprueba Twitch, ffmpeg, tesseract, NudeNet, cada IA y el token de YouTube
  (que sea del canal correcto). También monta un vídeo de prueba para comprobar que el análisis
  y el montaje cuadran al segundo con el ffmpeg de GitHub.
- **prueba** procesa el último directo (o el VOD que pongas) sin tocar el estado. Los Shorts
  quedan en la ejecución como artefacto, para descargarlos y verlos. Con «privado» marcado,
  también se suben a YouTube en privado. En el registro salen las cifras del análisis y unas
  líneas de muestra de lo que lee la IA. Con **momento** (p. ej. `0:51:20`) no se usa la IA: se
  monta un Short de 40 s desde ahí, para probar el montaje y el filtro.

### 5. Arranque automático (cron-job.org, como los radares)

1. Crea un token *fine-grained* en GitHub:
   - **Settings → Developer settings → Fine-grained tokens → Generate new token**;
   - solo para este repo;
   - permiso **Actions: Read and write**.
2. Crea un trabajo en cron-job.org que se ejecute **cada 10 minutos**:
   - **URL**: `https://api.github.com/repos/cacharrearconjuan/directo-a-shorts/actions/workflows/shorts.yml/dispatches`
   - **Método**: POST
   - **Cabeceras**: `Authorization: Bearer <token>`, `Accept: application/vnd.github+json` y
     `Content-Type: application/json`
   - **Cuerpo**: `{"ref":"main","inputs":{"modo":"ronda"}}`
   - Si va bien, GitHub responde **204**.

El flujo lleva además un `schedule` cada 30 min de respaldo.

## Ajustes (`config.json`)

- `ideas_por_directo` (5): cuántas ideas se proponen de cada directo como mucho.
- `ideas_minimas` (5): a cuántas ideas se intenta llegar, de un directo o de un vídeo del canal principal. Si
  no llegan tantas al listón del juez, se completa con las mejores de las que no llegan (nunca las que el
  juez descarta), marcadas como flojas. En los directos, solo con las que acaban; si faltan,
  se completa con lo mejor de lo que tiró el juez, marcado «(relleno)», y como mucho dos ideas son de choques.
- `duracion` (en los directos: `min` 30, `preferida` 59 y `max` 120 s, que solo se usa para llegar al desenlace;
  `mirar_max` 180: hasta dónde se mira para elegir el trozo con la acción), `racha.min_s` (35: una racha más corta no
  se propone), `separacion` (150 s entre ideas) y `hueco_partida` (5 s de corte tolerado en la partida).
- `vision.max_revisiones` (20): cuántos momentos de un directo se miran en la primera ronda, con al menos 2 por cada
  media hora; `segundas_rondas` y `por_ronda`: cuántos más si no salen 5.
- `desenlace`: cada cuántos segundos y hasta dónde se busca cómo acaba la acción. Un final no vale si el barrido vio que la
  escena seguía (`sigue_margen_s`, 8) o que la misma acción continúa en los 2 minutos siguientes (`sigue_s`, 120). `tramos_vacios`: a partir de cuántos
  minutos de partida se vuelve a preguntar por un tramo sin propuestas, y a qué modelos. `voz`: el ritmo y los topes de
  audio de Whisper (plan gratis de Groq).
- `juez`: el listón y cuántos candidatos se miran (ver «El juez»).
- `principal.titulo_s` (5): en los Shorts del canal principal, el título se ve solo los primeros segundos (0 =
  todo el clip). `principal.recorte_lateral` (0,08): se quita un 8 % de cada lado de la pantalla en los
  tutoriales para que los menús se lean mejor en el móvil (0 = sin recorte; como mucho 0,15).
- Subtítulos palabra a palabra: al montar un Short del canal principal, Whisper (Groq, gratis) escucha el tramo
  ya bajado aunque YouTube diera sus subtítulos, y salen golpes de 2 a 4 palabras con la que se dice en amarillo.
  Si Whisper no responde (o en los directos, por OCR), como siempre. Whisper lleva una pista con el vocabulario
  del canal (PS5, PKG, DNS…) para escribirlo bien.
- Cupos de Gemini: los modelos que se quedan sin cupo del día se apuntan en `estado.json` (`cuota_gemini`, día
  de California: se reinicia a las 9:00 en España) y ningún trabajo los vuelve a pedir ese día.
- Visitas reales: una vez por semana se miran (solo lectura) las visitas de los Shorts que ha subido el bot de
  hace 1 semana a mes y medio, y el juez ve los 5 que mejor y peor han funcionado de cada canal (`rendimiento`).
- TikTok: el juez del canal principal escribe también un gancho para TikTok (sin las palabras que TikTok
  castiga) y una pregunta para fijar como primer comentario; el título de YouTube no cambia.
- `tramo_minutos` (15), `max_caracteres_tramo` (12 000) y `cobertura_ia_minima` (0,8): cómo se
  le pasa el directo a la IA. Los tramos caben en el límite gratis de Groq (unos 8000 tokens por
  minuto contando la respuesta).
- `desde_horas_primera_vez` (30), `max_dias_vod` (5) y `espera_tras_directo_min` (15): qué
  directos se miran y cuánto se espera al acabar.
- `ia.proveedores`: el orden de las IA. Es el mismo esquema que el radar de la scene. OpenRouter
  va con `modelo` = `auto`: elige hasta 3 modelos gratis, sin los autores de `excluir_autores`
  (Google), y descarta la respuesta si contesta uno de ellos.
- Google solo entra con la clave propia de AI Studio (`permitir_google`); cualquier otro proveedor que
  responda con Gemini se descarta. Cada modelo tiene su propio cupo (proyecto gratis, diciembre de 2026):
  - Juez (`juez.proveedores`): 4 Hydrogen → 3.8 Flash → Helium → 3 Flash → 3.6 Flash (5 por minuto y 20 al
    día cada uno, 13 s entre llamadas, `solo_si_se_pide`: nunca en el barrido ni en los títulos), luego Groq y
    freellm. Con un Gemini primero, todos los candidatos van en una sola llamada.
  - Barrido de los directos, propuestas del canal principal y títulos: 3.5 Flash-Lite → 3.1 Flash-Lite (15 por
    minuto y 500 al día cada uno, 5 s entre llamadas), luego freellm, Groq y OpenRouter.
  - Visión: los dos Flash-Lite, 3.6 Flash y 3 Flash; detrás, la LXC, Z.ai, Groq y OpenRouter.
  - Con un 429, un reintento tras su pausa; si vuelve (o Google dice que se acabó el del día), ese modelo
    no se vuelve a pedir en el resto del trabajo y se pasa al siguiente. Un 503 (saturado) solo salta al
    siguiente.

Para otro juego con HUD propio, añade su perfil en `shorts/perfiles.py`. Sin perfil también
funciona: la IA decide solo con los subtítulos, el volumen y el movimiento.

## Estado y registros

- El estado va en la rama huérfana **`estado`**, como en los radares: qué directos se han procesado
  y qué Shorts salieron.
- El análisis de cada directo (con los subtítulos del juego) no va a esa rama, que es pública: se
  guarda en la caché de Actions, para no repetirlo si falla la IA o la subida.
- Si un paso falla (IA caída, subida), se reintenta en las rondas siguientes, hasta 8 veces. Si
  YouTube rechaza el token o el canal, avisa por Telegram; y al rendirse, también.
- Todo es público (repo público, Actions gratis): ni el estado ni los registros llevan claves. Las horas de los vídeos
  largos programados solo van a Telegram.
- `ffmpeg`, `yt-dlp` y los demás programas arrancan con un entorno mínimo, sin los secretos. Las librerías de Python van
  con versión y hash (`requirements.txt`, que sale de `requirements.in`), salvo `yt-dlp` y lo suyo, siempre lo último.
- Whisper gratis da 30 min de audio por hora y 2 h al día. En un vídeo largo sin subtítulos de YouTube, si hay que esperar
  poco (hasta 15 min), espera; si no, guarda lo transcrito (cifrado, en la entrada del vídeo) y la ronda sigue sola en
  otro trabajo, hasta 6 veces.
- El vídeo que se pide al lanzar el workflow (`vod`) se lee del evento, nunca de `env:` ni del nombre de la cola.
- Con la cuota diaria de YouTube agotada, lo pendiente se reintenta a las 9:05 (hora de España) sin contar como fallo.
- Si YouTube limita la conexión de casa, no cuenta como fallo: toda la cola que necesita YouTube espera (`shorts/pausa.py`),
  se avisa una vez y se prueba otra vez a la hora y luego cada 3 h. Cada idea espera como mucho hasta media hora antes de
  su hora (las de «ya», un día); si no le da tiempo, vuelve a la lista y se pide otra hora.

## Cómo se corta sin descuadrar

Para leer un trozo de la emisión no se salta con «-ss» sobre la lista de Twitch: según la versión
de ffmpeg y las pistas que se lean, el salto cae unos segundos antes o después cuando la emisión
no empieza en 0, y el análisis no cuadraría con el Short. En su lugar se escribe una lista con solo
los segmentos de ese trozo (`shorts/hls.py`), se lee desde su principio y se suma el segundo en que
empieza. El montaje corta después de abrirla, que es exacto. El diagnóstico lo comprueba.

## Pruebas

```
python3 -m unittest discover -s tests -t .
```

## Ideas por Telegram

Al acabar cada directo no se sube nada solo: la IA elige hasta 5 momentos (de 30 a 90 s, que se entiendan de principio a fin), los mira con
visión y manda las ideas numeradas, con un vídeo de cada una, al canal de avisos, con el minuto, lo que se ve y el enlace a Twitch.
Se contesta en el mismo canal:

| Orden | Qué hace |
|---|---|
| `/subir 1 hoy 19:00, 3 sábado 19:00, 5 ya` | monta, revisa y sube o programa (hora de España; sin hora, a las 19:00). Si a esa hora ya sale otro Short, avisa y no lo sube; con `igual` al final, sí |
| `/subir 12 hoy 23:40 forzar` | sin las 2 horas de margen que se piden a los Shorts de más de 1 minuto. Sirven para ver si YouTube los bloquea por la música antes de que salgan; con `forzar`, el riesgo es de quien lo pide. No salta el filtro de desnudos ni las 2 horas con un vídeo |
| `/subir 4 sábado 19:00 título: Persigo a Halifax` | lo mismo, con el título corregido (también en el texto del vídeo) |
| `/cola` | qué está programado en YouTube y cuándo sale |
| `/cancelar 3` | quita de la cola una idea que aún no se ha subido |
| `/personaje Halifax: jefe del muelle` · `/personajes` | enseña un nombre para los títulos (solo se usa si se le nombra en el tramo y cuadra con la imagen) · lista |
| 👍 · 👎 debajo de cada vídeo | 👎 (con o sin motivo) la descarta, como `/no`; 👍 solo apunta que gusta, no la sube. Se puede cambiar pulsando otro. Solo cuentan los de los administradores. El ✅ tarda hasta 10 minutos en salir, porque el bot lee Telegram cada 10 |
| `/no 2 4 motivo` | descarta; el motivo se le pasa a la IA (y al juez) en los vídeos siguientes. Motivos cortos: `r` relleno, `c` se corta antes de acabar, `n` no se entiende sin el vídeo, `co` solo conducción, `rep` repetida, `p` no pasa nada (p. ej. `/no 3 co`) |
| `/titulo 3 Nuevo título` | cambia el título antes de subir |
| `/forzar 3` | sube una idea que frenó el filtro de desnudos (después de verla) |
| `/directo 20` | saca ideas del directo #20 (si Twitch aún lo guarda) y las manda con sus vídeos. Va en un trabajo aparte: mientras, las demás órdenes se siguen atendiendo. Si ya tenía ideas, se quedan con su número y las nuevas siguen la cuenta |
| `/clip 24 2:11:30 2:14:10` | monta justo ese trozo del directo #24, le pone título y te manda el vídeo antes de subirlo; luego va con `/subir`, como las demás ideas. Los minutos son los que se ven en YouTube. Varios trozos en un Short: `/clip 24 2:11:30 2:12:15 2:16:20 2:17:15`. Con tu título: `… título: Rescato a Rafa`. Sin número, el último directo. Máximo, 3 minutos en total |
| `/clip <enlace> 16:35 17:15 título: Activa tu usuario` | lo mismo de un vídeo **público** de Cacharrear con Juan 🔧: el título (obligatorio) se queda puesto todo el Short, la imagen va entera (sin el recorte de los lados) y los cortes se ajustan a la pausa de voz más cercana (1 s como mucho). También admite varios trozos y, al final, `descripción: …` (varias líneas) para el texto del Short en YouTube |
| `/video <enlace>` | saca ideas de un vídeo largo de Cacharrear con Juan 🔧 (público u **Oculto** en modo discreto). Privado o programado no se puede bajar (sin cookies): ponlo en Oculto, pide `/video` y `/subir`, y prográmalo al final |
| `/tiktok 171` · `/tiktok todos` | vuelve a montar un Short de Cacharrear con Juan ya programado (o todos los que faltan) y manda el vídeo y el texto para TikTok. Los nuevos llegan solos al programarlos |
| `/ideas` · `/ayuda` | vuelve a mandar la lista · ayuda |

### Sacar Shorts de un vídeo antes de publicarlo (Oculto, modo discreto)

Orden que funciona (cada paso necesita el vídeo todavía en Oculto):

1. Sube el vídeo en **Oculto (`unlisted`)**, no en Privado ni Programado: sin cookies, `yt-dlp` no puede bajarlo.
2. `/idiomas <enlace>`: el paquete de idiomas entero. (En `cacharrear-idiomas`, un vídeo **ya programado** o privado
   solo admite `titulos` —`solo_titulos: true`—: títulos y descripciones, sin audio ni subtítulos.)
3. `/video <enlace>` (o `modo=largo` en Actions): ideas de Shorts.
4. `/subir N <fecha>`, con fecha para **después** de que salga el vídeo, y espera a que lleguen los enlaces.
5. Al final, programa el vídeo en YouTube Studio.

Antes de montar y antes de subir se mira cómo está el vídeo largo:

- **En Oculto:** no se publica nada con «ya». Con fecha sí, pero la descripción del Short no enlaza el vídeo.
- **Privado o programado:** las ideas pedidas esperan a que salga, sin contar como fallo, y se montan solas. Si mientras
  tanto se les pasa la hora, el bot pide otra.
- **Público:** como cualquier otro. La ronda lo reconoce y sigue con sus ideas y sus números, sin volver a procesarlo.

En el modo discreto, lo que se guarda de un vídeo en Oculto va cifrado con una clave derivada de `YT_CLIENT_SECRET`
(`shorts/discreto.py`) y el registro solo enseña estados y cifras. Si se cambia ese secreto, hay que volver a pedir los
vídeos que siguieran en Oculto (el bot avisa). La detección automática, `/video ultimo` y los lotes son solo para vídeos públicos.

Las claves de YouTube solo tienen permiso para subir y para leer: el bot nunca edita vídeos ya subidos.
Si un vídeo o un estreno cae a menos de 2 horas de un Short ya programado, avisa con el enlace de Studio
y la hora buena, y Juan lo cambia allí; el bot lee esos cambios y los apunta.

Las órdenes se leen al final de cada ronda (y con «Run workflow › ordenes»); lo pedido con `/subir` se monta en un
trabajo aparte (`montar`), que es el que instala librerías: el que lee las órdenes, con más permisos, no instala nada. En un grupo solo se atienden
las de sus administradores (el bot se lo pregunta a Telegram; no hace falta ningún secreto más). Avisos automáticos al
canal: si cron-job.org lleva más de 90 min sin lanzar rondas, si YouTube rechaza o restringe un Short
(p. ej. por Content ID) y si el permiso de YouTube está a punto de caducar. El estado guarda historial
en la rama `estado`, y si dos trabajos lo guardan a la vez se mezcla (`herramientas/mezclar.py`). Hace falta un bot
**propio** para leerlas (`TELEGRAM_ORDENES_TOKEN`), administrador del canal: el de
`TELEGRAM_TOKEN` es el bot de moderación de la comunidad, que ya lee sus mensajes desde Render, y
dos programas leyendo con el mismo token se quitan los mensajes: este repo ya no lo usa para nada (ni para mandar).
`/vincular` en un grupo nuevo solo contesta con su id si el trabajo lleva `HABILITAR_VINCULAR=1`. Twitch guarda los directos 7 días;
después se sacan de su copia en YouTube.

## El juez (desde el 19-dic)

Antes, la IA elegía casi a ciegas (leía números y subtítulos y se ponía un 8 a sí misma) y Juan descartaba
casi todo: 4 de 25 ideas en los directos y 13 de 47 en el canal principal. Ahora hay dos pasos:

1. **Proponer** (como antes, pero con nota sincera): la IA de texto propone de más (hasta 3 por tramo de 15 min
   en los directos; en el canal principal, hasta 4 por trozo de 8 min o n+2 si el vídeo es corto). El volumen,
   el movimiento y las muertes ya casi no pesan. En los directos, además, se repasa la partida entera mirando la imagen
   (`barrido`: un fotograma cada 5 s) y lo que se ve va por delante de lo que propone el texto, que no ve nada.
2. **Mirar y juzgar**: hasta 20 de un directo (los 2 mejores de cada media hora y luego los de
   más puntos) y 10 de un vídeo largo se miran con visión (de 9 a 12 fotogramas: el
   principio, el medio y tres en los últimos 12 s; en los vídeos largos, sin repetir la misma pantalla quieta) y
   con lo que se dice. En los directos, la visión dice también en qué momento arranca la historia y en cuál se ve
   resuelta; el clip se queda con ese trozo. Si se corta a medias, se miran los 60 s siguientes y se alarga hasta
   donde se resuelve (sin entrar en una cinemática). Después, el juez (`shorts/juez.py`) los compara todos en una sola llamada, con los modelos
   de su lista en `config.json` y en ese orden (Gemini Flash con la clave propia; luego Groq, freellm y, como
   último recurso, Flash-Lite; nunca otro), con los criterios de cada canal, ejemplos reales de
   lo que Juan sube y descarta, y sus `/no`. Los topes los pone el código: si no se entiende solo, es relleno o
   está repetido, fuera; «flojo», como mucho un 6; sin final, un 5; en los directos, si solo se oye y no se ve, un 4,
   y si hay final lo dice la imagen y no el juez, que solo lee una frase de lo que se ve; en el canal principal, sin gancho en los
   primeros segundos, 2 puntos menos; sin imagen, como mucho un 6 en los directos y un 7 en el canal principal.
   Si el clip arranca con muletillas, se recorta hasta la frase buena.

Solo llegan las que pasan el listón (7), hasta 5, con su nota y lo que pasa (⭐); en los directos, como mucho 2
que acaben en muerte o fallo. **Nunca llega un clip que se corta antes del final** (desde el 26-dic): mejor 2 que acaben
que 5 cortados. Si en un directo no salen 5: se miran los que faltaban, se vuelve a preguntar una vez por los tramos con
partida y sin propuestas y entran las flojas (5 y 6), marcadas. Una racha solo cuenta los intentos en los que se lee el
cartel (ELIMINADO o HAS FALLADO). Nunca se rellena con spoilers, cinemáticas, repetidos o lo que no se entiende solo: si no
llegan a 5, el mensaje dice por qué. Al volver a pedir un directo, la misma escena ya con su final cambia a la propuesta
que se cortaba. Se ajusta en
`config.json` › `juez`. Para probarlo con vídeos concretos del canal principal: «Run workflow › lote» con
`vod=ids:VeoHzFHckiA,mIJNxNlFCCU` (solo vídeos públicos).

## TikTok (sin API, 0 €)

Cada vez que se programa un Short de Cacharrear con Juan, el bot manda al grupo el vídeo (como mucho 48 MB, el
tope de los bots de Telegram es 50) y el texto para TikTok en un bloque que se copia de un toque: título, gancho,
«Vídeo completo paso a paso en YouTube (Cacharrear con Juan) — enlace en mi perfil» y 5 hashtags. Sin enlace en
el texto: en TikTok no se puede pulsar. Si el Short habla de PKG, piratería, IPTV y similares, avisa (⛔); si habla
de exploits o jailbreak, pide cuidado (⚠️). Juan lo programa en TikTok Studio a la misma hora (hasta 10 días antes)
o lo sube a esa hora desde el móvil. Se apaga con `"tiktok": {"activo": false}` en `config.json`.

No se usa la API de TikTok: no aprueba apps de uso personal ni para copiar contenido de otras plataformas, y
sin su auditoría solo publica en privado.

