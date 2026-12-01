import os
import smtplib
import sqlite3
import threading
import traceback
from email.message import EmailMessage
from datetime import datetime, timedelta
from functools import wraps
from flask import (
    Flask, render_template, request, redirect,
    url_for, session, flash, g, jsonify
)
from werkzeug.security import generate_password_hash, check_password_hash

app = Flask(__name__)
app.secret_key = os.environ.get("SECRET_KEY") or os.urandom(32)

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DATABASE = os.environ.get("DATABASE_PATH", os.path.join(BASE_DIR, "licencias.db"))
LOGS_DIR = os.environ.get("LOGS_DIR", os.path.join(BASE_DIR, "logs"))
ERROR_LOG_FILE = os.path.join(LOGS_DIR, "errores.log")

# Reglas de exclusión mutua por username (en ambos sentidos)
ANTICIPACION_MINIMA_HORAS = 48

INCOMPATIBILIDADES_PAREJAS = {
    "usuario1": ["usuario2"],
    "usuario2": ["usuario1"],
    "usuario3": ["usuario4"],
    "usuario4": ["usuario3"],
}


def registrar_error(exc):
    try:
        os.makedirs(LOGS_DIR, exist_ok=True)
        with open(ERROR_LOG_FILE, "a", encoding="utf-8") as f:
            f.write(f"\n=== [{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}] ===\n")
            f.write(traceback.format_exc())
    except Exception:
        pass


# ==========================================
# NOTIFICACIONES POR CORREO
# ==========================================
SMTP_HOST = os.environ.get("SMTP_HOST", "")
SMTP_PORT = int(os.environ.get("SMTP_PORT", "25"))
SMTP_USER = os.environ.get("SMTP_USER", "")
SMTP_PASSWORD = os.environ.get("SMTP_PASSWORD", "")
SMTP_SECURITY = os.environ.get("SMTP_SECURITY", "none").lower()  # none | starttls | ssl
SMTP_FROM = os.environ.get("SMTP_FROM", "licencias@example.invalid")
NOTIFY_TO = [d.strip() for d in os.environ.get("NOTIFY_TO", "admin@example.invalid").split(",") if d.strip()]


def registrar_log(mensaje):
    try:
        os.makedirs(LOGS_DIR, exist_ok=True)
        with open(os.path.join(LOGS_DIR, "correo.log"), "a", encoding="utf-8") as f:
            f.write(f"[{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}] {mensaje}\n")
    except Exception:
        pass


def _enviar_correo(asunto, cuerpo):
    if not SMTP_HOST or not NOTIFY_TO:
        registrar_log(f"SMTP no configurado, no se envió: {asunto}")
        return
    msg = EmailMessage()
    msg["Subject"] = asunto
    msg["From"] = SMTP_FROM
    msg["To"] = ", ".join(NOTIFY_TO)
    msg.set_content(cuerpo)
    try:
        if SMTP_SECURITY == "ssl":
            server = smtplib.SMTP_SSL(SMTP_HOST, SMTP_PORT, timeout=20)
        else:
            server = smtplib.SMTP(SMTP_HOST, SMTP_PORT, timeout=20)
            if SMTP_SECURITY == "starttls":
                server.starttls()
        with server:
            if SMTP_USER:
                server.login(SMTP_USER, SMTP_PASSWORD)
            server.send_message(msg)
        registrar_log(f"Enviado a {msg['To']}: {asunto}")
    except Exception as exc:
        registrar_log(f"ERROR enviando '{asunto}': {exc!r}")


def notificar_correo(asunto, cuerpo):
    """Envía en segundo plano para no demorar ni romper la solicitud."""
    threading.Thread(target=_enviar_correo, args=(asunto, cuerpo), daemon=True).start()


@app.errorhandler(500)
def error_interno(e):
    registrar_error(e)
    return (
        "<h3>Error Interno del Servidor</h3>"
        "<p>Se registró el detalle en <code>logs\\errores.log</code>.</p>"
        f"<p><a href='{url_for('panel')}'>Volver al panel</a></p>",
        500,
    )


TIPOS_LICENCIA = {
    "LICENCIA ANUAL":       {"color": "#198754", "bg": "#d1e7dd", "text": "#0f5132", "controla_saldo": True,  "default_dias": 20},
    "POR ESTUDIO":          {"color": "#6f42c1", "bg": "#e2d9f3", "text": "#432874", "controla_saldo": True,  "default_dias": 0},
    "P.ENFERMO":            {"color": "#dc3545", "bg": "#f8d7da", "text": "#842029", "controla_saldo": True,  "default_dias": 0},
    "COMPENSADO":           {"color": "#fd7e14", "bg": "#ffe5d0", "text": "#984c0c", "controla_saldo": True,  "default_dias": 0},
    "LICENCIA AL EXTERIOR": {"color": "#0d6efd", "bg": "#cfe2ff", "text": "#084298", "controla_saldo": True,  "default_dias": 0},
    "CUMPLEAÑOS":           {"color": "#0dcaf0", "bg": "#cff4fc", "text": "#055160", "controla_saldo": False, "default_dias": 0},
    "POR FALLECIMIENTO":    {"color": "#495057", "bg": "#e2e3e5", "text": "#212529", "controla_saldo": False, "default_dias": 0},
    "TELETRABAJO":          {"color": "#20c997", "bg": "#d2f4ea", "text": "#0a3622", "controla_saldo": False, "default_dias": 0},
}

TIPOS_SOLICITABLES = list(TIPOS_LICENCIA.keys())
TIPOS_CON_SALDO = [k for k, v in TIPOS_LICENCIA.items() if v["controla_saldo"]]


# ==========================================
# CICLO ANUAL (1 DIC A 30 NOV)
# ==========================================
def obtener_anio_militar(fecha_str=None):
    if fecha_str:
        d = datetime.strptime(fecha_str, "%Y-%m-%d").date()
    else:
        d = datetime.now().date()

    if d.month == 12:
        inicio_anio = d.year
    else:
        inicio_anio = d.year - 1
    return f"{inicio_anio}-{inicio_anio + 1}"


