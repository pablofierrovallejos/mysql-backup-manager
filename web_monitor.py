#!/usr/bin/env python3
"""
Aplicación Flask para monitorear el estado de los backups de MySQL
"""

from flask import Flask, render_template, jsonify, request, redirect, session, url_for
import hmac
import os
import json
import logging
import sys
from pathlib import Path
from datetime import datetime
import subprocess
import gzip
import threading
import shutil
from urllib.parse import urljoin, urlparse

from file_backup import (bp as file_backup_bp, start_scheduler as start_file_backup_scheduler,
                         DATA_DIR as FILE_BACKUP_DATA_DIR)
import run_history

# Configuración de logging para que los mensajes aparezcan en los logs del contenedor
logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s - %(levelname)s - %(message)s',
    handlers=[
        logging.StreamHandler(sys.stdout)
    ]
)
logger = logging.getLogger(__name__)

BASE_DIR = Path(__file__).resolve().parent
ENV_FILE = BASE_DIR / '.env'


def load_env_file(env_path):
    """Cargar variables simples KEY=VALUE desde un archivo .env local."""
    if not env_path.exists():
        return

    try:
        with open(env_path, 'r', encoding='utf-8') as env_handle:
            for raw_line in env_handle:
                line = raw_line.strip()
                if not line or line.startswith('#') or '=' not in line:
                    continue

                key, value = line.split('=', 1)
                key = key.strip()
                value = value.strip().strip('"').strip("'")
                if key:
                    os.environ.setdefault(key, value)
    except Exception as exc:
        logger.warning("No se pudo cargar %s: %s", env_path, exc)


def env_flag(name, default=False):
    """Interpretar valores booleanos desde variables de entorno."""
    raw_value = os.getenv(name)
    if raw_value is None:
        return default
    return raw_value.strip().lower() in {'1', 'true', 'yes', 'on'}


load_env_file(ENV_FILE)

app = Flask(__name__)
app.config['SEND_FILE_MAX_AGE_DEFAULT'] = 0  # sin caché en archivos estáticos
app.register_blueprint(file_backup_bp)  # /api/file-backup/* (backup de archivos entre hosts)
app.secret_key = (
    os.getenv('WEB_SECRET_KEY')
    or os.getenv('FLASK_SECRET_KEY')
    or 'change-this-web-secret-key'
)

LOGIN_USERNAME = os.getenv('WEB_LOGIN_USERNAME', '').strip()
LOGIN_PASSWORD = os.getenv('WEB_LOGIN_PASSWORD', '')
LOGIN_CONFIGURED = bool(LOGIN_USERNAME and LOGIN_PASSWORD)
LOGIN_REQUESTED = env_flag('WEB_LOGIN_ENABLED', LOGIN_CONFIGURED)
LOGIN_ENABLED = LOGIN_REQUESTED and LOGIN_CONFIGURED

if LOGIN_REQUESTED and not LOGIN_CONFIGURED:
    logger.warning(
        "WEB_LOGIN_ENABLED=true pero faltan WEB_LOGIN_USERNAME/WEB_LOGIN_PASSWORD. "
        "Se deja el monitor sin login."
    )
elif LOGIN_ENABLED:
    logger.info("Login web habilitado para el usuario '%s'", LOGIN_USERNAME)
    if app.secret_key == 'change-this-web-secret-key':
        logger.warning(
            "WEB_SECRET_KEY no configurada; se usa una clave por defecto insegura. "
            "Configura WEB_SECRET_KEY en .env."
        )

BACKUP_DIR = Path('/app/backups')
LOG_FILE = Path('/app/backup_mysql.log')
STATUS_FILE = FILE_BACKUP_DATA_DIR / 'backup_status.json'      # volumen persistente
LEGACY_STATUS_FILE = Path('/app/backup_status.json')           # ubicación anterior
SYSTEM_LOG_FILES = {                                            # visor de logs del sistema
    'backup_mysql.log': Path('/app/backup_mysql.log'),
    'scheduler.log': Path('/app/scheduler.log'),
    'flask.log': Path('/app/flask.log'),
}
# La configuración vive en el volumen persistente (APP_DATA_DIR) para no perderse al
# recrear el contenedor; si solo existe en la ubicación anterior se migra una vez.
BACKUP_CONFIG_FILE = FILE_BACKUP_DATA_DIR / 'backup_config.json'
LEGACY_BACKUP_CONFIG_FILE = Path('/app/backup_config.json')
if not BACKUP_CONFIG_FILE.exists() and LEGACY_BACKUP_CONFIG_FILE.exists():
    try:
        BACKUP_CONFIG_FILE.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(LEGACY_BACKUP_CONFIG_FILE, BACKUP_CONFIG_FILE)
        logger.info("Configuración de respaldo migrada a %s", BACKUP_CONFIG_FILE)
    except OSError as e:
        logger.warning("No se pudo migrar la configuración a %s (%s); se usa %s",
                       BACKUP_CONFIG_FILE, e, LEGACY_BACKUP_CONFIG_FILE)
        BACKUP_CONFIG_FILE = LEGACY_BACKUP_CONFIG_FILE

DEFAULT_BACKUP_CONFIG = {
    'databases': ['db_springboot_cloud', 'gastos_db', 'ruleta_db', 'traking', 'telegram_bot'],
    'schedule_time': '23:30',
    'source_db_index': None,
}

_backup_job_lock = threading.Lock()
_backup_job = {
    'status': 'idle',   # idle | running | success | error
    'lines': [],
    'started_at': None,
    'finished_at': None,
    'return_code': None,
}


def get_backup_config():
    """Leer configuración de respaldo desde archivo, usando valores por defecto si no existe"""
    if BACKUP_CONFIG_FILE.exists():
        try:
            with open(BACKUP_CONFIG_FILE, 'r', encoding='utf-8') as f:
                return json.load(f)
        except Exception:
            pass
    return dict(DEFAULT_BACKUP_CONFIG)


