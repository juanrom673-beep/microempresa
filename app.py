"""Sistema básico de RRHH para microempresas.
Módulos: empleados, asistencia y permisos/vacaciones.
Ejecutar:  python app.py   ->  http://127.0.0.1:5000
"""
# Librerías de la biblioteca estándar: csv y io para reportes, os para rutas,
# re para expresiones regulares, time para la caché y datetime para fechas.
import csv
import io
import os
import re
import time
from collections import defaultdict
from datetime import datetime, date, timedelta

# bson: tipos de MongoDB (ObjectId) usados como identificadores de los documentos.
from bson import ObjectId
from bson.errors import InvalidId
import sys
# Flask: framework web. flask_login: manejo de sesiones. werkzeug: cifrado de contraseñas.
from flask import Flask, Response, jsonify, render_template, request, redirect, url_for, flash, abort
from flask_login import LoginManager, UserMixin, login_user, logout_user, current_user
from werkzeug.security import generate_password_hash, check_password_hash

# Importa la función de conexión a MongoDB desde db.py (distinto según cómo se ejecute).
try:
    from .db import get_db      # ejecución como módulo: python -m rrhh_micro.app
except ImportError:
    from db import get_db       # ejecución directa: python app.py

# Crea la aplicación Flask y configura la clave secreta (firma las sesiones).
app = Flask(__name__)
app.secret_key = os.getenv("SECRET_KEY", "cambia-esta-clave")
# Límite de 2 MB para subir archivos (fotos de empleados).
app.config["MAX_CONTENT_LENGTH"] = 2 * 1024 * 1024
# Carpeta donde se guardan las fotos, extensiones permitidas y patrón para validar el RFC.
FOTOS_DIR = os.path.join(app.root_path, "static", "fotos")
EXTENSIONES_FOTO = {"png", "jpg", "jpeg", "webp"}
RFC_RE = re.compile(r"^[A-ZÑ&]{3,4}\d{6}[A-Z0-9]{3}$")
os.makedirs(FOTOS_DIR, exist_ok=True)  # crea la carpeta de fotos si no existe
db = get_db()  # conexión a la base de datos

# Colecciones (tablas) de MongoDB que usa la app.
empleados = db["empleados"]
asistencias = db["asistencias"]
permisos = db["permisos"]
usuarios = db["usuarios"]
usuarios.create_index("username", unique=True)  # evita dos usuarios con el mismo nombre
# Configuración del inicio de sesión: a dónde mandar si no hay sesión y el mensaje que se muestra.
login_manager = LoginManager(app)
login_manager.login_view = "login"
login_manager.login_message = "Inicia sesión para continuar."
login_manager.login_message_category = "error"
# Rutas que se pueden abrir sin iniciar sesión.
ENDPOINTS_PUBLICOS = {"login", "static"}
# Índices para que las búsquedas y ordenamientos sean rápidos.
empleados.create_index("nombre")
empleados.create_index("turno")
asistencias.create_index([("fecha", 1), ("empleado_id", 1)])
# Constantes del sistema.
PAGINA = 50                # registros por página en las listas
TOLERANCIA_MIN = 10        # minutos de tolerancia antes de contar un retardo
DIAS_VACACIONES_ANIO = 12  # días de vacaciones que se ganan por cada año de antigüedad
# Turnos y su horario (se usa como texto para mostrar).
TURNOS = {"Mañana": "06:00 - 14:00", "Tarde": "14:00 - 22:00", "Noche": "22:00 - 06:00"}
# Necesidades del empleado: nombre visible y los turnos que sí le convienen.
NECESIDADES = {
    "estudia_manana": ("Estudia en la mañana", ["Tarde", "Noche"]),
    "estudia_tarde": ("Estudia en la tarde", ["Mañana", "Noche"]),
    "cuida_familia": ("Cuida hijos o familiares", ["Mañana", "Tarde"]),
    "sin_noche": ("No puede trabajar de noche", ["Mañana", "Tarde"]),
    "prefiere_noche": ("Prefiere turno nocturno", ["Noche"]),
}


# ---------- utilidades ----------
def oid(valor):
    # Convierte un texto en ObjectId; si el texto no es válido responde 404 (página no encontrada).
    try:
        return ObjectId(valor)
    except (InvalidId, TypeError):
        abort(404)


def hoy():
    # Fecha de hoy como texto "AAAA-MM-DD" (así se guardan las fechas en la base).
    return date.today().isoformat()


