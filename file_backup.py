"""
Backup de archivos entre hosts.

- Hosts: "local" (sistema de archivos del contenedor, rutas montadas como
  volúmenes) o servidores remotos accedidos por SSH/SFTP con usuario y contraseña.
- Tareas: origen (host + ruta o patrón glob) -> destino (host + carpeta), en modo
  "copiar" (incremental: solo archivos nuevos o modificados) o "mover" (elimina del
  origen únicamente lo que se copió y verificó), con programación diaria opcional.
- Configuración persistente en APP_DATA_DIR (por defecto /app/data), que debe
  montarse como volumen para sobrevivir a los redespliegues.
"""
import fnmatch
import json
import logging
import os
import posixpath
import re
import socket
import stat as stat_mod
import threading
import time
import uuid
from collections import namedtuple
from datetime import date, datetime, timedelta
from functools import wraps
from pathlib import Path

from flask import Blueprint, jsonify, request

import run_history

logger = logging.getLogger('file_backup')

DATA_DIR = Path(os.environ.get('APP_DATA_DIR', '/app/data'))
HOSTS_FILE = DATA_DIR / 'file_backup_hosts.json'
TASKS_FILE = DATA_DIR / 'file_backup_tasks.json'
KNOWN_HOSTS_FILE = DATA_DIR / 'known_hosts'
LEGACY_CONFIG_FILE = Path(os.environ.get('LEGACY_BACKUP_CONFIG', '/app/backup_config.json'))

LOCAL_HOST_ID = 'local'
LOCAL_HOST_LABEL = 'Local (contenedor)'
CHUNK_SIZE = 1024 * 1024
SFTP_REQUEST = 32768
MAX_LOG_LINES = 500
MAX_RUN_LOG_LINES = 20000   # log completo que se guarda en el historial
MAX_TASKS = 50
MAX_HOSTS = 50
PREVIEW_LIMIT = 500
PREVIEW_SIZE_BUDGET = 20          # segundos para calcular tamaños de carpetas en la vista previa
SCHEDULER_INTERVAL = 20           # segundos entre revisiones del programador
SCHEDULE_CATCHUP = timedelta(hours=3)  # ventana para ejecutar una tarea atrasada (p. ej. tras reiniciar)

MODE_LABELS = {'copy': 'copiar', 'move': 'mover'}
STATUS_LABELS = {'success': 'completada', 'partial': 'completada con errores',
                 'error': 'fallida', 'cancelled': 'cancelada'}

_TIME_RE = re.compile(r'^([01]\d|2[0-3]):([0-5]\d)$')
_HOST_RE = re.compile(r'^[A-Za-z0-9._\-:\[\]]+$')
_USER_RE = re.compile(r'^[A-Za-z0-9._\-@\\]+$')

bp = Blueprint('file_backup', __name__, url_prefix='/api/file-backup')
_store_lock = threading.RLock()

Entry = namedtuple('Entry', 'name path is_dir is_link size mtime')


class UserError(ValueError):
    """Error con un mensaje apto para mostrar en la interfaz."""


class Cancelled(Exception):
    pass


# ==========================================================================
# Utilidades
# ==========================================================================
def format_bytes(n):
    n = float(n or 0)
    for unit in ('B', 'KB', 'MB', 'GB', 'TB'):
        if n < 1024 or unit == 'TB':
            return f'{n:.0f} {unit}' if unit == 'B' else f'{n:.1f} {unit}'
        n /= 1024
    return f'{n:.1f} TB'


def _has_magic(s):
    return any(c in s for c in '*?[')


# ---------- Variable de fecha en la ruta de origen ----------
# {fecha_hoy}     = fecha de hoy, formato YYYYMMDD
# {fecha_hoy-30}  = hoy menos 30 días ({fecha_hoy+N} suma días)
# {fecha_hoy-30:YYYY-MM-DD} = con formato propio (tokens YYYY, YY, MM, DD y separadores - _ .)
# Grupos: 1 = signo, 2 = días, 3 = formato
DATE_VAR_RE = re.compile(r'\{\s*fecha_hoy\s*(?:([+-])\s*(\d{1,4})\s*)?(?::([^{}]*))?\}')
_DATE_TOKEN_RE = re.compile(r'YYYY|YY|MM|DD')
DEFAULT_DATE_FORMAT = 'YYYYMMDD'
MAX_DATE_OFFSET = 3650


def _today():
    return datetime.now().date()


def has_date_var(path):
    return bool(DATE_VAR_RE.search(path or ''))


def _is_dynamic(segment):
    return _has_magic(segment) or has_date_var(segment)


def _format_date(d, fmt):
    values = {'YYYY': f'{d.year:04d}', 'YY': f'{d.year % 100:02d}', 'MM': f'{d.month:02d}', 'DD': f'{d.day:02d}'}
    return _DATE_TOKEN_RE.sub(lambda m: values[m.group(0)], fmt)


def _var_format(m):
    return (m.group(3) or '').strip() or DEFAULT_DATE_FORMAT


def _var_offset(m):
    """Días a restar indicados en la variable (None si no indica)."""
    if m.group(2) is None:
        return None
    return int(m.group(2)) if m.group(1) == '-' else -int(m.group(2))


def date_offset_of(pattern, fallback=0):
    """Días a restar: los de la variable ({fecha_hoy-30}) o, si no indica, el valor guardado."""
    for m in DATE_VAR_RE.finditer(pattern or ''):
        off = _var_offset(m)
        if off is not None:
            return off
    return int(fallback or 0)


def substitute_dates(pattern, target):
    return DATE_VAR_RE.sub(lambda m: _format_date(target, _var_format(m)), pattern)


def _validate_date_vars(path, label):
    leftover = DATE_VAR_RE.sub('', path)
    if '{' in leftover or '}' in leftover:
        raise UserError(f'{label}: variable no reconocida. Usa {{fecha_hoy}}, {{fecha_hoy-30}} '
                        'o con formato {fecha_hoy-30:YYYY-MM-DD}')
    offsets = {_var_offset(m) for m in DATE_VAR_RE.finditer(path)}
    if len(offsets) > 1:
        raise UserError(f'{label}: todas las variables {{fecha_hoy}} de la ruta deben restar los mismos días')
    for off in offsets:
        if off is not None and abs(off) > MAX_DATE_OFFSET:
            raise UserError(f'{label}: los días de {{fecha_hoy}} deben estar entre 0 y {MAX_DATE_OFFSET}')
    for m in DATE_VAR_RE.finditer(path):
        fmt = (m.group(3) if m.group(3) is not None else DEFAULT_DATE_FORMAT).strip()
        tokens = _DATE_TOKEN_RE.findall(fmt)
        separators = _DATE_TOKEN_RE.sub('', fmt)
        has_year = 'YYYY' in tokens or 'YY' in tokens
        if (not re.fullmatch(r'[-_.]*', separators) or not has_year or 'MM' not in tokens
                or 'DD' not in tokens or len(tokens) != len(set(tokens)) or {'YYYY', 'YY'} <= set(tokens)):
            raise UserError(f'{label}: formato de fecha inválido «{fmt}». Usa año (YYYY o YY), MM y DD, '
                            'con separadores opcionales - _ . (ej: YYYYMMDD o YYYY-MM-DD)')


