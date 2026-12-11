# Memoria del proyecto · Backup Monitor MySQL

Registro de cambios, decisiones y estado del despliegue. **Cada nueva versión debe agregarse al
[Historial de versiones](#historial-de-versiones)** (la más reciente arriba) usando la
[plantilla](#plantilla-para-nuevas-versiones) del final.

---

## Estado actual

| Elemento | Valor |
|---|---|
| Versión en producción | **v9** (desplegada el 10/12/2026 21:35) |
| Servidor | `192.168.2.93` (host `dell`, Ubuntu, kernel 6.8) |
| Carpeta del despliegue | `/home/pablo/jenkins/mysql-backup` |
| Contenedor | `mysql-backup` · puerto `5001 → 5000` |
| Imagen | `96552333aa/cron-mysql-cloud:v9` (construida **en el servidor**, no publicada en Docker Hub) |
| Volúmenes | `./backups:/app/backups` · `./logs:/app/logs_host` · `./data:/app/data` |
| Acceso SSH | usuario `pablo` (contraseña fuera de este documento); no pertenece al grupo `docker` → usar `sudo` |
| Backup de BD | origen `192.168.2.93:3306` (servidor índice 1 de `restore_targets.json`), diario a las **20:24** |

### Pendientes y observaciones

- **`ruleta_db` no existe en `192.168.2.93:3306`**: cada backup queda *Parcial* (4 de 5). Quitarla de la
  lista en *Configuración* o apuntar el origen al servidor donde exista.
- **Hora del backup de BD en 20:24**: se configuró para una prueba el 10/12; confirmar si debe volver a 23:30.
- **Servidor en la nube `34.176.99.217:9090` inaccesible desde el 26/06/2026** (error 2002): 167 noches
  consecutivas de backups fallidos hasta que se cambió el origen el 10/12.
- **Docker Hub**: las imágenes v6–v9 solo existen en el servidor. Si Jenkins ejecuta `docker compose pull`
  en esa carpeta fallará (el contenedor en marcha no se ve afectado).
- **Credenciales de Docker Hub de `root` en el servidor inválidas** (401 incluso para imágenes públicas).
  Los builds se hacen con una configuración vacía: `DOCKER_CONFIG=$(mktemp -d) docker build ...`.
- **Git**: nada de lo realizado el 10/12 está commiteado. `templates/`, `static/`, `file_backup.py` y
  `run_history.py` ni siquiera están versionados.
- **`docker-compose.yml` local ≠ servidor**: el local apunta a `v4` y monta las rutas de grabaciones; el del
  servidor apunta a `v9`, tiene esos montajes comentados y agrega `./data`.
- **`scheduler.py`** (preexistente): encabezado e imports duplicados, y el reemplazo de `flush` con lambda
  provoca un traceback inofensivo cuando un proceso corto termina.
- El backup de archivos solo acepta **contraseña SSH** (no llaves). La clave de cada host se acepta en la
  primera conexión y luego se verifica (`data/known_hosts`).

---

## Historial de versiones

### v9 · 10/12/2026 21:35 — Historial de respaldos, estado detallado y `{fecha_hoy-N}`

**Cambios**
- **Estado del último backup detallado**: *Exitoso* / *Parcial* (algunas bases fallaron) / *Falló* (todas),
  con texto "4 de 5 bases OK · falló ruleta_db" y el motivo al pasar el cursor. La tarjeta abre el historial.
  Antes cualquier falla se mostraba como "Con errores" sin detalle (parecía un falso error).
- **Visor de historial** (botón *Historial*):
  - *Ejecuciones*: cada backup de BD y de archivos con resultado por base/carpeta, disparo
    (programado/manual), duración, origen/destino y log completo filtrable y descargable.
    Filtros por tipo, estado y texto; paginación.
  - *Logs del sistema*: `backup_mysql.log`, `scheduler.log`, `flask.log` (últimas N líneas, filtro).
- **Historial reconstruido** desde `backup_mysql.log`: 168 ejecuciones desde el 26/06/2026
  (167 fallidas + 1 parcial). Se hace una sola vez (`data/.history_backfill_done`).
- **Variable en línea `{fecha_hoy-N}`** en el origen del backup de archivos (reemplaza el campo de días de v8):
  `{fecha_hoy-30}`, `{fecha_hoy-30:YYYY-MM-DD}`, `{fecha_hoy}`; también `+N`. El número queda guardado en la ruta.
- `backup_mysql.py`: resultado por base, **elimina el `.sql` parcial cuando un dump falla**, log por ejecución,
  `backup_status.json` en `/app/data`, registro en el historial; recibe `BACKUP_TRIGGER` (scheduled/manual).
- Nuevo módulo `run_history.py`; nuevas APIs `/api/history`, `/api/history/<id>`, `/api/history/<id>/log`,
  `/api/system-logs`; `/api/stats` agrega `last_status_detail`.

**Validación**: backup real de prueba (`gastos_db` + `ruleta_db`) en contenedor temporal antes del cambio →
estado parcial, archivo fallido eliminado, ejecución registrada. Tras el despliegue: 168 ejecuciones en el
historial, KPI "Parcial · 4 de 5", tareas/hosts/config intactos.

**Respaldo previo**: `logs/v8-20261210-213443/` (compose, estado, logs, `data.tgz`).
**Volver a v8**: `cd /home/pablo/jenkins/mysql-backup && sudo sed -i 's#:v9#:v8#' docker-compose.yml && sudo docker compose up -d`

### v8 · 10/12/2026 21:09 — Variable `{fecha_hoy}` en el backup de archivos

- `{fecha_hoy}` en la ruta de origen = hoy menos N días (campo separado, guardado en la tarea), formato
  `YYYYMMDD` o propio (`{fecha_hoy:YYYY-MM-DD}`). Se recalcula en cada ejecución → procesamiento rodante diario.
- Opción **"Incluir también fechas anteriores"**: recupera días que no se procesaron.
- Reemplazada en v9 por la sintaxis en línea `{fecha_hoy-N}` (las tareas antiguas siguen funcionando).

**Respaldo previo**: `logs/v7-20261210-210857/`.

### v7 · 10/12/2026 20:51 (reconstruida 20:54) — Backup de archivos entre hosts

- El botón *Grabaciones* pasa a ser **Backup archivos** (módulo `file_backup.py`, `paramiko 5.1.0`):
  - Hosts: *Local (contenedor)* o remotos por **SSH/SFTP**, con *Probar conexión*.
  - Tareas: origen (host + ruta/patrón glob) → destino (host + carpeta), modo **Copiar** (incremental)
    o **Mover** (copia, verifica tamaño y recién entonces borra; nunca borra lo que cambió durante la copia).
  - Antigüedad mínima, ejecución manual con selección de elementos, cancelación, progreso en vivo.
  - **Programación diaria** (hilo dentro del proceso web; ventana de recuperación de 3 h).
  - Migra la antigua configuración de grabaciones si existía.
- Nuevo volumen **`./data:/app/data`** para tareas, hosts y `known_hosts`.
- **Incidente**: al recrear el contenedor se perdió `backup_config.json` (vivía en `/app`, fuera de un volumen),
  guardado por el usuario a las 20:22 (origen índice 1, 20:24, 5 bases). Se reconstruyó desde los logs y se
  restauró. **Corrección permanente** (reconstrucción de v7 a las 20:54): la configuración vive en
  `/app/data/backup_config.json`, con migración automática desde la ruta anterior.
- Corregido un bloqueo de paramiko al leer y escribir en el mismo host con una sola sesión SFTP
  (se usa una sesión secundaria para escribir).

**Respaldos previos**: `logs/v6-20261210-205050/` + `docker-compose.yml.bak-v6-20261210-205050` (antes de v7);
`logs/v7-20261210-205423/` (antes de la reconstrucción; imagen anterior etiquetada `v7-previa`).

### v6 · 10/12/2026 20:19 — Rediseño de la interfaz y corrección del parpadeo

- **Interfaz rediseñada**: barra superior, tarjetas de resumen, tablas, modales y notificaciones nuevas;
  tema claro/oscuro; iconos SVG propios (sin CDN); diálogo de confirmación propio; adaptada a móvil.
  Login rediseñado sin Bootstrap/Font Awesome.
- **Parpadeo corregido**: se eliminó el `location.reload()` cada 60 s. Ahora el refresco es silencioso cada
  30 s, solo modifica lo que cambió y no toca la tabla con un modal abierto o filas seleccionadas.
- **Contraseñas fuera de las APIs**: `/api/restore-targets`, `/api/backup-config` y `/api/debug` ya no las
  devuelven; al guardar la configuración, una contraseña manual vacía conserva la guardada.
- Errores corregidos: botón "Ejecutar backup" bloqueado al cerrar el modal de progreso; botón "Guardar"
  deshabilitado si faltaba el host manual; escape de datos del servidor en el HTML.

**Respaldo previo**: `logs/v5-20261210-201843/` + `docker-compose.yml.bak-v5-20261210-201843`.

### v5 · 27/06/2026 — Versión previa a esta memoria

Versión en producción hasta el 10/12/2026. Interfaz original (gradientes violeta, recarga cada 60 s),
movimiento de grabaciones con rutas locales montadas.

---

## Arquitectura

| Archivo | Función |
|---|---|
| `web_monitor.py` | Flask: interfaz, APIs, login, backup manual, restauración, historial, logs del sistema. Inicia el programador de archivos y la importación del historial. |
| `scheduler.py` | Proceso que ejecuta `backup_mysql.py` a la hora configurada (relee la config cada minuto). |
| `backup_mysql.py` | `mysqldump` de cada base, compresión gzip, retención, estado y registro en el historial. |
| `file_backup.py` | Blueprint `/api/file-backup/*`: hosts, tareas, motor local/SFTP, programador diario, `{fecha_hoy-N}`. |
| `run_history.py` | Historial persistente (`history.jsonl` + `run_logs/`), ocultamiento de contraseñas, importación del log antiguo. |
| `templates/index.html`, `static/script.js`, `static/style.css` | Interfaz (sin dependencias externas). |
| `entrypoint-simple.sh` | Arranque del contenedor: Flask en segundo plano + scheduler en primer plano. |

### Datos persistentes (`/app/data` ⇄ `/home/pablo/jenkins/mysql-backup/data`, permisos 700)

| Archivo | Contenido |
|---|---|
| `backup_config.json` | Origen, hora y bases del backup de BD (contiene la contraseña si el origen es manual). |
| `backup_status.json` | Resultado de la última ejecución de BD. |
| `file_backup_hosts.json` | Hosts SSH **con contraseñas** (permisos 600; nunca se envían al navegador). |
| `file_backup_tasks.json` | Tareas de archivos y su última ejecución. |
| `known_hosts` | Claves SSH aceptadas de los hosts. |
| `history.jsonl`, `run_logs/` | Historial de ejecuciones (últimas 1500) y log de cada una. |
| `legacy_backup_mysql.log`, `.history_backfill_done` | Fuente y marca de la importación del historial anterior. |

Fuera del volumen (se pierden al recrear el contenedor): `/app/backup_mysql.log`, `/app/scheduler.log`,
`/app/flask.log`. El procedimiento de despliegue copia y restaura `backup_mysql.log`.

---

## Procedimiento de despliegue usado

1. Empaquetar el contexto de build: `Dockerfile .dockerignore backup_mysql.py web_monitor.py scheduler.py
   file_backup.py run_history.py restore_targets.json templates static entrypoint.sh entrypoint-simple.sh`.
2. Subirlo a `/tmp/mysql-backup-vN/` en el servidor y ejecutar el script de despliegue con `sudo`:
   1. **Verificar** que no haya un backup de BD ni una tarea de archivos en curso.
   2. **Construir** `96552333aa/cron-mysql-cloud:vN` con `DOCKER_CONFIG` vacío.
   3. **Validar** la imagen antes de tocar el contenedor (imports, pruebas funcionales en contenedor temporal).
   4. **Respaldar** en `logs/v<anterior>-<fecha>/`: `docker-compose.yml`, `backup_status.json`, logs y `data.tgz`.
   5. Cambiar el tag en `docker-compose.yml`, validar con `docker compose config -q` y `docker compose up -d`.
   6. Restaurar `backup_mysql.log` en el contenedor nuevo.
   7. **Verificar**: `/health`, login, APIs (estado, historial, tareas, hosts, config) y logs del arranque.
3. Revertir: volver a poner el tag anterior en `docker-compose.yml` y `sudo docker compose up -d`.

Imágenes disponibles en el servidor para revertir: `v5`, `v6`, `v7-previa`, `v7`, `v8`, `v9`.

---

## Plantilla para nuevas versiones

Copiar al inicio del [Historial de versiones](#historial-de-versiones) y actualizar la tabla de
[Estado actual](#estado-actual):

```markdown
### vN · DD/MM/AAAA HH:MM — Título breve

**Cambios**
- ...

**Validación**: qué se probó antes y después del despliegue.

**Respaldo previo**: `logs/v<N-1>-<AAAAMMDD-HHMMSS>/`
**Volver a v<N-1>**: `cd /home/pablo/jenkins/mysql-backup && sudo sed -i 's#:vN#:v<N-1>#' docker-compose.yml && sudo docker compose up -d`
```
