from flask import Flask, g, render_template, request, redirect, url_for, session, flash
import mysql.connector
from mysql.connector import Error
import os
import hmac
import secrets
from functools import wraps
from datetime import datetime, timedelta
import random
import time
from werkzeug.security import check_password_hash, generate_password_hash

app = Flask(__name__, template_folder='templates', static_folder='static')
app.secret_key = os.environ.get('SECRET_KEY') or secrets.token_hex(32)

DB_AVAILABLE = False
AUDIT_TABLE_AVAILABLE = None
AUDIT_TABLE_LAST_CHECK = 0

DB_CONFIG = {
    'host': os.environ.get('DB_HOST', 'localhost'),
    'user': os.environ.get('DB_USER', 'root'),
    'password': os.environ.get('DB_PASSWORD', '1234'),
    'database': os.environ.get('DB_NAME', 'veredal_db'),
    'connection_timeout': 5,
    'autocommit': True,
    'raise_on_warnings': True,
}


def get_db():
    global DB_AVAILABLE
    try:
        conn = mysql.connector.connect(**DB_CONFIG)
        DB_AVAILABLE = True
        return conn
    except mysql.connector.Error as e:
        DB_AVAILABLE = False
        error_msg = str(e)
        if "Access denied" in error_msg:
            print(f"❌ MySQL Access Denied: Check user/password. Using fallback mode.")
        elif "Can't connect" in error_msg or "Connection refused" in error_msg:
            print(f"❌ MySQL Server not running: {e}. Using fallback mode.")
        elif "Unknown database" in error_msg:
            print(f"❌ Database 'veredal_db' doesn't exist. Using fallback mode.")
        else:
            print(f"❌ Database connection failed: {e}. Using fallback mode.")
        return None
    except Exception as e:
        DB_AVAILABLE = False
        print(f"❌ Unexpected DB error: {e}. Using fallback mode.")
        return None


def get_db_or_fallback():
    db = get_db()
    if db is None:
        flash('Base de datos no disponible. Funcionando en modo demostración.', 'warning')
    return db


def close_db(db, cursor=None):
    """Safely close database connection and cursor."""
    try:
        if cursor:
            cursor.close()
    except Exception:
        pass
    try:
        if db and db.is_connected():
            db.close()
    except Exception:
        pass


def missing_fields(*names):
    """Return a list of required form fields that were not submitted."""
    return [name for name in names if not request.form.get(name, '').strip()]


@app.template_filter('cop')
def format_cop(value):
    return f"{int(value or 0):,}".replace(',', '.')


def verify_password(stored_password, submitted_password):
    if stored_password.startswith(('scrypt:', 'pbkdf2:')):
        try:
            return check_password_hash(stored_password, submitted_password)
        except ValueError:
            return False
    return hmac.compare_digest(stored_password, submitted_password)


def demo_login_is_valid(usuario, clave):
    if not usuario or not clave:
        return None
    for account in DEMO_CUENTAS.values():
        if usuario in (account['nombre'], account['documento']) and verify_password(account['clave'], clave):
            return account
    return None


def selected_organization(organization_id, organizations):
    if not organization_id and len(organizations) == 1:
        return organizations[0]
    try:
        selected_id = int(organization_id)
    except (TypeError, ValueError):
        return None
    return next(
        (organization for organization in organizations if organization['id'] == selected_id),
        None
    )


def session_organization_id():
    try:
        return int(session.get('organizacion_id') or 1)
    except (TypeError, ValueError):
        return 1


def load_organizations(cursor, active_only=True):
    query = """SELECT id, nombre, municipio, vereda, activo
               FROM organizaciones"""
    if active_only:
        query += " WHERE activo=1"
    query += " ORDER BY nombre"
    cursor.execute(query)
    return cursor.fetchall()


def roles_required(*roles):
    def decorator(view):
        @wraps(view)
        def wrapped(*args, **kwargs):
            if not session.get('usuario'):
                flash('Inicia sesión para continuar.', 'warning')
                return redirect(url_for('login'))
            rol_actual = session.get('rol')
            es_superadministrador = rol_actual == 'superadministrador' and 'administrador' in roles
            if rol_actual not in roles and not es_superadministrador:
                flash('No tienes permiso para acceder a esa página.', 'error')
                return redirect(url_for('inicio'))
            return view(*args, **kwargs)
        return wrapped
    return decorator


@app.before_request
def capture_audit_actor():
    g.audit_actor = {
        'usuario': session.get('usuario'),
        'rol': session.get('rol'),
    }


@app.after_request
def audit_authenticated_request(response):
    global AUDIT_TABLE_AVAILABLE, AUDIT_TABLE_LAST_CHECK
    actor = getattr(g, 'audit_actor', {})
    usuario = session.get('usuario') or actor.get('usuario')
    rol = session.get('rol') or actor.get('rol')
    if (
        not usuario
        or not rol
        or request.endpoint in (None, 'static')
        or (app.config['TESTING'] and not app.config.get('TEST_AUDIT_ENABLED'))
    ):
        return response
    if AUDIT_TABLE_AVAILABLE is False and time.monotonic() - AUDIT_TABLE_LAST_CHECK < 60:
        return response

    db = get_db()
    if db is None:
        return response
    cursor = None
    try:
        cursor = db.cursor()
        cursor.execute(
            """INSERT INTO auditoria
               (usuario, rol, accion, metodo, ruta, codigo_respuesta)
               VALUES (%s, %s, %s, %s, %s, %s)""",
            (
                usuario,
                rol,
                request.endpoint,
                request.method,
                request.path[:255],
                response.status_code,
            )
        )
        db.commit()
        AUDIT_TABLE_AVAILABLE = True
    except Exception as e:
        if getattr(e, 'errno', None) == 1146:
            AUDIT_TABLE_AVAILABLE = False
            AUDIT_TABLE_LAST_CHECK = time.monotonic()
            print('Registro de auditoría no disponible: aplica la migración de roles y seguridad.')
        else:
            print(f"Registro de auditoría: {e}")
    finally:
        close_db(db, cursor)
    return response


DEFAULT_TARIFF_MONTHLY = 15000
PAYMENT_FREQUENCIES = ('Mensual', 'Quincenal')
DEMO_TARIFF_MONTHLY = DEFAULT_TARIFF_MONTHLY
DEMO_CARGOS_RECURRENTES = []


def parse_viviendas(values, required=False):
    viviendas = []
    seen = set()
    for value in values:
        nombre = value.strip()
        if not nombre:
            continue
        if len(nombre) > 120:
            raise ValueError('Cada casa o predio admite hasta 120 caracteres.')
        key = nombre.casefold()
        if key in seen:
            raise ValueError('No repitas el nombre de una casa o predio.')
        seen.add(key)
        viviendas.append(nombre)
    if required and not viviendas:
        raise ValueError('Registra al menos una casa o predio.')
    return viviendas


def calculate_account_summary(tarifa_mensual, frecuencia_pago, viviendas, cargos):
    tarifa_mensual = int(tarifa_mensual)
    if tarifa_mensual <= 0 or tarifa_mensual % 2:
        raise ValueError('La tarifa mensual debe ser positiva y par.')
    if frecuencia_pago not in PAYMENT_FREQUENCIES:
        raise ValueError('La frecuencia de pago no es válida.')
    valor_por_vivienda = tarifa_mensual if frecuencia_pago == 'Mensual' else tarifa_mensual // 2
    valor_viviendas = valor_por_vivienda * len(viviendas)
    valor_cargos = sum(int(cargo['valor']) for cargo in cargos)
    return {
        'cantidad_viviendas': len(viviendas),
        'valor_por_vivienda': valor_por_vivienda,
        'valor_viviendas': valor_viviendas,
        'valor_cargos': valor_cargos,
        'total': valor_viviendas + valor_cargos,
    }


def invoice_period_for(frecuencia_pago, fecha=None):
    fecha = fecha or datetime.now()
    periodo = fecha.strftime('%Y-%m')
    if frecuencia_pago == 'Quincenal':
        return f"{periodo}-Q{'1' if fecha.day <= 15 else '2'}"
    return periodo


def invoice_number_for(periodo, asociado_id):
    return f"F-{periodo.replace('-', '')}-{asociado_id}"


def enrich_billing_account(asociado, viviendas, cargos, tarifa_mensual):
    normalized_viviendas = [
        {'identificador': vivienda} if isinstance(vivienda, str) else vivienda
        for vivienda in viviendas
    ]
    asociado = dict(asociado)
    asociado['frecuencia_pago'] = asociado.get('frecuencia_pago') or 'Mensual'
    asociado['viviendas'] = normalized_viviendas
    asociado['cargos'] = cargos
    asociado.update(calculate_account_summary(
        tarifa_mensual,
        asociado['frecuencia_pago'],
        normalized_viviendas,
        cargos
    ))
    return asociado


def load_billing_accounts(cursor, tarifa_mensual, documento=None, organizacion_id=None):
    query = """SELECT a.id, a.nombre, a.documento, a.telefono, a.vereda, a.estado,
                      a.frecuencia_pago, a.organizacion_id, o.nombre AS organizacion_nombre
               FROM asociados a
               JOIN organizaciones o ON o.id=a.organizacion_id"""
    params = ()
    conditions = []
    if documento is not None:
        conditions.append("a.documento=%s")
        params += (documento,)
    if organizacion_id is not None:
        conditions.append("a.organizacion_id=%s")
        params += (organizacion_id,)
    if conditions:
        query += " WHERE " + " AND ".join(conditions)
    query += " ORDER BY a.nombre"
    cursor.execute(query, params)
    asociados = cursor.fetchall()
    if not asociados:
        return []

    asociado_ids = [asociado['id'] for asociado in asociados]
    placeholders = ','.join(['%s'] * len(asociado_ids))
    cursor.execute(
        f"SELECT id, asociado_id, identificador FROM viviendas WHERE asociado_id IN ({placeholders}) ORDER BY id",
        tuple(asociado_ids)
    )
    viviendas_por_asociado = {}
    for vivienda in cursor.fetchall():
        viviendas_por_asociado.setdefault(vivienda['asociado_id'], []).append(vivienda)

    cursor.execute(
        f"""SELECT id, asociado_id, descripcion, valor
            FROM cargos_recurrentes
            WHERE activo=1 AND asociado_id IN ({placeholders})
            ORDER BY id""",
        tuple(asociado_ids)
    )
    cargos_por_asociado = {}
    for cargo in cursor.fetchall():
        cargos_por_asociado.setdefault(cargo['asociado_id'], []).append(cargo)

    return [
        enrich_billing_account(
            asociado,
            viviendas_por_asociado.get(asociado['id'], []),
            cargos_por_asociado.get(asociado['id'], []),
            tarifa_mensual
        )
        for asociado in asociados
    ]


def load_demo_billing_accounts(tarifa_mensual, documento=None, organizacion_id=None):
    accounts = []
    for asociado in DEMO_USUARIOS:
        if documento is not None and asociado['documento'] != documento:
            continue
        if organizacion_id is not None and int(asociado.get('organizacion_id', 1)) != int(organizacion_id):
            continue
        cargos = [
            cargo for cargo in DEMO_CARGOS_RECURRENTES
            if cargo['asociado_id'] == asociado['id'] and cargo['activo']
        ]
        account = enrich_billing_account(
            asociado,
            asociado.get('viviendas', []),
            cargos,
            tarifa_mensual
        )
        organization = next(
            (
                item for item in DEMO_ORGANIZACIONES
                if int(item['id']) == int(asociado.get('organizacion_id', 1))
            ),
            None
        )
        account['organizacion_nombre'] = (
            asociado.get('organizacion_nombre')
            or (organization['nombre'] if organization else 'Organización principal')
        )
        accounts.append(account)
    return accounts


# ============================================================
# FALLBACK DEMO DATA - Colombian Rural Aqueduct Community
# ============================================================