def anios_militares_disponibles():
    actual = obtener_anio_militar()
    ini = int(actual.split("-")[0])
    return [f"{y}-{y + 1}" for y in range(ini - 1, ini + 3)]


def asegurar_saldos_usuario_anio(db, usuario_id, anio_militar):
    for tipo in TIPOS_CON_SALDO:
        default_d = TIPOS_LICENCIA[tipo]["default_dias"]
        db.execute("""
            INSERT OR IGNORE INTO saldos_licencia (usuario_id, anio_militar, tipo_licencia, dias_asignados, dias_usados)
            VALUES (?, ?, ?, ?, 0)
        """, (usuario_id, anio_militar, tipo, default_d))


def obtener_saldo_tipo(db, usuario_id, anio_militar, tipo):
    asegurar_saldos_usuario_anio(db, usuario_id, anio_militar)
    row = db.execute("""
        SELECT dias_asignados, dias_usados, (dias_asignados - dias_usados) AS disponibles
        FROM saldos_licencia
        WHERE usuario_id = ? AND anio_militar = ? AND tipo_licencia = ?
    """, (usuario_id, anio_militar, tipo)).fetchone()
    return dict(row) if row else {"dias_asignados": 0, "dias_usados": 0, "disponibles": 0}


# ==========================================
# CONEXIÓN E INICIALIZACIÓN DE BASE DE DATOS
# ==========================================
def get_db():
    if "db" not in g:
        g.db = sqlite3.connect(DATABASE)
        g.db.row_factory = sqlite3.Row
        g.db.execute("PRAGMA foreign_keys = ON;")
    return g.db


@app.teardown_appcontext
def close_db(error):
    db = g.pop("db", None)
    if db is not None:
        db.close()


def init_db():
    db = sqlite3.connect(DATABASE)
    db.execute("PRAGMA foreign_keys = ON;")

    db.executescript("""
    CREATE TABLE IF NOT EXISTS areas (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        nombre TEXT UNIQUE NOT NULL,
        cupo_maximo INTEGER NOT NULL DEFAULT 1
    );

    CREATE TABLE IF NOT EXISTS usuarios (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        username TEXT UNIQUE NOT NULL,
        nombre_completo TEXT NOT NULL,
        password_hash TEXT NOT NULL,
        rol TEXT NOT NULL CHECK(rol IN ('admin', 'supervisor', 'usuario')),
        area_id INTEGER NOT NULL,
        activo INTEGER NOT NULL DEFAULT 1,
        FOREIGN KEY (area_id) REFERENCES areas(id)
    );

    CREATE TABLE IF NOT EXISTS saldos_licencia (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        usuario_id INTEGER NOT NULL,
        anio_militar TEXT NOT NULL,
        tipo_licencia TEXT NOT NULL,
        dias_asignados INTEGER NOT NULL DEFAULT 0,
        dias_usados INTEGER NOT NULL DEFAULT 0,
        UNIQUE(usuario_id, anio_militar, tipo_licencia),
        FOREIGN KEY (usuario_id) REFERENCES usuarios(id) ON DELETE CASCADE
    );

    CREATE TABLE IF NOT EXISTS feriados (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        fecha TEXT UNIQUE NOT NULL,
        descripcion TEXT NOT NULL
    );

    CREATE TABLE IF NOT EXISTS solicitudes (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        usuario_id INTEGER NOT NULL,
        anio_militar TEXT NOT NULL,
        tipo TEXT NOT NULL,
        fecha_inicio TEXT NOT NULL,
        fecha_fin TEXT NOT NULL,
        dias_habiles INTEGER NOT NULL,
        es_exterior INTEGER NOT NULL DEFAULT 0,
        pais_destino TEXT,
        observaciones TEXT,
        estado TEXT NOT NULL DEFAULT 'Pendiente' CHECK(estado IN ('Pendiente', 'Aprobada', 'Rechazada', 'Cancelada')),
        aprobado_por INTEGER,
        motivo_rechazo TEXT,
        fecha_creacion TEXT NOT NULL,
        FOREIGN KEY (usuario_id) REFERENCES usuarios(id),
        FOREIGN KEY (aprobado_por) REFERENCES usuarios(id)
    );
    """)

    cols = {r[1] for r in db.execute("PRAGMA table_info(solicitudes)").fetchall()}
    if "anio_militar" not in cols:
        db.execute("ALTER TABLE solicitudes ADD COLUMN anio_militar TEXT NOT NULL DEFAULT '2026-2027'")

    cur = db.execute("SELECT COUNT(*) FROM areas")
    if cur.fetchone()[0] == 0:
        areas_seed = [
            ("EQUIPO A", 2),
            ("EQUIPO B", 2),
        ]
        db.executemany("INSERT INTO areas (nombre, cupo_maximo) VALUES (?, ?)", areas_seed)

        area_a = db.execute("SELECT id FROM areas WHERE nombre = 'EQUIPO A'").fetchone()[0]
        area_b = db.execute("SELECT id FROM areas WHERE nombre = 'EQUIPO B'").fetchone()[0]

        pw_default = generate_password_hash("1234")
        usuarios_seed = [
            ("admin_demo", "Admin de ejemplo", pw_default, "admin", area_a),
            ("usuario1", "Usuario de ejemplo 1", pw_default, "usuario", area_a),
            ("usuario2", "Usuario de ejemplo 2", pw_default, "usuario", area_a),
            ("usuario3", "Usuario de ejemplo 3", pw_default, "usuario", area_a),
            ("usuario4", "Usuario de ejemplo 4", pw_default, "usuario", area_a),
            ("usuario5", "Usuario de ejemplo 5", pw_default, "usuario", area_b),
            ("usuario6", "Usuario de ejemplo 6", pw_default, "usuario", area_b),
            ("usuario7", "Usuario de ejemplo 7", pw_default, "usuario", area_b),
        ]
        db.executemany("""
            INSERT INTO usuarios (username, nombre_completo, password_hash, rol, area_id)
            VALUES (?, ?, ?, ?, ?)
        """, usuarios_seed)

        anio_actual = obtener_anio_militar()
        todos_u = db.execute("SELECT id FROM usuarios").fetchall()
        for u in todos_u:
            asegurar_saldos_usuario_anio(db, u[0], anio_actual)

        feriados_seed = [
            ("2026-12-25", "Navidad"),
            ("2027-01-01", "Año Nuevo"),
            ("2027-01-06", "Día de los Niños"),
            ("2027-02-08", "Carnaval"),
            ("2027-02-09", "Carnaval"),
            ("2027-03-25", "Semana de Turismo (Jueves)"),
            ("2027-03-26", "Semana de Turismo (Viernes)"),
        ]
        db.executemany("INSERT OR IGNORE INTO feriados (fecha, descripcion) VALUES (?, ?)", feriados_seed)

    db.commit()
    db.close()


