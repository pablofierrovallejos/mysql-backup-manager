#!/bin/bash
#
# Script para inicializar directorios del host antes de iniciar Docker
# Ejecuta este script si deseas usar los montajes de volumen opcionales
#
# Uso:
#   sudo bash init-host-directories.sh
#

set -e

echo "=========================================="
echo "Inicializando directorios del host"
echo "=========================================="
echo ""

# Crear directorios para grabaciones si no existen
RECORDINGS_SOURCE="/home/pablo/recordings"
RECORDINGS_DEST="/mnt/recordings"

echo "Verificando directorio origen de grabaciones..."
if [ ! -d "$RECORDINGS_SOURCE" ]; then
    echo "  Creando $RECORDINGS_SOURCE"
    mkdir -p "$RECORDINGS_SOURCE"
    chown pablo:pablo "$RECORDINGS_SOURCE" 2>/dev/null || true
    echo "  ✓ Directorio creado"
else
    echo "  ✓ Directorio ya existe: $RECORDINGS_SOURCE"
fi

echo ""
echo "Verificando directorio destino de grabaciones..."
if [ ! -d "$RECORDINGS_DEST" ]; then
    echo "  Creando $RECORDINGS_DEST"
    mkdir -p "$RECORDINGS_DEST"
    chown pablo:pablo "$RECORDINGS_DEST" 2>/dev/null || true
    echo "  ✓ Directorio creado"
else
    echo "  ✓ Directorio ya existe: $RECORDINGS_DEST"
fi

echo ""
echo "=========================================="
echo "Directorios inicializados correctamente"
echo "=========================================="
echo ""
echo "Ahora puedes descomentar las líneas de montaje de volumen"
echo "en docker-compose.yml para habilitar la funcionalidad de"
echo "movimiento de grabaciones."
echo ""
echo "Para iniciar el contenedor:"
echo "  sudo docker-compose up -d"
echo ""
