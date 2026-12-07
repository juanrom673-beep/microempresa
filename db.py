"""Conexión a MongoDB Atlas.

Lee el .env en este orden:
  1. rrhh_micro/.env   (si existe, tiene prioridad)
  2. ../.env           (raíz del proyecto, compartido con otros ejemplos)

Variables que usa (las mismas de sus otros proyectos):
  MONGO_USER, MONGO_PASSWORD, MONGO_CLUSTER
Opcional:
  RRHH_DB   nombre de la base para esta app (por defecto: rrhh_micro)
  MONGODB_URI   si existe, se usa tal cual en lugar de armar la cadena
"""
import os
from pathlib import Path
from urllib.parse import quote_plus

from dotenv import load_dotenv
from pymongo import MongoClient

CARPETA = Path(__file__).resolve().parent
RUTAS_ENV = [CARPETA / ".env", CARPETA.parent / ".env"]

for ruta in RUTAS_ENV:
    if ruta.exists():
        load_dotenv(ruta)
        break


def _armar_uri():
    uri = os.getenv("MONGODB_URI")
    if uri:
        return uri

    usuario = os.getenv("MONGO_USER")
    password = os.getenv("MONGO_PASSWORD")
    cluster = os.getenv("MONGO_CLUSTER")

    faltan = [n for n, v in (("MONGO_USER", usuario),
                             ("MONGO_PASSWORD", password),
                             ("MONGO_CLUSTER", cluster)) if not v]
    if faltan:
        buscadas = "\n  ".join(str(r) for r in RUTAS_ENV)
        raise RuntimeError(
            f"Faltan variables en el .env: {', '.join(faltan)}. Rutas buscadas:\n  {buscadas}"
        )

    # quote_plus codifica caracteres especiales de la contraseña (@, :, /, #...)
    return (f"mongodb+srv://{quote_plus(usuario)}:{quote_plus(password)}"
            f"@{cluster}/?retryWrites=true&w=majority")


def get_db():
    client = MongoClient(_armar_uri(), serverSelectionTimeoutMS=5000)
    # Base propia para RRHH, para no mezclar datos con SmartAcademy
    return client[os.getenv("RRHH_DB", "rrhh_micro")]