def public_server(server):
    """Copia de un servidor sin la contraseña, para enviarla al navegador."""
    return {k: v for k, v in server.items() if k != 'password'}


def public_backup_config(config):
    """Copia de la configuración sin contraseñas; solo indica si hay una guardada."""
    public = dict(config)
    manual = config.get('source_manual')
    if isinstance(manual, dict):
        public['source_manual'] = {k: v for k, v in manual.items() if k != 'password'}
        public['source_manual']['has_password'] = bool(manual.get('password'))
    return public


def format_size(size_bytes):
    """Formato legible para tamaños de archivo"""
    if size_bytes >= 1024 ** 3:
        return f"{size_bytes / 1024 ** 3:.1f} GB"
    if size_bytes >= 1024 ** 2:
        return f"{size_bytes / 1024 ** 2:.1f} MB"
    if size_bytes >= 1024:
        return f"{size_bytes / 1024:.1f} KB"
    return f"{size_bytes} B"


def is_safe_redirect_url(target):
    """Evitar redirecciones abiertas fuera del host actual."""
    if not target:
        return False

    ref_url = urlparse(request.host_url)
    test_url = urlparse(urljoin(request.host_url, target))
    return test_url.scheme in {'http', 'https'} and ref_url.netloc == test_url.netloc


@app.before_request
def require_login():
    """Proteger la interfaz web y APIs con una sesión simple."""
    if not LOGIN_ENABLED:
        return None

    if request.endpoint in {'login', 'logout', 'static', 'health'}:
        return None

    if request.path == '/favicon.ico' or session.get('is_authenticated'):
        return None

    if request.path.startswith('/api/'):
        return jsonify({
            'status': 'error',
            'message': 'Autenticación requerida',
            'redirect': url_for('login')
        }), 401

    next_url = request.full_path if request.query_string else request.path
    return redirect(url_for('login', next=next_url))


@app.route('/login', methods=['GET', 'POST'])
def login():
    """Formulario de acceso básico para proteger el monitor."""
    if not LOGIN_ENABLED:
        return redirect(url_for('index'))

    if session.get('is_authenticated'):
        return redirect(url_for('index'))

    next_url = request.args.get('next') or request.form.get('next') or url_for('index')
    if not is_safe_redirect_url(next_url):
        next_url = url_for('index')

    error = None
    if request.method == 'POST':
        username = (request.form.get('username') or '').strip()
        password = request.form.get('password') or ''

        if hmac.compare_digest(username, LOGIN_USERNAME) and hmac.compare_digest(password, LOGIN_PASSWORD):
            session.clear()
            session['is_authenticated'] = True
            session['username'] = username
            return redirect(next_url)

        error = 'Usuario o contrasena invalido'

    return render_template('login.html', error=error, next_url=next_url)


@app.route('/logout', methods=['POST'])
def logout():
    """Cerrar la sesión actual del monitor."""
    session.clear()
    return redirect(url_for('login' if LOGIN_ENABLED else 'index'))

def get_backup_stats():
    """Obtener estadísticas de los backups"""
    stats = {
        'total': 0,
        'last_backup': 'N/A',
        'total_size': '0 MB',
        'last_status': 'unknown'
    }

    logger.info("[stats] Leyendo directorio: %s (existe=%s)", BACKUP_DIR, BACKUP_DIR.exists())

    if BACKUP_DIR.exists():
        backup_files = sorted(BACKUP_DIR.rglob('*.sql.gz'), key=os.path.getmtime, reverse=True)
        stats['total'] = len(backup_files)
        logger.info("[stats] Archivos *.sql.gz encontrados: %d", len(backup_files))

        if backup_files:
            last_file = backup_files[0]
            last_time = datetime.fromtimestamp(last_file.stat().st_mtime)
            stats['last_backup'] = last_time.strftime('%d/%m/%Y %H:%M')
            logger.info("[stats] Ultimo archivo: %s (%s)", last_file.name, stats['last_backup'])

            # Calcular tamaño total
            total_bytes = sum(f.stat().st_size for f in backup_files)
            total_mb = total_bytes / (1024 * 1024)
            if total_mb > 1024:
                stats['total_size'] = f"{total_mb/1024:.1f} GB"
            else:
                stats['total_size'] = f"{total_mb:.1f} MB"
            logger.info("[stats] Espacio total: %s", stats['total_size'])
        else:
            logger.warning("[stats] No se encontraron archivos .sql.gz en %s", BACKUP_DIR)
            # Listar todo lo que haya en el directorio para diagnóstico
            all_files = list(BACKUP_DIR.iterdir())
            logger.info("[stats] Contenido del directorio (%d entradas): %s",
                        len(all_files), [f.name for f in all_files[:20]])
    else:
        logger.error("[stats] El directorio de backups NO existe: %s", BACKUP_DIR)

    # Leer último estado del archivo de estado (con el detalle de cada base)
    detail = get_last_status_detail()
    stats['last_status'] = detail['status']
    stats['last_status_detail'] = detail
    logger.info("[stats] Estado leido: %s (%s/%s)", detail['status'], detail.get('ok'), detail.get('total'))
    return stats