DEMO_USUARIOS = [
    {'id': 1, 'nombre': 'Carlos Méndez', 'documento': '1.023.456.789', 'telefono': '310 234 5678', 'vereda': 'El Roble', 'viviendas': [], 'frecuencia_pago': 'Mensual', 'estado': 'Activo', 'ultimo_pago': '2025-07-10'},
    {'id': 2, 'nombre': 'Ana Torres', 'documento': '1.098.765.432', 'telefono': '320 111 2233', 'vereda': 'La Loma', 'viviendas': [], 'frecuencia_pago': 'Mensual', 'estado': 'Activo', 'ultimo_pago': '2025-07-12'},
    {'id': 3, 'nombre': 'Jorge Herrera', 'documento': '1.145.678.901', 'telefono': '315 789 0123', 'vereda': 'San José', 'viviendas': [], 'frecuencia_pago': 'Mensual', 'estado': 'Activo', 'ultimo_pago': '2025-07-08'},
    {'id': 4, 'nombre': 'María Rojas', 'documento': '1.202.345.678', 'telefono': '300 456 7890', 'vereda': 'El Mirador', 'viviendas': [], 'frecuencia_pago': 'Mensual', 'estado': 'Activo', 'ultimo_pago': '2025-07-14'},
    {'id': 5, 'nombre': 'Luis Gómez', 'documento': '1.334.567.890', 'telefono': '312 345 6789', 'vereda': 'El Roble', 'viviendas': [], 'frecuencia_pago': 'Mensual', 'estado': 'Activo', 'ultimo_pago': '2025-07-05'},
    {'id': 6, 'nombre': 'Patricia Vélez', 'documento': '1.456.789.012', 'telefono': '318 901 2345', 'vereda': 'La Loma', 'viviendas': [], 'frecuencia_pago': 'Mensual', 'estado': 'Suspendido', 'ultimo_pago': '2025-06-20'},
    {'id': 7, 'nombre': 'Roberto Díaz', 'documento': '1.567.890.123', 'telefono': '314 567 8901', 'vereda': 'San José', 'viviendas': [], 'frecuencia_pago': 'Mensual', 'estado': 'Activo', 'ultimo_pago': '2025-07-11'},
    {'id': 8, 'nombre': 'Carmen López', 'documento': '1.678.901.234', 'telefono': '311 678 9012', 'vereda': 'El Mirador', 'viviendas': [], 'frecuencia_pago': 'Mensual', 'estado': 'Activo', 'ultimo_pago': '2025-07-13'},
    {'id': 9, 'nombre': 'Fernando Castro', 'documento': '1.789.012.345', 'telefono': '319 789 0123', 'vereda': 'El Roble', 'viviendas': [], 'frecuencia_pago': 'Mensual', 'estado': 'Activo', 'ultimo_pago': '2025-07-09'},
    {'id': 10, 'nombre': 'Gloria Muñoz', 'documento': '1.890.123.456', 'telefono': '316 890 1234', 'vereda': 'La Loma', 'viviendas': [], 'frecuencia_pago': 'Mensual', 'estado': 'Activo', 'ultimo_pago': '2025-07-15'},
]

DEMO_ORGANIZACIONES = [
    {
        'id': 1,
        'nombre': 'Organización principal',
        'municipio': '',
        'vereda': '',
        'activo': 1,
    }
]

DEMO_FACTURAS = []

DEMO_PQRS = [
    {'codigo': 'P-001', 'tipo': 'Petición', 'asunto': 'Solicitud de nueva conexión domiciliaria', 'sector': 'El Roble', 'descripcion': 'Nueva vivienda requiere conexión a red matriz', 'prioridad': 'Media', 'fecha': '2025-07-10', 'estado': 'En proceso', 'responsable': 'Técnico Carlos'},
    {'codigo': 'P-002', 'tipo': 'Queja', 'asunto': 'Agua con mal olor y color amarillento', 'sector': 'La Loma', 'descripcion': 'Varios usuarios reportan olor a azufre desde hace 3 días', 'prioridad': 'Alta', 'fecha': '2025-07-12', 'estado': 'En proceso', 'responsable': 'Químico María'},
    {'codigo': 'P-003', 'tipo': 'Reclamo', 'asunto': 'Cobro aplicado de forma incorrecta', 'sector': 'San José', 'descripcion': 'El valor cobrado no coincide con la tarifa informada.', 'prioridad': 'Alta', 'fecha': '2025-07-08', 'estado': 'Resuelto', 'responsable': 'Facturación'},
    {'codigo': 'P-004', 'tipo': 'Solicitud de Reparación', 'asunto': 'Fuga en tubería madre sector El Roble', 'sector': 'El Roble', 'descripcion': 'Fuga visible a 50m de la bocatoma, pérdida estimada 15 L/min', 'prioridad': 'Crítica', 'fecha': '2025-07-14', 'estado': 'En proceso', 'responsable': 'Cuadrilla A'},
    {'codigo': 'P-005', 'tipo': 'Petición', 'asunto': 'Revisión de conexión domiciliaria', 'sector': 'El Mirador', 'descripcion': 'El usuario solicita revisar la conexión de su vivienda.', 'prioridad': 'Baja', 'fecha': '2025-07-05', 'estado': 'Pendiente', 'responsable': 'Técnico Luis'},
    {'codigo': 'P-006', 'tipo': 'Queja', 'asunto': 'Baja presión en horas pico (6-8 AM)', 'sector': 'La Loma', 'descripcion': 'Presión insuficiente para tanque elevado', 'prioridad': 'Media', 'fecha': '2025-07-11', 'estado': 'En proceso', 'responsable': 'Ing. Hidráulica'},
    {'codigo': 'P-007', 'tipo': 'Reclamo', 'asunto': 'Corte de servicio sin previo aviso', 'sector': 'San José', 'descripcion': 'Suspendieron servicio el 12/07 sin notificar a la comunidad', 'prioridad': 'Alta', 'fecha': '2025-07-13', 'estado': 'Resuelto', 'responsable': 'Administración'},
    {'codigo': 'P-008', 'tipo': 'Petición', 'asunto': 'Extensión de red hacia vereda Nueva Esperanza', 'sector': 'Nueva Esperanza', 'descripcion': '15 familias solicitan conexión a acueducto veredal', 'prioridad': 'Media', 'fecha': '2025-07-01', 'estado': 'Pendiente', 'responsable': 'Planeación'},
]

DEMO_TELEMETRIA = {
    'bocatoma_caudal_ls': 42.5,
    'tanque_principal_nivel': 78,
    'tanque_alto_nivel': 65,
    'ph': 7.2,
    'cloro_residual': 0.8,
    'turbidez': 1.2,
    'presion_red': 3.8,
    'ultima_actualizacion': '2025-07-15 14:30:00',
}

DEMO_ACTIVIDAD_RECIENTE = [
    {'icono': '💰', 'tipo': 'success', 'titulo': 'Pago recibido', 'detalle': 'Carlos Méndez - $58.500 - Hace 15 min', 'estado': 'Completado'},
    {'icono': '💧', 'tipo': 'info', 'titulo': 'Nivel de tanque actualizado', 'detalle': 'Tanque principal - Estado operativo', 'estado': 'Registrado'},
    {'icono': '⚡', 'tipo': 'warning', 'titulo': 'Corte programado', 'detalle': 'Sector La Loma - Mañana 8:00 AM - Mantenimiento', 'estado': 'Programado'},
    {'icono': '🚨', 'tipo': 'danger', 'titulo': 'PQRS Urgente', 'detalle': 'Fuga en tubería madre El Roble - Sin resolver', 'estado': 'En proceso'},
    {'icono': '📋', 'tipo': 'info', 'titulo': 'Nueva solicitud', 'detalle': 'Gloria Muñoz - Revisión de conexión domiciliaria', 'estado': 'Pendiente'},
    {'icono': '💰', 'tipo': 'success', 'titulo': 'Pago recibido', 'detalle': 'Ana Torres - $62.000 - Hace 1 hora', 'estado': 'Completado'},
    {'icono': '🔧', 'tipo': 'warning', 'titulo': 'Mantenimiento preventivo', 'detalle': 'Tanque Principal - Limpieza programada sábado', 'estado': 'Programado'},
]

DEMO_PUBLICACIONES = [
    {
        'id': 1,
        'titulo': 'Comunicados de la Junta de Acción Comunal',
        'contenido': 'En este espacio se publicarán los avisos oficiales sobre el servicio de agua y las actividades comunitarias.',
        'activo': 1,
        'actualizado_en': 'Información general',
    },
]

DEMO_SERVICIOS_COMUNITARIOS = []
DEMO_SOLICITUDES_SERVICIOS = []

DEMO_CUENTAS = {}


# ============================================================
# ROUTES
# ============================================================

@app.route('/')
def inicio():
    db = get_db()
    organizaciones = [dict(item) for item in DEMO_ORGANIZACIONES if item.get('activo')]
    requested_organization_id = request.args.get('organizacion_id')
    if session.get('rol') == 'usuario':
        requested_organization_id = session_organization_id()
    organizacion = selected_organization(requested_organization_id, organizaciones)
    if organizacion is None and organizaciones:
        organizacion = organizaciones[0]
    publicaciones = [
        post for post in DEMO_PUBLICACIONES
        if post['activo'] and int(post.get('organizacion_id', 1)) == int(organizacion['id'])
    ] if organizacion else []
    modo_demo = db is None
    if db is not None:
        cursor = None
        try:
            cursor = db.cursor(dictionary=True)
            organizaciones = load_organizations(cursor)
            organizacion = selected_organization(requested_organization_id, organizaciones)
            if organizacion is None and organizaciones:
                organizacion = organizaciones[0]
            if organizacion:
                cursor.execute(
                    """SELECT id, titulo, contenido, activo, actualizado_en
                       FROM publicaciones
                       WHERE activo=1 AND organizacion_id=%s
                       ORDER BY actualizado_en DESC""",
                    (organizacion['id'],)
                )
                publicaciones = cursor.fetchall()
            else:
                publicaciones = []
        except Exception as e:
            print(f"Publicaciones no disponibles: {e}")
            flash('No se pudieron cargar las organizaciones y comunicados. Revisa la migración multi-organización.', 'warning')
            publicaciones = []
            modo_demo = True
        finally:
            close_db(db, cursor)
    return render_template(
        'inicio.html',
        publicaciones=publicaciones,
        organizaciones=organizaciones,
        organizacion=organizacion,
        modo_demo=modo_demo
    )


