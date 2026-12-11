#!/bin/bash
set -e

echo "=========================================="
echo "Iniciando contenedor de Backup MySQL"
echo "=========================================="
echo "Fecha: $(date)"
echo "Zona horaria: $TZ"
echo ""

# Verificar dependencias
if ! command -v mysqldump &> /dev/null; then
    echo "ERROR: mysqldump no está instalado"
    exit 1
fi

if ! command -v python &> /dev/null; then
    echo "ERROR: Python no está instalado"
    exit 1
fi

echo "✓ mysqldump: $(mysqldump --version | head -1)"
echo "✓ Python: $(python --version)"
echo ""

# Crear directorio de backups y archivos de log
mkdir -p /app/backups
touch /app/backup_mysql.log /app/flask.log /app/scheduler.log

echo "Configuración:"
echo "- Directorio de backups: /app/backups"
echo "- Programación: configurada dinámicamente (por defecto 23:30)"
echo "- Monitor Web: http://<host>:5000"
echo ""

# Iniciar Flask en background
# Usar 'tee' para enviar los logs tanto a docker logs (stdout) como al archivo
echo "Iniciando monitor web Flask..."
PYTHONUNBUFFERED=1 python -u /app/web_monitor.py 2>&1 | tee -a /app/flask.log &
FLASK_PID=$!
echo "✓ Flask iniciado (PID $FLASK_PID)"
echo ""

# Iniciar scheduler en foreground con logs visibles en docker logs
echo "Iniciando scheduler de backups..."
echo "=========================================="
export PYTHONUNBUFFERED=1
exec python -u /app/scheduler.py