# ==========================================
# FUNCIONES DE LÓGICA DE NEGOCIO
# ==========================================
def obtener_set_feriados(db):
    rows = db.execute("SELECT fecha FROM feriados").fetchall()
    return {r["fecha"] for r in rows}


def es_dia_habil(fecha_obj, feriados_set):
    if fecha_obj.weekday() >= 5:
        return False
    if fecha_obj.strftime("%Y-%m-%d") in feriados_set:
        return False
    return True


def calcular_dias_habiles(fecha_inicio_str, fecha_fin_str, feriados_set):
    inicio = datetime.strptime(fecha_inicio_str, "%Y-%m-%d").date()
    fin = datetime.strptime(fecha_fin_str, "%Y-%m-%d").date()
    if fin < inicio:
        return 0, []

    dias_validos = []
    actual = inicio
    while actual <= fin:
        if es_dia_habil(actual, feriados_set):
            dias_validos.append(actual.strftime("%Y-%m-%d"))
        actual += timedelta(days=1)
    return len(dias_validos), dias_validos


def buscar_bloqueo_pareja(db, username, fecha_inicio_str, fecha_fin_str, excluir_solicitud_id=None):
    incompatibles = INCOMPATIBILIDADES_PAREJAS.get((username or "").lower(), [])
    if not incompatibles:
        return []

    placeholders = ",".join("?" for _ in incompatibles)
    query = f"""
        SELECT DISTINCT u.username, u.nombre_completo, s.fecha_inicio, s.fecha_fin, s.tipo, s.estado
        FROM solicitudes s
        JOIN usuarios u ON s.usuario_id = u.id
        WHERE LOWER(u.username) IN ({placeholders})
          AND s.estado IN ('Pendiente', 'Aprobada')
          AND NOT (s.fecha_fin < ? OR s.fecha_inicio > ?)
    """
    params = list(incompatibles) + [fecha_inicio_str, fecha_fin_str]
    if excluir_solicitud_id:
        query += " AND s.id != ?"
        params.append(excluir_solicitud_id)

    query += " ORDER BY s.fecha_inicio ASC"
    rows = db.execute(query, params).fetchall()
    return [dict(r) for r in rows]


def buscar_companeros_superpuestos(db, area_id, usuario_id, fecha_inicio_str, fecha_fin_str):
    rows = db.execute("""
        SELECT DISTINCT u.username, u.nombre_completo, s.fecha_inicio, s.fecha_fin, s.tipo, s.estado
        FROM solicitudes s
        JOIN usuarios u ON s.usuario_id = u.id
        WHERE u.area_id = ?
          AND u.id != ?
          AND s.estado IN ('Pendiente', 'Aprobada')
          AND NOT (s.fecha_fin < ? OR s.fecha_inicio > ?)
        ORDER BY s.fecha_inicio ASC, u.nombre_completo ASC
    """, (area_id, usuario_id, fecha_inicio_str, fecha_fin_str)).fetchall()
    return [dict(r) for r in rows]


def verificar_cupo_area(db, area_id, dias_habiles_lista, feriados_set, excluir_solicitud_id=None):
    area = db.execute("SELECT nombre, cupo_maximo FROM areas WHERE id = ?", (area_id,)).fetchone()
    if not area:
        return False, "Área no encontrada."

    cupo_max = area["cupo_maximo"]

    query = """
        SELECT s.id, s.fecha_inicio, s.fecha_fin, u.nombre_completo
        FROM solicitudes s
        JOIN usuarios u ON s.usuario_id = u.id
        WHERE u.area_id = ?
          AND s.estado IN ('Aprobada', 'Pendiente')
    """
    params = [area_id]
    if excluir_solicitud_id:
        query += " AND s.id != ?"
        params.append(excluir_solicitud_id)

    existentes = db.execute(query, params).fetchall()

    ocupacion_por_dia = {}
    for sol in existentes:
        ini = datetime.strptime(sol["fecha_inicio"], "%Y-%m-%d").date()
        fin = datetime.strptime(sol["fecha_fin"], "%Y-%m-%d").date()
        cur = ini
        while cur <= fin:
            if es_dia_habil(cur, feriados_set):
                f_str = cur.strftime("%Y-%m-%d")
                ocupacion_por_dia.setdefault(f_str, []).append(sol["nombre_completo"])
            cur += timedelta(days=1)

    for dia in dias_habiles_lista:
        ocupados = ocupacion_por_dia.get(dia, [])
        if len(ocupados) >= cupo_max:
            nombres = ", ".join(ocupados)
            return False, (
                f"Cupo completo en {area['nombre']} (máx. {cupo_max}) para el día {dia}. "
                f"Ya tienen licencia asignada/pendiente: {nombres}."
            )

    return True, "Cupo disponible."


# ==========================================
# DECORADORES DE AUTENTICACIÓN Y ROLES
# ==========================================
def login_required(f):
    @wraps(f)
    def decorated(*args, **kwargs):
        if "user_id" not in session:
            return redirect(url_for("panel"))
        return f(*args, **kwargs)
    return decorated


