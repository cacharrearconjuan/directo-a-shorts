# directo-a-shorts

Shorts automáticos de los directos de **Directo con Juan**. Cuando acaba un directo, GitHub
Actions lo analiza entero, la IA elige los mejores momentos y se suben solos a YouTube como
Shorts. No depende de ningún ordenador de casa: si la LXC de super-ia está apagada, usa Groq.

## Qué hace

1. **Mira** cada 15 minutos (cron-job.org) si en Twitch hay un directo terminado sin procesar.
   Los directos se bajan de Twitch, que guarda el mismo multidirecto 7 días y no bloquea a los
   servidores de GitHub como hace YouTube.
2. **Analiza** el directo sin descargarlo entero. Un fotograma cada 2 s y el audio segundo a segundo:
   - volumen y movimiento;
   - si se ve el minimapa (partida) o no (cinemática);
   - el menú de pausa, para saber capítulo y misión;
   - los subtítulos del juego, leídos de la pantalla (OCR).
3. **Elige** con super-ia (o Groq u OpenRouter si no responde) los momentos de partida con más
   gancho, guiándose por la historia, y les pone título en castellano.
4. **Monta** cada Short en vertical 1080×1920:
   - el juego entero en el centro, con fondo difuminado;
   - el título arriba y los subtítulos del juego en grande debajo;
   - 55 s como mucho.
5. **Filtra** desnudos con NudeNet. Si no puede comprobarlo, no publica.
6. **Sube** a Directo con Juan con la API de YouTube: el primero al momento y el resto escalonados.
   En la descripción va el enlace al directo completo.

### Reglas que cumple

- **Solo partida, nada de cinemáticas sueltas ni spoilers.** Rockstar retira los vídeos sueltos de
  cinemáticas y los que destripan la historia, y Capcom pide no trocear sus juegos ni hacer
  spoilers. En GTA 6, un momento en el que el minimapa sale menos del 60 % del tiempo se descarta.
- **55 s como mucho**: YouTube bloquea los Shorts de más de 1 minuto con cualquier reclamación de
  Content ID (la radio del GTA, por ejemplo).
- **Nada de desnudos ni contenido sexual**, por el filtro y por lo que se le pide a la IA.
- **Antes de subir, comprueba que el token es del canal Directo con Juan.** Si no lo es, no sube.

## Puesta en marcha

### 1. Secretos del repo

GitHub → este repo → **Settings → Secrets and variables → Actions → New repository secret**:

| Secreto | Qué es | ¿Hace falta? |
|---|---|---|
| `SUPER_IA_URL` | La URL del Funnel de super-ia (la misma que usa el radar) | Sí |
| `SUPER_IA_KEY` | La clave de los bots (`GH_ACTIONS_KEY` del `.env` de la LXC 118) | Sí |
| `GROQ_API_KEY` | Clave gratis de console.groq.com (respaldo si la LXC está apagada) | Muy recomendable |
| `OPENROUTER_API_KEY` | Clave gratis de openrouter.ai (otro respaldo) | Opcional |
| `YT_CLIENT_ID`, `YT_CLIENT_SECRET` | Del cliente OAuth de Google Cloud (paso 2) | Sí |
| `YT_REFRESH_TOKEN` | Lo da «Autorizar YouTube.bat» (paso 3) | Sí |
| `TELEGRAM_TOKEN`, `TELEGRAM_CHAT_ID` | Aviso cuando hay Shorts nuevos | Opcional |

En la pestaña **Variables** del mismo sitio va `PUBLICAR`, que decide si se publica:

- sin ella, o con cualquier otro valor, se montan los Shorts y se dejan para revisar en la
  ejecución de Actions, sin publicar nada;
- con `PUBLICAR` = `si`, se publican solos.

Conviene empezar sin ella y ponerla cuando te gusten.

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
  (que sea del canal correcto).
- **prueba** procesa el último directo (o el VOD que pongas) sin tocar el estado. Los Shorts
  quedan en la ejecución como artefacto, para descargarlos y verlos. Con «privado» marcado,
  también se suben a YouTube en privado.

### 5. Arranque automático (cron-job.org, como los radares)

1. Crea un token *fine-grained* en GitHub:
   - **Settings → Developer settings → Fine-grained tokens → Generate new token**;
   - solo para este repo;
   - permiso **Actions: Read and write**.
2. Crea un trabajo en cron-job.org que se ejecute **cada 15 minutos**:
   - **URL**: `https://api.github.com/repos/cacharrearconjuan/directo-a-shorts/actions/workflows/shorts.yml/dispatches`
   - **Método**: POST
   - **Cabeceras**: `Authorization: Bearer <token>`, `Accept: application/vnd.github+json` y
     `Content-Type: application/json`
   - **Cuerpo**: `{"ref":"main","inputs":{"modo":"ronda"}}`
   - Si va bien, GitHub responde **204**.

El flujo lleva además un `schedule` cada 30 min de respaldo.

## Ajustes (`config.json`)

- `shorts_por_directo` (2) y `escalonar_horas` (4): cuántos Shorts salen de cada directo y cada
  cuánto se publican.
- `duracion` (25-55 s), `separacion` (150 s entre Shorts) y `hud_minimo` (0,6).
- `desde_horas_primera_vez` (30): la primera vez solo mira los directos de las últimas 30 horas.
- `ia.proveedores`: el orden de las IA. Es el mismo esquema que el radar de la scene.

Para otro juego con HUD propio, añade su perfil en `shorts/perfiles.py`. Sin perfil también
funciona: la IA decide solo con los subtítulos, el volumen y el movimiento.

## Estado y registros

- El estado va en la rama huérfana **`estado`**, como en los radares: qué directos se han procesado
  y qué Shorts salieron. El análisis de cada directo se guarda 3 días, para no repetirlo si falla
  la IA o la subida.
- Si un paso falla (IA caída, subida), se reintenta en las rondas siguientes, hasta 8 veces.
- Todo es público (repo público, Actions gratis): ni el estado ni los registros llevan claves.

## Pruebas

```
python3 -m unittest discover -s tests -t .
```