def get_last_status_detail():
    """Estado de la última ejecución de backup de bases de datos.

    status: success (todas OK) · partial (algunas fallaron) · error (todas fallaron) · unknown
    """
    path = STATUS_FILE if STATUS_FILE.exists() else LEGACY_STATUS_FILE
    detail = {'status': 'unknown', 'ok': 0, 'failed': 0, 'total': 0, 'timestamp': None,
              'failed_items': [], 'run_id': None, 'host': None}
    if not path.exists():
        return detail
    try:
        with open(path, 'r', encoding='utf-8') as f:
            data = json.load(f)
    except Exception as e:
        logger.warning("[stats] Error al leer status file: %s", e)
        return detail
    ok = int(data.get('success_count') or 0)
    failed = int(data.get('failed_count') or 0)
    detail.update(ok=ok, failed=failed, total=int(data.get('total_databases') or ok + failed),
                  timestamp=data.get('timestamp'), run_id=data.get('run_id'), host=data.get('host'))
    # Los archivos antiguos marcaban 'error' aunque solo fallara una base: se recalcula
    detail['status'] = run_history.classify(ok, failed) if (ok or failed) else data.get('status', 'unknown')

    results = data.get('results')
    if results:
        detail['failed_items'] = [{'name': r.get('name'), 'detail': r.get('detail', '')}
                                  for r in results if r.get('status') != 'ok']
    elif failed:
        # Formato antiguo sin detalle: tomarlo de la ejecución equivalente del historial
        run = next((r for r in run_history.load_runs() if r.get('kind') == 'db'), None)
        if run and data.get('timestamp', '')[:16] == (run.get('finished_at') or '')[:16]:
            detail['run_id'] = run['id']
            detail['host'] = run.get('source')
            detail['failed_items'] = [{'name': i.get('name'), 'detail': i.get('detail', '')}
                                      for i in run.get('items', []) if i.get('status') != 'ok']
    return detail

def get_recent_backups(limit=None):
    """Obtener lista de backups recientes"""
    backups = []

    if BACKUP_DIR.exists():
        all_files = sorted(BACKUP_DIR.rglob('*.sql.gz'), key=os.path.getmtime, reverse=True)
        backup_files = all_files[:limit] if limit else all_files
        logger.info("[backups] Total *.sql.gz: %d  (limit=%s, devolviendo %d)",
                    len(all_files), limit, len(backup_files))

        skipped = 0
        for backup_file in backup_files:
            # Determinar host de origen (subcarpeta) o vacío si está en raíz
            host_folder = backup_file.parent.name if backup_file.parent != BACKUP_DIR else ''

            # Parsear nombre del archivo
            filename = backup_file.stem.replace('.sql', '')
            parts = filename.rsplit('_', 2)

            if len(parts) >= 3:
                db_name = '_'.join(parts[:-2])
                date_str = parts[-2]
                time_str = parts[-1]

                # Formatear fecha y hora
                try:
                    dt = datetime.strptime(f"{date_str}_{time_str}", "%Y%m%d_%H%M%S")
                    formatted_datetime = dt.strftime("%d/%m/%Y %H:%M:%S")
                except Exception:
                    formatted_datetime = f"{date_str} {time_str}"

                # Calcular tamaño
                size_bytes = backup_file.stat().st_size
                size_mb = size_bytes / (1024 * 1024)
                formatted_size = f"{size_mb:.2f} MB"

                # filename relativo a BACKUP_DIR para que delete/restore funcionen
                rel_filename = str(backup_file.relative_to(BACKUP_DIR))

                backups.append({
                    'database': db_name,
                    'datetime': formatted_datetime,
                    'size': formatted_size,
                    'path': str(backup_file),
                    'filename': rel_filename,
                    'host': host_folder,
                })
            else:
                skipped += 1
                logger.warning("[backups] Archivo con nombre inesperado (ignorado): %s", backup_file.name)

        if skipped:
            logger.warning("[backups] %d archivo(s) ignorados por nombre invalido", skipped)
    else:
        logger.error("[backups] Directorio no existe: %s", BACKUP_DIR)

    return backups

@app.route('/')
def index():
    """Página principal"""
    stats = get_backup_stats()
    current_time = datetime.now().strftime("%d/%m/%Y %H:%M:%S")
    
    return render_template(
        'index.html',
        stats=stats,
        current_time=current_time,
        logged_username=session.get('username')
    )

@app.route('/api/debug')
def api_debug():
    """Endpoint de diagnóstico: muestra el estado real del sistema de archivos"""
    import glob as _glob
    info = {
        'backup_dir': str(BACKUP_DIR),
        'backup_dir_exists': BACKUP_DIR.exists(),
        'backup_dir_is_dir': BACKUP_DIR.is_dir() if BACKUP_DIR.exists() else None,
        'cwd': os.getcwd(),
        'config_file': str(BACKUP_CONFIG_FILE),
        'config_file_exists': BACKUP_CONFIG_FILE.exists(),
        'status_file_exists': STATUS_FILE.exists(),
    }

    if BACKUP_DIR.exists():
        all_entries = list(BACKUP_DIR.iterdir())
        sql_gz = [f for f in all_entries if f.name.endswith('.sql.gz')]
        other = [f for f in all_entries if not f.name.endswith('.sql.gz')]
        info['total_entries'] = len(all_entries)
        info['sql_gz_count'] = len(sql_gz)
        info['other_files'] = [f.name for f in other[:20]]
        info['newest_10'] = [
            {'name': f.name, 'size': format_size(f.stat().st_size),
             'mtime': datetime.fromtimestamp(f.stat().st_mtime).strftime('%Y-%m-%d %H:%M:%S')}
            for f in sorted(sql_gz, key=lambda x: x.stat().st_mtime, reverse=True)[:10]
        ]
    else:
        # Listar directorios padre para ayudar a diagnósticar el mount
        parent = BACKUP_DIR.parent
        info['parent_dir'] = str(parent)
        info['parent_exists'] = parent.exists()
        if parent.exists():
            info['parent_contents'] = [f.name for f in parent.iterdir()]

    if BACKUP_CONFIG_FILE.exists():
        try:
            with open(BACKUP_CONFIG_FILE, 'r', encoding='utf-8') as f:
                info['config'] = public_backup_config(json.load(f))
        except Exception as e:
            info['config_error'] = str(e)

    logger.info("[debug] %s", json.dumps(info, ensure_ascii=False))
    return jsonify({'status': 'success', 'info': info})


