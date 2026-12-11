#!/usr/bin/env python3
"""
Scheduler para ejecutar backups de MySQL usando Python schedule
"""

import schedule
import time
import subprocess
import logging
import json
from datetime import datetime
from pathlib import Path

#!/usr/bin/env python3
"""
Scheduler para ejecutar backups de MySQL usando Python schedule
"""

import schedule
import time
import subprocess
import logging
import os
import sys
import json
from datetime import datetime
from pathlib import Path

# Configurar logging: stdout sin buffer para que docker logs los vea en tiempo real
logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s - %(levelname)s - %(message)s',
    handlers=[
        logging.StreamHandler(sys.stdout),
        logging.FileHandler('/app/scheduler.log'),
    ]
)
# Forzar flush inmediato en cada mensaje
for h in logging.getLogger().handlers:
    h.flush = lambda: h.stream.flush() if hasattr(h, 'stream') else None

CONFIG_FILE = Path(os.environ.get('APP_DATA_DIR', '/app/data')) / 'backup_config.json'
LEGACY_CONFIG_FILE = Path('/app/backup_config.json')   # ubicación anterior (no persistente)
_current_schedule_time = None


def load_schedule_time():
    """Lee la hora programada desde el archivo de configuración"""
    config_file = CONFIG_FILE if CONFIG_FILE.exists() else LEGACY_CONFIG_FILE
    if config_file.exists():
        try:
            with open(config_file, 'r', encoding='utf-8') as f:
                config = json.load(f)
            return config.get('schedule_time', '23:30')
        except Exception as e:
            logging.warning(f"No se pudo leer la configuración: {e}")
    return '23:30'


def run_backup():
    """Ejecutar el script de backup con salida en tiempo real"""
    start_time = datetime.now()
    logging.info("=" * 60)
    logging.info("BACKUP PROGRAMADO iniciado")
    logging.info(f"Hora de inicio: {start_time.strftime('%Y-%m-%d %H:%M:%S')}")
    logging.info("=" * 60)
    sys.stdout.flush()

    try:
        # NO usar capture_output=True: en su lugar, capturar en tiempo real
        proc = subprocess.Popen(
            ['python', '-u', '/app/backup_mysql.py'],
            env={**os.environ, 'BACKUP_TRIGGER': 'scheduled'},   # queda registrado en el historial
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            bufsize=1,           # line-buffered
        )

        # Re-emitir cada línea a medida que llega -> visible en docker logs
        for line in proc.stdout:
            line = line.rstrip('\n')
            if line.strip():
                logging.info('[backup] %s', line)
                sys.stdout.flush()

        proc.wait()
        elapsed = (datetime.now() - start_time).total_seconds()

        if proc.returncode == 0:
            logging.info("=" * 60)
            logging.info(f"BACKUP PROGRAMADO completado exitosamente (dur: {elapsed:.1f}s)")
            logging.info("=" * 60)
        else:
            logging.error("=" * 60)
            logging.error(f"BACKUP PROGRAMADO falló (código de salida: {proc.returncode}, dur: {elapsed:.1f}s)")
            logging.error("=" * 60)

    except Exception as e:
        logging.exception("Error inesperado al ejecutar backup: %s", e)
    finally:
        sys.stdout.flush()


def update_schedule_if_changed():
    """Actualiza la programación si la hora configurada cambió"""
    global _current_schedule_time
    new_time = load_schedule_time()
    if new_time != _current_schedule_time:
        schedule.clear()
        schedule.every().day.at(new_time).do(run_backup)
        _current_schedule_time = new_time
        logging.info(f"Programación actualizada: backup diario a las {new_time}")


def main():
    logging.info("=" * 60)
    logging.info("Scheduler iniciado")
    logging.info(f"Zona horaria: {time.tzname}")
    logging.info(f"Hora actual: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}")
    logging.info("=" * 60)

    # Configurar schedule inicial (y re-verificar en cada ciclo)
    update_schedule_if_changed()
    logging.info("Scheduler configurado. Esperando hora programada...")

    # Mantener el scheduler corriendo, verificando cambios de configuración cada minuto
    while True:
        update_schedule_if_changed()
        schedule.run_pending()
        time.sleep(60)

if __name__ == '__main__':
    main()
