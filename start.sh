#!/bin/bash
#
# Script de inicio para mysql-backup.
#
# Uso: sudo bash start.sh [up|down|restart|logs]
#
# Garantiza que los directorios de grabaciones existan en el host antes de
# llamar a docker-compose. Si la unidad de red no está montada, crea un
# directorio vacío local para que Docker no rechace el bind mount.
# Cuando la red sí esté disponible, Docker montará el path real y el
# contenedor verá los archivos.
#

set -e

ACTION="${1:-up}"
COMPOSE_CMD="docker-compose"

# Directorios de grabaciones referenciados en docker-compose.yml
HOST_DIRS=(
    "/home/pablo/recordings"
    "/mnt/recordings"
)

# ------------------------------------------------------------------ #
# Crear directorios en el host si no existen
# ------------------------------------------------------------------ #
if [[ "$ACTION" == "up" || "$ACTION" == "restart" ]]; then
    echo "[start.sh] Verificando directorios de montaje..."
    for DIR in "${HOST_DIRS[@]}"; do
        if [ ! -d "$DIR" ]; then
            echo "  [AVISO] '$DIR' no existe en el host. Creando directorio vacío como placeholder..."
            mkdir -p "$DIR"
            echo "  ✓ Creado: $DIR"
        else
            # Verificar si es un mountpoint real o un directorio local vacío
            if mountpoint -q "$DIR" 2>/dev/null; then
                echo "  ✓ Montado (red/fs): $DIR"
            else
                echo "  ~ Directorio local (sin montaje de red): $DIR"
            fi
        fi
    done
    echo ""
fi

# ------------------------------------------------------------------ #
# Ejecutar acción de Docker Compose
# ------------------------------------------------------------------ #
case "$ACTION" in
    up)
        echo "[start.sh] Iniciando contenedor..."
        $COMPOSE_CMD up -d
        echo ""
        echo "[start.sh] Contenedor iniciado. Logs:"
        $COMPOSE_CMD logs --tail=20
        ;;
    down)
        echo "[start.sh] Deteniendo contenedor..."
        $COMPOSE_CMD down
        ;;
    restart)
        echo "[start.sh] Reiniciando contenedor..."
        $COMPOSE_CMD down
        $COMPOSE_CMD up -d
        ;;
    logs)
        $COMPOSE_CMD logs -f
        ;;
    *)
        echo "Uso: $0 [up|down|restart|logs]"
        exit 1
        ;;
esac