def _run_summary(r):
    """Versión liviana de un registro del historial para listados."""
    items = r.get('items') or []
    return {k: r.get(k) for k in ('id', 'kind', 'name', 'trigger', 'started_at', 'finished_at', 'duration_s',
                                  'status', 'summary', 'source', 'destination', 'bytes', 'imported')} | {
        'items_total': len(items),
        'items_failed': sum(1 for i in items if i.get('status') not in ('ok', 'success')),
    }


@app.route('/api/history')
def api_history():
    """Historial de ejecuciones (bases de datos y archivos) con filtros y paginación."""
    kind = request.args.get('kind') or ''
    status = request.args.get('status') or ''
    query = (request.args.get('q') or '').strip().lower()
    limit = min(max(request.args.get('limit', 50, type=int), 1), 200)
    offset = max(request.args.get('offset', 0, type=int), 0)
    runs = run_history.load_runs()
    if kind in ('db', 'files'):
        runs = [r for r in runs if r.get('kind') == kind]
    if status == 'problems':
        runs = [r for r in runs if r.get('status') not in ('success',)]
    elif status:
        runs = [r for r in runs if r.get('status') == status]
    if query:
        def haystack(r):
            parts = [r.get('name'), r.get('summary'), r.get('source'), r.get('destination')]
            parts += [f"{i.get('name')} {i.get('detail')}" for i in r.get('items') or []]
            return ' '.join(str(p) for p in parts if p).lower()
        runs = [r for r in runs if query in haystack(r)]
    page = runs[offset:offset + limit]
    return jsonify({'status': 'success', 'runs': [_run_summary(r) for r in page],
                    'total': len(runs), 'offset': offset, 'limit': limit})


@app.route('/api/history/<run_id>')
def api_history_run(run_id):
    run = run_history.get_run(run_id)
    if not run:
        return jsonify({'status': 'error', 'message': 'Ejecución no encontrada'}), 404
    try:
        log_text = run_history.read_run_log(run_id)
    except ValueError:
        log_text = None
    return jsonify({'status': 'success', 'run': run, 'log': log_text})


@app.route('/api/history/<run_id>/log')
def api_history_run_log(run_id):
    try:
        log_text = run_history.read_run_log(run_id)
    except ValueError:
        log_text = None
    if log_text is None:
        return jsonify({'status': 'error', 'message': 'Log no disponible'}), 404
    return app.response_class(log_text, mimetype='text/plain; charset=utf-8',
                              headers={'Content-Disposition': f'attachment; filename={run_id}.log'})


@app.route('/api/system-logs')
def api_system_logs():
    """Últimas líneas de los logs del servicio (solo archivos permitidos)."""
    name = request.args.get('file', 'backup_mysql.log')
    lines = min(max(request.args.get('lines', 500, type=int), 50), 5000)
    path = SYSTEM_LOG_FILES.get(name)
    if path is None:
        return jsonify({'status': 'error', 'message': 'Archivo de log no permitido'}), 400
    if not path.exists():
        return jsonify({'status': 'success', 'file': name, 'lines': [], 'size': 0})
    from collections import deque
    with open(path, 'r', encoding='utf-8', errors='replace') as f:
        tail = deque(f, maxlen=lines)
    return jsonify({'status': 'success', 'file': name, 'size': path.stat().st_size,
                    'lines': [run_history.sanitize(l.rstrip('\n')) for l in tail],
                    'files': list(SYSTEM_LOG_FILES)})


@app.route('/api/stats')
def api_stats():
    """API para obtener estadísticas"""
    return jsonify(get_backup_stats())

@app.route('/api/backups')
def api_backups():
    """API para obtener lista de backups"""
    return jsonify(get_recent_backups())

@app.route('/api/logs')
def api_logs():
    """API para obtener últimas líneas del log"""
    if LOG_FILE.exists():
        with open(LOG_FILE, 'r') as f:
            lines = f.readlines()
            return jsonify({'logs': lines[-50:]})  # Últimas 50 líneas
    return jsonify({'logs': []})

@app.route('/health')
def health():
    """Health check endpoint"""
    return jsonify({'status': 'healthy', 'timestamp': datetime.now().isoformat()})

@app.route('/api/run-backup', methods=['POST'])
def run_backup():
    """Inicia un backup manual en segundo plano y retorna inmediatamente."""
    global _backup_job
    with _backup_job_lock:
        if _backup_job['status'] == 'running':
            return jsonify({'status': 'already_running', 'message': 'Ya hay un backup en ejecución'})
        _backup_job = {
            'status': 'running',
            'lines': [],
            'started_at': datetime.now().isoformat(),
            'finished_at': None,
            'return_code': None,
        }

    logger.info("=" * 60)
    logger.info("BACKUP MANUAL iniciado desde interfaz web")
    logger.info("=" * 60)

    thread = threading.Thread(target=_run_backup_thread, daemon=True)
    thread.start()
    return jsonify({'status': 'started', 'message': 'Backup iniciado'})


def _run_backup_thread():
    """Hilo que ejecuta backup_mysql.py y captura la salida línea a línea."""
    global _backup_job
    try:
        proc = subprocess.Popen(
            ['python', '/app/backup_mysql.py'],
            env={**os.environ, 'BACKUP_TRIGGER': 'manual'},   # queda registrado en el historial
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
        )
        for raw_line in proc.stdout:
            stripped = raw_line.rstrip('\n')
            if stripped:
                logger.info("[backup] %s", stripped)
                with _backup_job_lock:
                    _backup_job['lines'].append(stripped)
        proc.wait()
        return_code = proc.returncode
        with _backup_job_lock:
            _backup_job['return_code'] = return_code
            _backup_job['status'] = 'success' if return_code == 0 else 'error'
            _backup_job['finished_at'] = datetime.now().isoformat()
        if return_code == 0:
            logger.info("BACKUP MANUAL completado exitosamente (código de salida: 0)")
        else:
            logger.error("BACKUP MANUAL falló (código de salida: %d)", return_code)
    except Exception as exc:
        logger.exception("BACKUP MANUAL: Error inesperado en hilo - %s", exc)
        with _backup_job_lock:
            _backup_job['lines'].append(f'ERROR INTERNO: {exc}')
            _backup_job['status'] = 'error'
            _backup_job['finished_at'] = datetime.now().isoformat()


