#!/usr/bin/env python3
"""Genera las imágenes de un capítulo con Cloudflare Workers AI.

Esta primera fase solo crea imágenes a partir de un guion visual. No genera
narración, efectos de sonido ni edición de video.

Uso:
    python orchestrator.py

Las credenciales se leen de las variables de entorno CLOUDFLARE_ACCOUNT_ID y
CLOUDFLARE_API_TOKEN. No se deben escribir en este archivo.
"""

from __future__ import annotations

import base64
import binascii
import json
import os
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Optional, Tuple

try:
    import requests
except ImportError:
    print(
        "ERROR: falta la librería 'requests'. Instálala con: pip install requests",
        file=sys.stderr,
    )
    sys.exit(1)


# ---------------------------------------------------------------------------
# Configuración de la fase
# ---------------------------------------------------------------------------

BASE_DIR = Path(__file__).resolve().parent
STYLE_BIBLE_PATH = BASE_DIR / "style_bible.json"
PROTAGONIST_ANCHOR_PATH = BASE_DIR / "protagonist_anchor.txt"
CHAPTER_MANIFEST_PATH = BASE_DIR / "chapter_manifest.json"
ASSETS_DIR = BASE_DIR / "Assets"
LOG_PATH = BASE_DIR / "logs" / "generation_log.jsonl"

MODEL = "@cf/black-forest-labs/flux-2-klein-4b"
WIDTH = 1280
HEIGHT = 720

# Dos reintentos además del intento inicial (tres intentos en total).
MAX_REINTENTOS = 2
ESTADOS_REINTENTABLES = {408, 425, 429, 500, 502, 503, 504}
TIMEOUT = (15, 180)  # (conexión, lectura) en segundos


# ---------------------------------------------------------------------------
# Lectura y validación de archivos
# ---------------------------------------------------------------------------


def cargar_json(ruta: Path) -> Dict[str, Any]:
    """Carga un archivo JSON y comprueba que su raíz sea un objeto."""
    try:
        with ruta.open("r", encoding="utf-8") as archivo:
            datos = json.load(archivo)
    except FileNotFoundError as exc:
        raise RuntimeError(f"No se encontró el archivo requerido: {ruta.name}") from exc
    except json.JSONDecodeError as exc:
        raise RuntimeError(
            f"El archivo {ruta.name} no contiene JSON válido: {exc}"
        ) from exc

    if not isinstance(datos, dict):
        raise RuntimeError(f"La raíz de {ruta.name} debe ser un objeto JSON.")

    return datos


def cargar_ancla(ruta: Path) -> str:
    """Lee el ancla del protagonista como un único bloque de texto."""
    try:
        ancla = ruta.read_text(encoding="utf-8").strip()
    except FileNotFoundError as exc:
        raise RuntimeError(f"No se encontró el archivo requerido: {ruta.name}") from exc

    if not ancla:
        raise RuntimeError(f"El archivo {ruta.name} está vacío.")

    return ancla


def cargar_dotenv(ruta: Path) -> None:
    """Carga variables desde un archivo .env sin sobrescribir el entorno.

    El archivo es opcional. Las variables ya exportadas en la terminal tienen
    prioridad sobre los valores del .env.
    """
    if not ruta.exists():
        return

    try:
        lineas = ruta.read_text(encoding="utf-8-sig").splitlines()
    except OSError as exc:
        raise RuntimeError(f"No se pudo leer el archivo {ruta.name}: {exc}") from exc

    for linea in lineas:
        texto = linea.strip()
        if not texto or texto.startswith("#"):
            continue

        if texto.startswith("export "):
            texto = texto[len("export ") :].strip()

        if "=" not in texto:
            continue

        clave, valor = texto.split("=", 1)
        clave = clave.strip()
        valor = valor.strip()

        if not clave:
            continue

        # Permite valores entre comillas simples o dobles.
        if len(valor) >= 2 and valor[0] == valor[-1] and valor[0] in {"'", '"'}:
            valor = valor[1:-1]

        os.environ.setdefault(clave, valor)