@app.route('/admin/publicaciones', methods=['GET', 'POST'])
@roles_required('administrador')
def administrar_publicaciones():
    if request.method == 'POST':
        titulo = request.form.get('titulo', '').strip()
        contenido = request.form.get('contenido', '').strip()
        publicacion_id = request.form.get('publicacion_id', '').strip()
        activo = 1 if request.form.get('activo') == '1' else 0
        if not titulo or not contenido:
            flash('El título y el contenido son obligatorios.', 'warning')
            return redirect(url_for('administrar_publicaciones'))
        if len(titulo) > 160 or len(contenido) > 5000:
            flash('El título admite hasta 160 caracteres y el comunicado hasta 5000.', 'warning')
            return redirect(url_for('administrar_publicaciones'))

        if publicacion_id:
            try:
                publicacion_id = int(publicacion_id)
            except ValueError:
                flash('La publicación seleccionada no es válida.', 'warning')
                return redirect(url_for('administrar_publicaciones'))

        db = get_db()
        if db is None:
            organizaciones = [item for item in DEMO_ORGANIZACIONES if item.get('activo')]
            organizacion = selected_organization(
                request.form.get('organizacion_id') or session.get('organizacion_id'),
                organizaciones
            )
            if organizacion is None:
                flash('Selecciona una organización válida y activa.', 'warning')
                return redirect(url_for('administrar_publicaciones'))
            if publicacion_id:
                post = next((p for p in DEMO_PUBLICACIONES if p['id'] == publicacion_id), None)
                if post is None:
                    flash('No se encontró la publicación que intentas editar.', 'warning')
                    return redirect(url_for('administrar_publicaciones'))
                post.update(titulo=titulo, contenido=contenido, activo=activo,
                            organizacion_id=int(organizacion['id']),
                            organizacion_nombre=organizacion['nombre'],
                            actualizado_en=datetime.now().strftime('%Y-%m-%d %H:%M'))
                flash('Comunicado actualizado en modo demostración.', 'success')
            else:
                DEMO_PUBLICACIONES.append({
                    'id': max((p['id'] for p in DEMO_PUBLICACIONES), default=0) + 1,
                    'titulo': titulo,
                    'contenido': contenido,
                    'activo': activo,
                    'organizacion_id': int(organizacion['id']),
                    'organizacion_nombre': organizacion['nombre'],
                    'actualizado_en': datetime.now().strftime('%Y-%m-%d %H:%M'),
                })
                flash('Comunicado publicado en modo demostración.', 'success')
            return redirect(url_for('administrar_publicaciones'))

        cursor = None
        try:
            cursor = db.cursor(dictionary=True)
            organizaciones = load_organizations(cursor)
            organizacion = selected_organization(
                request.form.get('organizacion_id'),
                organizaciones
            )
            if organizacion is None:
                flash('Selecciona una organización válida y activa.', 'warning')
                return redirect(url_for('administrar_publicaciones'))
            if publicacion_id:
                cursor.execute("SELECT id FROM publicaciones WHERE id=%s", (publicacion_id,))
                if cursor.fetchone() is None:
                    flash('No se encontró la publicación que intentas editar.', 'warning')
                    return redirect(url_for('administrar_publicaciones'))
                cursor.execute(
                    """UPDATE publicaciones
                       SET titulo=%s, contenido=%s, activo=%s, organizacion_id=%s
                       WHERE id=%s""",
                    (titulo, contenido, activo, organizacion['id'], publicacion_id)
                )
                flash('Comunicado actualizado correctamente.', 'success')
            else:
                cursor.execute(
                    """INSERT INTO publicaciones
                       (titulo, contenido, activo, organizacion_id, creado_por)
                       VALUES (%s, %s, %s, %s, %s)""",
                    (titulo, contenido, activo, organizacion['id'], session['usuario'])
                )
                flash('Comunicado publicado correctamente.', 'success')
            db.commit()
        except Exception as e:
            print(f"Guardar publicación: {e}")
            flash('No se pudo guardar. Verifica que migracion_publicaciones.sql esté aplicada.', 'error')
        finally:
            close_db(db, cursor)
        return redirect(url_for('administrar_publicaciones'))

    db = get_db()
    publicaciones = [dict(p) for p in DEMO_PUBLICACIONES]
    organizaciones = [dict(item) for item in DEMO_ORGANIZACIONES if item.get('activo')]
    publicacion = None
    modo_demo = db is None
    migration_error = False
    if db is not None:
        cursor = None
        try:
            cursor = db.cursor(dictionary=True)
            organizaciones = load_organizations(cursor)
            cursor.execute(
                """SELECT p.id, p.titulo, p.contenido, p.activo, p.creado_por,
                          p.actualizado_en, p.organizacion_id, o.nombre AS organizacion_nombre
                   FROM publicaciones p
                   JOIN organizaciones o ON o.id=p.organizacion_id
                   ORDER BY p.actualizado_en DESC"""
            )
            publicaciones = cursor.fetchall()
            editar = request.args.get('editar', '').strip()
            if editar:
                try:
                    editar_id = int(editar)
                except ValueError:
                    flash('La publicación seleccionada no es válida.', 'warning')
                else:
                    publicacion = next((p for p in publicaciones if p['id'] == editar_id), None)
                    if publicacion is None:
                        flash('No se encontró la publicación que intentas editar.', 'warning')
        except Exception as e:
            print(f"Cargar publicaciones: {e}")
            flash('No se pudo abrir la tabla de publicaciones. Aplica migracion_publicaciones.sql.', 'error')
            publicaciones = []
            migration_error = True
        finally:
            close_db(db, cursor)
    elif request.args.get('editar', '').strip():
        try:
            editar_id = int(request.args['editar'])
            publicacion = next((p for p in publicaciones if p['id'] == editar_id), None)
        except ValueError:
            flash('La publicación seleccionada no es válida.', 'warning')
        if publicacion is None:
            flash('No se encontró la publicación que intentas editar.', 'warning')

    return render_template(
        'admin_publicaciones.html',
        publicaciones=publicaciones,
        organizaciones=organizaciones,
        publicacion=publicacion,
        modo_demo=modo_demo,
        migration_error=migration_error
    )


@app.route('/dashboard')
@roles_required('administrador')
def dashboard():
    """Dashboard principal con KPIs, gráfico radial y actividad reciente"""
    db = get_db_or_fallback()
    if db is None:
        return render_template('dashboard.html',
            kpis={'usuarios': 1254, 'servicios': 412, 'recaudo': 12500000, 'pqrs': 18},
            instalados=310, en_proceso=74, cancelados=28,
            actividad=DEMO_ACTIVIDAD_RECIENTE[:5]
        )

    cursor = None
    try:
        cursor = db.cursor(dictionary=True)
        # KPIs
        cursor.execute("SELECT COUNT(*) as total FROM usuarios")
        usuarios = cursor.fetchone()['total']
        cursor.execute("SELECT COUNT(*) as total FROM asociados WHERE estado='Activo'")
        servicios = cursor.fetchone()['total']
        cursor.execute("SELECT SUM(valor) as total FROM facturas WHERE MONTH(fecha)=7 AND YEAR(fecha)=2025")
        recaudo = cursor.fetchone()['total'] or 0
        cursor.execute("SELECT COUNT(*) as total FROM pqrs WHERE estado='En proceso'")
        pqrs = cursor.fetchone()['total']

        # Instalaciones
        cursor.execute("SELECT COUNT(*) as total FROM instalaciones WHERE estado='Instalado'")
        instalados = cursor.fetchone()['total']
        cursor.execute("SELECT COUNT(*) as total FROM instalaciones WHERE estado='En proceso'")
        en_proceso = cursor.fetchone()['total']
        cursor.execute("SELECT COUNT(*) as total FROM instalaciones WHERE estado='Cancelado'")
        cancelados = cursor.fetchone()['total']

        # Actividad reciente
        cursor.execute("""SELECT * FROM actividad_reciente ORDER BY fecha DESC LIMIT 5""")
        actividad = cursor.fetchall()

        close_db(db, cursor)
        return render_template('dashboard.html',
            kpis={'usuarios': usuarios, 'servicios': servicios, 'recaudo': recaudo, 'pqrs': pqrs},
            instalados=instalados, en_proceso=en_proceso, cancelados=cancelados,
            actividad=actividad
        )
    except Exception as e:
        print(f"Dashboard fallback: {e}")
        close_db(db, cursor)
        return render_template('dashboard.html',
            kpis={'usuarios': 1254, 'servicios': 412, 'recaudo': 12500000, 'pqrs': 18},
            instalados=310, en_proceso=74, cancelados=28,
            actividad=DEMO_ACTIVIDAD_RECIENTE[:5]
        )


@app.route('/administradores', methods=['GET', 'POST'])
@roles_required('superadministrador')
def administrar_administradores():
    if request.method == 'POST':
        nombre = request.form.get('nombre', '').strip()
        usuario = request.form.get('usuario', '').strip()
        clave = request.form.get('clave', '')
        superadmin_username = os.environ.get('SUPERADMIN_USERNAME', '').strip()
        if not nombre or not usuario or not clave:
            flash('Completa el nombre, el usuario y la contraseña.', 'warning')
            return redirect(url_for('administrar_administradores'))
        if len(nombre) > 100 or len(usuario) > 80 or len(clave) < 8:
            flash('El nombre admite hasta 100 caracteres, el usuario hasta 80 y la contraseña debe tener al menos 8 caracteres.', 'warning')
            return redirect(url_for('administrar_administradores'))
        if usuario == superadmin_username:
            flash('El usuario del Superadministrador no puede asignarse a una cuenta de Administrador.', 'warning')
            return redirect(url_for('administrar_administradores'))

        db = get_db()
        if db is None:
            flash('La base de datos debe estar disponible para crear administradores.', 'error')
            return redirect(url_for('administrar_administradores'))
        cursor = None
        try:
            cursor = db.cursor()
            cursor.execute(
                """INSERT INTO administradores (usuario, nombre, clave, creado_por)
                   VALUES (%s, %s, %s, %s)""",
                (usuario, nombre, generate_password_hash(clave), session['usuario'])
            )
            db.commit()
            flash('Administrador creado correctamente.', 'success')
        except Exception as e:
            print(f"Crear administrador: {e}")
            flash('No se pudo crear el Administrador. Verifica que el usuario no exista y que la migración de roles esté aplicada.', 'error')
        finally:
            close_db(db, cursor)
        return redirect(url_for('administrar_administradores'))

    administradores = []
    auditoria = []
    migration_error = False
    db = get_db()
    if db is None:
        flash('La gestión de Administradores y la bitácora requieren conexión a la base de datos.', 'warning')
        migration_error = True
    else:
        cursor = None
        try:
            cursor = db.cursor(dictionary=True)
            cursor.execute(
                """SELECT id, usuario, nombre, activo, creado_por, creado_en
                   FROM administradores ORDER BY creado_en DESC"""
            )
            administradores = cursor.fetchall()
            cursor.execute(
                """SELECT usuario, rol, accion, metodo, ruta, codigo_respuesta, creado_en
                   FROM auditoria ORDER BY id DESC LIMIT 100"""
            )
            auditoria = cursor.fetchall()
        except Exception as e:
            print(f"Cargar administración y bitácora: {e}")
            flash('No se pudieron cargar las cuentas o la bitácora. Aplica la migración de roles y seguridad.', 'error')
            migration_error = True
        finally:
            close_db(db, cursor)
    return render_template(
        'administradores.html',
        administradores=administradores,
        auditoria=auditoria,
        migration_error=migration_error
    )


@app.route('/administradores/<int:administrador_id>/estado', methods=['POST'])
@roles_required('superadministrador')
def cambiar_estado_administrador(administrador_id):
    activo = request.form.get('activo', '').strip()
    if activo not in ('0', '1'):
        flash('Selecciona un estado válido para el Administrador.', 'warning')
        return redirect(url_for('administrar_administradores'))
    db = get_db()
    if db is None:
        flash('La base de datos debe estar disponible para cambiar el estado.', 'error')
        return redirect(url_for('administrar_administradores'))
    cursor = None
    try:
        cursor = db.cursor()
        cursor.execute(
            "SELECT id FROM administradores WHERE id=%s",
            (administrador_id,)
        )
        if cursor.fetchone() is None:
            flash('No se encontró el Administrador seleccionado.', 'warning')
            return redirect(url_for('administrar_administradores'))
        cursor.execute(
            "UPDATE administradores SET activo=%s WHERE id=%s",
            (int(activo), administrador_id)
        )
        db.commit()
        flash('Estado del Administrador actualizado.', 'success')
    except Exception as e:
        print(f"Estado de administrador: {e}")
        flash('No se pudo actualizar el estado del Administrador.', 'error')
    finally:
        close_db(db, cursor)
    return redirect(url_for('administrar_administradores'))


@app.route('/organizaciones', methods=['GET', 'POST'])
@roles_required('administrador')
def administrar_organizaciones():
    if request.method == 'POST':
        nombre = request.form.get('nombre', '').strip()
        municipio = request.form.get('municipio', '').strip()
        vereda = request.form.get('vereda', '').strip()
        if not nombre:
            flash('El nombre de la organización es obligatorio.', 'warning')
            return redirect(url_for('administrar_organizaciones'))
        if len(nombre) > 160 or len(municipio) > 100 or len(vereda) > 100:
            flash('Revisa el nombre, municipio y vereda; exceden el máximo permitido.', 'warning')
            return redirect(url_for('administrar_organizaciones'))

        db = get_db_or_fallback()
        if db is None:
            if any(item['nombre'].casefold() == nombre.casefold() for item in DEMO_ORGANIZACIONES):
                flash('Ya existe una organización con ese nombre.', 'warning')
                return redirect(url_for('administrar_organizaciones'))
            DEMO_ORGANIZACIONES.append({
                'id': max((item['id'] for item in DEMO_ORGANIZACIONES), default=0) + 1,
                'nombre': nombre,
                'municipio': municipio,
                'vereda': vereda,
                'activo': 1,
            })
            flash('Organización creada en modo demostración.', 'success')
            return redirect(url_for('administrar_organizaciones'))

        cursor = None
        try:
            cursor = db.cursor()
            cursor.execute(
                """INSERT INTO organizaciones (nombre, municipio, vereda, creado_por)
                   VALUES (%s, %s, %s, %s)""",
                (nombre, municipio, vereda, session['usuario'])
            )
            db.commit()
            flash('Organización creada correctamente.', 'success')
        except Exception as e:
            print(f"Crear organización: {e}")
            flash('No se pudo crear la organización. Verifica que el nombre sea único y la migración esté aplicada.', 'error')
        finally:
            close_db(db, cursor)
        return redirect(url_for('administrar_organizaciones'))

    organizaciones = []
    migration_error = False
    db = get_db()
    if db is None:
        organizaciones = [dict(item) for item in DEMO_ORGANIZACIONES]
    else:
        cursor = None
        try:
            cursor = db.cursor(dictionary=True)
            organizaciones = load_organizations(cursor, active_only=False)
        except Exception as e:
            print(f"Cargar organizaciones: {e}")
            flash('No se pudieron cargar las organizaciones. Aplica la migración de roles, servicios y organizaciones.', 'error')
            migration_error = True
        finally:
            close_db(db, cursor)
    return render_template(
        'organizaciones.html',
        organizaciones=organizaciones,
        migration_error=migration_error
    )


