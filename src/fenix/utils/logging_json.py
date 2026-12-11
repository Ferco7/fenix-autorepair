"""Apoyo reutilizable de Tritón y Vulcano; integrante 4 debe verificarlo."""
import gzip  # Comprime los históricos rotados.
import json  # Emite una estructura por línea.
import logging  # Usa la biblioteca estándar de observabilidad.
from logging.handlers import QueueHandler, QueueListener, RotatingFileHandler
import queue  # Desacopla productores y escritura en un hilo del mismo proceso.
import shutil  # Copia el archivo al compresor.
import os  # Elimina el archivo original después de comprimirlo.
from datetime import datetime, timezone  # Emite marcas UTC.
from pathlib import Path  # Crea la carpeta de logs.

class JSONFormatter(logging.Formatter):
    """Serializa campos permitidos en JSON; no copia indiscriminadamente record.__dict__.

    Notes:
        Cada proceso usa su propio archivo para evitar rotaciones concurrentes.
        No serializa exc_info ni atributos fuera de la lista cerrada de campos.
    """
    def format(self, record: logging.LogRecord) -> str:
        """Convierte un registro de logging en una línea JSON compatible con json.loads.

        Args:
            record: Registro del logger con timestamp (en segundos epoch) y extras
                públicos opcionales (event_id, message_id, resource_id, attempt,
                action, status).
        Returns:
            Cadena JSON (UTF-8 sin escapar ASCII) con timestamp ISO 8601 en UTC,
            nivel, mensaje, proceso, hilo y los 6 campos de contexto (null si faltan).
        Raises:
            TypeError: Si un extra no es serializable a JSON; usar escalares públicos.
        Side Effects:
            Ninguno; no modifica el registro ni escribe en disco.
        """
        data = {"timestamp": datetime.fromtimestamp(record.created, timezone.utc).isoformat(),
                "level": record.levelname, "message": record.getMessage(),
                "process": record.process, "thread": record.threadName}  # Campos base.
        for name in ("event_id", "message_id", "resource_id", "attempt", "action", "status"):
            data[name] = getattr(record, name, None)  # Lista cerrada de extras.
        return json.dumps(data, ensure_ascii=False)  # El mensaje no contiene secretos.


def gzip_name(name: str) -> str:
    """Calcula el nombre comprimido de un histórico rotado.

    Args:
        name: Ruta o nombre base propuesto por RotatingFileHandler.
    Returns:
        El mismo nombre recibido con el sufijo ".gz" concatenado.
    Side Effects:
        Ninguno; operación pura sobre cadenas.
    """
    return name + ".gz"  # Permite rotaciones y backups automáticos.


def gzip_rotate(source: str, dest: str) -> None:
    """Comprime un archivo de log rotado y luego elimina el histórico original.

    Args:
        source: Ruta del archivo cerrado por RotatingFileHandler.
        dest: Ruta del archivo comprimido de destino (terminado en .gz).
    Returns:
        None al completar la compresión y el borrado del original.
    Raises:
        OSError: Si falla la lectura de source, la escritura comprimida en dest
            o la eliminación final de source.
    Side Effects:
        Crea el archivo comprimido en dest copiando por bloques y elimina source
        del disco solo después de cerrar exitosamente el archivo gzip.
    Notes:
        Esta versión didáctica no promete publicación atómica del archivo gzip.
    """
    with open(source, "rb") as origin, gzip.open(dest, "wb") as target:
        shutil.copyfileobj(origin, target)  # Procesa el contenido sin leerlo entero.
    os.remove(source)  # Solo se borra después del cierre exitoso del gzip.


def setup(name: str) -> tuple[logging.Logger, QueueListener]:
    """Inicia el pipeline de logs JSON en un archivo exclusivo del proceso actual.

    Args:
        name: Nombre público del componente (por ejemplo, "fenix-worker").
    Returns:
        Tupla (logger, listener); el llamador debe ejecutar listener.stop() en finally.
    Raises:
        OSError: Si no se puede crear el directorio logs/ o abrir el archivo .jsonl.
    Side Effects:
        Crea la carpeta logs/ si no existe, abre un RotatingFileHandler en
        logs/{name}-{pid}.jsonl (límite de 2 MiB por archivo, hasta 3 respaldos .gz,
        codificación UTF-8), limpia handlers previos del logger, fija nivel DEBUG,
        desactiva propagate e inicia el hilo en segundo plano de QueueListener.
    """
    Path("logs").mkdir(exist_ok=True)  # Prepara una ruta local ignorada por Git.
    sink = RotatingFileHandler(f"logs/{name}-{os.getpid()}.jsonl", maxBytes=2*1024*1024,
                               backupCount=3, encoding="utf-8")  # Limita crecimiento.
    sink.setFormatter(JSONFormatter())  # Toda línea mantiene el mismo contrato.
    sink.namer, sink.rotator = gzip_name, gzip_rotate  # Asocia callbacks.
    records = queue.Queue()  # Esta cola en memoria NO sustituye a SQS.
    logger = logging.getLogger(name)  # Mantiene un nombre por componente.
    logger.setLevel(logging.DEBUG)  # Permite demostrar los cinco niveles.
    logger.handlers.clear()  # Evita duplicados si se reinicializa por una prueba.
    logger.propagate = False  # No replica mensajes en el logger raíz.
    logger.addHandler(QueueHandler(records))  # El productor no escribe en disco.
    listener = QueueListener(records, sink)  # Solo este hilo escribe el archivo.
    listener.start()  # Empieza el consumo de registros.
    return logger, listener  # El cierre pertenece al llamador.