def _date_context(pattern, offset_days, include_older):
    """Fecha objetivo para {fecha_hoy}, o None si la ruta no usa la variable."""
    if not has_date_var(pattern):
        return None
    offset = date_offset_of(pattern, offset_days)
    return {'target': _today() - timedelta(days=offset), 'include_older': bool(include_older), 'offset': offset}


def describe_source(pattern, ctx):
    if not ctx:
        return pattern
    text = substitute_dates(pattern, ctx['target'])
    return text + (' (y fechas anteriores)' if ctx['include_older'] else '')


def _glob_to_regex(s):
    out, i = [], 0
    while i < len(s):
        c = s[i]
        if c == '*':
            out.append('.*')
        elif c == '?':
            out.append('.')
        elif c == '[' and s.find(']', i + 1) != -1:
            j = s.find(']', i + 1)
            body = s[i + 1:j]
            if body.startswith('!'):
                body = '^' + body[1:]
            out.append('[' + body.replace('\\', '\\\\') + ']')
            i = j
        else:
            out.append(re.escape(c))
        i += 1
    return ''.join(out)


def _segment_date_regex(segment):
    """Regex para un segmento con {fecha_hoy}: captura la fecha de cada nombre."""
    parts, tokens, pos = [], [], 0
    for m in DATE_VAR_RE.finditer(segment):
        parts.append(_glob_to_regex(segment[pos:m.start()]))
        fmt = _var_format(m)
        p = 0
        for t in _DATE_TOKEN_RE.finditer(fmt):
            parts.append(re.escape(fmt[p:t.start()]))
            parts.append(r'(\d{4})' if t.group(0) == 'YYYY' else r'(\d{2})')
            tokens.append(t.group(0))
            p = t.end()
        parts.append(re.escape(fmt[p:]))
        pos = m.end()
    parts.append(_glob_to_regex(segment[pos:]))
    return re.compile('^' + ''.join(parts) + '$', re.S), tokens


def _match_date(rx, tokens, name):
    m = rx.match(name)
    if not m:
        return None
    values = {}
    for tok, val in zip(tokens, m.groups()):
        if values.setdefault(tok, val) != val:
            return None  # varias variables en el mismo nombre deben coincidir
    year = int(values['YYYY']) if 'YYYY' in values else 2000 + int(values['YY'])
    try:
        return date(year, int(values['MM']), int(values['DD']))
    except ValueError:
        return None


def _err_text(exc):
    """Mensaje legible para errores de red / SSH / sistema de archivos."""
    if isinstance(exc, (UserError, Cancelled)):
        return str(exc)
    try:
        import paramiko
        if isinstance(exc, paramiko.AuthenticationException):
            return 'Usuario o contraseña SSH incorrectos'
        if isinstance(exc, paramiko.BadHostKeyException):
            return ('La clave SSH del host cambió respecto de la registrada. Si el cambio es legítimo, '
                    f'elimina la línea del host en {KNOWN_HOSTS_FILE}')
        if isinstance(exc, paramiko.ssh_exception.NoValidConnectionsError):
            return 'No se pudo conectar: el host rechazó la conexión SSH'
        if isinstance(exc, paramiko.SSHException):
            return f'Error SSH: {exc}'
    except ImportError:
        pass
    if isinstance(exc, (socket.timeout, TimeoutError)):
        return 'Tiempo de espera agotado al conectar'
    if isinstance(exc, socket.gaierror):
        return 'No se pudo resolver el nombre del host'
    if isinstance(exc, PermissionError):
        return 'Permiso denegado' + (f': {exc.filename}' if exc.filename else '')
    if isinstance(exc, FileNotFoundError):
        return 'No existe la ruta' + (f': {exc.filename}' if exc.filename else '')
    if isinstance(exc, OSError) and exc.strerror:
        return f'{exc.strerror}' + (f': {exc.filename}' if exc.filename else '')
    return str(exc) or exc.__class__.__name__


def _api(fn):
    """Convierte excepciones en respuestas JSON homogéneas."""
    @wraps(fn)
    def wrapper(*args, **kwargs):
        try:
            return fn(*args, **kwargs)
        except UserError as e:
            return jsonify({'status': 'error', 'message': str(e)}), 400
        except Exception as e:  # noqa: BLE001
            logger.exception('[archivos] Error en %s', fn.__name__)
            return jsonify({'status': 'error', 'message': _err_text(e)}), 500
    return wrapper


# ==========================================================================
# Persistencia
# ==========================================================================
def _read_json(path, default):
    if not path.exists():
        return default
    with open(path, 'r', encoding='utf-8') as f:
        return json.load(f)  # si está dañado se propaga el error: nunca sobrescribirlo a ciegas


def _write_json(path, data, private=False):
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + '.tmp')
    with open(tmp, 'w', encoding='utf-8') as f:
        json.dump(data, f, indent=2, ensure_ascii=False)
    if private:
        try:
            os.chmod(tmp, 0o600)
        except OSError:
            pass
    os.replace(tmp, path)


def _load_hosts():
    with _store_lock:
        hosts = _read_json(HOSTS_FILE, [])
    return hosts if isinstance(hosts, list) else []


def _save_hosts(hosts):
    with _store_lock:
        _write_json(HOSTS_FILE, hosts, private=True)


def _load_tasks():
    with _store_lock:
        if not TASKS_FILE.exists():
            tasks = _legacy_tasks()
            if tasks:
                _write_json(TASKS_FILE, tasks)
            return tasks
        tasks = _read_json(TASKS_FILE, [])
    return tasks if isinstance(tasks, list) else []


def _save_tasks(tasks):
    with _store_lock:
        _write_json(TASKS_FILE, tasks)


