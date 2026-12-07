"""Sistema básico de RRHH para microempresas.
Módulos: empleados, asistencia y permisos/vacaciones.
Ejecutar:  python app.py   ->  http://127.0.0.1:5000
"""
import csv
import io
import os
import re
from collections import defaultdict
from datetime import datetime, date, timedelta

from bson import ObjectId
from bson.errors import InvalidId
import sys
from flask import Flask, Response, render_template, request, redirect, url_for, flash, abort
from flask_login import LoginManager, UserMixin, login_user, logout_user, current_user
from werkzeug.security import generate_password_hash, check_password_hash

try:
    from .db import get_db      # ejecución como módulo: python -m rrhh_micro.app
except ImportError:
    from db import get_db       # ejecución directa: python app.py

app = Flask(__name__)
app.secret_key = os.getenv("SECRET_KEY", "cambia-esta-clave")
app.config["MAX_CONTENT_LENGTH"] = 2 * 1024 * 1024
FOTOS_DIR = os.path.join(app.root_path, "static", "fotos")
EXTENSIONES_FOTO = {"png", "jpg", "jpeg", "webp"}
RFC_RE = re.compile(r"^[A-ZÑ&]{3,4}\d{6}[A-Z0-9]{3}$")
os.makedirs(FOTOS_DIR, exist_ok=True)
db = get_db()

empleados = db["empleados"]
asistencias = db["asistencias"]
permisos = db["permisos"]
usuarios = db["usuarios"]
usuarios.create_index("username", unique=True)
login_manager = LoginManager(app)
login_manager.login_view = "login"
login_manager.login_message = "Inicia sesión para continuar."
login_manager.login_message_category = "error"
ENDPOINTS_PUBLICOS = {"login", "static"}
empleados.create_index("nombre")
empleados.create_index("turno")
asistencias.create_index([("fecha", 1), ("empleado_id", 1)])
PAGINA = 50
TOLERANCIA_MIN = 10
DIAS_VACACIONES_ANIO = 12
TURNOS = {"Mañana": "06:00 - 14:00", "Tarde": "14:00 - 22:00", "Noche": "22:00 - 06:00"}
NECESIDADES = {
    "estudia_manana": ("Estudia en la mañana", ["Tarde", "Noche"]),
    "estudia_tarde": ("Estudia en la tarde", ["Mañana", "Noche"]),
    "cuida_familia": ("Cuida hijos o familiares", ["Mañana", "Tarde"]),
    "sin_noche": ("No puede trabajar de noche", ["Mañana", "Tarde"]),
    "prefiere_noche": ("Prefiere turno nocturno", ["Noche"]),
}


# ---------- utilidades ----------
def oid(valor):
    try:
        return ObjectId(valor)
    except (InvalidId, TypeError):
        abort(404)


def hoy():
    return date.today().isoformat()


def ahora():
    return datetime.now().strftime("%H:%M")


def minutos_retardo(turno, entrada):
    """None si no aplica (sin turno o sin entrada); 0 si llegó a tiempo; si no, minutos tarde."""
    if turno not in TURNOS or not entrada:
        return None
    minutos = lambda hora: int(hora[:2]) * 60 + int(hora[3:5])
    diferencia = (minutos(entrada) - minutos(TURNOS[turno].split(" - ")[0]) + 720) % 1440 - 720
    return diferencia if diferencia > TOLERANCIA_MIN else 0


def sugerir_turno(necesidades):
    """Turno que cumple más necesidades del empleado; None si no tiene ninguna."""
    validas = [n for n in necesidades or [] if n in NECESIDADES]
    if not validas:
        return None
    puntos = {t: sum(t in NECESIDADES[n][1] for n in validas) for t in TURNOS}
    return max(TURNOS, key=lambda t: puntos[t])