@app.route('/login', methods=['GET', 'POST'])
def login():
    if request.method == 'GET':
        if session.get('rol') in ('administrador', 'superadministrador'):
            return redirect(url_for('dashboard'))
        if session.get('rol') == 'usuario':
            return redirect(url_for('portal_usuario'))
        return render_template('acceso.html')

    usuario = request.form.get('usuario', '').strip()
    clave = request.form.get('clave', '').strip()
    rol = request.form.get('rol', '').strip()
    session.clear()
    if not usuario or not clave or rol not in ('superadministrador', 'administrador', 'usuario'):
        flash('Completa tus datos y selecciona un tipo de acceso.', 'warning')
        return redirect(url_for('login'))

    if rol == 'superadministrador':
        superadmin_username = os.environ.get('SUPERADMIN_USERNAME', '').strip()
        superadmin_password = os.environ.get('SUPERADMIN_PASSWORD', '')
        if not superadmin_username or not superadmin_password:
            flash('El Superadministrador no está configurado en el servidor.', 'error')
            return redirect(url_for('login'))
        if hmac.compare_digest(usuario, superadmin_username) and hmac.compare_digest(clave, superadmin_password):
            session['usuario'] = superadmin_username
            session['rol'] = 'superadministrador'
            return redirect(url_for('dashboard'))
        flash('Usuario o contraseña incorrectos.', 'error')
        return redirect(url_for('login'))

    if rol == 'administrador':
        admin_username = os.environ.get('ADMIN_USERNAME', 'Milena').strip()
        admin_password = os.environ.get('ADMIN_PASSWORD', '')
        if admin_username and admin_password and hmac.compare_digest(usuario, admin_username) and hmac.compare_digest(clave, admin_password):
            session['usuario'] = admin_username
            session['rol'] = 'administrador'
            return redirect(url_for('dashboard'))

        db = get_db()
        if db is None:
            flash('No se pudo validar el Administrador. La base de datos debe estar disponible para las cuentas creadas por el Superadministrador.', 'error')
            return redirect(url_for('login'))
        cursor = None
        try:
            cursor = db.cursor(dictionary=True)
            cursor.execute(
                """SELECT usuario, nombre, clave, activo
                   FROM administradores WHERE usuario=%s LIMIT 1""",
                (usuario,)
            )
            administrator = cursor.fetchone()
            if administrator and administrator['activo'] and verify_password(administrator['clave'], clave):
                session['usuario'] = administrator['usuario']
                session['nombre'] = administrator['nombre']
                session['rol'] = 'administrador'
                return redirect(url_for('dashboard'))
            flash('Usuario o contraseña incorrectos.', 'error')
        except Exception as e:
            print(f"Login de administrador: {e}")
            flash('No se pudo validar el acceso de Administrador. Verifica la migración de roles y seguridad.', 'error')
        finally:
            close_db(db, cursor)
        return redirect(url_for('login'))

    db = get_db()
    cursor = None
    if db is None:
        flash('Base de datos no disponible. Solo están disponibles las cuentas registradas durante esta sesión de demostración.', 'warning')
        account = demo_login_is_valid(usuario, clave)
        if account:
            session['usuario'] = account['nombre']
            session['documento'] = account['documento']
            session['rol'] = 'usuario'
            session['organizacion_id'] = int(account.get('organizacion_id', 1))
            session['organizacion_nombre'] = account.get('organizacion_nombre', 'Organización principal')
            return redirect(url_for('portal_usuario'))
        flash('Usuario o contraseña incorrectos.', 'error')
        return redirect(url_for('login'))

    try:
        cursor = db.cursor(dictionary=True)
        cursor.execute(
            """SELECT u.nombre, u.documento, u.clave, u.organizacion_id,
                      o.nombre AS organizacion_nombre
               FROM usuarios u
               JOIN organizaciones o ON o.id=u.organizacion_id AND o.activo=1
               WHERE u.nombre=%s OR u.documento=%s LIMIT 1""",
            (usuario, usuario)
        )
        user = cursor.fetchone()
        if not user or not verify_password(user['clave'], clave):
            flash('Usuario o contraseña incorrectos.', 'error')
            return redirect(url_for('login'))
        session['usuario'] = user['nombre']
        session['documento'] = user['documento']
        session['rol'] = 'usuario'
        session['organizacion_id'] = int(user.get('organizacion_id') or 1)
        session['organizacion_nombre'] = user.get('organizacion_nombre', 'Organización principal')
        return redirect(url_for('portal_usuario'))
    except Exception as e:
        print(f"Login failed: {e}")
        flash('No se pudo validar el acceso. Intenta de nuevo.', 'error')
        return redirect(url_for('login'))
    finally:
        close_db(db, cursor)


@app.route('/registro', methods=['GET', 'POST'])
def registro():
    if request.method == 'GET':
        db = get_db()
        if db is None:
            organizaciones = [dict(item) for item in DEMO_ORGANIZACIONES if item.get('activo')]
        else:
            cursor = None
            try:
                cursor = db.cursor(dictionary=True)
                organizaciones = load_organizations(cursor)
            except Exception as e:
                print(f"Cargar organizaciones para registro: {e}")
                flash('No se pudieron cargar las organizaciones. Aplica la migración multi-organización.', 'error')
                organizaciones = []
            finally:
                close_db(db, cursor)
        return render_template('registro.html', organizaciones=organizaciones)

    if missing_fields('nombre', 'documento', 'clave', 'confirmar_clave'):
        flash('Completa todos los campos obligatorios.', 'warning')
        return redirect(url_for('registro'))

    nombre = request.form['nombre'].strip()
    documento = request.form['documento'].strip()
    telefono = request.form.get('telefono', '').strip()
    organization_id = request.form.get('organizacion_id', '').strip()
    clave = request.form['clave']
    confirmar_clave = request.form['confirmar_clave']
    if len(clave) < 8:
        flash('La contraseña debe tener al menos 8 caracteres.', 'warning')
        return redirect(url_for('registro'))
    if clave != confirmar_clave:
        flash('Las contraseñas no coinciden.', 'warning')
        return redirect(url_for('registro'))

    clave_hash = generate_password_hash(clave)
    db = get_db()
    if db is None:
        organization = selected_organization(organization_id, [
            item for item in DEMO_ORGANIZACIONES if item.get('activo')
        ])
        if organization is None:
            flash('Selecciona una organización válida y activa.', 'warning')
            return redirect(url_for('registro'))
        if any(account['documento'] == documento for account in DEMO_CUENTAS.values()):
            flash('Ya existe una cuenta con ese documento.', 'warning')
            return redirect(url_for('registro'))
        DEMO_CUENTAS[documento] = {
            'nombre': nombre,
            'documento': documento,
            'telefono': telefono,
            'clave': clave_hash,
            'organizacion_id': int(organization['id']),
            'organizacion_nombre': organization['nombre'],
        }
        session.clear()
        session['usuario'] = nombre
        session['documento'] = documento
        session['rol'] = 'usuario'
        session['organizacion_id'] = int(organization['id'])
        session['organizacion_nombre'] = organization['nombre']
        flash('Cuenta creada. Ya puedes consultar tus servicios.', 'success')
        return redirect(url_for('portal_usuario'))

    cursor = None
    try:
        cursor = db.cursor(dictionary=True)
        organizations = load_organizations(cursor)
        organization = selected_organization(organization_id, organizations)
        if organization is None:
            flash('Selecciona una organización válida y activa.', 'warning')
            return redirect(url_for('registro'))
        cursor.execute("SELECT id FROM usuarios WHERE documento=%s", (documento,))
        existente = cursor.fetchone()
        if existente:
            flash('Ya existe una cuenta con ese documento.', 'warning')
            return redirect(url_for('registro'))
        cursor.execute(
            """INSERT INTO usuarios
               (nombre, documento, organizacion_id, telefono, clave)
               VALUES (%s, %s, %s, %s, %s)""",
            (nombre, documento, organization['id'], telefono, clave_hash)
        )
        db.commit()
        session.clear()
        session['usuario'] = nombre
        session['documento'] = documento
        session['rol'] = 'usuario'
        session['organizacion_id'] = int(organization['id'])
        session['organizacion_nombre'] = organization['nombre']
        flash('Cuenta creada. Ya puedes consultar tus servicios.', 'success')
        return redirect(url_for('portal_usuario'))
    except Exception as e:
        print(f"Registro de usuario: {e}")
        flash('No se pudo completar el registro. Aplica migracion_publicaciones.sql para ampliar el campo de contraseña y vuelve a intentar.', 'error')
        return redirect(url_for('registro'))
    finally:
        close_db(db, cursor)


@app.route('/nuevo-asociado', methods=['GET', 'POST'])
@roles_required('administrador')
def nuevo_asociado():
    if request.method == 'GET':
        db = get_db_or_fallback()
        tarifa_mensual = DEFAULT_TARIFF_MONTHLY
        organizaciones = [dict(item) for item in DEMO_ORGANIZACIONES if item.get('activo')]
        if db is not None:
            cursor = None
            try:
                cursor = db.cursor(dictionary=True)
                organizaciones = load_organizations(cursor)
                cursor.execute("SELECT tarifa_mensual FROM configuracion_facturacion WHERE id=1")
                setting = cursor.fetchone()
                if setting:
                    tarifa_mensual = int(setting['tarifa_mensual'])
            except Exception as e:
                print(f"Tarifa de registro de asociado: {e}")
                flash('No se pudo consultar la tarifa vigente.', 'error')
            finally:
                close_db(db, cursor)
        return render_template(
            'nuevo_asociado.html',
            tarifa_mensual=tarifa_mensual,
            organizaciones=organizaciones
        )

    required = missing_fields('nombre', 'documento')
    if required:
        flash('Completa el nombre y el documento del asociado.', 'warning')
        return redirect(url_for('nuevo_asociado'))

    nombre = request.form['nombre'].strip()
    documento = request.form['documento'].strip()
    telefono = request.form.get('telefono', '').strip()
    vereda = request.form.get('vereda', '').strip()
    organization_id = request.form.get('organizacion_id', '').strip()
    frecuencia_pago = request.form.get('frecuencia_pago', '').strip()
    try:
        viviendas = parse_viviendas(request.form.getlist('viviendas[]'), required=True)
    except ValueError as e:
        flash(str(e), 'warning')
        return redirect(url_for('nuevo_asociado'))
    if frecuencia_pago not in PAYMENT_FREQUENCIES:
        flash('Selecciona una frecuencia de pago válida.', 'warning')
        return redirect(url_for('nuevo_asociado'))

    db = get_db_or_fallback()
    if db is None:
        organizacion = selected_organization(
            organization_id or session.get('organizacion_id'),
            [item for item in DEMO_ORGANIZACIONES if item.get('activo')]
        )
        if organizacion is None:
            flash('Selecciona una organización válida y activa.', 'warning')
            return redirect(url_for('nuevo_asociado'))
        if any(user['documento'] == documento for user in DEMO_USUARIOS):
            flash('Ya existe un asociado con ese documento.', 'warning')
            return redirect(url_for('nuevo_asociado'))
        DEMO_USUARIOS.append({
            'id': max(user['id'] for user in DEMO_USUARIOS) + 1,
            'nombre': nombre,
            'documento': documento,
            'telefono': telefono,
            'vereda': vereda,
            'viviendas': viviendas,
            'frecuencia_pago': frecuencia_pago,
            'estado': 'Activo',
            'ultimo_pago': '—',
            'organizacion_id': int(organizacion['id']),
            'organizacion_nombre': organizacion['nombre'],
        })
        flash('Asociado registrado en modo demostración.', 'success')
        return redirect(url_for('nuevo_asociado'))

    cursor = None
    try:
        cursor = db.cursor(dictionary=True)
        organizaciones = load_organizations(cursor)
        organizacion = selected_organization(organization_id, organizaciones)
        if organizacion is None:
            flash('Selecciona una organización válida y activa.', 'warning')
            return redirect(url_for('nuevo_asociado'))
        cursor.execute("SELECT id FROM asociados WHERE documento=%s", (documento,))
        if cursor.fetchone():
            flash('Ya existe un asociado con ese documento.', 'warning')
            close_db(db, cursor)
            return redirect(url_for('nuevo_asociado'))
        db.start_transaction()
        cursor.execute(
            """INSERT INTO asociados
               (nombre, documento, organizacion_id, telefono, vereda, frecuencia_pago, estado)
               VALUES (%s, %s, %s, %s, %s, %s, 'Activo')""",
            (nombre, documento, organizacion['id'], telefono, vereda, frecuencia_pago)
        )
        asociado_id = cursor.lastrowid
        cursor.executemany(
            "INSERT INTO viviendas (asociado_id, identificador) VALUES (%s, %s)",
            [(asociado_id, vivienda) for vivienda in viviendas]
        )
        db.commit()
        flash('Asociado registrado correctamente.', 'success')
    except Exception as e:
        db.rollback()
        print(f"Nuevo asociado: {e}")
        flash('No se pudo registrar el asociado. Verifica que la migración de viviendas esté aplicada.', 'error')
    finally:
        close_db(db, cursor)
    return redirect(url_for('nuevo_asociado'))