@app.route('/api/backup-job-status', methods=['GET'])
def backup_job_status():
    """Retorna el estado del backup manual en curso (o el último ejecutado).
    Acepta ?offset=N para devolver solo las líneas nuevas desde la posición N."""
    offset = request.args.get('offset', 0, type=int)
    with _backup_job_lock:
        job = dict(_backup_job)
        total = len(job['lines'])
        new_lines = job['lines'][offset:]
    return jsonify({
        'status': job['status'],
        'lines': new_lines,
        'total_lines': total,
        'started_at': job['started_at'],
        'finished_at': job['finished_at'],
        'return_code': job['return_code'],
    })

@app.route('/api/delete-backup', methods=['POST'])
def delete_backup():
    """Elimina un archivo de backup"""
    
    try:
        data = request.get_json()
        filename = data.get('filename')
        
        if not filename:
            return jsonify({
                'status': 'error',
                'message': 'Nombre de archivo no proporcionado'
            }), 400
        
        # Validar que el archivo existe y está en el directorio de backups
        backup_path = BACKUP_DIR / filename
        
        if not backup_path.exists():
            return jsonify({
                'status': 'error',
                'message': 'Archivo no encontrado'
            }), 404
        
        # Validar que es un archivo de backup válido (seguridad: sin path traversal)
        if '..' in str(filename) or not backup_path.suffix == '.gz':
            return jsonify({
                'status': 'error',
                'message': 'Archivo inválido'
            }), 400
        resolved = backup_path.resolve()
        if not str(resolved).startswith(str(BACKUP_DIR.resolve())):
            return jsonify({
                'status': 'error',
                'message': 'Archivo inválido'
            }), 400

        # Eliminar el archivo
        backup_path.unlink()
        
        logging.info(f"Backup eliminado: {filename}")
        
        return jsonify({
            'status': 'success',
            'message': f'Backup {filename} eliminado correctamente'
        })
        
    except Exception as e:
        logging.error(f"Error al eliminar backup: {str(e)}")
        return jsonify({
            'status': 'error',
            'message': str(e)
        }), 500

@app.route('/api/delete-multiple-backups', methods=['POST'])
def delete_multiple_backups():
    """Elimina múltiples archivos de backup"""
    import logging
    
    try:
        data = request.get_json()
        filenames = data.get('filenames', [])
        
        if not filenames or not isinstance(filenames, list):
            return jsonify({
                'status': 'error',
                'message': 'Lista de archivos no proporcionada'
            }), 400
        
        deleted_count = 0
        errors = []
        
        for filename in filenames:
            try:
                backup_path = BACKUP_DIR / filename
                
                # Validar que el archivo existe
                if not backup_path.exists():
                    errors.append(f'{filename}: No encontrado')
                    continue
                
                # Validar que es un archivo de backup válido (seguridad: sin path traversal)
                if '..' in str(filename) or not backup_path.suffix == '.gz':
                    errors.append(f'{filename}: Archivo inválido')
                    continue
                if not str(backup_path.resolve()).startswith(str(BACKUP_DIR.resolve())):
                    errors.append(f'{filename}: Archivo inválido')
                    continue
                
                # Eliminar el archivo
                backup_path.unlink()
                deleted_count += 1
                logging.info(f"Backup eliminado: {filename}")
                
            except Exception as e:
                errors.append(f'{filename}: {str(e)}')
                logging.error(f"Error al eliminar {filename}: {str(e)}")
        
        if deleted_count > 0:
            message = f'{deleted_count} backup(s) eliminado(s)'
            if errors:
                message += f'. Errores: {len(errors)}'
            
            return jsonify({
                'status': 'success',
                'message': message,
                'deleted': deleted_count,
                'errors': errors
            })
        else:
            return jsonify({
                'status': 'error',
                'message': 'No se pudo eliminar ningún backup',
                'errors': errors
            }), 500
        
    except Exception as e:
        logging.error(f"Error al eliminar backups múltiples: {str(e)}")
        return jsonify({
            'status': 'error',
            'message': str(e)
        }), 500

@app.route('/api/restore-targets', methods=['GET'])
def get_restore_targets():
    """Obtiene la lista de servidores destino para restauración"""
    try:
        targets_file = Path('/app/restore_targets.json')
        
        if not targets_file.exists():
            return jsonify({
                'status': 'error',
                'message': 'Archivo de configuración de destinos no encontrado'
            }), 404
        
        with open(targets_file, 'r', encoding='utf-8') as f:
            config = json.load(f)
        
        return jsonify({
            'status': 'success',
            'targets': [public_server(t) for t in config.get('databases', [])]
        })
        
    except Exception as e:
        return jsonify({
            'status': 'error',
            'message': str(e)
        }), 500

