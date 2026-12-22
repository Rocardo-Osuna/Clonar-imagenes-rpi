# vigia_sd_clone — Imagen replicable de la SD de la Raspberry Pi (VigIA)

Programa en **Python + tkinter** (solo stdlib) que crea una imagen replicable
de la SD de una Raspberry Pi desde **Windows** o **macOS**, con el mismo flujo:

```
① Volcado crudo SD → .img          (copiar la tarjeta byte a byte)
② pishrink (en Linux)              → encoger al espacio realmente usado
③ Verificación (file/parted/e2fsck) → "Imagen lista"
```

| Sistema | Archivo | Volcado | pishrink | Elevación |
|---|---|---|---|---|
| **Windows** | `vigia_sd_clone.py` | lectura cruda Win32 (`\\.\PhysicalDriveN`) | **WSL2** | UAC (`--uac-admin` en el `.exe`) |
| **macOS** | `vigia_sd_clone_mac.py` | `dd /dev/rdiskN` (raw) | **Docker** | cuadro de contraseña en la app (`sudo -S`) o `sudo python3` |

> macOS no tiene *loop devices* (para operar sobre ext4 dentro del `.img`) —
> por eso allí el pishrink corre en Docker; en Windows, en WSL2. Mismo
> procedimiento, distinto "Linux prestado".

---

## 1. Requisitos

### Ambos sistemas
- ~60 GB libres para el volcado crudo (luego se encoge a ~10 GB)
- Windows10/11 · macOS12+
- Internet la primera vez (dependencias Linux)

### Windows
- Python3 (python.org, con tkinter) — solo si se usa el `.py`
- **WSL2 + Ubuntu** (el preflicht lo activa/instala con sus botones)

### macOS
- Python3 (python.org) — solo si se usa el `.py`
- **Docker Desktop** corriendo (el preflicht lo detecta y guía)
- Para el build: **Xcode Command Line Tools** (el script los pide solos)

---

## 2. Uso

### Interfaz (igual en los2 sistemas)

```
1 · Preflight    estado de WSL2 (Win) / Docker (Mac) — botones de ayuda
2 · SD           [Detectar] → solo discos removibles (letra/montaje + huella
                 "posible SD Pi"); el disco del sistema está OCULTO y con
                 doble validación interna
3 · Destino      carpeta + nombre (DeviceInfeVision_Backup<DMAA>.img) + [-Z]
▶ EMPEZAR        confirmación → volcado con barra → pishrink → verificación
```

- **Reanudación automática**: si el volcado queda corto (corte, cancelación),
  la próxima pregunta *"¿continuar?"* y retoma de donde falta (`dd skip/seek`).
- Si ya existe un volcado **completo**: pregunta *"¿usarlo directo?"* (salta
  al pishrink sin repetir los58 GB).
- **`-Z`**: casilla opcional → comprime el resultado a `.img.xz` con pishrink.

### Diagnóstico sin interfaz

```bash
python3 vigia_sd_clone.py --selftest          # Windows
python3 vigia_sd_clone_mac.py --selftest      # macOS
python3 vigia_sd_clone_mac.py --selftest-shrink   # + pipeline real (dummy192 MB)
```

### Suite de tests (lógica sin el SO objetivo)

```bash
python3 test_mac_logic.py     #28 checks: discos, dd/reanudación, worker, GUI
```

---

## 3. Construir los ejecutables

### Windows — doble clic en `crear_exe.bat`

```
[1/4] verifica/instala PyInstaller   [2/4] limpia build/
[3/4] PyInstaller --onefile --windowed --uac-admin --add-data "pishrink.sh;."
[4/4] → dist\vigia_sd_clone.exe  (~11 MB)
```

Uso en otra PC: copiar **ese UN archivo** y doble clic (sin Python; el
preflicht activa WSL2/Ubuntu si faltan).

### macOS — `bash crear_exe_mac.command`

```
[1/3] python3 + Xcode Command Line Tools (los pide si faltan) + PyInstaller
[2/3] limpia   [3/3] --onefile --windowed --add-data "pishrink.sh:."
→ dist/vigia_sd_clone_mac.app
```

- **El build solo puede hacerse EN la Mac** (PyInstaller no compila cruzado).
- `.app` **sin firma Apple** → primera apertura: **clic derecho → Abrir**.
  (Firma/notarización = cuenta Apple Developer, opcional para distribución).
- ⚠️ No confundir: el `.bat`/`.command` son **fábricas**; el **programa** es
  el `.exe`/`.app`.

---

## 4. Elevación (por qué y cómo)

Leer un disco crudo exige privilegios en **todos** los SO:

| | Cómo |
|---|---|
| Windows | manifiesto `--uac-admin` → UAC al abrir |
| macOS `.py` | recomendado: `sudo python3 vigia_sd_clone_mac.py` (dd directo) |
| macOS `.app` | cuadro de contraseña **en la app** → `sudo -S` (la contraseña vive ~1 s en RAM, va por stdin, nunca se guarda ni se loguea) |

⚠️ En macOS **el camino de `osascript … administrator privileges` NO sirve**:
TCC lo bloquea (`Operation not permitted`) aunque sea root — por eso se usa
`sudo` (el método canónico de imaging en Mac).

---

## 5. Cómo funciona por dentro (decisiones y su porqué)

