# Sistema de gestión de licencias

Aplicación web de ejemplo para solicitar, aprobar y administrar licencias por equipo.

- **Tecnología:** Python 3.13 + Flask, base de datos SQLite, servida con gunicorn dentro de Docker.
- **Puerto:** `2026`
- **Datos:** todo lo que hay que respaldar está en la carpeta `data/`.

---

## Índice

1. [Funcionalidades](#funcionalidades)
2. [Estructura del proyecto](#estructura-del-proyecto)
3. [Puesta en marcha local](#puesta-en-marcha-local)
4. [Despliegue en el servidor](#despliegue-en-el-servidor)
5. [Configuración (`.env`)](#configuración-env)
6. [Notificaciones por correo](#notificaciones-por-correo)
7. [Operación diaria](#operación-diaria)
8. [Respaldo y restauración](#respaldo-y-restauración)
9. [Reglas de negocio](#reglas-de-negocio)
10. [Solución de problemas](#solución-de-problemas)

---

## Funcionalidades

### Roles

| Rol | Puede |
|---|---|
| **usuario** | Solicitar licencias, ver su saldo, cancelar sus solicitudes pendientes, cambiar su contraseña. |
| **supervisor** | Lo anterior + aprobar/rechazar solicitudes **de su área**. |
| **admin** | Todo: aprobar/rechazar cualquier solicitud, cancelar aprobadas, gestionar áreas, feriados y funcionarios (crear, editar días asignados, desactivar, reactivar, eliminar). |

### Tipos de licencia

| Tipo | Descuenta saldo |
|---|---|
| LICENCIA ANUAL (20 días por defecto) | Sí |
| POR ESTUDIO | Sí |
| P.ENFERMO | Sí |
| COMPENSADO | Sí |
| LICENCIA AL EXTERIOR (pide país de destino) | Sí |
| CUMPLEAÑOS | No |
| POR FALLECIMIENTO | No |
| TELETRABAJO | No |

### Al solicitar una licencia

- Se cuentan solo **días hábiles** (sin sábados, domingos ni feriados cargados).
- El primer y el último día deben ser hábiles.
- Se controla el **saldo** disponible del tipo de licencia en el ciclo anual.
- Se controla el **cupo por área** (cuántas personas pueden faltar el mismo día).
- Se bloquean las **parejas incompatibles** (ver [Reglas de negocio](#reglas-de-negocio)).
- Se avisa si un compañero del área ya pidió esos días.
- Si se pide con **menos de 48 hs de anticipación**, se registra igual pero aparece un popup *"SOLICITUD SUJETA A AUTORIZACIÓN"*.
- Se envía un **correo de aviso** al responsable (ver [Notificaciones por correo](#notificaciones-por-correo)).

Todas las solicitudes quedan en estado **Pendiente** hasta que un admin o supervisor las aprueba o rechaza. El saldo se descuenta al **aprobar** y se reintegra si una aprobada se cancela o se borra.

---

## Estructura del proyecto

```
sistema-de-licencias-anuales/
├── app.py               # Toda la aplicación (rutas, reglas, BD, correo)
├── templates/
│   └── panel.html       # Interfaz web (Bootstrap 5)
├── requirements.txt     # Flask + gunicorn
├── Dockerfile           # Imagen de la app
├── docker-compose.yml   # Cómo levantarla
├── .dockerignore
├── .env.example         # Modelo de configuración
├── .env                 # Configuración real (NO se sube a ningún repositorio)
└── data/                # Datos locales persistentes (ignorado por Git)
    ├── licencias.db     # Base de datos SQLite
    └── logs/
        ├── errores.log  # Errores internos de la app
        └── correo.log   # Registro de cada correo enviado o fallido
```

La base de datos se crea sola al iniciar por primera vez. Se cargan equipos y cuentas ficticias de demostración (`admin_demo` y `usuario1`–`usuario7`), todas con contraseña `1234`. Son solo para pruebas locales: cámbialas antes de cualquier despliegue y no uses estos datos de ejemplo en producción.

---

## Puesta en marcha local

Requisito: Docker Desktop abierto.

```bash
cd sistema-de-licencias-anuales
cp .env.example .env
sed -i.bak "s/^SECRET_KEY=.*/SECRET_KEY=$(openssl rand -hex 32)/" .env
rm .env.bak
docker compose up -d --build
```

Abrir <http://localhost:2026>.

---

## Despliegue en el servidor

Requisitos en el servidor: Docker y el plugin `docker compose`.

**1. Copiar el código**. La carpeta `data/` no se incluye en el repositorio y se crea al iniciar:

```bash
scp -r sistema-de-licencias-anuales usuario@servidor:/opt/
```

**2. En el servidor:**

```bash
cd /opt/sistema-de-licencias-anuales

# Configuración
cp .env.example .env
sed -i "s|^SECRET_KEY=.*|SECRET_KEY=$(openssl rand -hex 32)|" .env
nano .env                  # completar datos del correo

# Permisos: el contenedor corre con el usuario 1000
sudo chown -R 1000:1000 data

# Levantar
docker compose up -d --build
```

**3. Verificar:**

```bash
docker compose ps
docker compose logs --tail 20
```

La app queda en `http://<ip-del-servidor>:2026` y se reinicia sola si el servidor se reinicia (`restart: unless-stopped`).

> Si el servidor tiene firewall, habilitar el puerto 2026/tcp. Para cambiar el puerto externo, editar en `docker-compose.yml` la línea `"2026:2026"` → `"PUERTO:2026"`.

---

## Configuración (`.env`)

| Variable | Para qué sirve | Valor por defecto |
|---|---|---|
| `SECRET_KEY` | Firma las sesiones de login. Debe ser larga y aleatoria. Si cambia, todos deben volver a iniciar sesión. | Requerida para Docker |
| `NOTIFY_TO` | Destinatario(s) de los avisos. Varios separados por coma. | `admin@example.invalid` (ficticio) |
| `SMTP_HOST` | Servidor de correo saliente. **Vacío = no se envían correos.** | *(vacío)* |
| `SMTP_PORT` | Puerto SMTP: 25, 587 o 465. | `25` |
| `SMTP_SECURITY` | `none`, `starttls` (habitual con 587) o `ssl` (habitual con 465). | `none` |
| `SMTP_USER` | Usuario SMTP. Vacío si el servidor permite enviar sin autenticar desde la red interna. | *(vacío)* |
| `SMTP_PASSWORD` | Contraseña SMTP. | *(vacío)* |
| `SMTP_FROM` | Remitente que aparece en los correos. | `licencias@example.invalid` (ficticio) |

Valores fijos en `docker-compose.yml` / `Dockerfile`:

| Variable | Valor | Nota |
|---|---|---|
| `TZ` | `America/Montevideo` | Afecta la regla de 48 hs y las fechas de registro. |
| `DATABASE_PATH` | `/data/licencias.db` | Dentro del contenedor. |
| `LOGS_DIR` | `/data/logs` | Dentro del contenedor. |

Después de modificar `.env`, aplicar con:

```bash
docker compose up -d
```

---

## Notificaciones por correo

Cada vez que se registra una solicitud se envía un correo a `NOTIFY_TO`.

**Asunto:**

- Solicitud normal: `Nueva solicitud de licencia - NOMBRE - TIPO`
- Con menos de 48 hs de anticipación: `Solicitud de Excepcion - 48hrs - NOMBRE - TIPO`

**Cuerpo:** funcionario, área, tipo, fechas desde/hasta, días hábiles, ciclo anual, destino (si es al exterior), observaciones, compañeros con licencia superpuesta, la advertencia de las 48 hs si corresponde, y fecha/hora de ingreso.

El envío se hace **en segundo plano**: si el servidor de correo está caído o mal configurado, la solicitud se guarda igual y el funcionario no ve ningún error. Cada intento queda en `data/logs/correo.log`:

```
[2026-11-27 09:03:51] Enviado a admin@example.invalid: Nueva solicitud de licencia - ...
[2026-11-27 09:04:04] ERROR enviando '...': gaierror(-2, 'Name or service not known')
[2026-11-27 09:07:58] SMTP no configurado, no se envió: ...
```

**Probar la configuración de correo** sin crear una solicitud:

```bash
docker compose exec licencias python -c "import app; app._enviar_correo('Prueba licencias', 'Correo de prueba')"
tail -1 data/logs/correo.log
```

---

## Operación diaria

| Acción | Comando |
|---|---|
| Ver estado | `docker compose ps` |
| Ver logs en vivo | `docker compose logs -f` |
| Reiniciar | `docker compose restart` |
| Apagar | `docker compose down` *(los datos quedan en `data/`)* |
| Encender | `docker compose up -d` |
| Aplicar cambios de código | `docker compose up -d --build` |
| Ver errores de la app | `tail -50 data/logs/errores.log` |
| Ver correos enviados | `tail -50 data/logs/correo.log` |

### Actualizar la aplicación

1. Reemplazar `app.py` y/o `templates/` en el servidor (**no tocar `data/` ni `.env`**).
2. `docker compose up -d --build`

Los cambios de estructura de la base se aplican solos al arrancar.

---

## Respaldo y restauración

Todo el estado está en `data/licencias.db`. Respaldo en caliente (sin apagar la app):

```bash
sqlite3 data/licencias.db ".backup 'backup_$(date +%F).db'"
```

O, si `sqlite3` no está instalado en el servidor, apagando un momento:

```bash
docker compose stop && cp data/licencias.db backup_$(date +%F).db && docker compose start
```

**Respaldo automático diario** (crontab del servidor, a las 02:00, conserva 30 días):

```cron
0 2 * * * cd /opt/sistema-de-licencias-anuales && mkdir -p backups && sqlite3 data/licencias.db ".backup 'backups/licencias_$(date +\%F).db'" && find backups -name '*.db' -mtime +30 -delete
```

**Restaurar:**

```bash
docker compose down
cp backup_AAAA-MM-DD.db data/licencias.db
sudo chown 1000:1000 data/licencias.db
docker compose up -d
```

---

## Reglas de negocio

Todas están en `app.py`; las principales constantes están al principio del archivo.

### Ciclo anual
Va del **1 de diciembre al 30 de noviembre**. Los saldos se asignan por usuario, por tipo de licencia y por ciclo anual.

### Anticipación mínima – `ANTICIPACION_MINIMA_HORAS = 48`
Se mide desde el momento de la solicitud hasta las **00:00 del primer día** de licencia. Si es menor, la solicitud se registra igual, se muestra el popup *"sujeta a autorización"* y el correo sale con el asunto de excepción.
Ejemplo: pedir el lunes 10:00 para el miércoles = 38 hs → excepción. Para el jueves = 62 hs → normal.

### Cupo por área
Cantidad máxima de personas del área con licencia (pendiente o aprobada) el mismo día hábil. Se configura desde el panel de admin. Se controla al solicitar y otra vez al aprobar.

### Parejas incompatibles – `INCOMPATIBILIDADES_PAREJAS`
Pares de usuarios que no pueden coincidir en licencia (se reemplazan entre sí). Si uno ya pidió esos días, el otro **no puede** solicitarlos. Se editan en el diccionario al principio de `app.py` (por *username*, en ambos sentidos) y requieren `docker compose up -d --build`.

### Feriados
Se cargan desde el panel de admin. No cuentan como días hábiles ni pueden ser inicio o fin de una licencia.

---

## Solución de problemas

| Síntoma | Causa probable / solución |
|---|---|
| No abre `http://servidor:2026` | `docker compose ps` para ver si está *Up*. Revisar firewall del puerto 2026. |
| Error *"attempt to write a readonly database"* o *"unable to open database file"* | Permisos de `data/`. Ejecutar `sudo chown -R 1000:1000 data` y `docker compose restart`. |
| No llegan los correos | Ver `data/logs/correo.log`. *"SMTP no configurado"* → falta `SMTP_HOST` en `.env`. *"ERROR ..."* → revisar host/puerto/seguridad/usuario con el administrador de correo. Revisar también la carpeta de spam. |
| Todos los usuarios quedaron deslogueados | Cambió `SECRET_KEY`. Es normal; vuelven a iniciar sesión. |
| La regla de 48 hs calcula mal la hora | Revisar `TZ` en `docker-compose.yml`. Verificar con `docker compose exec licencias date`. |
| "Error Interno del Servidor" en pantalla | El detalle está en `data/logs/errores.log`. |
| Cambié `app.py` y no se ve el cambio | Falta reconstruir: `docker compose up -d --build`. |

### Ejecutar sin Docker (desarrollo)

```bash
python3 -m venv venv && source venv/bin/activate
pip install -r requirements.txt
python app.py              # usa ./licencias.db y ./logs/ si no se definen variables
```
# sistema-de-licencias-anuales
