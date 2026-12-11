"""
Historial persistente de ejecuciones de respaldo (bases de datos y archivos).

- history.jsonl: una línea JSON por ejecución (append-only) en APP_DATA_DIR.
- run_logs/<id>.log: log completo de cada ejecución.
- Sin dependencias de Flask: lo usan tanto backup_mysql.py como la web.
"""
import json
import os
import random
import re
import string
import threading
from datetime import datetime
from pathlib import Path

DATA_DIR = Path(os.environ.get('APP_DATA_DIR', '/app/data'))
HISTORY_FILE = DATA_DIR / 'history.jsonl'
RUN_LOG_DIR = DATA_DIR / 'run_logs'
BACKFILL_MARKER = DATA_DIR / '.history_backfill_done'
MAX_RUNS = 1500

_lock = threading.Lock()
_SECRET_RE = re.compile(r'(--password=|(?:password|passwd|pwd)["\']?\s*[:=]\s*["\']?)([^\s"\',}]+)', re.I)


def sanitize(text):
    """Oculta contraseñas que pudieran aparecer en logs."""
    return _SECRET_RE.sub(r'\1***', text or '')


def classify(ok, failed):
    if not failed:
        return 'success'
    return 'partial' if ok else 'error'


def new_run_id(kind, when=None):
    when = when or datetime.now()
    suffix = ''.join(random.choices(string.ascii_lowercase + string.digits, k=4))
    return f'{kind}-{when:%Y%m%d-%H%M%S}-{suffix}'


def run_log_path(run_id):
    if not re.fullmatch(r'[a-z]+-\d{8}-\d{6}-[a-z0-9]{4}', run_id or ''):
        raise ValueError('Identificador de ejecución inválido')
    return RUN_LOG_DIR / f'{run_id}.log'


def write_run_log(run_id, text):
    RUN_LOG_DIR.mkdir(parents=True, exist_ok=True)
    run_log_path(run_id).write_text(sanitize(text), encoding='utf-8')


def append_run(record):
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    line = json.dumps(record, ensure_ascii=False) + '\n'
    with _lock:
        with open(HISTORY_FILE, 'a', encoding='utf-8') as f:
            try:
                import fcntl
                fcntl.flock(f, fcntl.LOCK_EX)   # backup_mysql.py y la web pueden escribir a la vez
            except (ImportError, OSError):
                pass
            f.write(line)
        _prune_if_needed()


def load_runs():
    if not HISTORY_FILE.exists():
        return []
    runs = []
    with open(HISTORY_FILE, encoding='utf-8') as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                runs.append(json.loads(line))
            except ValueError:
                continue
    runs.sort(key=lambda r: r.get('started_at') or '', reverse=True)
    return runs


def get_run(run_id):
    return next((r for r in load_runs() if r.get('id') == run_id), None)


def read_run_log(run_id):
    path = run_log_path(run_id)
    return path.read_text(encoding='utf-8', errors='replace') if path.exists() else None


def _prune_if_needed():
    """Conserva las MAX_RUNS ejecuciones más recientes (y sus logs)."""
    try:
        with open(HISTORY_FILE, encoding='utf-8') as f:
            count = sum(1 for _ in f)
    except OSError:
        return
    if count <= MAX_RUNS + 100:
        return
    runs = load_runs()
    keep, drop = runs[:MAX_RUNS], runs[MAX_RUNS:]
    tmp = HISTORY_FILE.with_name(HISTORY_FILE.name + '.tmp')
    with open(tmp, 'w', encoding='utf-8') as f:
        for r in reversed(keep):
            f.write(json.dumps(r, ensure_ascii=False) + '\n')
    os.replace(tmp, HISTORY_FILE)
    for r in drop:
        try:
            run_log_path(r['id']).unlink()
        except (OSError, ValueError, KeyError):
            pass


# ==========================================================================
# Reconstrucción del historial a partir del log antiguo de backup_mysql.py
# ==========================================================================
_LINE_RE = re.compile(r'^(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}),\d+ - (\w+) - (.*)$')
_P = {
    'host': re.compile(r'^Host MySQL: (\S+)'),
    'start_db': re.compile(r'^Iniciando backup de (.+?)\.\.\.$'),
    'ok': re.compile(r'^✓ Backup completado: (\S+) \(([\d.]+) MB\)'),
    'gz': re.compile(r'^\s*Archivo comprimido: (\S+) \(([\d.]+) MB\)'),
    'err': re.compile(r'^✗ Error (?:al crear backup de|inesperado al respaldar) (.+?): (.*)$'),
    'empty': re.compile(r'^✗ El archivo de backup está vacío'),
    'summary': re.compile(r'^RESUMEN: (\d+) exitosos, (\d+) fallidos'),
}