def _legacy_tasks():
    """Convierte la antigua configuración de 'grabaciones' en una tarea (una sola vez)."""
    current = DATA_DIR / 'backup_config.json'
    try:
        cfg = _read_json(current if current.exists() else LEGACY_CONFIG_FILE, {})
    except Exception:  # noqa: BLE001
        return []
    rec = cfg.get('recordings') if isinstance(cfg, dict) else None
    if not isinstance(rec, dict) or not rec.get('source_pattern') or not rec.get('destination'):
        return []
    logger.info('[archivos] Migrando configuración de grabaciones a una tarea de backup de archivos')
    return [{
        'id': uuid.uuid4().hex[:12],
        'name': 'Grabaciones de video',
        'source': {'host_id': LOCAL_HOST_ID, 'path': rec['source_pattern']},
        'destination': {'host_id': LOCAL_HOST_ID, 'path': rec['destination']},
        'mode': 'move',
        'min_age_hours': 0,
        'schedule': {'enabled': False, 'time': '02:00'},
        'last_scheduled_date': None,
        'last_run': None,
        'created_at': datetime.now().isoformat(timespec='seconds'),
    }]


def _update_task_fields(task_id, **fields):
    with _store_lock:
        tasks = _load_tasks()
        for t in tasks:
            if t.get('id') == task_id:
                t.update(fields)
                _save_tasks(tasks)
                return True
    return False


# ==========================================================================
# Validación
# ==========================================================================
def _clean_path(value, label, allow_glob):
    if not isinstance(value, str) or not value.strip():
        raise UserError(f'{label}: indica una ruta')
    p = value.strip()
    if not p.startswith('/'):
        raise UserError(f'{label}: debe ser una ruta absoluta (empieza con /)')
    if '\x00' in p or '..' in p.split('/'):
        raise UserError(f'{label}: ruta inválida')
    if allow_glob:
        _validate_date_vars(p, label)
    else:
        if _has_magic(p):
            raise UserError(f'{label}: no se permiten comodines (* ? [ ])')
        if '{' in p or '}' in p:
            raise UserError(f'{label}: las variables como {{fecha_hoy}} solo se permiten en el origen')
    return posixpath.normpath(p)


def _check_host_id(host_id, hosts, label):
    if host_id == LOCAL_HOST_ID:
        return host_id
    if not any(h.get('id') == host_id for h in hosts):
        raise UserError(f'Selecciona un host de {label} válido')
    return host_id


def _static_base(pattern):
    """Carpeta fija previa al primer segmento con comodines."""
    parts = [p for p in pattern.split('/') if p]
    fixed = []
    for part in parts:
        if _is_dynamic(part):
            break
        fixed.append(part)
    return '/' + '/'.join(fixed)


def _is_inside(path, parent):
    parent = parent.rstrip('/') or '/'
    return path == parent or path.startswith(parent + '/') or parent == '/'


def _schedule_marker(schedule, now=None):
    """Si la hora de hoy ya pasó, la próxima ejecución es mañana."""
    if not schedule.get('enabled'):
        return None
    now = now or datetime.now()
    m = _TIME_RE.match(schedule.get('time', ''))
    due = now.replace(hour=int(m.group(1)), minute=int(m.group(2)), second=0, microsecond=0)
    return now.date().isoformat() if now >= due else None


def _parse_task(data, hosts, existing=None):
    name = str(data.get('name') or '').strip()
    if not name:
        raise UserError('Ingresa un nombre para la tarea')
    if len(name) > 80:
        raise UserError('El nombre es demasiado largo (máx. 80 caracteres)')

    src = data.get('source') or {}
    dst = data.get('destination') or {}
    src_host = _check_host_id(src.get('host_id'), hosts, 'origen')
    dst_host = _check_host_id(dst.get('host_id'), hosts, 'destino')
    src_path = _clean_path(src.get('path'), 'Origen', allow_glob=True)
    dst_path = _clean_path(dst.get('path'), 'Destino', allow_glob=False)

    if len([s for s in src_path.split('/') if s]) < 2:
        raise UserError('El origen debe tener al menos dos niveles, por ejemplo /home/usuario/archivos')
    if dst_path == '/':
        raise UserError('El destino no puede ser la raíz /')
    if src_host == dst_host:
        if _is_dynamic(src_path):
            if _is_inside(dst_path, _static_base(src_path)):
                raise UserError('El destino no puede estar dentro de la carpeta de origen '
                                f'({_static_base(src_path)}): se volvería a procesar a sí mismo')
        elif dst_path == posixpath.dirname(src_path) or _is_inside(dst_path, src_path):
            raise UserError('El destino no puede ser el origen, su carpeta contenedora ni estar dentro de él')

    mode = data.get('mode')
    if mode not in MODE_LABELS:
        raise UserError('Modo inválido')

    try:
        min_age = float(data.get('min_age_hours') or 0)
    except (TypeError, ValueError):
        raise UserError('Antigüedad mínima inválida')
    if not 0 <= min_age <= 8760:
        raise UserError('La antigüedad mínima debe estar entre 0 y 8760 horas')

    try:
        date_offset = int(data.get('date_offset_days') or 0)
    except (TypeError, ValueError):
        raise UserError('Días a restar inválidos')
    if not 0 <= date_offset <= MAX_DATE_OFFSET:
        raise UserError(f'Los días a restar deben estar entre 0 y {MAX_DATE_OFFSET}')
    date_include_older = bool(data.get('date_include_older'))

    sched_in = data.get('schedule') or {}
    schedule = {'enabled': bool(sched_in.get('enabled')), 'time': str(sched_in.get('time') or '02:00')}
    if not _TIME_RE.match(schedule['time']):
        raise UserError('Hora de programación inválida (use HH:MM)')

    task = dict(existing or {})
    task.update({
        'id': (existing or {}).get('id') or uuid.uuid4().hex[:12],
        'name': name,
        'source': {'host_id': src_host, 'path': src_path},
        'destination': {'host_id': dst_host, 'path': dst_path},
        'mode': mode,
        'min_age_hours': min_age,
        'date_offset_days': date_offset,
        'date_include_older': date_include_older,
        'schedule': schedule,
    })
    task.setdefault('last_run', None)
    task.setdefault('created_at', datetime.now().isoformat(timespec='seconds'))
    if not existing or existing.get('schedule') != schedule:
        task['last_scheduled_date'] = _schedule_marker(schedule)
    return task


def _parse_host(data, existing=None):
    name = str(data.get('name') or '').strip()
    host = str(data.get('host') or '').strip()
    user = str(data.get('user') or '').strip()
    if not name:
        raise UserError('Ingresa un nombre para el host')
    if len(name) > 60:
        raise UserError('El nombre es demasiado largo (máx. 60 caracteres)')
    if not host or not _HOST_RE.match(host):
        raise UserError('Host o IP inválido')
    if not user or not _USER_RE.match(user):
        raise UserError('Usuario inválido')
    try:
        port = int(data.get('port') or 22)
    except (TypeError, ValueError):
        raise UserError('Puerto inválido')
    if not 1 <= port <= 65535:
        raise UserError('Puerto inválido')

    password = data.get('password')
    if password is None or password == '':
        password = (existing or {}).get('password', '')   # vacío = conservar la guardada
    elif not isinstance(password, str):
        raise UserError('Contraseña inválida')

    return {
        'id': (existing or {}).get('id') or uuid.uuid4().hex[:12],
        'name': name, 'host': host, 'port': port, 'user': user, 'password': password,
    }