def roles_required(*roles):
    def wrapper(f):
        @wraps(f)
        def decorated(*args, **kwargs):
            if "user_id" not in session:
                return redirect(url_for("panel"))
            db = get_db()
            user = db.execute("SELECT rol FROM usuarios WHERE id = ?", (session["user_id"],)).fetchone()
            if not user or user["rol"] not in roles:
                flash("No tenés permisos para realizar esta acción.", "danger")
                return redirect(url_for("panel"))
            return f(*args, **kwargs)
        return decorated
    return wrapper


# ==========================================
# RUTAS PRINCIPALES
# ==========================================
@app.route("/", methods=["GET"])
def panel():
    db = get_db()
    if "user_id" not in session:
        return render_template("panel.html", usuario=None)

    usuario = db.execute("""
        SELECT u.*, a.nombre AS area_nombre, a.cupo_maximo
        FROM usuarios u
        JOIN areas a ON u.area_id = a.id
        WHERE u.id = ?
    """, (session["user_id"],)).fetchone()

    if not usuario or not usuario["activo"]:
        session.clear()
        return redirect(url_for("panel"))

    anio_militar_actual = obtener_anio_militar()
    anio_admin = request.args.get("anio_militar", anio_militar_actual)
    mes_filtro = request.args.get("mes", datetime.now().strftime("%Y-%m"))
    area_filtro = request.args.get("area_id", "")

    asegurar_saldos_usuario_anio(db, usuario["id"], anio_militar_actual)
    mis_saldos_rows = db.execute("""
        SELECT tipo_licencia, dias_asignados, dias_usados, (dias_asignados - dias_usados) AS disponibles
        FROM saldos_licencia
        WHERE usuario_id = ? AND anio_militar = ?
    """, (usuario["id"], anio_militar_actual)).fetchall()
    mis_saldos = {r["tipo_licencia"]: dict(r) for r in mis_saldos_rows}

    mis_solicitudes = db.execute("""
        SELECT s.*, apr.nombre_completo AS aprobador_nombre
        FROM solicitudes s
        LEFT JOIN usuarios apr ON s.aprobado_por = apr.id
        WHERE s.usuario_id = ?
        ORDER BY s.fecha_inicio DESC
    """, (usuario["id"],)).fetchall()

    pendientes = []
    if usuario["rol"] == "admin":
        pendientes = db.execute("""
            SELECT s.*, u.nombre_completo, a.nombre AS area_nombre, a.cupo_maximo
            FROM solicitudes s
            JOIN usuarios u ON s.usuario_id = u.id
            JOIN areas a ON u.area_id = a.id
            WHERE s.estado = 'Pendiente'
            ORDER BY s.fecha_inicio ASC
        """).fetchall()
    elif usuario["rol"] == "supervisor":
        pendientes = db.execute("""
            SELECT s.*, u.nombre_completo, a.nombre AS area_nombre, a.cupo_maximo
            FROM solicitudes s
            JOIN usuarios u ON s.usuario_id = u.id
            JOIN areas a ON u.area_id = a.id
            WHERE s.estado = 'Pendiente' AND u.area_id = ?
            ORDER BY s.fecha_inicio ASC
        """, (usuario["area_id"],)).fetchall()

    query_cronograma = """
        SELECT s.*, u.nombre_completo, a.nombre AS area_nombre, a.id AS area_id
        FROM solicitudes s
        JOIN usuarios u ON s.usuario_id = u.id
        JOIN areas a ON u.area_id = a.id
        WHERE s.estado IN ('Aprobada', 'Pendiente')
          AND (substr(s.fecha_inicio, 1, 7) = ? OR substr(s.fecha_fin, 1, 7) = ?)
    """
    params_crono = [mes_filtro, mes_filtro]
    if area_filtro:
        query_cronograma += " AND a.id = ?"
        params_crono.append(area_filtro)
    query_cronograma += " ORDER BY a.nombre ASC, s.fecha_inicio ASC"
    cronograma = db.execute(query_cronograma, params_crono).fetchall()

    areas = db.execute("SELECT * FROM areas ORDER BY id ASC").fetchall()
    feriados = db.execute("SELECT * FROM feriados ORDER BY fecha ASC").fetchall()

    todos_usuarios = []
    saldos_matriz = {}
    if usuario["rol"] in ("admin", "supervisor"):
        todos_usuarios = db.execute("""
            SELECT u.*, a.nombre AS area_nombre
            FROM usuarios u
            JOIN areas a ON u.area_id = a.id
            ORDER BY u.id ASC
        """).fetchall()

        if usuario["rol"] == "admin":
            for u in todos_usuarios:
                asegurar_saldos_usuario_anio(db, u["id"], anio_admin)
                filas = db.execute("""
                    SELECT tipo_licencia, dias_asignados, dias_usados, (dias_asignados - dias_usados) AS disponibles
                    FROM saldos_licencia
                    WHERE usuario_id = ? AND anio_militar = ?
                """, (u["id"], anio_admin)).fetchall()
                saldos_matriz[u["id"]] = {f["tipo_licencia"]: dict(f) for f in filas}
            db.commit()

    return render_template(
        "panel.html",
        usuario=usuario,
        tipos_licencia=TIPOS_LICENCIA,
        tipos_solicitables=TIPOS_SOLICITABLES,
        tipos_con_saldo=TIPOS_CON_SALDO,
        mis_saldos=mis_saldos,
        mis_solicitudes=mis_solicitudes,
        pendientes=pendientes,
        cronograma=cronograma,
        areas=areas,
        feriados=feriados,
        todos_usuarios=todos_usuarios,
        saldos_matriz=saldos_matriz,
        anio_militar_actual=anio_militar_actual,
        anio_admin=anio_admin,
        anios_militares=anios_militares_disponibles(),
        mes_filtro=mes_filtro,
        area_filtro=area_filtro,
    )