def _iso(ts):
    return datetime.strptime(ts, '%Y-%m-%d %H:%M:%S').isoformat(timespec='seconds')


def _db_record(run, finished_ts):
    items = run['items']
    for it in items:
        if it['status'] == 'running':
            it['status'], it['detail'] = 'error', 'Sin resultado (ejecución interrumpida)'
    ok = sum(1 for it in items if it['status'] == 'ok')
    failed = len(items) - ok
    started = datetime.strptime(run['started'], '%Y-%m-%d %H:%M:%S')
    finished = datetime.strptime(finished_ts, '%Y-%m-%d %H:%M:%S')
    return {
        'id': new_run_id('db', started),
        'kind': 'db',
        'name': 'Backup de bases de datos',
        'trigger': 'desconocido',
        'started_at': _iso(run['started']),
        'finished_at': _iso(finished_ts),
        'duration_s': max(0, (finished - started).total_seconds()),
        'status': classify(ok, failed),
        'summary': f'{ok} de {len(items)} bases respaldadas',
        'source': run.get('host') or '',
        'destination': f"/app/backups/{(run.get('host') or '').split(':')[0]}",
        'items': items,
        'bytes': sum(it.get('size') or 0 for it in items),
        'imported': True,
    }


def parse_backup_log(text):
    """Devuelve [(registro, líneas_de_log)] por cada ejecución encontrada en el log."""
    results, run, current, last_ts = [], None, None, None
    for raw in text.splitlines():
        m = _LINE_RE.match(raw)
        if not m:
            if run is not None and raw.strip():
                run['lines'].append(raw)
            continue
        ts, _level, msg = m.groups()
        if 'INICIO DEL PROCESO DE BACKUP' in msg:
            if run is not None:
                results.append((_db_record(run, last_ts or run['started']), run['lines']))
            run, current = {'started': ts, 'items': [], 'lines': [raw], 'host': None}, None
            last_ts = ts
            continue
        last_ts = ts
        if run is None:
            continue
        run['lines'].append(raw)
        if (h := _P['host'].match(msg)) and not run['host']:
            run['host'] = h.group(1)
        elif s := _P['start_db'].match(msg):
            current = {'name': s.group(1), 'status': 'running', 'detail': '', 'size': None, 'file': None}
            run['items'].append(current)
        elif (o := _P['ok'].match(msg)) and current:
            current.update(status='ok', file=o.group(1), size=int(float(o.group(2)) * 1024 * 1024),
                           detail='Respaldo completado')
        elif (g := _P['gz'].match(msg)) and current:
            current.update(file=g.group(1), size=int(float(g.group(2)) * 1024 * 1024))
        elif e := _P['err'].match(msg):
            target = next((it for it in reversed(run['items']) if it['name'] == e.group(1)), current)
            if target:
                target.update(status='error', detail=e.group(2).strip())
        elif _P['empty'].match(msg) and current:
            current.update(status='error', detail='El archivo de backup quedó vacío')
        elif _P['summary'].match(msg):
            results.append((_db_record(run, ts), run['lines']))
            run, current = None, None
    if run is not None:
        results.append((_db_record(run, last_ts or run['started']), run['lines']))
    return results


def backfill_from_logs(paths, logger=None):
    """Importa una sola vez las ejecuciones antiguas al historial."""
    if BACKFILL_MARKER.exists():
        return 0
    existing = {(r.get('kind'), r.get('started_at')) for r in load_runs()}
    seen, imported = set(), 0
    for path in paths:
        path = Path(path)
        if not path.exists():
            continue
        try:
            text = path.read_text(encoding='utf-8', errors='replace')
        except OSError:
            continue
        for record, lines in parse_backup_log(text):
            key = (record['kind'], record['started_at'])
            if key in existing or key in seen:
                continue
            seen.add(key)
            write_run_log(record['id'], '\n'.join(lines) + '\n')
            record['log'] = True
            append_run(record)
            imported += 1
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    BACKFILL_MARKER.write_text(datetime.now().isoformat(timespec='seconds'), encoding='utf-8')
    if logger:
        logger.info('[historial] %d ejecución(es) importadas desde logs anteriores', imported)
    return imported