@app.route('/asociados/<int:asociado_id>/viviendas', methods=['POST'])
@roles_required('administrador')
def actualizar_viviendas(asociado_id):
    frecuencia_pago = request.form.get('frecuencia_pago', '').strip()
    try:
        viviendas = parse_viviendas(request.form.get('viviendas', '').splitlines())
    except ValueError as e:
        flash(str(e), 'warning')
        return redirect(url_for('productos'))
    if frecuencia_pago not in PAYMENT_FREQUENCIES:
        flash('Selecciona una frecuencia de pago válida.', 'warning')
        return redirect(url_for('productos'))

    db = get_db_or_fallback()
    if db is None:
        asociado = next((a for a in DEMO_USUARIOS if a['id'] == asociado_id), None)
        if asociado is None:
            flash('No se encontró el asociado.', 'warning')
        else:
            asociado['viviendas'] = viviendas
            asociado['frecuencia_pago'] = frecuencia_pago
            flash('Viviendas y frecuencia de pago actualizadas en modo demostración.', 'success')
        return redirect(url_for('productos'))

    cursor = None
    try:
        cursor = db.cursor()
        cursor.execute("SELECT id FROM asociados WHERE id=%s", (asociado_id,))
        if cursor.fetchone() is None:
            flash('No se encontró el asociado.', 'warning')
            return redirect(url_for('productos'))
        db.start_transaction()
        cursor.execute(
            "UPDATE asociados SET frecuencia_pago=%s WHERE id=%s",
            (frecuencia_pago, asociado_id)
        )
        cursor.execute("DELETE FROM viviendas WHERE asociado_id=%s", (asociado_id,))
        if viviendas:
            cursor.executemany(
                "INSERT INTO viviendas (asociado_id, identificador) VALUES (%s, %s)",
                [(asociado_id, vivienda) for vivienda in viviendas]
            )
        db.commit()
        flash('Viviendas y frecuencia de pago actualizadas.', 'success')
    except Exception as e:
        db.rollback()
        print(f"Actualizar viviendas: {e}")
        flash('No se pudieron guardar las viviendas. Revisa la migración de facturación.', 'error')
    finally:
        close_db(db, cursor)
    return redirect(url_for('productos'))


@app.route('/asociados/<int:asociado_id>/estado', methods=['POST'])
@roles_required('administrador')
def cambiar_estado_asociado(asociado_id):
    estado = request.form.get('estado', '').strip()
    if estado not in ('Activo', 'Suspendido'):
        flash('Selecciona un estado válido para el servicio.', 'warning')
        return redirect(url_for('productos'))

    db = get_db_or_fallback()
    if db is None:
        asociado = next((item for item in DEMO_USUARIOS if item['id'] == asociado_id), None)
        if asociado is None:
            flash('No se encontró el asociado.', 'warning')
        else:
            asociado['estado'] = estado
            flash(f"Servicio {estado.lower()} en modo demostración.", 'success')
        return redirect(url_for('productos'))

    cursor = None
    try:
        cursor = db.cursor()
        cursor.execute("SELECT id FROM asociados WHERE id=%s", (asociado_id,))
        if cursor.fetchone() is None:
            flash('No se encontró el asociado.', 'warning')
        else:
            cursor.execute(
                "UPDATE asociados SET estado=%s WHERE id=%s",
                (estado, asociado_id)
            )
            db.commit()
            flash(f"Servicio {estado.lower()} correctamente.", 'success')
    except Exception as e:
        print(f"Estado del servicio del asociado: {e}")
        flash('No se pudo actualizar el estado del servicio.', 'error')
    finally:
        close_db(db, cursor)
    return redirect(url_for('productos'))


@app.route('/mi-cuenta')
@roles_required('usuario')
def mi_cuenta():
    documento = session.get('documento')
    if not documento:
        flash('Tu sesión no tiene un documento asociado. Vuelve a ingresar.', 'warning')
        return redirect(url_for('login'))

    db = get_db_or_fallback()
    tarifa_mensual = DEFAULT_TARIFF_MONTHLY
    asociado = None
    if db is None:
        accounts = load_demo_billing_accounts(
            tarifa_mensual,
            documento,
            session_organization_id()
        )
        asociado = accounts[0] if accounts else None
    else:
        cursor = None
        try:
            cursor = db.cursor(dictionary=True)
            cursor.execute("SELECT tarifa_mensual FROM configuracion_facturacion WHERE id=1")
            setting = cursor.fetchone()
            tarifa_mensual = int(setting['tarifa_mensual']) if setting else DEFAULT_TARIFF_MONTHLY
            accounts = load_billing_accounts(
                cursor,
                tarifa_mensual,
                documento,
                session_organization_id()
            )
            asociado = accounts[0] if accounts else None
        except Exception as e:
            print(f"Cuenta del asociado: {e}")
            flash('No se pudo cargar el estado de cuenta. Verifica la migración de facturación.', 'error')
        finally:
            close_db(db, cursor)

    return render_template(
        'mi_cuenta.html',
        asociado=asociado,
        tarifa_mensual=tarifa_mensual
    )


@app.route('/radicar-pqr', methods=['GET', 'POST'])
@roles_required('usuario')
def radicar_pqr():
    if request.method == 'GET':
        return render_template('radicar_pqr.html')

    if missing_fields('tipo', 'asunto'):
        flash('Selecciona el tipo de PQR y describe el motivo.', 'warning')
        return redirect(url_for('radicar_pqr'))

    tipo = request.form['tipo'].strip()
    asunto = request.form['asunto'].strip()
    sector = request.form.get('sector', '').strip()
    prioridad = request.form.get('prioridad', 'Media').strip()
    tipos_validos = ('Petición', 'Queja', 'Reclamo', 'Solicitud de Reparación')
    prioridades_validas = ('Baja', 'Media', 'Alta', 'Crítica')
    if tipo not in tipos_validos or prioridad not in prioridades_validas:
        flash('Revisa el tipo de PQR y la prioridad seleccionados.', 'warning')
        return redirect(url_for('radicar_pqr'))
    if len(asunto) > 200:
        flash('El asunto y la descripción pueden tener hasta 200 caracteres.', 'warning')
        return redirect(url_for('radicar_pqr'))

    db = get_db_or_fallback()
    if db is None:
        codigo = f"P-{len(DEMO_PQRS) + 1:03d}"
        DEMO_PQRS.append({
            'codigo': codigo,
            'tipo': tipo,
            'asunto': asunto,
            'sector': sector,
            'usuario_documento': session.get('documento'),
            'organizacion_id': session_organization_id(),
            'organizacion_nombre': session.get('organizacion_nombre', 'Organización principal'),
            'descripcion': asunto,
            'prioridad': prioridad,
            'fecha': datetime.now().strftime('%Y-%m-%d'),
            'estado': 'Pendiente',
            'responsable': 'Por asignar',
        })
        flash(f'PQR radicada en modo demostración. Código: {codigo}.', 'success')
        return redirect(url_for('radicar_pqr'))

    cursor = None
    try:
        cursor = db.cursor(dictionary=True)
        cursor.execute("SELECT COUNT(*) AS total FROM pqrs")
        codigo = f"P-{cursor.fetchone()['total'] + 1:03d}"
        cursor.execute(
            """INSERT INTO pqrs
               (codigo, tipo, asunto, sector, prioridad, estado, fecha,
                usuario_documento, organizacion_id)
               VALUES (%s, %s, %s, %s, %s, 'Pendiente', CURDATE(), %s, %s)""",
            (
                codigo,
                tipo,
                asunto,
                sector,
                prioridad,
                session.get('documento'),
                session_organization_id()
            )
        )
        db.commit()
        flash(f'PQR radicada correctamente. Código: {codigo}.', 'success')
    except Exception as e:
        print(f"Radicar PQR: {e}")
        flash('No se pudo radicar la PQR. Verifica que esté aplicada migracion_pqrs_usuario.sql.', 'error')
    finally:
        close_db(db, cursor)
    return redirect(url_for('radicar_pqr'))


@app.route('/logout')
def logout():
    session.clear()
    return redirect(url_for('inicio'))


@app.route('/productos')
@app.route('/asociados')
@roles_required('administrador')
def productos():
    """Asociados, viviendas y frecuencia de pago."""
    db = get_db_or_fallback()
    if db is None:
        asociados = load_demo_billing_accounts(DEMO_TARIFF_MONTHLY)
        veredas = {}
        frecuencias_pago = {}
        for asociado in asociados:
            veredas[asociado['vereda']] = veredas.get(asociado['vereda'], 0) + 1
            frecuencia = asociado['frecuencia_pago']
            frecuencias_pago[frecuencia] = frecuencias_pago.get(frecuencia, 0) + 1
        return render_template('productos.html',
            asociados=asociados,
            veredas=veredas,
            frecuencias_pago=frecuencias_pago
        )

    cursor = None
    try:
        cursor = db.cursor(dictionary=True)
        cursor.execute("SELECT tarifa_mensual FROM configuracion_facturacion WHERE id=1")
        setting = cursor.fetchone()
        tarifa_mensual = int(setting['tarifa_mensual']) if setting else DEFAULT_TARIFF_MONTHLY
        asociados = load_billing_accounts(cursor, tarifa_mensual)
        cursor.execute("SELECT vereda, COUNT(*) as total FROM asociados GROUP BY vereda")
        veredas = {row['vereda'] or 'Sin vereda': row['total'] for row in cursor.fetchall()}
        frecuencias_pago = {}
        for asociado in asociados:
            frecuencia = asociado['frecuencia_pago']
            frecuencias_pago[frecuencia] = frecuencias_pago.get(frecuencia, 0) + 1

        close_db(db, cursor)
        return render_template('productos.html',
            asociados=asociados,
            veredas=veredas,
            frecuencias_pago=frecuencias_pago
        )
    except Exception as e:
        print(f"Productos fallback: {e}")
        close_db(db, cursor)
        asociados = load_demo_billing_accounts(DEMO_TARIFF_MONTHLY)
        veredas = {}
        frecuencias_pago = {}
        for asociado in asociados:
            veredas[asociado['vereda']] = veredas.get(asociado['vereda'], 0) + 1
            frecuencia = asociado['frecuencia_pago']
            frecuencias_pago[frecuencia] = frecuencias_pago.get(frecuencia, 0) + 1
        return render_template('productos.html',
            asociados=asociados,
            veredas=veredas,
            frecuencias_pago=frecuencias_pago
        )


@app.route('/agua')
@roles_required('administrador', 'usuario')
def agua():
    """Estado operativo de tanques, caudal y calidad del agua."""
    db = get_db_or_fallback()
    if db is None:
        return render_template('agua2.html', telemetria=DEMO_TELEMETRIA)

    cursor = None
    try:
        cursor = db.cursor(dictionary=True)
        es_administrador = session.get('rol') in ('administrador', 'superadministrador')
        query = "SELECT * FROM telemetria ORDER BY id DESC LIMIT 1"
        if not es_administrador:
            query = (
                "SELECT * FROM telemetria WHERE organizacion_id=%s "
                "ORDER BY id DESC LIMIT 1"
            )
            cursor.execute(query, (session_organization_id(),))
        else:
            cursor.execute(query)
        telemetria = cursor.fetchone() or DEMO_TELEMETRIA
        close_db(db, cursor)
        return render_template('agua2.html', telemetria=telemetria)
    except Exception as e:
        print(f"Agua fallback: {e}")
        close_db(db, cursor)
        return render_template('agua2.html', telemetria=DEMO_TELEMETRIA)