def ahora():
    # Hora actual como texto "HH:MM".
    return datetime.now().strftime("%H:%M")


def minutos_retardo(turno, entrada):
    """None si no aplica (sin turno o sin entrada); "fuera" si la entrada no corresponde al turno;
    0 si llegó a tiempo; si no, minutos tarde."""
    if turno not in TURNOS or not entrada:
        return None
    # Convierte "HH:MM" en minutos desde medianoche.
    minutos = lambda hora: int(hora[:2]) * 60 + int(hora[3:5])
    # Diferencia entre la entrada y el inicio del turno, ajustada para cruzar medianoche
    # (por ejemplo, entrar a las 00:05 en turno de 22:00 cuenta como 125 minutos).
    diferencia = (minutos(entrada) - minutos(TURNOS[turno].split(" - ")[0]) + 720) % 1440 - 720
    # Si la entrada está muy lejos del turno (2 horas antes o 4 después), no cuenta como de ese turno.
    if not -120 <= diferencia <= 240:
        return "fuera"
    # Dentro de la tolerancia se considera a tiempo; si no, se regresan los minutos de retraso.
    return diferencia if diferencia > TOLERANCIA_MIN else 0


def sugerir_turno(necesidades):
    """Turno que cumple más necesidades del empleado; None si no tiene ninguna."""
    # Solo se consideran las necesidades que existen en el catálogo.
    validas = [n for n in necesidades or [] if n in NECESIDADES]
    if not validas:
        return None
    # Cuenta, para cada turno, cuántas necesidades cumple, y regresa el de mayor puntaje.
    puntos = {t: sum(t in NECESIDADES[n][1] for n in validas) for t in TURNOS}
    return max(TURNOS, key=lambda t: puntos[t])


def explicar_turno(turno, necesidades):
    # Separa las necesidades del empleado en las que el turno sí cumple y las que no.
    cumple = [NECESIDADES[n][0] for n in necesidades or [] if n in NECESIDADES and turno in NECESIDADES[n][1]]
    no_cumple = [NECESIDADES[n][0] for n in necesidades or [] if n in NECESIDADES and turno not in NECESIDADES[n][1]]
    return cumple, no_cumple


# Hace disponibles estas constantes y funciones directamente dentro de las plantillas HTML.
app.jinja_env.globals.update(TURNOS=TURNOS, NECESIDADES=NECESIDADES, sugerir_turno=sugerir_turno,
                             explicar_turno=explicar_turno)


def datos_empleado(form):
    """Convierte el formulario en un documento de MongoDB.
    Si tu microempresa necesita más campos (RFC, NSS, turno...), agrégalos aquí."""
    # Toma el salario como número; si no es válido se usa 0.
    try:
        salario = float(form.get("salario", 0) or 0)
    except ValueError:
        salario = 0.0
    turno = form.get("turno")
    return {
        "nombre": form.get("nombre", "").strip(),
        "puesto": form.get("puesto", "").strip(),
        "departamento": form.get("departamento", "").strip(),
        "correo": form.get("correo", "").strip(),
        "telefono": form.get("telefono", "").strip(),
        "salario_mensual": salario,
        "fecha_ingreso": form.get("fecha_ingreso") or hoy(),  # si no se escribe, se usa hoy
        "turno": turno if turno in TURNOS else None,          # solo se acepta un turno válido
        "necesidades": [n for n in form.getlist("necesidades") if n in NECESIDADES],
        "rfc": form.get("rfc", "").strip().upper(),
        "nss": form.get("nss", "").strip(),
    }


def error_identificacion(datos):
    # Revisa que el RFC tenga formato válido y que el NSS tenga exactamente 11 dígitos.
    if datos["rfc"] and not RFC_RE.match(datos["rfc"]):
        return "El RFC no tiene un formato válido (ejemplo: XAXX010101000)."
    if datos["nss"] and not (datos["nss"].isdigit() and len(datos["nss"]) == 11):
        return "El NSS debe tener 11 dígitos."
    return None


def guardar_foto(eid, archivo):
    # Guarda la foto del empleado como "<id>.<extensión>" si el archivo es válido.
    if not archivo or not archivo.filename or "." not in archivo.filename:
        return None
    ext = archivo.filename.rsplit(".", 1)[1].lower()
    if ext not in EXTENSIONES_FOTO:
        return None
    nombre = f"{eid}.{ext}"
    archivo.save(os.path.join(FOTOS_DIR, nombre))
    return nombre