@app.route("/api/verificar_superposicion", methods=["GET"])
@login_required
def api_verificar_superposicion():
    db = get_db()
    user = db.execute("SELECT * FROM usuarios WHERE id = ?", (session["user_id"],)).fetchone()
    fecha_inicio = request.args.get("fecha_inicio", "")
    fecha_fin = request.args.get("fecha_fin", "")

    if not fecha_inicio or not fecha_fin or fecha_fin < fecha_inicio:
        return jsonify({
            "bloqueado": False,
            "bloqueantes": [],
            "hay_superposicion": False,
            "companeros": []
        })

    bloqueantes = buscar_bloqueo_pareja(db, user["username"], fecha_inicio, fecha_fin)
    companeros = buscar_companeros_superpuestos(
        db, user["area_id"], user["id"], fecha_inicio, fecha_fin
    )
    return jsonify({
        "bloqueado": len(bloqueantes) > 0,
        "bloqueantes": bloqueantes,
        "hay_superposicion": len(companeros) > 0,
        "companeros": companeros
    })


@app.route("/login", methods=["POST"])
def login():
    username = request.form.get("username", "").strip().lower()
    password = request.form.get("password", "")
    db = get_db()
    user = db.execute("SELECT * FROM usuarios WHERE username = ? AND activo = 1", (username,)).fetchone()
    if user and check_password_hash(user["password_hash"], password):
        session["user_id"] = user["id"]
        flash(f"Bienvenido, {user['nombre_completo']}.", "success")
    else:
        flash("Usuario o contraseña incorrectos.", "danger")
    return redirect(url_for("panel"))


@app.route("/logout")
def logout():
    session.clear()
    flash("Sesión cerrada correctamente.", "info")
    return redirect(url_for("panel"))


@app.route("/cambiar_password", methods=["POST"])
@login_required
def cambiar_password():
    db = get_db()
    user = db.execute("SELECT * FROM usuarios WHERE id = ?", (session["user_id"],)).fetchone()

    clave_actual = request.form.get("clave_actual", "")
    clave_nueva = request.form.get("clave_nueva", "")
    clave_confirmar = request.form.get("clave_confirmar", "")

    if not clave_actual or not clave_nueva or not clave_confirmar:
        flash("Debés completar todos los campos de contraseña.", "warning")
        return redirect(url_for("panel"))

    if not check_password_hash(user["password_hash"], clave_actual):
        flash("La contraseña actual es incorrecta.", "danger")
        return redirect(url_for("panel"))

    if len(clave_nueva) < 4:
        flash("La nueva contraseña debe tener al menos 4 caracteres.", "warning")
        return redirect(url_for("panel"))

    if clave_nueva != clave_confirmar:
        flash("La nueva contraseña y su confirmación no coinciden.", "danger")
        return redirect(url_for("panel"))

    db.execute(
        "UPDATE usuarios SET password_hash = ? WHERE id = ?",
        (generate_password_hash(clave_nueva), user["id"])
    )
    db.commit()
    flash("Contraseña actualizada correctamente.", "success")
    return redirect(url_for("panel"))