# ==========================================================================
# Sistemas de archivos: local y SFTP
# ==========================================================================
class LocalFS:
    remote = False

    def listdir(self, path):
        out = []
        with os.scandir(path) as it:
            for e in it:
                try:
                    st = e.stat(follow_symlinks=False)
                    out.append(Entry(e.name, posixpath.join(path, e.name), stat_mod.S_ISDIR(st.st_mode),
                                     stat_mod.S_ISLNK(st.st_mode), st.st_size, st.st_mtime))
                except OSError:
                    continue
        return out

    def stat(self, path):
        st = os.stat(path)
        return Entry(posixpath.basename(path), path, stat_mod.S_ISDIR(st.st_mode),
                     os.path.islink(path), st.st_size, st.st_mtime)

    def exists(self, path):
        return os.path.exists(path)

    def makedirs(self, path):
        os.makedirs(path, exist_ok=True)

    def open_read(self, path):
        return open(path, 'rb')

    def open_write(self, path):
        return open(path, 'wb')

    def replace(self, src, dst):
        os.replace(src, dst)

    def rename(self, src, dst):
        os.rename(src, dst)

    def remove(self, path):
        os.remove(path)

    def rmdir(self, path):
        os.rmdir(path)

    def utime(self, path, mtime):
        os.utime(path, (mtime, mtime))

    def sibling(self):
        return self

    def close(self):
        pass


class _SFTPReader:
    """Lectura secuencial con solicitudes en paralelo y memoria acotada."""

    def __init__(self, sftp, path):
        self.f = sftp.open(path, 'rb')
        self.size = self.f.stat().st_size
        self.pos = 0

    def read(self, n):
        if self.pos < self.size:
            end = min(self.size, self.pos + n)
            chunks, off = [], self.pos
            while off < end:
                length = min(SFTP_REQUEST, end - off)
                chunks.append((off, length))
                off += length
            data = b''.join(self.f.readv(chunks))
        else:
            # El archivo creció después de abrirlo: leer el resto secuencialmente
            self.f.seek(self.pos)
            data = self.f.read(n)
        self.pos += len(data)
        return data

    def close(self):
        self.f.close()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()


class SFTPFS:
    remote = True

    def __init__(self, host, shared_client=None):
        if shared_client is not None:
            # Sesión SFTP adicional sobre la misma conexión SSH (no la cierra al terminar)
            self.client = shared_client
            self.owns_client = False
            self.sftp = shared_client.open_sftp()
            return
        import paramiko
        self.owns_client = True
        self.client = paramiko.SSHClient()
        if KNOWN_HOSTS_FILE.exists():
            self.client.load_host_keys(str(KNOWN_HOSTS_FILE))
        # Primera conexión: se acepta y registra la clave del host; luego se verifica siempre
        self.client.set_missing_host_key_policy(paramiko.AutoAddPolicy())
        self.client.connect(
            hostname=host['host'], port=int(host.get('port') or 22),
            username=host['user'], password=host.get('password') or '',
            timeout=15, banner_timeout=20, auth_timeout=20,
            look_for_keys=False, allow_agent=False,
        )
        try:
            DATA_DIR.mkdir(parents=True, exist_ok=True)
            self.client.save_host_keys(str(KNOWN_HOSTS_FILE))
        except OSError as e:
            logger.warning('[archivos] No se pudo guardar known_hosts: %s', e)
        self.client.get_transport().set_keepalive(30)
        self.sftp = self.client.open_sftp()

    def listdir(self, path):
        out = []
        for a in self.sftp.listdir_attr(path):
            mode = a.st_mode or 0
            out.append(Entry(a.filename, posixpath.join(path, a.filename), stat_mod.S_ISDIR(mode),
                             stat_mod.S_ISLNK(mode), a.st_size or 0, a.st_mtime or 0))
        return out

    def stat(self, path):
        a = self.sftp.stat(path)
        mode = a.st_mode or 0
        return Entry(posixpath.basename(path), path, stat_mod.S_ISDIR(mode), False, a.st_size or 0, a.st_mtime or 0)

    def exists(self, path):
        try:
            self.sftp.stat(path)
            return True
        except FileNotFoundError:
            return False

    def makedirs(self, path):
        cur = ''
        for part in [p for p in path.split('/') if p]:
            cur += '/' + part
            try:
                if not stat_mod.S_ISDIR(self.sftp.stat(cur).st_mode or 0):
                    raise UserError(f'{cur} existe y no es una carpeta')
            except FileNotFoundError:
                self.sftp.mkdir(cur)

    def open_read(self, path):
        return _SFTPReader(self.sftp, path)

    def open_write(self, path):
        f = self.sftp.open(path, 'wb')
        f.set_pipelined(True)
        return f

    def replace(self, src, dst):
        try:
            self.sftp.posix_rename(src, dst)
        except OSError:
            if self.exists(dst):
                self.sftp.remove(dst)
            self.sftp.rename(src, dst)

    def rename(self, src, dst):
        self.sftp.rename(src, dst)

    def remove(self, path):
        self.sftp.remove(path)

    def rmdir(self, path):
        self.sftp.rmdir(path)

    def utime(self, path, mtime):
        self.sftp.utime(path, (mtime, mtime))

    def sibling(self):
        """Otra sesión SFTP al mismo host. Leer y escribir (con escritura en lote) sobre la
        misma sesión bloquea paramiko, porque una operación consume las respuestas de la otra."""
        return SFTPFS(None, shared_client=self.client)

    def close(self):
        try:
            self.sftp.close()
        finally:
            if self.owns_client:
                self.client.close()


def _open_fs(host_id, hosts_by_id):
    if host_id == LOCAL_HOST_ID:
        return LocalFS()
    host = hosts_by_id.get(host_id)
    if not host:
        raise UserError('El host configurado ya no existe')
    try:
        return SFTPFS(host)
    except UserError:
        raise
    except Exception as e:  # noqa: BLE001
        raise UserError(f"{host['name']} ({host['host']}:{host.get('port', 22)}): {_err_text(e)}") from e


def _host_label(host_id, hosts_by_id):
    if host_id == LOCAL_HOST_ID:
        return LOCAL_HOST_LABEL
    h = hosts_by_id.get(host_id)
    return f"{h['name']} ({h['user']}@{h['host']})" if h else 'host eliminado'