# ---------- inicio de sesión ----------
class Usuario(UserMixin):
    # Representa al usuario que inició sesión, a partir de su documento en la base.
    def __init__(self, doc):
        self.doc = doc
        self.id = str(doc["_id"])
        self.nombre = doc["username"]
        self.rol = doc["rol"]
        self.empleado_id = doc.get("empleado_id")
        self._activo = doc.get("activo", True)

    @property
    def is_active(self):
        # Indica si la cuenta está activa (Flask-Login lo usa para permitir el acceso).
        return self._activo


@login_manager.user_loader
def cargar_usuario(uid):
    # Flask-Login llama a esta función en cada petición para saber qué usuario tiene la sesión.
    doc = usuarios.find_one({"_id": ObjectId(uid)})
    return Usuario(doc) if doc else None


@app.before_request
def control_de_acceso():
    # Se ejecuta antes de cada petición: si la ruta no es pública y no hay sesión, manda al login.
    if request.endpoint is None or request.endpoint in ENDPOINTS_PUBLICOS:
        return None
    if not current_user.is_authenticated:
        return login_manager.unauthorized()
    return None


# ---------- dashboard ----------
# Caché en memoria para los cálculos pesados de las gráficas.
_cache = {}


def cacheado(clave, calcular, segundos=900):
    # Guarda el resultado de "calcular" durante 15 minutos (900 s) para no repetir el cálculo.
    ahora_t = time.time()
    if clave not in _cache or ahora_t - _cache[clave][0] > segundos:
        _cache[clave] = (ahora_t, calcular())
    return _cache[clave][1]


def graficas_datos():
    # Calcula los datos de las tres gráficas del panel que son más pesadas.
    # Los 8 departamentos con más empleados activos.
    deptos = list(empleados.aggregate([
        {"$match": {"activo": True}},
        {"$group": {"_id": "$departamento", "n": {"$sum": 1}}},
        {"$sort": {"n": -1}},
        {"$limit": 8},
    ]))
    hoy_d = date.today()
    # Qué quincena es la actual y cuál es la anterior (la del mes pasado si estamos en la 1ª).
    q_act = 1 if hoy_d.day <= 15 else 2
    previo = (hoy_d.year, hoy_d.month - 1, 2) if q_act == 1 and hoy_d.month > 1 else \
        (hoy_d.year - 1, 12, 2) if q_act == 1 else (hoy_d.year, hoy_d.month, 1)
    # Bruto y descuentos totales de cada una de las dos quincenas.
    nomina = []
    for i, (anio, mes, q) in enumerate((previo, (hoy_d.year, hoy_d.month, q_act))):
        _, filas = calcular_nomina(*periodo_quincena(anio, mes, q))
        nomina.append(("Quincena anterior" if i == 0 else "Quincena actual",
                       round(sum(f["bruto"] for f in filas), 2), round(sum(f["descuento"] for f in filas), 2)))
    # Porcentaje de entradas con retardo por turno, en lo que va del mes (sin hoy).
    turnos_de = {e["_id"]: e.get("turno") for e in empleados.find({"activo": True}, {"turno": 1})}
    total, tarde = defaultdict(int), defaultdict(int)
    for a in asistencias.find({"fecha": {"$gte": hoy_d.replace(day=1).isoformat(), "$lt": hoy_d.isoformat()}},
                              {"empleado_id": 1, "entrada": 1}):
        turno = turnos_de.get(a["empleado_id"])
        r = minutos_retardo(turno, a.get("entrada"))
        if turno in TURNOS and r != "fuera" and r is not None:
            total[turno] += 1
            tarde[turno] += r > 0
    # Regresa todo en el formato que usa el JavaScript de la gráfica.
    return {
        "nomina_labels": [n[0] for n in nomina], "nomina_bruto": [n[1] for n in nomina],
        "nomina_desc": [n[2] for n in nomina],
        "deptos_labels": [d["_id"] or "Sin departamento" for d in deptos], "deptos_valores": [d["n"] for d in deptos],
        "retardos_labels": list(TURNOS), "retardos_valores": [round(tarde[t] * 100 / total[t], 1) if total[t] else 0 for t in TURNOS],
    }