# ==========================================
# SOLICITUDES Y APROBACIONES
# ==========================================
@app.route("/solicitar", methods=["POST"])
@login_required
def solicitar():
    try:
        db = get_db()
        user = db.execute("SELECT * FROM usuarios WHERE id = ?", (session["user_id"],)).fetchone()

        tipo = request.form.get("tipo", "LICENCIA ANUAL")
        fecha_inicio = request.form.get("fecha_inicio", "")
        fecha_fin = request.form.get("fecha_fin", "")
        es_exterior = 1 if (request.form.get("es_exterior") == "1" or tipo == "LICENCIA AL EXTERIOR") else 0
        pais_destino = request.form.get("pais_destino", "").strip() if es_exterior else ""
        observaciones = request.form.get("observaciones", "").strip()

        if tipo not in TIPOS_LICENCIA:
            flash("Tipo de licencia inválido.", "danger")
            return redirect(url_for("panel"))

        if not fecha_inicio or not fecha_fin:
            flash("Debés indicar fecha de inicio y fecha de fin.", "danger")
            return redirect(url_for("panel"))

        try:
            d_ini = datetime.strptime(fecha_inicio, "%Y-%m-%d").date()
            d_fin = datetime.strptime(fecha_fin, "%Y-%m-%d").date()
        except ValueError:
            flash("Formato de fecha inválido.", "danger")
            return redirect(url_for("panel"))

        if d_fin < d_ini:
            flash("La fecha de fin no puede ser anterior a la fecha de inicio.", "danger")
            return redirect(url_for("panel"))

        feriados_set = obtener_set_feriados(db)

        if not es_dia_habil(d_ini, feriados_set) or not es_dia_habil(d_fin, feriados_set):
            flash("La fecha de inicio y de fin deben corresponder a días hábiles (no sábados, domingos ni feriados).", "warning")
            return redirect(url_for("panel"))

        if es_exterior and not pais_destino:
            flash("Para licencias al exterior debés indicar el país o destino.", "warning")
            return redirect(url_for("panel"))

        anio_militar = obtener_anio_militar(fecha_inicio)
        dias_habiles, lista_dias = calcular_dias_habiles(fecha_inicio, fecha_fin, feriados_set)
        if dias_habiles == 0:
            flash("El rango seleccionado no contiene días hábiles.", "warning")
            return redirect(url_for("panel"))

        bloqueantes = buscar_bloqueo_pareja(db, user["username"], fecha_inicio, fecha_fin)
        if bloqueantes:
            nombres_bloq = ", ".join(sorted({b["nombre_completo"] for b in bloqueantes}))
            flash(
                f"NO PUEDE SOLICITAR ESE DÍA PORQUE {nombres_bloq} YA SE PIDIÓ ESE DÍA.",
                "danger"
            )
            return redirect(url_for("panel"))

        if TIPOS_LICENCIA[tipo]["controla_saldo"]:
            saldo = obtener_saldo_tipo(db, user["id"], anio_militar, tipo)
            if dias_habiles > saldo["disponibles"]:
                flash(
                    f"Saldo insuficiente para {tipo} en ciclo anual {anio_militar}: "
                    f"solicitaste {dias_habiles} día(s) y tenés {saldo['disponibles']} disponible(s).",
                    "danger"
                )
                return redirect(url_for("panel"))

        solapada = db.execute("""
            SELECT id FROM solicitudes
            WHERE usuario_id = ?
              AND estado IN ('Pendiente', 'Aprobada')
              AND NOT (fecha_fin < ? OR fecha_inicio > ?)
        """, (user["id"], fecha_inicio, fecha_fin)).fetchone()
        if solapada:
            flash("Ya tenés una solicitud pendiente o aprobada que se superpone con esas fechas.", "danger")
            return redirect(url_for("panel"))

        cupo_ok, msg_cupo = verificar_cupo_area(db, user["area_id"], lista_dias, feriados_set)
        if not cupo_ok:
            flash(msg_cupo, "danger")
            return redirect(url_for("panel"))

        companeros = buscar_companeros_superpuestos(db, user["area_id"], user["id"], fecha_inicio, fecha_fin)

        db.execute("""
            INSERT INTO solicitudes (
                usuario_id, anio_militar, tipo, fecha_inicio, fecha_fin, dias_habiles,
                es_exterior, pais_destino, observaciones, estado, fecha_creacion
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'Pendiente', ?)
        """, (
            user["id"], anio_militar, tipo, fecha_inicio, fecha_fin, dias_habiles,
            es_exterior, pais_destino, observaciones, datetime.now().strftime("%Y-%m-%d %H:%M")
        ))
        db.commit()

        horas_anticipacion = (datetime.combine(d_ini, datetime.min.time()) - datetime.now()).total_seconds() / 3600
        poca_anticipacion = horas_anticipacion < ANTICIPACION_MINIMA_HORAS

        area = db.execute("SELECT nombre FROM areas WHERE id = ?", (user["area_id"],)).fetchone()
        lineas = [
            f"Funcionario: {user['nombre_completo']} ({user['username']})",
            f"Área: {area['nombre'] if area else '-'}",
            f"Tipo: {tipo}",
            f"Desde: {d_ini.strftime('%d/%m/%Y')}",
            f"Hasta: {d_fin.strftime('%d/%m/%Y')}",
            f"Días hábiles: {dias_habiles}",
            f"Ciclo anual: {anio_militar}",
        ]
        if es_exterior:
            lineas.append(f"Destino (exterior): {pais_destino}")
        if observaciones:
            lineas.append(f"Observaciones: {observaciones}")
        if companeros:
            lineas.append("Compañeros con licencia superpuesta: "
                          + ", ".join(sorted({c["nombre_completo"] for c in companeros})))
        if poca_anticipacion:
            lineas.append(f"ATENCIÓN: solicitada con menos de {ANTICIPACION_MINIMA_HORAS} hs de anticipación "
                          "- sujeta a autorización.")
        lineas.append(f"\nIngresada: {datetime.now().strftime('%d/%m/%Y %H:%M')} - Estado: Pendiente")
        notificar_correo(
            ("Solicitud de Excepcion - 48hrs" if poca_anticipacion else "Nueva solicitud de licencia")
            + f" - {user['nombre_completo']} - {tipo}",
            "Se registró una nueva solicitud de licencia:\n\n" + "\n".join(lineas),
        )

        if companeros:
            nombres = ", ".join(sorted({c["nombre_completo"] for c in companeros}))
            flash(
                f"TENGA PRESENTE QUE EL FUNCIONARIO {nombres} YA PIDIO EL DIA QUE USTED SOLICITA.",
                "warning"
            )

        aviso_ext = f" (Exterior: {pais_destino})" if es_exterior else ""
        flash(f"Solicitud enviada ({anio_militar}) por {dias_habiles} día(s) hábil(es){aviso_ext}.", "success")
        if poca_anticipacion:
            flash(
                f"Las licencias deben solicitarse con al menos {ANTICIPACION_MINIMA_HORAS} horas de anticipación. "
                "Su solicitud fue ingresada, pero queda SUJETA A AUTORIZACIÓN.",
                "popup_autorizacion",
            )
        return redirect(url_for("panel"))
    except Exception as exc:
        registrar_error(exc)
        flash(f"Error al registrar la solicitud: {exc}", "danger")
        return redirect(url_for("panel"))