# ==========================================================================
# Búsqueda de elementos
# ==========================================================================
def expand_pattern(fs, pattern, date_ctx=None):
    """Expande un patrón glob (*, ?, [..]) sobre cualquier sistema de archivos.

    Con date_ctx, {fecha_hoy} se reemplaza por la fecha objetivo; si además
    include_older es verdadero, coinciden también los nombres con fechas anteriores.
    """
    if date_ctx and not date_ctx['include_older']:
        pattern = substitute_dates(pattern, date_ctx['target'])
        date_ctx = None
    elif not date_ctx and has_date_var(pattern):
        raise UserError('La ruta usa {fecha_hoy} pero no se indicó la fecha')
    parts = [p for p in pattern.split('/') if p]
    candidates = ['/']
    for i, part in enumerate(parts):
        last = i == len(parts) - 1
        nxt = []
        dated = date_ctx is not None and has_date_var(part)
        if dated:
            rx, tokens = _segment_date_regex(part)
        for base in candidates:
            if not dated and not _has_magic(part):
                nxt.append(posixpath.join(base, part))
                continue
            try:
                entries = fs.listdir(base)
            except OSError:
                continue
            for e in entries:
                if e.name.startswith('.') and not part.startswith('.'):
                    continue
                if dated:
                    found = _match_date(rx, tokens, e.name)
                    if found is None or found > date_ctx['target']:
                        continue
                elif not fnmatch.fnmatchcase(e.name, part):
                    continue
                if not last and not e.is_dir:
                    continue
                nxt.append(e.path)
        candidates = nxt
    items = []
    for p in sorted(set(candidates)):
        try:
            items.append(fs.stat(p))
        except OSError:
            continue
    return items


def walk_tree(fs, root):
    """Devuelve (archivos[(rel, tamaño, mtime)], carpetas[rel], enlaces[rel]) bajo root."""
    files, dirs, links = [], [], []
    stack = ['']
    while stack:
        rel = stack.pop()
        for e in fs.listdir(posixpath.join(root, rel) if rel else root):
            r = posixpath.join(rel, e.name) if rel else e.name
            if e.is_link:
                links.append(r)
            elif e.is_dir:
                dirs.append(r)
                stack.append(r)
            else:
                files.append((r, e.size, e.mtime))
    return files, dirs, links


def _tree_size(fs, root, deadline):
    total = 0
    stack = [root]
    while stack:
        if time.time() > deadline:
            return None
        for e in fs.listdir(stack.pop()):
            if e.is_link:
                continue
            if e.is_dir:
                stack.append(e.path)
            else:
                total += e.size
    return total


# ==========================================================================
# Ejecución de tareas
# ==========================================================================
_job_lock = threading.Lock()
_cancel_event = threading.Event()


def _empty_job():
    return {
        'status': 'idle', 'task_id': None, 'task_name': '', 'trigger': '', 'mode': '',
        'started_at': None, 'finished_at': None,
        'items_total': 0, 'items_done': 0, 'files_total': 0, 'files_done': 0,
        'files_copied': 0, 'files_skipped': 0, 'bytes_total': 0, 'bytes_done': 0,
        'current_item': '', 'current_file': '', 'errors': [], 'log': [], 'log_total': 0,
        'message': '',
    }


_job = _empty_job()
_full_log = []   # log completo de la ejecución en curso (para el historial)


def _jset(**kw):
    with _job_lock:
        _job.update(kw)


def _jadd(key, n):
    with _job_lock:
        _job[key] += n


def _jlog(msg, level='info'):
    stamp = datetime.now().strftime('%Y-%m-%d %H:%M:%S')
    tag = {'error': 'ERROR', 'warn': 'WARNING', 'ok': 'INFO'}.get(level, 'INFO')
    with _job_lock:
        if len(_full_log) < MAX_RUN_LOG_LINES:
            _full_log.append(f'{stamp} - {tag} - {msg}')
        _job['log'].append({'t': datetime.now().strftime('%H:%M:%S'), 'level': level, 'msg': msg})
        _job['log_total'] += 1
        if len(_job['log']) > MAX_LOG_LINES:
            del _job['log'][:len(_job['log']) - MAX_LOG_LINES]
    log_fn = logger.error if level == 'error' else (logger.warning if level == 'warn' else logger.info)
    log_fn('[archivos] %s', msg)


def job_snapshot():
    with _job_lock:
        snap = dict(_job)
        snap['log'] = list(_job['log'][-200:])
        snap['errors'] = list(_job['errors'][:20])
    return snap


def start_task(task_id, trigger='manual', only_paths=None):
    global _job
    task = next((t for t in _load_tasks() if t.get('id') == task_id), None)
    if not task:
        return False, 'La tarea no existe'
    with _job_lock:
        if _job['status'] == 'running':
            return False, f"Ya hay una tarea en ejecución: {_job['task_name']}"
        _job = _empty_job()
        _full_log.clear()
        _job.update(status='running', task_id=task_id, task_name=task['name'], trigger=trigger,
                    mode=task['mode'], started_at=datetime.now().isoformat(timespec='seconds'),
                    run_id=run_history.new_run_id('files'))
    _cancel_event.clear()
    threading.Thread(target=_run_job, args=(task, trigger, only_paths),
                     daemon=True, name=f'file-backup-{task_id}').start()
    return True, 'Tarea iniciada'


def _check_cancel():
    if _cancel_event.is_set():
        raise Cancelled('Cancelada por el usuario')


def _same_file(fs, path, size, mtime):
    try:
        st = fs.stat(path)
    except FileNotFoundError:
        return False
    return not st.is_dir and st.size == size and int(st.mtime) == int(mtime)


def _copy_file(src_fs, dst_fs, src, dst, mtime):
    part = dst + '.part'
    written = 0
    try:
        with src_fs.open_read(src) as fin, dst_fs.open_write(part) as fout:
            while True:
                _check_cancel()
                buf = fin.read(CHUNK_SIZE)
                if not buf:
                    break
                fout.write(buf)
                written += len(buf)
                _jadd('bytes_done', len(buf))
        got = dst_fs.stat(part).size
        if got != written:
            raise OSError(f'verificación de tamaño falló en {dst}: {got} de {written} bytes')
        dst_fs.replace(part, dst)
        dst_fs.utime(dst, mtime)
    except BaseException:
        try:
            dst_fs.remove(part)
        except Exception:  # noqa: BLE001
            pass
        raise
    return written