@app.route('/avisos')
@roles_required('usuario')
def avisos_usuario():
    return redirect(url_for('inicio') + '#notice-heading')


@app.route('/portal-usuario')
@roles_required('usuario')
def portal_usuario():
    return render_template('portal_usuario.html')


@app.route('/servicios-comunitarios')
@roles_required('administrador', 'usuario')
def servicios_comunitarios():
    es_administrador = session.get('rol') in ('administrador', 'superadministrador')
    documento = session.get('documento')
    if not es_administrador and not documento:
        flash('Tu sesión no tiene un documento asociado. Vuelve a ingresar.', 'warning')
        return redirect(url_for('login'))

    servicios = []
    solicitudes = []
    organizaciones = [dict(item) for item in DEMO_ORGANIZACIONES if item.get('activo')]
    migration_error = False
    db = get_db_or_fallback()
    if db is None:
        servicios = [
            dict(servicio) for servicio in DEMO_SERVICIOS_COMUNITARIOS
            if (es_administrador or servicio['activo'])
            and (
                es_administrador
                or int(servicio.get('organizacion_id', 1)) == session_organization_id()
            )
        ]
        solicitudes = [
            dict(solicitud) for solicitud in DEMO_SOLICITUDES_SERVICIOS
            if (
                es_administrador
                or (
                    solicitud['usuario_documento'] == documento
                    and int(solicitud.get('organizacion_id', 1)) == session_organization_id()
                )
            )
        ]
        organization_names = {
            int(item['id']): item['nombre'] for item in organizaciones
        }
        service_organizations = {
            int(item['id']): int(item.get('organizacion_id', 1))
            for item in DEMO_SERVICIOS_COMUNITARIOS
        }
        for servicio in servicios:
            organization_id = int(servicio.get('organizacion_id', 1))
            servicio.setdefault(
                'organizacion_nombre',
                organization_names.get(organization_id, 'Organización principal')
            )
        for solicitud in solicitudes:
            organization_id = int(solicitud.get(
                'organizacion_id',
                service_organizations.get(int(solicitud.get('servicio_id', 0)), 1)
            ))
            solicitud.setdefault(
                'organizacion_nombre',
                organization_names.get(organization_id, 'Organización principal')
            )
    else:
        cursor = None
        try:
            cursor = db.cursor(dictionary=True)
            organizaciones = load_organizations(cursor)
            if es_administrador:
                cursor.execute(
                    """SELECT s.id, s.titulo, s.descripcion, s.activo,
                              s.organizacion_id, o.nombre AS organizacion_nombre
                       FROM servicios_comunitarios s
                       JOIN organizaciones o ON o.id=s.organizacion_id
                       ORDER BY s.creado_en DESC"""
                )
            else:
                cursor.execute(
                    """SELECT s.id, s.titulo, s.descripcion, s.activo,
                              s.organizacion_id, o.nombre AS organizacion_nombre
                       FROM servicios_comunitarios s
                       JOIN organizaciones o ON o.id=s.organizacion_id
                       WHERE s.activo=1 AND s.organizacion_id=%s
                       ORDER BY s.creado_en DESC""",
                    (session_organization_id(),)
                )
            servicios = cursor.fetchall()
            solicitudes_query = """SELECT r.id, r.usuario_documento, r.detalle, r.estado,
                                          r.creado_en, s.titulo AS servicio_titulo,
                                          o.nombre AS organizacion_nombre
                                   FROM solicitudes_servicios r
                                   JOIN servicios_comunitarios s ON s.id=r.servicio_id
                                   JOIN organizaciones o ON o.id=s.organizacion_id"""
            if es_administrador:
                cursor.execute(
                    solicitudes_query + " ORDER BY r.creado_en DESC"
                )
            else:
                cursor.execute(
                    solicitudes_query
                    + """ WHERE r.usuario_documento=%s AND s.organizacion_id=%s
                          ORDER BY r.creado_en DESC""",
                    (documento, session_organization_id())
                )
            solicitudes = cursor.fetchall()
        except Exception as e:
            print(f"Cargar servicios comunitarios: {e}")
            flash('No se pudieron cargar los servicios. Verifica la migración de servicios comunitarios.', 'error')
            migration_error = True
            servicios = []
            solicitudes = []
        finally:
            close_db(db, cursor)

    return render_template(
        'servicios_comunitarios.html',
        servicios=servicios,
        solicitudes=solicitudes,
        organizaciones=organizaciones,
        es_administrador=es_administrador,
        migration_error=migration_error
    )


@app.route('/servicios-comunitarios/publicar', methods=['POST'])
@roles_required('administrador')
def publicar_servicio_comunitario():
    titulo = request.form.get('titulo', '').strip()
    descripcion = request.form.get('descripcion', '').strip()
    if not titulo or not descripcion:
        flash('El título y la descripción del servicio son obligatorios.', 'warning')
        return redirect(url_for('servicios_comunitarios'))
    if len(titulo) > 160 or len(descripcion) > 2000:
        flash('El título admite hasta 160 caracteres y la descripción hasta 2000.', 'warning')
        return redirect(url_for('servicios_comunitarios'))

    db = get_db_or_fallback()
    if db is None:
        organizacion = selected_organization(
            request.form.get('organizacion_id') or session.get('organizacion_id'),
            [item for item in DEMO_ORGANIZACIONES if item.get('activo')]
        )
        if organizacion is None:
            flash('Selecciona una organización válida y activa.', 'warning')
            return redirect(url_for('servicios_comunitarios'))
        DEMO_SERVICIOS_COMUNITARIOS.append({
            'id': max((item['id'] for item in DEMO_SERVICIOS_COMUNITARIOS), default=0) + 1,
            'titulo': titulo,
            'descripcion': descripcion,
            'activo': 1 if request.form.get('activo') == '1' else 0,
            'organizacion_id': int(organizacion['id']),
            'organizacion_nombre': organizacion['nombre'],
        })
        flash('Servicio comunitario creado en modo demostración.', 'success')
        return redirect(url_for('servicios_comunitarios'))

    cursor = None
    try:
        cursor = db.cursor(dictionary=True)
        organizaciones = load_organizations(cursor)
        organizacion = selected_organization(
            request.form.get('organizacion_id'),
            organizaciones
        )
        if organizacion is None:
            flash('Selecciona una organización válida y activa.', 'warning')
            return redirect(url_for('servicios_comunitarios'))
        cursor.execute(
            """INSERT INTO servicios_comunitarios
               (organizacion_id, titulo, descripcion, activo, creado_por)
               VALUES (%s, %s, %s, %s, %s)""",
            (
                organizacion['id'],
                titulo,
                descripcion,
                1 if request.form.get('activo') == '1' else 0,
                session['usuario']
            )
        )
        db.commit()
        flash('Servicio comunitario publicado correctamente.', 'success')
    except Exception as e:
        print(f"Publicar servicio comunitario: {e}")
        flash('No se pudo publicar el servicio. Verifica la migración de servicios comunitarios.', 'error')
    finally:
        close_db(db, cursor)
    return redirect(url_for('servicios_comunitarios'))


@app.route('/servicios-comunitarios/<int:servicio_id>/estado', methods=['POST'])
@roles_required('administrador')
def cambiar_estado_servicio_comunitario(servicio_id):
    activo = request.form.get('activo', '').strip()
    if activo not in ('0', '1'):
        flash('Selecciona un estado válido para el servicio comunitario.', 'warning')
        return redirect(url_for('servicios_comunitarios'))

    db = get_db_or_fallback()
    if db is None:
        servicio = next((item for item in DEMO_SERVICIOS_COMUNITARIOS if item['id'] == servicio_id), None)
        if servicio is None:
            flash('No se encontró el servicio comunitario.', 'warning')
        else:
            servicio['activo'] = int(activo)
            flash('Estado del servicio comunitario actualizado.', 'success')
        return redirect(url_for('servicios_comunitarios'))

    cursor = None
    try:
        cursor = db.cursor()
        cursor.execute("SELECT id FROM servicios_comunitarios WHERE id=%s", (servicio_id,))
        if cursor.fetchone() is None:
            flash('No se encontró el servicio comunitario.', 'warning')
        else:
            cursor.execute(
                "UPDATE servicios_comunitarios SET activo=%s WHERE id=%s",
                (int(activo), servicio_id)
            )
            db.commit()
            flash('Estado del servicio comunitario actualizado.', 'success')
    except Exception as e:
        print(f"Estado del servicio comunitario: {e}")
        flash('No se pudo actualizar el estado del servicio comunitario.', 'error')
    finally:
        close_db(db, cursor)
    return redirect(url_for('servicios_comunitarios'))


@app.route('/servicios-comunitarios/solicitar', methods=['POST'])
@roles_required('usuario')
def solicitar_servicio_comunitario():
    documento = session.get('documento')
    if not documento:
        flash('Tu sesión no tiene un documento asociado. Vuelve a ingresar.', 'warning')
        return redirect(url_for('login'))
    try:
        servicio_id = int(request.form.get('servicio_id', ''))
    except ValueError:
        flash('Selecciona un servicio comunitario válido.', 'warning')
        return redirect(url_for('servicios_comunitarios'))
    detalle = request.form.get('detalle', '').strip()
    if len(detalle) > 500:
        flash('El detalle de la solicitud admite hasta 500 caracteres.', 'warning')
        return redirect(url_for('servicios_comunitarios'))

    db = get_db_or_fallback()
    if db is None:
        servicio = next(
            (item for item in DEMO_SERVICIOS_COMUNITARIOS
             if item['id'] == servicio_id and item['activo']
             and int(item.get('organizacion_id', 1)) == session_organization_id()),
            None
        )
        if servicio is None:
            flash('El servicio seleccionado no está disponible.', 'warning')
            return redirect(url_for('servicios_comunitarios'))
        DEMO_SOLICITUDES_SERVICIOS.append({
            'id': max((item['id'] for item in DEMO_SOLICITUDES_SERVICIOS), default=0) + 1,
            'servicio_id': servicio_id,
            'servicio_titulo': servicio['titulo'],
            'usuario_documento': documento,
            'organizacion_id': session_organization_id(),
            'detalle': detalle,
            'estado': 'Pendiente',
            'creado_en': datetime.now().strftime('%Y-%m-%d %H:%M'),
        })
        flash('Solicitud comunitaria registrada en modo demostración.', 'success')
        return redirect(url_for('servicios_comunitarios'))

    cursor = None
    try:
        cursor = db.cursor(dictionary=True)
        cursor.execute(
            """SELECT id FROM servicios_comunitarios
               WHERE id=%s AND activo=1 AND organizacion_id=%s""",
            (servicio_id, session_organization_id())
        )
        if cursor.fetchone() is None:
            flash('El servicio seleccionado no está disponible.', 'warning')
            return redirect(url_for('servicios_comunitarios'))
        cursor.execute(
            """INSERT INTO solicitudes_servicios
               (servicio_id, usuario_documento, detalle)
               VALUES (%s, %s, %s)""",
            (servicio_id, documento, detalle)
        )
        db.commit()
        flash('Solicitud comunitaria registrada correctamente.', 'success')
    except Exception as e:
        print(f"Solicitar servicio comunitario: {e}")
        flash('No se pudo registrar la solicitud. Verifica la migración de servicios comunitarios.', 'error')
    finally:
        close_db(db, cursor)
    return redirect(url_for('servicios_comunitarios'))