@app.route("/solicitud/<int:sol_id>/gestionar", methods=["POST"])
@roles_required("admin", "supervisor")
def gestionar_solicitud(sol_id):
    db = get_db()
    accion = request.form.get("accion")
    motivo_rechazo = request.form.get("motivo_rechazo", "").strip()

    actor = db.execute("SELECT * FROM usuarios WHERE id = ?", (session["user_id"],)).fetchone()
    sol = db.execute("""
        SELECT s.*, u.area_id, u.username, u.nombre_completo
        FROM solicitudes s
        JOIN usuarios u ON s.usuario_id = u.id
        WHERE s.id = ?
    """, (sol_id,)).fetchone()

    if not sol or sol["estado"] != "Pendiente":
        flash("La solicitud no existe o ya fue procesada.", "warning")
        return redirect(url_for("panel"))

    if actor["rol"] == "supervisor" and actor["area_id"] != sol["area_id"]:
        flash("Como supervisor solo podés gestionar solicitudes de tu área.", "danger")
        return redirect(url_for("panel"))

    if accion == "aprobar":
        bloqueantes = buscar_bloqueo_pareja(
            db, sol["username"], sol["fecha_inicio"], sol["fecha_fin"], excluir_solicitud_id=sol["id"]
        )
        if bloqueantes:
            nombres_bloq = ", ".join(sorted({b["nombre_completo"] for b in bloqueantes}))
            flash(
                f"No se puede aprobar: {nombres_bloq} ya tiene licencia pedida/aprobada en esas fechas.",
                "danger"
            )
            return redirect(url_for("panel"))

        feriados_set = obtener_set_feriados(db)
        _, lista_dias = calcular_dias_habiles(sol["fecha_inicio"], sol["fecha_fin"], feriados_set)

        cupo_ok, msg_cupo = verificar_cupo_area(
            db, sol["area_id"], lista_dias, feriados_set, excluir_solicitud_id=sol["id"]
        )
        if not cupo_ok:
            flash(f"No se puede aprobar: {msg_cupo}", "danger")
            return redirect(url_for("panel"))

        if TIPOS_LICENCIA.get(sol["tipo"], {}).get("controla_saldo", False):
            saldo = obtener_saldo_tipo(db, sol["usuario_id"], sol["anio_militar"], sol["tipo"])
            if sol["dias_habiles"] > saldo["disponibles"]:
                flash(
                    f"Saldo insuficiente de {sol['tipo']} ({sol['anio_militar']}) para aprobar: "
                    f"disponibles {saldo['disponibles']}, solicitados {sol['dias_habiles']}.",
                    "danger"
                )
                return redirect(url_for("panel"))

            db.execute("""
                UPDATE saldos_licencia
                SET dias_usados = dias_usados + ?
                WHERE usuario_id = ? AND anio_militar = ? AND tipo_licencia = ?
            """, (sol["dias_habiles"], sol["usuario_id"], sol["anio_militar"], sol["tipo"]))

        db.execute(
            "UPDATE solicitudes SET estado = 'Aprobada', aprobado_por = ? WHERE id = ?",
            (actor["id"], sol["id"])
        )
        db.commit()
        flash(f"Solicitud de {sol['nombre_completo']} aprobada.", "success")

    elif accion == "rechazar":
        db.execute(
            "UPDATE solicitudes SET estado = 'Rechazada', aprobado_por = ?, motivo_rechazo = ? WHERE id = ?",
            (actor["id"], motivo_rechazo or "Rechazada por supervisión", sol["id"])
        )
        db.commit()
        flash(f"Solicitud de {sol['nombre_completo']} rechazada.", "info")

    return redirect(url_for("panel"))


@app.route("/solicitud/<int:sol_id>/cancelar", methods=["POST"])
@login_required
def cancelar_solicitud(sol_id):
    db = get_db()
    actor = db.execute("SELECT * FROM usuarios WHERE id = ?", (session["user_id"],)).fetchone()
    sol = db.execute("SELECT * FROM solicitudes WHERE id = ?", (sol_id,)).fetchone()

    if not sol:
        flash("Solicitud no encontrada.", "danger")
        return redirect(url_for("panel"))

    puede_cancelar = (
        (sol["usuario_id"] == actor["id"] and sol["estado"] == "Pendiente")
        or (actor["rol"] == "admin" and sol["estado"] in ("Pendiente", "Aprobada"))
    )
    if not puede_cancelar:
        flash("No tenés permisos para cancelar esta solicitud en su estado actual.", "danger")
        return redirect(url_for("panel"))

    if sol["estado"] == "Aprobada" and TIPOS_LICENCIA.get(sol["tipo"], {}).get("controla_saldo", False):
        db.execute("""
            UPDATE saldos_licencia
            SET dias_usados = MAX(0, dias_usados - ?)
            WHERE usuario_id = ? AND anio_militar = ? AND tipo_licencia = ?
        """, (sol["dias_habiles"], sol["usuario_id"], sol["anio_militar"], sol["tipo"]))

    db.execute("UPDATE solicitudes SET estado = 'Cancelada' WHERE id = ?", (sol_id,))
    db.commit()
    flash("Solicitud cancelada y saldo reintegrado si correspondía.", "info")
    return redirect(url_for("panel"))


@app.route("/solicitud/<int:sol_id>/borrar", methods=["POST"])
@login_required
def borrar_solicitud(sol_id):
    db = get_db()
    actor = db.execute("SELECT * FROM usuarios WHERE id = ?", (session["user_id"],)).fetchone()
    sol = db.execute("SELECT * FROM solicitudes WHERE id = ?", (sol_id,)).fetchone()

    if not sol:
        flash("La solicitud ya no existe.", "warning")
        return redirect(url_for("panel"))

    if sol["usuario_id"] != actor["id"] and actor["rol"] != "admin":
        flash("Solo podés borrar tus propios registros.", "danger")
        return redirect(url_for("panel"))

    if sol["estado"] == "Aprobada" and TIPOS_LICENCIA.get(sol["tipo"], {}).get("controla_saldo", False):
        db.execute("""
            UPDATE saldos_licencia
            SET dias_usados = MAX(0, dias_usados - ?)
            WHERE usuario_id = ? AND anio_militar = ? AND tipo_licencia = ?
        """, (sol["dias_habiles"], sol["usuario_id"], sol["anio_militar"], sol["tipo"]))

    db.execute("DELETE FROM solicitudes WHERE id = ?", (sol_id,))
    db.commit()
    flash("Registro borrado de tus solicitudes.", "success")
    return redirect(url_for("panel"))


# ==========================================
# RUTAS DE ADMINISTRACIÓN
# ==========================================
@app.route("/admin/area", methods=["POST"])
@roles_required("admin")
def admin_area():
    db = get_db()
    accion = request.form.get("accion", "guardar")
    area_id = request.form.get("area_id")
    nombre = request.form.get("nombre", "").strip().upper()
    cupo = int(request.form.get("cupo_maximo", 1))

    if accion == "eliminar" and area_id:
        total_areas = db.execute("SELECT COUNT(*) FROM areas").fetchone()[0]
        if total_areas <= 1:
            flash("Debe quedar al menos un área en el sistema.", "warning")
            return redirect(url_for("panel"))

        tiene_usuarios = db.execute(
            "SELECT COUNT(*) FROM usuarios WHERE area_id = ?",
            (area_id,)
        ).fetchone()[0]
        if tiene_usuarios > 0:
            flash("No se puede borrar el área porque tiene funcionarios asignados.", "warning")
            return redirect(url_for("panel"))

        db.execute("DELETE FROM areas WHERE id = ?", (area_id,))
        flash("Área eliminada correctamente.", "info")

    elif area_id:
        db.execute("UPDATE areas SET cupo_maximo = ? WHERE id = ?", (cupo, area_id))
        flash("Cupo del área actualizado.", "success")

    elif nombre:
        try:
            db.execute("INSERT INTO areas (nombre, cupo_maximo) VALUES (?, ?)", (nombre, cupo))
            flash(f"Área '{nombre}' creada con cupo máximo {cupo}.", "success")
        except sqlite3.IntegrityError:
            flash("Ya existe un área con ese nombre.", "danger")

    db.commit()
    return redirect(url_for("panel"))