def explicar_turno(turno, necesidades):
    cumple = [NECESIDADES[n][0] for n in necesidades or [] if n in NECESIDADES and turno in NECESIDADES[n][1]]
    no_cumple = [NECESIDADES[n][0] for n in necesidades or [] if n in NECESIDADES and turno not in NECESIDADES[n][1]]
    return cumple, no_cumple


app.jinja_env.globals.update(TURNOS=TURNOS, NECESIDADES=NECESIDADES, sugerir_turno=sugerir_turno,
                             explicar_turno=explicar_turno)


def datos_empleado(form):
    """Convierte el formulario en un documento de MongoDB.
    Si tu microempresa necesita más campos (RFC, NSS, turno...), agrégalos aquí."""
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
        "fecha_ingreso": form.get("fecha_ingreso") or hoy(),
        "turno": turno if turno in TURNOS else None,
        "necesidades": [n for n in form.getlist("necesidades") if n in NECESIDADES],
        "rfc": form.get("rfc", "").strip().upper(),
        "nss": form.get("nss", "").strip(),
    }


def error_identificacion(datos):
    if datos["rfc"] and not RFC_RE.match(datos["rfc"]):
        return "El RFC no tiene un formato válido (ejemplo: XAXX010101000)."
    if datos["nss"] and not (datos["nss"].isdigit() and len(datos["nss"]) == 11):
        return "El NSS debe tener 11 dígitos."
    return None


def guardar_foto(eid, archivo):
    if not archivo or not archivo.filename or "." not in archivo.filename:
        return None
    ext = archivo.filename.rsplit(".", 1)[1].lower()
    if ext not in EXTENSIONES_FOTO:
        return None
    nombre = f"{eid}.{ext}"
    archivo.save(os.path.join(FOTOS_DIR, nombre))
    return nombre


class Usuario(UserMixin):
    def __init__(self, doc):
        self.doc = doc
        self.id = str(doc["_id"])
        self.nombre = doc["username"]
        self.rol = doc["rol"]
        self.empleado_id = doc.get("empleado_id")
        self._activo = doc.get("activo", True)

    @property
    def is_active(self):
        return self._activo


@login_manager.user_loader
def cargar_usuario(uid):
    doc = usuarios.find_one({"_id": ObjectId(uid)})
    return Usuario(doc) if doc else None


@app.before_request
def control_de_acceso():
    if request.endpoint is None or request.endpoint in ENDPOINTS_PUBLICOS:
        return None
    if not current_user.is_authenticated:
        return login_manager.unauthorized()
    return None