@app.route('/solicitudes-servicios/<int:solicitud_id>/estado', methods=['POST'])
@roles_required('administrador')
def cambiar_estado_solicitud_servicio(solicitud_id):
    estado = request.form.get('estado', '').strip()
    estados_validos = ('Pendiente', 'Aprobada', 'Rechazada', 'Completada')
    if estado not in estados_validos:
        flash('Selecciona un estado válido para la solicitud.', 'warning')
        return redirect(url_for('servicios_comunitarios'))

    db = get_db_or_fallback()
    if db is None:
        solicitud = next(
            (item for item in DEMO_SOLICITUDES_SERVICIOS if item['id'] == solicitud_id),
            None
        )
        if solicitud is None:
            flash('No se encontró la solicitud comunitaria.', 'warning')
        else:
            solicitud['estado'] = estado
            flash('Estado de la solicitud comunitaria actualizado.', 'success')
        return redirect(url_for('servicios_comunitarios'))

    cursor = None
    try:
        cursor = db.cursor()
        cursor.execute(
            "SELECT id FROM solicitudes_servicios WHERE id=%s",
            (solicitud_id,)
        )
        if cursor.fetchone() is None:
            flash('No se encontró la solicitud comunitaria.', 'warning')
        else:
            cursor.execute(
                "UPDATE solicitudes_servicios SET estado=%s WHERE id=%s",
                (estado, solicitud_id)
            )
            db.commit()
            flash('Estado de la solicitud comunitaria actualizado.', 'success')
    except Exception as e:
        print(f"Estado de solicitud comunitaria: {e}")
        flash('No se pudo actualizar el estado de la solicitud comunitaria.', 'error')
    finally:
        close_db(db, cursor)
    return redirect(url_for('servicios_comunitarios'))


@app.route('/mis-facturas')
@roles_required('usuario')
def mis_facturas():
    documento = session.get('documento')
    if not documento:
        flash('Tu sesión no tiene un documento asociado. Vuelve a ingresar.', 'warning')
        return redirect(url_for('login'))

    db = get_db_or_fallback()
    facturas = [
        factura for factura in DEMO_FACTURAS
        if str(factura.get('documento', '')) == str(documento)
        and int(factura.get('organizacion_id', 1)) == session_organization_id()
    ]
    if db is not None:
        cursor = None
        try:
            cursor = db.cursor(dictionary=True)
            cursor.execute(
                """SELECT numero, fecha, periodo, valor, estado, fecha_pago, metodo
                   FROM facturas
                   WHERE documento=%s AND organizacion_id=%s
                   ORDER BY fecha DESC, id DESC""",
                (documento, session_organization_id())
            )
            facturas = cursor.fetchall()
        except Exception as e:
            print(f"Facturas del usuario: {e}")
            flash('No se pudieron cargar tus facturas.', 'error')
            facturas = []
        finally:
            close_db(db, cursor)
    return render_template('mis_facturas.html', facturas=facturas)


@app.route('/mis-facturas/<string:numero>/comprobante')
@roles_required('usuario')
def comprobante_pago(numero):
    documento = session.get('documento')
    if not documento:
        flash('Tu sesión no tiene un documento asociado. Vuelve a ingresar.', 'warning')
        return redirect(url_for('login'))

    db = get_db_or_fallback()
    factura = next(
        (
            item for item in DEMO_FACTURAS
            if item.get('numero') == numero
            and str(item.get('documento', '')) == str(documento)
            and int(item.get('organizacion_id', 1)) == session_organization_id()
            and item.get('estado') == 'Pagada'
        ),
        None
    )
    if db is not None:
        cursor = None
        try:
            cursor = db.cursor(dictionary=True)
            cursor.execute(
                """SELECT numero, asociado, documento, fecha, periodo, valor,
                          fecha_pago, metodo
                   FROM facturas
                   WHERE numero=%s AND documento=%s AND organizacion_id=%s
                     AND estado='Pagada'
                   LIMIT 1""",
                (numero, documento, session_organization_id())
            )
            factura = cursor.fetchone()
        except Exception as e:
            print(f"Comprobante de pago: {e}")
            flash('No se pudo consultar el comprobante.', 'error')
            factura = None
        finally:
            close_db(db, cursor)

    if factura is None:
        flash('No se encontró un comprobante pagado para esa factura.', 'warning')
        return redirect(url_for('mis_facturas'))
    return render_template('comprobante_pago.html', factura=factura)


@app.route('/mis-pqrs')
@roles_required('usuario')
def mis_pqrs():
    documento = session.get('documento')
    if not documento:
        flash('Tu sesión no tiene un documento asociado. Vuelve a ingresar.', 'warning')
        return redirect(url_for('login'))

    db = get_db_or_fallback()
    solicitudes = [
        solicitud for solicitud in DEMO_PQRS
        if str(solicitud.get('usuario_documento', '')) == str(documento)
        and int(solicitud.get('organizacion_id', 1)) == session_organization_id()
    ]
    if db is not None:
        cursor = None
        try:
            cursor = db.cursor(dictionary=True)
            cursor.execute(
                """SELECT codigo, tipo, asunto, sector, prioridad, fecha, estado
                   FROM pqrs
                   WHERE usuario_documento=%s AND organizacion_id=%s
                   ORDER BY id DESC""",
                (documento, session_organization_id())
            )
            solicitudes = cursor.fetchall()
        except Exception as e:
            print(f"PQR del usuario: {e}")
            flash('No se pudieron cargar tus PQR. Verifica la migración de PQRS por usuario.', 'error')
            solicitudes = []
        finally:
            close_db(db, cursor)
    return render_template('mis_pqrs.html', solicitudes=solicitudes)


@app.route('/indicadores-usuario')
@roles_required('usuario')
def indicadores_usuario():
    db = get_db_or_fallback()
    telemetria = DEMO_TELEMETRIA
    if db is not None:
        cursor = None
        try:
            cursor = db.cursor(dictionary=True)
            cursor.execute(
                """SELECT * FROM telemetria
                   WHERE organizacion_id=%s ORDER BY id DESC LIMIT 1""",
                (session_organization_id(),)
            )
            telemetria = cursor.fetchone() or DEMO_TELEMETRIA
        except Exception as e:
            print(f"Indicadores de usuario: {e}")
            flash('No se pudieron cargar los indicadores del agua.', 'error')
        finally:
            close_db(db, cursor)
    return render_template('indicadores_usuario.html', telemetria=telemetria)


@app.route('/facturacion', methods=['GET', 'POST'])
@roles_required('administrador')
def facturacion():
    """Tarifas por vivienda, cobros recurrentes e historial de pagos."""
    global DEMO_TARIFF_MONTHLY
    db = get_db_or_fallback()
    if db is None:
        if request.method == 'POST':
            action = request.form.get('action', '')
            if action == 'update_tariff':
                try:
                    tarifa = int(request.form.get('tarifa_mensual', ''))
                    if tarifa <= 0 or tarifa % 2:
                        raise ValueError
                except ValueError:
                    flash('La tarifa mensual debe ser un valor entero, positivo y par para calcular la quincena.', 'warning')
                else:
                    DEMO_TARIFF_MONTHLY = tarifa
                    flash('Tarifa actualizada en modo demostración.', 'success')
            elif action == 'add_charge':
                descripcion = request.form.get('descripcion', '').strip()
                try:
                    asociado_id = int(request.form.get('asociado_id', ''))
                    valor = int(request.form.get('valor', ''))
                except ValueError:
                    flash('Selecciona un asociado y un valor válido.', 'warning')
                else:
                    asociado = next((a for a in DEMO_USUARIOS if a['id'] == asociado_id), None)
                    if not descripcion or len(descripcion) > 160 or valor <= 0 or asociado is None:
                        flash('Completa una descripción válida y un valor mayor que cero.', 'warning')
                    else:
                        DEMO_CARGOS_RECURRENTES.append({
                            'id': max((c['id'] for c in DEMO_CARGOS_RECURRENTES), default=0) + 1,
                            'asociado_id': asociado_id,
                            'descripcion': descripcion,
                            'valor': valor,
                            'activo': 1,
                        })
                        flash('Aporte recurrente agregado en modo demostración.', 'success')
            elif action == 'deactivate_charge':
                try:
                    cargo_id = int(request.form.get('cargo_id', ''))
                except ValueError:
                    flash('El aporte seleccionado no es válido.', 'warning')
                else:
                    cargo = next((c for c in DEMO_CARGOS_RECURRENTES if c['id'] == cargo_id), None)
                    if cargo:
                        cargo['activo'] = 0
                        flash('Aporte recurrente retirado en modo demostración.', 'success')
                    else:
                        flash('No se encontró el aporte.', 'warning')
            elif action == 'pay_invoice':
                try:
                    invoice_id = int(request.form.get('id_factura', ''))
                except ValueError:
                    flash('La factura seleccionada no es válida.', 'warning')
                else:
                    metodo = request.form.get('metodo', '').strip()
                    metodos_validos = ('Efectivo', 'Transferencia', 'Consignación')
                    factura = next((item for item in DEMO_FACTURAS if item.get('id') == invoice_id), None)
                    if metodo not in metodos_validos:
                        flash('Selecciona un método de pago manual válido.', 'warning')
                    elif factura is None or factura.get('estado') == 'Pagada':
                        flash('No se encontró una factura pendiente.', 'warning')
                    else:
                        factura.update(
                            estado='Pagada',
                            fecha_pago=datetime.now().strftime('%Y-%m-%d'),
                            metodo=metodo,
                        )
                        flash('Pago registrado en modo demostración.', 'success')
            elif action == 'generate_invoices':
                fecha = datetime.now()
                asociados = load_demo_billing_accounts(DEMO_TARIFF_MONTHLY)
                facturas_generadas = 0
                for asociado in asociados:
                    if asociado.get('estado') != 'Activo' or asociado['cantidad_viviendas'] == 0:
                        continue
                    periodo = invoice_period_for(asociado['frecuencia_pago'], fecha)
                    existente = any(
                        str(factura.get('documento', '')) == str(asociado['documento'])
                        and int(factura.get('organizacion_id', 1)) == int(asociado.get('organizacion_id', 1))
                        and factura.get('periodo') == periodo
                        for factura in DEMO_FACTURAS
                    )
                    if existente:
                        continue
                    DEMO_FACTURAS.append({
                        'id': max((factura.get('id', 0) for factura in DEMO_FACTURAS), default=0) + 1,
                        'numero': invoice_number_for(periodo, asociado['id']),
                        'asociado': asociado['nombre'],
                        'documento': asociado['documento'],
                        'organizacion_id': int(asociado.get('organizacion_id', 1)),
                        'organizacion_nombre': asociado.get('organizacion_nombre', 'Organización principal'),
                        'fecha': fecha.strftime('%Y-%m-%d'),
                        'periodo': periodo,
                        'valor': asociado['total'],
                        'estado': 'Pendiente',
                        'fecha_pago': None,
                        'metodo': None,
                    })
                    facturas_generadas += 1
                flash(f'Se generaron {facturas_generadas} facturas nuevas para el periodo actual.', 'success')
            else:
                flash('La acción de facturación solicitada no es válida.', 'warning')
            return redirect(url_for('facturacion'))

        asociados = load_demo_billing_accounts(DEMO_TARIFF_MONTHLY)
        return render_template(
            'facturacion.html',
            asociados=asociados,
            tarifa_mensual=DEMO_TARIFF_MONTHLY,
            facturas=DEMO_FACTURAS,
            migration_error=False
        )

    cursor = None
    try:
        cursor = db.cursor(dictionary=True)
        if request.method == 'POST':
            action = request.form.get('action', '')
            if action == 'update_tariff':
                try:
                    tarifa = int(request.form.get('tarifa_mensual', ''))
                    if tarifa <= 0 or tarifa % 2:
                        raise ValueError
                except ValueError:
                    flash('La tarifa mensual debe ser un valor entero, positivo y par para calcular la quincena.', 'warning')
                else:
                    cursor.execute(
                        "UPDATE configuracion_facturacion SET tarifa_mensual=%s WHERE id=1",
                        (tarifa,)
                    )
                    db.commit()
                    flash('Tarifa mensual actualizada.', 'success')
            elif action == 'add_charge':
                descripcion = request.form.get('descripcion', '').strip()
                try:
                    asociado_id = int(request.form.get('asociado_id', ''))
                    valor = int(request.form.get('valor', ''))
                except ValueError:
                    flash('Selecciona un asociado y un valor válido.', 'warning')
                else:
                    cursor.execute("SELECT id FROM asociados WHERE id=%s", (asociado_id,))
                    if not descripcion or len(descripcion) > 160 or valor <= 0 or cursor.fetchone() is None:
                        flash('Completa una descripción válida, un asociado y un valor mayor que cero.', 'warning')
                    else:
                        cursor.execute(
                            """INSERT INTO cargos_recurrentes (asociado_id, descripcion, valor, activo)
                               VALUES (%s, %s, %s, 1)""",
                            (asociado_id, descripcion, valor)
                        )
                        db.commit()
                        flash('Aporte recurrente agregado.', 'success')
            elif action == 'deactivate_charge':
                try:
                    cargo_id = int(request.form.get('cargo_id', ''))
                except ValueError:
                    flash('El aporte seleccionado no es válido.', 'warning')
                else:
                    cursor.execute(
                        "UPDATE cargos_recurrentes SET activo=0 WHERE id=%s AND activo=1",
                        (cargo_id,)
                    )
                    db.commit()
                    flash('Aporte recurrente retirado.' if cursor.rowcount else 'No se encontró el aporte activo.', 'success' if cursor.rowcount else 'warning')
            elif action == 'pay_invoice':
                try:
                    invoice_id = int(request.form.get('id_factura', ''))
                except ValueError:
                    flash('La factura seleccionada no es válida.', 'warning')
                else:
                    metodo = request.form.get('metodo', '').strip()
                    metodos_validos = ('Efectivo', 'Transferencia', 'Consignación')
                    if metodo not in metodos_validos:
                        flash('Selecciona un método de pago manual válido.', 'warning')
                    else:
                        cursor.execute(
                            """UPDATE facturas SET estado='Pagada', fecha_pago=CURDATE(), metodo=%s
                               WHERE id=%s AND estado!='Pagada'""",
                            (metodo, invoice_id)
                        )
                        db.commit()
                        flash('Pago registrado.' if cursor.rowcount else 'No se encontró una factura pendiente.', 'success' if cursor.rowcount else 'warning')
            elif action == 'generate_invoices':
                fecha = datetime.now()
                try:
                    cursor.execute("SELECT tarifa_mensual FROM configuracion_facturacion WHERE id=1")
                    setting = cursor.fetchone()
                    tarifa_mensual = int(setting['tarifa_mensual']) if setting else DEFAULT_TARIFF_MONTHLY
                    asociados = load_billing_accounts(cursor, tarifa_mensual)
                    db.start_transaction()
                    facturas_generadas = 0
                    for asociado in asociados:
                        if asociado.get('estado') != 'Activo' or asociado['cantidad_viviendas'] == 0:
                            continue
                        periodo = invoice_period_for(asociado['frecuencia_pago'], fecha)
                        cursor.execute(
                            """SELECT id FROM facturas
                               WHERE organizacion_id=%s AND documento=%s
                                 AND periodo=%s LIMIT 1""",
                            (asociado['organizacion_id'], asociado['documento'], periodo)
                        )
                        if cursor.fetchone():
                            continue
                        cursor.execute(
                            """INSERT INTO facturas
                               (numero, asociado, documento, organizacion_id,
                                valor, estado, fecha, periodo)
                               VALUES (%s, %s, %s, %s, %s, 'Pendiente', CURDATE(), %s)""",
                            (
                                invoice_number_for(periodo, asociado['id']),
                                asociado['nombre'],
                                asociado['documento'],
                                asociado['organizacion_id'],
                                asociado['total'],
                                periodo,
                            )
                        )
                        facturas_generadas += 1
                    db.commit()
                    flash(f'Se generaron {facturas_generadas} facturas nuevas para el periodo actual.', 'success')
                except Exception as e:
                    db.rollback()
                    print(f"Generar facturas del periodo: {e}")
                    flash('No se pudieron generar las facturas del periodo.', 'error')
            else:
                flash('La acción de facturación solicitada no es válida.', 'warning')
            close_db(db, cursor)
            return redirect(url_for('facturacion'))

        cursor.execute("SELECT tarifa_mensual FROM configuracion_facturacion WHERE id=1")
        setting = cursor.fetchone()
        tarifa_mensual = int(setting['tarifa_mensual']) if setting else DEFAULT_TARIFF_MONTHLY
        asociados = load_billing_accounts(cursor, tarifa_mensual)
        cursor.execute(
            """SELECT f.id, f.numero, f.asociado, f.documento, f.fecha, f.periodo,
                      f.valor, f.estado, f.fecha_pago, f.metodo,
                      f.organizacion_id, o.nombre AS organizacion_nombre
               FROM facturas f
               JOIN organizaciones o ON o.id=f.organizacion_id
               ORDER BY f.id DESC LIMIT 100"""
        )
        facturas = cursor.fetchall()
        close_db(db, cursor)
        return render_template(
            'facturacion.html',
            asociados=asociados,
            tarifa_mensual=tarifa_mensual,
            facturas=facturas,
            migration_error=False
        )
    except Exception as e:
        print(f"Facturación fallback: {e}")
        close_db(db, cursor)
        return render_template('facturacion.html',
            asociados=[],
            tarifa_mensual=DEFAULT_TARIFF_MONTHLY,
            facturas=[],
            migration_error=True
        )