def obtener_credenciales() -> Tuple[str, str]:
    """Lee las credenciales desde el entorno y falla si no están definidas."""
    account_id = os.environ.get("CLOUDFLARE_ACCOUNT_ID", "").strip()
    api_token = os.environ.get("CLOUDFLARE_API_TOKEN", "").strip()

    faltantes = []
    if not account_id:
        faltantes.append("CLOUDFLARE_ACCOUNT_ID")
    if not api_token:
        faltantes.append("CLOUDFLARE_API_TOKEN")

    if faltantes:
        raise RuntimeError(
            "Faltan variables de entorno: "
            + ", ".join(faltantes)
            + ". Define un archivo .env o expórtalas antes de ejecutar el script. "
            "Consulta .env.example y el README."
        )

    if account_id == "tu_account_id_aqui" or api_token == "tu_api_token_aqui":
        raise RuntimeError(
            "El archivo .env todavía contiene los valores de ejemplo. "
            "Reemplaza CLOUDFLARE_ACCOUNT_ID y CLOUDFLARE_API_TOKEN con tus "
            "credenciales reales."
        )

    return account_id, api_token


def construir_prompt(
    style_bible: Dict[str, Any], protagonist_anchor: str, visual_prompt: str
) -> str:
    """Ensambla el prompt final con el orden acordado.

    Formato exacto:
        style_tags + ", " + protagonist_anchor + ", " + visual_prompt
    """
    style_tags = style_bible.get("style_tags")
    if (
        not isinstance(style_tags, list)
        or not style_tags
        or not all(isinstance(tag, str) and tag.strip() for tag in style_tags)
    ):
        raise RuntimeError(
            "style_bible.json debe contener una lista no vacía de textos en 'style_tags'."
        )

    return ", ".join(style_tags) + ", " + protagonist_anchor + ", " + visual_prompt


# ---------------------------------------------------------------------------
# Llamada a Cloudflare Workers AI
# ---------------------------------------------------------------------------


def describir_error_respuesta(respuesta: requests.Response) -> str:
    """Extrae un mensaje legible del cuerpo de error de Cloudflare."""
    try:
        payload = respuesta.json()
    except ValueError:
        texto = respuesta.text.strip()
        return texto[:1000] if texto else "sin cuerpo de respuesta"

    if isinstance(payload, dict):
        errores = payload.get("errors")
        if errores:
            return json.dumps(errores, ensure_ascii=False)[:1000]
        return json.dumps(payload, ensure_ascii=False)[:1000]

    return str(payload)[:1000]


def extraer_imagen_base64(payload: Dict[str, Any]) -> str:
    """Obtiene la imagen Base64 del formato de respuesta de Workers AI."""
    if payload.get("success") is False:
        raise RuntimeError(
            "La API devolvió success=false: "
            + json.dumps(payload.get("errors", payload), ensure_ascii=False)[:1000]
        )

    resultado = payload.get("result")

    # Formato habitual: {"result": {"image": "<base64>"}, "success": true}
    if isinstance(resultado, dict):
        imagen = resultado.get("image")
    elif isinstance(resultado, str):
        # Tolerancia por si la API devuelve directamente el Base64.
        imagen = resultado
    else:
        imagen = None

    if not isinstance(imagen, str) or not imagen.strip():
        raise RuntimeError(
            "La respuesta de la API no contiene una imagen Base64 en 'result.image'."
        )

    return imagen.strip()


