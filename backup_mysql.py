#!/usr/bin/env python3
"""
Script para respaldar bases de datos MySQL
Realiza backups de múltiples bases de datos y los guarda con fecha y hora
"""

import os
import subprocess
import datetime
import logging
import sys
import json
from pathlib import Path

import run_history

# Logging: stdout sin buffer + archivo absoluto -> visible en docker logs
logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s - %(levelname)s - %(message)s',
    handlers=[
        logging.StreamHandler(sys.stdout),
        logging.FileHandler('/app/backup_mysql.log'),
    ]
)

# Configuración de la base de datos: leída desde variables de entorno.
# Soporta dos nombres (MYSQL_* tiene prioridad sobre DB_* para compatibilidad
# con distintos entornos; docker-compose.yml usa DB_HOST/DB_PORT/DB_USER/DB_PASSWORD).
DB_HOST     = os.environ.get('MYSQL_HOST')     or os.environ.get('DB_HOST',     '127.0.0.1')
DB_PORT     = os.environ.get('MYSQL_PORT')     or os.environ.get('DB_PORT',     '3306')
DB_USER     = os.environ.get('MYSQL_USER')     or os.environ.get('DB_USER',     'root')
DB_PASSWORD = os.environ.get('MYSQL_PASSWORD') or os.environ.get('DB_PASSWORD', '')
# MYSQL_DATABASES puede ser "db1,db2,db3"; si no está definida se usa la lista por defecto
_dbs_env = os.environ.get('MYSQL_DATABASES', '')
DATABASES = [d.strip() for d in _dbs_env.split(',') if d.strip()] or \
            ['db_springboot_cloud', 'gastos_db', 'ruleta_db', 'traking', 'telegram_bot']

RETENTION_DAYS = int(os.environ.get('BACKUP_RETENTION_DAYS', os.environ.get('RETENTION_DAYS', 30)))

# Override con selección guardada desde la UI (backup_config.json + restore_targets.json)
# La configuración vive en el volumen persistente APP_DATA_DIR; /app es la ubicación anterior
_cfg_file     = Path(os.environ.get('APP_DATA_DIR', '/app/data')) / 'backup_config.json'
if not _cfg_file.exists():
    _cfg_file = Path('/app/backup_config.json')
_targets_file = Path('/app/restore_targets.json')
if _cfg_file.exists() and _targets_file.exists():
    try:
        with open(_cfg_file, 'r', encoding='utf-8') as _f:
            _saved = json.load(_f)
        _idx = _saved.get('source_db_index')
        _manual = _saved.get('source_manual')
        if _manual and _manual.get('host'):
            # Entrada manual tiene prioridad sobre el índice
            DB_HOST     = _manual.get('host', DB_HOST)
            DB_PORT     = str(_manual.get('port', DB_PORT))
            DB_USER     = _manual.get('user', DB_USER)
            DB_PASSWORD = _manual.get('password', DB_PASSWORD)
        elif _idx is not None:
            with open(_targets_file, 'r', encoding='utf-8') as _f:
                _sources = json.load(_f).get('databases', [])
            if 0 <= int(_idx) < len(_sources):
                _src = _sources[int(_idx)]
                DB_HOST     = _src.get('host', DB_HOST)
                DB_PORT     = str(_src.get('port', DB_PORT))
                DB_USER     = _src.get('user', DB_USER)
                DB_PASSWORD = _src.get('password', DB_PASSWORD)
        if 'databases' in _saved and _saved['databases']:
            DATABASES = _saved['databases']
    except Exception as _e:
        logging.warning(f"No se pudo aplicar configuración guardada: {_e}")


# Directorio para guardar los backups: subcarpeta por host de origen
BACKUP_DIR = Path('/app/backups') / DB_HOST
BACKUP_DIR.mkdir(parents=True, exist_ok=True)

logging.info(f"[init] BACKUP_DIR={BACKUP_DIR.resolve()}  RETENTION_DAYS={RETENTION_DAYS}")
logging.info(f"[init] Host MySQL: {DB_HOST}:{DB_PORT}  Usuario: {DB_USER}")
logging.info(f"[init] Bases de datos: {DATABASES}")