def _transfer_item(src_fs, dst_fs, same_host, item, files, dirs, links, dest_root, mode):
    dst_item = posixpath.join(dest_root, item.name)
    if same_host and (dst_item == item.path or _is_inside(dst_item, item.path)):
        raise UserError('el destino está dentro del origen')
    item_bytes = sum(size for _, size, _ in files)
    for link in links:
        _jlog(f'Omitido enlace simbólico: {posixpath.join(item.path, link)}', 'warn')

    # Mover dentro del mismo host: renombrar es instantáneo si es el mismo disco
    if mode == 'move' and same_host and not links and not dst_fs.exists(dst_item):
        try:
            dst_fs.makedirs(dest_root)
            dst_fs.rename(item.path, dst_item)
            _jadd('bytes_done', item_bytes)
            _jadd('files_done', len(files))
            _jadd('files_copied', len(files))
            return f'{len(files)} archivo(s), {format_bytes(item_bytes)} (renombrado en el mismo disco)'
        except OSError:
            pass  # otro disco o sistema de archivos: copiar y luego eliminar

    if item.is_dir:
        dst_fs.makedirs(dst_item)
        for d in sorted(dirs):
            dst_fs.makedirs(posixpath.join(dst_item, d))
    else:
        dst_fs.makedirs(dest_root)

    copied = skipped = 0
    copied_bytes = 0
    done = []
    for rel, size, mtime in files:
        _check_cancel()
        src = posixpath.join(item.path, rel) if rel else item.path
        dst = posixpath.join(dst_item, rel) if rel else dst_item
        _jset(current_file=rel or item.name)
        if _same_file(dst_fs, dst, size, mtime):
            skipped += 1
            _jadd('bytes_done', size)
        else:
            written = _copy_file(src_fs, dst_fs, src, dst, mtime)
            copied += 1
            copied_bytes += written
            if written != size:
                _jadd('bytes_total', written - size)
        _jadd('files_done', 1)
        done.append((src, size, mtime))
    with _job_lock:
        _job['files_copied'] += copied
        _job['files_skipped'] += skipped

    summary = f'{copied} copiado(s)'
    if skipped:
        summary += f', {skipped} sin cambios'
    summary += f', {format_bytes(copied_bytes)}'

    if mode == 'move':
        kept = 0
        for src, size, mtime in done:
            _check_cancel()
            try:
                cur = src_fs.stat(src)
            except FileNotFoundError:
                continue
            if cur.size != size or int(cur.mtime) != int(mtime):
                kept += 1
                _jlog(f'Se conserva en origen porque cambió durante la copia: {src}', 'warn')
                continue
            src_fs.remove(src)
        if item.is_dir:
            for d in sorted(dirs, key=lambda x: x.count('/'), reverse=True) + ['']:
                try:
                    src_fs.rmdir(posixpath.join(item.path, d) if d else item.path)
                except OSError:
                    pass  # quedó contenido nuevo: se conserva
        if src_fs.exists(item.path):
            summary += ', origen conservado parcialmente' if kept or item.is_dir else ', origen conservado'
            if item.is_dir and not kept:
                _jlog(f'La carpeta {item.path} recibió archivos nuevos durante la copia y se conservó', 'warn')
        else:
            summary += ', eliminado del origen'
    return summary


def _run_job(task, trigger, only_paths):
    src_fs = dst_fs = None
    items_ok = items_err = 0
    status, message = 'error', ''
    item_results = []
    hosts = {}
    date_ctx = None
    try:
        hosts = {h['id']: h for h in _load_hosts()}
        src_id = task['source']['host_id']
        dst_id = task['destination']['host_id']
        _jlog(f"Tarea «{task['name']}» iniciada ({'programada' if trigger == 'scheduled' else 'manual'}, "
              f"modo {MODE_LABELS[task['mode']]})")
        date_ctx = _date_context(task['source']['path'], task.get('date_offset_days'), task.get('date_include_older'))
        _jlog(f'Origen: {_host_label(src_id, hosts)} · {task["source"]["path"]}')
        if date_ctx:
            off = date_ctx['offset']
            _jlog(f"{{fecha_hoy}} = hoy {'−' if off >= 0 else '+'} {abs(off)} día(s) = "
                  f"{date_ctx['target']:%d/%m/%Y} → {describe_source(task['source']['path'], date_ctx)}")
        _jlog(f'Destino: {_host_label(dst_id, hosts)} · {task["destination"]["path"]}')
        src_fs = _open_fs(src_id, hosts)
        dst_fs = src_fs.sibling() if dst_id == src_id else _open_fs(dst_id, hosts)
        dest_root = task['destination']['path']
        dst_fs.makedirs(dest_root)

        items = expand_pattern(src_fs, task['source']['path'], date_ctx)
        if only_paths is not None:
            wanted = set(only_paths)
            items = [i for i in items if i.path in wanted]
        else:
            min_age = float(task.get('min_age_hours') or 0)
            if min_age > 0:
                cutoff = time.time() - min_age * 3600
                recent = [i for i in items if i.mtime > cutoff]
                items = [i for i in items if i.mtime <= cutoff]
                if recent:
                    _jlog(f'Se omiten {len(recent)} elemento(s) modificados en las últimas {min_age:g} h', 'warn')

        if not items:
            status, message = 'success', 'No había elementos para procesar'
            _jlog(message)
            return

        _jset(items_total=len(items), current_item='Analizando…')
        plan = []
        for it in items:
            _check_cancel()
            try:
                if it.is_dir:
                    plan.append((it,) + walk_tree(src_fs, it.path) + (None,))
                else:
                    plan.append((it, [('', it.size, it.mtime)], [], [], None))
            except Exception as e:  # noqa: BLE001
                plan.append((it, [], [], [], e))
        files_total = sum(len(p[1]) for p in plan)
        bytes_total = sum(size for p in plan for _, size, _ in p[1])
        _jset(files_total=files_total, bytes_total=bytes_total)
        _jlog(f'{len(items)} elemento(s): {files_total} archivo(s), {format_bytes(bytes_total)}')

        same_host = src_id == dst_id
        for it, files, dirs, links, scan_err in plan:
            _check_cancel()
            _jset(current_item=it.name, current_file='')
            try:
                if scan_err:
                    raise scan_err
                summary = _transfer_item(src_fs, dst_fs, same_host, it, files, dirs, links, dest_root, task['mode'])
                items_ok += 1
                _jlog(f'✓ {it.name}: {summary}', 'ok')
                item_results.append({'name': it.name, 'status': 'ok', 'detail': summary,
                                     'size': sum(size for _, size, _ in files)})
            except Cancelled:
                raise
            except Exception as e:  # noqa: BLE001
                items_err += 1
                text = f'{it.name}: {_err_text(e)}'
                with _job_lock:
                    _job['errors'].append(text)
                _jlog(f'✗ {text} (el origen no se modificó)' if task['mode'] == 'move' else f'✗ {text}', 'error')
                item_results.append({'name': it.name, 'status': 'error', 'detail': _err_text(e),
                                     'size': sum(size for _, size, _ in files)})
            finally:
                _jadd('items_done', 1)

        status = 'success' if not items_err else ('partial' if items_ok else 'error')
        message = f'{items_ok} elemento(s) correctos' + (f', {items_err} con error' if items_err else '')
    except Cancelled as e:
        status, message = 'cancelled', str(e)
        _jlog(message, 'warn')
    except Exception as e:  # noqa: BLE001
        status, message = 'error', _err_text(e)
        _jlog(f'Error: {message}', 'error')
        if not isinstance(e, UserError):
            logger.exception('[archivos] Error inesperado en la tarea %s', task.get('id'))
    finally:
        for fs in {id(x): x for x in (dst_fs, src_fs) if x}.values():  # la sesión secundaria primero
            try:
                fs.close()
            except Exception:  # noqa: BLE001
                pass
        finished = datetime.now().isoformat(timespec='seconds')
        _jlog(f'Tarea {STATUS_LABELS.get(status, status)}: {message}',
              'ok' if status == 'success' else ('warn' if status in ('partial', 'cancelled') else 'error'))
        with _job_lock:
            last_run = {
                'status': status, 'trigger': trigger, 'message': message,
                'started_at': _job['started_at'], 'finished_at': finished,
                'items_ok': items_ok, 'items_error': items_err,
                'files_copied': _job['files_copied'], 'files_skipped': _job['files_skipped'],
                'bytes': _job['bytes_done'], 'errors': list(_job['errors'][:5]),
            }
            run_id = _job.get('run_id')
            log_text = '\n'.join(_full_log) + '\n'
        last_run['run_id'] = run_id
        try:
            _update_task_fields(task['id'], last_run=last_run)
        except Exception:  # noqa: BLE001
            logger.exception('[archivos] No se pudo guardar el resultado de la tarea')
        try:
            src_label = _host_label(task['source']['host_id'], hosts)
            dst_label = _host_label(task['destination']['host_id'], hosts)
            started = datetime.fromisoformat(last_run['started_at'])
            run_history.write_run_log(run_id, log_text)
            run_history.append_run({
                'id': run_id,
                'kind': 'files',
                'name': task['name'],
                'task_id': task['id'],
                'mode': task['mode'],
                'trigger': trigger,
                'started_at': last_run['started_at'],
                'finished_at': finished,
                'duration_s': round((datetime.fromisoformat(finished) - started).total_seconds(), 1),
                'status': status,
                'summary': message,
                'source': f"{src_label} · {describe_source(task['source']['path'], date_ctx)}",
                'destination': f"{dst_label} · {task['destination']['path']}",
                'items': item_results,
                'bytes': last_run['bytes'],
                'log': True,
            })
        except Exception:  # noqa: BLE001
            logger.exception('[archivos] No se pudo registrar la ejecución en el historial')
        # Recién ahora se publica el fin: el historial ya contiene esta ejecución
        _jset(status=status, finished_at=finished, current_item='', current_file='', message=message)