# ---------- dashboard ----------
@app.route("/")
def index():
    activos = empleados.count_documents({"activo": True})
    marcas = asistencias.aggregate([
        {"$match": {"fecha": hoy()}},
        {"$lookup": {"from": "empleados", "localField": "empleado_id", "foreignField": "_id", "as": "emp"}},
        {"$unwind": "$emp"},
        {"$project": {"entrada": 1, "turno": "$emp.turno"}},
    ])
    presentes = con_retardo = 0
    for m in marcas:
        presentes += 1
        con_retardo += bool(minutos_retardo(m.get("turno"), m.get("entrada")))
    pendientes_lista = list(permisos.find({"estado": "Pendiente"}).sort("inicio", 1).limit(6))
    nombres = {e["_id"]: e["nombre"] for e in empleados.find(
        {"_id": {"$in": [p["empleado_id"] for p in pendientes_lista]}}, {"nombre": 1})}
    for p in pendientes_lista:
        p["nombre"] = nombres.get(p["empleado_id"], "(eliminado)")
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
    q = request.args.get("q", "").strip()
    filtro = {}
    if q:
        filtro = {"$or": [{"nombre": {"$regex": q, "$options": "i"}},
                          {"puesto": {"$regex": q, "$options": "i"}},
                          {"departamento": {"$regex": q, "$options": "i"}}]}
    total = empleados.count_documents(filtro)
    paginas = max(-(-total // PAGINA), 1)
    pagina = min(max(request.args.get("pagina", 1, type=int), 1), paginas)
    lista = list(empleados.find(filtro).sort("_id", 1).skip((pagina - 1) * PAGINA).limit(PAGINA))
    return render_template("empleados.html", lista=lista, q=q, pagina=pagina, paginas=paginas, total=total)


@app.route("/empleados/nuevo", methods=["GET", "POST"])
def nuevo_empleado():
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
        foto = guardar_foto(eid, request.files.get("foto"))
        if foto:
            empleados.update_one({"_id": eid}, {"$set": {"foto": foto}})
        flash("Empleado registrado.", "ok")
        return redirect(url_for("lista_empleados"))
    return render_template("empleado_form.html", e={"fecha_ingreso": hoy()}, titulo="Nuevo empleado")


@app.route("/empleados/<id>/editar", methods=["GET", "POST"])
def editar_empleado(id):
    e = empleados.find_one({"_id": oid(id)}) or abort(404)
    if request.method == "POST":
        datos = datos_empleado(request.form)
        error = error_identificacion(datos)
        if error:
            flash(error, "error")
            return render_template("empleado_form.html", e={**e, **datos}, titulo="Editar empleado")
        datos["foto"] = guardar_foto(e["_id"], request.files.get("foto")) or e.get("foto")
        empleados.update_one({"_id": e["_id"]}, {"$set": datos})
        flash("Datos actualizados.", "ok")
        if request.args.get("volver") == "turnos":
            return redirect(url_for("lista_turnos", turno=datos["turno"] or "Sin asignar"))
        return redirect(url_for("lista_empleados"))
    return render_template("empleado_form.html", e=e, titulo="Editar empleado")


@app.route("/empleados/<id>/estado", methods=["POST"])
def cambiar_estado(id):
    e = empleados.find_one({"_id": oid(id)}) or abort(404)
    empleados.update_one({"_id": e["_id"]}, {"$set": {"activo": not e.get("activo", True)}})
    flash("Estado actualizado.", "ok")
    return redirect(url_for("lista_empleados"))


@app.route("/empleados/<id>/quitar-turno", methods=["POST"])
def quitar_turno(id):
    empleados.update_one({"_id": oid(id)}, {"$set": {"turno": None}})
    flash("Turno quitado.", "ok")
    if request.args.get("volver") == "turnos":
        return redirect(url_for("lista_turnos", turno=request.args.get("turno", "Sin asignar")))
    return redirect(url_for("lista_empleados"))


@app.route("/empleados/<id>/eliminar", methods=["POST"])
def eliminar_empleado(id):
    empleados.delete_one({"_id": oid(id)})
    asistencias.delete_many({"empleado_id": oid(id)})
    permisos.delete_many({"empleado_id": oid(id)})
    flash("Empleado eliminado.", "ok")
    return redirect(url_for("lista_empleados"))


# ---------- turnos ----------
@app.route("/turnos")
def lista_turnos():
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
    q = request.args.get("q", "").strip()
    filtro = {"activo": True}
    if q:
        filtro["nombre"] = {"$regex": q, "$options": "i"}
    total = empleados.count_documents(filtro)
    paginas = max(-(-total // PAGINA), 1)
    pagina = min(max(request.args.get("pagina", 1, type=int), 1), paginas)
    activos = list(empleados.find(filtro).sort("_id", 1).skip((pagina - 1) * PAGINA).limit(PAGINA))
    ids = [e["_id"] for e in activos]
    registros = {a["empleado_id"]: a for a in asistencias.find({"fecha": hoy(), "empleado_id": {"$in": ids}})}
    filas = []
    for e in activos:
        a = registros.get(e["_id"])
        filas.append({"e": e, "a": a, "retardo": minutos_retardo(e.get("turno"), a and a.get("entrada"))})
    return render_template("asistencia.html", filas=filas, fecha=hoy(), q=q,
                           pagina=pagina, paginas=paginas, total=total)


@app.route("/asistencia/reporte")
def reporte_asistencia():
    desde, hasta = request.args.get("desde", ""), request.args.get("hasta", "")
    if not (desde and hasta) or hasta < desde:
        flash("Revisa las fechas del reporte.", "error")
        return redirect(url_for("lista_asistencia"))
    pipeline = [
        {"$match": {"fecha": {"$gte": desde, "$lte": hasta}}},
        {"$lookup": {"from": "empleados", "localField": "empleado_id", "foreignField": "_id", "as": "emp"}},
        {"$unwind": "$emp"},
        {"$sort": {"fecha": 1, "emp.nombre": 1}},
    ]

    def generar():
        buf = io.StringIO()
        escritor = csv.writer(buf, delimiter=";")
        escritor.writerow(["Fecha", "Empleado", "Departamento", "Turno", "Entrada", "Salida", "Retardo (min)"])
        yield "\ufeff" + buf.getvalue()
        buf.seek(0)
        buf.truncate()
        for a in asistencias.aggregate(pipeline, allowDiskUse=True):
            emp = a["emp"]
            retardo = minutos_retardo(emp.get("turno"), a.get("entrada"))
            escritor.writerow([a["fecha"], emp["nombre"], emp.get("departamento", ""), emp.get("turno") or "",
                               a.get("entrada") or "", a.get("salida") or "", "" if retardo is None else retardo])
            yield buf.getvalue()
            buf.seek(0)
            buf.truncate()

    return Response(generar(), mimetype="text/csv",
                    headers={"Content-Disposition": f"attachment; filename=asistencia_{desde}_{hasta}.csv"})


@app.route("/asistencia/<id>/entrada", methods=["POST"])
def marcar_entrada(id):
    eid = oid(id)
    if not asistencias.find_one({"empleado_id": eid, "fecha": hoy()}):
        asistencias.insert_one({"empleado_id": eid, "fecha": hoy(),
                                "entrada": ahora(), "salida": None})
    return redirect(url_for("lista_asistencia", q=request.args.get("q", ""), pagina=request.args.get("pagina", 1)))


@app.route("/asistencia/<id>/salida", methods=["POST"])
def marcar_salida(id):
    asistencias.update_one({"empleado_id": oid(id), "fecha": hoy(), "salida": None},
                           {"$set": {"salida": ahora()}})
    return redirect(url_for("lista_asistencia", q=request.args.get("q", ""), pagina=request.args.get("pagina", 1)))


# ---------- permisos y vacaciones ----------
def dias_entre(inicio, fin):
    return (date.fromisoformat(fin) - date.fromisoformat(inicio)).days + 1


def saldo_vacaciones(e):
    antiguedad = (date.today() - date.fromisoformat(e.get("fecha_ingreso") or hoy())).days // 365
    ganados = antiguedad * DIAS_VACACIONES_ANIO
    tomados = sum(dias_entre(p["inicio"], p["fin"]) for p in permisos.find(
        {"empleado_id": e["_id"], "tipo": "Vacaciones", "estado": "Aprobado"}, {"inicio": 1, "fin": 1}))
    return {"antiguedad": antiguedad, "ganados": ganados, "tomados": tomados, "saldo": ganados - tomados}


def error_saldo(eid, inicio, fin):
    e = empleados.find_one({"_id": eid}, {"fecha_ingreso": 1})
    if not e:
        return None
    dias, saldo = dias_entre(inicio, fin), saldo_vacaciones(e)["saldo"]
    return f"Saldo insuficiente: la solicitud son {dias} días y el empleado tiene {saldo}." if dias > saldo else None


@app.route("/permisos", methods=["GET", "POST"])
def lista_permisos():
    if request.method == "POST":
        inicio, fin, tipo = request.form.get("inicio"), request.form.get("fin"), request.form.get("tipo", "Permiso")
        eid = oid(request.form.get("empleado_id"))
        error = ("Revisa las fechas del permiso." if not (inicio and fin) or fin < inicio
                 else error_saldo(eid, inicio, fin) if tipo == "Vacaciones" else None)
        if error:
            flash(error, "error")
        else:
            permisos.insert_one({
                "empleado_id": eid, "tipo": tipo,
                "inicio": inicio, "fin": fin,
                "motivo": request.form.get("motivo", "").strip(),
                "estado": "Pendiente",
            })
            flash("Solicitud registrada.", "ok")
        return redirect(url_for("lista_permisos", q=request.args.get("q", ""), sel=request.form.get("empleado_id")))
    q = request.args.get("q", "").strip()
    resultados = []
    if q:
        resultados = [{"e": e, **saldo_vacaciones(e)} for e in
                      empleados.find({"activo": True, "nombre": {"$regex": re.escape(q), "$options": "i"}})
                      .sort("nombre", 1).limit(20)]
    elegido = None
    if request.args.get("sel"):
        e = empleados.find_one({"_id": oid(request.args.get("sel"))}) or abort(404)
        elegido = {"e": e, **saldo_vacaciones(e)}
    solicitudes = list(permisos.find().sort("inicio", -1))
    nombres = {e["_id"]: e["nombre"] for e in empleados.find(
        {"_id": {"$in": [s["empleado_id"] for s in solicitudes]}}, {"nombre": 1})}
    for s in solicitudes:
        s["nombre"] = nombres.get(s["empleado_id"], "(eliminado)")
    return render_template("permisos.html", q=q, resultados=resultados, elegido=elegido, solicitudes=solicitudes)


@app.route("/permisos/<id>/<estado>", methods=["POST"])
def resolver_permiso(id, estado):
    if estado not in ("Aprobado", "Rechazado"):
        abort(400)
    p = permisos.find_one({"_id": oid(id)}) or abort(404)
    error = error_saldo(p["empleado_id"], p["inicio"], p["fin"]) if estado == "Aprobado" and p["tipo"] == "Vacaciones" else None
    if error:
        flash(error, "error")
    else:
        permisos.update_one({"_id": p["_id"]}, {"$set": {"estado": estado}})
    return redirect(url_for("lista_permisos"))


# ---------- acceso y mi cuenta ----------
@app.route("/login", methods=["GET", "POST"])
def login():
    if request.method == "POST":
        doc = usuarios.find_one({"username": request.form.get("usuario", "").strip().lower()})
        if doc and doc.get("activo", True) and check_password_hash(doc["password_hash"], request.form.get("password", "")):
            login_user(Usuario(doc))
            return redirect(url_for("index"))
        flash("Usuario o contraseña incorrectos.", "error")
    return render_template("login.html")


@app.route("/logout")
def logout():
    logout_user()
    flash("Sesión cerrada.", "ok")
    return redirect(url_for("login"))


# ---------- nómina ----------
def periodo_quincena(anio, mes, quincena):
    inicio = date(anio, mes, 1 if quincena == 1 else 16)
    fin = date(anio, mes, 15) if quincena == 1 else date(anio + (mes == 12), mes % 12 + 1, 1) - timedelta(days=1)
    return inicio.isoformat(), fin.isoformat()


def calcular_nomina(desde, hasta):
    fechas = sorted(a["_id"] for a in asistencias.aggregate(
        [{"$match": {"fecha": {"$gte": desde, "$lte": hasta}}}, {"$group": {"_id": "$fecha"}}]))
    asistidos = defaultdict(set)
    for a in asistencias.find({"fecha": {"$gte": desde, "$lte": hasta}}, {"empleado_id": 1, "fecha": 1}):
        asistidos[a["empleado_id"]].add(a["fecha"])
    cubiertos = defaultdict(set)
    for p in permisos.find({"estado": "Aprobado", "inicio": {"$lte": hasta}, "fin": {"$gte": desde}}):
        dia = max(date.fromisoformat(p["inicio"]), date.fromisoformat(desde))
        ultimo = min(date.fromisoformat(p["fin"]), date.fromisoformat(hasta))
        while dia <= ultimo:
            cubiertos[p["empleado_id"]].add(dia.isoformat())
            dia += timedelta(days=1)
    filas = []
    for e in empleados.find({"activo": True}, {"nombre": 1, "puesto": 1, "departamento": 1,
                                                "salario_mensual": 1, "fecha_ingreso": 1}):
        faltas = sum(1 for d in fechas if d >= (e.get("fecha_ingreso") or "")
                     and d not in asistidos[e["_id"]] and d not in cubiertos[e["_id"]])
        salario = e.get("salario_mensual") or 0
        bruto = salario / 2
        descuento = salario / 30 * faltas
        filas.append({"e": e, "faltas": faltas, "bruto": bruto, "descuento": descuento, "neto": bruto - descuento})
    return fechas, filas


def datos_nomina(args):
    hoy_d = date.today()
    try:
        anio, mes = map(int, args.get("mes", hoy_d.strftime("%Y-%m")).split("-"))
        date(anio, mes, 1)
    except ValueError:
        anio, mes = hoy_d.year, hoy_d.month
    quincena = 2 if args.get("quincena") == "2" else 1
    desde, hasta = periodo_quincena(anio, mes, quincena)
    fechas, filas = calcular_nomina(desde, hasta)
    totales = {"empleados": len(filas), "bruto": sum(f["bruto"] for f in filas),
               "descuentos": sum(f["descuento"] for f in filas), "neto": sum(f["neto"] for f in filas)}
    q = args.get("q", "").strip().lower()
    visibles = sorted((f for f in filas if q in f["e"]["nombre"].lower()), key=lambda f: f["e"]["nombre"])
    return {"mes": f"{anio:04d}-{mes:02d}", "quincena": quincena, "desde": desde, "hasta": hasta,
            "dias": len(fechas), "totales": totales, "visibles": visibles}


@app.route("/nomina")
def lista_nomina():
    d = datos_nomina(request.args)
    total = len(d["visibles"])
    paginas = max(-(-total // PAGINA), 1)
    pagina = min(max(request.args.get("pagina", 1, type=int), 1), paginas)
    filas = d["visibles"][(pagina - 1) * PAGINA: pagina * PAGINA]
    return render_template("nomina.html", d=d, filas=filas, q=request.args.get("q", ""),
                           total=total, pagina=pagina, paginas=paginas)


@app.route("/nomina/exportar")
def exportar_nomina():
    d = datos_nomina(request.args)
    buf = io.StringIO()
    escritor = csv.writer(buf, delimiter=";")
    escritor.writerow(["Empleado", "Puesto", "Departamento", "Salario mensual", "Pago quincenal", "Faltas",
                       "Descuento", "Neto a pagar"])
    for f in d["visibles"]:
        e = f["e"]
        escritor.writerow([e["nombre"], e.get("puesto", ""), e.get("departamento", ""), e.get("salario_mensual", 0),
                           round(f["bruto"], 2), f["faltas"], round(f["descuento"], 2), round(f["neto"], 2)])
    return Response("\ufeff" + buf.getvalue(), mimetype="text/csv",
                    headers={"Content-Disposition": f"attachment; filename=nomina_{d['mes']}_q{d['quincena']}.csv"})


def crear_dueno():
    import getpass
    usuario = input("Usuario del dueño: ").strip().lower()
    password = getpass.getpass("Contraseña (mínimo 6 caracteres): ")
    if not usuario or len(password) < 6:
        print("Usuario vacío o contraseña muy corta. No se creó nada.")
        return
    usuarios.update_one({"username": usuario}, {"$set": {"password_hash": generate_password_hash(password),
                                                         "rol": "dueño", "activo": True}}, upsert=True)
    print(f"Dueño '{usuario}' listo.")


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "crear-dueno":
        crear_dueno()
        sys.exit()
    app.run(debug=True, use_reloader=False, port=5001)
