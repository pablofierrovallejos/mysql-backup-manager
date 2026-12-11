# FIX: Problema de Montaje de Volúmenes de Red

## Problema Original

El contenedor Docker no iniciaba cuando las rutas de red `/home/pablo/recordings` o `/mnt/recordings` no estaban disponibles, mostrando el siguiente error:

```
Error response from daemon: failed to create task for container: failed to create shim task: OCI runtime create failed: runc create failed: unable to start container process: error during container init: error mounting "/mnt/recordings" to rootfs at "/mnt/recordings": mount src=/mnt/recordings, dst=/mnt/recordings, dstFd=/proc/thread-self/fd/11, flags=MS_BIND|MS_REC: no such file or directory
```

## Solución Implementada

Se realizaron los siguientes cambios para que el contenedor inicie independientemente de si las rutas de red están disponibles:

### 1. Modificación de docker-compose.yml

Los montajes de volumen para grabaciones ahora están **comentados por defecto**:

```yaml
volumes:
  - ./backups:/app/backups
  - ./logs:/app/logs_host
  # NOTA: Los siguientes montajes son opcionales. Si las rutas no existen en el host,
  # el contenedor creará directorios vacíos internos.
  # Descomenta estas líneas solo si las rutas existen en tu sistema:
  # - /home/pablo/recordings:/home/pablo/recordings
  # - /mnt/recordings:/mnt/recordings
```

### 2. Actualización del entrypoint.sh

El script de inicialización ahora crea los directorios dentro del contenedor aunque no estén montados:

```bash
# Crear directorios de grabaciones si no existen (para cuando no están montados)
mkdir -p /home/pablo/recordings
mkdir -p /mnt/recordings
```

### 3. Mejoras en web_monitor.py

Se añadieron validaciones para manejar graciosamente cuando las rutas no existen:

- **En `recordings_preview()`**: Verifica que el directorio base existe antes de buscar archivos
- **En `recordings_move()`**: Intenta crear el directorio destino y reporta error claro si no es posible

### 4. Script de Inicialización del Host

Se creó `init-host-directories.sh` para facilitar la creación de directorios en el host cuando sea necesario:

```bash
sudo bash init-host-directories.sh
```

## Cómo Usar

### Opción A: Solo Backups de Base de Datos (Recomendado)

Si solo necesitas los backups de MySQL, **no hagas nada más**. El contenedor iniciará correctamente:

```bash
sudo docker-compose up -d
```

### Opción B: Con Funcionalidad de Movimiento de Grabaciones

Si necesitas la funcionalidad de mover grabaciones:

1. **Crea los directorios en el host:**
   ```bash
   sudo bash init-host-directories.sh
   ```

2. **Descomenta las líneas de volumen en docker-compose.yml:**
   ```yaml
   - /home/pablo/recordings:/home/pablo/recordings
   - /mnt/recordings:/mnt/recordings
   ```

3. **Inicia el contenedor:**
   ```bash
   sudo docker-compose up -d
   ```

## Verificación

Para verificar que el contenedor está funcionando correctamente:

```bash
# Ver estado del contenedor
sudo docker ps | grep mysql-backup

# Ver logs
sudo docker logs mysql-backup

# Ver logs en tiempo real
sudo docker logs -f mysql-backup

# Acceder al monitor web
# Abrir en navegador: http://localhost:5001
```

## Notas Importantes

- El contenedor ahora es **más robusto** y no falla si las rutas de red no están disponibles
- Los backups de MySQL funcionan **independientemente** de las rutas de grabaciones
- La funcionalidad de movimiento de grabaciones solo se activa si los volúmenes están montados
- Los directorios vacíos dentro del contenedor no afectan el funcionamiento normal

## Solución de Problemas

### El contenedor no inicia

1. Verifica que los directorios locales existen:
   ```bash
   ls -la ./backups ./logs
   ```

2. Si no existen, créalos:
   ```bash
   mkdir -p backups logs
   ```

### La funcionalidad de grabaciones no funciona

1. Verifica que los volúmenes están descomentados en `docker-compose.yml`
2. Verifica que los directorios existen en el host:
   ```bash
   ls -la /home/pablo/recordings /mnt/recordings
   ```
3. Si no existen, ejecuta el script de inicialización:
   ```bash
   sudo bash init-host-directories.sh
   ```

### Permisos insuficientes

Si hay problemas de permisos:

```bash
# Dar permisos a los directorios
sudo chown -R pablo:pablo /home/pablo/recordings
sudo chown -R pablo:pablo /mnt/recordings
sudo chmod -R 755 /home/pablo/recordings
sudo chmod -R 755 /mnt/recordings
```

## Resumen de Archivos Modificados

- ✅ `docker-compose.yml` - Montajes opcionales comentados
- ✅ `entrypoint.sh` - Creación de directorios dentro del contenedor
- ✅ `web_monitor.py` - Validación de rutas antes de usar
- ✅ `init-host-directories.sh` - Script de inicialización del host (nuevo)
- ✅ `README.md` - Documentación actualizada
- ✅ `FIX_MONTAJES.md` - Este documento (nuevo)