# ==========================================================================
# Programador diario
# ==========================================================================
_scheduler_started = False


def _due_today(time_str, now):
    m = _TIME_RE.match(time_str or '')
    if not m:
        return None
    return now.replace(hour=int(m.group(1)), minute=int(m.group(2)), second=0, microsecond=0)


def next_run(task, now=None):
    sched = task.get('schedule') or {}
    if not sched.get('enabled'):
        return None
    now = now or datetime.now()
    due = _due_today(sched.get('time'), now)
    if due is None:
        return None
    if now > due and (task.get('last_scheduled_date') == now.date().isoformat() or now - due > SCHEDULE_CATCHUP):
        due += timedelta(days=1)
    return due.isoformat(timespec='minutes')


def _scheduler_tick():
    now = datetime.now()
    today = now.date().isoformat()
    for task in _load_tasks():
        sched = task.get('schedule') or {}
        if not sched.get('enabled') or task.get('last_scheduled_date') == today:
            continue
        due = _due_today(sched.get('time'), now)
        if due is None or now < due:
            continue
        if now - due > SCHEDULE_CATCHUP:
            logger.warning('[archivos] Tarea «%s» no se ejecutó a las %s (fuera de la ventana); '
                           'se reintentará mañana', task.get('name'), sched.get('time'))
            _update_task_fields(task['id'], last_scheduled_date=today)
            continue
        ok, msg = start_task(task['id'], 'scheduled')
        if ok:
            _update_task_fields(task['id'], last_scheduled_date=today)
            logger.info('[archivos] Ejecución programada iniciada: %s', task.get('name'))
        return  # una tarea a la vez; las demás esperan al siguiente ciclo


def _scheduler_loop():
    time.sleep(5)
    while True:
        try:
            _scheduler_tick()
        except Exception:  # noqa: BLE001
            logger.exception('[archivos] Error en el programador')
        time.sleep(SCHEDULER_INTERVAL)


def start_scheduler():
    global _scheduler_started
    if _scheduler_started:
        return
    _scheduler_started = True
    threading.Thread(target=_scheduler_loop, daemon=True, name='file-backup-scheduler').start()
    logger.info('[archivos] Programador de backup de archivos iniciado (datos en %s)', DATA_DIR)


# ==========================================================================
# API
# ==========================================================================
def _public_host(h, tasks):
    used = sum(1 for t in tasks if h['id'] in (t['source']['host_id'], t['destination']['host_id']))
    return {'id': h['id'], 'name': h['name'], 'host': h['host'], 'port': h.get('port', 22),
            'user': h['user'], 'has_password': bool(h.get('password')), 'used_by': used}


def _public_task(t, hosts_by_id, now):
    out = {k: v for k, v in t.items()}
    out['source_label'] = _host_label(t['source']['host_id'], hosts_by_id)
    out['destination_label'] = _host_label(t['destination']['host_id'], hosts_by_id)
    out['next_run'] = next_run(t, now)
    out.setdefault('date_offset_days', 0)
    out.setdefault('date_include_older', False)
    ctx = _date_context(t['source']['path'], out['date_offset_days'], out['date_include_older'])
    out['source_resolved'] = describe_source(t['source']['path'], ctx) if ctx else None
    out['date_offset_effective'] = ctx['offset'] if ctx else None
    return out


@bp.route('/state', methods=['GET'])
@_api
def api_state():
    hosts = _load_hosts()
    tasks = _load_tasks()
    by_id = {h['id']: h for h in hosts}
    now = datetime.now()
    return jsonify({
        'status': 'success',
        'hosts': [_public_host(h, tasks) for h in hosts],
        'tasks': [_public_task(t, by_id, now) for t in tasks],
        'job': job_snapshot(),
        'data_dir': str(DATA_DIR),
        'data_dir_persistent': os.path.ismount(DATA_DIR),
    })