def solicitar_imagen(account_id: str, api_token: str, prompt: str) -> str:
    """Llama a la API con multipart/form-data y devuelve el Base64 de la imagen.

    Se reintentan errores de red y respuestas transitorias con backoff
    exponencial simple (2 s, 4 s).
    """
    url = (
        "https://api.cloudflare.com/client/v4/accounts/"
        f"{account_id}/ai/run/{MODEL}"
    )
    headers = {"Authorization": f"Bearer {api_token}"}

    # requests genera el boundary correcto al usar 'files'. No se debe fijar
    # manualmente Content-Type: multipart/form-data sin boundary.
    campos_multipart = [
        ("prompt", (None, prompt)),
        ("width", (None, str(WIDTH))),
        ("height", (None, str(HEIGHT))),
    ]

    ultimo_error = "Error desconocido al llamar a la API."

    for intento in range(MAX_REINTENTOS + 1):
        try:
            respuesta = requests.post(
                url,
                headers=headers,
                files=campos_multipart,
                timeout=TIMEOUT,
            )
        except requests.RequestException as exc:
            ultimo_error = f"Error de red al llamar a Cloudflare: {exc}"
            if intento < MAX_REINTENTOS:
                espera = 2 ** (intento + 1)
                print(
                    f"  Aviso: {ultimo_error}. Reintentando en {espera} s...",
                    file=sys.stderr,
                )
                time.sleep(espera)
                continue
            raise RuntimeError(ultimo_error) from exc

        if respuesta.status_code != 200:
            detalle = describir_error_respuesta(respuesta)
            ultimo_error = f"HTTP {respuesta.status_code}: {detalle}"

            if (
                respuesta.status_code in ESTADOS_REINTENTABLES
                and intento < MAX_REINTENTOS
            ):
                espera = 2 ** (intento + 1)
                print(
                    f"  Aviso: {ultimo_error}. Reintentando en {espera} s...",
                    file=sys.stderr,
                )
                time.sleep(espera)
                continue

            raise RuntimeError(ultimo_error)

        try:
            payload = respuesta.json()
        except ValueError as exc:
            raise RuntimeError(
                "La API respondió con un cuerpo que no es JSON válido."
            ) from exc

        if not isinstance(payload, dict):
            raise RuntimeError("La API devolvió un JSON con una estructura inesperada.")

        return extraer_imagen_base64(payload)

    raise RuntimeError(ultimo_error)


def guardar_imagen(imagen_base64: str, ruta_destino: Path) -> None:
    """Decodifica el Base64 y escribe la imagen de forma atómica."""
    if imagen_base64.startswith("data:"):
        _, separador, contenido = imagen_base64.partition(",")
        if not separador:
            raise RuntimeError("La imagen Base64 tiene un formato data URI inválido.")
        imagen_base64 = contenido

    try:
        bytes_imagen = base64.b64decode(imagen_base64)
    except (binascii.Error, ValueError) as exc:
        raise RuntimeError("No se pudo decodificar la imagen Base64.") from exc

    if not bytes_imagen:
        raise RuntimeError("La imagen decodificada está vacía.")

    # La API de FLUX.2 devuelve actualmente JPEG. Se conserva la extensión .png
    # solicitada para esta fase; el contenido se guarda tal como llega.
    ruta_destino.parent.mkdir(parents=True, exist_ok=True)
    ruta_temporal = ruta_destino.with_suffix(ruta_destino.suffix + ".tmp")

    try:
        ruta_temporal.write_bytes(bytes_imagen)
        ruta_temporal.replace(ruta_destino)
    finally:
        if ruta_temporal.exists():
            ruta_temporal.unlink(missing_ok=True)


# ---------------------------------------------------------------------------
# Registro de generaciones
# ---------------------------------------------------------------------------


def registrar_generacion(
    scene_id: str,
    prompt_usado: str,
    ancla_usada: str,
    exito: bool,
    error: Optional[str],
) -> None:
    """Añade una línea JSONL con el resultado de una escena."""
    registro = {
        "scene_id": scene_id,
        "prompt_used": prompt_usado,
        "protagonist_anchor_used": ancla_usada,
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "model": MODEL,
        "width": WIDTH,
        "height": HEIGHT,
        "success": exito,
        "error": error,
    }

    LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
    with LOG_PATH.open("a", encoding="utf-8") as archivo:
        archivo.write(json.dumps(registro, ensure_ascii=False) + "\n")


# ---------------------------------------------------------------------------
# Procesamiento del capítulo
# ---------------------------------------------------------------------------


def validar_identificador(valor: Any, nombre_campo: str) -> str:
    """Valida identificadores usados como nombres de archivo/carpeta."""
    if not isinstance(valor, str) or not valor.strip():
        raise RuntimeError(f"El campo '{nombre_campo}' es obligatorio y debe ser texto.")

    valor = valor.strip()
    permitidos = set("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_-")
    if any(caracter not in permitidos for caracter in valor):
        raise RuntimeError(
            f"El campo '{nombre_campo}' solo puede contener letras, números, guiones "
            "y guiones bajos."
        )

    return valor