def create_backup(database_name):
    """
    Crea un backup de una base de datos específica
    
    Args:
        database_name (str): Nombre de la base de datos a respaldar
        
    Returns:
        dict: resultado {'name', 'status': 'ok'|'error', 'detail', 'size', 'file'}
    """
    result_info = {'name': database_name, 'status': 'error', 'detail': '', 'size': None, 'file': None}
    backup_path = None
    try:
        # Generar nombre del archivo con fecha y hora
        timestamp = datetime.datetime.now().strftime('%Y%m%d_%H%M%S')
        backup_filename = f"{database_name}_{timestamp}.sql"
        backup_path = BACKUP_DIR / backup_filename

        logging.info(f"Iniciando backup de {database_name}...")
        logging.info(f"[cmd] Directorio destino: {BACKUP_DIR} (existe={BACKUP_DIR.exists()})")
        logging.info(f"[cmd] Archivo destino: {backup_path}")

        # Comando mysqldump con todos los objetos de la base de datos
        cmd = [
            'mysqldump',
            f'--host={DB_HOST}',
            f'--port={DB_PORT}',
            f'--user={DB_USER}',
            f'--password={DB_PASSWORD}',
            '--skip-ssl',
            '--single-transaction',
            '--routines',           # Incluir procedimientos almacenados y funciones
            '--triggers',           # Incluir triggers
            '--events',             # Incluir eventos programados
            '--skip-add-drop-table',  # No agregar DROP TABLE (para preservar estructura)
            '--databases',          # Usar formato --databases para incluir CREATE DATABASE
            database_name
        ]

        # Log del comando sin password
        cmd_safe = [c if not c.startswith('--password') else '--password=***' for c in cmd]
        logging.info(f"[cmd] Ejecutando: {' '.join(cmd_safe)}")
        
        # Ejecutar el comando y guardar el resultado
        with open(backup_path, 'w', encoding='utf-8') as backup_file:
            result = subprocess.run(
                cmd,
                stdout=backup_file,
                stderr=subprocess.PIPE,
                text=True,
                check=True
            )
        
        # Verificar que el archivo se creó y tiene contenido
        if backup_path.exists() and backup_path.stat().st_size > 0:
            size_mb = backup_path.stat().st_size / (1024 * 1024)
            logging.info(f"✓ Backup completado: {backup_filename} ({size_mb:.2f} MB)")
            
            # Comprimir el archivo (opcional)
            final_path = compress_backup(backup_path) or backup_path
            result_info.update(status='ok', detail='Respaldo completado', file=final_path.name,
                               size=final_path.stat().st_size if final_path.exists() else None)
            return result_info
        else:
            logging.error(f"✗ El archivo de backup está vacío: {backup_filename}")
            result_info['detail'] = 'El archivo de backup quedó vacío'

    except subprocess.CalledProcessError as e:
        logging.error(f"✗ Error al crear backup de {database_name}: {e.stderr}")
        result_info['detail'] = (e.stderr or '').strip().splitlines()[0] if (e.stderr or '').strip() else f'mysqldump terminó con código {e.returncode}'
    except Exception as e:
        logging.error(f"✗ Error inesperado al respaldar {database_name}: {str(e)}")
        result_info['detail'] = str(e)

    # Un dump fallido deja un .sql parcial o vacío: no debe quedar entre los respaldos
    if backup_path is not None and backup_path.exists():
        try:
            backup_path.unlink()
            logging.info(f"  Eliminado archivo parcial: {backup_path.name}")
        except OSError as e:
            logging.warning(f"  No se pudo eliminar el archivo parcial {backup_path.name}: {e}")
    return result_info


def compress_backup(backup_path):
    """
    Comprime el archivo de backup usando gzip
    
    Args:
        backup_path (Path): Ruta del archivo a comprimir
    """
    try:
        import gzip
        import shutil
        
        gz_path = Path(str(backup_path) + '.gz')
        
        with open(backup_path, 'rb') as f_in:
            with gzip.open(gz_path, 'wb') as f_out:
                shutil.copyfileobj(f_in, f_out)
        
        # Eliminar el archivo original sin comprimir
        backup_path.unlink()
        
        size_mb = gz_path.stat().st_size / (1024 * 1024)
        logging.info(f"  Archivo comprimido: {gz_path.name} ({size_mb:.2f} MB)")
        return gz_path

    except Exception as e:
        logging.warning(f"  No se pudo comprimir el archivo: {str(e)}")
        return None


