# RRHH Micro — Administración de recursos humanos para microempresas

Aplicación web (Flask + MongoDB Atlas) para administrar empleados, turnos, asistencia, permisos y vacaciones, nómina quincenal y reportes.

## Funciones
- **Empleados:** alta, edición, baja, eliminación, búsqueda y paginación. Campos: RFC, NSS, foto, turno y necesidades.
- **Turnos:** Mañana, Tarde y Noche. Sugerencia de turno según las necesidades del empleado.
- **Asistencia:** entrada y salida del día, retardos (con tolerancia de 10 minutos) y reporte por rango de fechas en CSV.
- **Permisos y vacaciones:** solicitudes con saldo de vacaciones (12 días por año de antigüedad) y aprobación.
- **Nómina quincenal:** pago de la quincena menos descuento por faltas (salario diario = salario mensual ÷ 30), con exportación a CSV.
- **Panel:** resumen de asistencia, turnos y permisos con gráficas.
- **Inicio de sesión:** solo para el dueño.

## 1. MongoDB Atlas (una sola vez)
1. Crea cuenta en https://www.mongodb.com/atlas y un clúster gratuito (M0).
2. *Database Access* → crea un usuario con contraseña.
3. *Network Access* → agrega tu IP. Para publicar en Render, agrega `0.0.0.0/0` solo mientras pruebas.
4. *Connect → Drivers* → copia la cadena de conexión.

## 2. Ejecutar en tu computadora
```powershell
python -m venv .venv
.venv\Scripts\activate          # Mac/Linux: source .venv/bin/activate
pip install -r requirements.txt
copy .env.example .env          # Mac/Linux: cp .env.example .env
# edita .env: pega tu MONGODB_URI y cambia SECRET_KEY
python app.py
```
Abre http://127.0.0.1:5000

**Crear el usuario dueño** (una sola vez, con el entorno activado):
```powershell
python app.py crear-dueno
```
El comando pide el usuario y la contraseña sin mostrarlos en pantalla.

## 3. Publicar en Render
1. Sube el proyecto a GitHub (el `.env` no se sube, está en `.gitignore`).
2. En https://render.com crea un **Web Service** desde el repositorio.
3. Configura:
   - **Build command:** `pip install -r requirements.txt`
   - **Start command:** `waitress-serve --port=$PORT app:app`
4. En *Environment* agrega las variables: `MONGODB_URI`, `RRHH_DB` y `SECRET_KEY` (una clave larga y aleatoria).
5. Cuando el servicio esté activo, abre la consola de Render y ejecuta `python app.py crear-dueno`.

**Importante:** las fotos de empleados se guardan en el disco del servidor. Render borra ese disco al volver a desplegar, así que para producción conviene guardarlas en un servicio externo (por ejemplo, Cloudinary o S3).

## 4. Ideas para seguir mejorando
- Reporte de asistencia en Excel (.xlsx) además de CSV.
- Gráficas por mes en el panel.
- Descuentos y bonos configurables en la nómina.
- Cuentas de empleado para ver su propio saldo y pedir permisos.

## Estructura
- `db.py` conexión · `app.py` rutas y lógica · `templates/` vistas HTML · `static/style.css` estilos · `static/fotos/` fotos de empleados
