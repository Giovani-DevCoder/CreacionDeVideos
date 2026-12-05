# Creador de Videos — Fase 1: imágenes del capítulo

Esta fase genera únicamente las imágenes de un capítulo a partir de un guion
visual. Todavía no incluye narración, efectos de sonido ni edición de video.

El orquestador lee tres archivos:

| Archivo | Función |
| --- | --- |
| `style_bible.json` | Define los tags de estilo globales que se añaden a todas las escenas. |
| `protagonist_anchor.txt` | Describe al protagonista y se concatena antes de cada `visual_prompt` para mantener la consistencia. |
| `chapter_manifest.json` | Contiene el capítulo y sus escenas. Cada escena ya incluye escenario, personajes, gestos, acción y cámara en un único `visual_prompt`. |

Para cada escena, el prompt final se construye exactamente así:

```text
style_tags + ", " + protagonist_anchor + ", " + visual_prompt
```

## Requisitos

- Python 3.9 o superior.
- La librería `requests`:

```bash
pip install requests
```

## Configurar las credenciales

El script lee las credenciales de `CLOUDFLARE_ACCOUNT_ID` y
`CLOUDFLARE_API_TOKEN`. No hay credenciales escritas en el código ni en
archivos versionables.

El proyecto incluye un archivo `.env` local con valores de ejemplo. Reemplaza
esos valores por tus credenciales reales. El orquestador carga `.env`
automáticamente si existe; las variables que ya estén exportadas en la terminal
tienen prioridad sobre el archivo.

`.env` está incluido en `.gitignore` para evitar subir credenciales. Puedes usar
`.env.example` como plantilla si necesitas recrearlo.

También puedes exportar las variables manualmente.

En Windows PowerShell:

```powershell
$env:CLOUDFLARE_ACCOUNT_ID="tu_account_id_aqui"
$env:CLOUDFLARE_API_TOKEN="tu_api_token_aqui"
python orchestrator.py
```

En macOS/Linux o Git Bash:

```bash
export CLOUDFLARE_ACCOUNT_ID="tu_account_id_aqui"
export CLOUDFLARE_API_TOKEN="tu_api_token_aqui"
python orchestrator.py
```

No compartas ni subas tu token a un repositorio.

## Ejecutar

Desde el directorio del proyecto:

```bash
python orchestrator.py
```

El script no necesita argumentos. Lee los archivos del proyecto, genera una
imagen por escena y continúa con las demás si una escena falla.

La llamada a Cloudflare Workers AI usa:

- Modelo: `@cf/black-forest-labs/flux-2-klein-4b`
- Formato: `multipart/form-data` (no JSON)
- Tamaño: `1280x720` (16:9)
- Sin negative prompt: la API no lo admite. Todo lo que se quiera evitar debe
  describirse en positivo dentro del prompt.

Los errores de red y las respuestas transitorias se reintentan con un backoff
exponencial simple (hasta dos reintentos después del intento inicial).

## Dónde se guardan los resultados

- Imágenes: `Assets/<chapter_id>/<scene_id>.png`
  - Para el capítulo de prueba: `Assets/ch01/ch01_s01.png`,
    `Assets/ch01/ch01_s02.png` y `Assets/ch01/ch01_s03.png`.
- Registro: `logs/generation_log.jsonl`, con una línea JSON por escena. Incluye
  `scene_id`, `prompt_used`, `protagonist_anchor_used`, `timestamp`, `model`,
  `width`, `height`, `success` y `error`.

Las carpetas `Assets/<chapter_id>/` y `logs/` se crean automáticamente.

Nota sobre el formato: la API de FLUX.2 [klein] 4B devuelve actualmente los
bytes de la imagen en JPEG. El orquestador guarda el archivo con la extensión
`.png` solicitada en esta fase; si necesitas un PNG real para otra herramienta,
conviértelo antes de la fase de edición de video.

## Qué edita el usuario

El orquestador **no modifica** el contenido creativo:

- Tú editas `chapter_manifest.json` para definir el capítulo, las escenas y sus
  `visual_prompt`.
- Tú editas `protagonist_anchor.txt` para cambiar los rasgos inmutables del
  protagonista.
- Tú editas `style_bible.json` si quieres cambiar la estética global.

Mantén el ancla sin cambios entre las escenas de un mismo capítulo para
favorecer la consistencia visual.

## Validación visual

La validación de las imágenes es manual y responsabilidad del usuario. Esta
fase no evalúa automáticamente si una imagen respeta el estilo, si el personaje
es consistente o si la composición es correcta. Revisa las imágenes generadas
en `Assets/<chapter_id>/` antes de continuar con las siguientes fases del
pipeline.
