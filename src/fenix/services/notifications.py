"""Adaptador HTTP guiado. Elegir Telegram O Slack, no ambos obligatoriamente."""
import os  # Recupera credenciales fuera del repositorio.
import time  # Acota la espera pedida por el proveedor.
import requests  # Aplica timeout explícito a cada llamada HTTP.
from fenix.utils.errors import PermanentError, RetryableError

TIMEOUT = (2, 5)  # (conexión, lectura) en segundos; nunca espera indefinida.
MAX_TEXT = 1000  # Límite público del resumen enviado.
MAX_DELAY = 30  # Tope de espera ante Retry-After, en segundos.


def _text(text: str) -> str:
    """Recorta el resumen al límite local de Proyecto Fénix antes de enviarlo.

    Args:
        text: Resumen público construido por el llamador.
    Returns:
        Cadena con los primeros 1000 caracteres (MAX_TEXT), sin secretos ni raw body.
    Side Effects:
        Ninguno; no realiza llamadas de red ni modifica archivos.
    """
    return text[:MAX_TEXT]


def _check(response: requests.Response) -> None:
    """Clasifica la respuesta HTTP antes de interpretar su cuerpo.

    Args:
        response: Respuesta HTTP ya recibida del proveedor.
    Returns:
        None únicamente si el código de estado HTTP es 200.
    Raises:
        RetryableError: Ante 429 o 5xx.
        PermanentError: Ante cualquier otro código distinto de 200 (por ejemplo, 4xx).
    Side Effects:
        Si el estado es 429 y el encabezado Retry-After es un número mayor a 0,
        bloquea el hilo actual con time.sleep hasta un máximo de 30 segundos (MAX_DELAY).
    """
    if response.status_code == 429:  # Límite temporal del proveedor.
        raw = response.headers.get("Retry-After", "0")
        try:
            delay = float(raw)
        except (TypeError, ValueError):
            delay = 0.0  # Encabezado ausente o inválido: no se espera.
        if delay > 0:
            time.sleep(min(delay, MAX_DELAY))  # Nunca bloquea más de 30 segundos.
        raise RetryableError("El proveedor limitó el envío (429); reintentar")
    if response.status_code >= 500:  # Fallo temporal del lado del proveedor.
        raise RetryableError(f"El proveedor no está disponible ({response.status_code})")
    if response.status_code != 200:  # Credenciales o payload rechazados.
        raise PermanentError(f"El proveedor rechazó el aviso ({response.status_code})")


def _telegram(text: str) -> None:
    """Publica el mensaje en el chat de Telegram configurado y exige confirmación funcional.

    Args:
        text: Resumen público ya recortado a un máximo de 1000 caracteres.
    Returns:
        None únicamente cuando Telegram responde HTTP 200 y un JSON con ok=True.
    Raises:
        PermanentError: Si faltan TELEGRAM_BOT_TOKEN o TELEGRAM_CHAT_ID, si el proveedor
            devuelve un código definitivo (4xx u otro != 200), si el cuerpo no es JSON
            válido o si el campo "ok" es distinto de True (incluido HTTP 200 con ok=false).
        RetryableError: Ante timeout, error de conexión, HTTP 429 o HTTP 5xx.
    Side Effects:
        Ejecuta un HTTP POST a la API de Telegram con timeout de (2, 5) segundos
        (conexión, lectura). Ante HTTP 429 puede esperar hasta 30 segundos vía _check().
        Los errores lanzados omiten la URL para no exponer el token del bot.
    """
    token = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
    chat_id = os.getenv("TELEGRAM_CHAT_ID", "").strip()
    if not token or not chat_id:
        raise PermanentError("Falta TELEGRAM_BOT_TOKEN o TELEGRAM_CHAT_ID")

    url = f"https://api.telegram.org/bot{token}/sendMessage"
    try:
        response = requests.post(
            url,
            json={"chat_id": chat_id, "text": text},
            timeout=TIMEOUT,
        )
    except requests.RequestException:
        raise RetryableError("No se pudo contactar a Telegram") from None

    _check(response)  # 429 y 5xx se resuelven antes de leer el cuerpo.

    try:
        payload = response.json()
    except ValueError:
        raise PermanentError("Telegram devolvió una respuesta ilegible") from None
    if not isinstance(payload, dict) or payload.get("ok") is not True:
        raise PermanentError("Telegram rechazó el mensaje")


def _slack(text: str) -> None:
    """Publica en el mensaje en el webhook de Slack configurado y exige el cuerpo "ok".

    Args:
        text: Resumen público ya recortado a un máximo de 1000 caracteres.
    Returns:
        None únicamente cuando Slack responde HTTP 200 y el cuerpo de texto
        (sin espacios en los extremos) es exactamente "ok".
    Raises:
        PermanentError: Si falta SLACK_WEBHOOK_URL, si el proveedor devuelve un código
            definitivo (4xx u otro != 200) o si el cuerpo de respuesta es distinto de "ok".
        RetryableError: Ante timeout, error de conexión, HTTP 429 o HTTP 5xx.
    Side Effects:
        Ejecuta un HTTP POST al webhook configurado con timeout de (2, 5) segundos
        (conexión, lectura). Ante HTTP 429 puede esperar hasta 30 segundos vía _check().
        Los errores lanzados no exponen la URL del webhook.
    """
    url = os.getenv("SLACK_WEBHOOK_URL", "").strip()
    if not url:
        raise PermanentError("Falta SLACK_WEBHOOK_URL")

    try:
        response = requests.post(url, json={"text": text}, timeout=TIMEOUT)
    except requests.RequestException:
        raise RetryableError("No se pudo contactar a Slack") from None

    _check(response)
    if response.text.strip() != "ok":  # Slack responde texto plano, no JSON.
        raise PermanentError("Slack rechazó el mensaje")


def notify(text: str) -> None:
    """Envía un mensaje breve y valida la respuesta del proveedor seleccionado.

    Args:
        text: Resumen público; de recorta localmente a 1000 caracteres (MAX_TEXT),
            sin secretos ni raw body.
    Returns:
        None únicamente después de imprimir en modo console o confirmar éxito del proveedor.
    Raises:
        RetryableError: Timeout, error de conexión, HTTP 429 o respuesta 5xx.
        PermanentError: NOTIFY_PROVIDER no soportado, credenciales faltantes,
            4xx definitivo o rechazo funcional del proveedor.
    Side Effects:
        En modo console imprime el texto recortado en salida estándar sin usar red.
        En modo telegram o slack publica en el canal/chat del grupo (un timeout
        puede provocar avisos duplicados si el proveedor ya procesó la petición).
    Notes:
        El modo console sirve para desarrollo; no reemplaza la evidencia final real.
        No registrar la excepción requests original: puede contener el token en URL.
    """
    mode = os.getenv("NOTIFY_PROVIDER", "console").strip().lower()
    message = _text(text)

    if mode == "console":  # Ensayo local sin credenciales de terceros.
        print(message)  # No imprimir eventos completos o URLs privadas.
        return

    providers = {"telegram": _telegram, "slack": _slack}
    provider = providers.get(mode)
    if provider is None:
        raise PermanentError(f"NOTIFY_PROVIDER no soportado: {mode}")
    provider(message)