@app.route("/graficas-datos")
def graficas_json():
    # Entrega los datos de las gráficas en JSON; la página los pide en segundo plano.
    return jsonify(cacheado("graficas", graficas_datos))


@app.route("/")
def index():
    # Panel principal: cifras del día, distribución por turno y permisos pendientes.
    activos = empleados.count_documents({"activo": True})
    # Marcas de asistencia de hoy, unidas con el turno de cada empleado.
    marcas = asistencias.aggregate([
        {"$match": {"fecha": hoy()}},
        {"$lookup": {"from": "empleados", "localField": "empleado_id", "foreignField": "_id", "as": "emp"}},
        {"$unwind": "$emp"},
        {"$project": {"entrada": 1, "turno": "$emp.turno"}},
    ])
    # Cuenta a los presentes hoy y cuántos llegaron con retardo.
    presentes = con_retardo = 0
    for m in marcas:
        presentes += 1
        retardo = minutos_retardo(m.get("turno"), m.get("entrada"))
        con_retardo += isinstance(retardo, int) and retardo > 0
    # Las 6 solicitudes pendientes más antiguas, con el nombre del empleado.
    pendientes_lista = list(permisos.find({"estado": "Pendiente"}).sort("inicio", 1).limit(6))
    nombres = {e["_id"]: e["nombre"] for e in empleados.find(
        {"_id": {"$in": [p["empleado_id"] for p in pendientes_lista]}}, {"nombre": 1})}
    for p in pendientes_lista:
        p["nombre"] = nombres.get(p["empleado_id"], "(eliminado)")
    # Suma de salarios mensuales de los empleados activos.
    nomina = list(empleados.aggregate([
        {"$match": {"activo": True}},
        {"$group": {"_id": None, "total": {"$sum": "$salario_mensual"}}},
    ]))
    estados = {s: permisos.count_documents({"estado": s}) for s in ["Pendiente", "Aprobado", "Rechazado"]}
    return render_template("index.html", fecha=hoy(), activos=activos, presentes=presentes,
                           con_retardo=con_retardo, a_tiempo=presentes - con_retardo, estados=estados,
                           pendientes=estados["Pendiente"],
                           pendientes_lista=pendientes_lista,
                           turnos={t: empleados.count_documents({"activo": True, "turno": t}) for t in TURNOS},
                           sin_turno=empleados.count_documents({"activo": True, "turno": None}),
                           nomina=nomina[0]["total"] if nomina else 0)