def procesar_escena(
    escena: Dict[str, Any],
    style_bible: Dict[str, Any],
    protagonist_anchor: str,
    chapter_id: str,
) -> bool:
    """Genera y guarda una escena. Devuelve True si tuvo éxito."""
    scene_id = validar_identificador(escena.get("scene_id"), "scene_id")
    visual_prompt = escena.get("visual_prompt")

    if not isinstance(visual_prompt, str) or not visual_prompt.strip():
        raise RuntimeError(
            f"La escena '{scene_id}' no tiene un 'visual_prompt' de texto válido."
        )

    prompt_final = construir_prompt(style_bible, protagonist_anchor, visual_prompt)
    ruta_destino = ASSETS_DIR / chapter_id / f"{scene_id}.png"

    try:
        account_id, api_token = obtener_credenciales()
        imagen_base64 = solicitar_imagen(account_id, api_token, prompt_final)
        guardar_imagen(imagen_base64, ruta_destino)
    except Exception as exc:  # Se registra el fallo y se continúa con otras escenas.
        mensaje_error = str(exc)[:2000]
        registrar_generacion(
            scene_id=scene_id,
            prompt_usado=prompt_final,
            ancla_usada=protagonist_anchor,
            exito=False,
            error=mensaje_error,
        )
        print(f"  ERROR en {scene_id}: {mensaje_error}", file=sys.stderr)
        return False

    registrar_generacion(
        scene_id=scene_id,
        prompt_usado=prompt_final,
        ancla_usada=protagonist_anchor,
        exito=True,
        error=None,
    )
    print(f"  Guardada: {ruta_destino}")
    return True


def main() -> int:
    """Punto de entrada del orquestador."""
    print("Orquestador de imágenes - capítulo")

    try:
        cargar_dotenv(BASE_DIR / ".env")
        style_bible = cargar_json(STYLE_BIBLE_PATH)
        protagonist_anchor = cargar_ancla(PROTAGONIST_ANCHOR_PATH)
        manifest = cargar_json(CHAPTER_MANIFEST_PATH)
        chapter_id = validar_identificador(manifest.get("chapter_id"), "chapter_id")

        scenes = manifest.get("scenes")
        if not isinstance(scenes, list) or not scenes:
            raise RuntimeError(
                "chapter_manifest.json debe contener una lista no vacía en 'scenes'."
            )

        # Comprobación temprana de credenciales: mejor fallar antes de generar.
        obtener_credenciales()
    except RuntimeError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1

    # Crear las carpetas de salida antes de procesar las escenas.
    (ASSETS_DIR / chapter_id).mkdir(parents=True, exist_ok=True)
    LOG_PATH.parent.mkdir(parents=True, exist_ok=True)

    print(f"Capítulo: {manifest.get('title', chapter_id)} ({chapter_id})")
    print(f"Escenas: {len(scenes)}")
    print(f"Modelo: {MODEL} | {WIDTH}x{HEIGHT}")

    fallos = 0
    for indice, escena in enumerate(scenes, start=1):
        if not isinstance(escena, dict):
            print(
                f"ERROR: la escena #{indice} no es un objeto JSON válido.",
                file=sys.stderr,
            )
            fallos += 1
            continue

        scene_id = escena.get("scene_id", f"escena_{indice}")
        print(f"[{indice}/{len(scenes)}] Generando {scene_id}...")

        try:
            exito = procesar_escena(
                escena=escena,
                style_bible=style_bible,
                protagonist_anchor=protagonist_anchor,
                chapter_id=chapter_id,
            )
        except RuntimeError as exc:
            print(f"  ERROR en {scene_id}: {exc}", file=sys.stderr)
            exito = False

        if not exito:
            fallos += 1

    total = len(scenes)
    correctas = total - fallos
    print(f"Resultado: {correctas}/{total} imágenes generadas correctamente.")

    if fallos:
        print(
            f"Se produjeron {fallos} fallo(s). Revisa logs/generation_log.jsonl.",
            file=sys.stderr,
        )
        return 1

    return 0


if __name__ == "__main__":
    sys.exit(main())