def get_table_summary(target, database_name):
    """Consulta la cantidad de registros por tabla en la base de datos restaurada."""
    import logging

    mysql_base = [
        'mysql',
        f'--host={target["host"]}',
        f'--port={target["port"]}',
        f'--user={target["user"]}',
        f'--password={target["password"]}',
        '--skip-ssl',
        '--batch',
        '--skip-column-names',
        database_name,
    ]

    # Obtener lista de tablas
    show_result = subprocess.run(
        mysql_base + ['-e', 'SHOW TABLES;'],
        capture_output=True, text=True, timeout=30
    )
    if show_result.returncode != 0:
        logging.warning(f"No se pudo obtener lista de tablas: {show_result.stderr}")
        return []

    tables = [t.strip() for t in show_result.stdout.splitlines() if t.strip()]
    if not tables:
        return []

    # Contar registros de todas las tablas en una única consulta UNION ALL
    union_parts = [
        "SELECT '{}' AS tbl, COUNT(*) AS cnt FROM `{}`".format(
            t.replace("'", "''"),
            t.replace('`', '``')
        )
        for t in tables
    ]
    count_query = ' UNION ALL '.join(union_parts)

    count_result = subprocess.run(
        mysql_base + ['-e', count_query],
        capture_output=True, text=True, timeout=120
    )
    if count_result.returncode != 0:
        logging.warning(f"No se pudo contar registros: {count_result.stderr}")
        return [{'table': t, 'rows': None} for t in sorted(tables)]

    summary = []
    for line in count_result.stdout.splitlines():
        line = line.strip()
        if not line:
            continue
        parts = line.split('\t')
        if len(parts) == 2:
            try:
                summary.append({'table': parts[0], 'rows': int(parts[1])})
            except ValueError:
                summary.append({'table': parts[0], 'rows': 0})

    summary.sort(key=lambda x: x['table'])
    return summary


@app.route('/api/restore-backup', methods=['POST'])
def restore_backup():
    """Restaura un backup en un servidor destino"""
    import logging
    import traceback
    
    # Configurar logging detallado
    logging.basicConfig(
        level=logging.DEBUG,
        format='%(asctime)s - %(name)s - %(levelname)s - %(message)s'
    )
    
    try:
        logging.info("=== INICIO DE PROCESO DE RESTAURACIÓN ===")
        
        data = request.get_json()
        logging.debug(f"Datos recibidos: {data}")
        
        filename = data.get('filename')
        target_index = data.get('target_index')
        database_name = data.get('database_name')
        truncate_before = data.get('truncate_before', True)
        
        logging.info(f"Parámetros - Archivo: {filename}, Target Index: {target_index}, DB: {database_name}, Truncar: {truncate_before}")
        
        if not filename or target_index is None or not database_name:
            logging.error(f"Parámetros incompletos - filename: {filename}, target_index: {target_index}, database_name: {database_name}")
            return jsonify({
                'status': 'error',
                'message': 'Parámetros incompletos'
            }), 400
        
        # Validar que el archivo de backup existe
        backup_path = BACKUP_DIR / filename
        logging.info(f"Verificando existencia del archivo: {backup_path}")
        
        if not backup_path.exists():
            logging.error(f"Archivo no encontrado: {backup_path}")
            return jsonify({
                'status': 'error',
                'message': f'Archivo de backup no encontrado: {backup_path}'
            }), 404
        
        logging.info(f"Archivo encontrado. Tamaño: {backup_path.stat().st_size} bytes")
        
        # Cargar configuración de destinos
        targets_file = Path('/app/restore_targets.json')
        logging.info(f"Cargando configuración de destinos desde: {targets_file}")
        
        if not targets_file.exists():
            logging.error(f"Archivo de configuración no encontrado: {targets_file}")
            return jsonify({
                'status': 'error',
                'message': 'Archivo de configuración de destinos no encontrado'
            }), 404
        
        with open(targets_file, 'r', encoding='utf-8') as f:
            config = json.load(f)
        
        logging.debug(f"Configuración cargada: {config}")
        
        targets = config.get('databases', [])
        logging.info(f"Total de targets disponibles: {len(targets)}")
        
        if target_index < 0 or target_index >= len(targets):
            logging.error(f"Índice de destino inválido: {target_index} (debe estar entre 0 y {len(targets)-1})")
            return jsonify({
                'status': 'error',
                'message': f'Índice de destino inválido: {target_index}'
            }), 400
        
        target = targets[target_index]
        logging.info(f"Target seleccionado: {target['name']} - {target['host']}:{target['port']}")
        
        if truncate_before:
            # Limpiar (eliminar y recrear) la base de datos destino
            drop_cmd = [
                'mysql',
                f'--host={target["host"]}',
                f'--port={target["port"]}',
                f'--user={target["user"]}',
                f'--password={target["password"]}',
                '--skip-ssl',
                '-e',
                f'DROP DATABASE IF EXISTS `{database_name}`; CREATE DATABASE `{database_name}`;'
            ]
            
            logging.info(f"Ejecutando comando DROP/CREATE DATABASE...")
            logging.debug(f"Comando (sin password): mysql --host={target['host']} --port={target['port']} --user={target['user']} --skip-ssl -e 'DROP DATABASE IF EXISTS `{database_name}`; CREATE DATABASE `{database_name}`;'")
            
            result = subprocess.run(drop_cmd, capture_output=True, text=True, timeout=30)
            
            logging.debug(f"Return code DROP/CREATE: {result.returncode}")
            logging.debug(f"STDOUT: {result.stdout}")
            logging.debug(f"STDERR: {result.stderr}")
            
            if result.returncode != 0:
                logging.error(f"Error al preparar base de datos: {result.stderr}")
                return jsonify({
                    'status': 'error',
                    'message': f'Error al preparar base de datos: {result.stderr}'
                }), 500
            
            logging.info(f"Base de datos {database_name} eliminada y recreada correctamente")
        else:
            logging.info(f"Restaurando sin truncar - cargando sobre base de datos existente: {database_name}")
        
        # Restaurar el backup usando gunzip y pipe a mysql
        gunzip_cmd = ['gunzip', '-c', str(backup_path)]
        
        restore_cmd = [
            'mysql',
            f'--host={target["host"]}',
            f'--port={target["port"]}',
            f'--user={target["user"]}',
            f'--password={target["password"]}',
            '--skip-ssl',
            '--force',              # Continuar si hay errores no críticos
            '--comments',           # Preservar comentarios SQL
            '--binary-mode=0'       # Modo texto para manejar procedimientos
        ]
        
        logging.info("Iniciando proceso de restauración...")
        logging.debug(f"Comando gunzip: {' '.join(gunzip_cmd)}")
        logging.debug(f"Comando mysql (sin password): mysql --host={target['host']} --port={target['port']} --user={target['user']} --skip-ssl --force --comments --binary-mode=0")
        
        # Ejecutar gunzip
        logging.info("Ejecutando gunzip...")
        gunzip_process = subprocess.Popen(
            gunzip_cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE
        )
        
        logging.info("Ejecutando mysql restore...")
        result = subprocess.run(
            restore_cmd,
            stdin=gunzip_process.stdout,
            capture_output=True,
            text=True,
            timeout=600  # 10 minutos timeout
        )
        
        gunzip_process.stdout.close()
        gunzip_stderr = gunzip_process.communicate()[1]
        gunzip_returncode = gunzip_process.wait()
        
        logging.debug(f"Gunzip return code: {gunzip_returncode}")
        if gunzip_stderr:
            logging.debug(f"Gunzip STDERR: {gunzip_stderr.decode('utf-8', errors='replace')}")
        
        logging.debug(f"MySQL return code: {result.returncode}")
        logging.debug(f"MySQL STDOUT: {result.stdout}")
        logging.debug(f"MySQL STDERR: {result.stderr}")
        
        if result.returncode != 0:
            error_msg = f"Error al restaurar backup. Return code: {result.returncode}, STDERR: {result.stderr}"
            logging.error(error_msg)
            return jsonify({
                'status': 'error',
                'message': error_msg
            }), 500
        
        logging.info(f"✅ Backup {filename} restaurado exitosamente en {target['name']} como {database_name}")

        # Obtener resumen de tablas y registros restaurados
        logging.info("Consultando resumen de tablas restauradas...")
        table_summary = get_table_summary(target, database_name)
        total_records = sum(r['rows'] for r in table_summary if isinstance(r.get('rows'), int))
        logging.info(f"Resumen: {len(table_summary)} tabla(s), {total_records} registro(s)")
        logging.info("=== FIN DE PROCESO DE RESTAURACIÓN ===")

        return jsonify({
            'status': 'success',
            'message': f'Backup restaurado correctamente en {target["name"]}',
            'table_summary': table_summary,
            'total_records': total_records,
            'database_name': database_name,
            'server_name': target['name']
        })
        
    except subprocess.TimeoutExpired as e:
        error_msg = f"Timeout durante la restauración: {str(e)}"
        logging.error(error_msg)
        logging.error(traceback.format_exc())
        return jsonify({
            'status': 'error',
            'message': error_msg
        }), 500
    except Exception as e:
        error_msg = f"Excepción durante restauración: {type(e).__name__}: {str(e)}"
        logging.error(error_msg)
        logging.error(traceback.format_exc())
        return jsonify({
            'status': 'error',
            'message': error_msg
        }), 500