# ---------- empleados ----------
@app.route("/empleados")
def lista_empleados():
    # Lista paginada de empleados con búsqueda por nombre, puesto o departamento.
    q = request.args.get("q", "").strip()
    filtro = {}
    if q:
        filtro = {"$or": [{"nombre": {"$regex": q, "$options": "i"}},
                          {"puesto": {"$regex": q, "$options": "i"}},
                          {"departamento": {"$regex": q, "$options": "i"}}]}
    total = empleados.count_documents(filtro)
    paginas = max(-(-total // PAGINA), 1)  # división redondeando hacia arriba
    pagina = min(max(request.args.get("pagina", 1, type=int), 1), paginas)
    lista = list(empleados.find(filtro).sort("_id", 1).skip((pagina - 1) * PAGINA).limit(PAGINA))
    return render_template("empleados.html", lista=lista, q=q, pagina=pagina, paginas=paginas, total=total)


@app.route("/empleados/nuevo", methods=["GET", "POST"])
def nuevo_empleado():
    # GET muestra el formulario vacío; POST valida y guarda el empleado nuevo.
    if request.method == "POST":
        doc = datos_empleado(request.form)
        if not doc["nombre"]:
            flash("El nombre es obligatorio.", "error")
            return render_template("empleado_form.html", e=doc, titulo="Nuevo empleado")
        error = error_identificacion(doc)
        if error:
            flash(error, "error")
            return render_template("empleado_form.html", e=doc, titulo="Nuevo empleado")
        doc["activo"] = True
        eid = empleados.insert_one(doc).inserted_id
        # Si se subió foto, se guarda y se agrega al documento del empleado.
        foto = guardar_foto(eid, request.files.get("foto"))
        if foto:
            empleados.update_one({"_id": eid}, {"$set": {"foto": foto}})
        flash("Empleado registrado.", "ok")
        return redirect(url_for("lista_empleados"))
    return render_template("empleado_form.html", e={"fecha_ingreso": hoy()}, titulo="Nuevo empleado")


@app.route("/empleados/<id>/editar", methods=["GET", "POST"])
def editar_empleado(id):
    # GET muestra el formulario con los datos actuales; POST guarda los cambios.
    e = empleados.find_one({"_id": oid(id)}) or abort(404)
    if request.method == "POST":
        datos = datos_empleado(request.form)
        error = error_identificacion(datos)
        if error:
            flash(error, "error")
            return render_template("empleado_form.html", e={**e, **datos}, titulo="Editar empleado")
        # Si no se sube foto nueva, se conserva la que ya tenía.
        datos["foto"] = guardar_foto(e["_id"], request.files.get("foto")) or e.get("foto")
        empleados.update_one({"_id": e["_id"]}, {"$set": datos})
        flash("Datos actualizados.", "ok")
        # Si vino desde la página de Turnos, regresa ahí en el turno que quedó asignado.
        if request.args.get("volver") == "turnos":
            return redirect(url_for("lista_turnos", turno=datos["turno"] or "Sin asignar"))
        return redirect(url_for("lista_empleados"))
    return render_template("empleado_form.html", e=e, titulo="Editar empleado")


@app.route("/empleados/<id>/estado", methods=["POST"])
def cambiar_estado(id):
    # Da de baja o reactiva al empleado (cambia el campo "activo").
    e = empleados.find_one({"_id": oid(id)}) or abort(404)
    empleados.update_one({"_id": e["_id"]}, {"$set": {"activo": not e.get("activo", True)}})
    flash("Estado actualizado.", "ok")
    return redirect(url_for("lista_empleados"))


@app.route("/empleados/<id>/quitar-turno", methods=["POST"])
def quitar_turno(id):
    # Deja al empleado sin turno asignado.
    empleados.update_one({"_id": oid(id)}, {"$set": {"turno": None}})
    flash("Turno quitado.", "ok")
    if request.args.get("volver") == "turnos":
        return redirect(url_for("lista_turnos", turno=request.args.get("turno", "Sin asignar")))
    return redirect(url_for("lista_empleados"))


@app.route("/empleados/<id>/eliminar", methods=["POST"])
def eliminar_empleado(id):
    # Borra al empleado y también sus asistencias y permisos.
    empleados.delete_one({"_id": oid(id)})
    asistencias.delete_many({"empleado_id": oid(id)})
    permisos.delete_many({"empleado_id": oid(id)})
    flash("Empleado eliminado.", "ok")
    return redirect(url_for("lista_empleados"))


# ---------- turnos ----------
@app.route("/turnos")
def lista_turnos():
    # Lista de empleados activos de un turno (o sin asignar), con conteos por turno.
    turno = request.args.get("turno", "Sin asignar")
    if turno not in TURNOS and turno != "Sin asignar":
        turno = "Sin asignar"
    filtro = {"activo": True, "turno": turno if turno in TURNOS else None}
    total = empleados.count_documents(filtro)
    paginas = max(-(-total // PAGINA), 1)
    pagina = min(max(request.args.get("pagina", 1, type=int), 1), paginas)
    lista = list(empleados.find(filtro).sort("_id", 1).skip((pagina - 1) * PAGINA).limit(PAGINA))
    conteos = {t: empleados.count_documents({"activo": True, "turno": t}) for t in TURNOS}
    sin_asignar = empleados.count_documents({"activo": True, "turno": None})
    return render_template("turnos.html", turno=turno, lista=lista, total=total, pagina=pagina,
                           paginas=paginas, conteos=conteos, sin_asignar=sin_asignar)


# ---------- asistencia ----------
@app.route("/asistencia")
def lista_asistencia():
    # Lista de empleados activos con su entrada, salida y retardo del día de hoy.
    q = request.args.get("q", "").strip()
    filtro = {"activo": True}
    if q:
        filtro["nombre"] = {"$regex": q, "$options": "i"}
    total = empleados.count_documents(filtro)
    paginas = max(-(-total // PAGINA), 1)
    pagina = min(max(request.args.get("pagina", 1, type=int), 1), paginas)
    activos = list(empleados.find(filtro).sort("_id", 1).skip((pagina - 1) * PAGINA).limit(PAGINA))
    ids = [e["_id"] for e in activos]
    # Registros de asistencia de hoy solo de los empleados de esta página.
    registros = {a["empleado_id"]: a for a in asistencias.find({"fecha": hoy(), "empleado_id": {"$in": ids}})}
    filas = []
    for e in activos:
        a = registros.get(e["_id"])
        filas.append({"e": e, "a": a, "retardo": minutos_retardo(e.get("turno"), a and a.get("entrada"))})
    return render_template("asistencia.html", filas=filas, fecha=hoy(), q=q,
                           pagina=pagina, paginas=paginas, total=total)


@app.route("/asistencia/<id>/entrada", methods=["POST"])
def marcar_entrada(id):
    # Registra la entrada de hoy, solo si todavía no existe un registro del día.
    eid = oid(id)
    if not asistencias.find_one({"empleado_id": eid, "fecha": hoy()}):
        asistencias.insert_one({"empleado_id": eid, "fecha": hoy(),
                                "entrada": ahora(), "salida": None})
    return redirect(url_for("lista_asistencia", q=request.args.get("q", ""), pagina=request.args.get("pagina", 1)))


@app.route("/asistencia/<id>/salida", methods=["POST"])
def marcar_salida(id):
    # Registra la salida de hoy en el registro que tiene entrada y aún no tiene salida.
    asistencias.update_one({"empleado_id": oid(id), "fecha": hoy(), "salida": None},
                           {"$set": {"salida": ahora()}})
    return redirect(url_for("lista_asistencia", q=request.args.get("q", ""), pagina=request.args.get("pagina", 1)))


# ---------- permisos y vacaciones ----------
def dias_entre(inicio, fin):
    # Cantidad de días de un rango de fechas, contando ambos extremos.
    return (date.fromisoformat(fin) - date.fromisoformat(inicio)).days + 1


def saldo_vacaciones(e):
    # Días ganados (12 por año de antigüedad), tomados (vacaciones aprobadas) y saldo.
    antiguedad = (date.today() - date.fromisoformat(e.get("fecha_ingreso") or hoy())).days // 365
    ganados = antiguedad * DIAS_VACACIONES_ANIO
    tomados = sum(dias_entre(p["inicio"], p["fin"]) for p in permisos.find(
        {"empleado_id": e["_id"], "tipo": "Vacaciones", "estado": "Aprobado"}, {"inicio": 1, "fin": 1}))
    return {"antiguedad": antiguedad, "ganados": ganados, "tomados": tomados, "saldo": ganados - tomados}


def error_saldo(eid, inicio, fin):
    # Mensaje de error si las vacaciones pedidas superan el saldo; None si alcanza.
    e = empleados.find_one({"_id": eid}, {"fecha_ingreso": 1})
    if not e:
        return None
    dias, saldo = dias_entre(inicio, fin), saldo_vacaciones(e)["saldo"]
    return f"Saldo insuficiente: la solicitud son {dias} días y el empleado tiene {saldo}." if dias > saldo else None


@app.route("/permisos", methods=["GET", "POST"])
def lista_permisos():
    # POST registra una solicitud (valida fechas y saldo); GET muestra buscador, saldo y solicitudes.
    if request.method == "POST":
        inicio, fin, tipo = request.form.get("inicio"), request.form.get("fin"), request.form.get("tipo", "Permiso")
        eid = oid(request.form.get("empleado_id"))
        # Primero revisa que las fechas sean válidas; si son vacaciones, también revisa el saldo.
        error = ("Revisa las fechas del permiso." if not (inicio and fin) or fin < inicio
                 else error_saldo(eid, inicio, fin) if tipo == "Vacaciones" else None)
        if error:
            flash(error, "error")
        else:
            permisos.insert_one({
                "empleado_id": eid, "tipo": tipo,
                "inicio": inicio, "fin": fin,
                "motivo": request.form.get("motivo", "").strip(),
                "estado": "Pendiente",  # toda solicitud nueva queda pendiente de aprobación
            })
            flash("Solicitud registrada.", "ok")
        return redirect(url_for("lista_permisos", q=request.args.get("q", ""), sel=request.form.get("empleado_id")))
    q = request.args.get("q", "").strip()
    # Resultados de búsqueda de empleados, cada uno con su saldo de vacaciones.
    resultados = []
    if q:
        resultados = [{"e": e, **saldo_vacaciones(e)} for e in
                      empleados.find({"activo": True, "nombre": {"$regex": re.escape(q), "$options": "i"}})
                      .sort("nombre", 1).limit(20)]
    # Empleado elegido para la nueva solicitud (si se eligió uno).
    elegido = None
    if request.args.get("sel"):
        e = empleados.find_one({"_id": oid(request.args.get("sel"))}) or abort(404)
        elegido = {"e": e, **saldo_vacaciones(e)}
    # Todas las solicitudes, con el nombre de cada empleado.
    solicitudes = list(permisos.find().sort("inicio", -1))
    nombres = {e["_id"]: e["nombre"] for e in empleados.find(
        {"_id": {"$in": [s["empleado_id"] for s in solicitudes]}}, {"nombre": 1})}
    for s in solicitudes:
        s["nombre"] = nombres.get(s["empleado_id"], "(eliminado)")
    return render_template("permisos.html", q=q, resultados=resultados, elegido=elegido, solicitudes=solicitudes)


@app.route("/permisos/<id>/<estado>", methods=["POST"])
def resolver_permiso(id, estado):
    # Aprueba o rechaza una solicitud. Una vacación aprobada no puede exceder el saldo.
    if estado not in ("Aprobado", "Rechazado"):
        abort(400)
    p = permisos.find_one({"_id": oid(id)}) or abort(404)
    error = error_saldo(p["empleado_id"], p["inicio"], p["fin"]) if estado == "Aprobado" and p["tipo"] == "Vacaciones" else None
    if error:
        flash(error, "error")
    else:
        permisos.update_one({"_id": p["_id"]}, {"$set": {"estado": estado}})
    return redirect(url_for("lista_permisos"))


# ---------- acceso ----------
@app.route("/login", methods=["GET", "POST"])
def login():
    # GET muestra la pantalla de inicio de sesión; POST revisa usuario y contraseña.
    if request.method == "POST":
        doc = usuarios.find_one({"username": request.form.get("usuario", "").strip().lower()})
        if doc and doc.get("activo", True) and check_password_hash(doc["password_hash"], request.form.get("password", "")):
            login_user(Usuario(doc))
            return redirect(url_for("index"))
        flash("Usuario o contraseña incorrectos.", "error")
    return render_template("login.html")


@app.route("/logout")
def logout():
    # Cierra la sesión y regresa a la pantalla de inicio de sesión.
    logout_user()
    flash("Sesión cerrada.", "ok")
    return redirect(url_for("login"))


@app.route("/cambiar-password", methods=["GET", "POST"])
def cambiar_password():
    # Permite cambiar la contraseña, pidiendo primero la actual.
    if request.method == "POST":
        doc = usuarios.find_one({"_id": ObjectId(current_user.id)})
        actual, nueva, repetir = (request.form.get(k, "") for k in ("actual", "nueva", "repetir"))
        if not check_password_hash(doc["password_hash"], actual):
            flash("La contraseña actual no es correcta.", "error")
        elif len(nueva) < 6:
            flash("La nueva contraseña debe tener al menos 6 caracteres.", "error")
        elif nueva != repetir:
            flash("Las contraseñas nuevas no coinciden.", "error")
        else:
            usuarios.update_one({"_id": doc["_id"]}, {"$set": {"password_hash": generate_password_hash(nueva)}})
            flash("Contraseña cambiada correctamente.", "ok")
            return redirect(url_for("index"))
    return render_template("cambiar_password.html")


# ---------- nómina ----------
def periodo_quincena(anio, mes, quincena):
    # Fechas de inicio y fin de una quincena: del 1 al 15, o del 16 al último día del mes.
    inicio = date(anio, mes, 1 if quincena == 1 else 16)
    fin = date(anio, mes, 15) if quincena == 1 else date(anio + (mes == 12), mes % 12 + 1, 1) - timedelta(days=1)
    return inicio.isoformat(), fin.isoformat()


def calcular_nomina(desde, hasta):
    # Calcula, para cada empleado activo, las faltas y el pago de la quincena.
    # Días con registro de asistencia (sin contar hoy, porque el día aún no termina).
    fechas = sorted(a["_id"] for a in asistencias.aggregate(
        [{"$match": {"fecha": {"$gte": desde, "$lte": min(hasta, (date.today() - timedelta(days=1)).isoformat())}}},
         {"$group": {"_id": "$fecha"}}]))
    # Fechas en que cada empleado sí asistió.
    asistidos = defaultdict(set)
    for a in asistencias.find({"fecha": {"$gte": desde, "$lte": hasta}}, {"empleado_id": 1, "fecha": 1}):
        asistidos[a["empleado_id"]].add(a["fecha"])
    # Días que cada empleado tiene cubiertos por un permiso aprobado (no cuentan como falta).
    cubiertos = defaultdict(set)
    for p in permisos.find({"estado": "Aprobado", "inicio": {"$lte": hasta}, "fin": {"$gte": desde}}):
        dia = max(date.fromisoformat(p["inicio"]), date.fromisoformat(desde))
        ultimo = min(date.fromisoformat(p["fin"]), date.fromisoformat(hasta))
        while dia <= ultimo:
            cubiertos[p["empleado_id"]].add(dia.isoformat())
            dia += timedelta(days=1)
    filas = []
    for e in empleados.find({"activo": True}, {"nombre": 1, "puesto": 1, "departamento": 1,
                                                "salario_mensual": 1, "fecha_ingreso": 1}).sort("_id", 1):
        # Falta: día con registro de la empresa, posterior a la fecha de ingreso, sin asistencia y sin permiso.
        faltas = sum(1 for d in fechas if d >= (e.get("fecha_ingreso") or "")
                     and d not in asistidos[e["_id"]] and d not in cubiertos[e["_id"]])
        salario = e.get("salario_mensual") or 0
        bruto = salario / 2                 # la quincena es la mitad del salario mensual
        descuento = salario / 30 * faltas   # cada falta descuenta un día de salario (÷ 30)
        filas.append({"e": e, "faltas": faltas, "bruto": bruto, "descuento": descuento, "neto": bruto - descuento})
    return fechas, filas


def datos_nomina(args):
    # Prepara los datos de la página de nómina a partir de los filtros (mes, quincena y búsqueda).
    hoy_d = date.today()
    try:
        anio, mes = map(int, args.get("mes", hoy_d.strftime("%Y-%m")).split("-"))
        date(anio, mes, 1)  # si el mes no es válido, esta línea lanza error
    except ValueError:
        anio, mes = hoy_d.year, hoy_d.month
    quincena = 2 if args.get("quincena") == "2" else 1
    desde, hasta = periodo_quincena(anio, mes, quincena)
    fechas, filas = calcular_nomina(desde, hasta)
    # Totales de toda la nómina (no se afectan por la búsqueda).
    totales = {"empleados": len(filas), "bruto": sum(f["bruto"] for f in filas),
               "descuentos": sum(f["descuento"] for f in filas), "neto": sum(f["neto"] for f in filas)}
    q = args.get("q", "").strip().lower()
    visibles = [f for f in filas if q in f["e"]["nombre"].lower()]
    return {"mes": f"{anio:04d}-{mes:02d}", "quincena": quincena, "desde": desde, "hasta": hasta,
            "dias": len(fechas), "totales": totales, "visibles": visibles}


@app.route("/nomina")
def lista_nomina():
    # Página de nómina, con paginación sobre los resultados visibles.
    d = datos_nomina(request.args)
    total = len(d["visibles"])
    paginas = max(-(-total // PAGINA), 1)
    pagina = min(max(request.args.get("pagina", 1, type=int), 1), paginas)
    filas = d["visibles"][(pagina - 1) * PAGINA: pagina * PAGINA]
    return render_template("nomina.html", d=d, filas=filas, q=request.args.get("q", ""),
                           total=total, pagina=pagina, paginas=paginas)


# ---------- comando de terminal ----------
def crear_dueno():
    # Crea o cambia la contraseña del usuario dueño desde la terminal (python app.py crear-dueno).
    import getpass  # se importa aquí porque solo se usa en este comando
    usuario = input("Usuario del dueño: ").strip().lower()
    password = getpass.getpass("Contraseña (mínimo 6 caracteres): ")  # no se muestra al escribir
    if not usuario or len(password) < 6:
        print("Usuario vacío o contraseña muy corta. No se creó nada.")
        return
    usuarios.update_one({"username": usuario}, {"$set": {"password_hash": generate_password_hash(password),
                                                         "rol": "dueño", "activo": True}}, upsert=True)
    print(f"Dueño '{usuario}' listo.")


# Punto de entrada: si se ejecuta "python app.py crear-dueno" crea el dueño; si no, arranca el servidor.
if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "crear-dueno":
        crear_dueno()
        sys.exit()
    # Servidor de desarrollo en el puerto 5001, sin recarga automática.
    app.run(debug=True, use_reloader=False, port=5001)