@app.route('/pqrs', methods=['GET', 'POST'])
@roles_required('administrador')
def pqrs():
    """Sistema PQRS - tickets, KPIs y gráficos"""
    db = get_db_or_fallback()
    if db is None:
        if request.method == 'POST':
            if missing_fields('tipo', 'asunto'):
                flash('Completa el tipo y el asunto de la PQRS.', 'warning')
            else:
                flash('PQRS radicado (modo demostración).', 'success')
        # KPIs
        abiertos = len([p for p in DEMO_PQRS if p['estado'] == 'Pendiente'])
        en_proceso = len([p for p in DEMO_PQRS if p['estado'] == 'En proceso'])
        resueltos = len([p for p in DEMO_PQRS if p['estado'] == 'Resuelto'])

        # Distribución por tipo
        por_tipo = {}
        for p in DEMO_PQRS:
            por_tipo[p['tipo']] = por_tipo.get(p['tipo'], 0) + 1

        # Distribución por estado
        por_estado = {}
        for p in DEMO_PQRS:
            por_estado[p['estado']] = por_estado.get(p['estado'], 0) + 1

        return render_template('pqrs.html',
            pqrs=DEMO_PQRS,
            kpis={'abiertos': abiertos, 'en_proceso': en_proceso, 'resueltos': resueltos, 'total': len(DEMO_PQRS)},
            por_tipo=por_tipo,
            por_estado=por_estado,
            por_sector={
                'El Roble': 2,
                'La Loma': 2,
                'San José': 2,
                'El Mirador': 1,
                'Nueva Esperanza': 1,
            },
            por_prioridad={
                'Crítica': 1,
                'Alta': 3,
                'Media': 3,
                'Baja': 1,
            }
        )

    cursor = None
    try:
        cursor = db.cursor(dictionary=True)
        if request.method == 'POST':
            if missing_fields('tipo', 'asunto'):
                flash('Completa el tipo y el asunto de la PQRS.', 'warning')
                close_db(db, cursor)
                return redirect(url_for('pqrs'))
            tipo = request.form['tipo'].strip()
            asunto = request.form['asunto'].strip()
            sector = request.form.get('sector', '')
            prioridad = request.form.get('prioridad', 'Media')
            organization_id = request.form.get('organizacion_id') or session_organization_id()
            cursor.execute(
                "SELECT id FROM organizaciones WHERE id=%s AND activo=1",
                (organization_id,)
            )
            organizacion = cursor.fetchone()
            if organizacion is None:
                flash('Selecciona una organización válida y activa.', 'warning')
                close_db(db, cursor)
                return redirect(url_for('pqrs'))
            cursor.execute("SELECT COUNT(*) AS total FROM pqrs")
            total = cursor.fetchone()['total'] + 1
            codigo = f"P-{total:03d}"
            cursor.execute(
                """INSERT INTO pqrs
                   (codigo, tipo, asunto, sector, prioridad, estado, fecha, organizacion_id)
                   VALUES (%s, %s, %s, %s, %s, 'Pendiente', CURDATE(), %s)""",
                (codigo, tipo, asunto, sector, prioridad, organizacion['id'])
            )
            db.commit()
            flash('PQRS radicado correctamente', 'success')

        cursor.execute(
            """SELECT p.*, o.nombre AS organizacion_nombre
               FROM pqrs p
               JOIN organizaciones o ON o.id=p.organizacion_id
               ORDER BY p.id DESC"""
        )
        pqrs_lista = cursor.fetchall() or DEMO_PQRS

        # KPIs
        cursor.execute("SELECT estado, COUNT(*) as total FROM pqrs GROUP BY estado")
        estado_rows = cursor.fetchall()
        kpis = {row['estado'].lower().replace(' ', '_'): row['total'] for row in estado_rows}
        kpis['abiertos'] = kpis.get('pendiente', 0)
        kpis['en_proceso'] = kpis.get('en_proceso', 0)
        kpis['resueltos'] = kpis.get('resuelto', 0)
        kpis['total'] = sum(row['total'] for row in estado_rows)

        cursor.execute("SELECT tipo, COUNT(*) as total FROM pqrs GROUP BY tipo")
        por_tipo = {row['tipo']: row['total'] for row in cursor.fetchall()}

        cursor.execute("SELECT estado, COUNT(*) as total FROM pqrs GROUP BY estado")
        por_estado = {row['estado']: row['total'] for row in cursor.fetchall()}

        cursor.execute("SELECT sector, COUNT(*) as total FROM pqrs WHERE sector IS NOT NULL AND sector != '' GROUP BY sector")
        por_sector = {row['sector']: row['total'] for row in cursor.fetchall()}

        cursor.execute("SELECT prioridad, COUNT(*) as total FROM pqrs WHERE prioridad IS NOT NULL GROUP BY prioridad")
        por_prioridad = {row['prioridad']: row['total'] for row in cursor.fetchall()}

        close_db(db, cursor)
        return render_template('pqrs.html',
            pqrs=pqrs_lista,
            kpis=kpis,
            por_tipo=por_tipo,
            por_estado=por_estado,
            por_sector=por_sector,
            por_prioridad=por_prioridad
        )
    except Exception as e:
        print(f"PQRS fallback: {e}")
        close_db(db, cursor)
        abiertos = len([p for p in DEMO_PQRS if p['estado'] == 'Pendiente'])
        en_proceso = len([p for p in DEMO_PQRS if p['estado'] == 'En proceso'])
        resueltos = len([p for p in DEMO_PQRS if p['estado'] == 'Resuelto'])
        por_tipo = {}
        for p in DEMO_PQRS:
            por_tipo[p['tipo']] = por_tipo.get(p['tipo'], 0) + 1
        por_estado = {}
        for p in DEMO_PQRS:
            por_estado[p['estado']] = por_estado.get(p['estado'], 0) + 1
        return render_template('pqrs.html',
            pqrs=DEMO_PQRS,
            kpis={'abiertos': abiertos, 'en_proceso': en_proceso, 'resueltos': resueltos, 'total': len(DEMO_PQRS)},
            por_tipo=por_tipo,
            por_estado=por_estado,
            por_sector={'El Roble': 2, 'La Loma': 2, 'San José': 2, 'El Mirador': 1, 'Nueva Esperanza': 1},
            por_prioridad={'Crítica': 1, 'Alta': 3, 'Media': 3, 'Baja': 1}
        )


@app.route('/pqrs/<string:codigo>/estado', methods=['POST'])
@roles_required('administrador')
def cambiar_estado_pqrs(codigo):
    estado = request.form.get('estado', '').strip()
    if estado not in ('Pendiente', 'En proceso', 'Resuelto'):
        flash('Selecciona un estado válido para la PQRS.', 'warning')
        return redirect(url_for('pqrs'))

    db = get_db_or_fallback()
    if db is None:
        solicitud = next((item for item in DEMO_PQRS if item['codigo'] == codigo), None)
        if solicitud is None:
            flash('No se encontró la PQRS seleccionada.', 'warning')
        else:
            solicitud['estado'] = estado
            flash('Estado de la PQRS actualizado en modo demostración.', 'success')
        return redirect(url_for('pqrs'))

    cursor = None
    try:
        cursor = db.cursor()
        cursor.execute("SELECT id FROM pqrs WHERE codigo=%s", (codigo,))
        if cursor.fetchone() is None:
            flash('No se encontró la PQRS seleccionada.', 'warning')
        else:
            cursor.execute("UPDATE pqrs SET estado=%s WHERE codigo=%s", (estado, codigo))
            db.commit()
            flash('Estado de la PQRS actualizado.', 'success')
    except Exception as e:
        print(f"Estado de PQRS: {e}")
        flash('No se pudo actualizar el estado de la PQRS.', 'error')
    finally:
        close_db(db, cursor)
    return redirect(url_for('pqrs'))


if __name__ == '__main__':
    app.run(debug=True, port=int(os.environ.get('PORT', '5050')))