@app.route('/api/backups-grouped')
def api_backups_grouped():
    """API para obtener backups agrupados por día con paginación"""
    try:
        page = request.args.get('page', 1, type=int)
        per_page = request.args.get('per_page', 10, type=int)
        per_page = min(max(per_page, 1), 50)
        page = max(page, 1)

        groups = {}
        logger.info("[grouped] BACKUP_DIR=%s  existe=%s  page=%d  per_page=%d",
                    BACKUP_DIR, BACKUP_DIR.exists(), page, per_page)
        if BACKUP_DIR.exists():
            backup_files = sorted(BACKUP_DIR.rglob('*.sql.gz'), key=os.path.getmtime, reverse=True)
            logger.info("[grouped] Archivos *.sql.gz encontrados: %d", len(backup_files))
            for backup_file in backup_files:
                host_folder = backup_file.parent.name if backup_file.parent != BACKUP_DIR else ''
                filename = backup_file.stem.replace('.sql', '')
                parts = filename.rsplit('_', 2)
                if len(parts) >= 3:
                    db_name = '_'.join(parts[:-2])
                    date_str = parts[-2]
                    time_str = parts[-1]
                    try:
                        dt = datetime.strptime(f"{date_str}_{time_str}", "%Y%m%d_%H%M%S")
                        formatted_datetime = dt.strftime("%d/%m/%Y %H:%M:%S")
                        date_key = date_str
                        formatted_date = dt.strftime("%d/%m/%Y")
                    except Exception:
                        formatted_datetime = f"{date_str} {time_str}"
                        date_key = date_str
                        formatted_date = date_str

                    size_bytes = backup_file.stat().st_size
                    formatted_size = f"{size_bytes / (1024*1024):.2f} MB"
                    rel_filename = str(backup_file.relative_to(BACKUP_DIR))

                    # Clave de grupo: fecha + host, para distinguir mismo día con distintas IPs
                    date_key = f"{date_str}__{host_folder}" if host_folder else date_str

                    if date_key not in groups:
                        groups[date_key] = {
                            'date_key': date_key,
                            'date': formatted_date,
                            'backups': [],
                            'databases': [],
                            'hosts': [host_folder] if host_folder else [],
                            'total_size_bytes': 0,
                        }
                    groups[date_key]['backups'].append({
                        'database': db_name,
                        'datetime': formatted_datetime,
                        'size': formatted_size,
                        'filename': rel_filename,
                        'host': host_folder,
                    })
                    groups[date_key]['total_size_bytes'] += size_bytes
                    if db_name not in groups[date_key]['databases']:
                        groups[date_key]['databases'].append(db_name)
                    if host_folder and host_folder not in groups[date_key]['hosts']:
                        groups[date_key]['hosts'].append(host_folder)

        logger.info("[grouped] Dias agrupados: %d  total_backups: %d  devolviendo pagina %d",
                    len(groups), sum(len(v['backups']) for v in groups.values()), page)
        sorted_groups = sorted(groups.values(), key=lambda g: g['date_key'], reverse=True)
        for g in sorted_groups:
            mb = g['total_size_bytes'] / (1024 * 1024)
            g['total_size'] = f"{mb/1024:.1f} GB" if mb >= 1024 else f"{mb:.1f} MB"
            del g['total_size_bytes']
            g['count'] = len(g['backups'])

        total_groups = len(sorted_groups)
        total_pages = max((total_groups + per_page - 1) // per_page, 1)
        page = min(page, total_pages)
        start = (page - 1) * per_page
        page_groups = sorted_groups[start:start + per_page]
        total_backups = sum(g['count'] for g in sorted_groups)

        return jsonify({
            'status': 'success',
            'groups': page_groups,
            'page': page,
            'per_page': per_page,
            'total_groups': total_groups,
            'total_pages': total_pages,
            'total_backups': total_backups,
        })
    except Exception as e:
        logger.exception("Error en api_backups_grouped: %s", str(e))
        return jsonify({'status': 'error', 'message': str(e)}), 500


@app.route('/api/backup-config', methods=['GET'])
def api_get_backup_config():
    """Retorna la configuración actual de respaldo y la lista de servidores origen disponibles"""
    config = get_backup_config()
    source_servers = []
    targets_file = Path('/app/restore_targets.json')
    if targets_file.exists():
        try:
            with open(targets_file, 'r', encoding='utf-8') as _f:
                source_servers = [public_server(s) for s in json.load(_f).get('databases', [])]
        except Exception:
            pass
    return jsonify({'status': 'success', 'config': public_backup_config(config), 'source_servers': source_servers})


@app.route('/api/backup-config', methods=['POST'])
def api_save_backup_config():
    """Guarda la configuración de respaldo"""
    import re
    try:
        data = request.get_json()
        if not data:
            return jsonify({'status': 'error', 'message': 'Cuerpo de solicitud inválido'}), 400

        databases = data.get('databases', [])
        schedule_time = data.get('schedule_time', '23:30')

        if not isinstance(databases, list):
            return jsonify({'status': 'error', 'message': 'El campo databases debe ser una lista'}), 400

        if len(databases) == 0:
            return jsonify({'status': 'error', 'message': 'Debe incluir al menos una base de datos'}), 400

        if len(databases) > 50:
            return jsonify({'status': 'error', 'message': 'Se permite un máximo de 50 bases de datos'}), 400

        for db in databases:
            if not isinstance(db, str) or not re.match(r'^[a-zA-Z0-9_\-.]+$', db):
                return jsonify({'status': 'error', 'message': f'Nombre de base de datos inválido: {db}'}), 400

        if not isinstance(schedule_time, str) or not re.match(r'^\d{2}:\d{2}$', schedule_time):
            return jsonify({'status': 'error', 'message': 'Formato de hora inválido. Use HH:MM'}), 400

        hour, minute = map(int, schedule_time.split(':'))
        if not (0 <= hour <= 23 and 0 <= minute <= 59):
            return jsonify({'status': 'error', 'message': 'Valores de hora inválidos'}), 400

        source_db_index = data.get('source_db_index')
        if source_db_index is not None:
            if not isinstance(source_db_index, int) or source_db_index < 0:
                return jsonify({'status': 'error', 'message': 'source_db_index inválido'}), 400

        source_manual = data.get('source_manual')
        if source_manual is not None:
            if not isinstance(source_manual, dict) or not source_manual.get('host'):
                return jsonify({'status': 'error', 'message': 'source_manual inválido: falta host'}), 400
            import re as _re
            host_val = str(source_manual.get('host', ''))
            if not _re.match(r'^[\w.\-]+$', host_val):
                return jsonify({'status': 'error', 'message': 'Host inválido'}), 400

        config = get_backup_config()

        if source_manual is not None:
            # El navegador no recibe la contraseña guardada: si no envía una nueva
            # (None), se conserva la que ya estaba en backup_config.json
            new_password = source_manual.get('password')
            if new_password is None:
                previous = config.get('source_manual') or {}
                new_password = previous.get('password', '')
            source_manual = {
                'host': host_val,
                'port': source_manual.get('port', 3306),
                'user': source_manual.get('user', ''),
                'password': new_password,
            }

        config['databases'] = databases
        config['schedule_time'] = schedule_time
        config['source_db_index'] = source_db_index
        config['source_manual'] = source_manual

        BACKUP_CONFIG_FILE.parent.mkdir(parents=True, exist_ok=True)
        with open(BACKUP_CONFIG_FILE, 'w', encoding='utf-8') as f:
            json.dump(config, f, indent=2, ensure_ascii=False)

        logger.info("Configuración de respaldo actualizada: %d base(s), hora %s, source_db_index=%s, manual=%s",
                    len(databases), schedule_time, source_db_index, bool(source_manual))
        return jsonify({'status': 'success', 'message': 'Configuración guardada correctamente'})

    except Exception as e:
        logger.exception("Error al guardar configuración: %s", str(e))
        return jsonify({'status': 'error', 'message': str(e)}), 500


def _backfill_history():
    """Importa (una sola vez) las ejecuciones antiguas registradas en backup_mysql.log."""
    try:
        run_history.backfill_from_logs(
            [FILE_BACKUP_DATA_DIR / 'legacy_backup_mysql.log', LOG_FILE], logger=logger)
    except Exception as e:
        logger.warning("[historial] No se pudo importar el historial anterior: %s", e)


if __name__ == '__main__':
    threading.Thread(target=_backfill_history, daemon=True, name='history-backfill').start()
    start_file_backup_scheduler()
    app.run(host='0.0.0.0', port=5000, debug=False)