def cleanup_old_backups():
    """
    Elimina backups más antiguos que RETENTION_DAYS
    """
    try:
        cutoff_date = datetime.datetime.now() - datetime.timedelta(days=RETENTION_DAYS)
        deleted_count = 0
        
        for backup_file in BACKUP_DIR.glob('*.sql.gz'):
            file_time = datetime.datetime.fromtimestamp(backup_file.stat().st_mtime)
            if file_time < cutoff_date:
                backup_file.unlink()
                deleted_count += 1
                logging.info(f"Eliminado backup antiguo: {backup_file.name}")
        
        for backup_file in BACKUP_DIR.glob('*.sql'):
            file_time = datetime.datetime.fromtimestamp(backup_file.stat().st_mtime)
            if file_time < cutoff_date:
                backup_file.unlink()
                deleted_count += 1
                logging.info(f"Eliminado backup antiguo: {backup_file.name}")
        
        if deleted_count > 0:
            logging.info(f"Total de backups antiguos eliminados: {deleted_count}")
            
    except Exception as e:
        logging.warning(f"Error al limpiar backups antiguos: {str(e)}")


def main():
    """
    Función principal que ejecuta el proceso de backup
    """
    started = datetime.datetime.now()
    run_id = run_history.new_run_id('db', started)
    run_log_handler = None
    try:
        run_history.RUN_LOG_DIR.mkdir(parents=True, exist_ok=True)
        run_log_handler = logging.FileHandler(run_history.run_log_path(run_id), encoding='utf-8')
        run_log_handler.setFormatter(logging.Formatter('%(asctime)s - %(levelname)s - %(message)s'))
        logging.getLogger().addHandler(run_log_handler)
    except Exception as e:
        logging.warning(f"No se pudo crear el log de la ejecución: {e}")

    logging.info("="*60)
    logging.info("INICIO DEL PROCESO DE BACKUP")
    logging.info(f"Host MySQL: {DB_HOST}:{DB_PORT}  Usuario: {DB_USER}")
    logging.info(f"Bases de datos a respaldar: {DATABASES}")
    logging.info("="*60)
    
    # Realizar backup de cada base de datos
    results = [create_backup(database) for database in DATABASES]
    success_count = sum(1 for r in results if r['status'] == 'ok')
    failed_count = len(results) - success_count
    
    # Limpiar backups antiguos
    cleanup_old_backups()
    
    # Resumen
    logging.info("="*60)
    logging.info(f"RESUMEN: {success_count} exitosos, {failed_count} fallidos")
    logging.info("="*60)
    
    finished = datetime.datetime.now()
    status = run_history.classify(success_count, failed_count)

    # Guardar estado en archivo JSON para monitoreo web (en el volumen persistente)
    status_data = {
        'timestamp': finished.isoformat(),
        'success_count': success_count,
        'failed_count': failed_count,
        'total_databases': len(DATABASES),
        'status': status,
        'databases': DATABASES,
        'results': results,
        'host': f'{DB_HOST}:{DB_PORT}',
        'run_id': run_id,
    }
    try:
        status_file = run_history.DATA_DIR / 'backup_status.json'
        status_file.parent.mkdir(parents=True, exist_ok=True)
        with open(status_file, 'w', encoding='utf-8') as f:
            json.dump(status_data, f, indent=2, ensure_ascii=False)
    except Exception as e:
        logging.warning(f"No se pudo guardar el archivo de estado: {str(e)}")

    # Registrar la ejecución en el historial
    if run_log_handler is not None:
        logging.getLogger().removeHandler(run_log_handler)
        run_log_handler.close()
    try:
        log_text = run_history.read_run_log(run_id)
        if log_text is not None:
            run_history.write_run_log(run_id, log_text)   # ocultar posibles contraseñas
        run_history.append_run({
            'id': run_id,
            'kind': 'db',
            'name': 'Backup de bases de datos',
            'trigger': os.environ.get('BACKUP_TRIGGER', 'desconocido'),
            'started_at': started.isoformat(timespec='seconds'),
            'finished_at': finished.isoformat(timespec='seconds'),
            'duration_s': round((finished - started).total_seconds(), 1),
            'status': status,
            'summary': f'{success_count} de {len(results)} bases respaldadas',
            'source': f'{DB_HOST}:{DB_PORT}',
            'destination': str(BACKUP_DIR),
            'items': results,
            'bytes': sum(r.get('size') or 0 for r in results),
            'log': log_text is not None,
        })
    except Exception as e:
        logging.warning(f"No se pudo registrar la ejecución en el historial: {e}")

    # Retornar código de salida
    return 0 if failed_count == 0 else 1


if __name__ == '__main__':
    exit(main())