@app.route("/admin/feriado", methods=["POST"])
@roles_required("admin")
def admin_feriado():
    db = get_db()
    accion = request.form.get("accion", "agregar")
    if accion == "eliminar":
        feriado_id = request.form.get("feriado_id")
        db.execute("DELETE FROM feriados WHERE id = ?", (feriado_id,))
        flash("Feriado eliminado.", "info")
    else:
        fecha = request.form.get("fecha", "")
        descripcion = request.form.get("descripcion", "").strip()
        if fecha and descripcion:
            try:
                db.execute("INSERT INTO feriados (fecha, descripcion) VALUES (?, ?)", (fecha, descripcion))
                flash(f"Feriado '{descripcion}' ({fecha}) agregado.", "success")
            except sqlite3.IntegrityError:
                flash("Esa fecha ya está registrada como feriado.", "warning")
    db.commit()
    return redirect(url_for("panel"))


@app.route("/admin/usuario", methods=["POST"])
@roles_required("admin")
def admin_usuario():
    db = get_db()
    accion = request.form.get("accion", "crear")
    anio_militar = request.form.get("anio_militar") or obtener_anio_militar()

    if accion == "crear":
        username = request.form.get("username", "").strip().lower()
        nombre_completo = request.form.get("nombre_completo", "").strip().upper()
        password = request.form.get("password", "1234").strip() or "1234"
        rol = request.form.get("rol", "usuario")
        area_id = request.form.get("area_id")
        dias_anual = int(request.form.get("dias_anual", 20))

        try:
            cur = db.execute("""
                INSERT INTO usuarios (username, nombre_completo, password_hash, rol, area_id)
                VALUES (?, ?, ?, ?, ?)
            """, (username, nombre_completo, generate_password_hash(password), rol, area_id))
            nuevo_id = cur.lastrowid
            asegurar_saldos_usuario_anio(db, nuevo_id, anio_militar)
            db.execute("""
                UPDATE saldos_licencia
                SET dias_asignados = ?
                WHERE usuario_id = ? AND anio_militar = ? AND tipo_licencia = 'LICENCIA ANUAL'
            """, (dias_anual, nuevo_id, anio_militar))
            flash(f"Usuario '{username}' creado para ciclo anual {anio_militar}.", "success")
        except sqlite3.IntegrityError:
            flash("El nombre de usuario ya existe.", "danger")

    elif accion == "actualizar":
        user_id = int(request.form.get("user_id", 0))
        area_id = request.form.get("area_id")
        rol = request.form.get("rol")
        nueva_pass = request.form.get("nueva_password", "").strip()

        db.execute(
            "UPDATE usuarios SET area_id = ?, rol = ? WHERE id = ?",
            (area_id, rol, user_id)
        )
        if nueva_pass:
            db.execute(
                "UPDATE usuarios SET password_hash = ? WHERE id = ?",
                (generate_password_hash(nueva_pass), user_id)
            )

        asegurar_saldos_usuario_anio(db, user_id, anio_militar)
        for tipo in TIPOS_CON_SALDO:
            campo = f"dias_{tipo}"
            if campo in request.form:
                asignados = max(0, int(request.form.get(campo, 0) or 0))
                db.execute("""
                    UPDATE saldos_licencia
                    SET dias_asignados = ?
                    WHERE usuario_id = ? AND anio_militar = ? AND tipo_licencia = ?
                """, (asignados, user_id, anio_militar, tipo))

        flash(f"Días y datos actualizados para ciclo anual {anio_militar}.", "success")

    elif accion == "desactivar":
        user_id = int(request.form.get("user_id", 0))
        if user_id == session["user_id"]:
            flash("No podés desactivar tu propio usuario.", "warning")
        else:
            db.execute("UPDATE usuarios SET activo = 0 WHERE id = ?", (user_id,))
            flash("Funcionario desactivado.", "info")

    elif accion == "reactivar":
        user_id = int(request.form.get("user_id", 0))
        db.execute("UPDATE usuarios SET activo = 1 WHERE id = ?", (user_id,))
        flash("Funcionario reactivado.", "success")

    elif accion == "eliminar":
        user_id = int(request.form.get("user_id", 0))
        if user_id == session["user_id"]:
            flash("No podés eliminar tu propio usuario.", "warning")
            db.commit()
            return redirect(url_for("panel", anio_militar=anio_militar))

        tiene_solicitudes = db.execute(
            "SELECT COUNT(*) FROM solicitudes WHERE usuario_id = ? OR aprobado_por = ?",
            (user_id, user_id)
        ).fetchone()[0]

        if tiene_solicitudes > 0:
            flash("No se puede eliminar porque tiene solicitudes registradas. Usá 'Desactivar'.", "warning")
        else:
            db.execute("DELETE FROM usuarios WHERE id = ?", (user_id,))
            flash("Funcionario eliminado permanentemente.", "success")

    db.commit()
    return redirect(url_for("panel", anio_militar=anio_militar))


# Inicializa la BD también al arrancar con gunicorn (es idempotente)
os.makedirs(os.path.dirname(DATABASE) or ".", exist_ok=True)
init_db()


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=2026, debug=False)