| Parte | Implementación | Motivo |
|---|---|---|
| Detección de discos | Win: `Get-Disk` (**nunca** `Win32_DiskDrive.Size`, que redondea por CHS y se queda corto) · Mac: `diskutil -plist` | el tamaño del kernel = el real; el CHS mentía6,7 MB y pishrink rechazó la imagen |
| Volcado Win | `CreateFile/ReadFile` (ctypes) sobre `\\.\PhysicalDriveN` | este lector USB **no es adjuntable al VM de WSL** (`HCS/0x8007000F`) |
| Volcado Mac | `dd if=/dev/rdiskN` | `rdisk` = acceso raw (más rápido que `disk`); elevación por sudo |
| Validación | `fsync` + `getsize()` real contra el tamaño de la SD | nunca entregar volcados cortos a pishrink |
| Comandos WSL (Win) | **siempre en ficheros `.sh`** (`bash fichero.sh`) | `wsl.exe` corrompe comillas/asignaciones en `bash -c` largo |
| pishrink Win / Mac | WSL2 / Docker `--rm --privileged -v` | equivalente Linux en cada SO |
| Diálogos | **dos colas** (`q` eventos, `resp` respuestas) | con una sola el worker se respondía a sí mismo (bug real, capturado por los tests) |
| Archivo dueño root (Mac) | `chown` a `SUDO_UID` antes del pishrink (`_demote`) | Docker Desktop no escribe archivos root del host |
| Rutas en modo empaquetado | `sys.frozen` → archivos al lado del exe/app | en onefile la temp se borra al cerrar |

### Lecciones aprendidas (síntoma → causa → fix)

| Síntoma | Causa | Fix |
|---|---|---|
| `docker build` colgado en "construyendo imagen" | nunca se escribió el Dockerfile en stdin | write+close stdin, progreso en `\n` y `\r`, timeout10 min |
| `TypeError: TextIOWrapper + TextIOWrapper` | streams concatenados como str | `communicate()` correcto |
| `dd: Operation not permitted` | TCC bloquea `osascript` | elevación con `sudo` (+ stderr de dd ya no se silencia) |
| Docker: `mkdir …/Downloads: operation not permitted` | carpeta en Descargas (TCC) | mover a `~/VigIA/…` |
| pishrink: `Permission denied` / `e2fsck EPERM` | `.img` dueño root | `_demote()` → chown al usuario |
| pishrink: *"partition outside the disk"* | `Win32_DiskDrive.Size` se quedaba corto | tamaño desde `Get-Disk` |

---

## 6. Requisitos en runtime (qué crea dónde)

| Dónde | Qué |
|---|---|
| Junto al exe/app | `pishrink.sh` (cache o embebido), `sdclone_state*.json` (checkpoint), `.wsl_cmd.sh` |
| Windows | paquetes Linux en WSL2 (apt,1ª vez) · `%TEMP%` extracción onefile (se borra) |
| macOS | imagen Docker `vigia-pishrink:2` (deps apt, **1 sola vez**), contenedores efímeros |
| Carpeta elegida | el `.img` (único archivo grande) |

---

## 7. Restaurar la imagen

```bash
# Windows: Win32DiskImager (Write) · Linux/macOS:
sudo dd if='imagen.img' of=/dev/sdX bs=4M status=progress
# con -Z:
xz -dc imagen.img.xz | dd of=/dev/sdX bs=4M status=progress
```

⚠️ **La imagen contiene TODOS los secretos de la Pi** (`/etc/vigia-gemini.env`:
API key, contraseñas, tokens). **Solo local; nunca en git, nube o correo.**

**Primer arranque de un clon**: misma IP/hostname que el original → nunca2 Pi
encendidas en la misma red · `tailscale logout` (misma node key) ·
`sudo rm /etc/ssh/ssh_host_* && sudo ssh-keygen -A && sudo systemctl restart ssh`.

---

## 8. Seguridad del código

- El programa **no contiene secretos** (sin tokens, claves, IPs ni rutas
  personales — todo relativo a su propia ubicación).
- La contraseña de macOS solo se pasa a `sudo` por stdin y se borra de RAM.

## 9. Créditos

- **pishrink.sh** → [PiShrink (Drewsif)](https://github.com/Drewsif/PiShrink)
  (incluido para poder construir sin internet).
- Historial completo de decisiones y bugs: `Documents\Bitacoras\Vigia\programa_sd_clone_2026-11-04.md`.

## Estructura del repositorio

```
├── vigia_sd_clone.py            # Windows (interfaz + todo)
├── vigia_sd_clone_mac.py        # macOS  (interfaz + todo)
├── crear_exe.bat                # fábrica del .exe (Windows)
├── crear_exe_mac.command        # fábrica del .app (macOS)
├── pishrink.sh                  # PiShrink (se empaqueta en los ejecutables)
├── test_mac_logic.py            # suite de tests (28 checks, sin necesitar el SO)
└── README.md                    # este archivo
```

> **Cada repositorio lleva su variante**: `pishrink-windows`
> (`vigia_sd_clone.py` + `crear_exe.bat` + `dist\`) · `pishrink-mac`
> (`vigia_sd_clone_mac.py` + `crear_exe_mac.command` + `test_mac_logic.py`)
> — ambos con `README.md` y `pishrink.sh`.