@bp.route('/job', methods=['GET'])
@_api
def api_job():
    return jsonify({'status': 'success', 'job': job_snapshot()})


@bp.route('/job/cancel', methods=['POST'])
@_api
def api_job_cancel():
    with _job_lock:
        running = _job['status'] == 'running'
    if not running:
        raise UserError('No hay ninguna tarea en ejecución')
    _cancel_event.set()
    return jsonify({'status': 'success', 'message': 'Cancelando…'})


@bp.route('/hosts', methods=['POST'])
@_api
def api_save_host():
    data = request.get_json(silent=True) or {}
    with _store_lock:
        hosts = _load_hosts()
        existing = None
        if data.get('id'):
            existing = next((h for h in hosts if h['id'] == data['id']), None)
            if not existing:
                raise UserError('El host no existe')
        host = _parse_host(data, existing)
        if existing:
            hosts = [host if h['id'] == host['id'] else h for h in hosts]
        else:
            if len(hosts) >= MAX_HOSTS:
                raise UserError(f'Máximo {MAX_HOSTS} hosts')
            hosts.append(host)
        _save_hosts(hosts)
    return jsonify({'status': 'success', 'host': _public_host(host, _load_tasks())})


@bp.route('/hosts/<host_id>', methods=['DELETE'])
@_api
def api_delete_host(host_id):
    with _store_lock:
        tasks = _load_tasks()
        used = [t['name'] for t in tasks if host_id in (t['source']['host_id'], t['destination']['host_id'])]
        if used:
            raise UserError('El host está en uso por: ' + ', '.join(used))
        hosts = _load_hosts()
        if not any(h['id'] == host_id for h in hosts):
            raise UserError('El host no existe')
        _save_hosts([h for h in hosts if h['id'] != host_id])
    return jsonify({'status': 'success'})


@bp.route('/hosts/test', methods=['POST'])
@_api
def api_test_host():
    data = dict(request.get_json(silent=True) or {})
    if not str(data.get('name') or '').strip():
        data['name'] = data.get('host') or 'host'   # probar no exige nombre
    existing = None
    if data.get('id'):
        existing = next((h for h in _load_hosts() if h['id'] == data['id']), None)
    host = _parse_host(data, existing)
    start = time.time()
    try:
        fs = SFTPFS(host)
    except Exception as e:  # noqa: BLE001
        raise UserError(_err_text(e)) from e
    try:
        home = fs.sftp.normalize('.')
    finally:
        fs.close()
    return jsonify({'status': 'success',
                    'message': f'Conexión correcta en {time.time() - start:.1f} s · carpeta inicial {home}'})


@bp.route('/tasks', methods=['POST'])
@_api
def api_save_task():
    data = request.get_json(silent=True) or {}
    with _store_lock:
        hosts = _load_hosts()
        tasks = _load_tasks()
        existing = None
        if data.get('id'):
            existing = next((t for t in tasks if t['id'] == data['id']), None)
            if not existing:
                raise UserError('La tarea no existe')
        task = _parse_task(data, hosts, existing)
        if existing:
            tasks = [task if t['id'] == task['id'] else t for t in tasks]
        else:
            if len(tasks) >= MAX_TASKS:
                raise UserError(f'Máximo {MAX_TASKS} tareas')
            tasks.append(task)
        _save_tasks(tasks)
    return jsonify({'status': 'success', 'task': _public_task(task, {h['id']: h for h in hosts}, datetime.now())})


@bp.route('/tasks/<task_id>', methods=['DELETE'])
@_api
def api_delete_task(task_id):
    with _job_lock:
        if _job['status'] == 'running' and _job['task_id'] == task_id:
            raise UserError('La tarea está en ejecución; cancélala antes de eliminarla')
    with _store_lock:
        tasks = _load_tasks()
        if not any(t['id'] == task_id for t in tasks):
            raise UserError('La tarea no existe')
        _save_tasks([t for t in tasks if t['id'] != task_id])
    return jsonify({'status': 'success'})


@bp.route('/tasks/<task_id>/run', methods=['POST'])
@_api
def api_run_task(task_id):
    data = request.get_json(silent=True) or {}
    paths = data.get('paths')
    if paths is not None:
        if not isinstance(paths, list) or not all(isinstance(p, str) for p in paths):
            raise UserError('Selección inválida')
        if not paths:
            raise UserError('Selecciona al menos un elemento')
    ok, msg = start_task(task_id, 'manual', paths)
    if not ok:
        return jsonify({'status': 'error', 'message': msg}), 409
    return jsonify({'status': 'success', 'message': msg})


@bp.route('/preview', methods=['POST'])
@_api
def api_preview():
    data = request.get_json(silent=True) or {}
    hosts = _load_hosts()
    by_id = {h['id']: h for h in hosts}
    if data.get('task_id'):
        task = next((t for t in _load_tasks() if t['id'] == data['task_id']), None)
        if not task:
            raise UserError('La tarea no existe')
        host_id, pattern = task['source']['host_id'], task['source']['path']
        min_age = float(task.get('min_age_hours') or 0)
        offset, older = task.get('date_offset_days'), task.get('date_include_older')
    else:
        src = data.get('source') or {}
        host_id = _check_host_id(src.get('host_id'), hosts, 'origen')
        pattern = _clean_path(src.get('path'), 'Origen', allow_glob=True)
        try:
            min_age = float(data.get('min_age_hours') or 0)
            offset = int(data.get('date_offset_days') or 0)
        except (TypeError, ValueError):
            raise UserError('Valores numéricos inválidos')
        if not 0 <= offset <= MAX_DATE_OFFSET:
            raise UserError(f'Los días a restar deben estar entre 0 y {MAX_DATE_OFFSET}')
        older = bool(data.get('date_include_older'))
    date_ctx = _date_context(pattern, offset, older)

    fs = _open_fs(host_id, by_id)
    try:
        items = expand_pattern(fs, pattern, date_ctx)
        deadline = time.time() + PREVIEW_SIZE_BUDGET
        cutoff = time.time() - min_age * 3600 if min_age > 0 else None
        out = []
        for it in items[:PREVIEW_LIMIT]:
            size = it.size
            if it.is_dir:
                try:
                    size = _tree_size(fs, it.path, deadline)
                except OSError:
                    size = None
            out.append({'name': it.name, 'path': it.path, 'is_dir': it.is_dir, 'size': size,
                        'mtime': it.mtime, 'eligible': cutoff is None or it.mtime <= cutoff})
    finally:
        fs.close()
    return jsonify({'status': 'success', 'items': out, 'total': len(items),
                    'truncated': len(items) > PREVIEW_LIMIT,
                    'resolved': describe_source(pattern, date_ctx) if date_ctx else None})
